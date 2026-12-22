import copy
from datetime import datetime, timezone
import json
import unittest
import uuid
from unittest.mock import patch
from zoneinfo import ZoneInfo

from bridge import Blocked, encoded, normalized, projection
import test_workflow
import reminder_roles


class RoleTests(unittest.TestCase):
    page = test_workflow.WorkflowTests.page
    tearDown = test_workflow.WorkflowTests.tearDown

    def setUp(self):
        test_workflow.WorkflowTests.setUp(self)
        self.c['multi_reminder_mode'] = 'separate_roles'
        self.c.update(parent_property='Parent Task',children_property='Subtasks')
        self.properties.update({'Parent Task':[],'Subtasks':[]})
        self.b.db.execute('UPDATE config SET value=?', (encoded(self.c),))
        self.tasks, self.native_media = {}, {}
        self.properties.update({'date:Due:start': '2099-05-02T10:00:00+08:00', 'date:Due:is_datetime': 1})
        self.content = '## 提醒安排\n类型：自定义\n时区：Asia/Shanghai\n提醒1：提前 60 分钟\n提醒2：按截止时间'

    def native(self, q):
        self.native_calls.append(copy.deepcopy(q))
        if q['action'] == 'snapshot':
            return {**q, 'complete': True, 'tasks': copy.deepcopy(list(self.tasks.values()))}
        if q['action'] in ('create', 'create_preparation'):
            if q['action'] == 'create_preparation':
                self.assertEqual('reminder1', q['reminder_key'])
                self.assertEqual(self.target, q['expected_primary'])
                self.assertEqual(1, len(self.tasks))
            target = {'id': str(uuid.uuid4()), 'account_id': 'a', 'list_id': 'l', 'list_name': 'list',
                      'name': '', 'body': '', 'url': '', 'completed': False, 'completion_date': None,
                      'priority': 0, 'due_date': None, 'allday_due_date': None, 'due_has_time': False,
                      'remind_me_date': None, 'alarms': [], 'flagged': False, 'recurrence': []}
            self.tasks[target['id']] = target
            self.native_media[target['id']] = {'url': '', 'tags': [], 'images': []}
            if self.target is None:
                self.target = target
        else:
            target = self.tasks[q['id']]
            if target != q['expected']:
                raise Blocked('fake native drift')
        fields = q['desired']
        for k in ('name', 'body', 'url', 'completed', 'priority'):
            if k in fields:
                target[k] = fields[k]
        if 'due_date' in fields or 'allday_due_date' in fields:
            at = fields.get('due_date') or fields.get('allday_due_date')
            date = datetime.fromisoformat(at) if at else None
            target['due_date'] = date.astimezone(timezone.utc).isoformat() if date else None
            target['allday_due_date'] = date.astimezone(ZoneInfo('Asia/Shanghai')).replace(hour=0, minute=0, second=0).astimezone(timezone.utc).isoformat() if date else None
            target['due_has_time'] = bool(fields.get('due_date'))
            if not date:
                target['start_date']=None
                if 'due_components' in target:target['due_components']=None
        if 'remind_me_date' in fields:
            alarm = fields['remind_me_date']
            target['alarms'] = [{'absolute': alarm, 'relative': 0}] if alarm else []
            target['remind_me_date'] = alarm
        self.assertNotIn('reminder_dates', fields)
        target['modification_date'] = datetime.now(timezone.utc).isoformat()
        return copy.deepcopy(target)

    def read_media(self, shortcut_id, target_id, target):
        self.media_reads.append(target_id)
        self.assertEqual(self.tasks[target_id], {k:v for k,v in target.items() if not k.startswith('_')})
        return {'target_id': target_id,
                'parent_count': 0, 'parent_urls': [], 'child_count': 0, 'child_urls': [],
                **copy.deepcopy(self.native_media[target_id]),
                'complete': True, 'observed_at': datetime.now(timezone.utc).isoformat(), 'evidence': 'fake independent native read'}

    def write_media(self, shortcut_id, target_id, payload, **kwargs):
        self.media_writes.append(copy.deepcopy(payload))
        self.assertFalse(self.b.db.in_transaction)
        self.assertEqual(1, self.b.status()['pending'][0]['dispatched'])
        info = self.native_media[target_id]
        if payload['write_url']:
            self.assertEqual(info['url'], payload['expected_url'])
            info['url'] = payload['url']
        if payload['write_tags']:
            info['tags'] = payload['tags'][:]
        self.tasks[target_id]['modification_date'] = datetime.now(timezone.utc).isoformat()
        return {'complete': False}

    def finish(self, result=None):
        result = result or self.workflow.plan(self.page())
        for _ in range(16):
            if result['state'] == 'SYNCED':
                return result
            self.assertEqual('PLANNED', result['state'], result)
            op = result['operation']['id']
            next_result = self.workflow.apply(self.page(), op)
            if next_result['state']=='APPLE_UI_REQUIRED' and self.b.operation(op)['kind']=='reminder_role_structure':
                evidence=self.structure_ui(op)
                result=self.workflow.settle(self.page(),op,native_observation=evidence)
            else:
                self.assertEqual('READBACK_REQUIRED', next_result['state'])
                result = self.workflow.settle(self.page(), op)
        self.fail('role workflow did not converge')

    def structure_ui(self, operation_id):
        import role_structure
        from pathlib import Path
        op=self.b.operation(operation_id);nested=op['desired']['mode']=='nested';url=op['source']['url']
        main_id,prep_id=op['desired']['main_id'],op['desired']['preparation_id']
        self.native_media[main_id].update(parent_count=0,parent_urls=[],child_count=int(nested),child_urls=[url] if nested else [])
        self.native_media[prep_id].update(parent_count=int(nested),parent_urls=[url] if nested else [],child_count=0,child_urls=[])
        request={'operation_id':operation_id}
        for role,target_id in (('main',main_id),('preparation',prep_id)):
            task=self.tasks[target_id]
            path=Path(self.b.path).parent/(role+'.ax.txt')
            path.write_text('hierarchy subtask\n'+'\n'.join(str(task.get(k,'')) for k in ('name','list_name','url','body','due_date')))
            request[role+'_ax_path']=str(path)
        return role_structure.record_observation(self.workflow,request)['native_observation']

    def role(self):
        rs = reminder_roles.records(self.b, self.source_id)
        self.assertEqual(1, len(rs))
        return self.tasks[rs[0]['target_id']]

    def test_main_and_preparation_native_urls_use_direct_cli(self):
        import os
        transports=[]
        def external(*args,**kwargs):
            transports.append(kwargs.get('gui'))
            return self.write_media(*args,**kwargs)
        with patch.dict(os.environ,{'NOTION_APPLE_GUI_TRANSPORT':'1'}),patch('shortcuts_io.run',side_effect=external):
            result=self.finish()
        self.assertEqual('SYNCED',result['state'])
        self.assertEqual([False,False],transports)

    def test_preparation_rejects_executor_change_before_dispatch(self):
        result=self.workflow.plan(self.page())
        while result['operation']['kind']!='reminder_role_media':
            op=result['operation']['id'];self.workflow.apply(self.page(),op);result=self.workflow.settle(self.page(),op)
        op=result['operation']['id'];writes=len(self.media_writes)
        valid={'shortcut_id':self.shortcut_id.upper(),'template_sha256':'a'*64}
        with patch('shortcuts_io.installed_template',side_effect=[valid,{**valid,'template_sha256':'b'*64}]):
            with self.assertRaises((Blocked,ValueError)):self.workflow.apply(self.page(),op)
        self.assertEqual('prepared',self.b.operation(op)['state'])
        self.assertEqual(0,self.b.operation(op)['dispatched'])
        self.assertEqual(writes,len(self.media_writes))

    def test_preparation_url_ui_uses_original_identity_and_independent_readback(self):
        result=self.workflow.plan(self.page())
        while result['operation']['kind']!='reminder_role_media':
            op=result['operation']['id'];self.workflow.apply(self.page(),op);result=self.workflow.settle(self.page(),op)
        op=result['operation']['id'];before=copy.deepcopy(self.tasks)
        request=self.workflow.apply(self.page(),op,url_ui=True)
        self.assertEqual('APPLE_UI_REQUIRED',request['state'])
        packet=request['execution_request'];self.assertEqual('cua_reminders_url_once',packet['execution'])
        self.assertEqual(before,self.tasks);self.assertEqual(1,self.b.operation(op)['dispatched'])
        with self.assertRaises(Blocked):self.workflow.apply(self.page(),op,url_ui=True)
        with self.assertRaises(Blocked):self.workflow.settle(self.page(),op)
        self.native_media[packet['target_id']]['url']=self.properties['url']
        self.finish(self.workflow.settle(self.page(),op));self.assertEqual(before,self.tasks)

    def test_preparation_url_ui_rejects_native_drift_before_dispatch(self):
        result=self.workflow.plan(self.page())
        while result['operation']['kind']!='reminder_role_media':
            op=result['operation']['id'];self.workflow.apply(self.page(),op);result=self.workflow.settle(self.page(),op)
        op=result['operation']['id'];role=self.role();role['name']='personal preparation edit'
        with self.assertRaises(Blocked):self.workflow.apply(self.page(),op,url_ui=True)
        self.assertEqual('prepared',self.b.operation(op)['state']);self.assertEqual(0,self.b.operation(op)['dispatched'])

    def test_two_native_items_each_one_alarm_same_url_main_identity_preserved(self):
        result = self.finish()
        self.assertEqual(2, len(self.tasks))
        role = self.role()
        self.assertEqual('准备：task', role['name'])
        for t in (self.target, role):
            self.assertEqual(1, len(t['alarms']))
            self.assertEqual(self.properties['url'], self.native_media[t['id']]['url'])
        self.assertNotEqual(self.target['due_date'], role['due_date'])
        before = copy.deepcopy(self.tasks)
        self.assertEqual('SYNCED', self.workflow.plan(self.page())['state'])
        self.assertEqual(before, self.tasks)
        self.assertEqual(result['target_id'], self.target['id'])
        self.assertEqual([], self.b.status()['pending'])

    def test_preparation_completion_does_not_write_business_done_and_never_reopens(self):
        self.finish(); role = self.role()
        historical_alarm=copy.deepcopy(role['alarms']);historical_due=role['due_date']
        role['completed'] = True; role['completion_date'] = '2099-01-01T00:00:00+00:00'
        self.finish()
        self.assertEqual('Not Started', self.properties['Status'])
        self.assertFalse(self.target['completed'])
        self.assertEqual(historical_alarm, role['alarms'])
        self.assertEqual(historical_due, role['due_date'])
        self.properties['date:Due:start'] = '2099-05-03T10:00:00+08:00'
        self.finish()
        self.assertTrue(role['completed']); self.assertEqual(historical_alarm, role['alarms'])

    def test_main_done_cancels_future_preparation_without_deleting_or_completing_it(self):
        self.finish(); role = self.role(); target_id = role['id']
        self.properties['Status'] = 'Done'; self.finish()
        self.assertEqual(target_id, self.role()['id'])
        self.assertFalse(role['completed']); self.assertEqual([], role['alarms']); self.assertIsNone(role['due_date'])

    def test_main_done_keeps_unfinished_preparation_with_only_elapsed_alarm(self):
        self.finish();role=copy.deepcopy(self.role())
        role.update(due_date='2020-05-01T01:00:00+00:00',
            allday_due_date='2020-04-30T16:00:00+00:00',due_has_time=True,
            remind_me_date='2020-05-01T01:00:00+00:00',
            alarms=[{'absolute':'2020-05-01T01:00:00+00:00','relative':0}])
        source,_=self.workflow._source(self.page());source['Status']='Done'
        wanted=reminder_roles.desired(source,self.c,role)
        self.assertFalse(wanted['completed'])
        self.assertEqual(['2020-05-01T01:00:00+00:00'],wanted['reminders'])
        self.assertEqual('2020-05-01T01:00:00+00:00',wanted['native_due'])

    def seed_recorded_start(self, start):
        role=self.role();role['start_date']=start
        record=reminder_roles.records(self.b,self.source_id)[0]
        value=json.loads(record['value']);value['target']=copy.deepcopy(role)
        self.b.db.execute('UPDATE reminder_roles SET value=?',(encoded(value),))
        return role

    def test_archive_clears_known_stale_start_along_with_due_and_alarm(self):
        self.finish();role=self.seed_recorded_start('2099-05-01T01:00:00+00:00')
        self.properties['Status']='Archived';self.finish()
        self.assertIsNone(role['due_date']);self.assertIsNone(role['start_date']);self.assertEqual([],role['alarms'])
        self.assertEqual('SYNCED',self.workflow.plan(self.page())['state'])

    def test_empty_due_but_recorded_start_requires_explicit_role_date_clear(self):
        self.finish();self.properties['Status']='Archived';self.finish()
        role=self.seed_recorded_start('2099-05-01T01:00:00+00:00')
        result=self.workflow.plan(self.page());self.assertEqual('reminder_role_core',result['operation']['kind'])
        self.finish(result);self.assertIsNone(role['start_date'])
        writes=[r for r in self.native_calls if r.get('action')=='update' and r.get('id')==role['id']]
        self.assertIn('due_date',writes[-1]['desired']);self.assertIsNone(writes[-1]['desired']['due_date'])
        self.assertEqual('SYNCED',self.workflow.plan(self.page())['state'])

    def test_legacy_empty_due_write_cannot_infer_dateclear_from_new_repair_rule(self):
        self.finish();self.properties['Status']='Archived';self.finish()
        self.seed_recorded_start('2099-05-01T01:00:00+00:00')
        result=self.workflow.plan(self.page());op=result['operation']['id'];self.workflow.apply(self.page(),op)
        receipt=json.loads(self.b.operation(op)['receipt']);receipt.pop('native_request_fields')
        self.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),op))
        with self.assertRaisesRegex(Blocked,'start drifted'):self.workflow.settle(self.page(),op)

    def test_cancel_never_accepts_a_nonempty_shifted_start_residue(self):
        self.finish();role=self.seed_recorded_start('2099-05-01T01:00:00+00:00')
        self.properties['Status']='Archived';result=self.workflow.plan(self.page())
        while result['operation']['kind']!='reminder_role_core':
            op=result['operation']['id'];self.workflow.apply(self.page(),op);result=self.workflow.settle(self.page(),op)
        op=result['operation']['id'];self.workflow.apply(self.page(),op)
        role['start_date']='2099-04-30T17:00:00+00:00'
        with self.assertRaisesRegex(Blocked,'native start anchor'):self.workflow.settle(self.page(),op)
        self.assertEqual('unknown',self.b.operation(op)['state'])

    def test_url_only_operation_cannot_clear_start(self):
        result=self.workflow.plan(self.page())
        while result['operation']['kind']!='reminder_role_core':
            op=result['operation']['id'];self.workflow.apply(self.page(),op);result=self.workflow.settle(self.page(),op)
        op=result['operation']['id'];self.workflow.apply(self.page(),op)
        role=next(t for t in self.tasks.values() if t['name'].startswith('准备：'))
        role['start_date']=role['due_date']
        result=self.workflow.settle(self.page(),op);self.assertEqual('reminder_role_media',result['operation']['kind'])
        op=result['operation']['id'];self.workflow.apply(self.page(),op);role['start_date']=None
        with self.assertRaisesRegex(Blocked,'start drifted'):self.workflow.settle(self.page(),op)

    def test_preparation_pre_save_refusal_consumes_request_without_creating_role(self):
        import native_result
        result=self.workflow.plan(self.page())
        while result['operation']['kind']!='reminder_role_core':
            op=result['operation']['id'];self.workflow.apply(self.page(),op);result=self.workflow.settle(self.page(),op)
        op=result['operation']['id'];source,_=self.workflow._source(self.page())
        native=self.workflow.native_read
        def refuse(request):
            if request['action']!='create_preparation':return native(request)
            saved=json.loads(self.b.operation(op)['receipt'])
            self.assertEqual(native_result.manifest(request)['native_request_bytes'],saved['native_request_bytes'])
            return {'adapter':'eventkit','protocol':1,'outcome':'not_saved','phase':'pre_save','error':'precondition',
                    'request_sha256':saved['native_request_sha256'],
                    'binding':{key:request.get(key) for key in native_result.BINDING}}
        self.workflow.native_read=refuse
        packet=reminder_roles.apply(self.workflow,self.b.operation(op),source)
        self.assertEqual('cancelled',packet['state']);self.assertEqual('cancelled',self.b.operation(op)['state'])
        self.assertEqual(1,len(self.tasks));self.assertEqual([],reminder_roles.records(self.b,self.source_id))
        with self.assertRaises(Blocked):reminder_roles.apply(self.workflow,self.b.operation(op),source)

    def test_only_primary_completion_requests_notion_done_then_cancels_preparation(self):
        self.finish(); role = self.role()
        self.target['completed'] = True
        result = test_workflow.legacy_completion_plan(self)
        self.assertEqual('notion_complete', result['operation']['kind'])
        op = result['operation']['id']
        request = self.workflow.apply(self.page(), op)
        self.assertEqual({'Status':'Done'}, request['connector_request']['properties'])
        self.properties['Status'] = 'Done'
        self.finish(self.workflow.settle(self.page(), op))
        self.assertFalse(role['completed']); self.assertEqual([], role['alarms'])

    def test_archive_and_rule_removal_cancel_role_and_keep_main_identity(self):
        self.finish(); main_id = self.target['id']; role = self.role()
        self.content = self.content.replace('提醒1：提前 60 分钟\n提醒2：按截止时间', '提醒1：按截止时间')
        self.finish(); self.assertEqual([], role['alarms']); self.assertEqual(main_id, self.target['id'])
        self.properties['Status'] = 'Archived'; self.finish(); self.assertEqual([], role['alarms'])

    def test_reschedule_keeps_both_ids_and_changes_each_alarm(self):
        self.finish(); ids = set(self.tasks); old_alarm = self.role()['remind_me_date']
        self.properties['date:Due:start'] = '2099-05-03T10:00:00+08:00'
        self.finish(); self.assertEqual(ids, set(self.tasks)); self.assertNotEqual(old_alarm, self.role()['remind_me_date'])

    def limited_schema(self):
        from test_reconciliation import LimitedSyncTests
        return LimitedSyncTests.schema(self)

    def test_notion_due_clear_pauses_relative_roles_and_restores_original_ids(self):
        self.finish(); ids=set(self.tasks); content=self.content
        self.properties.update({'date:Due:start':'','date:Due:is_datetime':0})
        self.finish()
        self.assertEqual(content,self.content);self.assertEqual(ids,set(self.tasks))
        for task in self.tasks.values():
            self.assertIsNone(task['due_date']);self.assertIsNone(task.get('start_date'))
            self.assertEqual([],task['alarms']);self.assertFalse(task['completed'])
        self.properties.update({'date:Due:start':'2099-05-03T10:00:00+08:00','date:Due:is_datetime':1})
        self.finish();self.assertEqual(ids,set(self.tasks))
        self.assertTrue(all(len(t['alarms'])==1 for t in self.tasks.values()))
        self.assertEqual([],self.b.status()['pending'])

    def test_mobile_due_clear_cancels_preparation_with_clean_or_stale_start(self):
        for residue in (None,'2099-05-01T18:00:00+00:00'):
            with self.subTest(residue=residue):
                self.tearDown();self.setUp();self.finish();ids=set(self.tasks)
                self.c['sync_mode']='limited';self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
                self.target['start_date']=self.target['due_date']
                self.assertEqual('SYNCED',self.workflow.plan(self.page(),schema=self.limited_schema())['state'])
                self.target.update(due_date=None,allday_due_date=None,due_has_time=False,due_components=None,
                    start_date=residue,alarms=[],remind_me_date=None)
                result=self.workflow.plan(self.page(),schema=self.limited_schema());op=result['operation']['id']
                request=self.workflow.apply(self.page(),op,schema=self.limited_schema())
                self.assertEqual({'date:Due:start':'','date:Due:is_datetime':0},request['connector_request']['properties'])
                self.properties.update(request['connector_request']['properties'])
                self.finish(self.workflow.settle(self.page(),op,schema=self.limited_schema()))
                self.assertEqual(ids,set(self.tasks));self.assertEqual('Not Started',self.properties['Status'])
                for task in self.tasks.values():
                    self.assertEqual([],task['alarms']);self.assertIsNone(task.get('start_date'))
                    self.assertIsNone(task.get('due_date'));self.assertIsNone(task.get('due_components'))
                self.assertEqual([],self.b.status()['pending'])

    def test_missing_due_does_not_create_an_empty_preparation(self):
        self.properties.update({'date:Due:start':'','date:Due:is_datetime':0})
        self.finish();self.assertEqual(1,len(self.tasks));self.assertEqual([],reminder_roles.records(self.b,self.source_id))
        self.assertEqual([],self.target['alarms'])

    def test_new_absolute_preparation_without_resolvable_primary_blocks_before_creation(self):
        self.content=self.content.replace('提前 60 分钟','指定时间 2099-05-02T08:00:00+08:00')
        self.properties.update({'date:Due:start':'','date:Due:is_datetime':0})
        with self.assertRaisesRegex(Blocked,'preparation creation requires a resolvable primary'):
            self.workflow.plan(self.page())
        self.assertEqual({},self.tasks);self.assertEqual([],self.b.status()['pending'])

    def test_due_clear_preserves_absolute_rule_in_either_role(self):
        for preparation_absolute in (True,False):
            with self.subTest(preparation_absolute=preparation_absolute):
                self.tearDown();self.setUp()
                absolute='指定时间 2099-05-02T'+('08:00:00' if preparation_absolute else '11:00:00')+'+08:00'
                self.content='## 提醒安排\n类型：自定义\n时区：Asia/Shanghai\n提醒1：'+(absolute if preparation_absolute else '提前 60 分钟')+'\n提醒2：'+('按截止时间' if preparation_absolute else absolute)
                self.finish();ids=set(self.tasks);role=self.role()
                kept=copy.deepcopy((role if preparation_absolute else self.target)['alarms'])
                self.properties.update({'date:Due:start':'','date:Due:is_datetime':0});self.finish()
                self.assertEqual(ids,set(self.tasks));self.assertEqual(kept,(role if preparation_absolute else self.target)['alarms'])
                paused=self.target if preparation_absolute else role
                self.assertEqual([],paused['alarms']);self.assertIsNone(paused['due_date'])
                self.assertIsNone(self.target['due_date'])

    def test_restored_due_must_recheck_order_with_absolute_primary(self):
        self.content=self.content.replace('提醒2：按截止时间','提醒2：指定时间 2099-05-02T11:00:00+08:00')
        self.finish();self.properties.update({'date:Due:start':'','date:Due:is_datetime':0});self.finish()
        before=copy.deepcopy(self.tasks)
        self.properties.update({'date:Due:start':'2099-05-03T10:00:00+08:00','date:Due:is_datetime':1})
        with self.assertRaisesRegex(Blocked,'strictly before'):self.workflow.plan(self.page())
        self.assertEqual(before,self.tasks);self.assertEqual([],self.b.status()['pending'])

    def test_due_clear_role_failure_preserves_unknown_without_synced(self):
        self.finish();role=self.role();old=copy.deepcopy(role)
        self.properties.update({'date:Due:start':'','date:Due:is_datetime':0});result=self.workflow.plan(self.page())
        while result['operation']['kind']!='reminder_role_core':
            op=result['operation']['id'];self.workflow.apply(self.page(),op);result=self.workflow.settle(self.page(),op)
        op=result['operation']['id']
        def fail(request):
            if request['action']=='update' and request['id']==role['id']:raise RuntimeError('role cancel failed')
            return self.native(request)
        with patch.object(self.workflow,'native_read',side_effect=fail):
            with self.assertRaisesRegex(RuntimeError,'role cancel failed'):self.workflow.apply(self.page(),op)
        self.assertEqual('unknown',self.b.operation(op)['state']);self.assertEqual(1,self.b.operation(op)['dispatched'])
        self.assertEqual(old,role);self.assertEqual('',self.properties['date:Due:start'])
        with self.assertRaises(Blocked):self.workflow.apply(self.page(),op)

    def test_role_dateclear_rejects_residual_due_components(self):
        self.finish();self.properties['Status']='Archived';result=self.workflow.plan(self.page())
        while result['operation']['kind']!='reminder_role_core':
            op=result['operation']['id'];self.workflow.apply(self.page(),op);result=self.workflow.settle(self.page(),op)
        op=result['operation']['id'];self.workflow.apply(self.page(),op)
        self.role()['due_components']={'year':2099,'month':5,'day':2}
        with self.assertRaisesRegex(Blocked,'components'):self.workflow.settle(self.page(),op)
        self.assertEqual('unknown',self.b.operation(op)['state'])

    def test_registered_roles_in_snapshot_ids_missing_or_url_drift_block(self):
        self.finish(); role = self.role()
        self.assertIn(role['id'], self.b.snapshot_request([self.source_id])['target_ids'])
        saved = self.tasks.pop(role['id'])
        with self.assertRaisesRegex(Blocked, 'missing'):
            self.workflow.plan(self.page())
        self.tasks[role['id']] = saved
        role['url'] = 'https://app.notion.com/p/' + uuid.uuid4().hex
        with self.assertRaises(Blocked): self.workflow.plan(self.page())

    def test_unknown_duplicate_not_adopted_and_media_drift_preserved(self):
        self.finish(); duplicate = copy.deepcopy(self.role()); duplicate['id'] = str(uuid.uuid4())
        self.tasks[duplicate['id']] = duplicate
        self.native_media[duplicate['id']] = copy.deepcopy(self.native_media[self.role()['id']])
        with self.assertRaises(Blocked): self.workflow.plan(self.page())
        self.tasks.pop(duplicate['id'])
        self.native_media[self.role()['id']]['tags'] = ['personal']
        with self.assertRaisesRegex(Blocked, 'drifted'): self.workflow.plan(self.page())

    def test_preparation_reopen_or_other_native_mutation_never_overwritten(self):
        self.finish(); role = self.role(); role['name'] = 'personal preparation'
        with self.assertRaises(Blocked): self.workflow.plan(self.page())

    def test_creation_without_receipt_never_adopts_even_unique_exact_match(self):
        result = self.workflow.plan(self.page())
        while result['operation']['kind'] != 'reminder_role_core':
            op = result['operation']['id']; self.workflow.apply(self.page(), op); result = self.workflow.settle(self.page(), op)
        op = result['operation']['id']; self.workflow.apply(self.page(), op)
        self.b.db.execute('UPDATE operations SET receipt=? WHERE id=?', (encoded({'issued_at': '2099-01-01T00:00:00Z'}), op))
        with self.assertRaisesRegex(Blocked, 'receipt ID missing'): self.workflow.settle(self.page(), op)
        with self.assertRaises(Blocked): self.workflow.apply(self.page(), op)
        self.assertEqual([], reminder_roles.records(self.b, self.source_id))

    def test_source_change_between_prepare_and_apply_keeps_intent_unissued(self):
        result = self.workflow.plan(self.page()); self.properties['Task name'] = 'changed'
        with self.assertRaises(Blocked): self.workflow.apply(self.page(), result['operation']['id'])
        self.assertEqual(0, self.b.operation(result['operation']['id'])['dispatched'])

    def test_concurrent_start_change_during_reschedule_remains_unknown(self):
        self.finish(); role = self.role()
        self.properties['date:Due:start'] = '2099-05-03T10:00:00+08:00'
        result = self.workflow.plan(self.page())
        while result['operation']['kind'] != 'reminder_role_core':
            op = result['operation']['id']; self.workflow.apply(self.page(), op); result = self.workflow.settle(self.page(), op)
        op = result['operation']['id']; self.workflow.apply(self.page(), op)
        role['start_date'] = '2099-05-01T00:00:00+00:00'
        with self.assertRaisesRegex(Blocked, 'start drifted'): self.workflow.settle(self.page(), op)
        self.assertEqual('unknown', self.b.operation(op)['state'])

    def test_title_only_update_cannot_clear_preparation_start(self):
        self.finish(); role = self.role()
        role['start_date'] = role['due_date']
        stored = reminder_roles.records(self.b,self.source_id)[0]
        value=json.loads(stored['value']);value['target']=copy.deepcopy(role)
        self.b.db.execute('UPDATE reminder_roles SET value=?',(encoded(value),))
        self.properties['Task name']='renamed'
        result=self.workflow.plan(self.page())
        while result['operation']['kind']!='reminder_role_core':
            op=result['operation']['id'];self.workflow.apply(self.page(),op);result=self.workflow.settle(self.page(),op)
        op=result['operation']['id'];self.workflow.apply(self.page(),op)
        role['start_date']=None
        with self.assertRaisesRegex(Blocked,'start drifted'):self.workflow.settle(self.page(),op)
        self.assertEqual('unknown',self.b.operation(op)['state'])

    def test_formal_activation_requires_actual_phone_feedback(self):
        with self.assertRaisesRegex(Blocked, 'actual notifications'):
            reminder_roles.enable(self.b, self.b.path, self.source_id, {}, lambda b: self.workflow)
        self.assertNotIn('multi_reminder_evidence', self.b.config())

    def test_activation_does_not_accept_unsynchronized_primary_or_notion_drift(self):
        self.finish()
        class AfterDelivery(datetime):
            @classmethod
            def now(cls, tz=None): return cls(2100,1,1,tzinfo=timezone.utc)
        feedback = {k:True for k in ('phone_display','cross_device','preparation_received','primary_received')}
        feedback.update(user_confirmation='actual feedback fixture',observed_at='2099-05-03T00:00:00+00:00')
        original = copy.deepcopy(self.target)
        with patch('reminder_roles.datetime',AfterDelivery):
            for key,value in (('name','unsynced phone title'),('body','personal note'),('priority',1)):
                self.target[key] = value
                with self.subTest(key=key),self.assertRaisesRegex(Blocked,'primary native fields'):
                    reminder_roles.enable(self.b,self.b.path,self.source_id,feedback,lambda b:self.workflow,self.page())
                self.target.clear();self.target.update(copy.deepcopy(original))
            self.native_media[self.target['id']]['tags']=['personal']
            with self.assertRaisesRegex(Blocked,'primary media'):
                reminder_roles.enable(self.b,self.b.path,self.source_id,feedback,lambda b:self.workflow,self.page())
            self.native_media[self.target['id']]['tags']=[]
            self.properties['Task name']='unsynced Notion title'
            with self.assertRaisesRegex(Blocked,'fresh Notion'):
                reminder_roles.enable(self.b,self.b.path,self.source_id,feedback,lambda b:self.workflow,self.page())
            self.properties['Task name']='task'
            self.assertEqual('ALREADY_ENABLED',reminder_roles.enable(self.b,self.b.path,self.source_id,feedback,lambda b:self.workflow,self.page())['state'])

    def test_elapsed_preparation_is_not_created_or_replaced_by_main_rule(self):
        self.content = self.content.replace('提前 60 分钟', '指定时间 2000-01-01T00:00:00+08:00')
        self.finish(); self.assertEqual(1, len(self.tasks))
        self.assertEqual([], reminder_roles.records(self.b, self.source_id))
        self.assertEqual('2099-05-02T02:00:00+00:00', normalized(self.target, self.c)['reminder'])

    def test_role_rule_mapping_survives_elapsed_preparation_and_both_elapsed(self):
        source = self.workflow._source(self.page())[0]
        now = datetime(2099, 5, 2, 1, 30, tzinfo=timezone.utc)
        times = reminder_roles.schedule(source, self.c, now)
        self.assertIsNone(times['preparation']['alarm'])
        self.assertEqual('2099-05-02T02:00:00+00:00', times['primary']['alarm'])
        now = datetime(2099, 5, 3, tzinfo=timezone.utc)
        self.assertTrue(all(v['alarm'] is None for v in reminder_roles.schedule(source, self.c, now).values()))
        self.assertEqual([], projection(source, self.c, now)['reminders'])

    def test_reverse_equal_rules_and_unsupported_native_combinations_block_before_writes(self):
        self.content = self.content.replace('提醒1：提前 60 分钟\n提醒2：按截止时间', '提醒1：按截止时间\n提醒2：提前 60 分钟')
        with self.assertRaisesRegex(Blocked, 'strictly before'): self.workflow.plan(self.page())
        self.content = self.content.replace('提醒1：按截止时间\n提醒2：提前 60 分钟', '提醒1：提前 60 分钟\n提醒2：按截止时间')
        self.content += '\n## 提醒事项功能\n{"version":1,"recurrence":{"frequency":"daily"}}'
        with self.assertRaisesRegex(Blocked, 'cannot be mixed'): self.workflow.plan(self.page())
        self.assertEqual({}, self.tasks)


if __name__ == '__main__': unittest.main()
