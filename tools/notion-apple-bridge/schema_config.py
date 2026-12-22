"""Explicit, one-shot same-Tasks hierarchy configuration. Never part of task sync."""
import copy
import json
from pathlib import Path
import sqlite3
import uuid
from datetime import datetime, timezone


def dual_readback(props,source_ds,parent,children):
    from bridge import Blocked
    prefix='collectionProperty://'+source_ds+'/'
    links=[]
    for key in (parent,children):
        value=props.get(key,{})
        link=value.get('propertyUrl','')
        if value.get('type')!='relation' or value.get('dataSourceUrl')!='collection://'+source_ds or not link.startswith(prefix) or not link[len(prefix):]:
            raise Blocked('dual relation readback requires both native reverse-property URLs')
        links.append(link)
    if links[0]==links[1]: raise Blocked('dual relations cannot point to the same reverse property')


def state(value,source_ds):
    from reconciliation import schema_state
    return schema_state(value,source_ds)


def plan(b,evidence):
    from bridge import Blocked,encoded
    c=b.config();props=state(evidence,c['source_ds'])
    parent,children='Parent Task','Subtasks'
    if parent in props or children in props:
        dual_readback(props,c['source_ds'],parent,children)
        # Schema summaries expose inverse URLs but not each column's own ID.
        # Only our verified exact DUAL statement supplies their pairing proof;
        # two pre-existing same-source relations are never sufficient.
        receipts=[json.loads(r[0]) for r in b.db.execute("SELECT receipt FROM operations WHERE kind IN ('schema_config','schema_binding') AND source_id=? AND state='verified'",(c['source_ds'],))]
        if not any(all(r.get('readback',{}).get(k)==props[k] for k in (parent,children)) for r in receipts):
            raise Blocked('existing relations require verified DUAL configuration evidence; preserve Schema')
        return {'state':'SCHEMA_CONFIGURED','parent_property':parent,'children_property':children}
    ddl='ADD COLUMN "Parent Task" RELATION(\''+c['source_ds']+'\', DUAL \'Subtasks\' \'subtasks\')'
    with b.transaction():
        if b.status()['pending']: raise Blocked('settle pending intent before Schema configuration')
        identifier=str(uuid.uuid4())
        desired={'statements':ddl,'parent_property':parent,'children_property':children}
        b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) VALUES(?,?,?,?,?,?,'prepared')",
                     (identifier,c['source_ds'],'schema_config',encoded(props),encoded(desired),'null'))
    return {'state':'PLANNED','operation':b.operation(identifier)}


def apply(b,operation_id,evidence):
    from bridge import Blocked,encoded
    with b.transaction():
        op=b.operation(operation_id)
        if op['kind']!='schema_config' or op['state']!='prepared' or op['dispatched'] or state(evidence,b.config()['source_ds'])!=op['source']:
            raise Blocked('Schema changed or configuration was already issued')
        request={'data_source_id':b.config()['source_ds'],'statements':op['desired']['statements']}
        b.db.execute("UPDATE operations SET state='unknown',dispatched=1,receipt=? WHERE id=?",
                     (encoded({'connector_request':request,'issued_at':datetime.now(timezone.utc).isoformat()}),op['id']))
    return {'state':'NOTION_SCHEMA_WRITE_REQUIRED','connector_request':request,'operation_id':op['id'],'no_replay':True}


def settle(b,operation_id,evidence):
    from bridge import Blocked,encoded
    with b.transaction():
        op=b.operation(operation_id)
        if op['kind']!='schema_config' or op['state']!='unknown' or not op['dispatched']: raise Blocked('issued Schema configuration required')
        props=state(evidence,b.config()['source_ds']);wanted={op['desired']['parent_property'],op['desired']['children_property']}
        if set(props)!=set(op['source'])|wanted or any(props[k]!=v for k,v in op['source'].items()):
            raise Blocked('Schema changed beyond the exact two self-relations')
        dual_readback(props,b.config()['source_ds'],op['desired']['parent_property'],op['desired']['children_property'])
        config=b.config();config.update({k:op['desired'][k] for k in ('parent_property','children_property')})
        b.db.execute('UPDATE config SET value=?',(encoded(config),))
        receipt=json.loads(op['receipt']);receipt['readback']=props
        b.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?",(encoded(receipt),op['id']))
    return {'state':'SCHEMA_CONFIGURED','operation_id':op['id'],**{k:config[k] for k in ('parent_property','children_property')}}


def bind(b, proof_db, operation_id, evidence):
    """Bind another profile to one actual verified DUAL effect, without DDL."""
    from bridge import Blocked, encoded
    c=b.config();props=state(evidence,c['source_ds'])
    path=Path(proof_db).resolve()
    with sqlite3.connect(path.as_uri()+'?mode=ro',uri=True) as original:
        original.row_factory=sqlite3.Row
        row=original.execute('SELECT * FROM operations WHERE id=?',(operation_id,)).fetchone()
        if not row or row['kind']!='schema_config' or row['state']!='verified' or not row['dispatched'] or row['source_id']!=c['source_ds']:
            raise Blocked('exact verified original Schema configuration proof required')
        try:
            receipt=json.loads(row['receipt'] or '{}');wanted=json.loads(row['desired']);before=json.loads(row['source'])
            issued=datetime.fromisoformat(receipt.get('issued_at','').replace('Z','+00:00'))
        except (ValueError,TypeError,AttributeError):
            raise Blocked('complete original Schema configuration receipt required') from None
        ddl='ADD COLUMN "Parent Task" RELATION(\''+c['source_ds']+'\', DUAL \'Subtasks\' \'subtasks\')'
        expected={'statements':ddl,'parent_property':'Parent Task','children_property':'Subtasks'}
        if (wanted!=expected or issued.tzinfo is None
            or receipt.get('connector_request')!={'data_source_id':c['source_ds'],'statements':ddl}):
            raise Blocked('exact original DUAL statement and issued connector request required')
        readback=receipt.get('readback');relations={'Parent Task','Subtasks'}
        if (not isinstance(before,dict) or not isinstance(readback,dict) or relations & set(before)
            or set(readback)!=set(before)|relations or any(readback[k]!=v for k,v in before.items())):
            raise Blocked('original Schema proof includes unrelated changes')
        dual_readback(readback,c['source_ds'],'Parent Task','Subtasks')
        dual_readback(props,c['source_ds'],'Parent Task','Subtasks')
        if any(props[k]!=readback[k] for k in relations):
            raise Blocked('current parent/children Schema differs from the actual original DUAL receipt')
    with b.transaction():
        if b.status()['pending']:
            raise Blocked('settle pending intents before Schema binding')
        if any(c.get(k) not in (None,wanted[k]) for k in ('parent_property','children_property')):
            raise Blocked('existing hierarchy binding conflicts')
        previous=b.db.execute("SELECT id FROM operations WHERE kind='schema_binding' AND source_id=? AND state='verified'",(c['source_ds'],)).fetchone()
        if previous:
            return {'state':'SCHEMA_CONFIGURED','operation_id':previous[0]}
        identifier=str(uuid.uuid4())
        saved={'original_db':str(path),'original_operation':operation_id,**receipt}
        b.db.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?,0,?)",(identifier,c['source_ds'],'schema_binding',encoded(c),encoded(wanted),'null','verified',encoded(saved)))
        b.db.execute('UPDATE config SET value=?',(encoded({**c,'parent_property':'Parent Task','children_property':'Subtasks'}),))
    return {'state':'SCHEMA_CONFIGURED','operation_id':identifier,'parent_property':'Parent Task','children_property':'Subtasks'}
