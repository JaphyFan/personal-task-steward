"""Bind exceptional completed-reminder decisions to independently observed fields."""

from datetime import datetime, timezone
import hashlib
import json
import uuid

from bridge import Blocked, encoded, normalized, write_fields
import media
import reconciliation
import reminder_roles


DATE_FIELDS = {'due_date', 'allday_due_date', 'due_components', 'due_has_time'}
ALARM_FIELDS = {'alarms', 'remind_me_date'}


def evidence_frame(source, target, observation, baseline):
    return {'source': source, 'target': {k: v for k, v in target.items() if k != 'modification_date'},
            'baseline': baseline, 'media': media.observation(observation, target['id'])}


def reference(frame):
    return hashlib.sha256(encoded(frame).encode()).hexdigest()


def ordinary_scope(bridge, source, source_id, task, observation):
    if (source['Status'] != bridge.config()['done_status'] or not task or not task['completed']
            or source.get('_native_policy') or reminder_roles.records(bridge, source_id)):
        raise Blocked('historical disposition requires an original completed ordinary main item')
    reconciliation.ordinary(source, task, observation)
    if observation.get('url') != task['url']:
        raise Blocked('historical disposition requires the exact independently observed URL')
    registered = bridge.db.execute('SELECT value FROM native_pairs WHERE source_id=? AND target_id=?',
                                   (source_id, task['id'])).fetchone()
    if registered and any(json.loads(registered[0]).get(field) for field in
                          ('early_minutes', 'urgent', 'recurrence', 'geofence', 'when_messaging')):
        raise Blocked('registered native reminder features require their own completion workflow')


def plan(workflow, source, source_id, snapshot, request):
    bridge = workflow.b
    config = bridge.config()
    pair = bridge.db.execute('SELECT * FROM pairs WHERE source_id=?', (source_id,)).fetchone()
    current = bridge.targets(snapshot).get(pair['target_id']) if pair else None
    if not current:
        raise Blocked('historical disposition requires an original completed ordinary main item')
    observation = snapshot['media'][current['id']]
    ordinary_scope(bridge, source, source_id, current, observation)
    workflow._preflight(source, snapshot)
    previous = json.loads(pair['target'])
    keys = set(previous) | set(current)
    protected = keys - DATE_FIELDS - ALARM_FIELDS - {'start_date', 'modification_date', 'completed', 'completion_date'}
    if (any(previous.get(key) != current.get(key) for key in protected)
            or previous['completed'] and previous.get('completion_date') != current.get('completion_date')):
        raise Blocked('completed reminder identity or protected fields have changed')
    baseline = reconciliation.baseline(bridge, pair)
    if not baseline:
        raise Blocked('historical disposition requires a verified common baseline')
    left = reconciliation.source_values(source, config)
    right = reconciliation.target_values(current, observation)
    if not all(left[group] == right[group] for group in ('title', 'priority', 'tags')):
        raise Blocked('reconcile independent title, priority or tag changes before historical disposition')
    frame = evidence_frame(source, current, observation, baseline)
    scope = {'source_id': source_id, 'target_id': current['id'], 'role': 'primary',
             'conflict_ref': reference(frame)}
    action = request.get('action')
    if action == 'inspect':
        return workflow._next('COMPLETION_RESOLUTION_REQUIRED', source_id, resolution=scope,
                              history={k: current.get(k) for k in sorted(DATE_FIELDS | ALARM_FIELDS | {'start_date'})})
    if any(request.get(key) != value for key, value in scope.items()):
        raise Blocked('completed history evidence changed; observe again')
    if set(request) - set(scope) - {'action', 'fields', 'alarm'}:
        raise Blocked('unsupported completed history request fields')

    fields = request.get('fields')
    if (not isinstance(fields, list) or not all(isinstance(field, str) for field in fields)
            or len(set(fields)) != len(fields) or set(fields) - {'due', 'start', 'alarms'}):
        raise Blocked('exact historical fields are required')
    if action == 'preserve_apple_history' and not fields and 'alarm' not in request:
        desired = None
    elif action == 'clear_apple_fields' and fields:
        desired = clear_projection(current, config, fields, request.get('alarm'))
        if not write_fields(desired, current, config):
            desired = None
    else:
        raise Blocked('unsupported historical disposition')

    operation_id = str(uuid.uuid4())
    with bridge.transaction():
        workflow._pending(source_id)
        fresh_pair = bridge.db.execute('SELECT * FROM pairs WHERE source_id=?', (source_id,)).fetchone()
        if fresh_pair != pair or reconciliation.baseline(bridge, fresh_pair) != baseline:
            raise Blocked('completed history binding changed; observe again')
        if desired is None:
            reconciliation.remember(bridge, source, current, observation, ('date', 'completion'))
            bridge.db.execute('UPDATE pairs SET source=?,target=? WHERE source_id=?',
                              (encoded(source), encoded(current), source_id))
            bridge.db.execute('''INSERT INTO operations
                (id,source_id,kind,source,desired,target_before,state,receipt)
                VALUES(?,?,'completed_history_preserved',?,?,?,'verified',?)''',
                (operation_id, source_id, encoded(source), encoded(request), encoded(current),
                 encoded({'observed': frame, 'accepted_at': datetime.now(timezone.utc).isoformat()})))
            return workflow._next('COMPLETION_HISTORY_VERIFIED', source_id,
                                  target_id=current['id'], fields=fields)
        desired['historical_clear'] = request
        bridge.db.execute('''INSERT INTO operations
            (id,source_id,kind,source,desired,target_before,state)
            VALUES(?,?,'target_update',?,?,?,'prepared')''',
            (operation_id, source_id, encoded(source), encoded(desired), encoded(current)))
    return workflow._next('PLANNED', source_id, bridge.operation(operation_id))


def clear_projection(current, config, fields, alarm):
    fields = set(fields)
    if ('start' in fields and 'due' not in fields
            or 'due' in fields and current.get('start_date') and 'start' not in fields):
        raise Blocked('the native adapter clears Due and start together')
    alarms = current.get('alarms') or []
    if alarm is not None and ('alarms' not in fields or alarms != [alarm]):
        raise Blocked('the native adapter cannot clear only the selected alarm')
    if 'due' in fields and 'alarms' not in fields and any(not item.get('absolute') for item in alarms):
        raise Blocked('clearing the date would remove the anchor of a relative alarm')
    if any(item.get('geofence') for item in alarms):
        raise Blocked('historical cleanup of a location trigger is unavailable')
    desired = normalized(current, config)
    desired['due_kind'] = 'time' if desired['native_has_time'] else 'day' if desired['native_due'] else None
    if 'due' in fields:
        desired.update(native_due=None, native_day=None, native_has_time=False, due_kind=None)
    else:
        desired['preserve_history'] = not ('alarms' in fields)
    if 'alarms' in fields:
        desired.update(reminder=None, reminders=[])
    allowed = ({'due_date', 'allday_due_date'} if 'due' in fields else set()) | (
        {'remind_me_date', 'reminder_dates'} if 'alarms' in fields else set())
    if not set(write_fields(desired, current, config)) <= allowed:
        raise Blocked('historical cleanup would change unrequested fields')
    return desired


def validate_claim(bridge, operation, source, target, snapshot, request):
    expected = operation['desired']['historical_clear']
    if expected != request:
        raise Blocked('the same historical disposition authorization is required')
    observation = snapshot.get('media', {}).get(target['id'], {})
    ordinary_scope(bridge, source, operation['source_id'], target, observation)
    pair = bridge.db.execute('SELECT * FROM pairs WHERE source_id=? AND target_id=?',
                             (operation['source_id'], target['id'])).fetchone()
    baseline = reconciliation.baseline(bridge, pair) if pair else None
    if not baseline or reference(evidence_frame(source, target, observation, baseline)) != expected['conflict_ref']:
        raise Blocked('completed history evidence changed; observe again')


def verify_clear(bridge, operation, source, target, snapshot):
    observation = snapshot.get('media', {}).get(target['id'], {})
    ordinary_scope(bridge, source, operation['source_id'], target, observation)
    allowed = {'modification_date'}
    fields = operation['desired']['historical_clear']['fields']
    if 'due' in fields:
        allowed.update(DATE_FIELDS)
    if 'start' in fields:
        allowed.add('start_date')
    if 'alarms' in fields:
        allowed.update(ALARM_FIELDS)
    before = operation['target_before']
    if any(before.get(key) != target.get(key) for key in (set(before) | set(target)) - allowed):
        raise Blocked('history cleanup changed a protected field')
