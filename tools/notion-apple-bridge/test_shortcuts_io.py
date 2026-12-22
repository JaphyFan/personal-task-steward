import subprocess
import os
import time
import unittest
from unittest.mock import patch
import build_shortcuts
import shortcuts_io


class ShortcutsTests(unittest.TestCase):
    def test_gui_transport_is_unavailable_and_payload_cannot_select_it(self):
        import sys
        from pathlib import Path
        from types import SimpleNamespace
        calls=[]
        gui=SimpleNamespace(shortcut_run=lambda *a: {'transport':'gui'})
        def cli(args,**kwargs):
            calls.append(args)
            Path(args[args.index('--output-path')+1]).write_text('URL:\n\nTags:\n\nImages:\n')
            return subprocess.CompletedProcess(args,0)
        with patch.dict(os.environ,{'NOTION_APPLE_GUI_TRANSPORT':'1'}),patch.dict(sys.modules,{'task_gui':gui}),patch('shortcuts_io.subprocess.run',side_effect=cli),patch('shortcuts_io.installed_template',return_value={'shortcut_id':'a'*36,'template_sha256':'b'*64}):
            with self.assertRaisesRegex(ValueError,'GUI transport'):
                shortcuts_io.run('a'*36,'target',{})
            self.assertEqual([], calls)
            result=shortcuts_io.run('a'*36,'target',{'gui':True},gui=False)
        self.assertTrue(result['complete'])
        self.assertEqual('',result['url'])
        self.assertEqual(1,len(calls))

    def test_explicit_direct_cli_rejects_foreign_or_changed_template_before_execution(self):
        import sys
        from types import SimpleNamespace
        gui=SimpleNamespace(shortcut_run=lambda *a:self.fail('unexpected GUI execution'))
        known={'shortcut_id':'a'*36,'template_sha256':'b'*64}
        with patch.dict(sys.modules,{'task_gui':gui}),patch('shortcuts_io.installed_template',return_value=known),patch('shortcuts_io.subprocess.run',side_effect=AssertionError('unexpected external execution')):
            with self.assertRaises(ValueError):shortcuts_io.run('c'*36,'target',{},gui=False)
            with self.assertRaises(ValueError):shortcuts_io.run('a'*36,'target',{},gui=False,expected_template={**known,'template_sha256':'d'*64})

    def test_image_stage_requires_operation_and_explicit_direct_context(self):
        with patch('shortcuts_io.subprocess.run',side_effect=AssertionError('external call')):
            for context in ({'gui':False},{'gui':None,'qa_operation':('b','op')},{'gui':True,'qa_operation':('b','op')}):
                with self.assertRaisesRegex(ValueError,'QA image stage'):
                    shortcuts_io.run('a'*36,'target',{},qa_stage='stage',**context)

    def target(self):
        return {'id':'target','name':'task','body':'','list_name':'个人',
                'url':'https://app.notion.com/p/'+'a'*32}

    def test_template_has_no_task_data_or_interactive_actions(self):
        w = build_shortcuts.workflow()
        self.assertTrue(w['WFWorkflowHasShortcutInputVariables'])
        self.assertTrue(any(a['WFWorkflowActionIdentifier']=='is.workflow.actions.output' for a in w['WFWorkflowActions']))
        for action in w['WFWorkflowActions']:
            self.assertNotIn(action['WFWorkflowActionIdentifier'].split('.')[-1],
                             ['ask','askforinput','showresult','selectfile','savefile'])
        conditions = [a['WFWorkflowActionParameters'] for a in w['WFWorkflowActions']
                      if a['WFWorkflowActionIdentifier'].endswith('conditional')
                      and a['WFWorkflowActionParameters']['WFControlFlowMode'] == 0]
        for c in conditions:
            if 'WFNumberValue' in c:
                self.assertEqual('WFNumberContentItem', c['WFInput']['Variable']['Value']['Aggrandizements'][0]['CoercionItemClass'])
            else:
                self.assertEqual('Text',c['WFInput']['Variable']['Value']['OutputName'])
        decoder = next(a['WFWorkflowActionParameters'] for a in w['WFWorkflowActions'] if a['WFWorkflowActionIdentifier'].endswith('base64encode'))
        self.assertEqual('Decode', decoder['WFEncodeMode'])

    def test_read_only_flags(self):
        p = shortcuts_io.read_request(self.target())
        self.assertEqual((0,0,0), (p['write_url'],p['write_tags'],p['write_images']))
        with self.assertRaises(ValueError): shortcuts_io.read_request('')

    def test_due_locator_separates_completed_periods(self):
        target={**self.target(),'completed':True,'due_date':'2026-10-25T16:00:00Z'}
        payload=shortcuts_io.read_request(target)
        self.assertEqual(1,payload['match_has_due'])
        self.assertEqual(target['due_date'],payload['match_due'])
        self.assertEqual(0,shortcuts_io.read_request(self.target())['match_has_due'])
        filters=[a['WFWorkflowActionParameters'] for a in build_shortcuts.workflow()['WFWorkflowActions']
                 if a['WFWorkflowActionIdentifier'].endswith('filter.reminders')]
        templates=[t for a in filters for t in a['WFContentItemFilter']['Value']['WFActionParameterFilterTemplates']]
        due=next(t for t in templates if t['Property']=='Due Date')
        self.assertEqual(1003,due['Operator'])
        self.assertEqual(due['Values']['Date'],due['Values']['AnotherDate'])

    def test_native_date_text_matches_same_instant_without_fraction_truncation(self):
        previous=os.environ.get('TZ')
        try:
            os.environ['TZ']='Asia/Shanghai';time.tzset()
            target={**self.target(),'due_date':'2100-01-01T02:00:00.000Z'}
            payload=shortcuts_io.read_request(target)
            self.assertIn('match_due_text',payload)
            value=payload['match_due_text']
            self.assertEqual('2100-01-01T10:00:00+08:00',value)
            equivalent={**target,'due_date':'2100-01-01T03:00:00+01:00'}
            self.assertEqual(value,shortcuts_io.read_request(equivalent)['match_due_text'])
            for date in ['2100-01-01T01:59:59Z','2100-01-01T02:00:01Z']:
                self.assertNotEqual(value,shortcuts_io.read_request({**target,'due_date':date})['match_due_text'])
            with self.assertRaisesRegex(ValueError,'subsecond'):
                shortcuts_io.read_request({**target,'due_date':'2100-01-01T02:00:00.001Z'})
        finally:
            if previous is None:os.environ.pop('TZ',None)
            else:os.environ['TZ']=previous
            time.tzset()

    def test_date_filter_uses_native_date_after_complete_iso_text_comparison(self):
        actions=build_shortcuts.workflow()['WFWorkflowActions']
        by_id={a['WFWorkflowActionParameters']['UUID']:a for a in actions}
        filters=[a['WFWorkflowActionParameters'] for a in actions if a['WFWorkflowActionIdentifier'].endswith('filter.reminders')]
        date=next(t for f in filters for t in f['WFContentItemFilter']['Value']['WFActionParameterFilterTemplates'] if t['Property']=='Due Date')
        native=by_id[date['Values']['Date']['Value']['OutputUUID']]
        self.assertEqual('is.workflow.actions.properties.reminders',native['WFWorkflowActionIdentifier'])
        self.assertEqual('Due Date',native['WFWorkflowActionParameters']['WFContentItemPropertyName'])
        formats=[a['WFWorkflowActionParameters'] for a in actions if a['WFWorkflowActionIdentifier'].endswith('format.date')]
        self.assertEqual(1,len(formats))
        for item in formats:
            self.assertEqual('ISO 8601',item['WFDateFormatStyle'])
            self.assertTrue(item['WFISO8601IncludeTime'])
        self.assertIn('match_due_text',str(actions))

    def test_setters_keep_direct_reminder_find_or_filter_outputs(self):
        actions=build_shortcuts.workflow()['WFWorkflowActions']
        kinds={a['WFWorkflowActionParameters']['UUID']:a['WFWorkflowActionIdentifier'] for a in actions}
        setters=[a['WFWorkflowActionParameters'] for a in actions if a['WFWorkflowActionIdentifier'].endswith('setters.reminders')]
        self.assertTrue(setters)
        for action in setters:
            origin=action['WFInput']['Value']['OutputUUID']
            self.assertEqual('is.workflow.actions.filter.reminders',kinds[origin])

    def test_image_decode_uses_the_active_inner_repeat_variable(self):
        depth=0;seen=[]
        for a in build_shortcuts.workflow()['WFWorkflowActions']:
            kind=a['WFWorkflowActionIdentifier'];p=a['WFWorkflowActionParameters']
            if kind.endswith('repeat.each'):
                depth+=1 if p['WFControlFlowMode']==0 else -1
            if kind.endswith('base64encode'):
                value=p['WFInput']['Value']
                self.assertEqual('Variable',value['Type'])
                self.assertEqual('Repeat Item 2' if depth==2 else 'Repeat Item',value['VariableName'])
                seen.append(depth)
        self.assertEqual([2,1],seen)

    def test_tags_only_write_keeps_visible_url_drift_guard(self):
        target=self.target()
        payload=shortcuts_io.write_request({'target':target,'fields':{'tags':['考试']},
            'expected':{'url':target['url']},'image_files':[]})
        self.assertEqual(1,payload['write_any'])
        self.assertEqual(target['url'],payload['expected_url'])
        self.assertEqual(0,payload['write_url'])

    def test_readback_rejects_truncated_or_unrecognized_output(self):
        for output in ['', 'Tags:\n考试', 'Tags:\n考试\nImages:\nphoto.png']:
            with self.assertRaises(ValueError): shortcuts_io.parse_readback(output,'target','shortcut')
        digest='a'*128
        r=shortcuts_io.parse_readback('URL:\n\nTags:\n考试\nImages:\n'+digest+'.png','target','shortcut')
        self.assertEqual(['考试'],r['tags']); self.assertEqual([digest],r['images'])

    @patch('shortcuts_io.subprocess.run',side_effect=subprocess.TimeoutExpired('shortcuts',55))
    def test_timeout_does_not_retry_or_produce_verified_observation(self, run):
        with self.assertRaisesRegex(RuntimeError,'no retry'):
            shortcuts_io.read('00000000-0000-4000-A000-000000000001','target',self.target())
        self.assertEqual(1,run.call_count)
