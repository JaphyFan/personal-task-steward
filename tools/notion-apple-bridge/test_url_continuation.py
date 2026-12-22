"""Exercise the original coordinator against a partially applied external edit."""
import copy
from datetime import datetime, timezone, timedelta
import json
import unittest
from unittest.mock import patch

from bridge import Blocked, encoded, source_row
import media
from test_workflow import WorkflowTests


class URLContinuationTests(unittest.TestCase):
    setUp=WorkflowTests.setUp
    tearDown=WorkflowTests.tearDown
    page=WorkflowTests.page
    native=WorkflowTests.native
    read_media=WorkflowTests.read_media
    write_media=WorkflowTests.write_media

    def partial(self):
        self.c['isolation_test'] = True
        self.b.db.execute('UPDATE config SET value=?', (encoded(self.c),))
        self.properties['Tags'] = ['教师端']
        self.content = '## 任务资料\n<image source="notion-file-block://qa/image" />'
        image = self.root / 'qa.png'
        image.write_bytes(b'\x89PNG\r\n\x1a\nqa')
        key = source_row(self.page(), self.c['source_ds'])['_task_details']['image_refs'][0]
        media.assets(self.b, {'page': self.page(), 'assets': [{'source_key': key, 'path': str(image)}]})
        core = self.workflow.plan(self.page())['operation']['id']
        self.workflow.apply(self.page(), core)
        op = self.workflow.settle(self.page(), core)['operation']['id']
        # Historical mixed intent fixture; new initialization now plans URL
        # separately, but its already-issued predecessor must retain semantics.
        full=media.desired(self.b,source_row(self.page(),self.c['source_ds']))
        self.b.db.execute('UPDATE operations SET desired=?,receipt=NULL WHERE id=?',(encoded(full),op))
        def partial_write(*args, **kwargs):
            self.write_media(*args, **kwargs)
            self.visible_url = ''
            return {'complete': False, 'target_id': self.target['id'],
                    'observed_at': datetime.now(timezone.utc).isoformat()}
        with patch('shortcuts_io.run', side_effect=partial_write):
            self.workflow.apply(self.page(), op)
        with self.assertRaises(Blocked):
            self.workflow.settle(self.page(), op)
        self.op = op
        self.original = copy.deepcopy(self.b.operation(op))
        self.stop = {'execution_stopped': True, 'stop_evidence': 'owned CLI exited and launch job absent',
                     'stopped_at': datetime.now(timezone.utc).isoformat()}
        self.manifest = {'shortcut_id': self.shortcut_id, 'template_sha256': 'a' * 64}
        self.fixture_manifest = patch('shortcuts_io.installed_template', return_value=self.manifest, create=True)
        self.fixture_manifest.start()
        self.addCleanup(self.fixture_manifest.stop)

    def prepare(self, stop=None):
        call = getattr(self.workflow, 'url_continuation_plan', None)
        self.assertTrue(callable(call), 'missing controlled URL continuation')
        return call(self.page(), self.op, stop or self.stop)

    def test_partial_effect_can_finish_only_url_without_replaying_original(self):
        self.partial()
        planned = self.prepare()
        stage = planned['continuation']['id']
        before_tags, before_images = self.tags[:], self.images[:]
        self.assertEqual('unknown', self.b.operation(self.op)['state'])
        self.assertEqual(1, self.b.operation(self.op)['dispatched'])
        with self.assertRaises(Blocked):
            self.workflow.apply(self.page(), self.op)
        result = self.workflow.url_continuation_apply(self.page(), self.op, stage)
        self.assertEqual('READBACK_REQUIRED', result['state'])
        q = self.media_writes[-1]
        self.assertEqual((1, 1, 0, 0), tuple(q[k] for k in ('write_any','write_url','write_tags','write_images')))
        self.assertEqual(self.properties['url'], q['url'])
        self.assertEqual((before_tags,before_images), (self.tags,self.images))
        self.assertEqual(2, len(self.media_writes))
        with self.assertRaises(Blocked):
            self.workflow.url_continuation_apply(self.page(), self.op, stage)
        final = self.workflow.settle(self.page(), self.op)
        self.assertEqual('SYNCED', final['state'])
        saved = self.b.operation(self.op)
        for key in ('source','desired','target_before','dispatched'):
            self.assertEqual(self.original[key], saved[key])
        self.assertEqual([], self.b.status()['pending'])

    def test_partial_stage_plan_is_idempotent_and_never_advances_baseline(self):
        self.partial()
        first = self.prepare()
        second = self.prepare()
        self.assertEqual(first['continuation']['id'], second['continuation']['id'])
        self.assertEqual(1, len(self.media_writes))
        self.assertEqual(0,self.b.db.execute('SELECT count(*) FROM media_pairs').fetchone()[0])

    def test_stop_proof_and_strict_time_order_are_required(self):
        self.partial()
        issued=json.loads(self.original['receipt'])['issued_at']
        for change in ({'execution_stopped':False},{'stop_evidence':''},{'stopped_at':issued},
                       {'stopped_at':(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()}):
            with self.subTest(change=change), self.assertRaises(Blocked):
                self.prepare({**self.stop,**change})
        self.assertNotIn('url_continuation',json.loads(self.b.operation(self.op)['receipt']))

    def test_formal_profile_and_extra_effects_are_rejected(self):
        self.partial()
        self.b.db.execute('UPDATE config SET value=?',(encoded({**self.c,'isolation_test':False}),))
        with self.assertRaises(Blocked):self.prepare()
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        self.tags=['个人新增']
        with self.assertRaises(Blocked):self.prepare()
        self.tags=['教师端'];self.target['priority']=9
        with self.assertRaises(Blocked):self.prepare()

    def test_source_and_executor_and_target_drift_reject_before_dispatch(self):
        self.partial();stage=self.prepare()['continuation']['id']
        self.properties['Task name']='concurrent source'
        with self.assertRaises(Blocked):self.workflow.url_continuation_apply(self.page(),self.op,stage)
        self.properties['Task name']='task'
        self.manifest['template_sha256']='b'*64
        with self.assertRaises(Blocked):self.workflow.url_continuation_apply(self.page(),self.op,stage)
        self.manifest['template_sha256']='a'*64
        self.target['modification_date']='2026-10-01T00:00:00Z'
        with self.assertRaises(Blocked):self.workflow.url_continuation_apply(self.page(),self.op,stage)
        self.assertEqual(1,len(self.media_writes))

    def test_unknown_continuation_never_gets_a_second_dispatch(self):
        self.partial();stage=self.prepare()['continuation']['id']
        with patch('shortcuts_io.run',side_effect=RuntimeError('timeout')):
            with self.assertRaises(Blocked):self.workflow.url_continuation_apply(self.page(),self.op,stage)
        with self.assertRaises(Blocked):self.workflow.url_continuation_apply(self.page(),self.op,stage)
        with self.assertRaises(Blocked):self.prepare()
        self.assertEqual('unknown',self.b.operation(self.op)['state'])
        self.assertEqual(1,len(self.media_writes))

    def test_wrong_stage_and_another_pending_operation_cannot_dispatch(self):
        self.partial();stage=self.prepare()['continuation']['id']
        with self.assertRaises(Blocked):self.workflow.url_continuation_apply(self.page(),self.op,'wrong-stage')
        self.b.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?,?,?,?)',
                         ('other','other','create','{}','{}',None,'prepared',0,None))
        with self.assertRaises(Blocked):self.workflow.url_continuation_apply(self.page(),self.op,stage)
        self.assertEqual(1,len(self.media_writes))

    def test_original_settle_cannot_accept_an_execution_still_running(self):
        self.partial();stage=self.prepare()['continuation']['id']
        def running(*args,**kwargs):
            result=self.write_media(*args,**kwargs)
            with self.assertRaisesRegex(Blocked,'still running'):
                self.workflow.settle(self.page(),self.op)
            return result
        with patch('shortcuts_io.run',side_effect=running):
            self.workflow.url_continuation_apply(self.page(),self.op,stage)
        self.assertEqual('SYNCED',self.workflow.settle(self.page(),self.op)['state'])


del WorkflowTests
