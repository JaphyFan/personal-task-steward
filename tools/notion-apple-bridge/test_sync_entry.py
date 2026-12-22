"""Daily entry chooses one original phase; it never replays an issued write."""
from datetime import datetime, timedelta, timezone
import json
import unittest
from unittest.mock import patch

import test_workflow
from bridge import Blocked, native as run_native


class SyncEntryTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown
    page = test_workflow.WorkflowTests.page
    native = test_workflow.WorkflowTests.native
    read_media = test_workflow.WorkflowTests.read_media
    write_media = test_workflow.WorkflowTests.write_media

    def test_single_entry_converges_without_caller_phase_or_operation_id(self):
        from sync_entry import sync
        self.properties['Tags'] = ['教师端']
        states = []
        for _ in range(10):
            result = sync(self.workflow, self.page())
            states.append(result['state'])
            self.assertIn('message', result['display'])
            if result['state'] == 'SYNCED':
                break
        self.assertEqual('SYNCED', states[-1])
        self.assertEqual(['PLANNED', 'READBACK_REQUIRED'], states[:2])
        self.assertEqual([], self.b.status()['pending'])
        self.assertEqual(2, len(self.media_writes))

    def test_unknown_settles_without_dispatch(self):
        from sync_entry import sync
        result = sync(self.workflow, self.page())
        operation_id = result['operation']['id']
        self.workflow.apply(self.page(), operation_id)
        self.b.db.execute("UPDATE operations SET state='unknown' WHERE id=?", (operation_id,))
        with patch.object(self.workflow, 'apply', side_effect=AssertionError('replay')):
            self.assertEqual('PLANNED', sync(self.workflow, self.page())['state'])

    def test_plugin_unknown_create_without_native_identity_receipt_stays_pending(self):
        from sync_entry import sync

        operation_id = sync(self.workflow, self.page())['operation']['id']

        def effect_without_receipt(request):
            self.native(request)
            raise TimeoutError('native receipt was lost')

        self.b.native_runner = effect_without_receipt
        with self.assertRaises(TimeoutError):
            sync(self.workflow, self.page())
        with patch.object(self.workflow, 'apply', side_effect=AssertionError('replay')):
            with self.assertRaisesRegex(Blocked, 'native identity receipt'):
                sync(self.workflow, self.page(), require_creation_receipt=True)
        self.assertEqual('unknown', self.b.operation(operation_id)['state'])
        self.assertEqual(0, self.b.db.execute('SELECT count(*) FROM pairs').fetchone()[0])

    def test_confirmed_pre_save_refusal_reports_not_saved_without_settle(self):
        from sync_entry import sync
        from test_core_outcomes import CoreOutcomes
        sync(self.workflow,self.page())
        self.b.native_runner=lambda q:CoreOutcomes.response(self,q)
        result=sync(self.workflow,self.page())
        self.assertEqual('NOT_SAVED',result['state'])
        self.assertEqual('needs_attention',result['display']['status'])
        self.assertIsNone(self.target)
        self.assertEqual([],self.b.status()['pending'])
        self.assertEqual('PLANNED',sync(self.workflow,self.page())['state'])

    def test_partial_settle_failure_remains_blocked(self):
        from sync_entry import sync
        result = sync(self.workflow, self.page())
        self.workflow.apply(self.page(), result['operation']['id'])
        with patch.object(self.workflow, 'settle', return_value={
                'state': 'BLOCKED', 'settled_operation': {'state': 'verified'},
                'reason': 'later read failed'}):
            result = sync(self.workflow, self.page())
        self.assertEqual('BLOCKED', result['state'])
        self.assertEqual('needs_attention', result['display']['status'])

    def test_foreign_pending_is_not_applied(self):
        from sync_entry import sync
        result = sync(self.workflow, self.page())
        self.b.db.execute('UPDATE operations SET source_id=? WHERE id=?',
                          ('another-source', result['operation']['id']))
        with self.assertRaisesRegex(Blocked, 'another task'):
            sync(self.workflow, self.page())
        self.assertIsNone(self.target)

    def test_local_status_never_claims_current_remote_sync(self):
        from sync_entry import local_status
        before = self.b.db.total_changes
        result = local_status(self.root / 'registry.sqlite')
        self.assertFalse(result['remote_refreshed'])
        self.assertNotEqual('SYNCED', result['state'])
        self.assertIn('未读取', result['display']['message'])
        self.assertEqual(before, self.b.db.total_changes)

    def test_local_status_displays_configured_task_title(self):
        from sync_entry import local_status,sync
        from bridge import encoded
        config=self.b.config();config['title_property']='任务标题'
        self.b.db.execute('UPDATE config SET value=?',(encoded(config),))
        self.properties['任务标题']=self.properties.pop('Task name')
        for _ in range(10):
            if sync(self.workflow,self.page())['state']=='SYNCED':break
        result=local_status(self.root/'registry.sqlite')
        self.assertEqual(self.properties['任务标题'],result['tasks'][0]['title'])


class TrashSyncTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown
    page = test_workflow.WorkflowTests.page
    native = test_workflow.WorkflowTests.native
    read_media = test_workflow.WorkflowTests.read_media
    write_media = test_workflow.WorkflowTests.write_media

    def prepare(self):
        from sync_entry import sync
        for _ in range(10):
            if sync(self.workflow, self.page())['state'] == 'SYNCED':
                break
        else:
            self.fail('ordinary sync did not establish a pair')
        self.target['recurrence'] = []
        self.deletions = []
        self.workflow.native_read = self.deletion_adapter
        self.b.native_runner = self.deletion_adapter
        self.trashed = {'id': self.source_id, 'in_trash': True,
                        'parent': {'type': 'data_source_id', 'data_source_id': self.c['source_ds']}}

    def deletion_adapter(self, request):
        if request['action'] == 'deletion_status':
            return {**{key: request[key] for key in ('id', 'account_id', 'list_id', 'source_url')},
                    'state': 'missing' if self.target is None else 'present'}
        if request['action'] != 'delete_reminder':
            return self.native(request)
        op = self.b.operation(request['operation_id'])
        self.assertEqual(('sent', 1), (op['state'], op['dispatched']))
        self.assertEqual(self.target, request['expected'])
        self.deletions.append(request['id'])
        self.target = None
        return {'id': request['id'], 'state': 'removed'}

    def delete(self, page=None, **kwargs):
        from sync_entry import sync
        return sync(self.workflow, self.trashed if page is None else page, delete_trashed_reminder=True, **kwargs)

    def connector_page(self, deleted=True, project=()):
        url = self.properties['url']
        properties = {'url': url}
        if project is not None:
            properties['Project'] = json.dumps(list(project))
        return {'id': self.source_id, 'metadata': {'type': 'page'}, 'url': url + '?pvs=204',
                'page_last_edited_at': '2026-12-06T20:05:48.546Z',
                'text': f'Here is the result of "fetch" for the Page with URL {url} as of 2026-12-06T20:05:48.546Z:\n'
                        f'<page url="{url}"{" deleted" if deleted else ""}>\n<ancestor-path>\n'
                        f'<parent-data-source url="collection://{self.c["source_ds"]}" name="Tasks"/>\n'
                        f'</ancestor-path>\n<properties>\n{json.dumps(properties)}\n</properties>\n'
                        '<blank-page>This page is blank and has no content.</blank-page>\n</page>'}

    def project_observation(self, page):
        now = datetime.now(timezone.utc)
        return {'origin': 'notion_ui', 'page_id': self.source_id, 'source_ds': self.c['source_ds'],
                'property': 'Project', 'display': 'empty', 'relation_ids': [], 'before_fetch': page,
                'before_fetched_at': (now - timedelta(seconds=3)).isoformat(),
                'observed_at': (now - timedelta(seconds=2)).isoformat(), 'after_fetched_at': now.isoformat(),
                'evidence': 'isolated test page displays a loaded Project property with Empty'}

    def test_missing_project_deletes_registered_counterpart_without_ui(self):
        self.prepare()
        target_id = self.target['id']
        page = self.connector_page(project=None)
        self.assertEqual('PLANNED', self.delete(page)['state'])
        self.assertEqual([], self.deletions)
        self.assertEqual('READBACK_REQUIRED', self.delete(page)['state'])
        self.assertEqual('APPLE_DELETION_VERIFIED', self.delete(page)['state'])
        self.assertEqual('APPLE_DELETION_VERIFIED', self.delete(page)['state'])
        self.assertEqual([target_id], self.deletions)
        self.assertEqual([], self.b.status()['pending'])

    def test_missing_project_retains_registered_project_scope(self):
        from bridge import encoded
        import uuid
        project_id = str(uuid.uuid4())
        self.c['project_id'] = project_id
        self.b.db.execute('UPDATE config SET value=?', (encoded(self.c),))
        self.properties['Project'] = [project_id]
        self.prepare()
        with self.assertRaisesRegex(Blocked, 'original Notion project'):
            self.delete(self.connector_page(project=[str(uuid.uuid4())]))
        self.assertEqual([], self.b.status()['pending'])
        self.assertEqual('PLANNED', self.delete(self.connector_page(project=None))['state'])
        self.assertEqual([], self.deletions)

    def test_ui_project_readback_binds_to_complete_matching_notion_fetch(self):
        self.prepare()
        page = self.connector_page(project=None)
        observation = self.project_observation(page)
        page = {**page, 'text': page['text'].replace('20:05:48.546Z:', '20:06:00.000Z:', 1)}

        def delete(value, observed):
            return self.delete(value, notion_project_observations={self.source_id: observed})

        for invalid in ({'display': 'unavailable'}, {'source_ds': 'unrelated'}, {'page_id': 'unrelated'},
                        {'before_fetch': self.connector_page(deleted=False, project=None)},
                        {'observed_at': observation['before_fetched_at']},
                        {'relation_ids': ['some title'], 'display': 'related_pages'}):
            with self.subTest(invalid=invalid), self.assertRaises(Blocked):
                delete(page, {**observation, **invalid})
        self.assertEqual('PLANNED', delete(page, observation)['state'])
        mutated = {**page, 'page_last_edited_at': '2026-12-06T21:05:48.546Z'}
        with self.assertRaises(Blocked):
            delete(mutated, observation)
        malformed = self.connector_page()
        malformed['text'] = malformed['text'].replace('"Project": "[]"', '"Project": ""')
        with self.assertRaises(Blocked):
            delete(malformed, self.project_observation(malformed))
        self.assertEqual([], self.deletions)
        self.assertEqual('READBACK_REQUIRED', delete(page, self.project_observation(page))['state'])
        self.assertEqual('APPLE_DELETION_VERIFIED', delete(page, self.project_observation(page))['state'])

    def test_unknown_deletion_requires_bound_stop_then_prepares_new_original_intent(self):
        from bridge import DeletionExecutorNotStarted
        from trash_deletion import resolve_no_effect
        self.prepare()
        old_id = self.delete()['operation']['id']
        del self.b.native_runner
        with patch('bridge.native', run_native), patch('bridge.subprocess.Popen', side_effect=FileNotFoundError):
            with self.assertRaises(DeletionExecutorNotStarted):
                self.delete()
        old = self.b.operation(old_id)
        self.assertEqual('unknown', old['state'])
        self.target['recurrence'] = [{'frequency': 'daily'}]
        with self.assertRaises(Blocked):
            resolve_no_effect(self.workflow, old_id, page=self.trashed)
        self.assertEqual(old, self.b.operation(old_id))
        self.target['recurrence'] = []
        result = resolve_no_effect(self.workflow, old_id, page=self.trashed)
        new_id = result['replacement_operation']['id']
        self.assertNotEqual(old_id, new_id)
        self.assertEqual('cancelled', self.b.operation(old_id)['state'])
        self.assertEqual(old['desired'], self.b.operation(new_id)['desired'])
        self.assertEqual(old_id, self.b.operation(new_id)['source']['predecessor_operation_id'])
        self.assertEqual([], self.deletions)
        self.b.native_runner = self.deletion_adapter
        self.assertEqual('READBACK_REQUIRED', self.delete()['state'])
        self.assertEqual('APPLE_DELETION_VERIFIED', self.delete()['state'])
        self.assertEqual(1, len(self.deletions))

    def test_stopped_delete_after_notion_restoration_closes_without_replacement(self):
        from bridge import DeletionExecutorNotStarted
        from trash_deletion import resolve_no_effect
        self.prepare()
        old_id = self.delete()['operation']['id']
        del self.b.native_runner
        with patch('bridge.native', run_native), patch('bridge.subprocess.Popen', side_effect=PermissionError):
            with self.assertRaises(DeletionExecutorNotStarted):
                self.delete()
        restored = {**self.trashed, 'in_trash': False}
        result = resolve_no_effect(self.workflow, old_id, page=restored)
        self.assertIsNone(result['replacement_operation'])
        self.assertEqual([], self.b.status()['pending'])
        self.assertEqual([], self.deletions)

    def test_timeout_after_adapter_launch_cannot_prepare_replacement(self):
        from subprocess import TimeoutExpired
        from trash_deletion import resolve_no_effect
        self.prepare()
        old_id = self.delete()['operation']['id']
        del self.b.native_runner
        with patch('bridge.native', run_native), patch('bridge.subprocess.Popen') as spawn:
            spawn.return_value.communicate.side_effect = TimeoutExpired('adapter', 120)
            with self.assertRaises(TimeoutExpired):
                self.delete()
            spawn.return_value.wait.assert_called_once()
        old = self.b.operation(old_id)
        with self.assertRaisesRegex(Blocked, 'executor stop'):
            resolve_no_effect(self.workflow, old_id, page=self.trashed)
        self.assertEqual(old, self.b.operation(old_id))
        self.assertEqual([], self.deletions)

    def test_codex_fetch_deletion_and_restoration_share_original_intent(self):
        self.prepare()
        trashed = self.connector_page()
        trashed['text'] += (f'\n\n<parent-data-source-schema url="collection://{self.c["source_ds"]}">'
                            '\nSchema can include <descriptions>.\n</parent-data-source-schema>')
        restored = self.connector_page(deleted=False)
        self.assertEqual('PLANNED', self.delete(trashed)['state'])
        with self.assertRaises(Blocked):
            self.delete(restored)
        self.assertEqual([], self.deletions)
        self.assertEqual('READBACK_REQUIRED', self.delete(trashed)['state'])
        self.assertEqual('APPLE_DELETION_VERIFIED', self.delete(restored)['state'])
        self.assertEqual(1, len(self.deletions))

    def test_codex_fetch_rejects_unbound_or_incomplete_evidence(self):
        self.prepare()
        page = self.connector_page()
        url = self.properties['url']
        normal = self.connector_page(deleted=False)
        for bad in ({**page, 'truncated': True}, {**page, 'error': '404'},
                    {**page, 'in_trash': False}, {**page, 'metadata': {'type': 'database'}},
                    {**page, 'text': page['text'].replace(f'"url": "{url}"', '"url": "https://wrong.example/"')},
                    {**page, 'text': page['text'].replace('"Project": "[]"', '"Project": ""')},
                    {**page, 'text': page['text'].replace('"Project": "[]"', '"Project": "", "Project": "[]"')},
                    {**page, 'text': page['text'].replace(self.c['source_ds'], 'wrong')},
                    {**page, 'text': page['text'].replace(f'<page url="{url}"', '<page url="https://wrong.example/"')},
                    {**page, 'text': page['text'].replace(' deleted>', ' label="deleted">')},
                    {**normal, 'text': normal['text'].replace('<blank-page>', f'<content>\n<page url="{url}" deleted>\n</content>\n<blank-page>')}):
            with self.subTest(bad=bad), self.assertRaises(Blocked):
                self.delete(bad)
        self.assertEqual([], self.deletions)
        self.assertEqual([], self.b.status()['pending'])

    def test_authorized_trash_deletes_exact_pair_once_and_verifies_absence(self):
        self.prepare()
        target_id = self.target['id']
        self.assertEqual('PLANNED', self.delete()['state'])
        self.assertEqual([], self.deletions)
        self.assertEqual('READBACK_REQUIRED', self.delete()['state'])
        self.assertEqual('APPLE_DELETION_VERIFIED', self.delete()['state'])
        self.assertEqual('APPLE_DELETION_VERIFIED', self.delete()['state'])
        self.assertEqual([target_id], self.deletions)
        self.assertEqual(target_id, self.b.db.execute('SELECT target_id FROM pairs').fetchone()[0])
        self.assertEqual([], self.b.status()['pending'])

    def test_unified_sync_routes_active_and_trashed_pages_with_the_same_entry(self):
        from sync_entry import sync
        self.prepare()
        target_id = self.target['id']
        self.assertEqual('SYNCED', sync(self.workflow, self.page(), sync_deletions=True)['state'])
        page = self.connector_page(project=None)
        self.assertEqual('PLANNED', sync(self.workflow, page, sync_deletions=True)['state'])
        self.assertEqual([], self.deletions)
        with self.assertRaisesRegex(Blocked, 'in the trash'):
            sync(self.workflow, self.page(), sync_deletions=True)
        self.assertEqual('READBACK_REQUIRED', sync(self.workflow, page, sync_deletions=True)['state'])
        with patch.object(self.b, 'native_runner', side_effect=AssertionError('replay')):
            self.assertEqual('APPLE_DELETION_VERIFIED', sync(self.workflow, self.page(), sync_deletions=True)['state'])
        self.assertEqual([target_id], self.deletions)

    def test_unified_sync_does_not_dispatch_with_incomplete_trash_evidence(self):
        from sync_entry import sync
        self.prepare()
        page = self.connector_page()
        wrong_scope = {**self.trashed, 'parent': {'type': 'data_source_id', 'data_source_id': 'wrong'}}
        for candidate in ({**page, 'truncated': True}, wrong_scope):
            with self.subTest(page=candidate), self.assertRaises(Blocked):
                sync(self.workflow, candidate, sync_deletions=True)
        self.assertEqual([], self.deletions)
        self.assertEqual([], self.b.status()['pending'])

    def test_requires_structured_trash_same_source_and_explicit_mode(self):
        from sync_entry import sync
        self.prepare()
        with self.assertRaises(Blocked):
            sync(self.workflow, self.trashed)
        for page in ({**self.trashed, 'in_trash': 'true'}, {**self.trashed, 'parent': {}},
                     {**self.trashed, 'parent': {'type': 'data_source_id', 'data_source_id': 'wrong'}},
                     {**self.page(), 'text': '<page deleted>\n' + self.page()['text']}):
            with self.subTest(page=page), self.assertRaises(Blocked):
                self.delete(page)
        self.assertEqual([], self.deletions)
        self.assertEqual([], self.b.status()['pending'])

    def test_rechecks_native_structure_before_claiming_deletion(self):
        self.prepare()
        operation_id = self.delete()['operation']['id']
        def nested(shortcut_id, target_id, target):
            return {**self.read_media(shortcut_id, target_id, target), 'child_count': 1}
        self.workflow.media_read = nested
        with self.assertRaises(Blocked):
            self.delete()
        self.assertEqual(('prepared', 0), tuple(self.b.db.execute(
            'SELECT state, dispatched FROM operations WHERE id=?', (operation_id,)).fetchone()))
        self.assertEqual([], self.deletions)

    def test_unknown_deletion_readback_does_not_replay(self):
        self.prepare()
        target_id = self.target['id']
        self.delete()
        def timeout_after_effect(request):
            self.deletion_adapter(request)
            raise TimeoutError('write reply lost')
        self.b.native_runner = timeout_after_effect
        with self.assertRaises(TimeoutError):
            self.delete()
        self.assertEqual('APPLE_DELETION_VERIFIED', self.delete()['state'])
        self.assertEqual([target_id], self.deletions)

    def test_missing_target_before_dispatch_does_not_verify_deletion(self):
        self.prepare()
        operation_id = self.delete()['operation']['id']
        self.target = None
        with self.assertRaisesRegex(Blocked, 'already missing'):
            self.delete()
        self.assertEqual('prepared', self.b.operation(operation_id)['state'])
        self.assertEqual([], self.deletions)

    def test_trusted_pre_save_refusal_releases_pending_deletion(self):
        from test_core_outcomes import CoreOutcomes
        self.prepare()
        operation_id = self.delete()['operation']['id']
        self.b.native_runner = lambda request: CoreOutcomes.response(self, request)
        self.assertEqual('NOT_SAVED', self.delete()['state'])
        self.assertEqual('cancelled', self.b.operation(operation_id)['state'])
        self.assertEqual([], self.b.status()['pending'])
        self.assertIsNotNone(self.target)

    def test_fresh_project_assignment_cannot_route_to_old_no_project_pair(self):
        self.prepare()
        changed = {**self.trashed, 'properties': {'Project': {
            'type': 'relation', 'has_more': False, 'relation': [{'id': self.source_id}]}}}
        with self.assertRaisesRegex(Blocked, 'original Notion project'):
            self.delete(changed)
        self.assertEqual([], self.b.status()['pending'])
        self.assertEqual([], self.deletions)

    def test_second_registry_connection_cannot_dispatch_issued_deletion(self):
        from contextlib import closing
        from bridge import Bridge
        from sync_entry import sync
        from workflow import Workflow
        self.prepare()
        self.delete()
        peer = Bridge(self.root / 'registry.sqlite')
        with closing(peer.db):
            peer_workflow = Workflow(peer, self.shortcut_id, self.deletion_adapter, self.read_media)
            def overlap(request):
                with self.assertRaisesRegex(Blocked, 'without replay'):
                    sync(peer_workflow, self.trashed, delete_trashed_reminder=True)
                return self.deletion_adapter(request)
            self.b.native_runner = overlap
            self.assertEqual('READBACK_REQUIRED', self.delete()['state'])
        self.assertEqual('APPLE_DELETION_VERIFIED', self.delete()['state'])
        self.assertEqual(1, len(self.deletions))

    def test_restored_notion_page_cannot_dispatch_or_recreate_original_pair(self):
        from sync_entry import sync
        self.prepare()
        self.delete()
        restored = {**self.trashed, 'in_trash': False}
        with self.assertRaisesRegex(Blocked, 'in the trash'):
            self.delete(restored)
        self.assertEqual([], self.deletions)
        self.assertEqual('READBACK_REQUIRED', self.delete()['state'])
        self.assertEqual('APPLE_DELETION_VERIFIED', self.delete(restored)['state'])
        with self.assertRaisesRegex(Blocked, 'cannot recreate'):
            sync(self.workflow, self.page())
        self.assertEqual(1, len(self.deletions))

    def test_unavailable_notion_can_only_read_back_an_issued_operation(self):
        from sync_entry import sync
        self.prepare()
        op = self.delete()['operation']['id']

        def readback():
            return sync(self.workflow, None, delete_trashed_reminder=True, deletion_operation_id=op)

        with self.assertRaisesRegex(Blocked, 'issued deletion'):
            readback()
        self.assertEqual([], self.deletions)
        self.assertEqual('READBACK_REQUIRED', self.delete()['state'])
        with patch.object(self.b, 'native_runner', side_effect=AssertionError('replay')):
            self.assertEqual('APPLE_DELETION_VERIFIED', readback()['state'])

    def install_deletion_frame(self, targets, hierarchy=None):
        from datetime import datetime, timezone
        hierarchy = {} if hierarchy is None else hierarchy

        def read_native(request):
            if request['action'] == 'deletion_status':
                return {**{key: value for key, value in request.items() if key not in ('action', 'provider')},
                        'state': 'present' if request['id'] in targets else 'missing'}
            self.assertEqual('snapshot', request['action'])
            tasks = [task for task in targets.values() if task['url'] in request['source_urls']]
            return {**request, 'complete': True, 'tasks': tasks}

        def read_media(shortcut_id, target_id, task):
            parents, children = hierarchy.get(target_id, ([], []))
            return {'target_id': target_id, 'observed_at': datetime.now(timezone.utc).isoformat(),
                    'complete': True, 'evidence': 'fresh synthetic readback',
                    'url': task['url'], 'tags': [], 'images': [],
                    'parent_count': len(parents), 'parent_urls': parents,
                    'child_count': len(children), 'child_urls': children}

        self.workflow.native_read = read_native
        self.workflow.media_read = read_media
        self.b.native_runner = lambda _: self.fail('complex deletion must use the existing UI handoff')

    def test_flat_preparation_deletion_respects_completion_and_does_not_replay(self):
        from bridge import encoded
        for completed in (False, True):
            with self.subTest(completed=completed):
                case = TrashSyncTests('test_authorized_trash_deletes_exact_pair_once_and_verifies_absence')
                case.setUp()
                try:
                    case.prepare()
                    main = case.target['id']
                    prep = {**case.target, 'id': 'preparation', 'name': '准备：task', 'completed': completed}
                    targets = {main: case.target, prep['id']: prep}
                    case.b.db.execute('INSERT INTO reminder_roles VALUES(?,?,?,?,?)',
                                      (case.source_id, 'preparation', 'reminder1', prep['id'], encoded({'target': prep})))
                    case.install_deletion_frame(targets)
                    dispatched = []

                    def remove(request):
                        self.assertEqual('delete_reminder', request['action'])
                        dispatched.append(request['id'])
                        del targets[request['id']]
                        return {'state': 'removed', 'id': request['id']}

                    case.b.native_runner = remove
                    for _ in range(8):
                        result = case.delete()
                        if result['state'] == 'APPLE_DELETION_VERIFIED':
                            break
                    self.assertEqual('APPLE_DELETION_VERIFIED', result['state'])
                    self.assertEqual('APPLE_DELETION_VERIFIED', case.delete()['state'])
                    self.assertEqual([main] if completed else ['preparation', main], dispatched)
                    self.assertEqual({'preparation'} if completed else set(), set(targets))
                finally:
                    case.tearDown()

    def test_newly_attached_child_prevents_dispatch(self):
        self.prepare()
        main = self.target['id']
        hierarchy = {}
        self.install_deletion_frame({main: self.target}, hierarchy)
        op = self.delete()['operation']['id']
        hierarchy[main] = ([], ['https://app.notion.com/p/' + '9' * 32])
        with self.assertRaises(Blocked):
            self.delete()
        self.assertEqual(0, self.b.operation(op)['dispatched'])

    def test_nested_preparation_requires_its_original_edge_and_does_not_replay(self):
        from bridge import encoded
        from role_structure import KIND
        self.prepare()
        main, url = self.target['id'], self.target['url']
        prep = {**self.target, 'id': 'preparation', 'name': '准备：task'}
        targets = {main: self.target, prep['id']: prep}
        self.b.db.execute('INSERT INTO reminder_roles VALUES(?,?,?,?,?)',
                          (self.source_id, 'preparation', 'reminder1', prep['id'], encoded({'target': prep})))
        desired = {'mode': 'nested', 'main_id': main, 'preparation_id': prep['id']}
        self.b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state) "
                          "VALUES('edge',?,?,?,?,?,'verified')",
                          (self.source_id, KIND, '{}', encoded(desired), '{}'))
        hierarchy = {main: ([], [url]), prep['id']: ([url], [])}
        self.install_deletion_frame(targets, hierarchy)

        from sync_entry import sync
        with self.assertRaisesRegex(Blocked, 'native UI'):
            sync(self.workflow, self.trashed, sync_deletions=True, no_ui_handoff=True)
        self.assertEqual([], self.b.status()['pending'])
        self.assertEqual('PLANNED', self.delete()['state'])
        result = self.delete()
        self.assertEqual('APPLE_MANUAL_DELETE_REQUIRED', result['state'])
        self.assertEqual(prep['id'], result['execution_request']['id'])
        self.assertEqual('APPLE_MANUAL_DELETE_PENDING', self.delete()['state'])
        targets.pop(prep['id'])
        hierarchy[main] = ([], [])
        self.target['modification_date'] = '2026-12-07T09:00:00Z'
        self.assertEqual('PLANNED', self.delete()['state'])
        request = self.delete()['execution_request']
        self.assertEqual(main, request['id'])
        self.assertEqual(0, request['hierarchy']['child_count'])
        targets.pop(main)
        self.assertEqual('APPLE_DELETION_VERIFIED', self.delete()['state'])

    def test_tree_parent_is_never_issued_before_verified_child_removal(self):
        import uuid
        from bridge import encoded
        from sync_entry import sync
        from trash_deletion import resolve_no_effect
        self.prepare()
        root_id, root_url = self.source_id, self.target['url']
        child_id = str(uuid.uuid4())
        child_url = 'https://app.notion.com/p/' + child_id.replace('-', '')
        child = {**self.target, 'id': 'child', 'url': child_url}
        root_target = self.target['id']
        targets = {root_target: self.target, child['id']: child}
        hierarchy = {root_target: ([], [child_url]), child['id']: ([root_url], [])}
        self.install_deletion_frame(targets, hierarchy)
        config = {**self.c, 'source_ids': [root_id, child_id], 'parent_property': 'Parent', 'children_property': 'Children'}
        self.b.db.execute('UPDATE config SET value=?', (encoded(config),))
        saved = json.loads(self.b.db.execute('SELECT source FROM pairs WHERE source_id=?', (root_id,)).fetchone()[0])
        tree_root = {**saved, '_parent_task': None, '_child_tasks': [child_id]}
        tree_child = {**saved, 'url': child_url, '_parent_task': root_id, '_child_tasks': []}
        self.b.db.execute('UPDATE pairs SET source=? WHERE source_id=?', (encoded(tree_root), root_id))
        self.b.db.execute('INSERT INTO pairs VALUES(?,?,?,?,0)',
                          (child_id, child['id'], encoded(tree_child), encoded(child)))

        def relation(*ids):
            return {'type': 'relation', 'has_more': False, 'relation': [{'id': key} for key in ids]}

        root_page = {**self.trashed, 'properties': {'Parent': relation(), 'Children': relation(child_id)}}
        child_page = {**self.trashed, 'id': child_id,
                      'properties': {'Parent': relation(root_id), 'Children': relation()}}

        def advance():
            return sync(self.workflow, None, delete_trashed_reminder=True, deletion_pages=[root_page, child_page])

        with self.assertRaisesRegex(Blocked, 'original Notion child'):
            sync(self.workflow, None, delete_trashed_reminder=True, deletion_pages=[root_page])
        self.assertEqual(child_id, advance()['source_id'])
        handoff = advance()
        self.assertEqual(child['id'], handoff['execution_request']['id'])
        prior = handoff['execution_request']['operation_id']
        with self.assertRaises(Blocked):
            resolve_no_effect(self.workflow, prior, pages=[child_page])
        with self.assertRaisesRegex(Blocked, 'only be read back'):
            resolve_no_effect(self.workflow, prior, pages=[root_page, child_page])
        self.assertEqual('APPLE_MANUAL_DELETE_PENDING', advance()['state'])
        targets.pop(child['id'])
        hierarchy[root_target] = ([], [])
        self.assertEqual('APPLE_DELETION_STEP_VERIFIED', advance()['state'])
        self.assertEqual(root_id, advance()['source_id'])
        self.assertEqual(root_target, advance()['execution_request']['id'])
        targets.pop(root_target)
        self.assertEqual('APPLE_DELETION_VERIFIED', advance()['state'])

    def test_series_preserves_verified_history_and_blocks_unregistered_successor(self):
        from bridge import encoded
        import series
        self.prepare()
        main = self.target['id']
        self.target['recurrence'] = [{'frequency': 0, 'interval': 1}]
        self.b.db.execute('UPDATE pairs SET target=? WHERE source_id=?', (encoded(self.target), self.source_id))
        history = {**self.target, 'id': 'history', 'completed': True}
        targets = {main: self.target, history['id']: history}
        self.install_deletion_frame(targets)

        series.setup(self.b.db)
        occurrence = {'task': history, 'consumed_by': 'rebind', 'pair_fingerprint': 'old-pair'}
        self.b.db.execute('INSERT INTO series_events VALUES(?,?,?)', (self.source_id, 'past', encoded(occurrence)))
        self.b.db.execute('INSERT INTO series_targets VALUES(?,?,?)', (self.source_id, history['id'], encoded(history)))
        receipt = {'history_id': history['id'], 'occurrence_id': 'past', 'pair_before_fingerprint': 'old-pair'}
        self.b.db.execute("INSERT INTO operations(id,source_id,kind,source,desired,target_before,state,receipt) "
                          "VALUES('rebind',?,'series_rebind','{}','{}','{}','verified',?)",
                          (self.source_id, encoded(receipt)))
        self.assertEqual('PLANNED', self.delete()['state'])
        request = self.delete()['execution_request']
        self.assertTrue(request['recurring_series'])
        self.assertEqual([history['id']], request['preserve_ids'])

        targets.pop(main)
        targets['unregistered'] = {**self.target, 'id': 'unregistered'}
        with self.assertRaises(Blocked):
            self.delete()
        targets.pop('unregistered')
        self.assertEqual('APPLE_DELETION_VERIFIED', self.delete()['state'])
        self.assertEqual({history['id']}, set(targets))

    def test_cli_exposes_unified_sync_routing(self):
        import contextlib
        import io
        import workflow
        self.prepare()
        argv = ['run.py', 'sync', '--db', str(self.root / 'registry.sqlite'), '--input', '-',
                '--sync-deletions']
        out = io.StringIO()
        with patch('sys.argv', argv), patch('sys.stdin', io.StringIO(json.dumps({'page': self.trashed}))), \
                patch.object(workflow, 'Workflow', return_value=self.workflow), contextlib.redirect_stdout(out):
            self.assertEqual(0, workflow.main())
        self.assertEqual('PLANNED', json.loads(out.getvalue())['state'])
        self.assertEqual([], self.deletions)


if __name__ == '__main__':
    unittest.main()
