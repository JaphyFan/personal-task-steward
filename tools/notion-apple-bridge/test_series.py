import copy
import json
from datetime import datetime,timezone
import unittest
import uuid
from bridge import Blocked,encoded,source_row
import test_bridge
import series
import test_reconciliation
import reconciliation


class SeriesTests(unittest.TestCase):
    setUp=test_bridge.Tests.setUp
    tearDown=test_bridge.Tests.tearDown
    task=test_bridge.Tests.task
    pair=test_bridge.Tests.pair

    def prepare(self):
        task=self.pair();key=str(uuid.UUID(self.r['url'].rsplit('/',1)[1]))
        c={**self.c,'source_ids':[key]};self.b.db.execute('UPDATE config SET value=?',(encoded(c),))
        source={**self.r,'_native_policy':{'version':1,'recurrence':{'frequency':'daily','interval':1}}}
        task.update(completed=True,completion_date='2026-10-26T01:00:00Z',due_date='2026-10-26T00:00:00Z')
        evidence={'provider':'eventkit','observed_at':datetime.now(timezone.utc).isoformat(),'readback':copy.deepcopy(task)}
        return source,task,evidence

    def test_completed_occurrence_is_idempotent_and_does_not_close_series(self):
        source,task,evidence=self.prepare()
        first=series.observe(self.b,source,task,evidence)
        second=series.observe(self.b,source,task,evidence)
        self.assertFalse(first['notion_status_write']);self.assertFalse(first['duplicate']);self.assertTrue(second['duplicate'])
        self.assertEqual(first['occurrence_id'],second['occurrence_id'])

    def test_next_incomplete_or_missed_periods_are_not_completed_by_date(self):
        source,task,evidence=self.prepare();task['completed']=False;evidence['readback']=task
        with self.assertRaisesRegex(Blocked,'never infer'): series.observe(self.b,source,task,evidence)
        self.assertEqual('Not Started',source['Status'])

    def test_independent_instances_do_not_reuse_series_or_each_others_urls(self):
        source,_,_=self.prepare()
        child={'id':'https://app.notion.com/p/'+uuid.uuid4().hex,'text':'full page'}
        value=series.instance_plan(source,[{'occurrence_key':'2026-10-26','page':child}])
        self.assertFalse(value['instances'][0]['native_repeat'])
        with self.assertRaises(Blocked): series.instance_plan(source,[{'occurrence_key':'x','page':{'id':source['url']}}])

    def test_series_history_write_is_durable_and_never_sets_status(self):
        source,task,evidence=self.prepare()
        event=series.observe(self.b,source,task,evidence)
        # Content matches its source hash, independently of the series metadata.
        body='## 完成标准\n- 完成本期\n\n## 备注'
        import hashlib
        source['_body_hash']=hashlib.sha256(body.encode()).hexdigest()
        page={'text':'<content>\n'+body+'\n</content>\n</page>'}
        op=series.history_plan(self.b,page,source,event['occurrence_id'])['operation']
        request=series.history_apply(self.b,op['id'],source)
        self.assertNotIn('properties',request['connector_request'])
        with self.assertRaises(Blocked): series.history_apply(self.b,op['id'],source)
        self.assertEqual('unknown',self.b.operation(op['id'])['state'])
        line='- 计划：'+task['due_date']+'；完成：'+task['completion_date']+'；执行记录：'+event['occurrence_id']
        actual=body+'\n\n## 执行记录\n\n'+line
        after_page={'text':'<content>\n'+actual+'\n</content>\n</page>'}
        after_source={**source,'_body_hash':hashlib.sha256(actual.encode()).hexdigest()}
        with self.assertRaises(Blocked):
            series.history_settle(self.b,op['id'],after_page,{**after_source,'Guard':'unrelated'})
        self.assertEqual('HISTORY_VERIFIED',series.history_settle(self.b,op['id'],after_page,after_source)['state'])
        self.assertEqual('Not Started',after_source['Status'])


class SeriesTransitionTests(unittest.TestCase):
    setUp=test_reconciliation.LimitedSyncTests.setUp
    tearDown=test_reconciliation.LimitedSyncTests.tearDown
    page=test_reconciliation.LimitedSyncTests.page
    native=test_reconciliation.LimitedSyncTests.native
    read_media=test_reconciliation.LimitedSyncTests.read_media
    write_media=test_reconciliation.LimitedSyncTests.write_media
    finish=test_reconciliation.LimitedSyncTests.finish
    activate=test_reconciliation.LimitedSyncTests.activate

    def prepare(self):
        self.activate()
        self.properties.update({'date:Due:start':'2026-10-26','date:Due:is_datetime':0})
        self.content='## 提醒事项功能\n{"version":1,"recurrence":{"frequency":"daily","interval":1}}'
        source,_=self.workflow._source(self.page())
        old=copy.deepcopy(self.target)
        old.update(due_date='2026-10-25T16:00:00Z',allday_due_date='2026-10-25T16:00:00Z',
            due_components={'year':2026,'month':10,'day':26,'timezone':'Asia/Shanghai'},recurrence=[{'frequency':0,'interval':1}],
            creation_date='2026-10-26T00:00:00.106Z',modification_date='2026-10-26T00:01:00.123Z')
        self.b.db.execute('UPDATE pairs SET source=?,target=? WHERE source_id=?',(encoded(source),encoded(old),self.source_id))
        native=self.read_media(self.shortcut_id,old['id'],self.target)
        reconciliation.remember(self.b,source,old,native)
        completed={**old,'completed':True,'completion_date':'2026-10-26T01:00:00.000Z','modification_date':'2026-10-26T01:00:00.003Z'}
        series.observe(self.b,source,completed,{'provider':'eventkit','observed_at':datetime.now(timezone.utc).isoformat(),'readback':completed})
        successor={**old,'id':str(uuid.uuid4()),'due_date':'2026-10-26T16:00:00Z','allday_due_date':'2026-10-26T16:00:00Z',
            'due_components':{'year':2026,'month':10,'day':27,'timezone':'Asia/Shanghai'},'modification_date':completed['modification_date']}
        self.workflow.native_read=lambda request:{**request,'complete':True,'tasks':[copy.deepcopy(completed),copy.deepcopy(successor)]}
        self.workflow.media_read=lambda shortcut,identity,task:{**native,'target_id':identity}
        return source,completed,successor

    def test_rebind_then_normal_snapshot_retains_only_proven_successor(self):
        source,completed,successor=self.prepare()
        result=series.rebind_next(self.workflow,source)
        self.assertEqual(successor['id'],result['target_id'])
        snap=self.workflow.snapshot(self.source_id)
        self.assertEqual([successor['id']],[t['id'] for t in snap['tasks']])
        self.assertEqual(1,self.b.db.execute('SELECT count(*) FROM series_events').fetchone()[0])
        self.assertEqual(2,self.b.db.execute('SELECT count(*) FROM series_targets').fetchone()[0])
        row,_=self.workflow._source(self.page())
        core=self.b.plan([row],snap,True)
        self.assertEqual([],core['operations'])
        changed={**row,'Task name':'new series title'}
        core=self.b.plan([changed],snap,True)
        from bridge import write_fields
        fields=write_fields(core['operations'][0]['desired'],successor,self.b.config())
        self.assertEqual({'name':'new series title'},fields)

    def test_rebind_protects_location_type_timezone_and_unknown_fields(self):
        source,_,successor=self.prepare()
        for key,value in (('location','new address'),('due_has_time',True),('unknown_native_field','unowned')):
            with self.subTest(key=key):
                old=successor.get(key);successor[key]=value
                with self.assertRaises(Blocked): series.rebind_next(self.workflow,source)
                if old is None: successor.pop(key)
                else: successor[key]=old

    def test_rebind_does_not_swallow_concurrent_notion_due(self):
        source,_,_=self.prepare();source['date:Due:start']='2026-10-29'
        old=self.b.db.execute('SELECT value FROM sync_common').fetchone()[0]
        with self.assertRaisesRegex(Blocked,'Notion series schedule'): series.rebind_next(self.workflow,source)
        self.assertEqual(old,self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])

    def test_unknown_duplicate_is_not_filtered_after_rebind(self):
        source,completed,successor=self.prepare();series.rebind_next(self.workflow,source)
        unexpected={**completed,'id':str(uuid.uuid4())}
        self.workflow.native_read=lambda request:{**request,'complete':True,'tasks':[successor,completed,unexpected]}
        with self.assertRaisesRegex(Blocked,'duplicate'): self.workflow.snapshot(self.source_id)

    def prepare_copy(self):
        source,_,next_task=self.prepare()
        self.b.db.execute('DELETE FROM series_events')
        self.properties['date:Due:start']='2026-10-25';source['date:Due:start']='2026-10-25'
        old=json.loads(self.b.db.execute('SELECT target FROM pairs').fetchone()[0])
        old.update(due_date='2026-10-24T16:00:00Z',allday_due_date='2026-10-24T16:00:00Z',
            due_components={'year':2026,'month':10,'day':25,'timezone':'Asia/Shanghai'},start_date='2026-10-24T16:00:00Z',
            external_id='active-external',creation_date='2026-10-26T00:00:00.106Z',modification_date='2026-10-26T00:01:00.123Z')
        self.b.db.execute('UPDATE pairs SET source=?,target=?',(encoded(source),encoded(old)))
        native=self.workflow.media_read(self.shortcut_id,old['id'],old)
        reconciliation.remember(self.b,source,old,native)
        current={**old,'due_date':'2026-10-26T16:00:00Z','allday_due_date':'2026-10-26T16:00:00Z',
            'due_components':{'year':2026,'month':10,'day':27,'timezone':'Asia/Shanghai'},
            'start_date':'2026-10-26T16:00:00Z','modification_date':'2026-10-26T00:02:00.799Z','completion_date':None}
        history={**old,'id':str(uuid.uuid4()),'external_id':'history-external','completed':True,
            'completion_date':'2026-10-26T00:02:00.796Z','modification_date':current['modification_date'],'recurrence':[]}
        self.workflow.native_read=lambda request:{**request,'complete':True,'tasks':copy.deepcopy([history,current])}
        return source,current,history

    def test_original_id_advances_and_completed_copy_is_consumed_once(self):
        source,current,history=self.prepare_copy()
        first=series.observe_current(self.workflow,source)
        self.assertFalse(first['duplicate']);self.assertTrue(series.observe_current(self.workflow,source)['duplicate'])
        result=series.rebind_next(self.workflow,source)
        self.assertEqual(current['id'],result['target_id']);self.assertEqual(history['id'],result['history_target_id'])
        snap=self.workflow.snapshot(self.source_id)
        self.assertEqual([current['id']],[t['id'] for t in snap['tasks']])
        self.assertEqual([],self.b.plan([source],snap,True)['operations'])
        flagged={**source,'_native_policy':{**source['_native_policy'],'flagged':True,'section':'QA'}}
        self.assertEqual([],self.b.plan([flagged],snap,True)['operations'])
        self.assertEqual('SERIES_CURRENT',series.rebind_next(self.workflow,source)['state'])
        self.assertEqual('NO_NEW_OCCURRENCE',series.observe_current(self.workflow,source)['state'])
        events=list(self.b.db.execute('SELECT value FROM series_events'))
        self.assertEqual(1,len(events));value=json.loads(events[0][0])
        self.assertEqual('2026-10-24T16:00:00Z',value['task']['due_date'])
        self.assertEqual(result['operation_id'],value['consumed_by']);self.assertEqual('Not Started',source['Status'])
        self.assertEqual(1,self.b.db.execute("SELECT count(*) FROM operations WHERE kind='series_rebind'").fetchone()[0])

    def test_completed_copy_keeps_millisecond_ordering(self):
        source,_,history=self.prepare_copy();history['completion_date']='2026-10-26T00:02:00.800Z'
        with self.assertRaisesRegex(Blocked,'timestamps'):series.observe_current(self.workflow,source)
        self.assertEqual(0,self.b.db.execute('SELECT count(*) FROM series_events').fetchone()[0])

    def test_copy_rejects_extra_unknown_or_multiple_history_objects(self):
        source,current,history=self.prepare_copy();extra={**history,'id':str(uuid.uuid4())}
        self.workflow.native_read=lambda request:{**request,'complete':True,'tasks':[current,history,extra]}
        with self.assertRaisesRegex(Blocked,'unique|unknown'):series.observe_current(self.workflow,source)
        extra['due_date']='2026-10-25T16:00:00Z'
        with self.assertRaisesRegex(Blocked,'unknown'):series.observe_current(self.workflow,source)

    def test_copy_rejects_native_business_and_start_date_drift(self):
        source,current,history=self.prepare_copy()
        for task,key,value in ((current,'location','new address'),(current,'external_id','new identity'),
            (current,'start_date','2026-10-26T15:59:59Z'),(current,'start_date',None),(history,'unknown_native_field','drift')):
            with self.subTest(key=key):
                old=task.get(key);task[key]=value
                with self.assertRaises(Blocked):series.observe_current(self.workflow,source)
                if old is None:task.pop(key)
                else:task[key]=old

    def test_copy_rejects_media_drift_and_source_concurrent_due(self):
        source,current,history=self.prepare_copy();old_reader=self.workflow.media_read
        self.workflow.media_read=lambda shortcut,identifier,task:{**old_reader(shortcut,identifier,task),'tags':['other']}
        with self.assertRaisesRegex(Blocked,'media'):series.observe_current(self.workflow,source)
        self.workflow.media_read=old_reader;source['date:Due:start']='2026-10-28'
        with self.assertRaisesRegex(Blocked,'Notion series schedule'):series.observe_current(self.workflow,source)

    def test_copy_cannot_reuse_an_event_from_an_earlier_pair_state(self):
        source,current,history=self.prepare_copy();series.observe_current(self.workflow,source)
        series.rebind_next(self.workflow,source)
        next_history={**current,'id':str(uuid.uuid4()),'completed':True,'completion_date':'2026-10-26T00:03:00.796Z',
            'modification_date':'2026-10-26T00:03:00.799Z','recurrence':[]}
        current.update(due_date='2026-10-28T16:00:00Z',allday_due_date='2026-10-28T16:00:00Z',
            start_date='2026-10-28T16:00:00Z',due_components={'year':2026,'month':10,'day':29,'timezone':'Asia/Shanghai'},
            modification_date=next_history['modification_date'])
        self.workflow.native_read=lambda request:{**request,'complete':True,'tasks':[history,next_history,current]}
        with self.assertRaisesRegex(Blocked,'exact unconsumed'):series.rebind_next(self.workflow,source)

    def test_advanced_series_stop_or_change_rule_never_resets_anchor_due(self):
        source,current,_=self.prepare_copy();series.observe_current(self.workflow,source);series.rebind_next(self.workflow,source)
        snap=self.workflow.snapshot(self.source_id)
        for rule in (None,{'frequency':'weekly','interval':1}):
            with self.subTest(rule=rule):
                changed={**source,'_native_policy':{'version':1,'recurrence':rule}}
                with self.assertRaisesRegex(Blocked,'current-period Due'):self.b.plan([changed],snap,True)
                self.assertEqual([],self.b.status()['pending'])
                stored=json.loads(self.b.db.execute('SELECT target FROM pairs').fetchone()[0])
                self.assertEqual(current['due_date'],stored['due_date'])
        # An explicit current-period Due resolves the ambiguity; the core does
        # not write a different native date while the UI handles the rule.
        changed={**source,'date:Due:start':'2026-10-27','_native_policy':{'version':1,'recurrence':None}}
        result=self.b.plan([changed],snap,True)
        from bridge import write_fields
        # Once the fixed fixture date is elapsed there need not be an alarm
        # effect at all. Either outcome must preserve the current native Due.
        if result['operations']:
            fields=write_fields(result['operations'][0]['desired'],current,self.b.config())
            self.assertNotIn('due_date',fields);self.assertNotIn('allday_due_date',fields)
        else:
            self.assertEqual(current['due_date'],json.loads(self.b.db.execute('SELECT target FROM pairs').fetchone()[0])['due_date'])

    def test_retiring_advanced_series_preserves_due_after_native_repeat_cleanup(self):
        source,current,_=self.prepare_copy();series.observe_current(self.workflow,source);series.rebind_next(self.workflow,source)
        current['recurrence']=[]
        self.b.db.execute('UPDATE pairs SET target=?',(encoded(current),))
        self.b.db.execute('INSERT OR REPLACE INTO native_pairs VALUES(?,?,?)',(self.source_id,current['id'],encoded({'recurrence':None})))
        snap=self.workflow.snapshot(self.source_id)
        for rule in (None,{'frequency':'weekly','interval':1}):
            changed={**source,'Status':'Done','_native_policy':{'version':1,'recurrence':rule}}
            result=self.b.plan([changed],snap,True)
            from bridge import write_fields
            fields=write_fields(result['operations'][0]['desired'],current,self.b.config())
            self.assertNotIn('due_date',fields);self.assertNotIn('allday_due_date',fields)
            self.b.cancel(result['operations'][0]['id'])
        result=self.b.plan([{**source,'Status':'Done'}],snap,True)
        from bridge import write_fields
        self.assertEqual({'completed':True},write_fields(result['operations'][0]['desired'],current,self.b.config()))

    def test_archived_advanced_series_clears_native_dates_after_repeat_cleanup(self):
        source,current,_=self.prepare_copy();series.observe_current(self.workflow,source);series.rebind_next(self.workflow,source)
        current['recurrence']=[]
        self.b.db.execute('UPDATE pairs SET target=?',(encoded(current),))
        snap=self.workflow.snapshot(self.source_id)
        result=self.b.plan([{**source,'Status':'Archived'}],snap,True)
        from bridge import write_fields
        fields=write_fields(result['operations'][0]['desired'],current,self.b.config())
        self.assertIsNone(fields['due_date']);self.assertIsNone(fields['allday_due_date'])
