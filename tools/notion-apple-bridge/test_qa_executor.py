"""QA executor authorization uses the real registry, reviewed graph and bound request."""
import copy
import json
import plistlib
import unittest
import uuid
from unittest.mock import patch
from bridge import Blocked, encoded, source_row
import build_shortcuts
import media
from shortcuts_io import run as real_shortcut_run
from test_workflow import WorkflowTests


class QAExecutorTests(unittest.TestCase):
    setUp=WorkflowTests.setUp
    tearDown=WorkflowTests.tearDown
    page=WorkflowTests.page
    native=WorkflowTests.native
    read_media=WorkflowTests.read_media
    _write_media=WorkflowTests.write_media

    def write_media(self,identifier,target_id,payload,**kwargs):
        if kwargs.get('qa_operation'):
            import qa_executor
            qa_executor.authorize_call(self.b,kwargs['qa_operation'][1],identifier,kwargs['expected_template'],payload)
        return self._write_media(identifier,target_id,payload,**kwargs)

    def ready(self):
        self.c['isolation_test']=True
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        core=self.workflow.plan(self.page())['operation']['id'];self.workflow.apply(self.page(),core)
        self.op=self.workflow.settle(self.page(),core)['operation']['id']
        self.candidate=str(uuid.uuid4()).upper()
        self.template=self.root/'candidate.wflow';self.export=self.root/'export.wflow';self.ax=self.root/'editor.ax.txt'
        value=build_shortcuts.workflow();self.template.write_bytes(plistlib.dumps(value));self.export.write_bytes(self.template.read_bytes())
        self.ax.write_text('Window: "qa-candidate", App: Shortcuts.\n0 standard window qa-candidate, ID: '+self.candidate+', Secondary Actions: Raise\n1 text field Description: Shortcut Name (Editor), Value: qa-candidate, ID: editor.shortcutname\n')
        self.request={'shortcut_id':self.candidate,'template_path':str(self.template),'export_path':str(self.export),'editor_ax_path':str(self.ax)}

    def bind(self,request=None):
        call=getattr(self.workflow,'qa_executor_bind',None)
        self.assertTrue(callable(call),'missing isolated QA executor binding')
        return call(self.page(),self.op,request or self.request)

    def test_bound_candidate_initializes_with_original_intent_and_global_reader(self):
        self.ready();bound=self.bind();self.assertEqual('QA_EXECUTOR_BOUND',bound['state'])
        ids=[]
        def external(identifier,*args,**kwargs):
            ids.append(identifier);return self.write_media(identifier,*args,**kwargs)
        with patch('shortcuts_io.run',side_effect=external):self.workflow.apply(self.page(),self.op)
        self.assertEqual([self.candidate],ids)
        self.assertEqual('SYNCED',self.workflow.settle(self.page(),self.op)['state'])
        self.assertEqual(self.shortcut_id.upper(),self.workflow._shortcut())

    def test_formal_profile_and_wrong_editor_identity_do_not_bind(self):
        self.ready();self.b.db.execute('UPDATE config SET value=?',(encoded({**self.c,'isolation_test':False}),))
        with self.assertRaises((Blocked,ValueError)):self.bind()
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),));self.ax.write_text('0 standard window other, ID: '+str(uuid.uuid4()))
        with self.assertRaises((Blocked,ValueError)):self.bind()
        self.assertIsNone(self.b.operation(self.op)['receipt'])

    def test_changed_reference_or_condition_or_extra_action_is_rejected(self):
        self.ready();original=plistlib.loads(self.template.read_bytes())
        variants=[]
        changed=copy.deepcopy(original);changed['WFWorkflowActions'][2]['WFWorkflowActionParameters']['WFInput']['Value']['OutputUUID']=str(uuid.uuid4());variants.append(changed)
        changed=copy.deepcopy(original);condition=next(a['WFWorkflowActionParameters'] for a in changed['WFWorkflowActions'] if a['WFWorkflowActionIdentifier'].endswith('conditional') and a['WFWorkflowActionParameters']['WFControlFlowMode']==0);condition['WFCondition']=999;variants.append(changed)
        changed=copy.deepcopy(original);changed['WFWorkflowActions'].append({'WFWorkflowActionIdentifier':'is.workflow.actions.downloadurl','WFWorkflowActionParameters':{'UUID':str(uuid.uuid4())}});variants.append(changed)
        for value in variants:
            with self.subTest():
                self.template.write_bytes(plistlib.dumps(value));self.export.write_bytes(self.template.read_bytes())
                with self.assertRaises((Blocked,ValueError)):self.bind()

    def test_binding_is_idempotent_but_modified_file_cannot_dispatch(self):
        self.ready();first=self.bind();second=self.bind();self.assertEqual(first['binding'],second['binding'])
        self.template.write_bytes(self.template.read_bytes()+b'changed')
        with self.assertRaises((Blocked,ValueError)):self.workflow.apply(self.page(),self.op)
        self.assertEqual(0,self.b.operation(self.op)['dispatched']);self.assertEqual([],self.media_writes)

    def test_actual_call_requires_persisted_unknown_operation_and_exact_payload(self):
        self.ready();bound=self.bind();self.workflow.apply(self.page(),self.op)
        import qa_executor,shortcuts_io
        op=self.b.operation(self.op);receipt=json.loads(op['receipt']);payload=shortcuts_io.write_request(receipt['packet'])
        manifest={'shortcut_id':self.candidate,'template_sha256':bound['binding']['template_sha256']}
        self.assertIn('qa_executor_call',receipt)
        with self.assertRaises((Blocked,ValueError)):qa_executor.authorize_call(self.b,self.op,self.candidate,manifest,payload)
        with patch('shortcuts_io.subprocess.run',side_effect=AssertionError('replayed external call')):
            with self.assertRaises((Blocked,ValueError)):
                real_shortcut_run(self.candidate,self.target['id'],payload,gui=False,expected_template=manifest,qa_operation=(self.b,self.op))
        with self.assertRaises((Blocked,ValueError)):qa_executor.authorize_call(self.b,self.op,self.candidate,manifest,{**payload,'url':'https://example.com'})
        with self.assertRaises((Blocked,ValueError)):qa_executor.authorize_call(self.b,self.op,str(uuid.uuid4()),manifest,payload)
        self.workflow.settle(self.page(),self.op)
        with self.assertRaises((Blocked,ValueError)):qa_executor.authorize_call(self.b,self.op,self.candidate,manifest,payload)

    def test_reviewed_old_graph_requires_its_exact_immutable_template_hash(self):
        import hashlib
        import qa_executor
        self.ready()
        old=plistlib.loads(self.template.read_bytes())
        old['WFWorkflowActions'].append({'WFWorkflowActionIdentifier':'is.workflow.actions.comment',
            'WFWorkflowActionParameters':{'UUID':str(uuid.uuid4()),'WFCommentActionText':'reviewed experiment fixture'}})
        original=plistlib.dumps(old);digest=hashlib.sha256(original).hexdigest()
        self.template.write_bytes(original);self.export.write_bytes(original)
        with patch.dict('qa_executor.REVIEWED_QA_GRAPHS',{digest:qa_executor.graph(old)}):
            self.assertEqual('QA_EXECUTOR_BOUND',self.bind()['state'])
            self.export.write_bytes(plistlib.dumps(build_shortcuts.workflow()))
            with self.assertRaises((Blocked,ValueError)):self.bind()
            self.export.write_bytes(original)
            self.b.db.execute('UPDATE config SET value=?',(encoded({**self.c,'isolation_test':False}),))
            with self.assertRaises((Blocked,ValueError)):self.bind()
            self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
            # Same semantic graph but different bytes must not inherit the
            # historical exception; the current builder remains authoritative.
            self.template.write_bytes(original+b' ');self.export.write_bytes(original+b' ')
            with self.assertRaises((Blocked,ValueError)):self.bind()


del WorkflowTests
