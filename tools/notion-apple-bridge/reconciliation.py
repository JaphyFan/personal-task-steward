"""Field-group three-way reconciliation; connector writes remain a one-shot handoff."""
import copy
from datetime import datetime, timezone
import json
import re
import uuid
from bridge_timezone import local_time, zone_for


GROUPS = ('title', 'date', 'priority', 'tags', 'completion')
DATE_KEYS = ('date:Due:start', 'date:Due:end', 'date:Due:is_datetime', '_reminder_plan', '_native_policy')


def setup(db):
    db.execute('CREATE TABLE IF NOT EXISTS sync_common (source_id TEXT PRIMARY KEY, value TEXT NOT NULL)')


def source_values(row, config):
    from bridge import instant
    from task_details import priority, tags
    timed = bool(row.get('date:Due:is_datetime'))
    start, end = row.get('date:Due:start'), row.get('date:Due:end')
    return {'title':row[config['title_property']], 'priority':priority(row), 'tags':tags(row),
            'date':{'start':instant(start) if timed and start else start or None,
                    'end':instant(end) if timed and end else end or None, 'timed':timed,
                    'plan':row.get('_reminder_plan'), 'policy':{k:v for k,v in (row.get('_native_policy') or {}).items()
                        if k in ('early_minutes','urgent','recurrence','geofence','when_messaging')}},
            'completion':row['Status']}


def target_values(task, observation):
    from bridge import instant
    return {'title':task['name'], 'priority':task['priority'], 'tags':observation['tags'],
            'date':{'due':instant(task.get('due_date')), 'day':instant(task.get('allday_due_date')),
                    'timed':task.get('due_has_time'), 'components':task.get('due_components'),
                    'start':task.get('start_date'),
                    'recurrence':task.get('recurrence', []),'alarms':task.get('alarms',[])},
            'completion':task['completed']}


def remember(b, source, task, observation, groups=GROUPS):
    """Advance only independently converged groups, never pairs.source wholesale."""
    from bridge import encoded, sid
    setup(b.db)
    source_id=sid(source['url'])
    old=b.db.execute('SELECT value FROM sync_common WHERE source_id=?',(source_id,)).fetchone()
    value=json.loads(old[0]) if old else {'source':{}, 'target':{}}
    left, right=source_values(source,b.config()), target_values(task,observation)
    for group in groups:
        value['source'][group]=left[group];value['target'][group]=right[group]
    b.db.execute('INSERT OR REPLACE INTO sync_common VALUES(?,?)',(source_id,encoded(value)))


def baseline(b, pair):
    setup(b.db)
    old=b.db.execute('SELECT value FROM sync_common WHERE source_id=?',(pair['source_id'],)).fetchone()
    if old: return json.loads(old[0])
    # Existing successful pair/media evidence seeds the first common baseline.
    media=b.db.execute('SELECT actual FROM media_pairs WHERE source_id=?',(pair['source_id'],)).fetchone()
    if not media: return None
    return {'source':source_values(json.loads(pair['source']),b.config()),
            'target':target_values(json.loads(pair['target']),json.loads(media[0]))}


def unacknowledged_core(b, source_id):
    """Find an own verified effect still absent from the common core baseline."""
    from bridge import equal_source, normalized, observed
    pair=b.db.execute('SELECT target,source FROM pairs WHERE source_id=?',(source_id,)).fetchone()
    base=b.db.execute('SELECT value FROM sync_common WHERE source_id=?',(source_id,)).fetchone()
    if not pair or not base: return None
    task=json.loads(pair[0]);base=json.loads(base[0]);right=target_values(task,{'tags':None})
    rows=b.db.execute("SELECT id FROM operations WHERE source_id=? AND state='verified' AND kind IN ('create','target_update','notion_complete') ORDER BY rowid DESC",(source_id,)).fetchall()
    for item in rows:
        op=b.operation(item[0])
        if json.loads(op['receipt'] or '{}').get('core_acknowledgement'): continue
        if not equal_source(op['source'],json.loads(pair['source']),op['kind']=='notion_complete'): continue
        if op['kind']=='notion_complete':
            if task!=op['target_before'] or not task['completed']: continue
            groups=('completion',)
        else:
            if normalized(task,b.config())!=observed(op['desired']): continue
            groups=('title','date','priority','completion')
        left=source_values(json.loads(pair['source']) if op['kind']=='notion_complete' else op['source'],b.config())
        for group in groups:
            if group=='date':
                if any(base['source']['date'].get(k)!=left['date'].get(k) for k in ('start','end','timed','plan')) or any(base['target']['date'].get(k)!=right['date'].get(k) for k in ('due','day','timed','alarms')): return op
            elif base['source'].get(group)!=left[group] or base['target'].get(group)!=right[group]: return op
    return None


def acknowledge_core(b, op, source, snapshot):
    """Caller holds a transaction; consume one exact verified core ACK once.

    Core owns the date anchor/notification plan. Native policy remains pending
    until its separate UI operation verifies; Tags belong to the media stage.
    """
    from bridge import Blocked, encoded, equal_source, normalized, observed
    import media
    if op['kind'] not in ('create','target_update','notion_complete') or op['state']!='verified': return
    receipt=json.loads(op['receipt'] or '{}')
    if receipt.get('core_acknowledgement'): return
    row=b.db.execute('SELECT value FROM sync_common WHERE source_id=?',(op['source_id'],)).fetchone()
    if row:
        if not equal_source(op['source'],source,op['kind']=='notion_complete'):
            raise Blocked('verified core acknowledgement source changed; reconcile the original effect before inbound planning')
        pair=b.db.execute('SELECT target_id,target FROM pairs WHERE source_id=?',(op['source_id'],)).fetchone()
        current=b.targets(snapshot).get(pair['target_id']) if pair else None
        if not current or current!=json.loads(pair['target']):
            raise Blocked('verified core acknowledgement target changed; preserve the verified effect')
        if op['kind']=='notion_complete':
            if current!=op['target_before'] or not current['completed']: raise Blocked('verified completion effect differs')
            groups=('completion',)
        else:
            if normalized(current,b.config())!=observed(op['desired']): raise Blocked('verified core effect differs')
            groups=('title','date','priority','completion')
        actual=media.read_media(snapshot,current['id'])
        saved=b.db.execute('SELECT actual FROM media_pairs WHERE source_id=?',(op['source_id'],)).fetchone()
        if saved and any(actual[k]!=json.loads(saved[0])[k] for k in ('url','images')):
            raise Blocked('protected media changed before verified core acknowledgement')
        value=json.loads(row[0]);left=source_values(source,b.config());right=target_values(current,actual)
        for group in groups:
            if group=='date':
                # Do not admit unexecuted early/urgent/repeat/location/messaging.
                for key in ('start','end','timed','plan'):value['source']['date'][key]=left['date'][key]
                value['target']['date']=right['date']
            else:value['source'][group]=left[group];value['target'][group]=right[group]
        b.db.execute('UPDATE sync_common SET value=? WHERE source_id=?',(encoded(value),op['source_id']))
    receipt['core_acknowledgement']={'at':datetime.now(timezone.utc).isoformat(),
        'existing_common':bool(row),'native_policy_acknowledged':False}
    b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),op['id']))


def schema_state(value, source_ds):
    from bridge import Blocked
    if not isinstance(value,dict): raise Blocked('fresh Notion data-source Schema required for inbound edits')
    value=value.get('structuredContent',value)
    if not isinstance(value,dict): raise Blocked('invalid Schema response')
    if 'text' in value:
        found=re.search(r'<data-source-state>\s*(.*?)\s*</data-source-state>',value['text'],re.S)
        if not found: raise Blocked('complete data-source-state required')
        state=json.loads(found[1])
    else: state=value
    if state.get('url') != 'collection://'+source_ds or not isinstance(state.get('schema'),dict):
        raise Blocked('Schema belongs to a different data source')
    return state['schema']


def ordinary(row, task, native):
    from bridge import Blocked
    policy=row.get('_native_policy') or {}
    if policy.get('recurrence') or task.get('recurrence'):
        raise Blocked('recurring completion requires series accounting; never mark the series Done')
    if row.get('_parent_task') or row.get('_child_tasks'):
        raise Blocked('hierarchical completion requires a verified whole-tree batch')
    if not isinstance(native,dict) or native.get('parent_count') != 0 or native.get('child_count') != 0:
        raise Blocked('ordinary completion requires independent zero-parent and zero-child observations')


def inbound_date(row, task, config):
    from bridge import Blocked
    if (row.get('_native_policy') or {}).get('recurrence'):
        raise Blocked('series occurrence dates are generated by the Notion-owned recurrence rule; edit the series in Notion')
    if row.get('date:Due:end'): raise Blocked('Apple date cannot represent a Notion date range; edit the range in Notion')
    if not task.get('due_date'):
        return {'date:Due:start':'','date:Due:is_datetime':0}
    parts=task.get('due_components')
    if not isinstance(parts,dict) or any(not isinstance(parts.get(k),int) for k in ('year','month','day')):
        raise Blocked('raw native date components required for date writeback')
    timed=task.get('due_has_time') is True
    if timed:
        zone = zone_for(config['timezone'])
        if parts.get('timezone') != zone.key:
            raise Blocked('native time zone differs or is floating; preserve it for explicit reconciliation')
        at = local_time(datetime(parts['year'], parts['month'], parts['day'],
                                 parts['hour'], parts['minute'], parts.get('second', 0)), zone)
        value=at.isoformat(timespec='seconds')
    else: value=datetime(parts['year'],parts['month'],parts['day']).date().isoformat()
    return {'date:Due:start':value, 'date:Due:is_datetime':int(timed)}


def patch_for(group, row, task, native, config, schema):
    from bridge import Blocked
    if group=='title':
        if not task['name'].strip(): raise Blocked('empty task title is not accepted')
        return {config['title_property']:task['name']}
    if group=='date': return inbound_date(row,task,config)
    if group=='priority':
        names={0:'',1:'High',5:'Medium',9:'Low'}
        if task['priority'] not in names: raise Blocked('noncanonical native priority is not accepted')
        value=names[task['priority']]
        if value and value not in {v['name'] for v in schema.get('Priority',{}).get('options',[])}:
            raise Blocked('native priority is not an existing Notion option')
        return {'Priority':value}
    if group=='tags':
        field=schema.get('Tags',{})
        options={v['name'] for v in field.get('options',[])}
        if field.get('type')!='multi_select' or not set(native['tags']).issubset(options):
            raise Blocked('Apple tag is not an existing Notion Tags option; Schema is never expanded by writeback')
        return {'Tags':native['tags']}
    if group=='completion':
        ordinary(row,task,native)
        if task['completed'] is not True or row['Status'] not in config['active_statuses']:
            raise Blocked('only ordinary false-to-true completion is writable; reopening stays in Notion')
        return {'Status':config['done_status']}
    raise Blocked('unsupported inbound group')


def equivalent(group, source, task, native, config):
    from task_details import priority,tags
    from bridge import instant
    if group=='title': return source[config['title_property']]==task['name']
    if group=='priority': return priority(source)==task['priority']
    if group=='tags': return tags(source)==native['tags']
    if group=='completion': return (source['Status']==config['done_status'])==task['completed']
    value=source_values(source,config)['date']
    if value['end']: return False
    if not value['start']: return not task.get('due_date')
    if value['timed']: return value['start']==instant(task.get('due_date')) and task.get('due_has_time') is True
    parts=task.get('due_components') or {}
    return task.get('due_has_time') is False and value['start']==f"{parts.get('year',0):04}-{parts.get('month',0):02}-{parts.get('day',0):02}"


def terminal_closing(b,source,pair,base):
    """Only an unfinished Notion-owned close can reserve date/completion groups.

    Native cleanup may refresh pairs before the business completion group is
    acknowledged, so the common source baseline is the transition authority.
    Current unregistered alarms alone never establish a cleanup entitlement.
    """
    c=b.config()
    if source['Status'] not in (c['done_status'],c['archived_status']):return False
    if base['source'].get('completion') in c['active_statuses']:return True
    previous=json.loads(pair['target'])
    date=base['target'].get('date',{})
    if previous.get('alarms') or previous.get('recurrence') or date.get('alarms') or date.get('recurrence'):return True
    registered=b.db.execute('SELECT value FROM native_pairs WHERE source_id=? AND target_id=?',
                            (pair['source_id'],pair['target_id'])).fetchone()
    value=json.loads(registered[0]) if registered else {}
    return any(value.get(k) for k in ('early_minutes','urgent','recurrence','geofence','when_messaging'))


def guard_terminal_frame(previous,current,config,native_fields=()):
    """Reject unowned schedule/reopen changes before any terminal baseline ACK.

    Both native feature cleanup and inbound ACKs persist a full physical frame.
    Apply this guard before either accepts the current object, so an earlier
    Repeat cleanup cannot hide drift from the later field-group reconciliation.
    Ordinary title/priority/tags changes remain available to their own groups.
    """
    from bridge import Blocked,normalized
    old_norm=normalized(previous,config);now_norm=normalized(current,config)
    if any(old_norm[k]!=now_norm[k] for k in ('native_due','native_day','native_has_time')):
        raise Blocked('Apple date anchor changed during terminal cleanup; preserve it for explicit reconciliation')
    if 'start_date' in previous:
        if previous['start_date']!=current.get('start_date'):
            raise Blocked('Apple start date changed during terminal cleanup')
    elif current.get('start_date') not in (None,previous.get('due_date')):
        raise Blocked('unknown previous start date requires explicit reconciliation')
    if 'due_components' in previous and previous['due_components']!=current.get('due_components'):
        raise Blocked('Apple date components changed during terminal cleanup')
    mutable={'name','priority','completed','completion_date','modification_date',
             'due_date','allday_due_date','due_has_time','due_components','start_date',
             'alarms','remind_me_date'} | set(native_fields)
    for key in (set(previous)|set(current))-mutable:
        if previous.get(key)!=current.get(key):
            raise Blocked('Apple protected field changed before terminal cleanup: '+key)
    if previous.get('completed') is True and current.get('completed') is False:
        raise Blocked('Apple reopening is not admitted by terminal cleanup')
    remaining=copy.deepcopy(previous.get('alarms',[]))
    for alarm in current.get('alarms',[]):
        if alarm not in remaining:raise Blocked('new Apple notification is outside registered terminal cleanup')
        remaining.remove(alarm)


def plan(workflow, source, snapshot, schema=None, *, no_notion_writeback=False):
    from bridge import Blocked,encoded,sid,normalized
    import media
    b=workflow.b;c=b.config();source_id=sid(source['url'])
    if c.get('sync_mode') != 'limited': return None
    pair=b.db.execute('SELECT * FROM pairs WHERE source_id=?',(source_id,)).fetchone()
    if not pair: return None
    before=b.targets(snapshot).get(pair['target_id'])
    if not before: raise Blocked('original target missing; never import a replacement')
    native=snapshot['media'][before['id']]
    actual=media.read_media(snapshot,before['id'])
    base=baseline(b,pair)
    if base is None: return None
    old_native=json.loads(b.db.execute('SELECT actual FROM media_pairs WHERE source_id=?',(source_id,)).fetchone()[0])
    if actual['url']!=old_native.get('url') or actual['images']!=old_native['images']:
        raise Blocked('URL/images are protected, not inbound fields')
    previous=json.loads(pair['target']);old_norm=normalized(previous,c);now_norm=normalized(before,c)
    # Older EventKit observations omitted start_date. Only an absent key can
    # acquire its now-observed value, and only at the already recorded Due (or
    # null). Never acknowledge any source group while upgrading observations.
    original_base=copy.deepcopy(base)
    previous_start=previous.get('start_date')
    due_changed=any(previous.get(k)!=before.get(k) for k in ('due_date','allday_due_date','due_has_time'))
    policy=source.get('_native_policy') or {}
    # Mobile Date-off can reinterpret an old, stale start anchor while removing
    # Due and every alarm. Do not adopt that anchor as a business date: retain
    # its exact raw frame, write the explicit empty Due, then require the normal
    # outbound Dateclear operation before the workflow can converge.
    start_cleanup=(due_changed and 'start_date' in previous and previous_start is not None
        and base['target'].get('date',{}).get('start')==previous_start
        and bool(previous.get('due_date')) and before.get('due_date') is None
        and before.get('allday_due_date') is None and before.get('due_components') is None
        and before.get('due_has_time') is False and before.get('alarms')==[]
        and before.get('remind_me_date') is None
        and previous.get('completed') is False and before.get('completed') is False
        and previous.get('completion_date')==before.get('completion_date')
        and source['Status'] in c['active_statuses']
        and source_values(source,c)['date']==base['source'].get('date')
        and not previous.get('recurrence') and not before.get('recurrence')
        and not any(policy.get(k) for k in ('recurrence','early_minutes','urgent','geofence','when_messaging'))
        and not source.get('_parent_task') and not source.get('_child_tasks')
        and native.get('parent_count')==0 and native.get('child_count')==0)
    if 'start_date' not in previous:
        if ('start_date' in before and due_changed) or before.get('start_date') not in (None,previous.get('due_date')):
            raise Blocked('unknown previous start date requires explicit reconciliation')
        previous_start=before.get('start_date')
    if previous_start!=before.get('start_date') and not start_cleanup and not (due_changed
        and previous_start in (None,previous.get('due_date'))
        and before.get('start_date') in (None,before.get('due_date'))):
        raise Blocked('Apple start date changed independently of Due')
    if 'start_date' not in previous and base['target']['date'].get('start') is None:
        base['target']['date']['start']=previous_start
    else: base['target']['date'].setdefault('start',previous_start)
    # Compare the whole raw object, allowing only the explicit inbound fields.
    # Newly exposed/unknown native fields must not be silently adopted either.
    mutable={'name','priority','completed','completion_date','due_date','allday_due_date',
             'due_has_time','due_components','start_date','alarms','remind_me_date','modification_date','recurrence'}
    for key in (set(previous)|set(before))-mutable:
        if previous.get(key)!=before.get(key): raise Blocked('Apple protected field changed: '+key)
    if previous.get('recurrence',[])!=before.get('recurrence',[]) or [a.get('geofence') for a in previous.get('alarms',[]) if a.get('geofence')]!=[a.get('geofence') for a in before.get('alarms',[]) if a.get('geofence')]:
        raise Blocked('Apple changed Notion-owned recurrence or location trigger')
    seeded_base = copy.deepcopy(base)
    left,right=source_values(source,c),target_values(before,actual)
    if base['target'].get('date',{}).get('components') is None and right['date'].get('components') is not None:
        if all(base['target']['date'].get(k)==right['date'].get(k) for k in ('due','day','timed')):
            base['target']['date']['components']=right['date']['components']
    base['target'].setdefault('date',{}).setdefault('alarms',previous.get('alarms',[]))
    closing=terminal_closing(b,source,pair,base)
    if (closing and source['Status'] == c['done_status'] and before['completed']
            and base['source']['date'].get('start') and not left['date']['start']
            and not (source.get('_native_policy') or json.loads(pair['source']).get('_native_policy'))
            and not (source.get('_parent_task') or source.get('_child_tasks'))
            and native.get('parent_count') == 0 and native.get('child_count') == 0
            and any(previous.get(key) != before.get(key) for key in
                    ('due_date', 'allday_due_date', 'start_date', 'alarms', 'remind_me_date'))):
        raise Blocked('completed_date_conflict')
    if closing:guard_terminal_frame(previous,before,c)
    changed=[];agreed=[];execution_only=False
    for group in GROUPS:
        if closing and group in ('date','completion'):continue
        apple=right[group]!=base['target'].get(group)
        notion=left[group]!=base['source'].get(group)
        if not apple: continue
        if group=='completion' and left['date']!=base['source'].get('date'):
            raise Blocked('completion conflicts with a concurrent Notion schedule change')
        if group=='date':
            prior={k:v for k,v in base['target'].get('date',{}).items() if k!='alarms'}
            current={k:v for k,v in right['date'].items() if k!='alarms'}
            if prior==current:
                if notion: raise Blocked('notification deferral conflicts with Notion schedule change')
                execution_only=True
                continue
        if notion:
            if equivalent(group,source,before,native,c): agreed.append(group)
            else: raise Blocked('both sides changed the same field group: '+group)
        else: changed.append(group)
    # Snooze/notification deferral is execution state, not a Due edit.
    if not closing and old_norm['reminders']!=now_norm['reminders']:
        if left['date']!=base['source'].get('date'):
            raise Blocked('Notion schedule changed while Apple notification changed')
        if 'date' not in changed and old_norm['completed']==now_norm['completed']:
            if any(now_norm[k]!=old_norm[k] for k in ('native_due','native_day','native_has_time')):
                raise Blocked('date change is not isolated')
    fields={}
    if changed:
        if no_notion_writeback:
            raise Blocked('Notion writeback is outside this invocation')
        props=schema_state(schema,c['source_ds'])
        for group in changed: fields.update(patch_for(group,source,before,native,c,props))
        if any(props.get(k,{}).get('readOnly') for k in fields if not k.startswith('date:')):
            raise Blocked('inbound destination is read-only')
    desired={'properties':fields,'groups':changed+agreed,'common_before':base,'execution_only':execution_only}
    if start_cleanup: desired['start_cleanup_required']=True
    with b.transaction():
        if b.blocking_pending(source_id): raise Blocked('resolve pending intent before reconciliation')
        saved=b.db.execute('SELECT value FROM sync_common WHERE source_id=?',(source_id,)).fetchone()
        if saved and json.loads(saved[0]) != original_base:
            raise Blocked('common observation changed during reconciliation')
        # Seed the verified pair before an outbound core no-op can replace pairs.source.
        b.db.execute('INSERT OR REPLACE INTO sync_common VALUES(?,?)',(source_id,encoded(seeded_base)))
        if not changed and not agreed and not execution_only:
            return None
        op_id=str(uuid.uuid4())
        target={**before,'_media':copy.deepcopy(native)}
        b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) VALUES(?,?,?,?,?,?,'prepared')",
                     (op_id,source_id,'notion_update',encoded(source),encoded(desired),encoded(target)))
    return b.operation(op_id)


def same_writeback_source(previous, current, desired, config):
    """Compare only the source fields on which this Notion patch depends."""
    if not desired['properties']:
        return previous == current
    context = ('url', 'Project', 'Status', '_parent_task', '_child_tasks', '_native_policy')
    if any(previous.get(key) != current.get(key) for key in context):
        return False
    groups = set(desired['groups'])
    if 'completion' in groups:
        groups.add('date')
        completion_fields = ('Completed At', 'date:Completed At:start',
                             'date:Completed At:end', 'date:Completed At:is_datetime')
        if any(previous.get(key) != current.get(key) for key in completion_fields):
            return False
    if desired.get('execution_only'):
        groups.add('date')
    left, right = source_values(previous, config), source_values(current, config)
    return all(left[group] == right[group] for group in groups)


def claim(b,op,source,snapshot,schema):
    from bridge import Blocked, encoded, require_writeback
    import media
    if op['desired']['properties']:
        require_writeback(b.config())
    before=op['target_before'];core={k:v for k,v in before.items() if k!='_media'}
    if (op['state']!='prepared' or op['dispatched']
            or not same_writeback_source(op['source'], source, op['desired'], b.config())):
        raise Blocked('inbound source changed or operation already issued')
    if b.targets(snapshot).get(core['id'])!=core or media.read_media(snapshot,core['id'])!=media.observation(before['_media'],core['id']):
        raise Blocked('Apple changed before Notion writeback')
    props=schema_state(schema,b.config()['source_ds']) if op['desired']['properties'] else {}
    expected={}
    for group in op['desired']['groups']:
        if not equivalent(group,source,core,before['_media'],b.config()):
            expected.update(patch_for(group,source,core,before['_media'],b.config(),props))
    if expected!=op['desired']['properties']: raise Blocked('Schema or inbound patch changed')
    request={'page_id':op['source_id'],'command':'update_properties','properties':expected}
    receipt={'connector_request':request,'issued_at':datetime.now(timezone.utc).isoformat(),
             'connector_source':source}
    if op['desired'].get('start_cleanup_required'):
        receipt.update(start_cleanup_required=True,start_residue=core.get('start_date'))
    claimed = b.db.execute("""UPDATE operations SET state='sent',dispatched=1,receipt=?
                             WHERE id=? AND state='prepared' AND dispatched=0""",
                           (encoded(receipt),op['id']))
    if claimed.rowcount != 1:
        raise Blocked('Notion request already issued')
    return request


def verify(b,op,source,snapshot):
    from bridge import Blocked,encoded
    import media
    if op['state'] not in ('sent','unknown') or not op['dispatched']: raise Blocked('issued inbound intent required')
    receipt=json.loads(op['receipt'])
    previous=receipt.get('guarded_source', receipt.get('connector_source', op['source']))
    expected={**previous,**op['desired']['properties']}
    def business(value):
        from task_details import tags,priority
        from bridge import instant
        result={k:v for k,v in value.items() if k!='_page_last_edited_at'}
        result['Tags']=tags(value);result['Priority']=priority(value)
        timed=bool(value.get('date:Due:is_datetime')) and bool(value.get('date:Due:start'))
        due={key:(instant(value[key]) if timed and value.get(key) else value.get(key) or None)
             for key in ('date:Due:start','date:Due:end')}
        due['timed']=timed
        for key in ('date:Due:start','date:Due:end','date:Due:is_datetime'): result.pop(key,None)
        result['_canonical_due']=due
        return result
    if business(expected)!=business(source): raise Blocked('Notion readback differs or contains unrelated changes; retain pending')
    before=op['target_before'];core={k:v for k,v in before.items() if k!='_media'}
    current=b.targets(snapshot).get(core['id'])
    if current!=core or media.read_media(snapshot,core['id'])!=media.observation(before['_media'],core['id']):
        raise Blocked('Apple changed during Notion writeback')
    if any(not equivalent(g,source,current,before['_media'],b.config()) for g in op['desired']['groups']):
        raise Blocked('inbound values did not converge')
    with b.transaction():
        if b.operation(op['id']) != op:
            raise Blocked('Notion writeback state changed during verification; refetch before continuing')
        remember(b,source,current,before['_media'],op['desired']['groups'])
        if op['desired'].get('execution_only'):
            # Only the Apple side of the schedule baseline is advanced by snooze.
            row=b.db.execute('SELECT value FROM sync_common WHERE source_id=?',(op['source_id'],)).fetchone()
            value=json.loads(row[0]);value['target']['date']=target_values(current,before['_media'])['date']
            b.db.execute('UPDATE sync_common SET value=? WHERE source_id=?',(encoded(value),op['source_id']))
        # pairs is the physical core/media guard; shared field baselines live above.
        b.db.execute('UPDATE pairs SET target=? WHERE source_id=?',(encoded(current),op['source_id']))
        b.db.execute('UPDATE media_pairs SET actual=? WHERE source_id=?',(encoded(media.read_media(snapshot,core['id'])),op['source_id']))
        receipt['readback']=source;receipt['target_readback']=current
        b.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?",(encoded(receipt),op['id']))
    return {'id':op['id'],'state':'verified','target_id':core['id']}
