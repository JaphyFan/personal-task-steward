"""One business task, one primary and one independently identified preparation.

All effects use the existing operations ledger. No title-based adoption, replay,
business completion from preparation, or new notification backend.
"""
import copy
from datetime import datetime, timezone
import json
import uuid
import native_result

from bridge_timezone import zone_for
from reminder_plan import resolve

KINDS = {'reminder_role_core', 'reminder_role_media', 'reminder_role_ack'}
KEY = 'reminder1'


def setup(db):
    db.execute('''CREATE TABLE IF NOT EXISTS reminder_roles (
      source_id TEXT NOT NULL, role TEXT NOT NULL, reminder_key TEXT NOT NULL,
      target_id TEXT UNIQUE NOT NULL, value TEXT NOT NULL,
      PRIMARY KEY(source_id,role,reminder_key))''')


def records(b, source_id):
    return [dict(r) for r in b.db.execute('SELECT * FROM reminder_roles WHERE source_id=?', (source_id,))]


def schedule(source, config, now=None):
    """Bind rule positions before filtering elapsed alarms; never shuffle roles."""
    from bridge import Blocked
    if source['Status'] in (config['done_status'], config['archived_status']):
        return None
    plan = source.get('_reminder_plan')
    if not plan or len(plan['rules']) <= 1:
        return None
    enabled = config.get('multi_reminder_mode') == 'separate_roles' or (config.get('multi_reminder_mode') == 'candidate_roles' and config.get('isolation_test') is True)
    if len(plan['rules']) != 2 or not enabled:
        raise Blocked('multiple reminders require separate_roles mode; never use two alarms on one item')
    policy = source.get('_native_policy') or {}
    if any(policy.get(k) for k in ('recurrence', 'early_minutes', 'geofence', 'when_messaging', 'urgent')):
        raise Blocked('separate reminder roles cannot be mixed with Repeat/early/location/contact/Urgent')
    dates = []
    for rule in plan['rules']:
        result = resolve({**plan, 'rules': [rule]}, source, datetime.min.replace(tzinfo=timezone.utc))
        if not source.get('date:Due:start') and rule['kind'] in ('due', 'day', 'minutes'):
            dates.append(None)
            continue
        if len(result['times']) != 1:
            raise Blocked('both reminder roles require explicit resolvable dates')
        dates.append(result['times'][0])
    if all(at is not None for at in dates) and dates[0] >= dates[1]:
        raise Blocked('reminder1 preparation must be strictly before reminder2 primary')
    now = now or datetime.now(timezone.utc)
    active = source['Status'] in config['active_statuses']
    return {name: {'at': at, 'alarm': at if active and at is not None and datetime.fromisoformat(at) > now else None}
            for name, at in zip(('preparation', 'primary'), dates)}


def media_value(info):
    import media
    media.observation(info, info['target_id'])
    keys = ('url', 'tags', 'images', 'parent_count', 'parent_urls', 'child_count', 'child_urls')
    return {k: info.get(k) for k in keys}


def protected(task):
    # A completion transition is the only inbound change owned by a role.
    return {k: v for k, v in task.items() if k not in ('modification_date', 'completed', 'completion_date')}


def validate(record, task, info, cascade=False):
    from bridge import Blocked
    value = json.loads(record['value'])
    before = value['target']
    left,right=protected(task),protected(before)
    if cascade and not before['completed'] and task['completed']:
        from role_structure import alarm_reduction
        if alarm_reduction(before,task):
            for key in ('alarms','remind_me_date'):
                left.pop(key,None);right.pop(key,None)
    if task['id'] != record['target_id'] or left != right:
        raise Blocked('preparation role identity or native fields drifted; preserve both sides')
    if before['completed'] and not task['completed']:
        raise Blocked('preparation reopening requires an explicit decision; never silently rearm')
    if task['completed'] == before['completed'] and task.get('completion_date') != before.get('completion_date'):
        raise Blocked('preparation completion metadata drifted')
    if media_value(info) != value['media']:
        raise Blocked('preparation URL/tags/images/hierarchy drifted')


def split(b, source_id, snapshot):
    """Only exclude proven registered roles, including when their URL drifts."""
    from bridge import Blocked
    roles = records(b, source_id)
    tasks = b.targets(snapshot)
    if roles:
        import role_structure
        pair, _ = role_structure.identities(b,source_id)
        main = tasks.get(pair['target_id'])
        previous = json.loads(pair['target'])
        if main and not previous['completed'] and main['completed'] and role_structure.registered(b,source_id) and not role_structure.alarm_reduction(previous,main):
            raise Blocked('main completion introduced an unknown alarm or reminder date')
    for record in roles:
        task = tasks.get(record['target_id'])
        if task is None:
            raise Blocked('registered preparation is missing; never recreate it')
        import role_structure
        validate(record, task, snapshot['media'][task['id']], role_structure.main_closing(b,source_id,snapshot))
    import role_structure
    projected = role_structure.project(b, source_id, snapshot)
    ids = {r['target_id'] for r in roles}
    return {**projected, 'tasks': [t for t in projected['tasks'] if t['id'] not in ids],
            'media': {k: v for k, v in projected['media'].items() if k not in ids},
            'reminder_roles': {r['target_id']: {'task': tasks[r['target_id']],
                'media': snapshot['media'][r['target_id']]} for r in roles}}


def desired(source, config, old=None):
    from bridge import projection
    times = schedule(source, config)
    role = times['preparation'] if times else None
    completed = old['completed'] if old else False
    active = bool(role and role['at'] is not None and source['Status'] in config['active_statuses'] and not completed)
    if not old and (not active or not role['alarm']):
        return None
    if not old and times['primary']['at'] is None:
        from bridge import Blocked
        raise Blocked('preparation creation requires a resolvable primary reminder; provide Due or an independent primary time')
    row = copy.deepcopy(source)
    row[config['title_property']] = '准备：' + source[config['title_property']]
    row['date:Due:start'] = role['at'] if active else None
    row['date:Due:end'] = None
    row['date:Due:is_datetime'] = int(active)
    row.pop('_reminder_plan', None)
    row.pop('_native_policy', None)
    row['Status'] = config['done_status'] if completed else config['active_statuses'][0]
    result = projection(row, config)
    result['completed'] = completed
    if old and source['Status'] != config['archived_status']:
        from bridge import normalized, preserve_history
        previous = normalized(old, config)
        future = any(datetime.fromisoformat(at) > datetime.now(timezone.utc)
                     for at in previous['reminders'])
        if completed or source['Status'] == config['done_status'] and not future:
            return preserve_history(result, old, config)
    if old and active:
        from bridge import normalized
        previous = normalized(old, config)
        if previous['native_due'] == result['native_due'] and previous['reminders'] == [role['at']]:
            result['reminders'] = previous['reminders']
            result['reminder'] = previous['reminder']
    return result


def plan(workflow, source, snapshot):
    from bridge import Blocked, encoded, normalized, observed, sid
    b, config = workflow.b, workflow.b.config()
    source_id = sid(source['url'])
    rs = records(b, source_id)
    if len(rs) > 1 or any(r['role'] != 'preparation' or r['reminder_key'] != KEY for r in rs):
        raise Blocked('unsupported reminder role topology')
    old = rs[0] if rs else None
    entry = snapshot.get('reminder_roles', {}).get(old['target_id']) if old else None
    before = entry['task'] if entry else None
    wanted = desired(source, config, before)
    if wanted is None:
        return None
    actual_media = media_value(entry['media']) if entry else None
    expected_media = {'url': wanted['url'], 'tags': [], 'images': [],
                      'parent_count': 0, 'parent_urls': [], 'child_count': 0, 'child_urls': []}
    if old:
        saved_media = json.loads(old['value'])['media']
        expected_media.update({k:saved_media[k] for k in ('parent_count','parent_urls','child_count','child_urls')})
    kind = 'reminder_role_core'
    if before and normalized(before, config) == observed(wanted) and not (not wanted.get('preserve_history') and wanted['native_due'] is None and before.get('start_date') is not None):
        if actual_media == expected_media:
            value = json.loads(old['value'])
            if value['source'] == source and value['target'] == before:
                return None
            kind = 'reminder_role_ack'
        elif actual_media != {**expected_media, 'url': ''}:
            raise Blocked('unregistered preparation media must be preserved')
        else:
            kind = 'reminder_role_media'
    primary = {k: snapshot[k] for k in ('tasks', 'media')}
    primary['media'] = {k: media_value(v) for k, v in primary['media'].items()}
    packet = {'primary': primary, 'role': before, 'media': actual_media}
    with b.transaction():
        if b.status()['pending']:
            raise Blocked('pending intent before reminder role plan')
        identifier = str(uuid.uuid4())
        b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) VALUES(?,?,?,?,?,?,'prepared')",
                     (identifier, source_id, kind, encoded(source), encoded(wanted), encoded(packet)))
    return b.operation(identifier)


def primary_frame(b, source_id, raw, role_id=None):
    """Raw source frame must contain exactly the main and the registered role."""
    from bridge import Blocked
    pair = b.db.execute('SELECT target_id FROM pairs WHERE source_id=?', (source_id,)).fetchone()
    if not pair:
        raise Blocked('primary must be independently paired before preparation')
    allowed = {pair['target_id']} | ({role_id} if role_id else set())
    if {t['id'] for t in raw['tasks']} != allowed:
        raise Blocked('unknown duplicate or missing role in exact source frame')
    import role_structure
    raw = role_structure.project(b, source_id, raw)
    task = next(t for t in raw['tasks'] if t['id'] == pair['target_id'])
    return {'tasks': [task], 'media': {task['id']: media_value(raw['media'][task['id']])}}


def apply(workflow, op, source, url_ui=False):
    from bridge import Blocked, encoded, native_fields, write_fields
    import shortcuts_io
    b = workflow.b
    if url_ui and op['kind']!='reminder_role_media':
        raise Blocked('URL-only UI handoff requires a preparation URL operation')
    raw = workflow.raw_snapshot(op['source_id'])
    before = op['target_before']['role']
    role_id = before['id'] if before else None
    if primary_frame(b, op['source_id'], raw, role_id) != op['target_before']['primary']:
        raise Blocked('primary changed before preparation write')
    actual = next((t for t in raw['tasks'] if t['id'] == role_id), None)
    actual_media = media_value(raw['media'][role_id]) if actual else None
    if actual != before or actual_media != op['target_before']['media'] or source != op['source']:
        raise Blocked('source or preparation changed before write')
    # Time passing between plan and apply must not change which role is notified.
    if desired(source, b.config(), before) != op['desired']:
        raise Blocked('preparation schedule elapsed before dispatch; cancel unissued intent and plan again')
    packet = None
    ui_packet = None
    executor=None
    if op['kind'] == 'reminder_role_media':
        if not url_ui:executor=shortcuts_io.require_installed(workflow._shortcut())
        packet = shortcuts_io.write_request({'target': before, 'fields': {'url': before['url']},
                                            'expected': actual_media})
        if url_ui:
            ui_packet={'id':op['id'],'execution':'cua_reminders_url_once','target_id':role_id,
                'source_url':source['url'],'account_id':before['account_id'],'list_id':before['list_id'],
                'target':before,'expected':actual_media,'fields':{'url':before['url']},'no_replay':True,
                'instructions':'Use cua on the exact preparation item. Verify list, title, notes, Due and current URL; set only its native URL once, preserve all other fields, save operation-bound AX evidence, then independently settle.'}
    fields = write_fields(op['desired'], before, b.config()) if before else native_fields(op['desired'], b.config())
    request=None
    if op['kind']=='reminder_role_core':
        c=b.config()
        request={'provider':'eventkit','account_id':c['account_id'],'list_id':c['list_id'],
                 'action':'update' if before else 'create_preparation','operation_id':op['id'],
                 'id':role_id,'expected':before,'desired':fields,'timezone':zone_for(c['timezone']).key}
        if not before:request.update(reminder_key=KEY,expected_primary=op['target_before']['primary']['tasks'][0])
    with b.transaction():
        current = b.operation(op['id'])
        if current['state'] != 'prepared' or current['dispatched'] or b.status()['pending'] != [
            {'id': op['id'], 'source_id': op['source_id'], 'kind': op['kind'], 'state': 'prepared', 'dispatched': 0}]:
            raise Blocked('preparation intent changed or already issued')
        if executor:shortcuts_io.require_installed(workflow._shortcut(),executor)
        receipt={'issued_at': datetime.now(timezone.utc).isoformat(),
                 'native_request_fields':fields if op['kind']=='reminder_role_core' else {}}
        if request is not None:receipt.update(native_result.manifest(request))
        if ui_packet:receipt['ui_request']=ui_packet
        elif op['kind']=='reminder_role_media':
            receipt.update(shortcut_id=workflow._shortcut(),shortcut_transport='direct_cli',shortcut_template=executor)
        b.db.execute("UPDATE operations SET state='unknown',dispatched=1,receipt=? WHERE id=?",(encoded(receipt),op['id']))
    if ui_packet:
        return ui_packet
    try:
        if op['kind'] == 'reminder_role_media':
            result = shortcuts_io.run(workflow._shortcut(), role_id, packet,gui=False,expected_template=executor)
        elif op['kind'] == 'reminder_role_ack':
            result = {'no_external_effect': True}
        else:
            result = workflow.native_read(request)
            if native_result.structured(result) or isinstance(result,dict) and 'error' in result:
                return native_result.accept_live(b,op['id'],request,result)
        receipt = json.loads(b.operation(op['id'])['receipt'])
        receipt['result'] = result
        b.db.execute('UPDATE operations SET receipt=? WHERE id=?', (encoded(receipt), op['id']))
    except BaseException:
        # The pre-effect issued receipt remains durable. No replay path exists.
        raise


def settle(workflow, op, source):
    from bridge import Blocked, encoded, normalized, observed, date_clear_intent
    b, c = workflow.b, workflow.b.config()
    if op['state'] != 'unknown' or not op['dispatched'] or source != op['source']:
        raise Blocked('issued preparation intent and unchanged full source required')
    receipt = json.loads(op['receipt'] or '{}')
    before = op['target_before']['role']
    target_id = before['id'] if before else (receipt.get('result') or {}).get('id')
    if not target_id:
        raise Blocked('creation receipt ID missing; preserve unknown, never adopt a matching object')
    raw = workflow.raw_snapshot(op['source_id'])
    if primary_frame(b, op['source_id'], raw, target_id) != op['target_before']['primary']:
        raise Blocked('primary changed during preparation effect')
    task = next(t for t in raw['tasks'] if t['id'] == target_id)
    info = media_value(raw['media'][target_id])
    if normalized(task, c) != observed(op['desired']):
        raise Blocked('preparation core readback differs from issued intention')
    if op['desired'].get('preserve_history'):
        keys = ('due_date','allday_due_date','due_components','start_date','alarms','remind_me_date')
        if before is None or any(task.get(key) != before.get(key) for key in keys):
            raise Blocked('preparation history changed during effect')
    elif op['desired']['native_due'] is None and (task.get('start_date') is not None or task.get('due_components') is not None):
        raise Blocked('preparation cancellation left a native start anchor or Due components; preserve unknown')
    if task.get('recurrence') or task.get('flagged') or any(a.get('geofence') for a in task.get('alarms', [])):
        raise Blocked('preparation acquired unsupported native features')
    if before:
        mutable = {'name', 'body', 'completed', 'completion_date', 'due_date', 'allday_due_date',
                   'due_components', 'due_has_time', 'start_date', 'remind_me_date', 'alarms', 'priority', 'modification_date'}
        if any(task.get(k) != v for k, v in before.items() if k not in mutable):
            raise Blocked('preparation write changed protected fields')
        if task['completed'] != before['completed'] or task.get('completion_date') != before.get('completion_date'):
            raise Blocked('role operation must preserve user completion')
        # Native start may follow Due automatically; an independent start change
        # is not accepted as a side effect of editing only title/priority.
        from bridge import instant
        old_start, new_start = instant(before.get('start_date')), instant(task.get('start_date'))
        if old_start != new_start:
            following = old_start == normalized(before,c)['native_due']
            due_changed = normalized(before,c)['native_due'] != op['desired']['native_due']
            explicit_clear = date_clear_intent(op,before,c) and new_start is None
            if op['kind'] != 'reminder_role_core' or not (explicit_clear or due_changed and following and new_start in (op['desired']['native_due'], None)):
                raise Blocked('preparation start drifted independently of its known Due anchor')
    expected = op['target_before']['media'] if before else {
        'url': '', 'tags': [], 'images': [], 'parent_count': 0, 'parent_urls': [], 'child_count': 0, 'child_urls': []}
    if op['kind'] == 'reminder_role_media':
        expected = {**expected, 'url': op['desired']['url']}
    if info != expected:
        raise Blocked('preparation media/URL/topology changed outside this operation')
    value = {'source': source, 'target': task, 'media': info}
    with b.transaction():
        if b.operation(op['id'])['state'] != 'unknown':
            raise Blocked('role operation already settled')
        b.db.execute('INSERT INTO reminder_roles VALUES(?,?,?,?,?) ON CONFLICT(source_id,role,reminder_key) DO UPDATE SET value=excluded.value',
                     (op['source_id'], 'preparation', KEY, target_id, encoded(value)))
        receipt['readback'] = value
        b.db.execute("UPDATE operations SET state='verified',receipt=? WHERE id=?", (encoded(receipt), op['id']))
    return {'id': op['id'], 'state': 'verified', 'target_id': target_id}


def enable(b, proof_db, source_id, phone_evidence, workflow_factory, proof_page=None):
    """Activate only after actual user confirmation and fresh post-delivery reads."""
    from bridge import Blocked, Bridge, encoded, normalized
    from pathlib import Path
    if not isinstance(phone_evidence, dict) or any(phone_evidence.get(k) is not True for k in (
        'phone_display', 'cross_device', 'preparation_received', 'primary_received')) or not isinstance(phone_evidence.get('user_confirmation'),str) or not phone_evidence['user_confirmation'].strip():
        raise Blocked('phone display, cross-device and both actual notifications need user confirmation')
    from workflow import existing_registry
    proof = Bridge(existing_registry(proof_db))
    try:
        config = proof.config()
        if proof.status()['pending']:
            raise Blocked('pending proof operations cannot enable notifications')
        rs = records(proof, source_id)
        pair = proof.db.execute('SELECT * FROM pairs WHERE source_id=?', (source_id,)).fetchone()
        if len(rs) != 1 or not pair:
            raise Blocked('independently verified primary and preparation roles required')
        source = json.loads(pair['source'])
        if json.loads(rs[0]['value'])['source'] != source:
            raise Blocked('proof roles do not share the same verified source')
        times = schedule(source, config, datetime.min.replace(tzinfo=timezone.utc))
        if not times or any(v['at'] is None for v in times.values()) or max(datetime.fromisoformat(v['at']) for v in times.values()) >= datetime.now(timezone.utc):
            raise Blocked('post-delivery readback must follow both scheduled times')
        observed_at = datetime.fromisoformat(phone_evidence['observed_at'].replace('Z', '+00:00'))
        if observed_at.tzinfo is None or observed_at <= max(datetime.fromisoformat(v['at']) for v in times.values()) or observed_at > datetime.now(timezone.utc):
            raise Blocked('phone evidence must be after both notifications and not in the future')
        workflow = workflow_factory(proof)
        fresh_source, fresh_id = workflow._source(proof_page)
        if fresh_id != source_id or fresh_source != source:
            raise Blocked('fresh Notion proof source differs from the verified role source')
        snapshot = workflow.snapshot(source_id)
        primary = snapshot['tasks'][0]
        role = snapshot['reminder_roles'][rs[0]['target_id']]['task']
        if primary != json.loads(pair['target']):
            raise Blocked('primary native fields differ from verified delivery proof')
        baseline = proof.db.execute('SELECT target_id,actual FROM media_pairs WHERE source_id=?',(source_id,)).fetchone()
        import media
        if not baseline or baseline['target_id'] != primary['id'] or media.read_media(snapshot,primary['id']) != json.loads(baseline['actual']):
            raise Blocked('primary media differ from verified delivery proof')
        info = snapshot['media'][primary['id']]
        parents = ['https://app.notion.com/p/'+source['_parent_task'].replace('-','')] if source.get('_parent_task') else []
        children = sorted('https://app.notion.com/p/'+v.replace('-','') for v in source.get('_child_tasks',[]))
        if info.get('parent_count') != len(parents) or info.get('parent_urls') != parents or info.get('child_count') != len(children) or sorted(info.get('child_urls') or []) != children:
            raise Blocked('primary hierarchy differs from verified Notion proof')
        for name, task in (('primary', primary), ('preparation', role)):
            if task['completed'] or normalized(task, config)['reminders'] != [times[name]['at']]:
                raise Blocked('both single alarms must survive independent post-delivery reads')
        if snapshot['media'][primary['id']]['url'] != primary['url']:
            raise Blocked('primary visible URL is not verified')
        receipt = {'proof_db': str(Path(proof_db).resolve()), 'source_id': source_id,
                   'snapshot': snapshot, 'phone_evidence': phone_evidence}
        with b.transaction():
            if b.status()['pending']:
                raise Blocked('pending intent before activation')
            c = b.config()
            if c['account_id'] != config['account_id']:
                raise Blocked('delivery proof belongs to a different Apple account')
            if c.get('multi_reminder_mode') == 'separate_roles':
                return {'state': 'ALREADY_ENABLED'}
            identifier = str(uuid.uuid4())
            updated = {**c, 'multi_reminder_mode': 'separate_roles', 'multi_reminder_evidence': identifier}
            b.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?,?,0,?)',
                (identifier, 'capability', 'enable_reminder_roles', encoded(c), encoded(updated), 'null', 'verified', encoded(receipt)))
            b.db.execute('UPDATE config SET value=?', (encoded(updated),))
        return {'state': 'REMINDER_ROLES_ENABLED', 'operation_id': identifier}
    finally:
        proof.db.close()
