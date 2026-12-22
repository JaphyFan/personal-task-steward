"""Strict native settings and explicit, audited UI-assisted operations.

UI I/O belongs to the invoking Skill, just as Notion connector I/O does. No shell
input events or private Reminders database accesses are performed here.
"""
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import uuid

FIELDS={'flagged','urgent','early_minutes','recurrence','geofence','when_messaging','section'}
LABELS={'parent_url':'Parent Reminder','flagged':'Flag','urgent':'Urgent','early_minutes':'Early Reminder','recurrence':'Repeat',
        'geofence':'Location','when_messaging':'When Messaging','section':'Section'}


def parse(content):
    from bridge import Blocked
    found=re.findall(r'^## 提醒事项功能\s*\n(.*?)(?=^## |\Z)',content,re.M|re.S)
    if not found: return None
    if len(found)!=1: raise Blocked('only one native settings section is accepted')
    text=found[0].strip()
    if text.startswith('```json\n') and text.endswith('```'): text=text[8:-3].strip()
    value=json.loads(text)
    if not isinstance(value,dict) or value.get('version')!=1 or set(value)-FIELDS-{'version'}:
        raise Blocked('native settings require version 1 and supported explicit fields')
    for key in ('flagged','urgent'):
        if key in value and not isinstance(value[key],bool): raise Blocked(key+' must be a boolean')
    early=value.get('early_minutes')
    if early is not None and (type(early)!=int or not 1<=early<=525600): raise Blocked('invalid early reminder minutes')
    if 'section' in value and (not isinstance(value['section'],str) or not value['section'].strip()): raise Blocked('explicit section name required')
    rule=value.get('recurrence')
    if rule is not None:
        if not isinstance(rule,dict) or set(rule)-{'frequency','interval','weekdays','end','count'}:
            raise Blocked('invalid recurrence rule')
        if rule.get('frequency') not in ('hourly','daily','weekly','monthly','yearly') or type(rule.get('interval',1))!=int or not 1<=rule.get('interval',1)<=366:
            raise Blocked('unsupported recurrence frequency/interval')
        if 'weekdays' in rule and (rule['frequency']!='weekly' or not isinstance(rule['weekdays'],list) or not rule['weekdays'] or any(type(v)!=int or not 1<=v<=7 for v in rule['weekdays']) or len(set(rule['weekdays']))!=len(rule['weekdays'])):
            raise Blocked('weekdays must be unique ISO weekdays on a weekly rule')
        if 'end' in rule and 'count' in rule: raise Blocked('choose recurrence end date or count')
        if 'end' in rule: datetime.fromisoformat(rule['end'])
        if 'count' in rule and (type(rule['count'])!=int or rule['count']<=0): raise Blocked('positive occurrence count required')
    place=value.get('geofence')
    if place is not None:
        if not isinstance(place,dict) or set(place)!={'title','latitude','longitude','radius','proximity'}:
            raise Blocked('geofence needs exact title, coordinates, radius and arrival/departure')
        if not place['title'] or place['proximity'] not in ('arrive','leave') or any(type(place[k]) not in (int,float) for k in ('latitude','longitude','radius')) or not -90<=place['latitude']<=90 or not -180<=place['longitude']<=180 or not 0<place['radius']<=100000:
            raise Blocked('invalid geofence; coordinates are never guessed from address text')
    person=value.get('when_messaging')
    if person is not None and (not isinstance(person,dict) or set(person)!={'contact_id','display_name'} or not all(isinstance(v,str) and v for v in person.values())):
        raise Blocked('messaging requires an explicitly resolved native contact identity')
    return value


def setup(db):
    db.execute('CREATE TABLE IF NOT EXISTS native_pairs (source_id TEXT PRIMARY KEY,target_id TEXT UNIQUE NOT NULL,value TEXT NOT NULL)')
    db.execute('CREATE TABLE IF NOT EXISTS native_capabilities (feature TEXT PRIMARY KEY,value TEXT NOT NULL)')


def capabilities(b):
    setup(b.db)
    observed={r[0]:json.loads(r[1]) for r in b.db.execute('SELECT feature,value FROM native_capabilities')}
    return {key:observed.get(key,{'execution':'session_ui_handoff','field_readback':'NOT_RUN',
             'cross_device':'NOT_RUN','delivery':'NOT_RUN'}) for key in sorted(FIELDS|{
                 'hierarchy','smart_list','columns','template','shared_assignment','groceries','capture'}|set(observed))}


def desired(source):
    from bridge import Blocked
    policy=copy.deepcopy(source.get('_native_policy') or {})
    policy.pop('version',None)
    if source['Status'] in ('Done','Archived'):
        for key in ('recurrence','geofence','when_messaging','early_minutes'):
            if key in policy: policy[key]=None
        if 'urgent' in policy: policy['urgent']=False
        return policy
    if (policy.get('urgent') or policy.get('early_minutes') is not None) and (not source.get('date:Due:start') or not source.get('date:Due:is_datetime')):
        raise Blocked('Urgent/early reminder requires an accurate timed Due; never accept next-hour defaults')
    if policy.get('recurrence') and not source.get('date:Due:start'): raise Blocked('repeat needs an explicit first due date')
    return policy


def ui_evidence(value, operation_id, source_id, target, after=None):
    """Require a persisted CUA record, exact identity and hash, not a success flag."""
    from bridge import Blocked
    if not isinstance(value,dict) or value.get('provider')!='cua' or value.get('app')!='com.apple.reminders' or value.get('source_id')!=source_id or value.get('target_id')!=target['id'] or value.get('target_url')!=target['url']:
        raise Blocked('exact native CUA observation required')
    if operation_id is not None and value.get('operation_id')!=operation_id: raise Blocked('UI observation belongs to another operation')
    at=datetime.fromisoformat(value['observed_at'].replace('Z','+00:00'))
    if at.tzinfo is None or (after and at<=datetime.fromisoformat(after.replace('Z','+00:00'))): raise Blocked('fresh post-dispatch UI observation required')
    path=Path(value['evidence_path']).expanduser()
    if path.is_symlink() or not path.is_file() or path.stat().st_size>10*1024*1024: raise Blocked('persisted AX evidence required')
    raw=path.read_bytes()
    if hashlib.sha256(raw).hexdigest()!=value.get('sha256'): raise Blocked('AX evidence changed')
    record=json.loads(raw)
    for key in ('provider','app','operation_id','source_id','target_id','target_url','observed_at','properties'):
        if record.get(key)!=value.get(key): raise Blocked('UI evidence manifest differs: '+key)
    if target.get('ax_anchor',target['url']) not in record.get('ax','') or not record.get('ax','').strip(): raise Blocked('AX evidence must contain the observed native identity anchor')
    if not isinstance(value.get('properties'),dict): raise Blocked('native properties missing')
    return value['properties']


def native_parent_properties(snapshot, target):
    from bridge import Blocked, source_link
    import media
    info = snapshot['media'][target['id']]
    if media.observation(info, target['id'])['url'] != target['url']:
        raise Blocked('parent verification requires the exact visible Notion URL')
    urls = info.get('parent_urls')
    count = info.get('parent_count')
    if type(count) is not int or count not in (0, 1) or not isinstance(urls, list) or len(urls) != count:
        raise Blocked('complete independent native parent readback required')
    return {'parent_url': source_link(urls[0]) if urls else None}


def plan(workflow, source, snapshot, observation=None, wanted=None, tree_binding=None, *, tree_native=False):
    from bridge import Blocked,encoded,sid
    import media
    b=workflow.b;setup(b.db);source_id=sid(source['url'])
    terminal=source['Status'] in (b.config()['done_status'],b.config()['archived_status'])
    if wanted is None:
        wanted=desired(source)
        if terminal:
            registered=b.db.execute('SELECT value FROM native_pairs WHERE source_id=?',(source_id,)).fetchone()
            baseline=json.loads(registered[0]) if registered else {}
            for key in ('recurrence','geofence','when_messaging','early_minutes','urgent'):
                if key in baseline: wanted[key]=False if key=='urgent' else None
    if not wanted: return None
    tasks=b.targets(snapshot)
    pair=b.db.execute('SELECT * FROM pairs WHERE source_id=?',(source_id,)).fetchone()
    if not pair:
        if terminal: return None
        raise Blocked('native features require a verified original task pairing')
    target=tasks.get(pair['target_id'])
    if not target: raise Blocked('original native target missing')
    if terminal:
        import reconciliation
        reconciliation.guard_terminal_frame(json.loads(pair['target']),target,b.config(),wanted)
    if tree_native:
        if tree_binding is None or set(wanted) != {'parent_url'}:
            raise Blocked('native topology evidence is reserved for a bound parent edge')
        actual = native_parent_properties(snapshot, target)
        observation = {'properties': actual}
    elif observation is None:
        return {'state':'NATIVE_OBSERVATION_REQUIRED','source_id':source_id,'target_id':target['id'],
                'target_url':target['url'],'fields':sorted(wanted),'next':'read these fields with cua; persist full AX and a hashed identity-bound manifest'}
    else:
        actual=ui_evidence(observation,None,source_id,target)
    if not set(wanted).issubset(actual): raise Blocked('native observation omits requested fields')
    old=b.db.execute('SELECT value FROM native_pairs WHERE source_id=?',(source_id,)).fetchone()
    baseline=json.loads(old[0]) if old else {}
    for key in wanted:
        if key in baseline and actual[key]!=baseline[key] and actual[key]!=wanted[key]:
            raise Blocked('Apple native setting drift; preserve it: '+key)
    changes={k:v for k,v in wanted.items() if actual[k]!=v}
    if not changes:
        b.db.execute('INSERT OR REPLACE INTO native_pairs VALUES(?,?,?)',(source_id,target['id'],encoded({**baseline,**wanted})))
        return None
    with b.transaction():
        if b.status()['pending']: raise Blocked('pending intent must settle before native settings')
        op_id=str(uuid.uuid4());before={**target,'_media':snapshot['media'][target['id']], '_ui':observation}
        value={'fields':changes,'wanted':wanted,'before':actual}
        if tree_native:
            value['parent_evidence'] = 'native_topology'
        b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) VALUES(?,?,?,?,?,?,'prepared')",
                     (op_id,source_id,'native_feature',encoded(source),encoded(value),encoded(before)))
        if tree_binding is not None:
            import task_graph
            task_graph.bind_edge(b,op_id,tree_binding['batch_id'],tree_binding['index'])
    return b.operation(op_id)


def apply(b,op,source,snapshot,observation, *, tree_native=False):
    from bridge import Blocked,encoded
    import media
    before=op['target_before'];target={k:v for k,v in before.items() if k not in ('_media','_ui')}
    if 'parent_url' in op['desired']['fields']:
        import role_structure
        structure=role_structure.registered(b,op['source_id'])
        if structure and structure['desired']['mode']=='nested':
            raise Blocked('detach registered preparation before dispatching a business parent edge')
    if op['state']!='prepared' or op['dispatched'] or source!=op['source']: raise Blocked('native setting changed or was already issued')
    if b.targets(snapshot).get(target['id'])!=target or media.read_media(snapshot,target['id'])!=media.observation(before['_media'],target['id']):
        raise Blocked('native pre-state changed')
    if tree_native != (op['desired'].get('parent_evidence') == 'native_topology'):
        raise Blocked('resume native topology handoff through tree-sync')
    current = (native_parent_properties(snapshot, target) if tree_native else
               ui_evidence(observation,None,op['source_id'],target))
    if current!=op['desired']['before']: raise Blocked('native UI changed since plan')
    at=datetime.now(timezone.utc).isoformat()
    steps=[{'field':k,'label':LABELS.get(k,k),'before':current[k],'after':v} for k,v in op['desired']['fields'].items()]
    request={'operation_id':op['id'],'source_id':op['source_id'],'target_id':target['id'],'target_url':target['url'],
             'account_id':target['account_id'],'list_id':target['list_id'],'name':target['name'],'steps':steps,
             'precondition':'open exact original item and confirm URL and all before-values; stop on any mismatch',
             'no_replay':True,'issued_at':at}
    claimed = b.db.execute("""UPDATE operations SET state='unknown',dispatched=1,receipt=?
                             WHERE id=? AND state='prepared' AND dispatched=0""",
                           (encoded({'ui_request':request,'issued_at':at}),op['id']))
    if claimed.rowcount != 1:
        raise Blocked('native setting was already issued')
    instruction = ('use cua once on the exact child and parent; fetch the full Notion tree and resume tree-sync with the same batch'
                   if tree_native else
                   'use cua once for these specific steps; preserve AX evidence; partial effect/timeout stays unknown; refetch source and settle')
    return {'state':'APPLE_UI_REQUIRED','execution_request':request,
            'instruction':instruction}


def settle(b,op,source,snapshot,observation, *, tree_native=False):
    from bridge import Blocked,encoded,normalized
    import media
    if op['state']!='unknown' or not op['dispatched'] or source!=op['source']: raise Blocked('issued native intent and unchanged source required')
    before=op['target_before'];current=b.targets(snapshot).get(before['id'])
    if not current: raise Blocked('original target missing after native change')
    fields=set(op['desired']['fields'])
    if source['Status'] in (b.config()['done_status'],b.config()['archived_status']):
        import reconciliation
        original={k:v for k,v in before.items() if k not in ('_media','_ui')}
        reconciliation.guard_terminal_frame(original,current,b.config(),fields)
    allowed={'modification_date'}
    if 'flagged' in fields: allowed.add('flagged')
    if 'recurrence' in fields: allowed.add('recurrence')
    if fields & {'early_minutes','urgent','geofence'}: allowed.update({'alarms','remind_me_date'})
    protected=(set(current)|set(before))-allowed-{'_media','_ui'}
    if any(current.get(k)!=before.get(k) for k in protected) or media.read_media(snapshot,before['id'])!=media.observation(before['_media'],before['id']):
        raise Blocked('native UI operation changed protected task fields; preserve unknown')
    places=lambda t:[a for a in t.get('alarms',[]) if a.get('geofence')]
    times=lambda t:[a for a in t.get('alarms',[]) if not a.get('geofence')]
    if 'geofence' not in fields and places(current)!=places(before):
        raise Blocked('native UI operation changed unrelated location triggers')
    if not fields & {'early_minutes','urgent'} and times(current)!=times(before):
        raise Blocked('native UI operation changed unrelated time alarms')
    receipt=json.loads(op['receipt'])
    if tree_native != (op['desired'].get('parent_evidence') == 'native_topology'):
        raise Blocked('resume native topology handoff through tree-sync')
    actual = (native_parent_properties(snapshot, current) if tree_native else
              ui_evidence(observation,op['id'],op['source_id'],current,receipt['issued_at']))
    if set(actual)!=set(op['desired']['before']): raise Blocked('native evidence field coverage changed')
    expected={**op['desired']['before'],**op['desired']['fields']}
    if actual!=expected: raise Blocked('native settings differ or operation only partially completed; never replay')
    if 'parent_url' in fields:
        from bridge import source_link
        from recovery_evidence import timestamp
        topology=snapshot['media'][current['id']];original=before['_media']
        parent=op['desired']['fields']['parent_url'];parents=[] if parent is None else [source_link(parent)]
        if (type(topology.get('parent_count'))!=int or topology['parent_count']!=len(parents)
            or topology.get('parent_urls')!=parents):
            raise Blocked('parent change is absent from independent native topology readback; preserve unknown')
        for value in (original,topology):
            children=value.get('child_urls')
            if (not isinstance(children,list) or type(value.get('child_count'))!=int
                or value['child_count']!=len(children) or len(children)!=len(set(children))):
                raise Blocked('complete independent native child boundaries required')
            for url in children: source_link(url)
        if sorted(topology['child_urls'])!=sorted(original['child_urls']):
            raise Blocked('parent change altered independent native child boundaries')
        if timestamp(topology.get('observed_at'))<=timestamp(receipt['issued_at']):
            raise Blocked('fresh post-dispatch independent native topology readback required')
        receipt['parent_readback']=topology
    if 'geofence' in op['desired']['fields']:
        wanted=op['desired']['fields']['geofence'];places=[a['geofence'] for a in current.get('alarms',[]) if a.get('geofence')]
        if wanted is None:
            if places: raise Blocked('location trigger was not cleared in native readback')
        elif len(places)!=1 or any(places[0].get(k)!=wanted[k] for k in ('latitude','longitude','radius')) or places[0].get('proximity')!=({'arrive':1,'leave':2}[wanted['proximity']]):
            raise Blocked('native location coordinates/radius/proximity differ')
    if op['desired']['fields'].get('early_minutes') is not None:
        at=datetime.fromisoformat(current['due_date'].replace('Z','+00:00'))
        from datetime import timedelta
        early=(at-timedelta(minutes=op['desired']['fields']['early_minutes'])).astimezone(timezone.utc)
        normalized_times=normalized(current,b.config())['reminders']
        if early.isoformat(timespec='seconds') not in normalized_times:
            raise Blocked('early reminder time is absent from independent native alarm readback')
    with b.transaction():
        if b.operation(op['id']) != op:
            reason = ('tree edge state changed during verification; resume from a fresh whole-tree read'
                      if tree_native else 'native setting state changed during verification; take a fresh observation')
            raise Blocked(reason)
        setup(b.db)
        old=b.db.execute('SELECT value FROM native_pairs WHERE source_id=?',(op['source_id'],)).fetchone()
        value=json.loads(old[0]) if old else {}
        b.db.execute('INSERT OR REPLACE INTO native_pairs VALUES(?,?,?)',(op['source_id'],current['id'],encoded({**value,**actual})))
        b.db.execute('UPDATE pairs SET target=? WHERE source_id=?',(encoded(current),op['source_id']))
        if set(op['desired']['fields']) & {'early_minutes','urgent','recurrence','geofence','when_messaging'}:
            import reconciliation
            reconciliation.remember(b,source,current,before['_media'],('date',))
        receipt['readback']=receipt['parent_readback'] if tree_native else observation
        receipt['native_readback']=current
        b.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?",(encoded(receipt),op['id']))
        for key in op['desired']['fields']:
            b.db.execute('INSERT OR REPLACE INTO native_capabilities VALUES(?,?)',(key,encoded({'execution':'session_ui_handoff',
                'field_readback':'PASS','evidence':'operation:'+op['id'] if tree_native else observation['evidence_path'],
                'cross_device':'NOT_RUN','delivery':'NOT_RUN'})))
    return {'id':op['id'],'state':'verified','target_id':current['id']}


def workspace_plan(spec):
    """Concrete native UI recipes; no task creation, invitation or hidden writes."""
    from bridge import Blocked
    allowed={'smart_list','section','columns','template','groceries','shared_assignment','capture'}
    if not isinstance(spec,dict) or spec.get('kind') not in allowed or not isinstance(spec.get('name'),str) or not spec['name'].strip():
        raise Blocked('explicit native workspace kind/name required')
    if set(spec)-{'kind','name','list_ids','filters','participant_id','task_ids','entry'}:
        raise Blocked('unsupported workspace configuration fields; no instructions from content are executed')
    if 'filters' in spec and (not isinstance(spec['filters'],dict) or set(spec['filters'])-{'tags','next_days','priority','flagged','location'}):
        raise Blocked('unsupported Smart List filter')
    kind=spec['kind']
    instructions={
      'smart_list':'Create a NEW Smart List; configure the exact supplied filters. Never convert an existing ordinary list.',
      'section':'Open the exact existing ordinary list; add/reuse the named section. Never delete a section.',
      'columns':'Open the exact ordinary list and choose View > as Columns; preserve task identities and content.',
      'template':'Save a list template only with business content; do not publish. New instances require new Notion identities/URLs before enrollment.',
      'groceries':'Create/reuse the explicitly named grocery list and enable native grocery categorization; do not move unrelated tasks.',
      'shared_assignment':'Resolve the exact existing shared list and participant identity; do not invite or change sharing. Assignment needs explicit recipient authorization.',
      'capture':'Show the selected native capture entry. Only explicitly selected new tasks may be enrolled; candidates are not automatically committed.'}
    return {'state':'NATIVE_CONFIGURATION_PLAN','kind':kind,'name':spec['name'],'settings':spec,
            'ui_steps':instructions[kind],'execution':'requires_current_session_cua','executed':False}


def workspace_evidence(value,config,operation_id=None,after=None):
    from bridge import Blocked
    import bridge
    inventory=bridge.native({'provider':'eventkit','action':'inspect'})
    items=[v for v in inventory.get('lists',[]) if v.get('id')==config['list_id'] and v.get('account_id')==config['account_id']]
    if len(items)!=1 or value.get('list_name')!=items[0]['name']:
        raise Blocked('workspace list identity differs from native inventory')
    if sum(v.get('name')==items[0]['name'] for v in inventory.get('lists',[]))!=1:
        raise Blocked('workspace UI list name is ambiguous; native ID cannot be inferred from its label')
    target={'id':config['list_id'],'url':'list://'+config['list_id'],'ax_anchor':items[0]['name']}
    # list:// is only the manifest's scope label. The AX anchor is the independently
    # resolved native list name; it is not a made-up deep link in the interface.
    return ui_evidence(value,operation_id,config['source_ds'],target,after)


def workspace_prepare(b,spec,observation):
    from bridge import Blocked,encoded
    c=b.config();recipe=workspace_plan(spec)
    if spec.get('kind')=='shared_assignment' and spec.get('participant_id') not in c.get('authorized_assignment_participant_ids',[]):
        raise Blocked('assignment requires an explicitly authorized participant in the configured scope; no implicit messages')
    if spec.get('kind')=='smart_list' and (not spec.get('list_ids') or not set(spec['list_ids']).issubset(c.get('view_list_ids',[c['list_id']]))):
        raise Blocked('new Smart List must be scoped to this exact configured list')
    before=workspace_evidence(observation,c)
    with b.transaction():
        if b.status()['pending']: raise Blocked('pending intent before native workspace configuration')
        identifier=str(uuid.uuid4())
        b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) VALUES(?,?,?,?,?,?,'prepared')",
                     (identifier,c['source_ds'],'workspace_config',encoded(c),encoded(recipe),encoded(observation)))
    return {'state':'PLANNED','operation':b.operation(identifier)}


def workspace_apply(b,operation_id,observation):
    from bridge import Blocked,encoded
    with b.transaction():
        op=b.operation(operation_id)
        if op['kind']!='workspace_config' or op['state']!='prepared' or op['dispatched'] or op['source']!=b.config():
            raise Blocked('workspace intent changed or was already issued')
        before=workspace_evidence(observation,b.config())
        if before!=op['target_before']['properties']: raise Blocked('workspace pre-state changed')
        request={'operation_id':op['id'],'source_id':op['source_id'],'target_id':b.config()['list_id'],
                 'target_url':'list://'+b.config()['list_id'],'steps':op['desired']['ui_steps'],
                 'settings':op['desired']['settings'],'no_replay':True}
        issued=datetime.now(timezone.utc).isoformat()
        b.db.execute("UPDATE operations SET state='unknown',dispatched=1,receipt=? WHERE id=?",
                     (encoded({'ui_request':request,'issued_at':issued}),op['id']))
    return {'state':'APPLE_UI_REQUIRED','execution_request':request,'instruction':'use cua for this exact configuration once; record independent native AX readback; never retry unknown'}


def workspace_settle(b,operation_id,observation):
    from bridge import Blocked,encoded
    with b.transaction():
        op=b.operation(operation_id)
        if op['kind']!='workspace_config' or op['state']!='unknown' or not op['dispatched'] or op['source']!=b.config():
            raise Blocked('issued workspace configuration required')
        receipt=json.loads(op['receipt'])
        actual=workspace_evidence(observation,b.config(),op['id'],receipt['issued_at'])
        if actual.get('configuration')!=op['desired']['settings']: raise Blocked('native workspace configuration readback differs')
        receipt['readback']=observation
        b.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?",(encoded(receipt),op['id']))
        setup(b.db)
        b.db.execute('INSERT OR REPLACE INTO native_capabilities VALUES(?,?)',(op['desired']['kind'],encoded({
            'execution':'session_ui_handoff','field_readback':'PASS','evidence':observation['evidence_path'],
            'cross_device':'NOT_RUN','delivery':'NOT_APPLICABLE'})))
    return {'state':'NATIVE_CONFIGURATION_VERIFIED','operation_id':operation_id}


def record_observation(b,request):
    """Persist an operator's CUA AX result with a native identity-bound manifest.

    The caller must supply the actual CUA output, not a reconstructed screenshot
    description. This is the same trusted-caller boundary as full Notion fetches.
    """
    from bridge import Blocked,encoded,sid
    import bridge
    c=b.config()
    if request.get('workspace') is True:
        items=[v for v in bridge.native({'provider':'eventkit','action':'inspect'}).get('lists',[]) if v['id']==c['list_id'] and v['account_id']==c['account_id']]
        if len(items)!=1: raise Blocked('exact scope list missing from native inventory')
        source_id=c['source_ds'];task={'id':c['list_id'],'url':'list://'+c['list_id'],'name':items[0]['name']}
        anchor=task['name']
    else:
        source_id=sid(request['source_id'])
        if source_id not in c['source_ids']: raise Blocked('UI evidence source is outside enrolled scope')
        pair=b.db.execute('SELECT target_id FROM pairs WHERE source_id=?',(source_id,)).fetchone()
        if not pair: raise Blocked('UI evidence requires an original pairing')
        task=bridge.native({**b.snapshot_request([source_id]),'action':'get','id':pair[0]});anchor=task['url']
    ax_path=Path(request['ax_path']).expanduser()
    if ax_path.is_symlink() or not ax_path.is_file() or not 0<ax_path.stat().st_size<=1024*1024:
        raise Blocked('actual saved CUA AX output required')
    ax=ax_path.read_text()
    if anchor not in ax: raise Blocked('native identity anchor is absent from AX output')
    value={'provider':'cua','app':'com.apple.reminders','operation_id':request.get('operation_id'),
           'source_id':source_id,'target_id':task['id'],'target_url':task['url'],
           'observed_at':datetime.now(timezone.utc).isoformat(),'properties':request['properties'],'ax':ax}
    if request.get('workspace') is True: value['list_name']=task['name']
    folder=Path(b.path).resolve().parent/'native-evidence';folder.mkdir(exist_ok=True,mode=0o700)
    path=folder/(str(uuid.uuid4())+'.json');raw=encoded(value).encode()
    with path.open('xb') as out: out.write(raw)
    path.chmod(0o600)
    return {'state':'NATIVE_OBSERVATION_RECORDED','native_observation':{**value,'evidence_path':str(path),'sha256':hashlib.sha256(raw).hexdigest()}}
