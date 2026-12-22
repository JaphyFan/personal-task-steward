"""Operation-bound physical role edges; never changes the business common baseline."""
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import uuid

KIND = 'reminder_role_structure'
EDGE = ('parent_count', 'parent_urls', 'child_count', 'child_urls')


def expected(source):
    if '_parent_task' not in source or '_child_tasks' not in source:return 'flat'
    return 'flat' if source.get('_parent_task') or source.get('_child_tasks') or (source.get('_native_policy') or {}).get('recurrence') else 'nested'


def identities(b, source_id):
    import reminder_roles
    from bridge import Blocked
    pair=b.db.execute('SELECT * FROM pairs WHERE source_id=?',(source_id,)).fetchone()
    roles=reminder_roles.records(b,source_id)
    if not pair or len(roles)!=1: raise Blocked('role structure requires exactly one registered main and preparation')
    return dict(pair),roles[0]


def topology(raw, main_id, prep_id):
    from bridge import Blocked
    import reminder_roles
    tasks=raw['tasks'];ids=[t['id'] for t in tasks]
    if len(ids)!=2 or set(ids)!={main_id,prep_id} or set(raw['media'])!={main_id,prep_id}:
        raise Blocked('role structure requires exact registered main/preparation raw frame')
    main=next(t for t in tasks if t['id']==main_id);prep=next(t for t in tasks if t['id']==prep_id)
    if any(main.get(k)!=prep.get(k) for k in ('url','account_id','list_id')):
        raise Blocked('role structure identities do not share exact URL/account/list')
    m,p=(reminder_roles.media_value(raw['media'][i]) for i in (main_id,prep_id))
    if any(v['url']!=main['url'] for v in (m,p)): raise Blocked('role structure visible URL missing or changed')
    empty={'parent_count':0,'parent_urls':[],'child_count':0,'child_urls':[]}
    nested_main={**empty,'child_count':1,'child_urls':[main['url']]}
    nested_prep={**empty,'parent_count':1,'parent_urls':[main['url']]}
    edge=lambda v:{k:v[k] for k in EDGE}
    if edge(m)==nested_main and edge(p)==nested_prep: return 'nested'
    # A flat role may accompany a main in a business tree. Completeness still
    # matters; opaque counts cannot establish an absence of the auxiliary edge.
    if edge(p)==empty and all(isinstance(m[k+'_urls'],list) and m[k+'_count']==len(m[k+'_urls']) for k in ('parent','child')) and main['url'] not in m['parent_urls']+m['child_urls']:
        return 'flat'
    raise Blocked('role structure edge is incomplete, opaque, duplicated or unknown')


def frame(raw):
    import reminder_roles
    return {'tasks':copy.deepcopy(raw['tasks']), 'media':{i:reminder_roles.media_value(v) for i,v in raw['media'].items()}}


def registered(b, source_id):
    row=b.db.execute("SELECT id FROM operations WHERE source_id=? AND kind=? AND state='verified' ORDER BY rowid DESC LIMIT 1",(source_id,KIND)).fetchone()
    return b.operation(row[0]) if row else None


def project(b, source_id, raw):
    """Strip only a previously independently verified, still exact role edge."""
    import reminder_roles
    from bridge import Blocked
    roles=reminder_roles.records(b,source_id)
    if not roles:return raw
    pair,role=identities(b,source_id)
    # During initial URL completion the original flat validation owns the frame.
    if not registered(b,source_id):return raw
    mode=topology(raw,pair['target_id'],role['target_id'])
    op=registered(b,source_id)
    if mode!=op['desired']['mode']:raise Blocked('verified role structure drifted')
    result=copy.deepcopy(raw)
    if mode=='nested':
        for i in (pair['target_id'],role['target_id']):
            result['media'][i].update(parent_count=0,parent_urls=[],child_count=0,child_urls=[])
    return result


def plan(workflow, source, raw, detach_only=False):
    from bridge import Blocked,encoded,sid
    import reminder_roles
    b=workflow.b;source_id=sid(source['url'])
    if not reminder_roles.records(b,source_id):return None
    pair,role=identities(b,source_id)
    if set(raw['media'])!={pair['target_id'],role['target_id']}:
        raise Blocked('registered preparation or main missing from structure frame')
    # An unfinished preparation URL is handled by its original role operation.
    if any(raw['media'][i]['url']!=source['url'] for i in (pair['target_id'],role['target_id'])):return None
    current=topology(raw,pair['target_id'],role['target_id']);want=expected(source)
    previous=registered(b,source_id)
    if current=='nested' and (not previous or previous['desired']['mode']!='nested'):
        raise Blocked('unregistered nested role edge cannot be adopted')
    if current==want:return None
    if detach_only and current!='nested':return None
    # Full source tree reconciliation must remove business edges first.
    m=raw['media'][pair['target_id']]
    if want=='nested' and (m['parent_count'] or m['child_count']):return None
    if want=='nested':
        require_tree_detached(b,source_id,business_context(b,source_id,pair,role,previous))
    reminder_roles.validate(role,next(t for t in raw['tasks'] if t['id']==role['target_id']),raw['media'][role['target_id']])
    with b.transaction():
        if b.status()['pending']:raise Blocked('pending intent before role structure')
        identifier=str(uuid.uuid4())
        empty={'parent_count':0,'parent_urls':[],'child_count':0,'child_urls':[]}
        edges={pair['target_id']:dict(empty),role['target_id']:dict(empty)}
        if want=='nested':
            edges[pair['target_id']].update(child_count=1,child_urls=[source['url']])
            edges[role['target_id']].update(parent_count=1,parent_urls=[source['url']])
        desired={'mode':want,'main_id':pair['target_id'],'preparation_id':role['target_id'],'expected_edges':edges}
        b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) VALUES(?,?,?,?,?,?,'prepared')",(identifier,source_id,KIND,encoded(source),encoded(desired),encoded(frame(raw))))
    return b.operation(identifier)


def apply(workflow,op,source):
    from bridge import Blocked,encoded
    b=workflow.b
    raw=workflow.raw_snapshot(op['source_id'])
    if op['state']!='prepared' or op['dispatched'] or source!=op['source'] or frame(raw)!=op['target_before']:
        raise Blocked('role structure source/frame changed or intent already issued')
    packet={'operation_id':op['id'],'source_id':op['source_id'],**op['desired'],'targets':op['target_before'],
            'execution':'cua_reminders_role_structure_once','no_replay':True,
            'instructions':'Use the registered main and preparation in the exact list. Indent preparation under main for nested; outdent preparation for flat. Preserve every other field. Capture complete main and preparation AX details plus hierarchy, then record-role-structure-observation and settle. Never replay unknown.'}
    with b.transaction():
        current=b.operation(op['id'])
        if current['state']!='prepared' or current['dispatched'] or len(b.status()['pending'])!=1:raise Blocked('role structure intent changed')
        b.db.execute("UPDATE operations SET state='unknown',dispatched=1,receipt=? WHERE id=?",(encoded({'issued_at':datetime.now(timezone.utc).isoformat(),'ui_request':packet}),op['id']))
    return packet


def record_observation(workflow,request):
    """Save complete operator CUA output for both IDs, bound to a fresh raw frame.

    Input: operation_id, main_ax_path, preparation_ax_path. Each UTF-8 file
    contains actual full AX details (title, list, URL, notes, date) and hierarchy.
    Output: native_observation manifest consumed by the normal settle command.
    """
    from bridge import Blocked,encoded
    b=workflow.b;op=b.operation(request['operation_id'])
    if op['kind']!=KIND or op['state']!='unknown' or not op['dispatched']:raise Blocked('issued role structure intent required')
    raw=workflow.raw_snapshot(op['source_id']);tasks={t['id']:t for t in raw['tasks']}
    topology(raw,op['desired']['main_id'],op['desired']['preparation_id'])
    outputs={}
    for role,key in (('main','main_id'),('preparation','preparation_id')):
        path=Path(request[role+'_ax_path']).expanduser()
        if path.is_symlink() or not path.is_file() or not 0<path.stat().st_size<=1024*1024:raise Blocked('complete saved CUA AX file required for each role')
        ax=path.read_text();task=tasks[op['desired'][key]]
        # Same URL is insufficient: complete details must include distinct title,
        # actual list and notes. Dates are checked by independent raw readback.
        anchors=[task['name'],task['list_name'],task['url']]
        if task.get('body'):anchors.append(task['body'])
        if any(a not in ax for a in anchors) or len(ax.strip())<=len(task['url']):
            raise Blocked('complete role details and hierarchy AX required; URL-only evidence is insufficient')
        outputs[role]={'target_id':task['id'],'ax':ax}
    value={'provider':'cua','app':'com.apple.reminders','operation_id':op['id'],'source_id':op['source_id'],
           'observed_at':datetime.now(timezone.utc).isoformat(),'roles':outputs,'raw_frame':frame(raw)}
    folder=Path(b.path).resolve().parent/'native-evidence';folder.mkdir(exist_ok=True,mode=0o700)
    path=folder/(str(uuid.uuid4())+'.json');data=encoded(value).encode()
    with path.open('xb') as out:out.write(data)
    path.chmod(0o600)
    return {'state':'ROLE_STRUCTURE_OBSERVATION_RECORDED','native_observation':{**value,'evidence_path':str(path),'sha256':hashlib.sha256(data).hexdigest()}}


def settle(workflow,op,source,observation):
    from bridge import Blocked,encoded
    import reminder_roles
    b=workflow.b;receipt=json.loads(op['receipt'] or '{}')
    if op['state']!='unknown' or not op['dispatched'] or source!=op['source']:raise Blocked('issued role structure and unchanged source required')
    if not isinstance(observation,dict):raise Blocked('independent complete main/preparation UI evidence required')
    path=Path(observation.get('evidence_path',''))
    if path.is_symlink() or not path.is_file():raise Blocked('saved role structure evidence missing')
    data=path.read_bytes();value=json.loads(data)
    if hashlib.sha256(data).hexdigest()!=observation.get('sha256') or value!={k:v for k,v in observation.items() if k not in ('evidence_path','sha256')} or value.get('operation_id')!=op['id'] or value.get('source_id')!=op['source_id']:
        raise Blocked('role structure evidence binding or digest differs')
    if datetime.fromisoformat(value['observed_at'])<=datetime.fromisoformat(receipt['issued_at']):raise Blocked('role structure evidence predates dispatch')
    raw=workflow.raw_snapshot(op['source_id']);actual=frame(raw)
    if actual!=value['raw_frame']:raise Blocked('physical frame changed after independent UI evidence')
    main_id,prep_id=op['desired']['main_id'],op['desired']['preparation_id']
    if topology(raw,main_id,prep_id)!=op['desired']['mode']:raise Blocked('role structure readback differs from intent')
    expected_edges=op['desired'].get('expected_edges')
    actual_edges={i:{k:info[k] for k in EDGE} for i,info in actual['media'].items()}
    if actual_edges!=expected_edges:
        raise Blocked('role structure differs from exact intended hierarchy; preserve unknown')
    before=op['target_before'];old={t['id']:t for t in before['tasks']}
    for task in actual['tasks']:
        if {k:v for k,v in task.items() if k!='modification_date'}!={k:v for k,v in old[task['id']].items() if k!='modification_date'}:raise Blocked('role structure changed protected native fields')
        if {k:v for k,v in actual['media'][task['id']].items() if k not in EDGE}!={k:v for k,v in before['media'][task['id']].items() if k not in EDGE}:raise Blocked('role structure changed protected media')
    pair,role=identities(b,op['source_id']);role_value=json.loads(role['value'])
    role_value.update(target=next(t for t in actual['tasks'] if t['id']==prep_id),media=actual['media'][prep_id])
    with b.transaction():
        if b.operation(op['id'])['state']!='unknown':raise Blocked('role structure already settled')
        b.db.execute('UPDATE reminder_roles SET value=? WHERE source_id=? AND target_id=?',(encoded(role_value),op['source_id'],prep_id))
        # Physical modification metadata only; no advancement of source/common.
        target=json.loads(pair['target']);current=next(t for t in actual['tasks'] if t['id']==main_id)
        if 'modification_date' in current:target['modification_date']=current['modification_date']
        b.db.execute('UPDATE pairs SET target=? WHERE source_id=?',(encoded(target),op['source_id']))
        receipt.update(readback=actual,ui_evidence=observation)
        b.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?",(encoded(receipt),op['id']))
    return {'id':op['id'],'state':'verified','structure':op['desired']['mode']}


def alarm_reduction(before, after):
    """Completion may remove known alarms, never introduce any new trigger."""
    remaining=list(before.get('alarms',[]))
    for alarm in after.get('alarms',[]):
        if alarm not in remaining:return False
        remaining.remove(alarm)
    return after.get('remind_me_date') in (None,before.get('remind_me_date'))


def main_closing(b, source_id, raw):
    op=registered(b,source_id)
    if not op or op['desired']['mode']!='nested':return False
    main_id=op['desired']['main_id']
    old=next(t for t in json.loads(op['receipt'])['readback']['tasks'] if t['id']==main_id)
    current=next((t for t in raw['tasks'] if t['id']==main_id),None)
    return old['completed'] is False and current is not None and current['completed'] is True


def main_alarm_reduction(b, source_id, before, after):
    op=registered(b,source_id)
    return bool(op and op['desired']['mode']=='nested' and before['id']==op['desired']['main_id']
                and not before['completed'] and after['completed'] and alarm_reduction(before,after))


def require_tree_detached(b, source_id, previous):
    """Require original connected scope, exact IDs and latest edge acknowledgement."""
    from bridge import Blocked,sid
    source=previous['source']
    related={source_id}|set(source.get('_child_tasks') or [])
    if source.get('_parent_task'):related.add(source['_parent_task'])
    related={sid(v) for v in related}
    failure='business tree detach requires a fresh verified whole-tree readback of the original related scope and latest acknowledged edges before preparation attach'
    if not b.db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='tree_batches'").fetchone():
        if len(related)==1:return
        raise Blocked(failure)
    batches={row['id']:{'plan':json.loads(row['plan']),'progress':json.loads(row['progress'])} for row in b.db.execute('SELECT * FROM tree_batches ORDER BY rowid DESC')}
    issued=datetime.fromisoformat(json.loads(previous['receipt'])['issued_at'])
    # Every later dispatched business edge can expand the connected identity
    # scope, including changing parent and introducing siblings in a new tree.
    operations=[]
    for row in b.db.execute("SELECT id FROM operations WHERE kind='native_feature' AND dispatched=1 ORDER BY rowid"):
        op=b.operation(row[0]);receipt=json.loads(op['receipt'] or '{}')
        if 'parent_url' not in op['desired'].get('fields',{}):continue
        at=datetime.fromisoformat(receipt['issued_at'])
        if at>=issued:operations.append((op,receipt,at))
    relevant={}
    changed=True
    while changed:
        changed=False
        for op,receipt,at in operations:
            binding=op['desired'].get('tree_binding') or {};batch=batches.get(binding.get('batch_id'))
            edge_nodes={op['source_id']}
            for value in (op['desired'].get('before',{}).get('parent_url'),op['desired']['fields'].get('parent_url')):
                if value:edge_nodes.add(sid(value))
            if not related.intersection(edge_nodes):continue
            relevant[op['id']]=(op,receipt,at,batch,binding)
            component=set(edge_nodes)
            if batch:
                plan=batch['plan'];graphs=[plan.get('model',{}),plan.get('actual',{})]
                growing=True
                while growing:
                    growing=False
                    for graph in graphs:
                        if 'parents' in graph:
                            edges=[(key,parent) for key,parent in graph['parents'].items() if parent]
                            edges += [(key,child) for key,children in graph.get('children',{}).items() for child in children]
                        else:
                            edges=[(key,val['parent']) for key,val in graph.items() if val.get('parent')]
                            edges += [(key,child) for key,val in graph.items() for child in val.get('children',[])]
                        for left,right in edges:
                            if {left,right}&component and not {left,right}<=component:component.update((left,right));growing=True
            if not component<=related:related.update(component);changed=True
    if len(related)==1 and not relevant:return
    thresholds=[issued];ack_times={}
    for op,receipt,at,batch,binding in relevant.values():
        if not batch or op['state']!='verified' or batch['progress'].get(str(binding.get('index')))!=op['id']:
            raise Blocked(failure)
        ack=batch['plan'].get('last_readback')
        if not ack or ack.get('state')!='TREE_VERIFIED' or ack.get('operations')!=[]:raise Blocked(failure)
        thresholds.append(at)
        for key,value in ack.get('observed_at',{}).items():
            stamp=datetime.fromisoformat(value.replace('Z','+00:00'))
            ack_times[key]=max(ack_times.get(key,issued),stamp)
    targets={}
    for key in related:
        pair=b.db.execute('SELECT target_id FROM pairs WHERE source_id=?',(key,)).fetchone()
        if not pair:raise Blocked(failure)
        targets[key]={'id':pair['target_id'],'url':'https://app.notion.com/p/'+key.replace('-','')}
    for batch in batches.values():
        saved=batch['plan'];proof=saved.get('last_readback',saved)
        if proof.get('state')!='TREE_VERIFIED' or proof.get('operations')!=[]:continue
        model=proof.get('model',{});actual=proof.get('actual',{});keys=set(model.get('parents',{}))
        if not related<=keys or any(proof.get('targets',{}).get(k)!=v for k,v in targets.items()):continue
        if model['parents'][source_id] is not None or model.get('children',{}).get(source_id)!=[]:continue
        if set(actual)!=keys or set(proof.get('observed_at',{}))!=keys:continue
        if any(actual[k].get('parent')!=model['parents'][k] or sorted(actual[k].get('children',[]))!=sorted(model['children'][k]) for k in keys):continue
        # The ACK itself is an acceptable full readback; newer zero-op proof
        # must be no older than every observation in that acknowledged scope.
        if all(datetime.fromisoformat(at.replace('Z','+00:00'))>max(thresholds) and datetime.fromisoformat(at.replace('Z','+00:00'))>=ack_times.get(key,issued) for key,at in proof['observed_at'].items()):return
    raise Blocked(failure)


def business_context(b, source_id, pair, role, previous):
    """Recover business scope before core/role ACKs can replace latest source.

    Existing flat roles may never have had a structure operation. Their original
    immutable operation sources and pair/role snapshots still own that history.
    """
    from bridge import encoded
    sources=[json.loads(pair['source']),json.loads(role['value'])['source']]
    if previous:sources.append(previous['source'])
    for item in b.db.execute("SELECT source FROM operations WHERE source_id=? AND state='verified'",(source_id,)):
        value=json.loads(item[0])
        if isinstance(value,dict):sources.append(value)
    neighbors=set()
    for source in sources:
        if source.get('_parent_task'):neighbors.add(source['_parent_task'])
        neighbors.update(source.get('_child_tasks') or [])
    return {'source':{'_parent_task':None,'_child_tasks':sorted(neighbors)},
            'receipt':encoded({'issued_at':'1970-01-01T00:00:00+00:00'})}
