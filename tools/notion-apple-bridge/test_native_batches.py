import copy
from datetime import datetime,timezone
import hashlib
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import patch

from bridge import Bridge,Blocked,encoded,sid
import native_features
import task_graph
import test_bridge


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name)
        self.b=Bridge(self.root/'registry.sqlite');self.a=str(uuid.uuid4());self.child=str(uuid.uuid4());self.ds=str(uuid.uuid4())
        self.c={'provider':'eventkit','source_ds':self.ds,'account_id':'a','list_id':'l','timezone':'Asia/Shanghai',
            'title_property':'Task name','active_statuses':['Not Started','In Progress'],'done_status':'Done','archived_status':'Archived',
            'managed_only':True,'source_ids':[self.a,self.child],'completion_timestamp_policy':'preserve'}
        self.b.initialize(self.c)
        self.url=lambda value:'https://app.notion.com/p/'+value.replace('-','')
        self.rows=[{'url':self.url(self.a),'Task name':'root','Status':'Done','Parent Task':[],'Subtasks':[self.url(self.child)]},
            {'url':self.url(self.child),'Task name':'child','Status':'Done','Parent Task':[self.url(self.a)],'Subtasks':[]}]
        self.schema={'url':'collection://'+self.ds,'schema':{k:{'type':'relation','dataSourceUrl':'collection://'+self.ds} for k in ('Parent Task','Subtasks')}}
        self.tasks={};self.snapshots={}
        for row in self.rows:
            self.r=row;task=test_bridge.Tests.task(self,row);task['completed']=False;key=sid(row['url'])
            self.tasks[key]=task
            self.b.db.execute('INSERT INTO pairs VALUES(?,?,?,?,0)',(key,task['id'],encoded({**row,'Status':'Not Started'}),encoded(task)))
        for row in self.rows:
            key=sid(row['url']);task=self.tasks[key]
            obs={'target_id':task['id'],'url':row['url'],'tags':[],'images':[],'complete':True,'evidence':'native read',
                 'observed_at':datetime.now(timezone.utc).isoformat(),'parent_count':int(key==self.child),
                 'parent_urls':[self.url(self.a)] if key==self.child else [],'child_count':int(key==self.a),
                 'child_urls':[self.url(self.child)] if key==self.a else []}
            self.snapshots[key]={**self.b.snapshot_request([key]),'complete':True,'tasks':[task],'media':{task['id']:obs}}

    def tearDown(self): self.b.db.close();self.tmp.cleanup()

    def evidence(self,properties,op=None,workspace=False):
        task=self.tasks[self.a]
        value={'provider':'cua','app':'com.apple.reminders','operation_id':op,
            'source_id':self.ds if workspace else self.a,'target_id':'l' if workspace else task['id'],
            'target_url':'list://l' if workspace else task['url'],'observed_at':datetime.now(timezone.utc).isoformat(),
            'properties':properties,'ax':'QA list' if workspace else 'URL '+task['url']}
        if workspace: value['list_name']='QA list'
        path=self.root/(str(uuid.uuid4())+'.json');raw=encoded(value).encode();path.write_bytes(raw)
        return {**value,'evidence_path':str(path),'sha256':hashlib.sha256(raw).hexdigest()}

    def test_complete_tree_is_verified_per_node_and_no_status_write_is_emitted(self):
        before=self.evidence({'completed':False})
        op=task_graph.cascade_plan(self.b,self.rows,self.schema,self.snapshots,'Parent Task','Subtasks',self.a,before)['operation']
        result=task_graph.cascade_apply(self.b,op['id'],self.rows,self.snapshots,self.evidence({'completed':False}))
        self.assertEqual('APPLE_UI_REQUIRED',result['state'])
        self.assertEqual(2,len(result['execution_request']['affected_ids']))
        for task in self.tasks.values(): task['completed']=True
        result=task_graph.cascade_settle(self.b,op['id'],self.rows,self.snapshots,self.evidence({'completed':True},op['id']))
        self.assertEqual('TREE_COMPLETED',result['state']);self.assertEqual([],self.b.status()['pending'])

    def test_partial_cascade_never_replays_or_acknowledges_other_nodes(self):
        op=task_graph.cascade_plan(self.b,self.rows,self.schema,self.snapshots,'Parent Task','Subtasks',self.a,self.evidence({'completed':False}))['operation']
        task_graph.cascade_apply(self.b,op['id'],self.rows,self.snapshots,self.evidence({'completed':False}))
        self.tasks[self.a]['completed']=True
        with self.assertRaises(Blocked): task_graph.cascade_settle(self.b,op['id'],self.rows,self.snapshots,self.evidence({'completed':True},op['id']))
        with self.assertRaises(Blocked): task_graph.cascade_apply(self.b,op['id'],self.rows,self.snapshots,self.evidence({'completed':True}))
        self.assertEqual('unknown',self.b.operation(op['id'])['state'])

    def test_native_parent_cannot_complete_unfinished_notion_children(self):
        self.rows[1]['Status']='Not Started'
        with self.assertRaises(Blocked): task_graph.cascade_plan(self.b,self.rows,self.schema,self.snapshots,'Parent Task','Subtasks',self.a,self.evidence({'completed':False}))

    def test_cascade_does_not_adopt_unrelated_raw_or_location_changes(self):
        op=task_graph.cascade_plan(self.b,self.rows,self.schema,self.snapshots,'Parent Task','Subtasks',self.a,self.evidence({'completed':False}))['operation']
        task_graph.cascade_apply(self.b,op['id'],self.rows,self.snapshots,self.evidence({'completed':False}))
        for task in self.tasks.values():task['completed']=True
        child=self.tasks[self.child];child['unknown_native_field']='drift'
        with self.assertRaisesRegex(Blocked,'protected'):task_graph.cascade_settle(self.b,op['id'],self.rows,self.snapshots,self.evidence({'completed':True},op['id']))
        del child['unknown_native_field']
        child['alarms']=[{'absolute':None,'relative':0,'geofence':{'title':'new location','latitude':1,'longitude':2,'radius':100,'proximity':1}}]
        with self.assertRaisesRegex(Blocked,'location'):task_graph.cascade_settle(self.b,op['id'],self.rows,self.snapshots,self.evidence({'completed':True},op['id']))
        self.assertEqual('unknown',self.b.operation(op['id'])['state'])

    def test_workspace_recipe_has_one_shot_execution_and_verified_evidence(self):
        spec={'kind':'smart_list','name':'未来七天','list_ids':['l'],'filters':{'next_days':7}}
        inventory={'lists':[{'id':'l','account_id':'a','name':'QA list'}]}
        with patch('bridge.native',return_value=inventory):
            op=native_features.workspace_prepare(self.b,spec,self.evidence({'configuration':{}},workspace=True))['operation']
            first=native_features.workspace_apply(self.b,op['id'],self.evidence({'configuration':{}},workspace=True))
            self.assertEqual('APPLE_UI_REQUIRED',first['state'])
            with self.assertRaises(Blocked): native_features.workspace_apply(self.b,op['id'],self.evidence({'configuration':{}},workspace=True))
            result=native_features.workspace_settle(self.b,op['id'],self.evidence({'configuration':spec},op['id'],True))
            self.assertEqual('NATIVE_CONFIGURATION_VERIFIED',result['state'])

    def test_workspace_duplicate_labels_do_not_prove_native_list_identity(self):
        inventory={'lists':[{'id':'l','account_id':'a','name':'QA list'},{'id':'other','account_id':'a','name':'QA list'}]}
        with patch('bridge.native',return_value=inventory):
            with self.assertRaisesRegex(Blocked,'ambiguous'):
                native_features.workspace_prepare(self.b,{'kind':'columns','name':'QA list'},self.evidence({'configuration':{}},workspace=True))
        self.assertEqual([],self.b.status()['pending'])


class TreeEdgeBindingTests(unittest.TestCase):
    setUp=BatchTests.setUp
    tearDown=BatchTests.tearDown

    def edge(self):
        return {'source_id':self.child,'target_id':self.tasks[self.child]['id'],
            'target_url':self.url(self.child),'field':'parent_url','before':None,'after':self.url(self.a)}

    def batch(self):
        snapshots=copy.deepcopy(self.snapshots)
        for key,snapshot in snapshots.items():
            snapshot['media'][self.tasks[key]['id']].update(parent_count=0,parent_urls=[],child_count=0,child_urls=[])
        model=task_graph.plan(self.b,self.rows,self.schema,snapshots,'Parent Task','Subtasks')
        return task_graph.register_batch(self.b,model)['batch_id']

    def operation(self,state='prepared',**overrides):
        identifier=str(uuid.uuid4());edge=self.edge();target=copy.deepcopy(self.tasks[self.child])
        target['_ui']={'properties':{'parent_url':None}}
        values={'source_id':self.child,'source':self.rows[1],
            'desired':{'fields':{'parent_url':edge['after']},'wanted':{'parent_url':edge['after']},'before':{'parent_url':None}},
            'target_before':target}
        values.update(overrides)
        self.b.db.execute('INSERT INTO operations(id,source_id,kind,source,desired,target_before,state,dispatched) VALUES(?,?,?,?,?,?,?,?)',
            (identifier,values['source_id'],'native_feature',encoded(values['source']),encoded(values['desired']),
             encoded(values['target_before']),state,int(state=='verified')))
        return identifier

    def test_historical_verified_operation_cannot_acknowledge_a_new_batch(self):
        old=self.operation('verified');batch=self.batch()
        with self.assertRaises(Blocked): task_graph.acknowledge(self.b,batch,0,old,self.observed_model())
        self.assertEqual({},json.loads(self.b.db.execute('SELECT progress FROM tree_batches WHERE id=?',(batch,)).fetchone()[0]))

    def test_legacy_batch_without_binding_metadata_cannot_be_inferred(self):
        old=self.operation('verified');batch=self.batch()
        self.b.db.execute('UPDATE tree_batches SET plan=? WHERE id=?',(encoded({'operations':[self.edge()]}),batch))
        with self.assertRaises(Blocked): task_graph.acknowledge(self.b,batch,0,old,self.observed_model())

    def bound_operation(self,batch,index=0,**overrides):
        with self.b.transaction():
            op=self.operation(**overrides)
            task_graph.bind_edge(self.b,op,batch,index)
        return op

    def verify(self,op):
        self.b.db.execute("UPDATE operations SET state='verified',dispatched=1,receipt=? WHERE id=?",
            (encoded({'issued_at':datetime.now(timezone.utc).isoformat()}),op))

    def observed_model(self):
        for key,snapshot in self.snapshots.items():
            snapshot['media'][self.tasks[key]['id']]['observed_at']=datetime.now(timezone.utc).isoformat()
        return task_graph.plan(self.b,self.rows,self.schema,self.snapshots,'Parent Task','Subtasks')

    def evidence(self,parent,op=None):
        task=self.tasks[self.child]
        value={'provider':'cua','app':'com.apple.reminders','operation_id':op,'source_id':self.child,
            'target_id':task['id'],'target_url':task['url'],'observed_at':datetime.now(timezone.utc).isoformat(),
            'properties':{'parent_url':parent},'ax':'URL '+task['url']}
        path=self.root/(str(uuid.uuid4())+'.json');raw=encoded(value).encode();path.write_bytes(raw)
        return {**value,'evidence_path':str(path),'sha256':hashlib.sha256(raw).hexdigest()}

    def set_native_parent(self,parent):
        for key,snapshot in self.snapshots.items():
            observation=snapshot['media'][self.tasks[key]['id']]
            parents=[parent] if key==self.child and parent else []
            children=[self.url(self.child)] if key==self.a and parent else []
            observation.update(parent_count=len(parents),parent_urls=parents,child_count=len(children),
                child_urls=children,observed_at=datetime.now(timezone.utc).isoformat())

    def test_ui_after_without_independent_parent_effect_stays_unknown(self):
        self.set_native_parent(None);batch=self.batch();snapshot=self.snapshots[self.child]
        op=native_features.plan(SimpleNamespace(b=self.b),self.rows[1],snapshot,self.evidence(None),
            {'parent_url':self.url(self.a)},tree_binding={'batch_id':batch,'index':0})
        native_features.apply(self.b,op,self.rows[1],snapshot,self.evidence(None))
        self.set_native_parent(None)
        with self.assertRaises(Blocked):
            native_features.settle(self.b,self.b.operation(op['id']),self.rows[1],snapshot,self.evidence(self.url(self.a),op['id']))
        self.assertEqual('unknown',self.b.operation(op['id'])['state'])

    def test_tree_sync_reuses_existing_batch_and_never_reissues_unknown_edge(self):
        import tree_sync
        self.set_native_parent(None)
        batch = self.batch()
        self.rows[0]['Status'] = 'Not Started'
        self.tasks[self.child]['completed'] = True
        self.b.db.execute('UPDATE pairs SET target=? WHERE source_id=?',
                          (encoded(self.tasks[self.child]), self.child))

        def advance():
            return tree_sync.advance(SimpleNamespace(b=self.b), self.rows, self.snapshots,
                                     self.observed_model(), batch)

        first = advance()
        self.assertEqual('APPLE_UI_REQUIRED', first['state'])
        self.assertEqual(self.tasks[self.a]['id'], first['parent_target']['id'])
        op = first['execution_request']['operation_id']
        with self.assertRaises(Blocked):
            tree_sync.advance(SimpleNamespace(b=self.b), self.rows, self.snapshots, self.observed_model())
        self.assertEqual('unknown', self.b.operation(op)['state'])
        self.set_native_parent(self.url(self.a))
        self.tasks[self.child]['completed'] = False
        with self.assertRaisesRegex(Blocked, 'reopening'):
            advance()
        self.tasks[self.child]['completed'] = True
        self.assertEqual('TREE_BATCH_COMPLETE',
                         tree_sync.advance(SimpleNamespace(b=self.b), self.rows, self.snapshots, self.observed_model())['state'])
        self.assertEqual('TREE_BATCH_COMPLETE', advance()['state'])
        self.assertEqual([], self.b.status()['pending'])

    def test_tree_sync_checks_parent_identity_and_completion_before_handoff(self):
        import tree_sync
        self.set_native_parent(None)
        self.rows[0]['Status'] = 'Not Started'
        self.rows[1]['Status'] = 'Not Started'
        batch = self.batch()
        root = self.tasks[self.a]
        media = self.snapshots[self.a]['media'][root['id']]
        media['url'] = ''
        with self.assertRaisesRegex(Blocked, 'visible Notion URL'):
            tree_sync.advance(SimpleNamespace(b=self.b), self.rows, self.snapshots, self.observed_model(), batch)
        media['url'] = root['url']
        root['completed'] = True
        result = tree_sync.advance(SimpleNamespace(b=self.b), self.rows, self.snapshots, self.observed_model(), batch)
        self.assertEqual('BLOCKED', result['state'])
        self.assertIn('completed Apple parent', result['reason'])
        self.assertEqual([], self.b.status()['pending'])

    def test_tree_sync_verifies_one_edge_and_issues_next_using_same_snapshot(self):
        import tree_sync
        self.set_native_parent(None)
        for row in self.rows:
            row['Status'] = 'Not Started'
        second = str(uuid.uuid4())
        row = {**self.rows[1], 'url': self.url(second), 'Task name': 'second child'}
        self.rows.append(row)
        self.rows[0]['Subtasks'].append(row['url'])
        self.c['source_ids'].append(second)
        self.b.db.execute('UPDATE config SET value=?', (encoded(self.c),))
        task = test_bridge.Tests.task(self, row)
        self.tasks[second] = task
        self.b.db.execute('INSERT INTO pairs VALUES(?,?,?,?,0)', (second, task['id'], encoded(row), encoded(task)))
        child_observation = self.snapshots[self.child]['media'][self.tasks[self.child]['id']]
        self.snapshots[second] = {**self.b.snapshot_request([second]), 'complete': True, 'tasks': [task],
                                  'media': {task['id']: {**child_observation, 'target_id': task['id'], 'url': task['url']}}}
        batch = self.batch()
        workflow = SimpleNamespace(b=self.b)
        first = tree_sync.advance(workflow, self.rows, self.snapshots, self.observed_model(), batch)
        self.assertEqual('APPLE_UI_REQUIRED', first['state'])
        request = first['execution_request']
        child_id = request['source_id']
        self.snapshots[child_id]['media'][request['target_id']].update(parent_count=1, parent_urls=[self.url(self.a)])
        self.snapshots[self.a]['media'][self.tasks[self.a]['id']].update(child_count=1, child_urls=[self.url(child_id)])

        next_edge = tree_sync.advance(workflow, self.rows, self.snapshots, self.observed_model(), batch)
        self.assertEqual('APPLE_UI_REQUIRED', next_edge['state'])
        self.assertEqual({'0': request['operation_id']}, next_edge['verified'])
        self.assertNotEqual(child_id, next_edge['execution_request']['source_id'])
        self.assertEqual('verified', self.b.operation(request['operation_id'])['state'])

    def test_final_ack_requires_independent_whole_tree_readback(self):
        batch=self.batch();op=self.bound_operation(batch);self.verify(op)
        with self.assertRaises(Blocked): task_graph.acknowledge(self.b,batch,0,op)
        self.assertEqual({},json.loads(self.b.db.execute('SELECT progress FROM tree_batches WHERE id=?',(batch,)).fetchone()[0]))

    def test_native_plan_binds_atomically_then_verified_edge_can_be_acknowledged(self):
        self.set_native_parent(None);batch=self.batch();workflow=SimpleNamespace(b=self.b);snapshot=self.snapshots[self.child]
        count=self.b.db.execute('SELECT count(*) FROM operations').fetchone()[0]
        with self.assertRaises(Blocked):
            native_features.plan(workflow,self.rows[1],snapshot,self.evidence(None),{'parent_url':self.url(self.a)},
                tree_binding={'batch_id':batch,'index':1})
        self.assertEqual(count,self.b.db.execute('SELECT count(*) FROM operations').fetchone()[0])
        op=native_features.plan(workflow,self.rows[1],snapshot,self.evidence(None),{'parent_url':self.url(self.a)},
            tree_binding={'batch_id':batch,'index':0})
        self.assertEqual(batch,op['desired']['tree_binding']['batch_id'])
        native_features.apply(self.b,op,self.rows[1],snapshot,self.evidence(None))
        self.set_native_parent(self.url(self.a))
        native_features.settle(self.b,self.b.operation(op['id']),self.rows[1],snapshot,self.evidence(self.url(self.a),op['id']))
        self.assertEqual('TREE_BATCH_COMPLETE',task_graph.acknowledge(self.b,batch,0,op['id'],self.observed_model())['state'])

    def test_only_bound_operation_can_acknowledge_and_repeated_ack_is_idempotent(self):
        batch=self.batch();op=self.bound_operation(batch);self.verify(op)
        observed=self.observed_model();first=task_graph.acknowledge(self.b,batch,0,op,observed)
        self.assertEqual('TREE_BATCH_COMPLETE',first['state'])
        self.assertEqual({'0':op},first['verified'])
        self.assertEqual(first,task_graph.acknowledge(self.b,batch,0,op,observed))
        replacement=self.operation('verified')
        with self.assertRaises(Blocked): task_graph.acknowledge(self.b,batch,0,replacement,observed)
        other=self.batch()
        with self.assertRaises(Blocked): task_graph.acknowledge(self.b,other,0,op,observed)

    def test_whole_tree_ack_rejects_flat_subset_target_drift_and_stale_observations(self):
        batch=self.batch();op=self.bound_operation(batch);self.verify(op)
        complete=self.observed_model()
        changed_target=copy.deepcopy(complete);changed_target['targets'][self.a]['id']='different-root'
        subset=copy.deepcopy(complete)
        for field in ('targets','actual','observed_at'): subset[field].pop(self.a)
        changed_goal=copy.deepcopy(complete);changed_goal['model']['parents'][self.child]=None
        old=copy.deepcopy(complete);old['observed_at'][self.a]='2000-01-01T00:00:00Z'
        missing=copy.deepcopy(complete);missing.pop('observed_at')
        self.set_native_parent(None);flat=self.observed_model()
        for model in (flat,subset,changed_target,changed_goal,old,missing):
            with self.subTest(model=model):
                with self.assertRaises(Blocked): task_graph.acknowledge(self.b,batch,0,op,model)
        self.assertEqual({},json.loads(self.b.db.execute('SELECT progress FROM tree_batches WHERE id=?',(batch,)).fetchone()[0]))

    def test_parent_removal_requires_independent_zero_parent_readback(self):
        snapshot=self.snapshots[self.child]
        op=native_features.plan(SimpleNamespace(b=self.b),self.rows[1],snapshot,self.evidence(self.url(self.a)),{'parent_url':None})
        native_features.apply(self.b,op,self.rows[1],snapshot,self.evidence(self.url(self.a)))
        self.set_native_parent(self.url(self.a))
        with self.assertRaises(Blocked):
            native_features.settle(self.b,self.b.operation(op['id']),self.rows[1],snapshot,self.evidence(None,op['id']))
        self.set_native_parent(None)
        self.assertEqual('verified',native_features.settle(self.b,self.b.operation(op['id']),self.rows[1],snapshot,self.evidence(None,op['id']))['state'])

    def test_parent_settle_rejects_stale_mismatched_counts_and_changed_children(self):
        self.set_native_parent(None);snapshot=self.snapshots[self.child]
        op=native_features.plan(SimpleNamespace(b=self.b),self.rows[1],snapshot,self.evidence(None),{'parent_url':self.url(self.a)})
        native_features.apply(self.b,op,self.rows[1],snapshot,self.evidence(None))
        self.set_native_parent(self.url(self.a));good=copy.deepcopy(snapshot['media'][self.tasks[self.child]['id']])
        for changes in ({'observed_at':'2000-01-01T00:00:00Z'},{'parent_count':0},{'parent_urls':[]},
            {'child_count':1,'child_urls':[self.url(self.a)]}):
            snapshot['media'][self.tasks[self.child]['id']]={**good,**changes}
            with self.subTest(changes=changes):
                with self.assertRaises(Blocked):
                    native_features.settle(self.b,self.b.operation(op['id']),self.rows[1],snapshot,self.evidence(self.url(self.a),op['id']))
        self.assertEqual('unknown',self.b.operation(op['id'])['state'])

    def test_partial_batch_stays_pending_and_final_ack_rechecks_previously_verified_edges(self):
        second=str(uuid.uuid4());row={**self.rows[1],'url':self.url(second),'Task name':'second child'}
        self.rows.append(row);self.rows[0]['Subtasks'].append(row['url'])
        self.c['source_ids'].append(second);self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        task=test_bridge.Tests.task(self,row);self.tasks[second]=task
        self.b.db.execute('INSERT INTO pairs VALUES(?,?,?,?,0)',(second,task['id'],encoded(row),encoded(task)))
        observation={**self.snapshots[self.child]['media'][self.tasks[self.child]['id']],
            'target_id':task['id'],'url':row['url'],'parent_count':0,'parent_urls':[]}
        self.snapshots[second]={**self.b.snapshot_request([second]),'complete':True,'tasks':[task],'media':{task['id']:observation}}
        batch=self.batch();saved=json.loads(self.b.db.execute('SELECT plan FROM tree_batches WHERE id=?',(batch,)).fetchone()[0])
        indices={edge['source_id']:index for index,edge in enumerate(saved['operations'])}
        first=self.bound_operation(batch,indices[self.child]);self.verify(first)
        partial=task_graph.acknowledge(self.b,batch,indices[self.child],first,self.observed_model())
        self.assertEqual('TREE_BATCH_PENDING',partial['state'])
        before={**task,'_ui':{'properties':{'parent_url':None}}}
        last=self.bound_operation(batch,indices[second],source_id=second,source=row,target_before=before);self.verify(last)
        child_obs=self.snapshots[self.child]['media'][self.tasks[self.child]['id']]
        root_obs=self.snapshots[self.a]['media'][self.tasks[self.a]['id']]
        observation.update(parent_count=1,parent_urls=[self.url(self.a)])
        child_obs.update(parent_count=0,parent_urls=[])
        root_obs.update(child_count=1,child_urls=[self.url(second)])
        with self.assertRaises(Blocked): task_graph.acknowledge(self.b,batch,indices[second],last,self.observed_model())
        child_obs.update(parent_count=1,parent_urls=[self.url(self.a)])
        root_obs.update(child_count=2,child_urls=[self.url(self.child),self.url(second)])
        complete=task_graph.acknowledge(self.b,batch,indices[second],last,self.observed_model())
        self.assertEqual('TREE_BATCH_COMPLETE',complete['state']);self.assertEqual(2,len(complete['verified']))

    def test_binding_requires_transaction_and_unissued_operation(self):
        batch=self.batch();op=self.operation()
        with self.assertRaises(Blocked): task_graph.bind_edge(self.b,op,batch,0)
        self.verify(op)
        with self.b.transaction():
            with self.assertRaises(Blocked): task_graph.bind_edge(self.b,op,batch,0)

    def test_failed_binding_rolls_back_new_operation(self):
        batch=self.batch();count=self.b.db.execute('SELECT count(*) FROM operations').fetchone()[0]
        with self.assertRaises(Blocked):
            with self.b.transaction():
                op=self.operation(source_id=self.a)
                task_graph.bind_edge(self.b,op,batch,0)
        self.assertEqual(count,self.b.db.execute('SELECT count(*) FROM operations').fetchone()[0])
        self.assertEqual({},json.loads(self.b.db.execute('SELECT plan FROM tree_batches WHERE id=?',(batch,)).fetchone()[0])['edge_bindings'])

    def test_bound_operation_cannot_be_moved_to_another_batch_or_replaced(self):
        first=self.batch();second=self.batch();op=self.bound_operation(first)
        with self.b.transaction():
            with self.assertRaises(Blocked): task_graph.bind_edge(self.b,op,second,0)
        self.verify(op)
        with self.assertRaises(Blocked):
            with self.b.transaction():
                other=self.operation()
                task_graph.bind_edge(self.b,other,first,0)

    def test_legacy_batch_cannot_bind_a_new_operation(self):
        batch=self.batch()
        self.b.db.execute('UPDATE tree_batches SET plan=? WHERE id=?',(encoded({'operations':[self.edge()]}),batch))
        with self.assertRaises(Blocked): self.bound_operation(batch)

    def test_acknowledgement_rechecks_edge_identity_fields_before_and_binding(self):
        batch=self.batch();op=self.bound_operation(batch);self.verify(op)
        original=self.b.operation(op)
        edits=[('source_id',self.a),('source',{**original['source'],'url':self.url(self.a)}),
            ('target_before',{**original['target_before'],'id':'another'}),
            ('target_before',{**original['target_before'],'url':self.url(self.a)}),
            ('desired',{**original['desired'],'fields':{'parent_url':self.url(self.a),'flagged':True}}),
            ('desired',{**original['desired'],'fields':{'parent_url':None}}),
            ('desired',{**original['desired'],'before':{}}),
            ('desired',{**original['desired'],'before':{'parent_url':self.url(self.a)}}),
            ('desired',{**original['desired'],'tree_binding':{**original['desired']['tree_binding'],'index':1}})]
        for key,value in edits:
            with self.subTest(key=key,value=value):
                self.b.db.execute('UPDATE operations SET '+key+'=? WHERE id=?',(value if key=='source_id' else encoded(value),op))
                with self.assertRaises(Blocked): task_graph.acknowledge(self.b,batch,0,op,self.observed_model())
                self.b.db.execute('UPDATE operations SET '+key+'=? WHERE id=?',(original[key] if key=='source_id' else encoded(original[key]),op))
        stored=json.loads(self.b.db.execute('SELECT plan FROM tree_batches WHERE id=?',(batch,)).fetchone()[0])
        stored['operations'][0]['before']=self.url(self.a)
        self.b.db.execute('UPDATE tree_batches SET plan=? WHERE id=?',(encoded(stored),batch))
        with self.assertRaises(Blocked): task_graph.acknowledge(self.b,batch,0,op,self.observed_model())
