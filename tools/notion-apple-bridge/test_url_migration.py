import copy
import json
import unittest
from unittest.mock import patch

import test_bridge
from bridge import Blocked, encoded
import url_migration
from datetime import datetime, timezone


class MigrationTests(unittest.TestCase):
    setUp = test_bridge.Tests.setUp
    tearDown = test_bridge.Tests.tearDown
    task = test_bridge.Tests.task
    pair = test_bridge.Tests.pair

    def legacy(self):
        task = self.pair()
        task.pop('url', None)
        task['body'] = 'Notion: ' + self.r['url']
        self.b.db.execute('UPDATE pairs SET target=?', (encoded(task),))
        return copy.deepcopy(task)

    def test_stage_changes_only_url_and_preserves_source_and_identity(self):
        before = self.legacy()
        original = dict(self.b.db.execute('SELECT * FROM pairs').fetchone())
        op = url_migration.prepare(self.b, self.r, before)
        calls = []
        def native(request):
            calls.append(request)
            if request['action'] == 'migrate_url':
                self.assertEqual('unknown', self.b.operation(op['id'])['state'])
                self.assertEqual(1, self.b.operation(op['id'])['dispatched'])
            return {**before, 'url': self.r['url']}
        with patch('url_migration.native', side_effect=native):
            url_migration.apply(self.b, op['id'], self.r, before)
            with self.assertRaises(Blocked):
                url_migration.apply(self.b, op['id'], self.r, before)
            result = url_migration.settle(self.b, op['id'], self.r)
        self.assertEqual('visible-plan/visible-apply/visible-settle, then notes-plan/notes-apply/notes-settle', result['next'])
        self.assertEqual({'url': self.r['url']}, calls[0]['desired'])
        pair = dict(self.b.db.execute('SELECT * FROM pairs').fetchone())
        self.assertEqual(original['source'], pair['source'])
        self.assertEqual(original['target_id'], pair['target_id'])
        self.assertEqual(before['body'], json.loads(pair['target'])['body'])

    def test_conflicting_url_or_business_drift_blocks_before_intent(self):
        before = self.legacy()
        for target, source in [({**before, 'url':'https://example.com'}, self.r),
                               (before, {**self.r, 'Status':'Done'}),
                               ({**before, 'priority':9}, self.r)]:
            with self.assertRaises(Blocked):
                url_migration.prepare(self.b, source, target)
        self.assertEqual([], self.b.status()['pending'])

    def test_unknown_outcome_settles_without_replay(self):
        before = self.legacy()
        op = url_migration.prepare(self.b, self.r, before)
        with patch('url_migration.native', side_effect=RuntimeError('unknown')):
            with self.assertRaises(RuntimeError):
                url_migration.apply(self.b, op['id'], self.r, before)
        after = {**before, 'url':self.r['url']}
        with patch('url_migration.native', return_value=after):
            url_migration.settle(self.b, op['id'], self.r)
        self.assertEqual('verified', self.b.operation(op['id'])['state'])

    def test_readback_with_unintended_date_change_keeps_pending(self):
        before = self.legacy()
        op = url_migration.prepare(self.b, self.r, before)
        with patch('url_migration.native', return_value={**before, 'url':self.r['url']}):
            url_migration.apply(self.b, op['id'], self.r, before)
        with patch('url_migration.native', return_value={**before, 'url':self.r['url'], 'due_date':'2099-01-01T00:00:00Z'}):
            with self.assertRaises(Blocked):
                url_migration.settle(self.b, op['id'], self.r)
        self.assertEqual('unknown', self.b.operation(op['id'])['state'])

    def test_visible_plan_preserves_media_and_only_changes_url(self):
        before=self.pair()
        source_id=self.b.db.execute('SELECT source_id FROM pairs').fetchone()[0]
        self.b.db.execute('INSERT INTO media_pairs VALUES(?,?,?)',(source_id,before['id'],encoded({'tags':[],'images':[]})))
        snapshot={**self.s,'media':{before['id']:{'target_id':before['id'],'url':'','tags':[],'images':[],
            'complete':True,'evidence':'fresh read','observed_at':datetime.now(timezone.utc).isoformat()}}}
        with patch('workflow.Workflow.snapshot',return_value=snapshot):
            op=url_migration.visible_plan(self.b,self.r,'shortcut')
        self.assertEqual({'url':self.r['url'],'tags':[],'images':[]},op['desired'])
        self.assertEqual('',op['target_before']['_media']['url'])

    def test_url_stage_preserves_pending_apple_completion(self):
        before=self.legacy()
        before.update(completed=True,completion_date='2026-10-26T00:00:00Z')
        op=url_migration.prepare(self.b,self.r,before)
        after={**before,'url':self.r['url']}
        with patch('url_migration.native',return_value=after):
            url_migration.apply(self.b,op['id'],self.r,before)
            url_migration.settle(self.b,op['id'],self.r)
        baseline=json.loads(self.b.db.execute('SELECT target FROM pairs').fetchone()[0])
        self.assertFalse(baseline['completed'])
        self.assertTrue(after['completed'])

    def test_cancelled_visible_url_accepts_only_modification_time_drift(self):
        import media
        before=self.pair()
        source_id=self.b.db.execute('SELECT source_id FROM pairs').fetchone()[0]
        actual={'url':'','tags':[],'images':[]}
        obs={'target_id':before['id'],**actual,'complete':True,'evidence':'fresh read',
             'observed_at':datetime.now(timezone.utc).isoformat()}
        snapshot={**self.s,'media':{before['id']:obs}}
        with patch('workflow.Workflow.snapshot',return_value=snapshot):
            op=url_migration.visible_plan(self.b,self.r,'shortcut')
        self.b.claim(op['id'],self.r,snapshot);self.b.dispatch(op['id'])
        receipt=json.loads(self.b.operation(op['id'])['receipt']);receipt['execution_error']='Running was cancelled'
        self.b.db.execute('UPDATE operations SET receipt=? WHERE id=?',(encoded(receipt),op['id']))
        changed=copy.deepcopy(snapshot);changed['tasks'][0]['modification_date']=datetime.now(timezone.utc).isoformat()
        stopped_at=datetime.now(timezone.utc).isoformat()
        changed['media'][before['id']]['observed_at']=datetime.now(timezone.utc).isoformat()
        with self.assertRaises(Blocked):
            url_migration.resolve_cancelled_visible(self.b,op['id'],self.r,changed,{'proof':'stopped without time'})
        bad=copy.deepcopy(changed);bad['tasks'][0]['priority']=9
        proof={'proof':'native process stopped','stopped_at':stopped_at}
        with self.assertRaises(Blocked):
            url_migration.resolve_cancelled_visible(self.b,op['id'],self.r,bad,proof)
        stale=copy.deepcopy(changed);stale['media'][before['id']]['observed_at']=receipt['issued_at']
        with self.assertRaises(Blocked):
            url_migration.resolve_cancelled_visible(self.b,op['id'],self.r,stale,proof)
        result=url_migration.resolve_cancelled_visible(self.b,op['id'],self.r,changed,proof)
        self.assertEqual('NO_EFFECT',result['state'])
        self.assertEqual('cancelled',self.b.operation(op['id'])['state'])

    def test_notes_migration_keeps_pending_completion_for_later_sync(self):
        before=self.legacy();before['url']=self.r['url']
        self.b.db.execute('UPDATE pairs SET target=?',(encoded(before),))
        current={**before,'completed':True,'completion_date':'2026-10-26T00:00:00Z'}
        actual={'url':self.r['url'],'tags':[],'images':[]}
        obs={'target_id':before['id'],**actual,'complete':True,'evidence':'fresh read',
             'observed_at':datetime.now(timezone.utc).isoformat()}
        snapshot={**self.s,'tasks':[current],'media':{before['id']:obs}}
        op=url_migration.notes_plan(self.b,self.r,snapshot)
        after={**current,'body':''}
        with patch('url_migration.native',return_value=after):
            url_migration.notes_apply(self.b,op['id'],self.r,snapshot)
        final={**snapshot,'tasks':[after]}
        final['media'][before['id']]['observed_at']=datetime.now(timezone.utc).isoformat()
        url_migration.notes_settle(self.b,op['id'],self.r,final)
        pair=json.loads(self.b.db.execute('SELECT target FROM pairs').fetchone()[0])
        self.assertEqual('',pair['body']);self.assertFalse(pair['completed'])
        self.assertTrue(after['completed'])
        self.b.db.execute('INSERT INTO media_pairs VALUES(?,?,?)',(self.b.db.execute('SELECT source_id FROM pairs').fetchone()[0],before['id'],encoded(actual)))
        final['media'][before['id']].update(parent_count=0,child_count=0)
        pending=self.b.plan([self.r],final,True)['operations'][0]
        self.assertEqual('notion_complete',pending['kind'])
