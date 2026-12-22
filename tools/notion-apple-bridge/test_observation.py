"""Read-only observation tests: real SQLite and subprocesses; no Apple access."""
import contextlib
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import observation


SOURCE = '12345678-1234-1234-1234-123456789abc'
OTHER = '22222222-2222-2222-2222-222222222222'
URL = 'https://app.notion.com/p/' + SOURCE.replace('-', '')


class ObservationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.path = self.root / 'registry.sqlite'
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        self.db.executescript('''
          CREATE TABLE config(id INTEGER PRIMARY KEY, value TEXT);
          CREATE TABLE pairs(source_id TEXT PRIMARY KEY, target_id TEXT, source TEXT, target TEXT, retired INTEGER);
          CREATE TABLE operations(id TEXT, source_id TEXT, kind TEXT, state TEXT, dispatched INTEGER);
          CREATE TABLE reminder_roles(source_id TEXT, role TEXT, reminder_key TEXT, target_id TEXT, value TEXT);
          CREATE TABLE sync_common(source_id TEXT, value TEXT);
        ''')
        config = {'provider': 'eventkit', 'managed_only': True, 'account_id': 'account',
                  'list_id': 'list', 'source_ids': [SOURCE]}
        self.db.execute('INSERT INTO config VALUES(1,?)', (json.dumps(config),))
        self.db.execute('INSERT INTO pairs VALUES(?,?,?,?,0)', (SOURCE, 'primary-id', '{}', '{}'))
        self.db.execute('INSERT INTO reminder_roles VALUES(?,?,?,?,?)',
                        (SOURCE, 'preparation', 'reminder1', 'prep-id', '{}'))
        self.db.execute('INSERT INTO operations VALUES(?,?,?,?,?)',
                        ('op', SOURCE, 'target_update', 'prepared', 0))
        self.db.execute('INSERT INTO sync_common VALUES(?,?)', (SOURCE, 'unchanged baseline'))
        self.db.commit()
        self.calls = []

    def native(self, q, source_url=URL):
        self.calls.append(q)
        return {'id': q['id'], 'account_id': 'account', 'list_id': 'list', 'url': URL,
                'name': '示例', 'completed': q['id'] == 'prep-id', 'completion_date': None,
                'due_date': None, 'due_has_time': False, 'due_components': None,
                'priority': 0, 'recurrence': [], 'body': 'should not leave adapter',
                'location': 'private', 'alarms': []}

    def call(self, ids=None, reader=None):
        with patch.object(observation, '_direct_get', side_effect=lambda q, url: (reader or self.native)(q)):
            return observation.observe(self.path, ids or [SOURCE])

    def test_registered_roles_get_only_and_no_database_mutation(self):
        before = '\n'.join(self.db.iterdump())
        result = self.call()
        self.assertEqual('observed', result['state'])
        self.assertEqual(before, '\n'.join(self.db.iterdump()))
        self.assertEqual([
            {'provider': 'eventkit', 'action': 'get', 'account_id': 'account', 'list_id': 'list', 'id': 'primary-id'},
            {'provider': 'eventkit', 'action': 'get', 'account_id': 'account', 'list_id': 'list', 'id': 'prep-id'},
        ], self.calls)
        item = result['sources'][0]
        self.assertEqual('prepared', item['pending'][0]['state'])
        self.assertEqual(['primary', 'preparation'], [r['role'] for r in item['targets']])
        self.assertFalse(item['targets'][0]['fields']['completed'])
        self.assertTrue(item['targets'][1]['fields']['completed'])
        self.assertNotIn('body', json.dumps(result))
        self.assertFalse(result['visible_url_observed'])
        self.assertFalse(result['notifications_verified'])

    def test_independent_observation_validates_original_targets_without_writes(self):
        before = '\n'.join(self.db.iterdump())
        with patch.object(observation, '_independent_get', side_effect=self.native), \
             patch.object(observation, '_direct_get', side_effect=AssertionError('unexpected fallback')):
            result = observation.observe(self.path, [SOURCE], independent_app=True)
        self.assertEqual('observed', result['state'])
        self.assertEqual('independent_app', result['transport'])
        self.assertEqual(['primary-id', 'prep-id'], [q['id'] for q in self.calls])
        self.assertEqual({'get'}, {q['action'] for q in self.calls})
        self.assertEqual(before, '\n'.join(self.db.iterdump()))

    def test_missing_registry_does_not_create_parent_or_file(self):
        path = self.root / 'missing' / 'registry.sqlite'
        with patch.object(observation, '_direct_get') as native:
            result = observation.observe(path, [SOURCE])
        self.assertEqual('unobserved', result['state'])
        self.assertFalse(path.parent.exists())
        native.assert_not_called()

    def test_missing_schema_is_not_migrated(self):
        self.db.execute('DROP TABLE reminder_roles'); self.db.commit()
        before = '\n'.join(self.db.iterdump())
        result = self.call()
        self.assertEqual('unobserved', result['state'])
        self.assertEqual(before, '\n'.join(self.db.iterdump()))
        self.assertEqual([], self.calls)

    def test_unregistered_source_never_searches_or_enrolls(self):
        result = self.call([OTHER])
        self.assertEqual('unobserved', result['sources'][0]['state'])
        self.assertEqual([], self.calls)

    def test_missing_pair_does_not_adopt_preparation(self):
        self.db.execute('DELETE FROM pairs'); self.db.commit()
        result = self.call()
        self.assertEqual('unobserved', result['sources'][0]['state'])
        self.assertEqual([], self.calls)

    def test_identity_drift_or_malformed_fields_are_gaps(self):
        for key, value in [('id', 'another-id'), ('account_id', 'other'),
                           ('list_id', 'other'), ('url', URL + '?other'), ('completed', 'false')]:
            with self.subTest(key=key):
                def read(q):
                    return {**self.native(q), key: value}
                result = self.call(reader=read)
                self.assertEqual('unobserved', result['state'])
                self.assertTrue(all('fields' not in r for r in result['sources'][0]['targets']))

    def test_native_utc_z_timestamps_work_on_supported_python_versions(self):
        def read(q):
            return {**self.native(q), 'completion_date': '2026-10-27T02:00:00.000Z',
                    'due_date': '2026-10-28T10:00:00.000Z'}
        result = self.call(reader=read)
        self.assertEqual('observed', result['state'])
        self.assertEqual('2026-10-27T02:00:00.000Z', result['sources'][0]['targets'][0]['fields']['completion_date'])

    def test_missing_native_target_does_not_mean_incomplete(self):
        def read(q):
            raise observation.ObservationGap('native_unavailable')
        result = self.call(reader=read)
        self.assertEqual('unobserved', result['state'])
        self.assertNotIn('completed', json.dumps(result))

    def test_changed_registration_invalidates_observations(self):
        def read(q):
            result = self.native(q)
            self.db.execute("UPDATE pairs SET target_id='changed' WHERE source_id=?", (SOURCE,))
            self.db.commit()
            return result
        result = self.call(reader=read)
        self.assertEqual('unobserved', result['state'])
        self.assertEqual('registration_changed', result['sources'][0]['gap'])
        self.assertNotIn('completed', json.dumps(result))

    def test_role_change_invalidates_primary_too(self):
        def read(q):
            result = self.native(q)
            self.db.execute("UPDATE reminder_roles SET target_id='other-prep'"); self.db.commit()
            return result
        self.assertEqual('registration_changed', self.call(reader=read)['sources'][0]['gap'])

    def test_retired_pair_is_not_read(self):
        self.db.execute('UPDATE pairs SET retired=1'); self.db.commit()
        self.assertEqual('unobserved', self.call()['state'])
        self.assertEqual([], self.calls)

    def test_cli_bypasses_coordinator_and_output_reservation(self):
        import workflow
        output = self.root / 'not-created' / 'output.json'
        for extra in ([], ['--output', str(output)]):
            with self.subTest(extra=extra), patch('sys.argv', ['run.py', 'observe', '--db', str(self.path), '--input', '-', *extra]), \
                 patch('sys.stdin', io.StringIO(json.dumps({'source_ids': [SOURCE]}))), \
                 patch('workflow.Bridge', side_effect=AssertionError('write initializer')), \
                 patch('workflow.reserve_output', side_effect=AssertionError('output reservation')), \
                 patch.object(observation, '_direct_get', side_effect=self.native) as native, \
                 contextlib.redirect_stdout(io.StringIO()) as stdout:
                code = workflow.main()
                result = json.loads(stdout.getvalue())
                if extra:
                    self.assertEqual(2, code); native.assert_not_called()
                    self.assertFalse(output.parent.exists())
                else:
                    self.assertEqual(0, code)
                    self.assertEqual('observed', result['state'])
                    source, = result['sources']
                    self.assertEqual(SOURCE, source['source_id'])
                    primary, preparation = source['targets']
                    self.assertEqual('primary', primary['role'])
                    self.assertEqual('preparation', preparation['role'])
                    self.assertFalse(primary['fields']['completed'])
                    self.assertTrue(preparation['fields']['completed'])
                    self.assertTrue(primary['observed_at'])
                    self.assertTrue(preparation['observed_at'])


class DirectTransportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.allow = self.root / 'allow.json'
        self.allow.write_text(json.dumps({'account_id': 'account', 'list_ids': ['list'],
                                         'managed_sources': {'list': [URL]}}))
        self.executable = self.root / 'native'
        self.request = {'provider': 'eventkit', 'action': 'get', 'account_id': 'account',
                        'list_id': 'list', 'id': 'primary-id'}
        for target, value in [('BINARY', self.executable), ('ALLOWLIST', self.allow), ('TIMEOUT_SECONDS', 2)]:
            p = patch.object(observation, target, value); p.start(); self.addCleanup(p.stop)

    def program(self, code):
        self.executable.write_text('#!' + sys.executable + '\n' + code)
        self.executable.chmod(0o700)

    def test_direct_get_ignores_gui_switch_and_cleans_success(self):
        self.program("import json,sys,os\np=sys.argv[1]\nprint(json.dumps({'action':json.load(open(p))['action'],'path':p,'mode':os.stat(p).st_mode & 0o777,'dir_mode':os.stat(os.path.dirname(p)).st_mode & 0o777}))\n")
        with patch.dict(os.environ, {'NOTION_APPLE_GUI_TRANSPORT': '1'}), \
             patch('bridge.native', side_effect=AssertionError('GUI router')):
            result = observation._direct_get(self.request, URL)
        self.assertEqual('get', result['action'])
        self.assertEqual(0o600, result['mode'])
        self.assertEqual(0o700, result['dir_mode'])
        self.assertFalse(Path(result['path']).parent.exists())

    def test_timeout_kills_and_reaps_child_and_cleans_files(self):
        proof = self.root / 'proof.json'
        self.program('import json,os,sys,time\nfrom pathlib import Path\nPath(' + repr(str(proof)) + ').write_text(json.dumps([os.getpid(),sys.argv[1]]))\ntime.sleep(20)\n')
        with self.assertRaisesRegex(observation.ObservationGap, 'native_timeout'):
            observation._direct_get(self.request, URL)
        pid, path = json.loads(proof.read_text())
        with self.assertRaises(ProcessLookupError): os.kill(pid, 0)
        self.assertFalse(Path(path).parent.exists())

    def test_invalid_json_and_refusal_cleanup_without_retry(self):
        proof = self.root / 'path.txt'
        for ending in ["print('invalid')", "print('{}');sys.exit(2)"]:
            self.program('import sys\nfrom pathlib import Path\nPath(' + repr(str(proof)) + ').write_text(sys.argv[1])\n' + ending)
            with self.assertRaises(observation.ObservationGap): observation._direct_get(self.request, URL)
            self.assertFalse(Path(proof.read_text()).parent.exists())

    def test_independent_app_launch_passes_only_registered_get_and_cleans_output(self):
        app = self.root / 'Bridge.app'
        binary = app / 'Contents/MacOS/Bridge'
        files = []

        def launch(argv, **kwargs):
            self.assertEqual(['/usr/bin/open', '-g', '-n', '-a', str(app)], argv[:5])
            output = Path(argv[argv.index('--stdout') + 1])
            request = Path(argv[argv.index('--args') + 1])
            self.assertEqual(self.request, json.loads(request.read_text()))
            self.assertEqual(0o600, output.stat().st_mode & 0o777)
            self.assertEqual(0o700, output.parent.stat().st_mode & 0o777)
            output.write_text('{"id":"primary-id"}\n')
            files.extend((output, request))
            return subprocess.CompletedProcess(argv, 0)

        with patch.object(observation, 'BINARY', binary), patch('observation.subprocess.run', side_effect=launch):
            self.assertEqual({'id': 'primary-id'}, observation._independent_get(self.request, URL))
        self.assertTrue(files)
        self.assertTrue(all(not p.exists() for p in files))

    def test_independent_launch_denial_does_not_retry_or_mutate(self):
        with patch('observation.subprocess.run', return_value=subprocess.CompletedProcess([], 1)) as launch, \
             patch('observation.subprocess.Popen', side_effect=AssertionError('unexpected fallback')):
            with self.assertRaisesRegex(observation.ObservationGap, 'independent_launch_unavailable'):
                observation._independent_get(self.request, URL)
        launch.assert_called_once()

    def test_permission_failure_identifies_execution_context_without_exposing_output(self):
        error = 'blocked("Reminders permission is required")'
        self.program('import json,sys\nprint(json.dumps(' + repr({'error': error, 'private': 'private task'}) + '))\nsys.exit(2)\n')
        with self.assertRaisesRegex(observation.ObservationGap, '^native_permission_unavailable$'):
            observation._direct_get(self.request, URL)

    def test_unknown_native_error_is_not_echoed_or_misclassified_as_permission(self):
        for output in ('not json', json.dumps({'error': 'private task: Reminders permission is required'}),
                       json.dumps({'error': ['private']})):
            self.program('import sys\nprint(' + repr(output) + ')\nsys.exit(2)\n')
            with self.assertRaisesRegex(observation.ObservationGap, '^native_unavailable$'):
                observation._direct_get(self.request, URL)

    def test_direct_transport_rejects_any_non_get_before_launch(self):
        with patch('subprocess.Popen') as popen:
            with self.assertRaises(observation.ObservationGap):
                observation._direct_get({**self.request, 'action': 'snapshot'}, URL)
        popen.assert_not_called()

    def test_denied_allowlist_never_launches_or_requests_access(self):
        for change in [{'account_id': 'other'}, {'list_ids': []}, {'managed_sources': {}}]:
            original = json.loads(self.allow.read_text())
            self.allow.write_text(json.dumps({**original, **change}))
            with patch('subprocess.Popen') as popen:
                with self.assertRaisesRegex(observation.ObservationGap, 'outside_existing_allowlist'):
                    observation._direct_get(self.request, URL)
                popen.assert_not_called()
            self.allow.write_text(json.dumps(original))

    def test_cleanup_error_never_returns_success_or_retries(self):
        self.program("print('{}')")
        cleanup = tempfile.TemporaryDirectory.cleanup
        def cleanup_then_fail(folder):
            cleanup(folder)
            raise OSError('simulated cleanup reporting failure')
        with patch('tempfile.TemporaryDirectory.cleanup', cleanup_then_fail):
            with self.assertRaisesRegex(observation.ObservationGap, 'native_or_cleanup_unavailable'):
                observation._direct_get(self.request, URL)


if __name__ == '__main__':
    unittest.main()
