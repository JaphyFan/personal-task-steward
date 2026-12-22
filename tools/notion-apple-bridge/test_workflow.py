"""Offline workflow tests with the real coordinator and fake external boundaries."""
import copy
from datetime import datetime, timezone
import hashlib
import json
from os import replace
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import uuid
from zoneinfo import ZoneInfo

from bridge import Bridge, Blocked, encoded, sid, source_row
from workflow import Workflow, existing_registry, inspect_registry


def legacy_completion_plan(case):
    """Exercise the old completion path on a permitted pair without a common baseline."""
    case.c['sync_mode'] = 'limited'
    case.b.db.execute('UPDATE config SET value=?', (encoded(case.c),))
    with patch('reconciliation.baseline', return_value=None):
        return case.workflow.plan(case.page())


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.b = Bridge(self.root / 'registry.sqlite')
        self.source_id = str(uuid.uuid4())
        self.shortcut_id = str(uuid.uuid4())
        self.c = {'provider': 'eventkit', 'source_ds': str(uuid.uuid4()),
                  'account_id': 'a', 'list_id': 'l', 'timezone': 'Asia/Shanghai',
                  'title_property': 'Task name', 'active_statuses': ['Not Started', 'In Progress'],
                  'done_status': 'Done', 'archived_status': 'Archived',
                  'completion_timestamp_policy': 'preserve', 'managed_only': True,
                  'source_ids': [self.source_id], 'sync_mode':'notion_only'}
        self.b.initialize(self.c)
        self.properties = {'url': 'https://app.notion.com/p/' + self.source_id.replace('-', ''),
                           'Task name': 'task', 'Status': 'Not Started', 'Tags': []}
        self.content = ''
        self.target = None
        self.other_targets = {}
        self.tags, self.images = [], []
        self.visible_url = ''
        self.native_calls, self.media_writes, self.media_reads = [], [], []
        self.workflow = Workflow(self.b, self.shortcut_id, self.native, self.read_media)
        self.patches = [patch('bridge.native', side_effect=self.native),
                        patch('shortcuts_io.read', side_effect=self.read_media),
                        patch('shortcuts_io.run', side_effect=self.write_media),
                        patch('shortcuts_io.installed_template',return_value={'shortcut_id':self.shortcut_id.upper(),'template_sha256':'a'*64})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.b.db.close()
        self.tmp.cleanup()

    def test_url_ui_handoff_is_one_shot_and_still_requires_independent_settle(self):
        result=self.workflow.plan(self.page());core=result['operation']['id']
        self.workflow.apply(self.page(),core);result=self.workflow.settle(self.page(),core)
        self.assertEqual('native_media',result['operation']['kind']);op=result['operation']['id']
        request=self.workflow.apply(self.page(),op,url_ui=True)
        self.assertEqual('APPLE_UI_REQUIRED',request['state'])
        self.assertEqual('cua_reminders_url_once',request['execution_request']['execution'])
        self.assertEqual({'url':self.properties['url']},request['execution_request']['fields'])
        self.assertEqual([],self.media_writes)
        self.assertEqual('unknown',self.b.operation(op)['state']);self.assertEqual(1,self.b.operation(op)['dispatched'])
        with self.assertRaises(Blocked):self.workflow.apply(self.page(),op,url_ui=True)
        with self.assertRaises(Blocked):self.workflow.settle(self.page(),op)
        self.visible_url=self.properties['url']
        self.assertEqual('SYNCED',self.workflow.settle(self.page(),op)['state'])

    def test_url_ui_rejects_non_url_media_and_other_kinds_before_claim(self):
        result=self.workflow.plan(self.page());core=result['operation']['id']
        with self.assertRaisesRegex(Blocked,'URL-only'):self.workflow.apply(self.page(),core,url_ui=True)
        self.assertEqual('prepared',self.b.operation(core)['state']);self.assertEqual(0,self.b.operation(core)['dispatched'])
        self.properties['Tags']=['教师端']
        self.b.cancel(core)
        result=self.workflow.plan(self.page());core=result['operation']['id']
        self.workflow.apply(self.page(),core);result=self.workflow.settle(self.page(),core)
        # URL-only is now a normal first phase. Test the actual Tags phase;
        # explicitly choosing UI for URL does not authorize mixed media edits.
        url=result['operation']['id'];self.workflow.apply(self.page(),url)
        result=self.workflow.settle(self.page(),url);op=result['operation']['id']
        with self.assertRaisesRegex(Blocked,'URL-only'):self.workflow.apply(self.page(),op,url_ui=True)
        self.assertEqual('prepared',self.b.operation(op)['state']);self.assertEqual(0,self.b.operation(op)['dispatched'])

    def test_url_ui_cli_rejects_other_commands_before_loading_a_registry(self):
        import contextlib,io,workflow
        for command in ('plan','settle','inspect'):
            out=io.StringIO()
            with patch('sys.argv',['run.py',command,'--url-ui']),contextlib.redirect_stdout(out):
                self.assertEqual(2,workflow.main())
            self.assertEqual('--url-ui is only valid with apply',json.loads(out.getvalue())['reason'])

    def test_url_ui_protects_changed_native_before_frame(self):
        result=self.workflow.plan(self.page());core=result['operation']['id']
        self.workflow.apply(self.page(),core);result=self.workflow.settle(self.page(),core);op=result['operation']['id']
        self.target['name']='concurrent personal edit'
        with self.assertRaises(Blocked):self.workflow.apply(self.page(),op,url_ui=True)
        self.assertEqual('prepared',self.b.operation(op)['state']);self.assertEqual(0,self.b.operation(op)['dispatched'])

    def page(self):
        return {'id': self.properties['url'], 'page_last_edited_at': '2026-10-21T08:00:00Z',
                'text': '<parent-data-source url="collection://' + self.c['source_ds'] + '"/>\n'
                        '<properties>\n' + encoded(self.properties) + '\n</properties>\n'
                        '<content>\n' + self.content + '\n</content>\n</page>'}

    def native(self, request):
        self.native_calls.append(copy.deepcopy(request))
        if request['action'] == 'snapshot':
            tasks = [self.target] if self.target else []
            tasks += [t for t in self.other_targets.values() if t['url'] in request.get('source_urls', [])]
            return {**request, 'complete': True, 'tasks': copy.deepcopy(tasks)}
        # Model the adapter's request contract, not the coordinator's desired
        # projection. Otherwise omitted/wrong write_fields would pass unnoticed.
        if request['action'] == 'create':
            self.assertIsNone(self.target)
            self.target = {'id': str(uuid.uuid4()), 'account_id': 'a', 'list_id': 'l',
                           'name': '', 'body': '', 'url':'', 'list_name':'list', 'completed': False, 'priority': 0,
                           'due_date': None, 'allday_due_date': None, 'due_has_time': False,
                           'remind_me_date': None, 'alarms': [], 'flagged': False}
        else:
            self.assertEqual('update', request['action'])
            if request['expected'] != self.target:
                raise Blocked('fake adapter target drift')
            self.assertEqual(self.target['id'], request['id'])
        fields = request['desired']
        for key in ('name', 'body', 'url', 'completed', 'priority'):
            if key in fields:
                self.target[key] = fields[key]
        if 'due_date' in fields or 'allday_due_date' in fields:
            day, timed = fields.get('allday_due_date'), fields.get('due_date')
            if day or timed:
                at = datetime.fromisoformat(day or timed).astimezone(ZoneInfo('Asia/Shanghai'))
                midnight = at.replace(hour=0, minute=0, second=0, microsecond=0)
                self.target['due_date'] = at.astimezone(timezone.utc).isoformat()
                self.target['allday_due_date'] = midnight.astimezone(timezone.utc).isoformat()
            else:
                self.target.update(due_date=None, allday_due_date=None)
                if 'due_components' in self.target:self.target['due_components']=None
                if 'start_date' in self.target: self.target['start_date']=None
            self.target['due_has_time'] = bool(timed and not day)
        if 'remind_me_date' in fields or 'reminder_dates' in fields:
            times = fields.get('reminder_dates', [fields['remind_me_date']] if fields.get('remind_me_date') else [])
            self.target['alarms'] = [{'absolute': v, 'relative': 0} for v in times]
            self.target['remind_me_date'] = times[0] if len(times) == 1 else None
        self.target['modification_date'] = datetime.now(timezone.utc).isoformat()
        return copy.deepcopy(self.target)

    def read_media(self, shortcut_id, target_id, target):
        self.media_reads.append(target_id)
        self.assertEqual(self.target['id'], target_id)
        self.assertEqual(self.target['body'], target['body'])
        self.assertEqual(self.target['name'], target['name'])
        return {'target_id': target_id, 'url':self.visible_url, 'tags': self.tags[:], 'images': self.images[:],
                'parent_count':0,'parent_urls':[],'child_count':0,'child_urls':[],
                'complete': True, 'observed_at': datetime.now(timezone.utc).isoformat(),
                'evidence': 'fresh fake external read'}

    def write_media(self, shortcut_id, target_id, payload, **kwargs):
        self.media_writes.append(copy.deepcopy(payload))
        self.assertFalse(self.b.db.in_transaction)
        pending = [op['dispatched'] for op in self.b.status()['pending']
                   if op['source_id'] == sid(self.target['url'])]
        self.assertEqual([1], pending)
        if payload['write_url']:
            self.assertEqual(self.visible_url,payload['expected_url'])
            self.visible_url=payload['url']
        if payload['write_tags']:
            self.tags = payload['tags'][:]
        if payload['write_images']:
            import base64
            self.images = [hashlib.sha512(base64.b64decode(v)).hexdigest() for v in payload['images']]
        self.target['modification_date'] = datetime.now(timezone.utc).isoformat()
        # Write output deliberately does not represent the subsequent observation.
        return {'complete': False, 'tags': ['STALE'], 'images': []}

    def finish(self, result=None):
        result = result or self.workflow.plan(self.page())
        for _ in range(5):
            if result['state'] == 'SYNCED':
                return result
            self.assertEqual('PLANNED', result['state'])
            op_id = result['operation']['id']
            self.assertEqual('READBACK_REQUIRED', self.workflow.apply(self.page(), op_id)['state'])
            result = self.workflow.settle(self.page(), op_id)
        self.fail('workflow failed to converge')

    def initial_tree_core(self, parent=True):
        self.c.update(parent_property='Parent Task',children_property='Subtasks')
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        related='https://app.notion.com/p/'+'2'*32
        self.properties.update({'Parent Task':[related] if parent else [],'Subtasks':[] if parent else [related]})
        result=self.workflow.plan(self.page());op=result['operation']['id']
        self.workflow.apply(self.page(),op)
        source,_=self.workflow._source(self.page())
        self.b.verify(op,source,self.workflow.snapshot(self.source_id))
        return op

    def test_first_tree_url_initializes_before_tree_reconciliation(self):
        for parent,tags in ((True,[]),(False,[]),(True,['考试']),(False,['考试'])):
            self.tearDown();self.setUp();self.properties['Tags']=tags
            self.initial_tree_core(parent);target_id=self.target['id']
            result=self.workflow.plan(self.page())
            self.assertEqual('PLANNED',result['state'])
            self.assertEqual('native_media',result['operation']['kind'])
            self.assertEqual({'url':self.properties['url'],'tags':[],'images':[]},result['operation']['desired'])
            op=result['operation']['id'];self.workflow.apply(self.page(),op)
            result=self.workflow.settle(self.page(),op)
            self.assertEqual('TREE_RECONCILIATION_REQUIRED',result['state'])
            self.assertEqual(target_id,self.target['id']);self.assertEqual(self.properties['url'],self.visible_url)
            self.assertEqual([],self.tags);self.assertEqual([],self.b.status()['pending'])

    def test_first_tree_url_never_bypasses_drift_or_registered_baseline(self):
        for mutation in ('notes','source','tags','common','media'):
            self.tearDown();self.setUp();self.initial_tree_core()
            if mutation=='notes':self.target['body']='personal notes'
            elif mutation=='source':self.properties['Task name']='new source'
            elif mutation=='tags':self.tags=['personal']
            elif mutation=='common':self.b.db.execute('INSERT INTO sync_common VALUES(?,?)',(self.source_id,encoded({'source':{},'target':{}})))
            else:self.b.db.execute('INSERT INTO media_pairs VALUES(?,?,?)',(self.source_id,self.target['id'],encoded({'url':'','tags':[],'images':[]})))
            result=self.workflow.plan(self.page())
            self.assertNotEqual('PLANNED',result['state'],mutation)
            self.assertEqual([],self.b.status()['pending']);self.assertEqual('',self.visible_url)

    def test_create_then_media_then_zero_and_single_scope(self):
        self.properties['Tags'] = ['考试']
        first = self.workflow.plan(self.page())
        self.assertEqual('create', first['operation']['kind'])
        self.assertIsNone(self.target)
        op_id = first['operation']['id']
        self.workflow.apply(self.page(), op_id)
        second = self.workflow.settle(self.page(), op_id)
        self.assertEqual('native_media', second['operation']['kind'])
        target_id = self.target['id']
        final = self.finish(second)
        self.assertEqual(target_id, final['target_id'])
        self.assertEqual(['考试'], self.tags)
        self.assertEqual(0, final['repeat_operations'])
        self.assertEqual([], self.b.status()['pending'])
        self.assertEqual('not_observed_by_this_workflow', final['phone_delivery'])
        self.assertEqual('SYNCED', self.workflow.plan(self.page())['state'])
        self.assertEqual(2, len(self.media_writes))
        for request in self.native_calls:
            if request['action'] == 'snapshot':
                self.assertEqual([self.source_id], request['selected_source_ids'])

    def test_new_native_media_uses_direct_cli_with_gui_eventkit(self):
        import os
        transports=[]
        def external(*args,**kwargs):
            transports.append(kwargs.get('gui'))
            return self.write_media(*args,**kwargs)
        self.properties['Tags']=['教师端']
        with patch.dict(os.environ,{'NOTION_APPLE_GUI_TRANSPORT':'1'}),patch('shortcuts_io.run',side_effect=external):
            result=self.finish()
        self.assertEqual('SYNCED',result['state'])
        self.assertEqual([False,False],transports)

    def test_formal_initialization_verifies_url_before_tags_without_a_partial_baseline(self):
        self.properties['Tags']=['教师端']
        transports=[]
        def external(*args,**kwargs):
            transports.append(kwargs.get('gui'))
            return self.write_media(*args,**kwargs)
        core=self.workflow.plan(self.page())['operation']['id']
        self.workflow.apply(self.page(),core)
        result=self.workflow.settle(self.page(),core)
        self.assertEqual({'url':self.properties['url'],'tags':[],'images':[]},result['operation']['desired'])
        with patch('shortcuts_io.run',side_effect=external):self.finish(result)
        self.assertEqual([False,False],transports)

    def test_wrong_or_changed_native_executor_is_rejected_before_dispatch(self):
        core=self.workflow.plan(self.page())['operation']['id']
        self.workflow.apply(self.page(),core)
        op=self.workflow.settle(self.page(),core)['operation']['id']
        manifest={'shortcut_id':self.shortcut_id.upper(),'template_sha256':'a'*64}
        for values in ([{**manifest,'shortcut_id':str(uuid.uuid4()).upper()}],
                       [manifest,{**manifest,'template_sha256':'b'*64}]):
            with self.subTest(values=values),patch('shortcuts_io.installed_template',side_effect=values):
                with self.assertRaises((Blocked,ValueError)):self.workflow.apply(self.page(),op)
            self.assertEqual('prepared',self.b.operation(op)['state'])
            self.assertEqual(0,self.b.operation(op)['dispatched'])
            self.assertEqual([],self.media_writes)

    def test_eventkit_url_alone_cannot_count_as_synced(self):
        first=self.workflow.plan(self.page())
        self.workflow.apply(self.page(),first['operation']['id'])
        self.assertEqual(self.properties['url'],self.target['url'])
        self.assertEqual('',self.visible_url)
        next_result=self.workflow.settle(self.page(),first['operation']['id'])
        self.assertEqual('native_media',next_result['operation']['kind'])
        self.assertEqual(self.properties['url'],next_result['operation']['desired']['url'])

    def test_personal_url_change_blocks_other_native_updates(self):
        self.finish()
        self.visible_url='https://app.notion.com/p/'+'b'*32
        self.properties['Tags']=['考试']
        with self.assertRaises(Blocked):
            self.workflow.plan(self.page())
        self.assertEqual([],self.b.status()['pending'])

    def test_core_zero_does_not_skip_tag_change_or_clear(self):
        self.finish()
        for names in (['考试'], []):
            self.properties['Tags'] = names
            result = self.workflow.plan(self.page())
            self.assertEqual('native_media', result['operation']['kind'])
            self.finish(result)
            self.assertEqual(names, self.tags)

    def test_source_drift_preserves_prepared_without_writing(self):
        result = self.workflow.plan(self.page())
        op_id = result['operation']['id']
        self.properties['Task name'] = 'changed after plan'
        with self.assertRaises(Blocked):
            self.workflow.apply(self.page(), op_id)
        self.assertEqual('prepared', self.b.operation(op_id)['state'])
        self.assertIsNone(self.target)

    def test_core_timeout_settles_without_resending(self):
        result = self.workflow.plan(self.page())
        op_id = result['operation']['id']
        def changed_then_timeout(request):
            self.native(request)
            raise RuntimeError('transport lost after write')
        with patch('bridge.native', side_effect=changed_then_timeout):
            with self.assertRaises(RuntimeError):
                self.workflow.apply(self.page(), op_id)
        with self.assertRaises(Blocked):
            self.workflow.apply(self.page(), op_id)
        self.assertEqual('SYNCED', self.finish(self.workflow.settle(self.page(), op_id))['state'])
        self.assertEqual(1, sum(r['action'] == 'create' for r in self.native_calls))

    def test_media_timeout_never_replays_and_wrong_readback_stays_pending(self):
        self.finish()
        self.properties['Tags'] = ['考试']
        op_id = self.workflow.plan(self.page())['operation']['id']
        with patch('shortcuts_io.run', side_effect=RuntimeError('timeout')) as write:
            with self.assertRaises(Blocked):
                self.workflow.apply(self.page(), op_id)
            with self.assertRaises(Blocked):
                self.workflow.apply(self.page(), op_id)
            with self.assertRaises(Blocked):
                self.workflow.settle(self.page(), op_id)
            self.assertEqual(1, write.call_count)
        self.assertEqual('unknown', self.b.operation(op_id)['state'])

    def test_completion_handoff_is_once_and_preserves_history_without_another_write(self):
        self.properties.update({'date:Due:start': '2099-05-01', 'date:Due:is_datetime': 0})
        self.finish()
        before = copy.deepcopy(self.target)
        self.target['completed'] = True
        first = legacy_completion_plan(self)
        op_id = first['operation']['id']
        result = self.workflow.apply(self.page(), op_id)
        self.assertEqual('NOTION_WRITE_REQUIRED', result['state'])
        self.assertEqual({'Status': 'Done'}, result['connector_request']['properties'])
        with self.assertRaises(Blocked):
            self.workflow.apply(self.page(), op_id)
        with self.assertRaises(Blocked):
            self.workflow.settle(self.page(), op_id)
        self.properties['Status'] = 'Done'
        next_result = self.workflow.settle(self.page(), op_id)
        self.assertEqual('SYNCED', next_result['state'])
        self.assertEqual(before['alarms'], self.target['alarms'])
        self.assertEqual(before['due_date'], self.target['due_date'])
        self.assertTrue(self.target['completed'])
        self.assertEqual('SYNCED', self.workflow.plan(self.page())['state'])

    def test_missing_image_or_invalid_tags_block_before_core_create(self):
        self.content = '## 任务资料\n<image source="notion-file-block://source/image" />'
        with self.assertRaises(Blocked):
            self.workflow.plan(self.page())
        self.content = ''
        self.properties['Tags'] = ['has space']
        with self.assertRaises(Blocked):
            self.workflow.plan(self.page())
        self.assertIsNone(self.target)
        self.assertEqual([], self.native_calls)
        self.assertEqual([], self.b.status()['pending'])

    def test_cached_image_is_reused_by_workflow(self):
        import media
        self.content = '## 任务资料\n<image source="notion-file-block://source/image" />'
        image = self.root / 'input.png'
        image.write_bytes(b'\x89PNG\r\n\x1a\nfixture')
        key = source_row(self.page(), self.c['source_ds'])['_task_details']['image_refs'][0]
        media.assets(self.b, {'page': self.page(), 'assets': [{'source_key': key, 'path': str(image)}]})
        self.finish()
        self.assertEqual([hashlib.sha512(image.read_bytes()).hexdigest()], self.images)

    def test_native_personal_fields_preserved_before_core_edit(self):
        self.finish()
        self.tags = ['个人新增']
        self.properties['Task name'] = 'new title'
        with self.assertRaises(Blocked):
            self.workflow.plan(self.page())
        self.assertEqual('task', self.target['name'])
        self.assertEqual([], self.b.status()['pending'])

    def test_project_or_source_change_cannot_reuse_wrong_list(self):
        self.properties['Project'] = encoded([str(uuid.uuid4())])
        with self.assertRaises(Blocked):
            self.workflow.plan(self.page())
        self.properties.pop('Project')
        self.properties['url'] = 'https://app.notion.com/p/' + uuid.uuid4().hex
        with self.assertRaises(Blocked):
            self.workflow.plan(self.page())
        self.assertEqual([], self.native_calls)

    def test_unpaired_done_skips_instead_of_claiming_synced(self):
        self.properties['Status'] = 'Done'
        self.assertEqual('SKIPPED', self.workflow.plan(self.page())['state'])
        self.assertIsNone(self.target)

    def test_history_day_fills_missing_date_without_reopening_or_adding_alarm(self):
        self.finish()
        self.properties['Status'] = 'Done'
        self.finish()
        target_id = self.target['id']
        self.target['modification_date'] = '2020-12-01T08:00:00+00:00'
        result = self.workflow.history_day_plan(self.page(), '2020-11-29')
        op_id = result['operation']['id']
        self.workflow.apply(self.page(), op_id)
        self.assertEqual('SYNCED', self.workflow.settle(self.page(), op_id)['state'])
        self.assertEqual(target_id, self.target['id'])
        self.assertTrue(self.target['completed'])
        self.assertFalse(self.target['due_has_time'])
        self.assertEqual('2020-11-28T16:00:00+00:00', self.target['due_date'])
        self.assertEqual([], self.target['alarms'])
        self.assertEqual('HISTORY_DAY_VERIFIED', self.workflow.history_day_plan(self.page(), '2020-11-29')['state'])
        with self.assertRaises(Blocked):
            self.workflow.history_day_plan(self.page(), '2020-11-30')

    def test_explicit_done_intake_creates_then_completes_before_tree_handoff(self):
        self.c.update(source_ids=[], parent_property='Parent Task', children_property='Subtasks')
        self.b.db.execute('UPDATE config SET value=?', (encoded(self.c),))
        self.properties.update(Status='Done', **{'Parent Task': ['https://app.notion.com/p/'+'2'*32],
                                                 'Subtasks': []})
        allow_path = self.root / 'allowlist.json'
        allow_path.write_text(encoded({'account_id': 'a', 'list_ids': ['l'],
                                       'managed_sources': {'l': []}}))
        authorize = self.b.authorize_enrolled
        with patch.object(self.b, 'authorize_enrolled', side_effect=lambda q: authorize(q, allow_path)):
            self.assertEqual('ENROLLED', self.workflow.enroll(self.page(), None, import_done=True)['state'])
        self.properties['Status'] = 'Not Started'
        with self.assertRaisesRegex(Blocked, 'historical source changed'):
            self.workflow.plan(self.page())
        self.properties['Status'] = 'Done'
        result = self.workflow.plan(self.page())
        for _ in range(4):
            if result['state'] == 'TREE_RECONCILIATION_REQUIRED':
                break
            self.assertEqual('PLANNED', result['state'])
            op_id = result['operation']['id']
            if result['operation']['kind']=='target_update':
                real_media = self.workflow.media_read
                self.workflow.media_read = lambda *args: {**real_media(*args),
                    'parent_count': 1, 'parent_urls': ['https://app.notion.com/p/'+'2'*32]}
                with self.assertRaisesRegex(Blocked, 'freshly verified flat'):
                    self.workflow.apply(self.page(), op_id)
                self.workflow.media_read = real_media
            self.workflow.apply(self.page(), op_id)
            result = self.workflow.settle(self.page(), op_id)
        self.assertEqual('TREE_RECONCILIATION_REQUIRED', result['state'])
        writes = [r for r in self.native_calls if r['action'] in ('create', 'update')]
        self.assertEqual([('create', False), ('update', True)],
                         [(r['action'], r['desired'].get('completed', False)) for r in writes])
        self.assertEqual(self.target['id'], writes[1]['id'])
        self.assertEqual(self.properties['url'], self.visible_url)
        self.assertEqual([], self.target['alarms'])
        self.assertTrue(self.target['completed'])

    def test_missing_registry_and_readonly_inspect(self):
        missing = self.root / 'typo.sqlite'
        with self.assertRaises(Blocked):
            existing_registry(missing)
        self.assertFalse(missing.exists())
        path = Path(self.b.path)
        before = path.read_bytes()
        self.assertEqual('READY', inspect_registry(path)['state'])
        self.assertEqual(before, path.read_bytes())

    def test_scoped_snapshot_rejects_foreign_or_duplicate_before_shortcuts(self):
        self.finish()
        called = len(self.media_reads)
        def extra(request):
            value = self.native(request)
            duplicate = {**self.target, 'id': str(uuid.uuid4())}
            value['tasks'].append(duplicate)
            return value
        self.workflow.native_read = extra
        with self.assertRaises(Blocked):
            self.workflow.plan(self.page())
        self.assertEqual(called, len(self.media_reads))

    def test_recorded_start_residue_without_due_gets_an_owned_date_clear(self):
        self.finish()
        self.target['start_date']='2099-05-01T01:00:00+00:00'
        self.b.db.execute('UPDATE pairs SET target=?',(encoded(self.target),))
        import reconciliation
        reconciliation.remember(self.b,self.workflow._source(self.page())[0],self.target,
                                self.read_media(self.shortcut_id,self.target['id'],self.target))
        result=self.workflow.plan(self.page());self.assertEqual('target_update',result['operation']['kind'])
        self.finish(result);self.assertIsNone(self.target['start_date'])
        writes=[q for q in self.native_calls if q['action']=='update']
        self.assertIn('due_date',writes[-1]['desired']);self.assertIsNone(writes[-1]['desired']['due_date'])
        self.assertEqual('SYNCED',self.workflow.plan(self.page())['state'])

    def test_empty_due_legacy_core_receipt_cannot_adopt_unowned_start_clear(self):
        self.finish();self.target['start_date']='2099-05-01T01:00:00+00:00'
        self.b.db.execute('UPDATE pairs SET target=?',(encoded(self.target),))
        import reconciliation
        reconciliation.remember(self.b,self.workflow._source(self.page())[0],self.target,
                                self.read_media(self.shortcut_id,self.target['id'],self.target))
        result=self.workflow.plan(self.page());op=result['operation']['id'];self.workflow.apply(self.page(),op)
        receipt=json.loads(self.b.operation(op)['receipt']);receipt.pop('native_request_fields')
        self.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),op))
        with self.assertRaisesRegex(Blocked,'unowned native start change'):self.workflow.settle(self.page(),op)

    def test_split_snapshot_drift_is_rejected(self):
        self.finish()
        def drift(*args):
            result = self.read_media(*args)
            self.target['name'] = 'edited while reading tags'
            return result
        self.workflow.media_read = drift
        with self.assertRaises(Blocked):
            self.workflow.plan(self.page())

    def test_skill_entrypoint_runs_outside_repository_without_writes(self):
        script = Path(__file__).resolve().parents[2] / 'skills/notion-apple-reminders/scripts/run.py'
        before = Path(self.b.path).read_bytes()
        result = subprocess.run([sys.executable, str(script), 'inspect', '--db', str(self.b.path)],
                                cwd=self.tmp.name, capture_output=True, text=True)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual('READY', json.loads(result.stdout)['state'])
        self.assertEqual(before, Path(self.b.path).read_bytes())

    def test_verified_phase_survives_failure_to_plan_next_phase(self):
        op_id = self.workflow.plan(self.page())['operation']['id']
        self.workflow.apply(self.page(), op_id)
        with patch.object(self.workflow, 'plan', side_effect=RuntimeError('next read unavailable')):
            result = self.workflow.settle(self.page(), op_id)
        self.assertEqual('BLOCKED', result['state'])
        self.assertEqual('verified', result['settled_operation']['state'])
        self.assertEqual('plan', result['next']['then'])
        self.assertEqual([], self.b.status()['pending'])
        self.assertEqual('SYNCED', self.finish()['state'])

    def test_local_enrollment_keeps_pairs_and_adds_only_exact_new_source(self):
        self.finish()
        pair_before = tuple(self.b.db.execute('SELECT * FROM pairs').fetchone())
        new_id = str(uuid.uuid4())
        self.properties['url'] = 'https://app.notion.com/p/' + new_id.replace('-', '')
        allow_path = self.root / 'allowlist.json'
        allow_path.write_text(encoded({'account_id': 'a', 'list_ids': ['l'],
                                       'managed_sources': {'l': ['https://app.notion.com/p/' + self.source_id.replace('-', '')]}}))
        authorize = self.b.authorize_enrolled
        with patch.object(self.b, 'authorize_enrolled', side_effect=lambda q: authorize(q, allow_path)):
            with self.assertRaises(Blocked):
                self.workflow.enroll(self.page(), False)
            self.assertEqual('ENROLLED', self.workflow.enroll(self.page(), True)['state'])
            self.assertEqual('ENROLLED', self.workflow.enroll(self.page(), True)['state'])
        self.assertEqual([self.source_id, new_id], self.b.config()['source_ids'])
        self.assertEqual(pair_before, tuple(self.b.db.execute('SELECT * FROM pairs').fetchone()))
        self.assertEqual(2, len(json.loads(allow_path.read_text())['managed_sources']['l']))
        self.assertEqual([], self.b.status()['pending'])

    def test_new_task_with_image_syncs_once_while_another_update_is_sent(self):
        import media
        from sync_entry import sync

        self.finish()
        old_url = self.properties['url']
        self.properties['Status'] = 'Done'
        pending_id = sync(self.workflow, self.page())['operation']['id']
        self.assertEqual('READBACK_REQUIRED', sync(self.workflow, self.page())['state'])
        pending = self.b.operation(pending_id)
        self.assertEqual(('target_update', 'sent', 1),
                         (pending['kind'], pending['state'], pending['dispatched']))
        self.assertEqual({'completed': True}, json.loads(pending['receipt'])['native_request_fields'])
        old_target = copy.deepcopy(self.target)
        old_pair = tuple(self.b.db.execute('SELECT * FROM pairs').fetchone())
        self.other_targets[old_target['id']] = self.target
        self.target = None
        self.visible_url = ''
        self.native_calls.clear()

        new_id = str(uuid.uuid4())
        new_url = 'https://app.notion.com/p/' + new_id.replace('-', '')
        self.properties.update(url=new_url, Status='Not Started', Tags=['考试'])
        self.properties['Task name'] = 'new task'
        self.content = '## 任务资料\n<image source="notion-file-block://source/image" />'
        image = self.root / 'input.png'
        image.write_bytes(b'\x89PNG\r\n\x1a\nfixture')
        image_key = source_row(self.page(), self.c['source_ds'])['_task_details']['image_refs'][0]
        allow_path = self.root / 'allowlist.json'
        allow_path.write_text(encoded({'account_id': 'a', 'list_ids': ['l'],
                                       'managed_sources': {'l': [old_url]}}))
        authorize = self.b.authorize_enrolled
        with patch.object(self.b, 'authorize_enrolled', side_effect=lambda q: authorize(q, allow_path)):
            self.assertEqual('ENROLLED', self.workflow.enroll(self.page(), True)['state'])
        self.assertEqual([old_url, new_url], json.loads(allow_path.read_text())['managed_sources']['l'])
        media.assets(self.b, {'page': self.page(), 'assets': [{'source_key': image_key, 'path': str(image)}]})

        phases = []
        for _ in range(10):
            result = sync(self.workflow, self.page())
            phases.append(result['state'])
            if result['state'] == 'SYNCED':
                break
        self.assertIn('READBACK_REQUIRED', phases)
        self.assertEqual('SYNCED', result['state'], result)
        self.assertEqual('verified', result['core'])
        self.assertEqual('verified', result['native_media'])
        self.assertEqual(new_url, result['verified_target']['visible_url'])
        self.assertEqual([hashlib.sha512(image.read_bytes()).hexdigest()], self.images)
        self.assertEqual(['考试'], self.tags)
        self.assertEqual(old_target, self.other_targets[old_target['id']])
        self.assertEqual(old_pair, tuple(self.b.db.execute(
            'SELECT * FROM pairs WHERE source_id=?', (self.source_id,)).fetchone()))
        self.assertEqual(pending, self.b.operation(pending_id))
        self.assertEqual([pending_id], [op['id'] for op in self.b.status()['pending']])

        media_writes = len(self.media_writes)
        repeated = sync(self.workflow, self.page())
        self.assertEqual(('SYNCED', 0, result['target_id']),
                         (repeated['state'], repeated['repeat_operations'], repeated['target_id']))
        self.assertEqual(media_writes, len(self.media_writes))
        self.assertEqual(['create'], [q['action'] for q in self.native_calls if q['action'] != 'snapshot'])
        self.assertTrue(all(q['selected_source_ids'] == [new_id]
                            for q in self.native_calls if q['action'] == 'snapshot'))
        self.assertEqual(pending, self.b.operation(pending_id))

    def test_unknown_allowlist_append_blocks_only_conflicting_use(self):
        from sync_entry import sync

        old_url = self.properties['url']
        old_id = str(uuid.uuid4())
        allowed_url = 'https://app.notion.com/p/' + old_id.replace('-', '')
        self.b.db.execute('UPDATE config SET value=?',
                          (encoded({**self.c, 'source_ids': [self.source_id, old_id]}),))
        allow_path = self.root / 'allowlist.json'
        allow_path.write_text(encoded({'account_id': 'a', 'list_ids': ['l'],
                                       'managed_sources': {'l': [allowed_url]}}))
        operation_id = str(uuid.uuid4())

        def interrupt_after_replace(source, target):
            replace(source, target)
            raise OSError('interrupted before allowlist readback')

        with patch('bridge.os.replace', side_effect=interrupt_after_replace), self.assertRaises(OSError):
            self.b.authorize_enrolled({'source_id': self.source_id, 'operation_id': operation_id}, allow_path)
        unknown = self.b.operation(operation_id)
        self.assertEqual('unknown', unknown['state'])
        with self.assertRaises(Blocked):
            self.b.authorize_enrolled({'source_id': self.source_id, 'operation_id': str(uuid.uuid4())}, allow_path)
        self.assertEqual(unknown, self.b.operation(operation_id))

        self.properties['url'] = allowed_url
        self.assertEqual('PLANNED', sync(self.workflow, self.page())['state'])
        new_url = 'https://app.notion.com/p/' + uuid.uuid4().hex
        self.properties['url'] = new_url
        authorize = self.b.authorize_enrolled
        with patch.object(self.b, 'authorize_enrolled', side_effect=lambda q: authorize(q, allow_path)):
            with self.assertRaises(Blocked):
                self.workflow.enroll(self.page(), True)
            self.assertIn(sid(new_url), self.b.config()['source_ids'])
            self.assertEqual([allowed_url, old_url], json.loads(allow_path.read_text())['managed_sources']['l'])
            self.assertEqual(unknown, self.b.operation(operation_id))
            self.assertEqual('verified', self.b.verify_allowlist({'id': operation_id}, allow_path)['state'])
            self.assertEqual('ENROLLED', self.workflow.enroll(self.page(), True)['state'])
        self.assertEqual([allowed_url, old_url, new_url], json.loads(allow_path.read_text())['managed_sources']['l'])

    def test_allowlist_readback_error_preserves_concurrent_verification(self):
        allow_path = self.root / 'allowlist.json'
        allow_path.write_text(encoded({'account_id': 'a', 'list_ids': ['l'],
                                       'managed_sources': {'l': []}}))
        operation_id = str(uuid.uuid4())

        def verify_then_interrupt(source, target):
            replace(source, target)
            other = Bridge(self.b.path)
            try:
                other.verify_allowlist({'id': operation_id}, allow_path)
            finally:
                other.db.close()
            raise OSError('writer lost its own readback')

        with patch('bridge.os.replace', side_effect=verify_then_interrupt), self.assertRaises(OSError):
            self.b.authorize_enrolled({'source_id': self.source_id, 'operation_id': operation_id}, allow_path)
        op = self.b.operation(operation_id)
        self.assertEqual('verified', op['state'])
        self.assertEqual([self.properties['url']], json.loads(op['receipt'])['managed_sources']['l'])
        self.assertEqual([], self.b.status()['pending'])

    def test_unverified_first_visible_url_still_blocks_another_task(self):
        from sync_entry import sync

        sync(self.workflow, self.page())
        self.assertEqual('READBACK_REQUIRED', sync(self.workflow, self.page())['state'])
        media_plan = sync(self.workflow, self.page())['operation']
        self.assertEqual('native_media', media_plan['kind'])
        self.assertEqual('READBACK_REQUIRED', sync(self.workflow, self.page())['state'])
        pending = self.b.operation(media_plan['id'])
        self.assertEqual('', pending['target_before']['_media']['url'])
        self.assertEqual('unknown', pending['state'])

        self.properties['url'] = 'https://app.notion.com/p/' + uuid.uuid4().hex
        with self.assertRaises(Blocked):
            self.workflow.enroll(self.page(), True)
        self.assertNotIn(sid(self.properties['url']), self.b.config()['source_ids'])
        self.assertEqual(pending, self.b.operation(media_plan['id']))

    def test_selected_sync_leaves_other_registered_task_untouched(self):
        self.finish()
        other_id, other_target = str(uuid.uuid4()), str(uuid.uuid4())
        self.b.db.execute('UPDATE config SET value=?', (encoded({**self.c, 'source_ids': [self.source_id, other_id]}),))
        self.b.db.execute('INSERT INTO pairs VALUES(?,?,?,?,?)',
                          (other_id, other_target, encoded({'preserve': 'source'}), encoded({'preserve': 'target'}), 0))
        before = tuple(self.b.db.execute('SELECT * FROM pairs WHERE source_id=?', (other_id,)).fetchone())
        self.properties['Task name'] = 'rename selected task'
        self.finish()
        after = tuple(self.b.db.execute('SELECT * FROM pairs WHERE source_id=?', (other_id,)).fetchone())
        self.assertEqual(before, after)
        self.assertNotIn(other_target, self.media_reads)
        for request in self.native_calls:
            if request['action'] == 'snapshot':
                self.assertEqual([self.source_id], request['selected_source_ids'])
                self.assertNotIn(other_target, request['target_ids'])

    def test_output_cannot_overwrite_registry_or_input(self):
        script = Path(__file__).resolve().parents[2] / 'skills/notion-apple-reminders/scripts/run.py'
        path = Path(self.b.path)
        before = path.read_bytes()
        result = subprocess.run([sys.executable, str(script), 'inspect', '--db', str(path),
                                 '--output', str(path)], capture_output=True, text=True)
        self.assertEqual(2, result.returncode)
        self.assertEqual(before, path.read_bytes())
        source = self.root / 'input.json'
        source.write_text(encoded({'source': {'Task name': 'test'}}))
        before = source.read_bytes()
        result = subprocess.run([sys.executable, str(script), 'propose', '--input', str(source),
                                 '--output', str(source)], capture_output=True, text=True)
        self.assertEqual(2, result.returncode)
        self.assertEqual(before, source.read_bytes())

    def test_media_predispatch_failure_keeps_plan_reusable(self):
        self.finish()
        self.properties['Tags'] = ['考试']
        op_id = self.workflow.plan(self.page())['operation']['id']
        for failed_boundary in ('shortcuts_io.read', 'shortcuts_io.write_request'):
            with self.subTest(boundary=failed_boundary):
                with patch(failed_boundary, side_effect=RuntimeError('failed before write')), patch('shortcuts_io.run') as write:
                    with self.assertRaises(RuntimeError):
                        self.workflow.apply(self.page(), op_id)
                    write.assert_not_called()
                self.assertEqual('prepared', self.b.operation(op_id)['state'])
                self.assertEqual(0, self.b.operation(op_id)['dispatched'])
        self.workflow.apply(self.page(), op_id)
        self.assertEqual('SYNCED', self.finish(self.workflow.settle(self.page(), op_id))['state'])

    def test_successful_create_receipt_prevents_replacement_pairing(self):
        op_id = self.workflow.plan(self.page())['operation']['id']
        self.workflow.apply(self.page(), op_id)
        original_id = self.target['id']
        self.target['id'] = str(uuid.uuid4())
        with self.assertRaises(Blocked):
            self.workflow.settle(self.page(), op_id)
        self.assertEqual(0, self.b.status()['pairs'])
        self.target['id'] = original_id
        self.assertEqual('SYNCED', self.finish(self.workflow.settle(self.page(), op_id))['state'])

    def test_late_transport_error_does_not_reopen_verified_core(self):
        op_id = self.workflow.plan(self.page())['operation']['id']
        def effect_and_concurrent_verify_then_error(request):
            result = self.native(request)
            source = source_row(self.page(), self.c['source_ds'])
            self.b.verify(op_id, source, self.workflow.snapshot(self.source_id))
            raise RuntimeError('response lost after another reader verified')
        with patch('bridge.native', side_effect=effect_and_concurrent_verify_then_error):
            with self.assertRaises(RuntimeError):
                self.workflow.apply(self.page(), op_id)
        self.assertEqual('verified', self.b.operation(op_id)['state'])
        self.assertEqual([], self.b.status()['pending'])

    def test_late_media_result_preserves_concurrent_verification_evidence(self):
        self.finish()
        self.properties['Tags'] = ['考试']
        op_id = self.workflow.plan(self.page())['operation']['id']
        def effect_and_concurrent_verify(*args, **kwargs):
            result = self.write_media(*args, **kwargs)
            self.b.verify(op_id, source_row(self.page(), self.c['source_ds']),
                          self.workflow.snapshot(self.source_id))
            return result
        with patch('shortcuts_io.run', side_effect=effect_and_concurrent_verify):
            self.workflow.apply(self.page(), op_id)
        op = self.b.operation(op_id)
        self.assertEqual('verified', op['state'])
        self.assertIn('readback', json.loads(op['receipt']))

    def test_settle_can_repeat_after_verification_without_reissuing(self):
        op_id = self.workflow.plan(self.page())['operation']['id']
        self.workflow.apply(self.page(), op_id)
        self.assertEqual('SYNCED', self.finish(self.workflow.settle(self.page(), op_id))['state'])
        self.assertEqual('SYNCED', self.workflow.settle(self.page(), op_id)['state'])
        self.assertEqual(1, sum(q['action'] == 'create' for q in self.native_calls))

    def test_timed_due_transport_and_title_only_update(self):
        self.properties.update({'date:Due:start': '2099-05-01T14:30:00+08:00', 'date:Due:is_datetime': 1})
        self.finish()
        target_id = self.target['id']
        self.assertEqual('2099-05-01T06:30:00+00:00', self.target['due_date'])
        self.assertEqual('2099-04-30T16:00:00+00:00', self.target['allday_due_date'])
        self.assertTrue(self.target['due_has_time'])
        self.properties['Task name'] = 'new title'
        self.finish()
        update = [q for q in self.native_calls if q['action'] == 'update'][-1]
        self.assertEqual({'name': 'new title'}, update['desired'])
        self.assertEqual(target_id, self.target['id'])
        self.assertEqual('2099-05-01T06:30:00+00:00', self.target['remind_me_date'])

    def test_invalid_output_blocks_apply_before_claim(self):
        import io
        from workflow import main
        op_id = self.workflow.plan(self.page())['operation']['id']
        source = self.root / 'input.json'
        source.write_text(encoded({'page': self.page()}))
        not_a_directory = self.root / 'file'
        not_a_directory.write_text('preserve')
        argv = ['run.py', 'apply', '--db', str(self.b.path), '--operation-id', op_id,
                '--input', str(source), '--output', str(not_a_directory / 'result.json')]
        with patch('sys.argv', argv), patch('sys.stdout', new_callable=io.StringIO) as stdout:
            self.assertEqual(2, main())
        self.assertEqual('BLOCKED', json.loads(stdout.getvalue())['state'])
        self.assertEqual('prepared', self.b.operation(op_id)['state'])
        self.assertIsNone(self.target)

    def test_lower_level_claim_checks_registered_media_drift(self):
        self.finish()
        self.properties['Task name'] = 'updated title'
        op_id = self.workflow.plan(self.page())['operation']['id']
        self.tags = ['个人新增']
        with self.assertRaises(Blocked):
            self.b.claim(op_id, source_row(self.page(), self.c['source_ds']),
                         self.workflow.snapshot(self.source_id))
        self.assertEqual('prepared', self.b.operation(op_id)['state'])
        self.assertEqual('task', self.target['name'])

    def test_output_protection_covers_legacy_and_read_only_entries(self):
        root = Path(__file__).resolve().parent
        path = Path(self.b.path)
        before = path.read_bytes()
        source = self.root / 'read.json'
        source.write_text(encoded({'target_id': 'unused', 'notes': 'unused'}))
        commands = [
            [str(root / 'bridge.py'), '--db', str(path), '--output', str(path), 'status'],
            [str(root / 'shortcuts_io.py'), '--input', str(source), '--output', str(path)],
        ]
        for command in commands:
            result = subprocess.run([sys.executable, *command], capture_output=True, text=True)
            self.assertEqual(2, result.returncode, result.stderr)
            self.assertEqual('BLOCKED', json.loads(result.stdout)['state'])
            self.assertEqual(before, path.read_bytes())

    def test_output_aliases_block_and_normal_result_remains_private(self):
        from json_output import reserve_output, save_output
        path = Path(self.b.path)
        for name, kind in [('alias.sqlite', 'symlink'), ('hard.sqlite', 'hardlink')]:
            alias = self.root / name
            if kind == 'symlink':
                alias.symlink_to(path)
            else:
                import os
                os.link(path, alias)
            with self.assertRaises(ValueError):
                reserve_output(alias, registry=path)
        with self.assertRaises(ValueError):
            reserve_output(str(path) + '-wal', registry=path)
        output = self.root / 'result.json'
        reserved = reserve_output(output, registry=path)
        save_output({'state': 'READY'}, output, reserved)
        self.assertEqual({'state': 'READY'}, json.loads(output.read_text()))
        self.assertEqual(0o600, output.stat().st_mode & 0o777)
        self.assertFalse(reserved.exists())


if __name__ == '__main__':
    unittest.main()
