import copy
import unittest
from bridge import Blocked
import role_structure


class StructureBoundaryTests(unittest.TestCase):
    def frame(self):
        url='https://app.notion.com/p/'+'1'*32
        tasks=[{'id':i,'url':url,'account_id':'a','list_id':'l'} for i in ('main','prep')]
        media={i:{'target_id':i,'url':url,'tags':[],'images':[], 'parent_count':int(i=='prep'),'parent_urls':[url] if i=='prep' else [],'child_count':int(i=='main'),'child_urls':[url] if i=='main' else [],'complete':True,'observed_at':'2026-10-28T00:00:00+00:00','evidence':'independent'} for i in ('main','prep')}
        return {'tasks':tasks,'media':media}

    def test_exact_bidirectional_registered_frame(self):
        self.assertEqual('nested',role_structure.topology(self.frame(),'main','prep'))

    def test_url_alone_never_proves_role_edge(self):
        for change in ('third','opaque','count','missing','account','list'):
            raw=self.frame()
            if change=='third':raw['tasks'].append({**raw['tasks'][1],'id':'third'})
            if change=='opaque':raw['media']['main']['child_urls']=[]
            if change=='count':raw['media']['main']['child_count']=2
            if change=='missing':raw['media']['prep']['parent_count']=0;raw['media']['prep']['parent_urls']=[]
            if change in ('account','list'):raw['tasks'][1][change+'_id']='other'
            with self.subTest(change=change),self.assertRaises(Blocked):role_structure.topology(raw,'main','prep')

    def test_business_and_recurrence_are_never_nested(self):
        self.assertEqual('nested',role_structure.expected({'_parent_task':None,'_child_tasks':[]}))
        self.assertEqual('flat',role_structure.expected({}))
        for source in ({'_parent_task':'x'},{'_child_tasks':['x']},{'_native_policy':{'recurrence':{'frequency':'daily'}}}):
            self.assertEqual('flat',role_structure.expected(source))

import test_reminder_roles
import json
from pathlib import Path
from unittest.mock import patch


class StructureIntegrationTests(unittest.TestCase):
    setUp=test_reminder_roles.RoleTests.setUp
    tearDown=test_reminder_roles.RoleTests.tearDown
    page=test_reminder_roles.RoleTests.page
    native=test_reminder_roles.RoleTests.native
    read_media=test_reminder_roles.RoleTests.read_media
    write_media=test_reminder_roles.RoleTests.write_media
    finish=test_reminder_roles.RoleTests.finish
    role=test_reminder_roles.RoleTests.role
    structure_ui=test_reminder_roles.RoleTests.structure_ui

    def legacy_flat(self):
        with patch('role_structure.plan',return_value=None):self.finish()
        return set(self.tasks)

    def test_legacy_migration_keeps_ids_and_common_and_records_physical_frames(self):
        ids=self.legacy_flat();common=self.b.db.execute('SELECT value FROM sync_common').fetchone()[0]
        result=self.workflow.plan(self.page());op=result['operation']['id']
        self.assertEqual(role_structure.KIND,result['operation']['kind'])
        source,_=self.workflow._source(self.page());self.workflow.apply(self.page(),op)
        evidence=self.structure_ui(op)
        role_structure.settle(self.workflow,self.b.operation(op),source,evidence)
        self.assertEqual(common,self.b.db.execute('SELECT value FROM sync_common').fetchone()[0])
        self.assertEqual(ids,set(self.tasks));self.assertEqual('nested',role_structure.topology(self.workflow.raw_snapshot(self.source_id),self.target['id'],self.role()['id']))
        self.assertEqual(0,self.workflow.snapshot(self.source_id)['media'][self.target['id']]['child_count'])
        self.assertEqual('SYNCED',self.workflow.plan(self.page())['state'])

    def test_unknown_no_replay_missing_or_stale_evidence_stays_unknown(self):
        self.legacy_flat();result=self.workflow.plan(self.page());op=result['operation']['id']
        self.workflow.apply(self.page(),op)
        with self.assertRaises(Blocked):self.workflow.apply(self.page(),op)
        with self.assertRaises(Blocked):self.workflow.settle(self.page(),op)
        evidence=self.structure_ui(op);self.role()['priority']=1
        with self.assertRaises(Blocked):self.workflow.settle(self.page(),op,native_observation=evidence)
        self.assertEqual('unknown',self.b.operation(op)['state'])

    def test_url_only_ax_is_not_full_role_evidence(self):
        self.legacy_flat();op=self.workflow.plan(self.page())['operation']['id'];self.workflow.apply(self.page(),op)
        path=self.root/'url-only.txt';path.write_text(self.properties['url'])
        with self.assertRaisesRegex(Blocked,'complete role details'):
            role_structure.record_observation(self.workflow,{'operation_id':op,'main_ax_path':str(path),'preparation_ax_path':str(path)})

    def test_detach_precedes_source_tree_check(self):
        self.finish();source,_=self.workflow._source(self.page());source['_parent_task']='2'*32
        with patch.object(self.workflow,'_source',return_value=(source,self.source_id)):
            result=self.workflow.plan(self.page())
            self.assertEqual('flat',result['operation']['desired']['mode'])
            self.assertEqual(role_structure.KIND,result['operation']['kind'])
            op=result['operation']['id'];self.workflow.apply(self.page(),op)
            evidence=self.structure_ui(op)
            role_structure.settle(self.workflow,self.b.operation(op),source,evidence)
        raw=self.workflow.raw_snapshot(self.source_id)
        self.assertEqual('flat',role_structure.topology(raw,self.target['id'],self.role()['id']))

    def test_native_business_edge_blocks_attach_until_removed(self):
        self.legacy_flat();self.native_media[self.target['id']].update(parent_count=1,parent_urls=['https://app.notion.com/p/'+'2'*32],child_count=0,child_urls=[])
        source,_=self.workflow._source(self.page())
        self.assertIsNone(role_structure.plan(self.workflow,source,self.workflow.raw_snapshot(self.source_id)))
        self.assertEqual([],self.b.status()['pending'])

    def test_cascade_main_and_prep_completion_accepts_only_old_alarm_reduction(self):
        self.finish();role=self.role()
        for task in (self.target,role):task.update(completed=True,completion_date='2099-01-01T00:00:00+00:00',alarms=[],remind_me_date=None)
        from test_workflow import legacy_completion_plan
        result=legacy_completion_plan(self);self.assertEqual('notion_complete',result['operation']['kind'])
        op=result['operation']['id'];self.workflow.apply(self.page(),op);self.properties['Status']='Done'
        self.finish(self.workflow.settle(self.page(),op))
        self.assertTrue(role['completed']);self.assertEqual([],role['alarms']);self.assertEqual([],self.b.status()['pending'])

    def test_cascade_rejects_new_alarm_or_remind_me_date(self):
        for field in ('alarms','remind_me_date'):
            self.tearDown();self.setUp();self.finish();role=self.role();self.target['completed']=True;role['completed']=True
            role[field]=[{'absolute':'2099-05-04T00:00:00+00:00','relative':0}] if field=='alarms' else '2099-05-04T00:00:00+00:00'
            with self.subTest(field=field),self.assertRaises(Blocked):self.workflow.plan(self.page())

    def test_raw_edge_drift_blocks_apply_of_unrelated_operation(self):
        self.finish();self.properties['Task name']='changed';op=self.workflow.plan(self.page())['operation']['id']
        self.native_media[self.target['id']]['child_count']=2
        with self.assertRaises(Blocked):self.workflow.apply(self.page(),op)
        self.assertEqual('prepared',self.b.operation(op)['state'])

    def test_return_from_business_tree_requires_whole_tree_evidence(self):
        self.finish();source,_=self.workflow._source(self.page());source['_parent_task']='2'*32
        with patch.object(self.workflow,'_source',return_value=(source,self.source_id)):
            op=self.workflow.plan(self.page())['operation']['id'];self.workflow.apply(self.page(),op)
            evidence=self.structure_ui(op);role_structure.settle(self.workflow,self.b.operation(op),source,evidence)
        ordinary,_=self.workflow._source(self.page())
        with self.assertRaisesRegex(Blocked,'whole-tree'):
            role_structure.plan(self.workflow,ordinary,self.workflow.raw_snapshot(self.source_id))

    def test_completed_main_cannot_introduce_new_alarm(self):
        self.finish();self.target.update(completed=True,alarms=[{'absolute':'2099-05-04T00:00:00+00:00','relative':0}],remind_me_date='2099-05-04T00:00:00+00:00')
        with self.assertRaises(Blocked):self.workflow.plan(self.page())

    def test_detach_rejects_unintended_main_business_edge(self):
        self.finish();source,_=self.workflow._source(self.page());source['_parent_task']='2'*32
        with patch.object(self.workflow,'_source',return_value=(source,self.source_id)):
            op=self.workflow.plan(self.page())['operation']['id'];self.workflow.apply(self.page(),op)
            self.structure_ui(op)
            self.native_media[self.target['id']].update(parent_count=1,parent_urls=['https://app.notion.com/p/'+'3'*32])
            request={'operation_id':op,'main_ax_path':str(self.root/'main.ax.txt'),'preparation_ax_path':str(self.root/'preparation.ax.txt')}
            evidence=role_structure.record_observation(self.workflow,request)['native_observation']
            with self.assertRaisesRegex(Blocked,'exact intended hierarchy'):
                role_structure.settle(self.workflow,self.b.operation(op),source,evidence)
        self.assertEqual('unknown',self.b.operation(op)['state'])


    def test_single_node_tree_proof_cannot_omit_previous_business_parent(self):
        import task_graph
        self.finish();source,_=self.workflow._source(self.page());source['_parent_task']='2'*32
        with patch.object(self.workflow,'_source',return_value=(source,self.source_id)):
            op=self.workflow.plan(self.page())['operation']['id'];self.workflow.apply(self.page(),op)
            evidence=self.structure_ui(op);role_structure.settle(self.workflow,self.b.operation(op),source,evidence)
        ordinary,_=self.workflow._source(self.page())
        schema={'url':'collection://'+self.c['source_ds'],'schema':{k:{'type':'relation','dataSourceUrl':'collection://'+self.c['source_ds']} for k in ('Parent Task','Subtasks')}}
        ordinary.update({'Parent Task':[],'Subtasks':[]})
        model=task_graph.plan(self.b,[ordinary],schema,{self.source_id:self.workflow.snapshot(self.source_id)},'Parent Task','Subtasks')
        task_graph.register_batch(self.b,model)
        with self.assertRaisesRegex(Blocked,'whole-tree'):
            role_structure.plan(self.workflow,ordinary,self.workflow.raw_snapshot(self.source_id))

    def tree_proof_fixture(self):
        import task_graph
        from bridge import encoded,sid
        self.legacy_flat()
        main=self.source_id;parent=sid('2'*32);sibling=sid('3'*32)
        keys=[main,parent,sibling];targets={main:{'id':self.target['id'],'url':self.properties['url']}}
        for key in keys[1:]:
            targets[key]={'id':key+'-native','url':'https://app.notion.com/p/'+key.replace('-','')}
            self.b.db.execute('INSERT INTO pairs VALUES(?,?,?,?,0)',(key,targets[key]['id'],'{}','{}'))
        old={'parents':{main:parent,parent:None,sibling:parent},'children':{main:[],parent:[main,sibling],sibling:[]},'roots':[parent]}
        model={'parents':{key:None for key in keys},'children':{key:[] for key in keys},'roots':keys}
        proof={'state':'TREE_VERIFIED','operations':[],'model':model,'actual':{key:{'parent':None,'children':[]} for key in keys},'targets':targets,'observed_at':{key:'2022-01-01T00:00:00+00:00' for key in keys}}
        saved={'model':old,'actual':{key:{'parent':old['parents'][key],'children':old['children'][key]} for key in keys},'targets':targets,'last_readback':proof}
        task_graph.setup(self.b.db)
        self.b.db.execute('INSERT INTO tree_batches VALUES(?,?,?)',('batch',encoded(saved),encoded({'0':'edge'})))
        desired={'fields':{'parent_url':None},'before':{'parent_url':targets[parent]['url']},'tree_binding':{'batch_id':'batch','index':0}}
        self.b.db.execute("INSERT INTO operations VALUES(?,?,'native_feature','{}',?,'{}','verified',1,?)",('edge',main,encoded(desired),encoded({'issued_at':'2021-01-01T00:00:00+00:00'})))
        previous={'source':{'_parent_task':parent,'_child_tasks':[]},'receipt':encoded({'issued_at':'2020-01-01T00:00:00+00:00'})}
        return previous,saved,parent,sibling

    def test_original_full_tree_ack_is_accepted(self):
        previous,_,_,_=self.tree_proof_fixture()
        role_structure.require_tree_detached(self.b,self.source_id,previous)

    def test_tree_proof_rejects_missing_sibling_changed_id_and_pre_edge_evidence(self):
        from bridge import encoded
        for variant in ('sibling','identity','stale','unacknowledged','changed_parent'):
            self.tearDown();self.setUp();previous,saved,parent,sibling=self.tree_proof_fixture();proof=saved['last_readback']
            if variant=='sibling':
                for mapping in (proof['model']['parents'],proof['model']['children'],proof['actual'],proof['targets'],proof['observed_at']):mapping.pop(sibling)
                proof['model']['roots'].remove(sibling)
            elif variant=='identity':proof['targets'][parent]['id']='replacement'
            elif variant=='stale':proof['observed_at']={k:'2020-06-01T00:00:00+00:00' for k in proof['observed_at']}
            elif variant=='changed_parent':
                desired=self.b.operation('edge')['desired'];desired['fields']['parent_url']='https://app.notion.com/p/'+'4'*32
                self.b.db.execute('UPDATE operations SET desired=? WHERE id=?',(encoded(desired),'edge'))
            else:self.b.db.execute("UPDATE tree_batches SET progress='{}'")
            self.b.db.execute('UPDATE tree_batches SET plan=?',(encoded(saved),))
            with self.subTest(variant=variant),self.assertRaisesRegex(Blocked,'whole-tree'):
                role_structure.require_tree_detached(self.b,self.source_id,previous)

    def test_legacy_business_role_without_structure_history_requires_full_tree(self):
        self.legacy_flat();url='https://app.notion.com/p/'+'2'*32
        self.properties['Parent Task']=[url]
        self.native_media[self.target['id']].update(parent_count=1,parent_urls=[url])
        self.finish();self.assertIsNone(role_structure.registered(self.b,self.source_id))
        self.properties['Parent Task']=[]
        self.native_media[self.target['id']].update(parent_count=0,parent_urls=[])
        ordinary,_=self.workflow._source(self.page())
        with self.assertRaisesRegex(Blocked,'whole-tree'):
            role_structure.plan(self.workflow,ordinary,self.workflow.raw_snapshot(self.source_id))

    def test_unconfigured_hierarchy_keeps_flat_roles(self):
        self.c.pop('parent_property');self.c.pop('children_property')
        from bridge import encoded
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        self.properties.pop('Parent Task');self.properties.pop('Subtasks')
        self.finish()
        self.assertIsNone(role_structure.registered(self.b,self.source_id))
        self.assertEqual('flat',role_structure.topology(self.workflow.raw_snapshot(self.source_id),self.target['id'],self.role()['id']))
