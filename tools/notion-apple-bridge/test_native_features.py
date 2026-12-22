import hashlib
import json
from datetime import datetime,timezone
import unittest
from unittest.mock import patch

import test_reconciliation
import native_features
from bridge import Blocked,encoded


class NativeFeatureTests(unittest.TestCase):
    setUp=test_reconciliation.LimitedSyncTests.setUp
    tearDown=test_reconciliation.LimitedSyncTests.tearDown
    page=test_reconciliation.LimitedSyncTests.page
    native=test_reconciliation.LimitedSyncTests.native
    read_media=test_reconciliation.LimitedSyncTests.read_media
    write_media=test_reconciliation.LimitedSyncTests.write_media
    finish=test_reconciliation.LimitedSyncTests.finish
    activate=test_reconciliation.LimitedSyncTests.activate
    def evidence(self,properties,op=None):
        value={'provider':'cua','app':'com.apple.reminders','operation_id':op,'source_id':self.source_id,
            'target_id':self.target['id'],'target_url':self.target['url'],
            'observed_at':datetime.now(timezone.utc).isoformat(),'properties':properties,'ax':'URL '+self.target['url']}
        path=self.root/('evidence-'+str(len(list(self.root.glob('evidence*'))))+'.json')
        raw=encoded(value).encode();path.write_bytes(raw)
        return {**value,'evidence_path':str(path),'sha256':hashlib.sha256(raw).hexdigest()}

    def test_explicit_policy_parses_and_urgent_never_guesses_due(self):
        self.assertEqual({'version':1,'flagged':True},native_features.parse('## 提醒事项功能\n```json\n{"version":1,"flagged":true}\n```'))
        with self.assertRaises(Blocked): native_features.desired({'Status':'Not Started','_native_policy':{'urgent':True}})
        with self.assertRaises(Blocked): native_features.parse('## 提醒事项功能\n{"version":1,"shell":"bad"}')

    def test_terminal_deleted_policy_cleans_registered_native_settings(self):
        self.activate()
        self.b.db.execute('INSERT OR REPLACE INTO native_pairs VALUES(?,?,?)',
            (self.source_id,self.target['id'],encoded({'urgent':True,'early_minutes':10,'recurrence':{'frequency':'daily'}})))
        self.properties['Status']='Done';self.properties.pop('date:Due:start',None)
        source,_=self.workflow._source(self.page())
        result=native_features.plan(self.workflow,source,self.workflow.snapshot(self.source_id),
            self.evidence({'urgent':True,'early_minutes':10,'recurrence':{'frequency':'daily'}}))
        self.assertEqual({'urgent':False,'early_minutes':None,'recurrence':None},result['desired']['fields'])

    def terminal_cleanup(self,field,value):
        import reconciliation
        self.properties.update({'date:Due:start':'2099-05-01T18:30:00+08:00','date:Due:is_datetime':1})
        self.activate()
        self.content='## 提醒事项功能\n'+encoded({'version':1,field:value})
        source,_=self.workflow._source(self.page())
        self.b.db.execute('UPDATE pairs SET source=?,target=? WHERE source_id=?',
            (encoded(source),encoded(self.target),self.source_id))
        self.b.db.execute('INSERT OR REPLACE INTO native_pairs VALUES(?,?,?)',
            (self.source_id,self.target['id'],encoded({field:value})))
        reconciliation.remember(self.b,source,self.target,self.read_media(self.shortcut_id,self.target['id'],self.target))
        self.properties['Status']='Done'
        source,_=self.workflow._source(self.page())
        op=native_features.plan(self.workflow,source,self.workflow.snapshot(self.source_id),self.evidence({field:value}))
        native_features.apply(self.b,op,source,self.workflow.snapshot(self.source_id),self.evidence({field:value}))
        return self.b.operation(op['id']),source

    def assert_terminal_cleanup_rejects_new_alarm(self,field,value):
        op,source=self.terminal_cleanup(field,value)
        pair_before=self.b.db.execute('SELECT target FROM pairs').fetchone()[0]
        common_before=self.b.db.execute('SELECT value FROM sync_common').fetchone()[0]
        self.target['alarms'].append({'absolute':'2099-05-02T01:00:00+00:00','relative':0})
        self.target['remind_me_date']=None
        after=False if field=='urgent' else None
        with self.assertRaisesRegex(Blocked,'new Apple notification'):
            native_features.settle(self.b,op,source,self.workflow.snapshot(self.source_id),self.evidence({field:after},op['id']))
        self.assertEqual('unknown',self.b.operation(op['id'])['state'])
        self.assertEqual(pair_before,self.b.db.execute('SELECT target FROM pairs').fetchone()[0])
        self.assertEqual(common_before,self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual(2,len(self.target['alarms']))

    def test_terminal_early_cleanup_rejects_post_dispatch_alarm(self):
        self.assert_terminal_cleanup_rejects_new_alarm('early_minutes',10)

    def test_terminal_urgent_cleanup_rejects_post_dispatch_alarm(self):
        self.assert_terminal_cleanup_rejects_new_alarm('urgent',True)

    def test_terminal_early_cleanup_accepts_registered_alarm_removal(self):
        op,source=self.terminal_cleanup('early_minutes',10)
        self.target.update(alarms=[],remind_me_date=None)
        native_features.settle(self.b,op,source,self.workflow.snapshot(self.source_id),self.evidence({'early_minutes':None},op['id']))
        self.assertEqual('verified',self.b.operation(op['id'])['state'])
        self.assertEqual([],json.loads(self.b.db.execute('SELECT target FROM pairs').fetchone()[0])['alarms'])

    def test_sync_notion_ends_already_completed_series_then_clears_alarms(self):
        import reconciliation
        from sync_entry import sync
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0})
        self.activate()
        self.assertEqual(1,len(self.target['alarms']))
        original_id,original_due=self.target['id'],self.target['due_date']
        rule={'frequency':'daily','interval':1}
        self.content='## 提醒事项功能\n'+encoded({'version':1,'recurrence':rule})
        source,_=self.workflow._source(self.page())
        self.target['recurrence']=[{'frequency':0,'interval':1}]
        self.b.db.execute('UPDATE pairs SET source=?,target=? WHERE source_id=?',
            (encoded(source),encoded(self.target),self.source_id))
        self.b.db.execute('INSERT OR REPLACE INTO native_pairs VALUES(?,?,?)',
            (self.source_id,self.target['id'],encoded({'recurrence':rule})))
        reconciliation.remember(self.b,source,self.target,self.read_media(self.shortcut_id,self.target['id'],self.target))
        self.target.update(completed=True,completion_date=datetime.now(timezone.utc).isoformat())
        self.properties['Status']='Done'
        first=sync(self.workflow,self.page(),native_observation=self.evidence({'recurrence':rule}))
        self.assertEqual('native_feature',first['operation']['kind'])
        op=first['operation']['id']
        self.assertEqual('APPLE_UI_REQUIRED',sync(self.workflow,self.page(),native_observation=self.evidence({'recurrence':rule}))['state'])
        self.target['recurrence']=[]
        result=sync(self.workflow,self.page(),native_observation=self.evidence({'recurrence':None},op))
        for _ in range(10):
            if result['state']=='SYNCED':break
            self.assertIn(result['state'],('PLANNED','READBACK_REQUIRED'))
            result=sync(self.workflow,self.page(),native_observation=self.evidence({'recurrence':None}))
        self.assertEqual('SYNCED',result['state'])
        self.assertTrue(self.target['completed'])
        self.assertEqual(original_id,self.target['id'])
        self.assertEqual(original_due,self.target['due_date'])
        self.assertEqual([],self.target['alarms'])
        self.assertEqual([],self.b.status()['pending'])

    def test_native_field_requires_independent_ui_evidence(self):
        self.activate();self.content='## 提醒事项功能\n{"version":1,"flagged":true}'
        result=self.workflow.plan(self.page())
        self.assertEqual('NATIVE_OBSERVATION_REQUIRED',result['state'])
        before=self.evidence({'flagged':False})
        plan=self.workflow.plan(self.page(),native_observation=before);op=plan['operation']['id']
        result=self.workflow.apply(self.page(),op,native_observation=self.evidence({'flagged':False}))
        self.assertEqual('APPLE_UI_REQUIRED',result['state'])
        with self.assertRaises(Blocked): self.workflow.apply(self.page(),op,native_observation=before)
        after=self.evidence({'flagged':True},op)
        self.assertEqual('SYNCED',self.workflow.settle(self.page(),op,native_observation=after)['state'])
        self.assertEqual('NOT_RUN',native_features.capabilities(self.b)['flagged']['delivery'])

    def test_partial_ui_effect_and_tampered_artifact_stay_unknown(self):
        self.activate();self.content='## 提醒事项功能\n{"version":1,"flagged":true}'
        op=self.workflow.plan(self.page(),native_observation=self.evidence({'flagged':False}))['operation']['id']
        self.workflow.apply(self.page(),op,native_observation=self.evidence({'flagged':False}))
        with self.assertRaises(Blocked): self.workflow.settle(self.page(),op,native_observation=self.evidence({'flagged':False},op))
        after=self.evidence({'flagged':True},op);after['sha256']='0'*64
        with self.assertRaises(Blocked): self.workflow.settle(self.page(),op,native_observation=after)
        self.assertEqual('unknown',self.b.operation(op)['state'])

    def test_new_task_recurrence_initializes_all_common_groups(self):
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0})
        self.c['sync_mode']='limited';self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        self.content='## 提醒事项功能\n{"version":1,"recurrence":{"frequency":"daily","interval":1}}'
        result=self.workflow.plan(self.page())
        for _ in range(5):
            if result['state']!='PLANNED':break
            op=result['operation']['id'];self.workflow.apply(self.page(),op);result=self.workflow.settle(self.page(),op)
        self.assertEqual('NATIVE_OBSERVATION_REQUIRED',result['state'])
        before=self.evidence({'recurrence':None})
        op=self.workflow.plan(self.page(),native_observation=before)['operation']['id']
        self.workflow.apply(self.page(),op,native_observation=before)
        self.target['recurrence']=[{'frequency':0,'interval':1}]
        result=self.workflow.settle(self.page(),op,native_observation=self.evidence({'recurrence':{'frequency':'daily','interval':1}},op))
        self.assertEqual('SYNCED',result['state'])
        common=json.loads(self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual({'title','date','priority','tags','completion'},set(common['source']))

    def test_smart_view_is_new_and_scoped_not_conversion(self):
        value=native_features.workspace_plan({'kind':'smart_list','name':'未来七天','list_ids':['l'],'filters':{'next_days':7}})
        self.assertIn('Never convert',value['ui_steps']);self.assertFalse(value['executed'])
        with self.assertRaises(Blocked): native_features.workspace_plan({'kind':'smart_list','name':'x','delete':True})

    def test_capabilities_preserve_exact_workspace_evidence_keys(self):
        native_features.setup(self.b.db)
        self.b.db.execute('INSERT INTO native_capabilities VALUES(?,?)',('smart_list',encoded({'field_readback':'PASS'})))
        report=native_features.capabilities(self.b)
        self.assertEqual('PASS',report['smart_list']['field_readback'])
        self.assertEqual('NOT_RUN',report['columns']['field_readback'])

    def test_geofence_never_uses_an_address_as_coordinates(self):
        with self.assertRaises(Blocked): native_features.parse('## 提醒事项功能\n'+encoded({'version':1,'geofence':{'title':'address'}}))

    def test_flag_operation_preserves_all_unrelated_native_fields(self):
        self.activate();self.content='## 提醒事项功能\n{"version":1,"flagged":true}'
        op=self.workflow.plan(self.page(),native_observation=self.evidence({'flagged':False}))['operation']['id']
        self.workflow.apply(self.page(),op,native_observation=self.evidence({'flagged':False}))
        mutations={'location':'address','external_id':'new','recurrence':[{'frequency':0,'interval':1}],
            'alarms':[{'absolute':'2099-01-01T00:00:00Z','relative':0}]}
        import copy
        original=copy.deepcopy(self.target)
        for key,value in mutations.items():
            with self.subTest(key=key):
                self.target=copy.deepcopy(original);self.target[key]=value
                with self.assertRaisesRegex(Blocked,'protected|unrelated|inconsistent'):
                    self.workflow.settle(self.page(),op,native_observation=self.evidence({'flagged':True},op))
                self.assertEqual('unknown',self.b.operation(op)['state'])
