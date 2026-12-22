"""Notion-owned task trees, exact native closure and resumable batch progress."""
import json
import hashlib
import uuid
from datetime import datetime,timezone


def relations(value):
    from bridge import Blocked,sid
    if isinstance(value,str): value=json.loads(value or '[]')
    if not isinstance(value,list): raise Blocked('complete task relation array required')
    result=[sid(v) for v in value]
    if len(result)!=len(set(result)): raise Blocked('duplicate relation identities')
    return result


def topology(rows, schema, parent_property, children_property, source_ds):
    from bridge import Blocked,sid
    from reconciliation import schema_state
    props=schema_state(schema,source_ds)
    for field in (parent_property,children_property):
        if props.get(field,{}).get('type')!='relation' or props[field].get('dataSourceUrl')!='collection://'+source_ds:
            raise Blocked('schema_not_configured: exact same-Tasks parent/children self-relations required')
    indexed={sid(row['url']):row for row in rows}
    if len(indexed)!=len(rows): raise Blocked('duplicate Notion task in tree')
    parents={};children={}
    for key,row in indexed.items():
        if parent_property not in row or children_property not in row:
            raise Blocked('missing relation observation is not an empty relation')
        values=relations(row[parent_property])
        if len(values)>1: raise Blocked('one parent per task is required')
        parents[key]=values[0] if values else None
        children[key]=relations(row[children_property])
        if any(v not in indexed for v in values+children[key]): raise Blocked('Notion tree is incomplete or contains an unselected boundary')
    for key,parent in parents.items():
        if parent and key not in children[parent]: raise Blocked('parent/child reverse edge missing')
        if any(parents[child]!=key for child in children[key]): raise Blocked('child/parent reverse edge differs')
        trail=set();cursor=key
        while cursor is not None:
            if cursor in trail: raise Blocked('task parent cycle')
            trail.add(cursor);cursor=parents[cursor]
        if len(trail)>2:
            raise Blocked('native_task_depth_unsupported: this bridge has verified one subtask level only; preserve the Notion tree')
    return {'parents':parents,'children':children,'roots':[key for key,parent in parents.items() if parent is None]}


def native_topology(observations, targets):
    from bridge import Blocked,sid,source_link
    result={}
    for source_id,task in targets.items():
        value=observations.get(task['id'])
        if not isinstance(value,dict) or type(value.get('parent_count'))!=int or type(value.get('child_count'))!=int:
            raise Blocked('native topology counts are unknown')
        parents=value.get('parent_urls');children=value.get('child_urls')
        if not isinstance(parents,list) or not isinstance(children,list) or value['parent_count']!=len(parents) or value['child_count']!=len(children) or len(parents)>1:
            raise Blocked('unregistered/opaque native parent or child boundary')
        for values in (parents,children):
            if len(values)!=len(set(values)): raise Blocked('duplicate native hierarchy identity')
            for url in values: source_link(url)
        p=[sid(v) for v in parents];ch=[sid(v) for v in children]
        if any(v not in targets for v in p+ch): raise Blocked('native tree extends outside the selected registered scope')
        result[source_id]={'parent':p[0] if p else None,'children':ch}
    for key,value in result.items():
        if value['parent'] and key not in result[value['parent']]['children']: raise Blocked('native reverse parent edge missing')
        if any(result[ch]['parent']!=key for ch in value['children']): raise Blocked('native reverse child edge differs')
        trail=set();cursor=key
        while cursor is not None:
            if cursor in trail: raise Blocked('native hierarchy cycle')
            trail.add(cursor);cursor=result[cursor]['parent']
        if len(trail)>2:
            raise Blocked('native_task_depth_unsupported: unverified native nesting cannot be silently flattened')
    return result


def plan(b,rows,schema,snapshots,parent_property,children_property):
    from bridge import Blocked, sid, source_project_id
    model=topology(rows,schema,parent_property,children_property,b.config()['source_ds'])
    targets={};observations={}
    for row in rows:
        key=sid(row['url'])
        if key not in b.config()['source_ids']: raise Blocked('tree contains an unenrolled source; enroll only explicitly requested new tasks')
        import role_structure
        structure=role_structure.registered(b,key)
        if structure and structure['desired']['mode']=='nested' and (model['parents'][key] or model['children'][key]):
            raise Blocked('detach preparation through the ordinary task plan before business tree reconciliation')
        snapshot=snapshots[key];items=b.targets(snapshot)
        pair=b.db.execute('SELECT target_id FROM pairs WHERE source_id=?',(key,)).fetchone()
        if not pair or pair[0] not in items: raise Blocked('every tree node must have its verified original pairing')
        targets[key]=items[pair[0]];observations.update(snapshot.get('media',{}))
    actual=native_topology(observations,targets)
    projects = {sid(row['url']): source_project_id(row) for row in rows}
    operations=[]
    for row in rows:
        key=sid(row['url']);parent=model['parents'][key]
        if parent and projects[key] != projects[parent]:
            raise Blocked('cross-project nesting is not silently moved to another list')
        if row['Status']==b.config()['done_status'] and any(r['Status']!=b.config()['done_status'] for r in rows if sid(r['url']) in model['children'][key]):
            raise Blocked('Notion parent Done with incomplete children cannot be mirrored without native cascade')
        if actual[key]['parent']!=parent:
            operations.append({'source_id':key,'target_id':targets[key]['id'],'target_url':targets[key]['url'],
                'field':'parent_url','before':targets[actual[key]['parent']]['url'] if actual[key]['parent'] else None,
                'after':targets[parent]['url'] if parent else None})
    # Parent edges are changed before child edges; stable IDs break sort ties.
    def depth(key):
        n=0
        while model['parents'][key] is not None: n+=1;key=model['parents'][key]
        return n
    operations.sort(key=lambda v:(depth(v['source_id']),v['source_id']))
    return {'state':'TREE_PLANNED' if operations else 'TREE_VERIFIED','model':model,'actual':actual,
            'targets':{key:{'id':task['id'],'url':task['url']} for key,task in targets.items()},
            'observed_at':{key:observations[task['id']].get('observed_at') for key,task in targets.items()},
            'operations':operations,'execution':'one identity-bound native_feature intent per edge; refetch full tree between edges',
            'cascade_write_allowed':False,'completion_writeback':'ordinary tasks only; hierarchical completion remains Notion-owned'}


def setup(db):
    db.execute('CREATE TABLE IF NOT EXISTS tree_batches (id TEXT PRIMARY KEY, plan TEXT NOT NULL, progress TEXT NOT NULL)')


def register_batch(b,value):
    from bridge import Blocked,encoded
    setup(b.db)
    if b.status()['pending']: raise Blocked('settle pending intent before a new tree batch')
    identifier=str(uuid.uuid4())
    value={**value,'edge_bindings':{}}
    b.db.execute('INSERT INTO tree_batches VALUES(?,?,?)',(identifier,encoded(value),encoded({})))
    return {'batch_id':identifier,**value}


def batch_state(b,batch_id):
    from bridge import Blocked
    row=b.db.execute('SELECT plan,progress FROM tree_batches WHERE id=?',(batch_id,)).fetchone()
    if not row: raise Blocked('unknown tree batch')
    plan=json.loads(row[0]);progress=json.loads(row[1])
    if not isinstance(plan.get('edge_bindings'),dict):
        raise Blocked('legacy tree batch has no operation binding; preserve evidence without inferring one')
    return plan,progress


def _batch_edge(b,batch_id,index):
    from bridge import Blocked
    plan,progress=batch_state(b,batch_id)
    if type(index)!=int or not 0<=index<len(plan['operations']): raise Blocked('tree edge index outside batch')
    return plan,progress,plan['operations'][index]


def _edge_binding(batch_id,index,edge):
    from bridge import encoded
    return {'batch_id':batch_id,'index':index,'edge_sha256':hashlib.sha256(encoded(edge).encode()).hexdigest()}


def _matches_edge(op,edge):
    """Both pre-state and effect must describe this one exact hierarchy edge."""
    from bridge import Blocked
    desired=op['desired'];target=op['target_before'] or {}
    before=desired.get('before',{});ui=target.get('_ui',{}).get('properties',{})
    if (set(edge)!={'source_id','target_id','target_url','field','before','after'} or edge['field']!='parent_url'
        or op['kind']!='native_feature' or op['source_id']!=edge['source_id']
        or op['source'].get('url')!=edge['target_url']
        or target.get('id')!=edge['target_id'] or target.get('url')!=edge['target_url']
        or desired.get('fields')!={'parent_url':edge['after']}
        or desired.get('wanted')!={'parent_url':edge['after']}
        or 'parent_url' not in before or before['parent_url']!=edge['before']
        or 'parent_url' not in ui or ui['parent_url']!=edge['before']):
        raise Blocked('tree operation does not match exact source, target and parent before/after')


def bind_edge(b,operation_id,batch_id,index):
    """Called immediately after native intent INSERT, in the same transaction."""
    from bridge import Blocked,encoded
    if not b.db.in_transaction: raise Blocked('tree binding requires the native intent creation transaction')
    plan,progress,edge=_batch_edge(b,batch_id,index);op=b.operation(operation_id)
    if op['state']!='prepared' or op['dispatched']:
        raise Blocked('only a newly prepared undispatched tree operation can be bound')
    _matches_edge(op,edge)
    binding=_edge_binding(batch_id,index,edge)
    saved={**binding,'operation_id':operation_id}
    if str(index) in progress or (op['desired'].get('tree_binding') not in (None,binding)):
        raise Blocked('tree operation already belongs to another edge or has been acknowledged')
    if plan['edge_bindings'].get(str(index)) not in (None,saved):
        raise Blocked('tree edge already belongs to another operation')
    plan['edge_bindings'][str(index)]=saved
    b.db.execute('UPDATE operations SET desired=? WHERE id=?',(encoded({**op['desired'],'tree_binding':binding}),operation_id))
    b.db.execute('UPDATE tree_batches SET plan=? WHERE id=?',(encoded(plan),batch_id))
    return binding


def verify_batch_readback(b,batch_id,saved,observed,progress):
    from bridge import Blocked,sid
    from recovery_evidence import timestamp
    def canonical(model):
        if not isinstance(model,dict) or not all(isinstance(model.get(k),dict) for k in ('parents','children')):
            raise Blocked('complete task tree model required')
        return {'parents':model['parents'],'children':{key:sorted(value) for key,value in model['children'].items()},
                'roots':sorted(model.get('roots',[]))}
    if (not isinstance(observed,dict) or not isinstance(saved.get('targets'),dict)
        or observed.get('targets')!=saved['targets'] or canonical(observed.get('model'))!=canonical(saved.get('model'))):
        raise Blocked('fresh whole-tree readback must retain the original source scope, targets and Notion structure')
    keys=set(saved['targets']);actual=observed.get('actual');times=observed.get('observed_at')
    if (not isinstance(actual,dict) or set(actual)!=keys or not isinstance(times,dict) or set(times)!=keys
        or keys!=set(saved['model']['parents']) or keys!=set(saved['model']['children'])):
        raise Blocked('independent topology and observation times required for every original tree node')
    expected_indices={str(index) for index in range(len(saved['operations']))}
    if not set(progress).issubset(expected_indices): raise Blocked('tree progress has an invalid edge index')
    issued=[]
    for index,operation_id in progress.items():
        edge=saved['operations'][int(index)];op=b.operation(operation_id)
        binding=_edge_binding(batch_id,int(index),edge)
        if (op['state']!='verified' or op['dispatched']!=1 or op['desired'].get('tree_binding')!=binding
            or saved['edge_bindings'].get(index)!={**binding,'operation_id':operation_id}):
            raise Blocked('tree progress lost its bound verified operation')
        _matches_edge(op,edge)
        parent=sid(edge['after']) if edge['after'] is not None else None
        if actual[edge['source_id']].get('parent')!=parent:
            raise Blocked('acknowledged parent edge is absent from the current independent whole-tree readback')
        issued.append(timestamp(json.loads(op['receipt'] or '{}').get('issued_at')))
    if issued and any(timestamp(value)<=max(issued) for value in times.values()):
        raise Blocked('whole-tree observations must follow every acknowledged edge dispatch')
    complete=set(progress)==expected_indices
    if complete:
        desired=saved['model']
        expected={key:{'parent':desired['parents'][key],'children':sorted(desired['children'][key])} for key in keys}
        current={key:{'parent':value.get('parent'),'children':sorted(value.get('children',[]))} for key,value in actual.items()}
        if observed.get('state')!='TREE_VERIFIED' or observed.get('operations')!=[] or current!=expected:
            raise Blocked('tree batch cannot complete until independent whole-tree topology matches its original target')
    return complete


def acknowledge(b,batch_id,index,operation_id,observed_model=None):
    from bridge import Blocked,encoded
    setup(b.db)
    with b.transaction():
        plan,progress,edge=_batch_edge(b,batch_id,index);op=b.operation(operation_id)
        binding=_edge_binding(batch_id,index,edge)
        if (op['state']!='verified' or op['dispatched']!=1
            or op['desired'].get('tree_binding')!=binding
            or plan['edge_bindings'].get(str(index))!={**binding,'operation_id':operation_id}
            or progress.get(str(index)) not in (None,operation_id)):
            raise Blocked('tree acknowledgement requires this batch edge\'s bound verified operation')
        _matches_edge(op,edge)
        progress[str(index)]=operation_id
        complete=verify_batch_readback(b,batch_id,plan,observed_model,progress)
        plan['last_readback']=observed_model
        b.db.execute('UPDATE tree_batches SET plan=? WHERE id=?',(encoded(plan),batch_id))
        b.db.execute('UPDATE tree_batches SET progress=? WHERE id=?',(encoded(progress),batch_id))
    return {'state':'TREE_BATCH_COMPLETE' if complete else 'TREE_BATCH_PENDING','batch_id':batch_id,'verified':progress}


def cascade_plan(b,rows,schema,snapshots,parent_property,children_property,root_id,ui):
    from bridge import Blocked,encoded,sid
    import native_features
    model=plan(b,rows,schema,snapshots,parent_property,children_property)
    if model['operations'] or root_id not in model['model']['roots']: raise Blocked('complete a verified original root only after all structural edges converge')
    selected=set()
    def visit(key):
        selected.add(key)
        for child in model['model']['children'][key]: visit(child)
    visit(root_id)
    sources={sid(r['url']):r for r in rows if sid(r['url']) in selected}
    if any(r['Status']!=b.config()['done_status'] for r in sources.values()):
        raise Blocked('every affected Notion task must already be Done; no native cascade may complete unfinished business')
    targets={key:snapshots[key]['tasks'][0] for key in selected}
    if any(task.get('recurrence') for task in targets.values()): raise Blocked('repeating task trees require a separately verified series-tree model')
    root=targets[root_id]
    actual=native_features.ui_evidence(ui,None,root_id,root)
    if actual!={'completed':root['completed']}: raise Blocked('exact root completion pre-state required')
    with b.transaction():
        if b.status()['pending']: raise Blocked('pending intent before tree completion')
        identifier=str(uuid.uuid4())
        before={**root,'_tree':{key:{'task':targets[key],'media':snapshots[key]['media'][targets[key]['id']]} for key in selected},'_ui':ui}
        desired={'completed':True,'model':model['model'],'root_id':root_id}
        b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) VALUES(?,?,?,?,?,?,'prepared')",
                     (identifier,root_id,'tree_cascade',encoded(sources),encoded(desired),encoded(before)))
    return {'state':'PLANNED','operation':b.operation(identifier)}


def cascade_apply(b,operation_id,rows,snapshots,ui):
    from bridge import Blocked,encoded,sid
    import native_features,media
    op=b.operation(operation_id)
    sources={sid(r['url']):r for r in rows if sid(r['url']) in op['source']}
    if op['kind']!='tree_cascade' or op['state']!='prepared' or op['dispatched'] or sources!=op['source']:
        raise Blocked('tree source changed or cascade already issued')
    before=op['target_before'];root={k:v for k,v in before.items() if not k.startswith('_')}
    for key,item in before['_tree'].items():
        task=b.targets(snapshots[key]).get(item['task']['id'])
        if task!=item['task'] or media.read_media(snapshots[key],task['id'])!=media.observation(item['media'],task['id']):
            raise Blocked('tree node changed before cascade')
    native_topology({v['task']['id']:snapshots[key]['media'][v['task']['id']] for key,v in before['_tree'].items()},
                    {key:v['task'] for key,v in before['_tree'].items()})
    if native_features.ui_evidence(ui,None,op['source_id'],root)!=before['_ui']['properties']:
        raise Blocked('root UI changed')
    issued=datetime.now(timezone.utc).isoformat()
    request={'operation_id':op['id'],'source_id':op['source_id'],'target_id':root['id'],'target_url':root['url'],
             'steps':[{'field':'completed','before':root['completed'],'after':True}],
             'affected_ids':[v['task']['id'] for v in before['_tree'].values()],'no_replay':True}
    with b.transaction():
        current=b.operation(operation_id)
        if current['state']!='prepared' or current['dispatched']: raise Blocked('cascade already issued')
        b.db.execute("UPDATE operations SET state='unknown',dispatched=1,receipt=? WHERE id=?",
                     (encoded({'ui_request':request,'issued_at':issued}),op['id']))
    return {'state':'APPLE_UI_REQUIRED','execution_request':request}


def cascade_settle(b,operation_id,rows,snapshots,ui):
    from bridge import Blocked,encoded,sid
    import native_features,media,reconciliation
    op=b.operation(operation_id);before=op['target_before']
    sources={sid(r['url']):r for r in rows if sid(r['url']) in op['source']}
    if op['kind']!='tree_cascade' or op['state']!='unknown' or not op['dispatched'] or sources!=op['source']:
        raise Blocked('issued cascade and unchanged full source tree required')
    targets={};observations={}
    for key,item in before['_tree'].items():
        task=b.targets(snapshots[key]).get(item['task']['id'])
        protected=(set(task or {})|set(item['task']))-{'completed','completion_date','modification_date','alarms','remind_me_date'}
        if not task or not task['completed'] or any(task.get(k)!=item['task'].get(k) for k in protected) or media.read_media(snapshots[key],task['id'])!=media.observation(item['media'],task['id']):
            raise Blocked('cascade incomplete or changed protected fields; keep original unknown intent')
        geos=lambda t:[a for a in t.get('alarms',[]) if a.get('geofence')]
        times=lambda t:[a for a in t.get('alarms',[]) if not a.get('geofence')]
        if geos(task)!=geos(item['task']) or any(a not in times(item['task']) for a in times(task)):
            raise Blocked('cascade changed location triggers or introduced unrelated time alarms')
        targets[key]=task;observations[task['id']]=snapshots[key]['media'][task['id']]
    structure=native_topology(observations,targets)
    for key,value in structure.items():
        if value['parent']!=op['desired']['model']['parents'][key] or sorted(value['children'])!=sorted(op['desired']['model']['children'][key]):
            raise Blocked('cascade changed native structure')
    receipt=json.loads(op['receipt']);root=targets[op['source_id']]
    if native_features.ui_evidence(ui,op['id'],op['source_id'],root,receipt['issued_at'])!={'completed':True}:
        raise Blocked('root completion UI evidence differs')
    with b.transaction():
        for key,task in targets.items():
            b.db.execute('UPDATE pairs SET source=?,target=? WHERE source_id=?',(encoded(sources[key]),encoded(task),key))
            reconciliation.remember(b,sources[key],task,observations[task['id']],('completion',))
        receipt['tree_readback']=targets;receipt['ui_readback']=ui
        b.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?",(encoded(receipt),op['id']))
    return {'state':'TREE_COMPLETED','operation_id':op['id'],'affected_ids':[t['id'] for t in targets.values()]}
