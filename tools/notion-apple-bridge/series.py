"""Stable series links and evidence-based occurrence accounting; no calendar guessing."""
from datetime import datetime, timezone, timedelta
import hashlib
import json
import re
import uuid


def setup(db):
    db.execute('CREATE TABLE IF NOT EXISTS series_events (source_id TEXT NOT NULL, occurrence_id TEXT NOT NULL, value TEXT NOT NULL, PRIMARY KEY(source_id,occurrence_id))')
    db.execute('CREATE TABLE IF NOT EXISTS series_targets (source_id TEXT NOT NULL,target_id TEXT NOT NULL,value TEXT NOT NULL,PRIMARY KEY(source_id,target_id))')


def fingerprint(value):
    from bridge import encoded
    return hashlib.sha256(encoded(dict(value)).encode()).hexdigest()


def precise(value):
    from bridge import Blocked
    if not isinstance(value,str): raise Blocked('precise native timestamp required')
    result=datetime.fromisoformat(value.replace('Z','+00:00'))
    if result.tzinfo is None: raise Blocked('native timestamp needs a time zone')
    return result


def source_ready(b,source,pair):
    from bridge import Blocked
    import reconciliation
    from trash_deletion import verified as verified_deletion
    if verified_deletion(b,pair['source_id']):
        raise Blocked('deleted series cannot start occurrence accounting for its old pairing')
    old=json.loads(pair['target']);rule=(source.get('_native_policy') or {}).get('recurrence')
    ui=b.db.execute('SELECT value FROM native_pairs WHERE source_id=?',(pair['source_id'],)).fetchone()
    if source['Status'] not in b.config()['active_statuses'] or not rule or not (old.get('recurrence') or ui and json.loads(ui[0]).get('recurrence')==rule):
        raise Blocked('active series with independently verified native recurrence required')
    common=reconciliation.baseline(b,pair)
    if common is None or any(reconciliation.source_values(source,b.config())[g]!=common['source'].get(g) for g in ('date','completion')):
        raise Blocked('Notion series schedule or completion changed; reconcile before binding the next occurrence')
    if (json.loads(pair['source']).get('_native_policy') or {}).get('recurrence')!=rule:
        raise Blocked('series rule changed; reconcile before occurrence accounting')


def check_successor(old,current,rule):
    from bridge import Blocked
    allowed={'id','external_id','creation_date','modification_date','completed','completion_date',
             'due_date','allday_due_date','due_components','start_date','alarms','remind_me_date'}
    if current.get('completed') or current.get('completion_date') or any(current.get(k)!=old.get(k) for k in (set(current)|set(old))-allowed):
        raise Blocked('generated instance differs beyond native identity/schedule progression')
    if current['id']==old['id'] and current.get('external_id')!=old.get('external_id'):
        raise Blocked('active original external identity changed')
    if precise(current.get('due_date'))<=precise(old.get('due_date')):
        raise Blocked('generated occurrence did not advance its due date')
    date_keys={'year','month','day'}|({'hour'} if rule['frequency']=='hourly' else set())
    parts=lambda t:{k:v for k,v in (t.get('due_components') or {}).items() if k not in date_keys}
    if parts(current)!=parts(old): raise Blocked('generated instance changed native time semantics')
    if bool(old.get('start_date'))!=bool(current.get('start_date')) or old.get('start_date') and precise(old['start_date'])-precise(old['due_date'])!=precise(current['start_date'])-precise(current['due_date']):
        raise Blocked('start and Due did not advance together')
    places=lambda t:[a for a in t.get('alarms',[]) if a.get('geofence')]
    if places(old)!=places(current): raise Blocked('generated instance changed a location trigger')
    def offsets(t):
        result=[]
        for alarm in t.get('alarms',[]):
            if alarm.get('geofence'): continue
            at=precise(alarm['absolute']) if alarm.get('absolute') else precise(t.get('start_date'))+timedelta(seconds=alarm['relative'])
            result.append(((at-precise(t['due_date'])).total_seconds(),json.dumps({k:v for k,v in alarm.items() if k not in ('absolute','relative')},sort_keys=True)))
        return sorted(result)
    if offsets(old)!=offsets(current): raise Blocked('generated occurrence changed unrelated alarm semantics')


def correlated_transition(old,current,history):
    from bridge import Blocked
    if not history.get('completed') or precise(current.get('creation_date'))!=precise(old.get('creation_date')) or precise(history.get('creation_date'))!=precise(old.get('creation_date')):
        raise Blocked('native copy creation identity differs')
    shared=precise(current.get('modification_date'))
    if shared!=precise(history.get('modification_date')) or not precise(old.get('modification_date'))<=precise(history.get('completion_date'))<=shared:
        raise Blocked('native copy completion/transition timestamps are not correlated')


def validate_copy(b,source,pair,history,proof):
    from bridge import Blocked
    import media
    if proof.get('pair_fingerprint')!=fingerprint(pair) or proof.get('pair_before')!=dict(pair):
        raise Blocked('series copy proof belongs to another exact pair pre-state')
    left=b.targets(proof['first_snapshot']);right=b.targets(proof['second_snapshot'])
    if left!=right or left.get(history['id'])!=history: raise Blocked('series changed during independent observation')
    current=left.get(pair['target_id']);old=json.loads(pair['target'])
    if not current or history['id']==current['id'] or proof.get('successor')!=current:
        raise Blocked('original active object and separate completed history required')
    check_successor(old,current,source['_native_policy']['recurrence'])
    visible=b.targets(live_snapshot(b,pair['source_id'],proof['first_snapshot']))
    if set(visible)!={current['id'],history['id']}: raise Blocked('unknown or multiple unaccounted series objects')
    allowed={'id','external_id','completed','completion_date','modification_date','recurrence','alarms','remind_me_date'}
    if any(history.get(k)!=old.get(k) for k in (set(history)|set(old))-allowed) or history.get('recurrence',[]) not in ([],old.get('recurrence',[])):
        raise Blocked('completed native copy changed protected fields')
    if any(a not in old.get('alarms',[]) for a in history.get('alarms',[])) or [a for a in history.get('alarms',[]) if a.get('geofence')]!=[a for a in old.get('alarms',[]) if a.get('geofence')]:
        raise Blocked('completed copy changed unrelated alarms')
    correlated_transition(old,current,history)
    expected=b.db.execute('SELECT actual FROM media_pairs WHERE source_id=?',(pair['source_id'],)).fetchone()
    for task in (current,history):
        obs=proof['media'][task['id']]
        if not expected or media.observation(obs,task['id'])!=json.loads(expected[0]) or obs.get('parent_count')!=0 or obs.get('child_count')!=0:
            raise Blocked('native copy media/topology changed')


def check_completed(old,task):
    from bridge import Blocked
    allowed={'completed','completion_date','modification_date','recurrence','alarms','remind_me_date'}
    if any(task.get(k)!=old.get(k) for k in (set(task)|set(old))-allowed) or task.get('recurrence',[]) not in ([],old.get('recurrence',[])):
        raise Blocked('completed original changed protected series fields')
    if any(a not in old.get('alarms',[]) for a in task.get('alarms',[])) or [a for a in task.get('alarms',[]) if a.get('geofence')]!=[a for a in old.get('alarms',[]) if a.get('geofence')]:
        raise Blocked('completed original changed unrelated alarms')


def observe_current(workflow,source):
    from bridge import Blocked,sid
    b=workflow.b;setup(b.db);key=sid(source['url'])
    pair=b.db.execute('SELECT * FROM pairs WHERE source_id=?',(key,)).fetchone()
    if not pair: raise Blocked('series original pairing missing')
    source_ready(b,source,pair)
    request=b.snapshot_request([key]);first=workflow.native_read(request);tasks=b.targets(first)
    current=tasks.get(pair['target_id'])
    if not current: raise Blocked('series original native identity missing')
    if current['completed']:
        check_completed(json.loads(pair['target']),current)
        return observe(b,source,current,{'provider':'eventkit','observed_at':datetime.now(timezone.utc).isoformat(),'readback':current})
    old=json.loads(pair['target'])
    candidates=[t for t in tasks.values() if t['id']!=current['id'] and t['completed'] and t.get('due_date')==old.get('due_date')]
    if current.get('due_date')==old.get('due_date') and len(b.targets(live_snapshot(b,key,first)))==1:
        return {'state':'NO_NEW_OCCURRENCE','series_url':source['url'],'notion_status_write':False}
    if len(candidates)!=1: raise Blocked('unique completed native history for the exact prior due required')
    history=candidates[0];observations={}
    for task in (current,history): observations[task['id']]=workflow.media_read(workflow._shortcut(),task['id'],task)
    second=workflow.native_read(request)
    proof={'pair_fingerprint':fingerprint(pair),'pair_before':dict(pair),'successor':current,
           'first_snapshot':first,'second_snapshot':second,'media':observations}
    return observe(b,source,history,{'provider':'eventkit','observed_at':datetime.now(timezone.utc).isoformat(),'readback':history},proof)


def observe(b,source,task,evidence,transition=None):
    from bridge import Blocked,encoded,sid,source_link,instant
    rule=(source.get('_native_policy') or {}).get('recurrence')
    if not rule: raise Blocked('series accounting requires an explicit Notion recurrence rule')
    source_id=sid(source['url'])
    if source_id not in b.config().get('source_ids',[]): raise Blocked('series is outside enrolled scope')
    pair=b.db.execute('SELECT * FROM pairs WHERE source_id=?',(source_id,)).fetchone()
    if not pair or (pair['target_id']!=task['id'] and transition is None) or (task.get('account_id'),task.get('list_id'))!=(b.config()['account_id'],b.config()['list_id']) or source_link(task.get('url'))!=source['url']:
        raise Blocked('series event does not belong to its original enrolled native object')
    if transition is not None:
        source_ready(b,source,pair)
        validate_copy(b,source,pair,task,transition)
    if task.get('completed') is not True or not task.get('completion_date') or not task.get('due_date'):
        raise Blocked('explicit completed occurrence with due and completion evidence required; never infer missed periods')
    if not isinstance(evidence,dict) or evidence.get('provider')!='eventkit' or not evidence.get('readback') or evidence['readback']!=task:
        raise Blocked('fresh independent native completion evidence required')
    observed=datetime.fromisoformat(evidence['observed_at'].replace('Z','+00:00'))
    if observed.tzinfo is None or observed<precise(task['completion_date']):
        raise Blocked('occurrence observation predates completion')
    key=hashlib.sha256(encoded([source_id,task['id'],task['due_date'],task['completion_date']]).encode()).hexdigest()
    setup(b.db)
    value={'series_url':source['url'],'rule':rule,'task':task,'evidence':evidence,
           'notion_series_status':source['Status'],'history_state':'RECORDED_LOCALLY',
           'pair_fingerprint':fingerprint(pair),'transition':transition,'consumed_by':None}
    old=b.db.execute('SELECT value FROM series_events WHERE source_id=? AND occurrence_id=?',(source_id,key)).fetchone()
    if old and json.loads(old[0])['task']!=task: raise Blocked('occurrence identity drift')
    if not old: b.db.execute('INSERT INTO series_events VALUES(?,?,?)',(source_id,key,encoded(value)))
    return {'state':'OCCURRENCE_RECORDED','source_id':source_id,'occurrence_id':key,'series_url':source['url'],
            'duplicate':bool(old),'notion_status_write':False,
            'history':'local evidence retained; Notion series stays active; a separate audited content write is required to publish history'}


def instance_plan(series_source,instances):
    from bridge import Blocked,sid
    keys=set();urls=set();result=[]
    for value in instances:
        if not isinstance(value,dict) or set(value)!={'occurrence_key','page'} or not value['occurrence_key']:
            raise Blocked('independent instances need explicit occurrence key and full Notion page')
        page=value['page'];url=page['id']
        if value['occurrence_key'] in keys or sid(url) in urls or sid(url)==sid(series_source['url']):
            raise Blocked('template instance reused a business identity')
        keys.add(value['occurrence_key']);urls.add(sid(url))
        result.append({'occurrence_key':value['occurrence_key'],'page':page,'native_repeat':False})
    return {'state':'INSTANCE_PLAN','mode':'independent_nonrepeat','instances':result,
            'generation':'explicit input only; no background schedule and no elapsed-date completion inference'}


def content(page):
    from bridge import Blocked
    found=re.search(r'<content>\n(.*?)</content>\n</page>',page['text'],re.S)
    if not found: raise Blocked('complete source body required for execution history')
    return found[1].removesuffix('\n')


def history_plan(b,page,source,occurrence_id):
    from bridge import Blocked,encoded,sid
    setup(b.db);source_id=sid(source['url'])
    item=b.db.execute('SELECT value FROM series_events WHERE source_id=? AND occurrence_id=?',(source_id,occurrence_id)).fetchone()
    if not item: raise Blocked('unknown observed occurrence')
    event=json.loads(item[0])
    if event.get('history_state')=='PUBLISHED': return {'state':'HISTORY_VERIFIED','occurrence_id':occurrence_id}
    body=content(page)
    if hashlib.sha256(body.encode()).hexdigest()!=source['_body_hash']: raise Blocked('source body evidence differs')
    line='- 计划：'+event['task']['due_date']+'；完成：'+event['task']['completion_date']+'；执行记录：'+occurrence_id
    if occurrence_id in body: raise Blocked('history already contains this occurrence; inspect the original intent')
    headings=list(re.finditer(r'^## 执行记录\s*$',body,re.M))
    if len(headings)>1: raise Blocked('ambiguous execution history section')
    if headings:
        start=headings[0].start();tail=re.search(r'^## ',body[headings[0].end():],re.M)
        end=headings[0].end()+tail.start() if tail else len(body)
        old=body[start:end].rstrip();new=old+'\n'+line
        wanted=body[:start]+body[start:end].replace(old,new,1)+body[end:]
        request={'page_id':source_id,'command':'update_content','content_updates':[{'old_str':old,'new_str':new}]}
    else:
        addition='\n\n## 执行记录\n'+line
        wanted=body+addition
        request={'page_id':source_id,'command':'insert_content','content':addition,'position':{'type':'end'}}
    with b.transaction():
        if b.status()['pending']: raise Blocked('settle pending intent before history publication')
        # Notion serializes a newly inserted heading and list as separate blocks
        # with a blank line. Only admit that exact new-block separator variant;
        # keep the entire pre-existing body byte-for-byte protected.
        variants=[wanted]
        if not headings: variants.append(body+'\n\n## 执行记录\n\n'+line)
        op_id=str(uuid.uuid4());desired={'occurrence_id':occurrence_id,'connector_request':request,
            'body_hash':hashlib.sha256(wanted.encode()).hexdigest(),
            'body_hashes':sorted({hashlib.sha256(v.encode()).hexdigest() for v in variants})}
        b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) VALUES(?,?,?,?,?,?,'prepared')",
                     (op_id,source_id,'series_history',encoded(source),encoded(desired),encoded(event['task'])))
    return {'state':'PLANNED','operation':b.operation(op_id)}


def history_apply(b,op_id,source):
    from bridge import Blocked,encoded
    with b.transaction():
        op=b.operation(op_id)
        if op['kind']!='series_history' or op['state']!='prepared' or op['dispatched'] or source!=op['source']: raise Blocked('history source changed or write was already issued')
        receipt={'connector_request':op['desired']['connector_request'],'issued_at':datetime.now(timezone.utc).isoformat()}
        b.db.execute("UPDATE operations SET state='unknown',dispatched=1,receipt=? WHERE id=?",(encoded(receipt),op['id']))
    return {'state':'NOTION_HISTORY_WRITE_REQUIRED','operation_id':op_id,'connector_request':receipt['connector_request'],'no_replay':True}


def history_settle(b,op_id,page,source):
    from bridge import Blocked,encoded
    with b.transaction():
        op=b.operation(op_id)
        if op['kind']!='series_history' or op['state']!='unknown' or not op['dispatched']: raise Blocked('issued history write required')
        if source['_body_hash'] not in op['desired'].get('body_hashes',[op['desired']['body_hash']]):
            raise Blocked('history body differs beyond the exact inserted blocks')
        expected={**op['source'],'_body_hash':source['_body_hash']}
        business=lambda x:{k:v for k,v in x.items() if k!='_page_last_edited_at'}
        if business(source)!=business(expected) or content(page).count(op['desired']['occurrence_id'])!=1:
            raise Blocked('history readback differs or source business fields changed')
        item=b.db.execute('SELECT value FROM series_events WHERE source_id=? AND occurrence_id=?',(op['source_id'],op['desired']['occurrence_id'])).fetchone()
        value=json.loads(item[0]);value['history_state']='PUBLISHED'
        b.db.execute('UPDATE series_events SET value=? WHERE source_id=? AND occurrence_id=?',(encoded(value),op['source_id'],op['desired']['occurrence_id']))
        receipt=json.loads(op['receipt']);receipt['source_readback']=source
        b.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?",(encoded(receipt),op['id']))
    return {'state':'HISTORY_VERIFIED','operation_id':op_id,'occurrence_id':op['desired']['occurrence_id'],'series_status':source['Status']}


def rebind_next(workflow,source):
    """Consume one proven completion to acknowledge one observed native advance."""
    from bridge import Blocked,encoded,sid,source_link
    import media,reconciliation
    b=workflow.b;setup(b.db);key=sid(source['url'])
    pair=b.db.execute('SELECT * FROM pairs WHERE source_id=?',(key,)).fetchone()
    if not pair: raise Blocked('series original pairing missing')
    source_ready(b,source,pair);old=json.loads(pair['target']);before_hash=fingerprint(pair)
    request=b.snapshot_request([key]);snapshot=workflow.native_read(request);tasks=b.targets(snapshot)
    active=[t for t in tasks.values() if source_link(t['url'])==source['url'] and not t['completed']]
    if len(active)!=1: raise Blocked('next series occurrence is absent or ambiguous')
    current=active[0]
    if current['id']==pair['target_id'] and current.get('due_date')==old.get('due_date'):
        return {'state':'SERIES_CURRENT','target_id':current['id']}
    check_successor(old,current,source['_native_policy']['recurrence'])
    events=[]
    for r in b.db.execute('SELECT occurrence_id,value FROM series_events WHERE source_id=?',(key,)):
        event=json.loads(r[1])
        if event.get('pair_fingerprint')!=before_hash or event.get('consumed_by') or event['task'].get('due_date')!=old.get('due_date'): continue
        if current['id']==pair['target_id']:
            proof=event.get('transition')
            if not proof or proof.get('successor')!=current or b.targets(proof['second_snapshot'])!=tasks: continue
            validate_copy(b,source,pair,event['task'],proof)
        elif event['task']['id']!=pair['target_id']: continue
        events.append((r[0],event))
    if len(events)!=1: raise Blocked('exact unconsumed completion proof for this pair pre-state required')
    occurrence,event=events[0];historical=tasks.get(event['task']['id'])
    if not historical or not historical.get('completed') or {k:v for k,v in historical.items() if k!='modification_date'}!={k:v for k,v in event['task'].items() if k!='modification_date'}:
        raise Blocked('completed occurrence is missing or changed')
    correlated_transition(old,current,historical)
    visible=b.targets(live_snapshot(b,key,snapshot))
    if set(visible)!={current['id'],historical['id']}: raise Blocked('unknown unaccounted native series objects')
    expected=b.db.execute('SELECT actual FROM media_pairs WHERE source_id=?',(key,)).fetchone()
    observations={}
    for task in (current,historical):
        obs=workflow.media_read(workflow._shortcut(),task['id'],task);observations[task['id']]=obs
        if not expected or media.observation(obs,task['id'])!=json.loads(expected[0]) or obs.get('parent_count')!=0 or obs.get('child_count')!=0:
            raise Blocked('generated series media/topology differs')
    if b.targets(workflow.native_read(request))!=tasks: raise Blocked('series changed during independent readback')
    with b.transaction():
        saved=b.db.execute('SELECT * FROM pairs WHERE source_id=?',(key,)).fetchone()
        if b.status()['pending'] or fingerprint(saved)!=before_hash: raise Blocked('pair changed before series transition')
        source_ready(b,source,saved)
        stored=json.loads(b.db.execute('SELECT value FROM series_events WHERE source_id=? AND occurrence_id=?',(key,occurrence)).fetchone()[0])
        if stored.get('consumed_by') or stored.get('pair_fingerprint')!=before_hash: raise Blocked('occurrence proof was already consumed or changed')
        identifier=str(uuid.uuid4());proof={'operation_id':identifier,'occurrence_id':occurrence,
            'pair_before_fingerprint':before_hash,'target_after_fingerprint':fingerprint(current),
            'previous_id':pair['target_id'],'next_id':current['id'],'history_id':historical['id'],
            'snapshot':snapshot,'native_media':observations}
        b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state,dispatched,receipt) VALUES(?,?,?,?,?,?,'verified',0,?)",
                     (identifier,key,'series_rebind',encoded(source),encoded({'target_id':current['id']}),encoded(old),encoded(proof)))
        b.db.execute('INSERT OR REPLACE INTO series_targets VALUES(?,?,?)',(key,historical['id'],encoded(historical)))
        b.db.execute('INSERT OR REPLACE INTO series_targets VALUES(?,?,?)',(key,current['id'],encoded(current)))
        b.db.execute('UPDATE pairs SET target_id=?,target=? WHERE source_id=?',(current['id'],encoded(current),key))
        b.db.execute('UPDATE media_pairs SET target_id=?,actual=? WHERE source_id=?',(current['id'],encoded(media.observation(observations[current['id']],current['id'])),key))
        reconciliation.remember(b,source,current,observations[current['id']],('date','completion'))
        stored['consumed_by']=identifier;stored['history_media']=media.observation(observations[historical['id']],historical['id'])
        b.db.execute('UPDATE series_events SET value=? WHERE source_id=? AND occurrence_id=?',(encoded(stored),key,occurrence))
    return {'state':'SERIES_CURRENT','target_id':current['id'],'previous_target_id':old['id'],
            'history_target_id':historical['id'],'operation_id':identifier,'history_preserved':True}


def live_snapshot(b,source_id,snapshot):
    """Exclude only immutable, completed predecessor objects proven at rebind.

    A same-URL duplicate without both a completion event and verified transition
    remains visible and therefore blocks the ordinary uniqueness checks.
    """
    from bridge import Blocked
    setup(b.db)
    b.targets(snapshot)  # Validate the complete raw frame before filtering roles.
    pair=b.db.execute('SELECT target_id FROM pairs WHERE source_id=?',(source_id,)).fetchone()
    if not pair: return snapshot
    history={r[0]:json.loads(r[1]) for r in b.db.execute('SELECT target_id,value FROM series_targets WHERE source_id=?',(source_id,)) if r[0]!=pair[0]}
    events=[(r[0],json.loads(r[1])) for r in b.db.execute('SELECT occurrence_id,value FROM series_events WHERE source_id=?',(source_id,))]
    transitions={r[0]:json.loads(r[1]) for r in b.db.execute("SELECT id,receipt FROM operations WHERE source_id=? AND kind='series_rebind' AND state='verified'",(source_id,))}
    retained=[]
    for task in snapshot['tasks']:
        if task['id'] not in history: retained.append(task);continue
        proof=[e for occurrence,e in events if e['task']['id']==task['id'] and e['task'].get('completed') is True
               and e.get('consumed_by') in transitions and transitions[e['consumed_by']].get('history_id')==task['id']
               and transitions[e['consumed_by']].get('occurrence_id')==occurrence
               and transitions[e['consumed_by']].get('pair_before_fingerprint')==e.get('pair_fingerprint')]
        if not proof:
            retained.append(task);continue
        # The saved target can predate completion. The independently observed
        # completion event is the immutable historical guard after transition.
        expected=proof[-1]['task']
        if {k:v for k,v in task.items() if k!='modification_date'}!={k:v for k,v in expected.items() if k!='modification_date'}:
            raise Blocked('historical recurring object changed after identity transition')
    return {**snapshot,'tasks':retained}
