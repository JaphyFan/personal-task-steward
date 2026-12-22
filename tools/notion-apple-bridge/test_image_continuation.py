"""Real coordinator, original partial intent, fake external boundaries."""
import copy,json,plistlib,unittest,uuid
from datetime import datetime,timezone
from unittest.mock import patch
from bridge import Blocked,encoded,source_row
import build_shortcuts,media
from test_workflow import WorkflowTests
from shortcuts_io import run as actual_shortcut_run

class ImageContinuationTests(unittest.TestCase):
    setUp=WorkflowTests.setUp
    tearDown=WorkflowTests.tearDown
    page=WorkflowTests.page
    native=WorkflowTests.native
    read_media=WorkflowTests.read_media
    _write_media=WorkflowTests.write_media

    def write_media(self,identifier,target_id,payload,**kwargs):
        if kwargs.get('qa_stage'):
            import image_continuation
            image_continuation.authorize_call(self.b,kwargs['qa_operation'][1],kwargs['qa_stage'],identifier,kwargs['expected_template'],payload)
        return self._write_media(identifier,target_id,payload,**kwargs)

    def ready(self):
        self.c['isolation_test']=True
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        self.properties['Tags']=['教师端'];self.content='## 任务资料\n<image source="notion-file-block://qa/partial" />'
        image=self.root/'image.png';image.write_bytes(b'\x89PNG\r\n\x1a\nfixture')
        key=source_row(self.page(),self.c['source_ds'])['_task_details']['image_refs'][0]
        media.assets(self.b,{'page':self.page(),'assets':[{'source_key':key,'path':str(image)}]})
        core=self.workflow.plan(self.page())['operation']['id'];self.workflow.apply(self.page(),core)
        url=self.workflow.settle(self.page(),core)['operation']['id'];self.workflow.apply(self.page(),url)
        self.op=self.workflow.settle(self.page(),url)['operation']['id']
        def partial(identifier,target_id,payload,**kwargs):
            self._write_media(identifier,target_id,{**payload,'write_images':0},**kwargs)
            raise RuntimeError('Base64 failed before Images setter')
        with patch('shortcuts_io.run',side_effect=partial),self.assertRaises(Blocked):self.workflow.apply(self.page(),self.op)
        self.original=copy.deepcopy(self.b.operation(self.op))
        self.stop={'execution_stopped':True,'stopped_at':datetime.now(timezone.utc).isoformat(),'stop_evidence':'exact runner finished with Base64 error before Images setter'}
        self.candidate=str(uuid.uuid4()).upper();w=build_shortcuts.workflow()
        self.template=self.root/'candidate.wflow';self.export=self.root/'export.wflow';self.ax=self.root/'candidate.ax.txt'
        self.template.write_bytes(plistlib.dumps(w));self.export.write_bytes(self.template.read_bytes())
        self.ax.write_text('0 standard window candidate, ID: '+self.candidate+', Secondary Actions: Raise\n')
        self.executor={'shortcut_id':self.candidate,'template_path':str(self.template),'export_path':str(self.export),'editor_ax_path':str(self.ax)}

    def prepare(self):
        call=getattr(self.workflow,'image_continuation_plan',None)
        self.assertTrue(callable(call),'missing images-only partial-effect continuation')
        return call(self.page(),self.op,self.executor,self.stop)

    def test_images_only_finishes_original_without_replaying_tags_or_url(self):
        self.ready();stage=self.prepare()['continuation']['id']
        self.assertEqual(stage,self.prepare()['continuation']['id'])
        self.assertEqual(0,self.b.db.execute('SELECT count(*) FROM media_pairs').fetchone()[0])
        self.workflow.image_continuation_apply(self.page(),self.op,stage)
        q=self.media_writes[-1];self.assertEqual((0,0,1),tuple(q[k] for k in ('write_url','write_tags','write_images')))
        self.assertEqual(['教师端'],self.tags);self.assertEqual(self.properties['url'],self.visible_url)
        with self.assertRaises(Blocked):self.workflow.image_continuation_apply(self.page(),self.op,stage)
        self.assertEqual('SYNCED',self.workflow.settle(self.page(),self.op)['state'])
        final=self.b.operation(self.op)
        for key in ('source','desired','target_before','dispatched'):self.assertEqual(self.original[key],final[key])
        receipt=json.loads(final['receipt'])['dispatch']
        self.assertEqual(json.loads(self.original['receipt'])['packet'],receipt['packet'])
        self.assertIn('call_token',receipt['image_continuation'])
        self.assertEqual([],self.b.status()['pending'])

    def test_changed_source_target_or_candidate_cannot_consume_stage(self):
        self.ready();stage=self.prepare()['continuation']['id']
        self.properties['Task name']='changed'
        with self.assertRaises(Blocked):self.workflow.image_continuation_apply(self.page(),self.op,stage)
        self.properties['Task name']='task';before=copy.deepcopy(self.target);self.target['modification_date']='2099-01-01T00:00:00Z'
        with self.assertRaises(Blocked):self.workflow.image_continuation_apply(self.page(),self.op,stage)
        self.target.clear();self.target.update(before);self.template.write_bytes(self.template.read_bytes()+b'changed')
        with self.assertRaises(Blocked):self.workflow.image_continuation_apply(self.page(),self.op,stage)
        self.assertEqual(0,json.loads(self.b.operation(self.op)['receipt'])['image_continuation']['dispatched'])

    def test_exact_payload_identity_and_one_shot_are_checked_at_actual_call(self):
        self.ready();stage=self.prepare()['continuation']['id']
        def actual(identifier,target_id,payload,**kwargs):
            import image_continuation as ic
            manifest=kwargs['expected_template']
            for s,i,p in [('other',identifier,payload),(stage,str(uuid.uuid4()),payload),(stage,identifier,{**payload,'write_tags':1})]:
                with self.assertRaises((Blocked,ValueError)):ic.authorize_call(self.b,self.op,s,i,manifest,p)
            ic.authorize_call(self.b,self.op,stage,identifier,manifest,payload)
            with self.assertRaises((Blocked,ValueError)):ic.authorize_call(self.b,self.op,stage,identifier,manifest,payload)
            return self._write_media(identifier,target_id,payload,**kwargs)
        with patch('shortcuts_io.run',side_effect=actual):self.workflow.image_continuation_apply(self.page(),self.op,stage)
        self.assertEqual('SYNCED',self.workflow.settle(self.page(),self.op)['state'])

    def test_running_or_failed_stage_never_settles_or_dispatches_again(self):
        self.ready();stage=self.prepare()['continuation']['id']
        def failing(identifier,target_id,payload,**kwargs):
            self.write_media(identifier,target_id,payload,**kwargs)
            with self.assertRaises(Blocked):self.workflow.settle(self.page(),self.op)
            raise RuntimeError('unknown after effect')
        with patch('shortcuts_io.run',side_effect=failing),self.assertRaises(Blocked):self.workflow.image_continuation_apply(self.page(),self.op,stage)
        with self.assertRaises(Blocked):self.workflow.settle(self.page(),self.op)
        with self.assertRaises(Blocked):self.workflow.image_continuation_apply(self.page(),self.op,stage)
        self.assertEqual('unknown',self.b.operation(self.op)['state'])

    def test_nonisolated_or_changed_partial_effect_is_not_recoverable(self):
        self.ready();self.b.db.execute('UPDATE config SET value=?',(encoded({**self.c,'isolation_test':False}),))
        with self.assertRaises(Blocked):self.prepare()
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),));self.tags=['手动新增']
        with self.assertRaises(Blocked):self.prepare()
        self.assertNotIn('image_continuation',json.loads(self.b.operation(self.op)['receipt']))

    def test_real_transport_consumes_stage_ticket_before_one_external_call(self):
        import subprocess
        from pathlib import Path
        self.ready();stage=self.prepare()['continuation']['id'];calls=[]
        def boundary(identifier,target_id,payload,**kwargs):
            def external(args,**ignored):
                saved=json.loads(self.b.operation(self.op)['receipt'])['image_continuation']
                self.assertIn('call_token',saved);calls.append(args)
                self._write_media(identifier,target_id,payload)
                output='URL:\n'+self.visible_url+'\nTags:\n'+'\n'.join(self.tags)+'\nImages:\n'+'\n'.join(self.images)
                Path(args[args.index('--output-path')+1]).write_text(output)
                return subprocess.CompletedProcess(args,0)
            with patch('shortcuts_io.subprocess.run',side_effect=external):
                return actual_shortcut_run(identifier,target_id,payload,**kwargs)
        with patch('shortcuts_io.run',side_effect=boundary):self.workflow.image_continuation_apply(self.page(),self.op,stage)
        self.assertEqual(1,len(calls));self.assertEqual('SYNCED',self.workflow.settle(self.page(),self.op)['state'])

    def test_stop_evidence_must_precede_fresh_partial_frame(self):
        from datetime import timedelta
        self.ready();original=self.stop.copy()
        issued=json.loads(self.original['receipt'])['issued_at']
        for update in ({'execution_stopped':False},{'stop_evidence':''},{'stopped_at':issued},
                       {'stopped_at':(datetime.now(timezone.utc)+timedelta(days=1)).isoformat()}):
            self.stop={**original,**update}
            with self.assertRaises(Blocked):self.prepare()
        self.assertNotIn('image_continuation',json.loads(self.b.operation(self.op)['receipt']))

del WorkflowTests
