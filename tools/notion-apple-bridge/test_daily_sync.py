from contextlib import redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bridge import Bridge, TRASH_DELETION, encoded
import daily_sync as daily


def key(n):
    return f'00000000-0000-4000-a000-{n:012x}'


class DailySyncTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.registry = self.root / 'registry.sqlite'
        self.state = self.root / 'progress.json'
        self.settings = self.root / 'daily-sync.json'
        self.cutoff = datetime(2026, 12, 6, tzinfo=timezone.utc)
        self.settings.write_text(json.dumps({'registries': [self.registry.name], 'new_since': self.cutoff.isoformat()}))
        runtime = patch.object(daily, 'RUNTIME', self.root)
        runtime.start()
        self.addCleanup(runtime.stop)
        self.bridge = Bridge(self.registry)
        self.addCleanup(self.bridge.db.close)
        self.ds = key(99)
        self.start = datetime(2026, 12, 7, 2, tzinfo=timezone.utc)
        config = {'provider': 'eventkit', 'managed_only': True, 'source_ds': self.ds,
                  'source_ids': [key(n) for n in range(1, 9)]}
        self.bridge.db.execute('INSERT INTO config VALUES(1,?)', (encoded(config),))

    def checkpoint(self, *args):
        return daily.checkpoint(self.state, *args, new_since=self.cutoff)

    def test_no_scope_does_not_discover_registries_or_create_progress(self):
        with patch.object(daily, 'RUNTIME', self.root / 'unconfigured'):
            with self.assertRaises(FileNotFoundError):
                daily.configured_scope()
        self.assertFalse(self.state.exists())

    def test_bad_scope_missing_duplicate_traversal_and_symlink(self):
        (self.root / 'link.sqlite').symlink_to(self.registry)
        for names in ([], ['missing.sqlite'], ['../other.sqlite'], ['link.sqlite'], [self.registry.name] * 2):
            with self.subTest(names=names), self.assertRaises(daily.Blocked):
                self.settings.write_text(json.dumps({'registries': names}))
                daily.configured_scope()

    def test_request_cannot_extend_local_scope_or_implicitly_enroll(self):
        self.settings.write_text(json.dumps({'registries': [self.registry.name], 'new_since': None}))
        paths, since = daily.configured_scope()
        with self.assertRaises(daily.Blocked):
            daily._formal_scope([str(self.root / 'other.sqlite')], paths)
        self.assertIsNone(daily.plan(paths, self.state, self.start)['new_range'])
        with self.assertRaises(daily.Blocked):
            daily.plan(paths, self.state, self.start, include_new=True, new_since=since)
        with self.assertRaises(daily.Blocked):
            daily.new_query(self.ds, self.cutoff.isoformat(), self.start.isoformat(), since)

    def pair(self, number, status):
        self.bridge.db.execute('INSERT INTO pairs VALUES(?,?,?,?,0)',
                               (key(number), f'apple-{number}', encoded({'Status': status}), '{}'))

    def operation(self, number, kind, state, target, dispatched):
        receipt = {'readback': {'id': target, 'state': 'missing'}} if state == 'verified' else {}
        self.bridge.db.execute('INSERT INTO operations(id,source_id,kind,source,desired,state,dispatched,receipt) '
                               'VALUES(?,?,?,?,?,?,?,?)',
                               (key(number + 20), key(number), kind, '{}', encoded({'id': target}), state,
                                dispatched, encoded(receipt)))

    def envelope(self, rows, *, more=False):
        return {'results': rows, 'has_more': more, 'data_source_ids': [self.ds]}

    def test_cli_uses_formal_scope_by_default_and_keeps_explicit_scope_compatible(self):
        from workflow import main

        self.pair(1, 'Not Started')
        self.pair(2, 'Done')
        results = []
        for options in ({'include_new': False}, {'include_new': True}, {}, {'registries': [str(self.registry)]}):
            value = {'run_at': self.start.isoformat(), **options}
            out = StringIO()
            with patch.object(daily, 'CHECKPOINT', self.state), \
                    patch('sys.argv', ['run.py', 'daily-plan', '--input', '-']), \
                    patch('sys.stdin', StringIO(json.dumps(value))), redirect_stdout(out):
                status = main()
            self.assertEqual(0, status, out.getvalue())
            results.append(json.loads(out.getvalue()))
        self.assertIsNone(results[0]['new_range'])
        self.assertEqual(results[2:], [results[0]] * 2)
        self.assertEqual(daily.timestamp(results[1]['new_range']['start']), self.cutoff)
        self.assertEqual(results[0]['tasks'], results[1]['tasks'])
        self.assertEqual(results[0]['presence_queries'], results[1]['presence_queries'])

    def test_registered_only_checkpoint_records_review_without_advancing_enrollment(self):
        self.pair(2, 'Done')
        scheduled = daily.plan([self.registry], self.state, self.start, include_new=True, new_since=self.cutoff)
        evidence = [{**scheduled['new_range'], 'result': self.envelope([])}]
        self.checkpoint(scheduled, {}, evidence, {})
        manual = daily.plan([self.registry], self.state, self.start + timedelta(days=1), include_new=False)
        result = {'state': 'SYNCED', 'source_id': key(2), 'core': 'verified',
                  'native_media': 'verified', 'repeat_operations': 0}
        checkpoint = self.checkpoint(manual, {key(2): result}, [], {})
        self.assertFalse(checkpoint['new_cursor_advanced'])
        self.assertIsNone(checkpoint['new_query_complete'])
        self.assertEqual(self.start, daily.timestamp(checkpoint['new_through']))
        self.assertEqual(manual['run_at'], daily._read_progress(self.state)['reviewed'][str(self.registry.resolve())][key(2)])

    def test_only_stable_history_is_deferred(self):
        for n in range(1, 8):
            self.pair(n, 'Not Started' if n == 1 else 'Done')
        self.operation(3, 'target_update', 'unknown', 'apple-3', 1)
        self.operation(6, TRASH_DELETION, 'verified', 'apple-6', 1)
        self.operation(7, TRASH_DELETION, 'verified', 'preparation-7', 1)
        plan = daily.plan([self.registry], self.state, self.start, include_new=True, new_since=self.cutoff)
        self.assertNotIn(key(6), plan['tasks'])
        batch = plan['presence_queries'][0]
        rows = [{'url': daily.page_url(key(n)), 'Status': 'Not Started' if n in (1, 4) else 'Done'}
                for n in (1, 2, 3, 4, 7)]
        selected = daily.select(plan, {batch['key']: self.envelope(rows)})
        self.assertEqual({key(1), key(3), key(4), key(5)}, set(selected['fetch']))
        self.assertEqual([key(5)], selected['absence_candidates'])
        self.assertEqual([key(2), key(7)], selected['deferred_history'])
        self.assertEqual([], daily.select(plan, {batch['key']: self.envelope(rows, more=True)})['absence_candidates'])
        self.assertEqual(set(plan['tasks']), set(daily.select(plan, {})['fetch']))

    def test_incomplete_windows_and_unresolved_candidate_hold_cursor(self):
        plan = daily.plan([self.registry], self.state, self.start, include_new=True, new_since=self.cutoff)
        window = plan['new_range']
        row = {'url': daily.page_url(key(8)), 'createdTime': (self.start - timedelta(hours=1)).isoformat(),
               'Status': 'Not Started'}
        evidence = [{**window, 'result': self.envelope([row])}]
        self.assertFalse(self.checkpoint(plan, {}, evidence, {})['new_cursor_advanced'])
        self.assertFalse(self.checkpoint(plan, {},
                         [{**window, 'result': self.envelope([], more=True)}], {})['new_cursor_advanced'])
        decision = {key(8): {'state': 'excluded', 'code': 'destination_not_supported',
                             'reason': 'no supported destination'}}
        self.assertTrue(self.checkpoint(plan, {}, evidence, decision)['new_cursor_advanced'])
        newer = daily.plan([self.registry], self.state, self.start + timedelta(days=1), include_new=True, new_since=self.cutoff)
        self.assertEqual(self.start - daily.NEW_OVERLAP, daily.timestamp(newer['new_range']['start']))

    def test_shortened_query_cannot_advance_to_the_later_plan_cutoff(self):
        plan = daily.plan([self.registry], self.state, self.start, include_new=True, new_since=self.cutoff)
        shortened = {**plan['new_range'], 'end': (self.start - timedelta(hours=1)).isoformat()}
        edited = {**plan, 'new_range': shortened}
        result = self.checkpoint(edited, {}, [{**shortened, 'result': self.envelope([])}], {})
        self.assertFalse(result['new_cursor_advanced'])
        self.assertIn('original cutoff', result['reason'])

    def test_history_returns_when_due_and_only_success_advances_its_review(self):
        self.pair(2, 'Done')
        plan = daily.plan([self.registry], self.state, self.start, include_new=True, new_since=self.cutoff)
        done = self.envelope([{'url': daily.page_url(key(2)), 'Status': 'Done'}])
        self.assertEqual([key(2)], daily.select(plan, {'0': done})['deferred_history'])
        self.checkpoint(plan, {}, [], {})
        due = daily.plan([self.registry], self.state, self.start + timedelta(days=7))
        self.assertEqual([key(2)], daily.select(due, {'0': done})['fetch'])
        self.checkpoint(due, {key(2): {'state': 'SYNCED'}}, [], {})
        self.assertEqual([key(2)], daily.select(due, {'0': done})['fetch'])
        result = {'state': 'SYNCED', 'source_id': key(2), 'core': 'verified',
                  'native_media': 'verified', 'repeat_operations': 0}
        self.checkpoint(due, {key(2): result}, [], {})
        next_day = daily.plan([self.registry], self.state, self.start + timedelta(days=8))
        self.assertEqual([key(2)], daily.select(next_day, {'0': done})['deferred_history'])
