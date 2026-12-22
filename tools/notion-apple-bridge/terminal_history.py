"""Supersede an evidenced legacy cleanup without replaying or claiming success."""
from datetime import datetime, timezone
import json

from bridge import Blocked, encoded, equal_source, normalized, observed
import media
import native_result
import reconciliation
from recovery_evidence import stopped_before_observations


def paired_source_matches(previous, source):
    """Only fill newly observed derived keys; never hide a business/source edit."""
    previous = dict(previous)
    if (previous.get('_body_hash') and previous.get('_body_hash') == source.get('_body_hash')
            and '_task_summary' not in previous and '_task_summary' in source):
        previous['_task_summary'] = source['_task_summary']
    for key, empty in (('Parent Task', []), ('Subtasks', []), ('_parent_task', None), ('_child_tasks', [])):
        if key not in previous and key in source and source[key] == empty:
            previous[key] = empty
    return equal_source(previous, source, completed=True)


def resolve(workflow, page, operation_id, stop):
    source, source_id = workflow._source(page)
    b = workflow.b
    op = workflow._pending(source_id, operation_id)
    receipt = json.loads(op['receipt'] or '{}')
    before = op['target_before']
    config = b.config()
    if (config.get('provider') != 'eventkit' or op['kind'] != 'target_update'
            or op['state'] not in ('sent', 'unknown') or op['dispatched'] != 1
            or source != op['source'] or source['Status'] != config['done_status']
            or not isinstance(before, dict) or before.get('completed') is not True
            or source.get('_native_policy') or before.get('recurrence')
            or b.db.execute('SELECT 1 FROM reminder_roles WHERE source_id=?', (source_id,)).fetchone()
            or b.db.execute('SELECT 1 FROM native_pairs WHERE source_id=?', (source_id,)).fetchone()):
        raise Blocked('only an issued legacy cleanup of an ordinary completed main can be superseded')
    pair = b.db.execute('SELECT * FROM pairs WHERE source_id=?', (source_id,)).fetchone()
    if (not pair or pair['target_id'] != before['id'] or json.loads(pair['target']) != before
            or not paired_source_matches(json.loads(pair['source']), source)):
        raise Blocked('original paired source and physical baseline required')
    common = b.db.execute('SELECT value FROM sync_common WHERE source_id=?', (source_id,)).fetchone()
    common_value = json.loads(common['value']) if common else {}
    if (common_value.get('source', {}).get('completion') != config['done_status']
            or common_value.get('target', {}).get('completion') is not True):
        raise Blocked('verified shared completion baseline required')
    # Do not reinterpret completion as proven merely because both sides now say Done.
    proofs = b.db.execute("SELECT id FROM operations WHERE source_id=? AND state='verified' "
                         "AND kind IN ('notion_update','notion_complete') ORDER BY rowid DESC", (source_id,))
    completion_proof = None
    for row in proofs:
        proof = b.operation(row['id'])
        proof_receipt = json.loads(proof['receipt'] or '{}')
        if proof['kind'] == 'notion_update':
            proved_source = proof_receipt.get('readback')
            patch = proof['desired'].get('properties')
            proved_target = proof_receipt.get('target_readback')
            if 'completion' not in proof['desired'].get('groups', []):
                continue
        else:
            proved_source = {**proof['source'], 'Status': config['done_status']}
            patch = proof['desired']
            proved_target = proof['target_before']
        if (patch == {'Status': config['done_status']} and proved_target == before
                and isinstance(proved_source, dict) and proved_source.get('Status') == config['done_status']
                and equal_source(proved_source, source, completed=True)):
            completion_proof = proof['id']
            break
    if completion_proof is None:
        raise Blocked('independently verified original completion writeback required')
    try:
        request = json.loads(receipt['native_request_bytes'])
    except (KeyError, TypeError, ValueError):
        raise Blocked('original request manifest required') from None
    if not isinstance(request, dict):
        raise Blocked('original request object required')
    fields = request.get('desired', {})
    wanted_request = {'action': 'update', 'provider': 'eventkit',
        'account_id': config['account_id'], 'list_id': config['list_id'],
        'operation_id': operation_id, 'id': before['id'], 'expected': before,
        'desired': fields, 'preserve_native_features': False}
    saved_manifest = {key: receipt.get(key) for key in native_result.manifest(request)}
    if (request != wanted_request or native_result.manifest(request) != saved_manifest
            or receipt.get('native_request_fields') != fields
            or not isinstance(fields, dict) or 'remind_me_date' not in fields
            or fields['remind_me_date'] is not None or set(fields) - {'remind_me_date', 'body'}
            or 'body' in fields and fields['body'] != op['desired']['body']):
        raise Blocked('only the exact original alarm-clear plus optional notes request can resolve')
    prior = normalized(before, config)
    intended = {**prior, 'body': fields.get('body', before['body']), 'reminder': None, 'reminders': []}
    if not prior['reminders'] or observed(op['desired']) != intended:
        raise Blocked('original desired frame contains unrelated effects')
    result = receipt.get('native_result')
    expected_partial = {**before, 'body': fields.get('body', before['body'])}
    comparable = lambda value: {key: val for key, val in value.items() if key != 'modification_date'}
    if (not isinstance(result, dict) or 'error' in result
            or comparable(result) != comparable(expected_partial)):
        raise Blocked('normal adapter return must prove exactly the known partial effect')

    snapshot = workflow.raw_snapshot(source_id)
    tasks = b.targets(snapshot)
    current = tasks.get(before['id'])
    if len(tasks) != 1 or current is None or comparable(current) != comparable(expected_partial):
        raise Blocked('fresh original target differs from the known partial effect')
    info = snapshot['media'][before['id']]
    reconciliation.ordinary(source, current, info)
    if info.get('parent_urls') != [] or info.get('child_urls') != []:
        raise Blocked('complete zero-parent and zero-child frame required')
    if any(alarm.get('geofence') for alarm in current.get('alarms', [])):
        raise Blocked('location triggers are outside completed history recovery')
    actual = media.read_media(snapshot, before['id'])
    saved_media = b.db.execute('SELECT target_id,actual FROM media_pairs WHERE source_id=?', (source_id,)).fetchone()
    if not saved_media or saved_media['target_id'] != before['id'] or actual != json.loads(saved_media['actual']):
        raise Blocked('protected media differs from original verified baseline')
    stopped_before_observations(receipt.get('issued_at'), stop,
                                snapshot.get('core_observed_at'), info.get('observed_at'))
    resolution = {'policy': 'preserve_completed_history/v1', 'completion_operation_id': completion_proof,
        'outcome': 'partial_effect_preserved', 'resolved_at': datetime.now(timezone.utc).isoformat(),
        'stop': stop, 'source_readback': source, 'target_readback': current,
        'media_readback': info, 'core_observed_at': snapshot['core_observed_at'],
        'remote_writes': 0, 'original_intent_verified': False}
    with b.transaction():
        if b.operation(operation_id) != op or [item['id'] for item in b.status()['pending']] != [operation_id]:
            raise Blocked('original intent changed during recovery')
        fresh_pair = b.db.execute('SELECT * FROM pairs WHERE source_id=?', (source_id,)).fetchone()
        fresh_common = b.db.execute('SELECT value FROM sync_common WHERE source_id=?', (source_id,)).fetchone()
        fresh_media = b.db.execute('SELECT target_id,actual FROM media_pairs WHERE source_id=?', (source_id,)).fetchone()
        if (not fresh_pair or dict(fresh_pair) != dict(pair)
                or not fresh_common or dict(fresh_common) != dict(common)
                or not fresh_media or dict(fresh_media) != dict(saved_media)
                or b.config() != config or b.operation(completion_proof) != proof
                or b.db.execute('SELECT 1 FROM reminder_roles WHERE source_id=?', (source_id,)).fetchone()
                or b.db.execute('SELECT 1 FROM native_pairs WHERE source_id=?', (source_id,)).fetchone()):
            raise Blocked('original pairing or verified baselines changed during recovery')
        # The completion group already has its original verified proof. No other
        # shared field group is acknowledged by this recovery.
        receipt['completed_history_resolution'] = resolution
        b.db.execute('UPDATE pairs SET source=?,target=? WHERE source_id=?',
                     (encoded(source), encoded(current), source_id))
        b.db.execute("UPDATE operations SET state='superseded',receipt=? WHERE id=?",
                     (encoded(receipt), operation_id))
    return {'state': 'SUPERSEDED', 'source_id': source_id, 'operation_id': operation_id,
            'outcome': 'partial_effect_preserved', 'remote_writes': 0,
            'next': {'action': 'fetch_notion_page', 'page_id': source_id, 'then': 'sync'}}
