"""Bounded Apple core reads for planning. No coordinator, migration or sync."""
from contextlib import closing
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import time
import uuid


RUNTIME = Path(__file__).resolve().parents[2] / '.local-runtime/notion-apple-bridge'
BINARY = RUNTIME / 'NotionAppleBridge.app/Contents/MacOS/NotionAppleBridge'
ALLOWLIST = RUNTIME / 'eventkit-allowlist.json'
TIMEOUT_SECONDS = 20
CORE_FIELDS = ('name', 'completed', 'completion_date', 'due_date', 'due_has_time',
               'due_components', 'priority', 'recurrence')


class ObservationGap(ValueError):
    """A missing observation, never evidence of an incomplete or deleted task."""


def stamp():
    return datetime.now(timezone.utc).isoformat()


def _direct_get(request, source_url):
    # This deliberately does not import bridge.native: its GUI transport may
    # leave launchctl jobs and snapshots behind after a timeout.
    return _scoped_get(request, source_url, _direct_read)


def _independent_get(request, source_url):
    return _scoped_get(request, source_url, _independent_read)


def _scoped_get(request, source_url, read):
    if (set(request) != {'provider', 'action', 'account_id', 'list_id', 'id'}
            or request.get('provider') != 'eventkit' or request.get('action') != 'get'
            or not all(isinstance(v, str) and v for v in request.values())):
        raise ObservationGap('invalid_get_request')
    try:
        allow = json.loads(ALLOWLIST.read_text())
        if (allow.get('account_id') != request['account_id']
                or request['list_id'] not in allow.get('list_ids', [])
                or source_url not in allow.get('managed_sources', {}).get(request['list_id'], [])):
            raise ObservationGap('outside_existing_allowlist')
        with tempfile.TemporaryDirectory(prefix='notion-apple-observe-') as folder:
            path = Path(folder) / 'request.json'
            with open(path, 'x', opener=lambda p, f: os.open(p, f, 0o600)) as stream:
                json.dump(request, stream)
            return read(path)
    except ObservationGap:
        raise
    except (OSError, ValueError, TypeError, AttributeError, subprocess.SubprocessError):
        # Never echo native output (which can include private task content),
        # retry through another transport, or turn cleanup failure into success.
        raise ObservationGap('native_or_cleanup_unavailable') from None


def _native_result(out, failed=False):
    try:
        result = json.loads(out)
    except ValueError:
        raise ObservationGap('native_unavailable' if failed else 'invalid_native_json') from None
    if not isinstance(result, dict):
        raise ObservationGap('invalid_native_object')
    if result.get('error') == 'blocked("Reminders permission is required")':
        raise ObservationGap('native_permission_unavailable')
    if failed or 'error' in result:
        raise ObservationGap('native_unavailable')
    return result


def _direct_read(path):
    child = subprocess.Popen([str(BINARY), str(path), str(ALLOWLIST)],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        try:
            out, _ = child.communicate(timeout=TIMEOUT_SECONDS)
        except subprocess.TimeoutExpired:
            raise ObservationGap('native_timeout') from None
        return _native_result(out, bool(child.returncode))
    finally:
        if child.poll() is None:
            child.kill()
            child.communicate()


def _independent_read(path):
    # Only used on explicit request. LaunchServices and the host retain their
    # execution controls. No direct retry or GUI job is scheduled on failure.
    output = path.with_name('stdout')
    output.touch(mode=0o600, exist_ok=False)
    deadline = time.monotonic() + TIMEOUT_SECONDS
    try:
        launch = subprocess.run(
            ['/usr/bin/open', '-g', '-n', '-a', str(BINARY.parents[2]),
             '--stdout', str(output), '--stderr', '/dev/null',
             '--args', str(path), str(ALLOWLIST)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise ObservationGap('independent_launch_timeout') from None
    if launch.returncode:
        raise ObservationGap('independent_launch_unavailable')
    while time.monotonic() < deadline:
        with output.open('rb') as stream:
            data = stream.read(65537)
        if len(data) > 65536:
            raise ObservationGap('invalid_native_json')
        if data.endswith(b'\n'):
            return _native_result(data)
        time.sleep(.05)
    raise ObservationGap('native_timeout')


def _registration(path, source_ids):
    path = Path(path).expanduser().resolve()
    if not path.is_file():
        raise ObservationGap('registry_missing')
    # Explicit transaction gives config, pair, role and pending one local view.
    # It ends before EventKit reads, so an editor is not locked for their duration.
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        row = db.execute('SELECT value FROM config WHERE id=1').fetchone()
        config = json.loads(row['value']) if row else None
        if (not isinstance(config, dict) or config.get('provider') != 'eventkit'
                or config.get('managed_only') is not True
                or not all(isinstance(config.get(k), str) and config[k] for k in ('account_id', 'list_id'))
                or not isinstance(config.get('source_ids'), list)):
            raise ObservationGap('registry_scope_unavailable')
        entries = {}
        for source_id in source_ids:
            pair = db.execute('SELECT * FROM pairs WHERE source_id=?', (source_id,)).fetchone()
            roles = [dict(r) for r in db.execute(
                'SELECT * FROM reminder_roles WHERE source_id=? ORDER BY role,reminder_key', (source_id,))]
            pending = [dict(r) for r in db.execute(
                "SELECT id,kind,state,dispatched FROM operations WHERE source_id=? "
                "AND state IN ('prepared','sent','unknown') ORDER BY id", (source_id,))]
            entries[source_id] = {'pair': dict(pair) if pair else None, 'roles': roles, 'pending': pending}
        return config, entries


def _targets(config, source_id, entry):
    if source_id not in config['source_ids']:
        raise ObservationGap('source_not_registered')
    pair = entry['pair']
    if not pair or pair.get('retired') != 0 or not pair.get('target_id'):
        raise ObservationGap('active_pair_missing')
    roles = entry['roles']
    if len(roles) > 1 or any(r.get('role') != 'preparation' or r.get('reminder_key') != 'reminder1' for r in roles):
        raise ObservationGap('role_registration_unavailable')
    result = [('primary', pair['target_id'])] + [('preparation', r['target_id']) for r in roles]
    ids = [target for _, target in result]
    if any(not isinstance(t, str) or not t for t in ids) or len(set(ids)) != len(ids):
        raise ObservationGap('target_identity_unavailable')
    return result


def _validate(row, config, target_id, source_url):
    if (not isinstance(row, dict) or row.get('id') != target_id
            or row.get('account_id') != config['account_id']
            or row.get('list_id') != config['list_id'] or row.get('url') != source_url):
        raise ObservationGap('target_identity_drift')
    if (any(k not in row for k in CORE_FIELDS) or type(row['completed']) is not bool
            or type(row['due_has_time']) is not bool or not isinstance(row['recurrence'], list)
            or not isinstance(row['name'], str) or type(row['priority']) is not int):
        raise ObservationGap('native_core_incomplete')
    for k in ('completion_date', 'due_date'):
        if row[k] is not None:
            try:
                raw = row[k]
                if not isinstance(raw, str):
                    raise TypeError()
                value = datetime.fromisoformat(raw[:-1] + '+00:00' if raw.endswith('Z') else raw)
                if value.tzinfo is None:
                    raise ValueError()
            except (ValueError, TypeError):
                raise ObservationGap('native_date_unavailable') from None
    return {k: row[k] for k in CORE_FIELDS}


def _state(states):
    return 'observed' if states and all(s == 'observed' for s in states) else (
        'partial' if any(s in ('observed', 'partial') for s in states) else 'unobserved')


def observe(path, source_ids, *, independent_app=False):
    result = {'state': 'unobserved', 'sources': [], 'registry_observed_at': stamp(),
              'atomic_snapshot': False, 'visible_url_observed': False,
              'media_observed': False, 'notifications_verified': False}
    if independent_app:
        result['transport'] = 'independent_app'
    read = _independent_get if independent_app else _direct_get
    try:
        if not isinstance(source_ids, list) or not source_ids or len(source_ids) > 50:
            raise ObservationGap('select_1_to_50_registered_source_ids')
        ids = [str(uuid.UUID(s)) for s in source_ids]
        if len(ids) != len(set(ids)):
            raise ObservationGap('duplicate_source_ids')
        before_config, before = _registration(path, ids)
        claimed = set()
        for source_id in ids:
            entry = before[source_id]
            item = {'source_id': source_id, 'state': 'unobserved', 'pending': entry['pending'], 'targets': []}
            result['sources'].append(item)
            try:
                targets = _targets(before_config, source_id, entry)
                if claimed.intersection(t for _, t in targets):
                    raise ObservationGap('duplicate_registered_target')
                claimed.update(t for _, t in targets)
            except ObservationGap as exc:
                item['gap'] = str(exc)
                continue
            source_url = 'https://app.notion.com/p/' + source_id.replace('-', '')
            for role, target_id in targets:
                target = {'role': role, 'target_id': target_id, 'state': 'unobserved', 'started_at': stamp()}
                item['targets'].append(target)
                request = {k: before_config[k] for k in ('provider', 'account_id', 'list_id')}
                request.update(action='get', id=target_id)
                try:
                    row = read(request, source_url)
                    target['fields'] = _validate(row, before_config, target_id, source_url)
                    target['state'] = 'observed'
                    target['observed_at'] = stamp()
                except ObservationGap as exc:
                    target['gap'] = str(exc)
            item['state'] = _state([t['state'] for t in item['targets']])
        after_config, after = _registration(path, ids)
        result['registration_checked_at'] = stamp()
        for item in result['sources']:
            source_id = item['source_id']
            if before_config != after_config or before[source_id] != after[source_id]:
                item.update(state='unobserved', gap='registration_changed', targets=[], pending=[])
        result['state'] = _state([i['state'] for i in result['sources']])
    except (ObservationGap, OSError, sqlite3.Error, ValueError, TypeError, AttributeError):
        # A failed final recheck also invalidates all earlier native observations.
        result.update(state='unobserved', sources=[], gap='registry_or_request_unavailable')
    return result


def cli(args):
    """Route before workflow's output reservation or writable coordinator."""
    import sys
    if args.output or args.url_ui or args.operation_id or args.shortcut_id or not args.db or not args.input:
        result = {'state': 'unobserved', 'gap': 'observe_requires_db_and_input_only', 'sources': []}
    else:
        try:
            q = json.loads(sys.stdin.read() if args.input == '-' else Path(args.input).read_text())
            if not isinstance(q, dict) or set(q) != {'source_ids'}:
                raise ValueError()
            result = observe(args.db, q['source_ids'], independent_app=args.independent_app)
        except (OSError, ValueError, TypeError):
            result = {'state': 'unobserved', 'gap': 'invalid_observation_input', 'sources': []}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result['state'] == 'observed' else 2
