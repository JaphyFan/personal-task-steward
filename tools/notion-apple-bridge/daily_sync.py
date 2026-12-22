"""Prepare and verify a daily scan without routing around the single-task bridge."""

from contextlib import closing
from datetime import datetime, timedelta, timezone
import fcntl
import json
import os
import re
from pathlib import Path
import sqlite3
import sys
import uuid
from bridge_timezone import zone_for

from bridge import Blocked, Bridge, TRASH_DELETION, encoded, sid
from json_output import reserve_output, save_output
import reconciliation


RUNTIME = Path(__file__).resolve().parents[2] / '.local-runtime/notion-apple-bridge'
CHECKPOINT = RUNTIME / 'daily-sync-progress.json'
NEW_OVERLAP = timedelta(minutes=15)
REVIEW_DAYS = 7
BATCH_SIZE = 50
HISTORY = {'Done', 'Archived'}


def timestamp(value):
    try:
        result = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except (AttributeError, ValueError) as error:
        raise Blocked('invalid daily sync timestamp') from error
    if result.utcoffset() is None:
        raise Blocked('daily sync timestamps must include a time zone')
    return result


def page_url(source_id):
    return 'https://app.notion.com/p/' + uuid.UUID(source_id).hex


def _read_progress(path):
    if not path.exists():
        return {'reviewed': {}, 'new_through': {}}
    state = json.loads(path.read_text())
    if state.get('version') != 1:
        raise Blocked('unrecognized daily sync progress format')
    return state


class _ReadOnlyLedger:
    config = Bridge.config
    operation = Bridge.operation

    def __init__(self, db):
        self.db = db


def _registered_tasks(path):
    from workflow import existing_registry

    registry = existing_registry(path)
    with closing(sqlite3.connect(registry.as_uri() + '?mode=ro', uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute('BEGIN')
        ledger = _ReadOnlyLedger(db)
        config = ledger.config()
        source_ds = str(uuid.UUID(config['source_ds']))
        zone = zone_for(config.get('timezone', 'system'))
        pending = {row['source_id'] for row in db.execute(
            "SELECT source_id FROM operations WHERE state IN ('prepared','sent','unknown')")}
        pairs = {row['source_id']: row for row in db.execute(
            'SELECT source_id,target_id,source FROM pairs')}
        tasks = {}
        for source_id in sorted(set(pairs) | pending):
            if source_id not in config['source_ids']:
                continue
            pair = pairs.get(source_id)
            if pair and source_id not in pending:
                deleted = db.execute('''SELECT 1 FROM operations
                    WHERE source_id=? AND kind=? AND state='verified' AND dispatched=1
                    AND json_extract(desired,'$.id')=? AND json_extract(receipt,'$.readback.id')=?
                    AND json_extract(receipt,'$.readback.state')='missing' LIMIT 1''',
                                     (source_id, TRASH_DELETION, pair['target_id'], pair['target_id'])).fetchone()
                if deleted:
                    continue
            priority = source_id in pending or bool(reconciliation.unacknowledged_core(ledger, source_id))
            tasks[source_id] = {'registry': str(registry), 'zone': zone,
                                'status': json.loads(pair['source']).get('Status') if pair else None,
                                'priority': priority}
        return source_ds, tasks


def _sql(source_ds, columns, clause, params):
    table = 'collection://' + source_ds
    return {'data': {'mode': 'sql', 'data_source_urls': [table],
                     'query': f'SELECT {columns} FROM "{table}" {clause}', 'params': params}}


def plan(registries, progress, run_at, *, include_new=False, new_since=None):
    if not registries or (include_new and (new_since is None or run_at <= new_since)):
        raise Blocked('daily sync requires existing profiles and a cutoff after enrollment began')
    tasks = {}
    data_sources = set()
    for registry in registries:
        source_ds, entries = _registered_tasks(registry)
        if tasks.keys() & entries.keys():
            raise Blocked('daily sync found a page in more than one active profile')
        data_sources.add(source_ds)
        tasks.update(entries)
    if len(data_sources) != 1:
        raise Blocked('daily sync profiles must use the same official Notion Tasks data source')
    source_ds = data_sources.pop()
    state = _read_progress(progress)
    started = timestamp(state['started_at']) if 'started_at' in state else run_at
    for source_id, task in tasks.items():
        zone = task.pop('zone')
        today = run_at.astimezone(zone).date()
        last = state['reviewed'].get(task['registry'], {}).get(source_id)
        if last:
            due = timestamp(last).astimezone(zone).date() + timedelta(days=REVIEW_DAYS)
        else:
            due = started.astimezone(zone).date() + timedelta(days=uuid.UUID(source_id).int % REVIEW_DAYS)
        task['history_due'] = today >= due
    ids = list(tasks)
    presence = []
    for offset in range(0, len(ids), BATCH_SIZE):
        batch = ids[offset:offset + BATCH_SIZE]
        placeholders = ','.join('?' for _ in batch)
        presence.append({'key': str(len(presence)), 'ids': batch,
                         'request': _sql(source_ds, 'url, "Status"', f'WHERE url IN ({placeholders})',
                                         [page_url(source_id) for source_id in batch])})
    through = timestamp(state['new_through'][source_ds]) if source_ds in state['new_through'] else new_since
    if include_new:
        through = max(through, new_since)
        start = max(new_since, min(through, run_at) - NEW_OVERLAP)
    return {'state': 'DAILY_SYNC_PLAN', 'source_ds': source_ds, 'run_at': run_at.isoformat(),
            'registries': [str(Path(path).expanduser().resolve()) for path in registries],
            'started_at': started.isoformat(), 'new_base': through.isoformat() if through else None,
            'include_new': include_new,
            'new_range': {'start': start.isoformat(), 'end': run_at.isoformat()} if include_new else None,
            'tasks': tasks,
            'presence_queries': presence}


def new_query(source_ds, start, end, new_since):
    source_ds = str(uuid.UUID(source_ds))
    if new_since is None or not new_since <= timestamp(start) < timestamp(end):
        raise Blocked('invalid daily enrollment query window')
    return _sql(source_ds, 'url, createdTime, "Status"',
                'WHERE julianday(createdTime) >= julianday(?) AND julianday(createdTime) < julianday(?) '
                'ORDER BY createdTime, url LIMIT 100', [start, end])


def _rows(response, source_ds, limit):
    if (not isinstance(response, dict) or response.get('has_more') is not False
            or response.get('data_source_ids') != [source_ds] or not isinstance(response.get('results'), list)
            or len(response['results']) > limit):
        raise Blocked('Notion query did not return complete rows for this data source')
    rows = {}
    for row in response['results']:
        url = row['url']
        source_id = sid(url)
        if url != page_url(source_id) or source_id in rows:
            raise Blocked('duplicate or unexpected Notion row identity')
        rows[source_id] = row
    return rows


def select(plan, responses):
    tasks = plan['tasks']
    fetch, absence, deferred, fallback = [], [], [], []
    for batch in plan['presence_queries']:
        requested = batch['ids']
        try:
            rows = _rows(responses.get(batch['key']), plan['source_ds'], len(requested))
            if not rows.keys() <= set(requested):
                raise Blocked('Notion query returned a page outside this batch')
        except (ValueError, KeyError, TypeError, AttributeError):
            fetch.extend(requested)
            fallback.append(batch['key'])
            continue
        for source_id in requested:
            task = tasks[source_id]
            if source_id not in rows:
                fetch.append(source_id)
                absence.append(source_id)
            elif (task['priority'] or task['status'] not in HISTORY or task['history_due']
                  or rows[source_id].get('Status') != task['status']):
                fetch.append(source_id)
            else:
                deferred.append(source_id)
    fetch.sort(key=lambda source_id: not tasks[source_id]['priority'])
    return {'state': 'DAILY_SYNC_SELECTION', 'fetch': fetch, 'absence_candidates': absence,
            'deferred_history': deferred, 'fallback_batches': fallback}


def new_candidates(plan, windows, new_since):
    interval = plan['new_range']
    if new_since is None or interval is None:
        raise Blocked('this sync only covers registered tasks')
    position, end = timestamp(interval['start']), timestamp(interval['end'])
    base = timestamp(plan['new_base'])
    if (base < new_since or end != timestamp(plan['run_at'])
            or position != max(new_since, min(base, end) - NEW_OVERLAP) or position >= end):
        raise Blocked('daily enrollment window is inconsistent with the original cutoff and checkpoint')
    candidates = {}
    for window in windows:
        start, stop = timestamp(window['start']), timestamp(window['end'])
        if position != start or not start < stop <= end:
            raise Blocked('daily enrollment query windows must cover the range without gaps or overlaps')
        for source_id, row in _rows(window['result'], plan['source_ds'], 99).items():
            if not start <= timestamp(row['createdTime']) < stop or source_id in candidates:
                raise Blocked('Notion enrollment result outside its creation window or duplicated')
            candidates[source_id] = row
        position = stop
    if position != end:
        raise Blocked('daily enrollment query did not cover the full time range')
    return candidates


def _verified_result(source_id, result):
    return (isinstance(result, dict) and result.get('source_id') == source_id
            and result.get('state') == 'SYNCED' and result.get('core') == 'verified'
            and result.get('native_media') == 'verified' and type(result.get('repeat_operations')) is int
            and result['repeat_operations'] == 0 and not result.get('pending'))


def _classified(source_id, decision):
    return (_verified_result(source_id, decision)
            or isinstance(decision, dict) and isinstance(decision.get('reason'), str)
            and bool(decision['reason'].strip())
            and (decision.get('state') == 'registered' or decision.get('state') == 'excluded'
                 and decision.get('code') in ('inactive', 'non_ordinary', 'unsupported_timing',
                                              'destination_not_supported')))


def configured_scope():
    """Use only explicitly named local registries, never discover by glob or request."""
    config = json.loads((RUNTIME / 'daily-sync.json').read_text(encoding='utf-8'))
    names = config.get('registries') if isinstance(config, dict) else None
    if not isinstance(names, list) or not names:
        raise Blocked('daily sync needs an explicit nonempty registry list')
    paths = []
    for name in names:
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_-]+[.]sqlite', name):
            raise Blocked('expected a local registry filename')
        path = RUNTIME / name
        if path.is_symlink() or not path.is_file() or path.resolve() in paths:
            raise Blocked('registry missing, repeated or linked')
        paths.append(path.resolve())
    cutoff = config.get('new_since')
    return paths, timestamp(cutoff) if cutoff is not None else None


def _formal_scope(registries, configured):
    if not isinstance(registries, list) or not all(isinstance(item, str) for item in registries):
        raise Blocked('expected configured registry paths')
    actual = [Path(item).expanduser().resolve() for item in registries]
    if len(actual) != len(configured) or set(actual) != set(configured):
        raise Blocked('daily sync progress requires the full formal registry scope')


def _confirmed_pair(source_id, registries):
    for path in registries:
        if path.is_file():
            with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True)) as db:
                if db.execute('SELECT 1 FROM pairs WHERE source_id=?', (source_id,)).fetchone():
                    return True
    return False


def checkpoint(path, plan, results, windows, decisions, *, new_since=None):
    run_at = timestamp(plan['run_at'])
    source_ds = plan['source_ds']
    complete, reason = None, None
    if plan.get('include_new', False):
        try:
            candidates = new_candidates(plan, windows, new_since)
            complete = all(_classified(source_id, decisions.get(source_id)) for source_id in candidates)
            reason = None if complete else 'new candidate classification or readback incomplete'
        except (ValueError, KeyError, TypeError, AttributeError) as error:
            complete, reason = False, str(error)
    elif windows or decisions:
        raise Blocked('registered-only sync cannot record new enrollment evidence')
    lock = path.with_suffix('.lock')
    with os.fdopen(os.open(lock, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), 'r+') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        state = _read_progress(path)
        # Retain the earliest rollout start and do not regress successful observations.
        start = min(timestamp(state.get('started_at', plan['started_at'])), timestamp(plan['started_at']))
        state.update(version=1, started_at=start.isoformat())
        for source_id, result in results.items():
            task = plan['tasks'].get(source_id)
            if task and _verified_result(source_id, result):
                reviewed = state['reviewed'].setdefault(task['registry'], {})
                prior = reviewed.get(source_id)
                if not prior or run_at > timestamp(prior):
                    reviewed[source_id] = run_at.isoformat()
        advanced = False
        if complete is True:
            through = max(new_since, timestamp(state['new_through'].get(source_ds, new_since.isoformat())))
            advanced = timestamp(plan['new_base']) <= through < run_at
        if advanced:
            state['new_through'][source_ds] = run_at.isoformat()
        reserved = reserve_output(path)
        try:
            save_output(state, path, reserved)
        finally:
            reserved.unlink(missing_ok=True)
    return {'state': 'DAILY_SYNC_CHECKPOINT', 'new_cursor_advanced': advanced, 'new_query_complete': complete,
            'new_through': state['new_through'].get(source_ds), 'reason': reason}


def cli(args):
    from workflow import WORKFLOW_ERRORS

    try:
        if not args.input or args.db or args.operation_id or args.output:
            raise Blocked('daily sync accepts JSON input and returns results on stdout')
        packet = json.loads(sys.stdin.read() if args.input == '-' else Path(args.input).read_text())
        if not isinstance(packet, dict):
            raise Blocked('daily sync input must be a JSON object')
        registries, new_since = configured_scope()
        if args.command == 'daily-plan':
            if 'registries' in packet:
                _formal_scope(packet['registries'], registries)
            include_new = packet.get('include_new', False)
            if type(include_new) is not bool:
                raise Blocked('include_new must be a boolean')
            run_at = timestamp(packet['run_at'])
            if run_at > datetime.now(timezone.utc):
                raise Blocked('daily sync cutoff must be the actual run start')
            print(encoded(plan(registries, CHECKPOINT, run_at, include_new=include_new, new_since=new_since)))
            return 0
        scope = packet if args.command == 'daily-new-query' else packet['plan']
        if not isinstance(scope, dict):
            raise Blocked('invalid daily scope')
        if args.command != 'daily-new-query':
            _formal_scope(scope['registries'], registries)
        if any(_registered_tasks(path)[0] != scope['source_ds'] for path in registries):
            raise Blocked('daily data source differs from the configured profiles')
        if args.command == 'daily-checkpoint':
            packet['decisions'] = {source_id: decision for source_id, decision in packet['decisions'].items()
                                   if decision.get('state') != 'registered' or _confirmed_pair(source_id, registries)}
        handlers = {
            'daily-select': lambda: select(packet['plan'], packet['presence']),
            'daily-new-query': lambda: {'state': 'DAILY_SYNC_NEW_QUERY',
                                        'request': new_query(packet['source_ds'], packet['start'], packet['end'], new_since)},
            'daily-new-candidates': lambda: {'state': 'DAILY_SYNC_NEW_CANDIDATES',
                                             'candidates': new_candidates(packet['plan'], packet['windows'], new_since)},
            'daily-checkpoint': lambda: checkpoint(CHECKPOINT, packet['plan'], packet['results'],
                                                  packet['windows'], packet['decisions'], new_since=new_since),
        }
        print(encoded(handlers[args.command]()))
        return 0
    except WORKFLOW_ERRORS as error:
        print(encoded({'state': 'BLOCKED', 'reason': str(error)}))
        return 2
