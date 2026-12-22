"""Recovery must preserve the issued intent, and reject any unproven partial effect."""
import copy
from datetime import datetime, timezone
import json
import unittest
import uuid

from bridge import Blocked, encoded, normalized, observed
import native_result
import test_workflow


class CompletedHistoryTests(unittest.TestCase):
    setUp = test_workflow.WorkflowTests.setUp
    tearDown = test_workflow.WorkflowTests.tearDown
    page = test_workflow.WorkflowTests.page
    native = test_workflow.WorkflowTests.native
    read_media = test_workflow.WorkflowTests.read_media
    write_media = test_workflow.WorkflowTests.write_media
    finish = test_workflow.WorkflowTests.finish

    def legacy_operation(self, limited=False):
        self.properties.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0})
        self.finish()
        schema=None
        if limited:
            import test_reconciliation
            self.c['sync_mode']='limited'
            self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
            schema=test_reconciliation.LimitedSyncTests.schema(self)
        self.target['completed']=True
        pending=self.workflow.plan(self.page(),schema=schema)['operation']['id']
        self.workflow.apply(self.page(),pending,schema=schema)
        self.properties['Status']='Done'
        self.finish(self.workflow.settle(self.page(),pending,schema=schema))
        before=copy.deepcopy(self.target)
        desired={**normalized(before,self.c),'due_kind':'day','due':None,
                 'body':'legacy summary','reminder':None,'reminders':[]}
        source,_=self.workflow._source(self.page())
        identifier=str(uuid.uuid4())
        request={'operation_id':identifier,'action':'update','provider':'eventkit',
                 'account_id':'a','list_id':'l','id':before['id'],'expected':before,
                 'desired':{'body':'legacy summary','remind_me_date':None},
                 'preserve_native_features':False}
        self.target['body']='legacy summary'
        self.target['modification_date']=datetime.now(timezone.utc).isoformat()
        receipt={**native_result.manifest(request),'native_request_fields':request['desired'],
                 'issued_at':'2000-01-01T00:00:00+00:00','native_result':copy.deepcopy(self.target)}
        self.b.db.execute("INSERT INTO operations VALUES(?,?,?,?,?,?,?,1,?)",
            (identifier,self.source_id,'target_update',encoded(source),encoded(desired),encoded(before),
             'sent',encoded(receipt)))
        stop={'execution_stopped':True,'stop_evidence':'synchronous adapter returned normally',
              'stopped_at':datetime.now(timezone.utc).isoformat()}
        return identifier,stop

    def test_partial_effect_is_superseded_without_replay_or_mutating_original_intent(self):
        import terminal_history
        identifier,stop=self.legacy_operation();old=self.b.operation(identifier)
        common=self.b.db.execute('SELECT value FROM sync_common').fetchall()
        result=terminal_history.resolve(self.workflow,self.page(),identifier,stop)
        self.assertEqual('SUPERSEDED',result['state'])
        new=self.b.operation(identifier)
        for key in ('source','desired','target_before','dispatched'):
            self.assertEqual(old[key],new[key])
        self.assertEqual('superseded',new['state'])
        self.assertEqual(json.loads(old['receipt'])['native_result'],json.loads(new['receipt'])['native_result'])
        self.assertTrue(self.target['completed']);self.assertEqual('legacy summary',self.target['body'])
        self.assertEqual('2099-05-01T01:00:00+00:00',self.target['remind_me_date'])
        self.assertEqual(common,self.b.db.execute('SELECT value FROM sync_common').fetchall())
        self.assertEqual([],self.b.status()['pending'])
        self.assertEqual('SYNCED',self.workflow.plan(self.page())['state'])
        with self.assertRaises(Blocked):terminal_history.resolve(self.workflow,self.page(),identifier,stop)
        with self.assertRaises(Blocked):self.b.dispatch(identifier)

    def test_unknown_result_never_becomes_success(self):
        import terminal_history
        identifier,stop=self.legacy_operation()
        self.b.db.execute("UPDATE operations SET receipt='{}' WHERE id=?",(identifier,))
        with self.assertRaises(Blocked):terminal_history.resolve(self.workflow,self.page(),identifier,stop)
        self.assertEqual('sent',self.b.operation(identifier)['state'])

    def test_limited_completion_proof_can_resolve_but_other_groups_cannot(self):
        import terminal_history
        identifier,stop=self.legacy_operation(limited=True)
        row=self.b.db.execute("SELECT id,desired FROM operations WHERE kind='notion_update' AND state='verified'").fetchone()
        original=json.loads(row['desired']);invalid={**original,'groups':['title']}
        self.b.db.execute('UPDATE operations SET desired=? WHERE id=?',(encoded(invalid),row['id']))
        with self.assertRaises(Blocked):terminal_history.resolve(self.workflow,self.page(),identifier,stop)
        self.b.db.execute('UPDATE operations SET desired=? WHERE id=?',(encoded(original),row['id']))
        self.assertEqual('SUPERSEDED',terminal_history.resolve(self.workflow,self.page(),identifier,stop)['state'])

    def test_completed_shared_baseline_is_required_before_recovery(self):
        import terminal_history
        identifier,stop=self.legacy_operation()
        row=self.b.db.execute('SELECT value FROM sync_common WHERE source_id=?',(self.source_id,)).fetchone()
        value=json.loads(row['value']);value['source']['completion']='Not Started'
        self.b.db.execute('UPDATE sync_common SET value=? WHERE source_id=?',(encoded(value),self.source_id))
        with self.assertRaises(Blocked):terminal_history.resolve(self.workflow,self.page(),identifier,stop)
        self.assertEqual('sent',self.b.operation(identifier)['state'])

    def test_legacy_source_accepts_only_missing_derived_summary_and_empty_relationships(self):
        from terminal_history import paired_source_matches
        previous={'Status':'Not Started','_body_hash':'same-body','Task name':'task'}
        current={**previous,'Status':'Done','_task_summary':['original text'],
                 'Parent Task':[],'Subtasks':[],'_parent_task':None,'_child_tasks':[]}
        self.assertTrue(paired_source_matches(previous,current))
        self.assertFalse(paired_source_matches(previous,{**current,'_body_hash':'changed'}))
        self.assertFalse(paired_source_matches(previous,{**current,'Subtasks':['unexpected-child']}))
        self.assertFalse(paired_source_matches({**previous,'_task_summary':['older']},current))

    def test_changed_source_or_target_blocks_recovery(self):
        import terminal_history
        identifier,stop=self.legacy_operation()
        self.properties['Task name']='concurrent edit'
        with self.assertRaises(Blocked):terminal_history.resolve(self.workflow,self.page(),identifier,stop)
        self.properties['Task name']='task'
        self.target['body']='unrelated personal edit'
        with self.assertRaises(Blocked):terminal_history.resolve(self.workflow,self.page(),identifier,stop)
        self.assertEqual('sent',self.b.operation(identifier)['state'])

    def test_media_drift_and_missing_stop_block_recovery(self):
        import terminal_history
        identifier,stop=self.legacy_operation()
        self.tags=['教师端']
        with self.assertRaises(Blocked):terminal_history.resolve(self.workflow,self.page(),identifier,stop)
        self.tags=[]
        with self.assertRaises(Blocked):terminal_history.resolve(self.workflow,self.page(),identifier,{})
        self.assertEqual('sent',self.b.operation(identifier)['state'])
