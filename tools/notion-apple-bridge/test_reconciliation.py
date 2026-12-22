import copy
from datetime import datetime,timezone
import json
import unittest
from unittest.mock import patch
import uuid

import test_workflow
from bridge import Blocked,encoded,source_row


class LimitedSyncTests(unittest.TestCase):
    setUp=test_workflow.WorkflowTests.setUp
    tearDown=test_workflow.WorkflowTests.tearDown
    page=test_workflow.WorkflowTests.page
    native=test_workflow.WorkflowTests.native
    read_media=test_workflow.WorkflowTests.read_media
    write_media=test_workflow.WorkflowTests.write_media
    finish=test_workflow.WorkflowTests.finish

    def activate(self):
        self.finish()
        self.c['sync_mode']='limited'
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))

    def schema(self):
        return {'url':'collection://'+self.c['source_ds'],'schema':{
            'Task name':{'type':'title'},'Due':{'type':'date'},'Status':{'type':'status'},
            'Priority':{'type':'select','options':[{'name':v} for v in ('High','Medium','Low')]},
            'Tags':{'type':'multi_select','options':[{'name':v} for v in ('教师端','学生端')]}}}

    def consume(self,result):
        op=result['operation']['id']
        response=self.workflow.apply(self.page(),op,schema=self.schema())
        if response['state']=='NOTION_WRITE_REQUIRED': self.properties.update(response['connector_request']['properties'])
        return self.workflow.settle(self.page(),op,schema=self.schema())

    def test_restricted_sync_never_plans_or_claims_inbound_updates(self):
        from sync_entry import sync

        self.activate()
        self.target['name'] = 'phone title'
        baseline = self.b.db.execute('SELECT value FROM sync_common').fetchone()[0]
        with self.assertRaisesRegex(Blocked, 'Notion writeback'):
            sync(self.workflow, self.page(), self.schema(), no_notion_writeback=True)
        self.assertEqual([], self.b.status()['pending'])
        self.assertEqual(baseline, self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual('phone title', self.target['name'])

        operation_id = sync(self.workflow, self.page(), self.schema())['operation']['id']
        with self.assertRaisesRegex(Blocked, 'Notion writeback'):
            sync(self.workflow, self.page(), self.schema(), no_notion_writeback=True)
        self.assertEqual('prepared', self.b.operation(operation_id)['state'])
        self.assertFalse(self.b.operation(operation_id)['dispatched'])

    def test_restricted_sync_blocks_legacy_completion_before_planning(self):
        from sync_entry import sync

        self.finish()
        self.target['completed'] = True
        with self.assertRaisesRegex(Blocked, 'Notion writeback'):
            sync(self.workflow, self.page(), no_notion_writeback=True)
        self.assertEqual([], self.b.status()['pending'])
        self.assertTrue(self.target['completed'])

    def test_stale_inbound_claim_cannot_issue_twice_across_connections(self):
        import reconciliation
        from bridge import Bridge

        self.activate()
        self.target['name'] = 'phone title'
        operation_id = self.workflow.plan(self.page(), self.schema())['operation']['id']
        other = Bridge(self.root / 'registry.sqlite')
        self.addCleanup(other.db.close)
        stale = other.operation(operation_id)
        issued = self.workflow.apply(self.page(), operation_id, self.schema())
        self.assertEqual('NOTION_WRITE_REQUIRED', issued['state'])
        row, _ = self.workflow._source(self.page())
        with self.assertRaisesRegex(Blocked, 'already issued'), other.transaction():
            reconciliation.claim(other, stale, row, self.workflow.snapshot(self.source_id), self.schema())

    def test_title_roundtrip_keeps_native_identity_and_repeats_zero(self):
        self.activate();identity=self.target['id'];self.target['name']='phone title'
        plan=self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual('notion_update',plan['operation']['kind'])
        self.assertEqual({'Task name':'phone title'},plan['operation']['desired']['properties'])
        final=self.consume(plan)
        self.assertEqual('SYNCED',final['state']);self.assertEqual(identity,self.target['id'])
        self.assertEqual('SYNCED',self.workflow.plan(self.page(),schema=self.schema())['state'])

    def test_independent_task_can_enroll_and_sync_during_issued_notion_writeback(self):
        from sync_entry import sync

        old_url = self.properties['url']
        self.activate()
        self.target['name'] = 'phone title'
        operation = sync(self.workflow, self.page(), self.schema())['operation']['id']
        self.assertEqual('NOTION_WRITE_REQUIRED', sync(self.workflow, self.page(), self.schema())['state'])
        pending = self.b.operation(operation)
        self.properties.update(url='https://app.notion.com/p/' + uuid.uuid4().hex,
                               **{'Task name': 'independent task'})
        self.target, self.visible_url = None, ''
        allow_path = self.root / 'allowlist.json'
        allow_path.write_text(encoded({'account_id': 'a', 'list_ids': ['l'],
                                       'managed_sources': {'l': [old_url]}}))
        authorize = self.b.authorize_enrolled
        with patch.object(self.b, 'authorize_enrolled', side_effect=lambda q: authorize(q, allow_path)):
            self.assertEqual('ENROLLED', self.workflow.enroll(self.page(), new_task=True)['state'])
        self.assertEqual([old_url, self.properties['url']], json.loads(allow_path.read_text())['managed_sources']['l'])
        self.assertEqual('SYNCED', self.finish()['state'])
        self.assertEqual('independent task', self.target['name'])
        self.assertEqual(pending, self.b.operation(operation))

    def test_new_url_then_tags_and_png_never_becomes_an_inbound_change(self):
        import hashlib
        import media
        self.c['sync_mode']='limited'
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        self.properties.update(Tags=['教师端'], **{'date:Due:start':'2099-10-30T18:30:00+08:00','date:Due:is_datetime':1})
        self.content='## 任务资料\n<image source="notion-file-block://new/png" />'
        image=self.root/'new.png';image.write_bytes(b'\x89PNG\r\n\x1a\nnew')
        key=source_row(self.page(),self.c['source_ds'])['_task_details']['image_refs'][0]
        media.assets(self.b,{'page':self.page(),'assets':[{'source_key':key,'path':str(image)}]})
        core=self.workflow.plan(self.page(),schema=self.schema())['operation']['id']
        self.workflow.apply(self.page(),core,schema=self.schema())
        url=self.workflow.settle(self.page(),core,schema=self.schema())['operation']
        self.assertEqual({'url':self.properties['url'],'tags':[],'images':[]},url['desired'])
        self.assertEqual('READBACK_REQUIRED',self.workflow.apply(self.page(),url['id'],schema=self.schema())['state'])
        self.assertEqual((1,0,0),tuple(self.media_writes[-1][k] for k in ('write_url','write_tags','write_images')))
        after_url=self.workflow.settle(self.page(),url['id'],schema=self.schema())
        self.assertEqual('PLANNED',after_url['state'])
        self.assertEqual(0,self.b.db.execute('SELECT count(*) FROM media_pairs').fetchone()[0])
        self.assertEqual(0,self.b.db.execute('SELECT count(*) FROM sync_common').fetchone()[0])
        self.assertEqual([],self.tags);self.assertEqual([],self.images)
        fields=after_url['operation'];self.assertEqual('native_media',fields['kind'])
        self.assertEqual('READBACK_REQUIRED',self.workflow.apply(self.page(),fields['id'],schema=self.schema())['state'])
        self.assertEqual((0,1,1),tuple(self.media_writes[-1][k] for k in ('write_url','write_tags','write_images')))
        final=self.workflow.settle(self.page(),fields['id'],schema=self.schema())
        self.assertEqual('SYNCED',final['state']);self.assertEqual(0,final['repeat_operations'])
        self.assertEqual([hashlib.sha512(image.read_bytes()).hexdigest()],self.images)
        common=json.loads(self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual(['教师端'],common['source']['tags']);self.assertEqual(['教师端'],common['target']['tags'])
        self.assertEqual([],self.b.status()['pending'])
        self.assertEqual('SYNCED',self.workflow.plan(self.page(),schema=self.schema())['state'])

    def url_first_ready(self):
        self.c['sync_mode']='limited'
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        self.properties['Tags']=['教师端']
        core=self.workflow.plan(self.page(),schema=self.schema())['operation']['id']
        self.workflow.apply(self.page(),core,schema=self.schema())
        return self.workflow.settle(self.page(),core,schema=self.schema())['operation']['id']

    def test_verified_url_phase_blocks_intermediate_url_and_media_drift(self):
        op=self.url_first_ready();self.workflow.apply(self.page(),op,schema=self.schema())
        pending=self.workflow.settle(self.page(),op,schema=self.schema())['operation']['id']
        self.b.cancel(pending)
        for url,names,images in [('',[],[]),(self.properties['url'],['学生端'],[]),
                                  (self.properties['url'],[],['a'*128])]:
            with self.subTest(url=url,names=names,images=images):
                self.visible_url,self.tags,self.images=url,names,images
                with self.assertRaisesRegex(Blocked,'after verified URL'):
                    self.workflow.plan(self.page(),schema=self.schema())
                self.assertEqual([],self.b.status()['pending'])
        self.assertEqual('verified',self.b.operation(op)['state'])
        self.assertEqual(1,len(self.media_writes))

    def test_unknown_url_phase_cannot_plan_or_send_the_media_phase(self):
        from unittest.mock import patch
        op=self.url_first_ready()
        with patch('shortcuts_io.run',side_effect=RuntimeError('URL wait')):
            with self.assertRaises(Blocked):self.workflow.apply(self.page(),op,schema=self.schema())
        with self.assertRaises(Blocked):self.workflow.plan(self.page(),schema=self.schema())
        with self.assertRaises(Blocked):self.workflow.apply(self.page(),op,schema=self.schema())
        self.assertEqual('unknown',self.b.operation(op)['state'])
        self.assertEqual(0,self.b.db.execute('SELECT count(*) FROM media_pairs').fetchone()[0])

    def test_failed_second_phase_never_replays_the_verified_url(self):
        from unittest.mock import patch
        op=self.url_first_ready();self.workflow.apply(self.page(),op,schema=self.schema())
        media_op=self.workflow.settle(self.page(),op,schema=self.schema())['operation']['id']
        with patch('shortcuts_io.run',side_effect=RuntimeError('media wait')):
            with self.assertRaises(Blocked):self.workflow.apply(self.page(),media_op,schema=self.schema())
        with self.assertRaises(Blocked):self.workflow.apply(self.page(),op,schema=self.schema())
        with self.assertRaises(Blocked):self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual('verified',self.b.operation(op)['state'])
        self.assertEqual('unknown',self.b.operation(media_op)['state'])
        self.assertEqual(self.properties['url'],self.visible_url)
        self.assertEqual(1,len(self.media_writes))

    def test_url_first_still_validates_the_unwritten_image_original(self):
        import media
        self.c['sync_mode']='limited'
        self.c['isolation_test']=True
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        self.content='## 任务资料\n<image source="notion-file-block://new/original" />'
        image=self.root/'original.png';image.write_bytes(b'\x89PNG\r\n\x1a\noriginal')
        key=source_row(self.page(),self.c['source_ds'])['_task_details']['image_refs'][0]
        asset=media.assets(self.b,{'page':self.page(),'assets':[{'source_key':key,'path':str(image)}]})['assets'][0]
        core=self.workflow.plan(self.page(),schema=self.schema())['operation']['id']
        self.workflow.apply(self.page(),core,schema=self.schema())
        op=self.workflow.settle(self.page(),core,schema=self.schema())['operation']['id']
        from pathlib import Path
        Path(asset['path']).write_bytes(b'changed')
        with self.assertRaises(Blocked):self.workflow.apply(self.page(),op,schema=self.schema())
        self.assertEqual('prepared',self.b.operation(op)['state'])
        self.assertEqual(0,self.b.operation(op)['dispatched'])
        self.assertEqual([],self.media_writes)

    def test_tags_roundtrip_checks_existing_schema_options(self):
        self.activate();self.tags=['教师端']
        plan=self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual({'Tags':['教师端']},plan['operation']['desired']['properties'])
        self.assertEqual('SYNCED',self.finish(self.consume(plan))['state'])
        self.tags=['未知标签']
        with self.assertRaisesRegex(Blocked,'existing Notion'): self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual([],self.b.status()['pending'])

    def test_schema_is_required_before_inbound_intent(self):
        self.activate();self.target['name']='phone'
        with self.assertRaisesRegex(Blocked,'Schema'): self.workflow.plan(self.page())
        self.assertEqual([],self.b.status()['pending'])

    def test_source_and_target_same_group_conflict_has_no_write(self):
        self.activate();self.target['name']='phone';self.properties['Task name']='notion'
        with self.assertRaisesRegex(Blocked,'same field group'): self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual([],self.b.status()['pending'])

    def test_disjoint_changes_survive_core_noop_and_media_crash_window(self):
        self.activate();self.target['name']='phone';self.properties['Tags']=['教师端']
        after=self.consume(self.workflow.plan(self.page(),schema=self.schema()))
        self.assertEqual('native_media',after['operation']['kind'])
        common=json.loads(self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual([],common['source']['tags']);self.assertEqual([],common['target']['tags'])
        self.finish(after)
        common=json.loads(self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual(['教师端'],common['source']['tags'])
        self.assertEqual('phone',self.properties['Task name'])

    def test_initial_baseline_survives_notion_only_change_and_core_noop_crash(self):
        self.activate();self.b.db.execute('DELETE FROM sync_common')
        self.properties['Tags']=['教师端']
        from unittest.mock import patch
        with patch('media.plan',side_effect=RuntimeError('crash after core no-op')):
            with self.assertRaisesRegex(RuntimeError,'core no-op'):self.workflow.plan(self.page(),schema=self.schema())
        common=json.loads(self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual([],common['source']['tags'])
        self.tags=['学生端']
        with self.assertRaisesRegex(Blocked,'same field group'):self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual([],self.b.status()['pending'])

    def test_lost_connector_response_settles_without_reissuing(self):
        self.activate();self.target['priority']=1
        plan=self.workflow.plan(self.page(),schema=self.schema());op=plan['operation']['id']
        first=self.workflow.apply(self.page(),op,schema=self.schema())
        self.assertEqual({'Priority':'High'},first['connector_request']['properties'])
        with self.assertRaises(Blocked): self.workflow.apply(self.page(),op,schema=self.schema())
        with self.assertRaises(Blocked): self.workflow.settle(self.page(),op,schema=self.schema())
        self.properties['Priority']='High'
        self.assertEqual('SYNCED',self.workflow.settle(self.page(),op,schema=self.schema())['state'])

    def test_unrelated_source_change_after_handoff_keeps_unknown(self):
        self.activate();self.target['name']='phone'
        op=self.workflow.plan(self.page(),schema=self.schema())['operation']['id']
        self.workflow.apply(self.page(),op,schema=self.schema())
        self.properties.update({'Task name':'phone','Outcome':'new content'})
        with self.assertRaises(Blocked): self.workflow.settle(self.page(),op,schema=self.schema())
        self.assertEqual('sent',self.b.operation(op)['state'])

    def test_date_type_timezone_and_clear_roundtrip(self):
        self.activate()
        self.target.update(due_date='2099-05-01T01:00:00+00:00',allday_due_date='2099-04-30T16:00:00+00:00',due_has_time=True,
            due_components={'year':2099,'month':5,'day':1,'hour':9,'minute':0,'second':0,'timezone':'Asia/Shanghai'})
        plan=self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual('2099-05-01T09:00:00+08:00',plan['operation']['desired']['properties']['date:Due:start'])
        self.assertEqual('SYNCED',self.finish(self.consume(plan))['state'])
        self.target.update(due_date=None,allday_due_date=None,due_has_time=False,due_components=None)
        final=self.finish(self.consume(self.workflow.plan(self.page(),schema=self.schema())))
        self.assertEqual('SYNCED',final['state']);self.assertEqual('',self.properties['date:Due:start'])

    def test_start_date_metadata_upgrade_keeps_other_inbound_changes(self):
        for field,value in (('name','phone'),('completed',True),('priority',1)):
            with self.subTest(field=field):
                self.tearDown();self.setUp();self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0});self.activate()
                self.target['start_date']=self.target.get('due_date')
                self.target[field]=value
                plan=self.workflow.plan(self.page(),schema=self.schema())
                self.assertEqual('notion_update',plan['operation']['kind'])
                self.assertNotIn('date:Due:start',plan['operation']['desired']['properties'])
                self.assertEqual('SYNCED',self.finish(self.consume(plan))['state'])
                self.assertEqual('SYNCED',self.workflow.plan(self.page(),schema=self.schema())['state'])

    def test_start_date_follows_due_or_clear_but_is_not_independent_inbound(self):
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0});self.activate()
        self.target['start_date']=self.target.get('due_date')
        self.assertEqual('SYNCED',self.workflow.plan(self.page(),schema=self.schema())['state'])
        self.target.update(due_date=None,allday_due_date=None,due_has_time=False,due_components=None,start_date=None)
        plan=self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual('',plan['operation']['desired']['properties']['date:Due:start'])
        self.assertEqual('SYNCED',self.finish(self.consume(plan))['state'])
        self.target['start_date']='2099-05-01T00:00:00Z'
        with self.assertRaisesRegex(Blocked,'start'):self.workflow.plan(self.page(),schema=self.schema())

    def phone_clear_with_stale_start(self):
        self.properties.update({'date:Due:start':'2099-12-31T10:00:00+08:00','date:Due:is_datetime':1})
        self.activate()
        self.target['start_date']=self.target['due_date']
        self.assertEqual('SYNCED',self.workflow.plan(self.page(),schema=self.schema())['state'])
        self.target.update(due_date='2026-10-29T10:30:00+00:00',allday_due_date='2026-10-28T16:00:00+00:00',
            due_has_time=True,due_components={'year':2026,'month':10,'day':29,'hour':18,'minute':30,'second':0,'timezone':'Asia/Shanghai'},
            alarms=[{'absolute':'2026-10-29T10:30:00+00:00','relative':0}],remind_me_date='2026-10-29T10:30:00+00:00')
        self.assertEqual('SYNCED',self.finish(self.consume(self.workflow.plan(self.page(),schema=self.schema())))['state'])
        self.target.update(due_date=None,allday_due_date=None,due_has_time=False,due_components=None,
            start_date='2099-12-30T18:00:00+00:00',alarms=[],remind_me_date=None)

    def test_phone_date_clear_requires_owned_native_start_cleanup(self):
        self.phone_clear_with_stale_start()
        try:plan=self.workflow.plan(self.page(),schema=self.schema())
        except Blocked as error:self.fail('explicit phone Due clear must plan owned cleanup: '+str(error))
        self.assertTrue(plan['operation']['desired']['start_cleanup_required'])
        self.assertEqual({'date:Due:start':'','date:Due:is_datetime':0},plan['operation']['desired']['properties'])
        after=self.consume(plan)
        self.assertEqual('target_update',after['operation']['kind'])
        self.assertEqual('2099-12-30T18:00:00+00:00',self.target['start_date'])
        self.assertEqual('Not Started',self.properties['Status'])
        self.assertEqual('SYNCED',self.finish(after)['state'])
        self.assertIsNone(self.target['start_date'])
        self.assertEqual('SYNCED',self.workflow.plan(self.page(),schema=self.schema())['state'])

    def test_phone_date_clear_residue_does_not_admit_remaining_triggers(self):
        self.phone_clear_with_stale_start()
        self.target['alarms']=[{'absolute':None,'relative':-60}]
        with self.assertRaisesRegex(Blocked,'start'):
            self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual([],self.b.status()['pending'])

    def test_phone_date_clear_residue_does_not_overwrite_notion_schedule(self):
        self.phone_clear_with_stale_start()
        self.properties['date:Due:start']='2099-12-30T10:00:00+08:00'
        with self.assertRaises(Blocked):self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual([],self.b.status()['pending'])

    def test_date_cleanup_readback_rejects_remaining_due_components(self):
        self.phone_clear_with_stale_start()
        cleanup=self.consume(self.workflow.plan(self.page(),schema=self.schema()))
        operation=cleanup['operation']['id']
        self.workflow.apply(self.page(),operation)
        self.target['due_components']={'year':2099,'month':12,'day':31}
        with self.assertRaisesRegex(Blocked,'components'):
            self.workflow.settle(self.page(),operation)
        self.assertEqual('sent',self.b.operation(operation)['state'])
        self.assertEqual('',self.properties['date:Due:start'])

    def test_phone_date_clear_does_not_report_synced_when_cleanup_fails(self):
        self.phone_clear_with_stale_start()
        cleanup=self.consume(self.workflow.plan(self.page(),schema=self.schema()))
        operation=cleanup['operation']['id']
        def fail_update(request):
            if request['action']=='update':raise RuntimeError('native cleanup failed')
            return self.native(request)
        from unittest.mock import patch
        with patch('bridge.native',side_effect=fail_update):
            with self.assertRaisesRegex(RuntimeError,'cleanup failed'):
                self.workflow.apply(self.page(),operation)
        self.assertEqual('',self.properties['date:Due:start'])
        self.assertEqual('2099-12-30T18:00:00+00:00',self.target['start_date'])
        self.assertEqual('unknown',self.b.operation(operation)['state'])
        self.assertEqual(1,self.b.operation(operation)['dispatched'])

    def test_phone_clear_residue_cannot_absorb_completion_changes(self):
        self.phone_clear_with_stale_start();self.target['completed']=True
        with self.assertRaisesRegex(Blocked,'start'):
            self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual([],self.b.status()['pending'])

    def test_start_observation_upgrade_preserves_tag_conflict(self):
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0});self.activate()
        self.target['start_date']=self.target['due_date']
        self.tags=['教师端'];self.properties['Tags']=['学生端']
        with self.assertRaisesRegex(Blocked,'same field group'):self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual([],self.b.status()['pending'])

    def test_known_start_can_follow_a_native_due_edit(self):
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0});self.activate()
        self.target['start_date']=self.target['due_date']
        self.assertEqual('SYNCED',self.workflow.plan(self.page(),schema=self.schema())['state'])
        self.target.update(due_date='2099-05-01T16:00:00+00:00',allday_due_date='2099-05-01T16:00:00+00:00',
            start_date='2099-05-01T16:00:00+00:00',
            due_components={'year':2099,'month':5,'day':2,'timezone':'Asia/Shanghai'})
        plan=self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual('2099-05-02',plan['operation']['desired']['properties']['date:Due:start'])

    def test_start_metadata_upgrade_does_not_ack_notion_schedule(self):
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0});self.activate()
        import reconciliation
        before=json.loads(self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.target['start_date']=self.target.get('due_date')
        self.properties['date:Due:start']='2099-06-01'
        row,_=self.workflow._source(self.page())
        snap=self.workflow.snapshot(self.source_id)
        self.assertIsNone(reconciliation.plan(self.workflow,row,snap,self.schema()))
        after=json.loads(self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual(before['source'],after['source'])
        self.assertEqual(before['target']['date']['due'],after['target']['date']['due'])
        self.assertEqual([],self.b.status()['pending'])

    def test_start_metadata_with_inbound_tags_finishes_and_repeats_zero(self):
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0});self.activate()
        self.target['start_date']=self.target['due_date'];self.tags=['教师端']
        plan=self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual({'Tags':['教师端']},plan['operation']['desired']['properties'])
        self.assertEqual('SYNCED',self.finish(self.consume(plan))['state'])
        self.assertEqual('SYNCED',self.workflow.plan(self.page(),schema=self.schema())['state'])

    def test_start_upgrade_survives_core_noop_interruption_without_source_ack(self):
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0});self.activate()
        original=json.loads(self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.target['start_date']=self.target['due_date'];self.properties['Tags']=['教师端']
        from unittest.mock import patch
        with patch('media.plan',side_effect=RuntimeError('core-noop interrupted')):
            with self.assertRaisesRegex(RuntimeError,'interrupted'):self.workflow.plan(self.page(),schema=self.schema())
        common=json.loads(self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual(original['source'],common['source'])
        self.assertEqual(self.target['start_date'],common['target']['date']['start'])
        self.target['name']='phone title'
        plan=self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual({'Task name':'phone title'},plan['operation']['desired']['properties'])
        self.assertEqual('SYNCED',self.finish(self.consume(plan))['state'])

    def test_outbound_core_ack_keeps_media_pending_and_repeats_zero(self):
        self.activate()
        self.properties.update({'date:Due:start':'2099-05-02','date:Due:is_datetime':0,'Tags':['教师端']})
        plan=self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual('target_update',plan['operation']['kind'])
        op=plan['operation']['id'];self.workflow.apply(self.page(),op,schema=self.schema())
        result=self.workflow.settle(self.page(),op,schema=self.schema())
        self.assertEqual('native_media',result['operation']['kind'])
        common=json.loads(self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual('2099-05-02',common['source']['date']['start'])
        self.assertEqual([],common['source']['tags']);self.assertEqual([],common['target']['tags'])
        self.assertEqual('SYNCED',self.finish(result)['state'])

    def test_verified_core_effect_can_ack_without_reissuing_after_interruption(self):
        self.activate();self.properties.update({'date:Due:start':'2099-05-02','date:Due:is_datetime':0})
        plan=self.workflow.plan(self.page(),schema=self.schema());op=plan['operation']['id']
        self.workflow.apply(self.page(),op,schema=self.schema())
        from unittest.mock import patch
        with patch('reconciliation.acknowledge_core'):
            first=self.workflow.settle(self.page(),op,schema=self.schema())
        self.assertEqual('verified',self.b.operation(op)['state'])
        dispatches=len(self.native_calls)
        self.assertEqual('SYNCED',self.workflow.settle(self.page(),op,schema=self.schema())['state'])
        self.assertTrue(all(c['action']=='snapshot' for c in self.native_calls[dispatches:]))
        self.assertEqual([],self.b.status()['pending'])

    def test_core_date_ack_does_not_admit_unexecuted_native_policy(self):
        self.activate();self.properties.update({'date:Due:start':'2099-05-02','date:Due:is_datetime':0})
        self.content='## 提醒事项功能\n{"version":1,"recurrence":{"frequency":"daily","interval":1}}'
        plan=self.workflow.plan(self.page(),schema=self.schema());op=plan['operation']['id']
        self.workflow.apply(self.page(),op,schema=self.schema())
        result=self.workflow.settle(self.page(),op,schema=self.schema())
        self.assertEqual('NATIVE_OBSERVATION_REQUIRED',result['state'])
        common=json.loads(self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual({},common['source']['date']['policy'])
        self.assertEqual('2099-05-02',common['source']['date']['start'])

    def test_missing_core_ack_with_fresh_source_drift_cannot_reverse_archive_due(self):
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0});self.activate()
        self.properties['Status']='Archived'
        plan=self.workflow.plan(self.page(),schema=self.schema());op=plan['operation']['id']
        self.workflow.apply(self.page(),op,schema=self.schema())
        from unittest.mock import patch
        with patch('reconciliation.acknowledge_core'):
            first=self.workflow.settle(self.page(),op,schema=self.schema())
        self.assertEqual('BLOCKED',first['state']);self.assertEqual([],self.b.status()['pending'])
        self.properties['Tags']=['教师端']
        again=self.workflow.settle(self.page(),op,schema=self.schema())
        self.assertEqual('BLOCKED',again['state']);self.assertIn('source changed',again['reason'])
        self.assertEqual('verified',again['settled_operation']['state'])
        self.assertEqual('settle',again['next']['then']);self.assertEqual(op,again['next']['operation_id'])
        # An independent direct plan must also preserve the verified effect.
        direct=self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual('BLOCKED',direct['state'])
        self.assertEqual('settle',direct['next']['then']);self.assertEqual(op,direct['next']['operation_id'])
        self.assertEqual('2099-05-01',self.properties['date:Due:start'])
        self.assertEqual([],self.b.status()['pending'])

    def test_old_core_ack_marker_cannot_rewind_new_source_schedule(self):
        self.activate();self.properties.update({'date:Due:start':'2099-05-02','date:Due:is_datetime':0})
        plan=self.workflow.plan(self.page(),schema=self.schema());op=plan['operation']['id']
        self.workflow.apply(self.page(),op,schema=self.schema())
        self.assertEqual('SYNCED',self.workflow.settle(self.page(),op,schema=self.schema())['state'])
        self.properties['date:Due:start']='2099-06-01'
        again=self.workflow.settle(self.page(),op,schema=self.schema())
        self.assertEqual('target_update',again['operation']['kind'])
        common=json.loads(self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual('2099-05-02',common['source']['date']['start'])

    def test_legacy_aligned_core_does_not_block_later_status_noop(self):
        self.activate()
        row=self.b.db.execute("SELECT id,receipt FROM operations WHERE kind='create'").fetchone()
        receipt=json.loads(row['receipt']);receipt.pop('core_acknowledgement',None)
        self.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),row['id']))
        self.properties['Status']='In Progress'
        self.assertEqual('SYNCED',self.workflow.plan(self.page(),schema=self.schema())['state'])
        self.assertEqual('SYNCED',self.workflow.plan(self.page(),schema=self.schema())['state'])

    def test_legacy_verified_completion_uses_its_done_readback(self):
        self.finish();self.target['completed']=True
        plan=test_workflow.legacy_completion_plan(self);self.assertEqual('notion_complete',plan['operation']['kind'])
        op=plan['operation']['id'];self.workflow.apply(self.page(),op)
        self.properties['Status']='Done'
        self.assertEqual('SYNCED',self.workflow.settle(self.page(),op)['state'])
        receipt=json.loads(self.b.operation(op)['receipt']);receipt.pop('core_acknowledgement',None)
        self.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),op))
        import reconciliation
        self.assertIsNone(reconciliation.unacknowledged_core(self.b,self.source_id))
        self.assertEqual('SYNCED',self.workflow.plan(self.page())['state'])

    def test_unknown_start_cannot_be_learnt_during_due_change(self):
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0});self.activate()
        old_due=self.target['due_date']
        self.target.update(due_date='2099-05-01T16:00:00+00:00',allday_due_date='2099-05-01T16:00:00+00:00',
            start_date=old_due,due_components={'year':2099,'month':5,'day':2,'timezone':'Asia/Shanghai'})
        with self.assertRaisesRegex(Blocked,'unknown previous start'):self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual([],self.b.status()['pending'])

    def test_explicit_null_start_is_not_an_unknown_metadata_field(self):
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0});self.activate()
        saved=json.loads(self.b.db.execute('SELECT target FROM pairs').fetchone()[0]);saved['start_date']=None
        self.b.db.execute('UPDATE pairs SET target=?',(encoded(saved),))
        self.target['start_date']=self.target.get('due_date') or '2099-01-01T00:00:00Z'
        with self.assertRaisesRegex(Blocked,'start'):self.workflow.plan(self.page(),schema=self.schema())

    def test_floating_or_range_date_edit_is_not_guessed(self):
        self.activate();self.target.update(due_date='2099-05-01T01:00:00Z',due_has_time=True,
            due_components={'year':2099,'month':5,'day':1,'hour':9,'minute':0,'timezone':None})
        with self.assertRaisesRegex(Blocked,'zone'): self.workflow.plan(self.page(),schema=self.schema())

    def test_ordinary_completion_requires_independent_topology(self):
        self.activate();self.target['completed']=True
        plan=self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual({'Status':'Done'},plan['operation']['desired']['properties'])
        self.assertEqual('SYNCED',self.consume(plan)['state'])

    def test_parent_and_repeat_completion_never_write_done(self):
        self.activate();self.target.update(completed=True,recurrence=[{'frequency':0,'interval':1}])
        with self.assertRaisesRegex(Blocked,'series'): self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual([],self.b.status()['pending'])

    def test_previous_profile_cannot_bypass_ordinary_completion_guard(self):
        self.finish();self.target.update(completed=True,recurrence=[{'frequency':0,'interval':1}])
        self.assertEqual('notion_only',self.b.config()['sync_mode'])
        with self.assertRaisesRegex(Blocked,'series'): self.workflow.plan(self.page())
        self.assertEqual([],self.b.status()['pending'])

    def test_unapproved_body_or_image_change_blocks_allowed_fields(self):
        self.activate();self.target.update(name='phone',body='personal note')
        with self.assertRaisesRegex(Blocked,'protected'): self.workflow.plan(self.page(),schema=self.schema())

    def test_title_writeback_never_adopts_unrelated_raw_fields(self):
        self.activate();self.target['name']='phone'
        for key,value in (('location','private address'),('external_id','replacement'),('unknown_native_field',True)):
            with self.subTest(key=key):
                self.target[key]=value
                with self.assertRaisesRegex(Blocked,'protected'): self.workflow.plan(self.page(),schema=self.schema())
                del self.target[key]
        self.assertEqual([],self.b.status()['pending'])

    def test_apple_reopen_is_not_interpreted_as_completion(self):
        self.properties['Status']='Done'
        # An unpaired historical Done is intentionally skipped rather than imported.
        self.assertEqual('SKIPPED',self.workflow.plan(self.page())['state'])

    def test_trashed_notion_source_is_not_an_active_task(self):
        page=self.page();page['text']='<page url="'+self.properties['url']+'" deleted>\n'+page['text']
        with self.assertRaisesRegex(Blocked,'deleted'): self.workflow.plan(page)
        self.assertEqual([],self.native_calls)

    def test_empty_relations_require_complete_embedded_same_source_schema(self):
        c={**self.c,'parent_property':'Parent Task','children_property':'Subtasks'}
        self.b.db.execute('UPDATE config SET value=?',(encoded(c),))
        page=self.page()
        with self.assertRaisesRegex(Blocked,'missing'):self.workflow._source(page)
        suffix='\n\n<parent-data-source-schema url="collection://'+c['source_ds']+'">\n<sqlite-table>\n'
        for field in ('Parent Task','Subtasks'):
            suffix+='"'+field+'" TEXT, -- JSON array of page URLs relating to {{collection://'+c['source_ds']+'}} data source\n'
        suffix+='</sqlite-table>\n</parent-data-source-schema>'
        page['text']+=suffix
        row,_=self.workflow._source(page)
        self.assertIsNone(row['_parent_task']);self.assertEqual([],row['_child_tasks'])
        page['text']=page['text'].replace('"Subtasks" TEXT','"Subtasks" INTEGER')
        with self.assertRaisesRegex(Blocked,'missing'):self.workflow._source(page)
        self.content=suffix
        with self.assertRaisesRegex(Blocked,'missing'):self.workflow._source(self.page())

    def test_current_connector_self_relation_declaration(self):
        self.c.update(parent_property='Parent Task',children_property='Subtasks')
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        page=self.page();ds=self.c['source_ds'];ref='collection://'+ds
        lines=[f'    "{field}" TEXT, -- JSON array of page URLs relating to {ref} data source, you must "fetch" {ref} to query this column'
               for field in ('Parent Task','Subtasks')]
        page['text']+=f'\n\n<parent-data-source-schema url="{ref}">\n<sqlite-table>\n'+'\n'.join(lines)+'\n</sqlite-table>\n</parent-data-source-schema>'
        row,_=self.workflow._source(page)
        self.assertIsNone(row['_parent_task']);self.assertEqual([],row['_child_tasks'])
        for wrong in (lines[1].replace(ref,'collection://different-source',1),
                      lines[1].replace(f'"fetch" {ref}','"fetch" collection://different-source')):
            with self.subTest(wrong=wrong):
                bad={**page,'text':page['text'].replace(lines[1],wrong)}
                with self.assertRaisesRegex(Blocked,'missing'):self.workflow._source(bad)

    def test_hierarchy_normalization_is_shared_by_core_and_media(self):
        self.c.update(parent_property='Parent Task',children_property='Subtasks')
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        page=self.page();ds=self.c['source_ds']
        page['text']+='\n\n<parent-data-source-schema url="collection://'+ds+'">\n<sqlite-table>\n'
        for field in ('Parent Task','Subtasks'):
            page['text']+='"'+field+'" TEXT, -- JSON array of page URLs relating to {{collection://'+ds+'}} data source\n'
        page['text']+='</sqlite-table>\n</parent-data-source-schema>'
        self.page=lambda:copy.deepcopy(page)
        self.assertEqual('SYNCED',self.finish()['state'])
        self.assertEqual('SYNCED',self.workflow.plan(self.page())['state'])


class TerminalClosingTests(unittest.TestCase):
    """A Notion-owned close suppresses schedule/completion inbound only."""
    setUp=LimitedSyncTests.setUp
    tearDown=LimitedSyncTests.tearDown
    page=LimitedSyncTests.page
    native=LimitedSyncTests.native
    read_media=LimitedSyncTests.read_media
    write_media=LimitedSyncTests.write_media
    finish=LimitedSyncTests.finish
    activate=LimitedSyncTests.activate
    schema=LimitedSyncTests.schema
    consume=LimitedSyncTests.consume

    def evidence(self,properties,op=None):
        import hashlib
        value={'provider':'cua','app':'com.apple.reminders','operation_id':op,'source_id':self.source_id,
            'target_id':self.target['id'],'target_url':self.target['url'],
            'observed_at':datetime.now(timezone.utc).isoformat(),'properties':properties,'ax':'URL '+self.target['url']}
        path=self.root/('closing-'+str(len(list(self.root.glob('closing*'))))+'.json')
        raw=encoded(value).encode();path.write_bytes(raw)
        return {**value,'evidence_path':str(path),'sha256':hashlib.sha256(raw).hexdigest()}

    def closing_series(self,conflicting_title=False):
        import reconciliation
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0})
        self.activate();self.identity=self.target['id'];self.original_due=self.target['due_date']
        self.rule={'frequency':'daily','interval':1}
        self.content='## 提醒事项功能\n'+encoded({'version':1,'recurrence':self.rule})
        source,_=self.workflow._source(self.page())
        self.target['recurrence']=[{'frequency':0,'interval':1}]
        self.b.db.execute('UPDATE pairs SET source=?,target=? WHERE source_id=?',
            (encoded(source),encoded(self.target),self.source_id))
        self.b.db.execute('INSERT OR REPLACE INTO native_pairs VALUES(?,?,?)',
            (self.source_id,self.target['id'],encoded({'recurrence':self.rule})))
        reconciliation.remember(self.b,source,self.target,self.read_media(self.shortcut_id,self.target['id'],self.target))
        self.target.update(completed=True,completion_date=datetime.now(timezone.utc).isoformat(),name='phone title')
        self.properties['Status']='Done'
        if conflicting_title:self.properties['Task name']='Notion title'
        from sync_entry import sync
        first=sync(self.workflow,self.page(),schema=self.schema(),native_observation=self.evidence({'recurrence':self.rule}))
        self.assertEqual('native_feature',first['operation']['kind']);op=first['operation']['id']
        self.assertEqual('APPLE_UI_REQUIRED',sync(self.workflow,self.page(),schema=self.schema(),native_observation=self.evidence({'recurrence':self.rule}))['state'])
        self.target['recurrence']=[]
        return op

    def run_sync(self,result=None):
        from sync_entry import sync
        for _ in range(16):
            if result and result['state']=='SYNCED':return result
            if result and result['state']=='NOTION_WRITE_REQUIRED':
                self.assertEqual({'Task name':'phone title'},result['connector_request']['properties'])
                self.properties.update(result['connector_request']['properties'])
            result=sync(self.workflow,self.page(),schema=self.schema(),native_observation=self.evidence({'recurrence':None}))
            self.assertNotEqual('BLOCKED',result['state'],result)
        self.fail('terminal close did not converge')

    def test_terminal_series_keeps_phone_title_and_clears_notifications(self):
        from sync_entry import sync
        op=self.closing_series()
        result=sync(self.workflow,self.page(),schema=self.schema(),native_observation=self.evidence({'recurrence':None},op))
        self.assertEqual('PLANNED',result['state'],result)
        self.assertEqual({'Task name':'phone title'},result['operation']['desired']['properties'])
        self.assertEqual('SYNCED',self.run_sync(result)['state'])
        self.assertEqual('phone title',self.properties['Task name']);self.assertEqual('phone title',self.target['name'])
        self.assertEqual(self.identity,self.target['id']);self.assertEqual(self.original_due,self.target['due_date'])
        self.assertEqual('Done',self.properties['Status']);self.assertTrue(self.target['completed'])
        self.assertEqual([],self.target['alarms']);self.assertEqual([],self.target['recurrence'])

    def inject_before_terminal_native_plan(self,mutate):
        original=self.evidence
        injected=False
        def evidence(properties,op=None):
            nonlocal injected
            if not injected:
                mutate();injected=True
            return original(properties,op)
        self.evidence=evidence

    def test_native_repeat_cleanup_cannot_absorb_injected_due_drift(self):
        self.inject_before_terminal_native_plan(lambda:self.target.update(
            due_date='2099-05-02T16:00:00+00:00',allday_due_date='2099-05-02T16:00:00+00:00'))
        with self.assertRaisesRegex(Blocked,'date anchor'):
            self.closing_series()
        self.assertEqual([],self.b.status()['pending'])
        saved=json.loads(self.b.db.execute('SELECT target FROM pairs').fetchone()[0])
        self.assertEqual(self.original_due,saved['due_date'])
        self.assertEqual([{'frequency':0,'interval':1}],self.target['recurrence'])

    def test_native_repeat_cleanup_cannot_absorb_injected_alarm(self):
        def add_alarm():
            self.target['alarms'].append({'absolute':'2099-05-02T01:00:00+00:00','relative':0})
            self.target['remind_me_date']=None
        self.inject_before_terminal_native_plan(add_alarm)
        with self.assertRaisesRegex(Blocked,'new Apple notification'):
            self.closing_series()
        self.assertEqual([],self.b.status()['pending'])
        saved=json.loads(self.b.db.execute('SELECT target FROM pairs').fetchone()[0])
        self.assertEqual(1,len(saved['alarms']));self.assertEqual(2,len(self.target['alarms']))
        self.assertEqual([{'frequency':0,'interval':1}],self.target['recurrence'])

    def test_native_repeat_cleanup_cannot_absorb_unknown_start(self):
        self.inject_before_terminal_native_plan(lambda:self.target.update(start_date='2099-04-30T17:00:00+00:00'))
        with self.assertRaisesRegex(Blocked,'start'):
            self.closing_series()
        self.assertEqual([],self.b.status()['pending'])

    def test_native_repeat_cleanup_preserves_personal_body_before_ui(self):
        self.inject_before_terminal_native_plan(lambda:self.target.update(body='personal note'))
        with self.assertRaisesRegex(Blocked,'protected'):
            self.closing_series()
        self.assertEqual('personal note',self.target['body'])
        self.assertEqual([],self.b.status()['pending'])
        saved=json.loads(self.b.db.execute('SELECT target FROM pairs').fetchone()[0])
        self.assertNotEqual('personal note',saved['body'])
        self.assertEqual([{'frequency':0,'interval':1}],self.target['recurrence'])

    def test_native_cleanup_interruption_uses_common_completion_not_pair_source(self):
        import native_features
        op=self.closing_series()
        source,_=self.workflow._source(self.page())
        native_features.settle(self.b,self.b.operation(op),source,self.workflow.snapshot(self.source_id),self.evidence({'recurrence':None},op))
        # Simulate an earlier source refresh; the common completion group still
        # proves that business closure has not finished, unlike pairs.source.
        self.b.db.execute('UPDATE pairs SET source=? WHERE source_id=?',(encoded(source),self.source_id))
        common=json.loads(self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual('Not Started',common['source']['completion'])
        self.assertEqual('SYNCED',self.run_sync()['state'])
        self.assertEqual([],self.target['alarms']);self.assertEqual('phone title',self.properties['Task name'])

    def test_terminal_with_due_removed_and_phone_completion_keeps_title(self):
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0})
        self.activate();self.properties.update({'Status':'Done','date:Due:start':''})
        original_due = self.target['due_date']
        original_alarms = copy.deepcopy(self.target['alarms'])
        completed_at = '2099-04-30T10:00:00+00:00'
        self.target.update(completed=True, name='phone title', completion_date=completed_at)
        plan=self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual({'Task name':'phone title'},plan['operation']['desired']['properties'])
        self.assertEqual(['title'],plan['operation']['desired']['groups'])
        self.assertEqual('SYNCED',self.finish(self.consume(plan))['state'])
        self.assertEqual(original_alarms, self.target['alarms'])
        self.assertEqual(original_due, self.target['due_date'])
        self.assertEqual(completed_at, self.target['completion_date'])
        self.assertEqual('', self.properties['date:Due:start'])
        self.assertEqual('phone title', self.properties['Task name'])
        self.assertEqual(0, self.workflow.plan(self.page(), self.schema())['repeat_operations'])

    def test_explicit_completed_history_clear_cannot_clear_a_hidden_start(self):
        from sync_entry import sync

        self.properties.update({'date:Due:start': '2099-05-01', 'date:Due:is_datetime': 0})
        self.activate()
        self.properties.update({'Status': 'Done', 'date:Due:start': ''})
        self.target.update(completed=True, start_date=self.target['due_date'])
        probe = sync(self.workflow, self.page(), self.schema(),
                     completion_resolution={'action': 'inspect'})
        request = {'action': 'clear_apple_fields', 'fields': ['due'], **probe['resolution']}
        with self.assertRaisesRegex(Blocked, 'start'):
            sync(self.workflow, self.page(), self.schema(), completion_resolution=request)
        self.assertEqual([], self.b.status()['pending'])
        self.b.db.execute('INSERT INTO native_pairs VALUES(?,?,?)',
                          (self.source_id, self.target['id'], encoded({'early_minutes': 10})))
        with self.assertRaisesRegex(Blocked, 'registered native reminder features'):
            sync(self.workflow, self.page(), self.schema(), completion_resolution={'action': 'inspect'})
        self.assertEqual([], self.b.status()['pending'])

    def test_completed_date_conflict_preserves_unexplained_apple_alarm_change(self):
        self.properties.update({'date:Due:start': '2099-05-01', 'date:Due:is_datetime': 0})
        self.activate()
        self.properties.update({'Status': 'Done', 'date:Due:start': ''})
        self.target.update(completed=True, alarms=[], remind_me_date=None)
        with self.assertRaisesRegex(Blocked, 'completed_date_conflict'):
            self.workflow.plan(self.page(), self.schema())
        self.assertEqual([], self.b.status()['pending'])
        self.assertEqual([], self.target['alarms'])

    def test_explicit_completed_history_alarm_clear_checks_scope_and_readback(self):
        from sync_entry import sync

        self.properties.update({'date:Due:start': '2099-05-01', 'date:Due:is_datetime': 0})
        self.activate()
        self.properties.update({'Status': 'Done', 'date:Due:start': ''})
        self.target.update(completed=True, completion_date='2099-04-30T10:00:00+00:00')
        due = self.target['due_date']
        probe = sync(self.workflow, self.page(), self.schema(),
                     completion_resolution={'action': 'inspect'})
        request = {'action': 'clear_apple_fields', 'fields': ['alarms'], **probe['resolution']}
        plan = sync(self.workflow, self.page(), self.schema(), completion_resolution=request)
        self.assertEqual('PLANNED', plan['state'])
        with self.assertRaisesRegex(Blocked, 'same historical'):
            sync(self.workflow, self.page(), self.schema())
        source, _ = self.workflow._source(self.page())
        snapshot = self.workflow.snapshot(self.source_id)
        operation = plan['operation']['id']
        with self.assertRaisesRegex(Blocked, 'same historical'):
            self.b.claim(operation, source, snapshot)
        snapshot['media'][self.target['id']]['parent_count'] = 1
        with self.assertRaisesRegex(Blocked, 'zero-parent'):
            self.b.claim(operation, source, snapshot, completion_resolution=request)
        self.assertEqual('prepared', self.b.operation(operation)['state'])
        applied = sync(self.workflow, self.page(), self.schema(), completion_resolution=request)
        self.assertEqual('READBACK_REQUIRED', applied['state'])
        self.assertEqual('COMPLETION_HISTORY_VERIFIED', sync(self.workflow, self.page(), self.schema())['state'])
        self.assertEqual([], self.target['alarms'])
        self.assertEqual(due, self.target['due_date'])
        self.assertEqual('2099-04-30T10:00:00+00:00', self.target['completion_date'])

    def test_completed_history_date_clear_protects_relative_alarm_anchor(self):
        from completion_history import clear_projection

        relative = {'relative': -3600}
        target = {'start_date': '2099-05-01T10:00:00+08:00', 'alarms': [relative]}
        with self.assertRaisesRegex(Blocked, 'relative alarm'):
            clear_projection(target, {}, ['due', 'start'], None)
        self.assertEqual([relative], target['alarms'])
        self.assertEqual('2099-05-01T10:00:00+08:00', target['start_date'])

    def test_post_native_cleanup_fresh_due_removal_does_not_reverse_completion(self):
        import native_features
        op=self.closing_series()
        source,_=self.workflow._source(self.page())
        native_features.settle(self.b,self.b.operation(op),source,self.workflow.snapshot(self.source_id),self.evidence({'recurrence':None},op))
        self.properties['date:Due:start']=''
        self.assertEqual('SYNCED',self.run_sync()['state'])
        self.assertEqual('',self.properties['date:Due:start']);self.assertEqual('Done',self.properties['Status'])
        self.assertEqual('phone title',self.properties['Task name']);self.assertEqual([],self.target['alarms'])

    def test_registered_notifications_keep_partial_terminal_cleanup_outbound(self):
        import reconciliation
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0})
        self.activate();self.properties['Status']='Done'
        historical_alarms=copy.deepcopy(self.target['alarms'])
        source,_=self.workflow._source(self.page())
        # A persisted status baseline can precede legacy notification cleanup.
        reconciliation.remember(self.b,source,self.target,self.read_media(self.shortcut_id,self.target['id'],self.target))
        self.target.update(completed=True,name='phone title')
        self.properties['date:Due:start']=''
        plan=self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual(['title'],plan['operation']['desired']['groups'])
        self.assertEqual('SYNCED',self.finish(self.consume(plan))['state'])
        self.assertEqual(historical_alarms,self.target['alarms'])

    def test_synced_done_still_accepts_phone_title(self):
        self.activate();self.properties['Status']='Done';self.finish()
        self.target['name']='phone title'
        plan=self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual({'Task name':'phone title'},plan['operation']['desired']['properties'])
        self.assertEqual('SYNCED',self.consume(plan)['state'])
        self.assertEqual('Done',self.properties['Status'])

    def test_terminal_close_keeps_two_sided_title_conflict(self):
        from sync_entry import sync
        op=self.closing_series(conflicting_title=True)
        result=sync(self.workflow,self.page(),schema=self.schema(),native_observation=self.evidence({'recurrence':None},op))
        self.assertEqual('BLOCKED',result['state']);self.assertIn('same field group: title',result['reason'])
        self.assertEqual('phone title',self.target['name']);self.assertEqual('Notion title',self.properties['Task name'])
        self.assertEqual([],self.b.status()['pending'])

    def test_synced_done_reopen_remains_blocked(self):
        self.activate();self.properties['Status']='Done';self.finish();self.target['completed']=False
        with self.assertRaisesRegex(Blocked,'reopening'):
            self.workflow.plan(self.page(),schema=self.schema())

    def test_terminal_title_writeback_cannot_absorb_unrelated_apple_due(self):
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0})
        self.activate();self.properties['Status']='Done'
        self.target.update(name='phone title',completed=True,due_date='2099-05-02T16:00:00+00:00',
            allday_due_date='2099-05-02T16:00:00+00:00')
        with self.assertRaises(Blocked):self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual([],self.b.status()['pending'])
        self.assertEqual('task',self.properties['Task name'])

    def test_terminal_close_does_not_accept_protected_body_change(self):
        self.activate();self.properties['Status']='Done';self.target.update(name='phone title',body='private note')
        with self.assertRaisesRegex(Blocked,'protected'):
            self.workflow.plan(self.page(),schema=self.schema())
        self.assertEqual([],self.b.status()['pending'])
