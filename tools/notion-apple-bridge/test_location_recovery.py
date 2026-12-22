"""Failed native capability recovery, with isolated local evidence only."""
import copy
from datetime import datetime, timedelta, timezone
import json
import unittest
import uuid
from unittest.mock import patch

from bridge import Blocked, encoded, projection
import test_bridge


class LocationRecoveryTests(unittest.TestCase):
    task = test_bridge.Tests.task
    pair = test_bridge.Tests.pair
    tearDown = test_bridge.Tests.tearDown

    def setUp(self):
        test_bridge.Tests.setUp(self)
        self.r.update({'_task_details': {'address': '预约地点', 'images': []},
                       'date:Due:start': '2099-12-01'})
        target = self.pair()
        target['location'] = ''
        self.before = copy.deepcopy(target)
        receipt = copy.deepcopy(target)
        receipt['modification_date'] = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()
        self.s['tasks'] = [copy.deepcopy(receipt)]
        self.op_id = str(uuid.uuid4())
        desired = {**projection(self.r, self.c), 'location': '预约地点'}
        self.b.db.execute('INSERT INTO operations VALUES(?,?,?,?,?,?,?,1,?)',
                          (self.op_id, self.r['url'].rsplit('/', 1)[1], 'target_update',
                           encoded(self.r), encoded(desired), encoded(self.before), 'sent', encoded(receipt)))
        # Use the normalized UUID used by the registry's original pair.
        source_id = self.b.db.execute('SELECT source_id FROM pairs').fetchone()[0]
        self.b.db.execute('UPDATE operations SET source_id=? WHERE id=?', (source_id, self.op_id))
        actual = {'url':self.r['url'], 'tags': ['个人'], 'images': ['a' * 128]}
        self.b.db.execute('INSERT INTO media_pairs VALUES(?,?,?)', (source_id, target['id'], encoded(actual)))
        self.s['media'] = {target['id']: {'target_id': target['id'], **actual,
            'observed_at': datetime.now(timezone.utc).isoformat(), 'complete': True,
            'evidence': 'independent isolated read'}}
        self.q = {'id': self.op_id, 'source': copy.deepcopy(self.r), 'snapshot': self.s,
                  'execution_stopped': True, 'stop_evidence': 'native process returned its full receipt'}

    def assert_unresolved(self):
        self.assertEqual('sent', self.b.operation(self.op_id)['state'])
        self.assertNotIn('native_location_write_blocked', self.b.config())

    def test_no_effect_is_atomic_preserves_pairs_and_never_replans_location(self):
        original_pair = tuple(self.b.db.execute('SELECT * FROM pairs').fetchone())
        result = self.b.resolve_location_no_effect(self.q)
        self.assertEqual('NO_EFFECT', result['state'])
        self.assertEqual('unsupported', result['native_location'])
        self.assertEqual([], result['pending'])
        self.assertEqual(original_pair, tuple(self.b.db.execute('SELECT * FROM pairs').fetchone()))
        op = self.b.operation(self.op_id)
        self.assertEqual(('cancelled', 1), (op['state'], op['dispatched']))
        self.assertEqual('no_effect', json.loads(op['receipt'])['resolution'])
        self.assertEqual(self.op_id, self.b.config()['native_location_write_blocked']['operation_id'])
        self.assertEqual([], self.b.plan([self.r], self.s, True)['operations'])
        with self.assertRaises(Blocked):
            self.b.dispatch(self.op_id)

    def test_timeout_or_missing_stop_evidence_cannot_cancel_issued_write(self):
        for changes in [{'execution_stopped': False}, {'stop_evidence': ''}]:
            with self.assertRaises(Blocked):
                self.b.resolve_location_no_effect({**self.q, **changes})
            self.assert_unresolved()

    def test_source_and_target_drift_roll_back_all_resolution_changes(self):
        q = copy.deepcopy(self.q)
        q['source']['_body_hash'] = 'changed'
        with self.assertRaises(Blocked):
            self.b.resolve_location_no_effect(q)
        self.assert_unresolved()
        for key, value in [('location', '已被用户设置'), ('priority', 9), ('alarms', [])]:
            q = copy.deepcopy(self.q)
            q['snapshot']['tasks'][0][key] = value
            with self.assertRaises(Blocked):
                self.b.resolve_location_no_effect(q)
            self.assert_unresolved()

    def test_native_media_and_observation_time_are_mandatory(self):
        for field, value in [('images', []), ('tags', []), ('observed_at', '2000-01-01T00:00:00Z')]:
            q = copy.deepcopy(self.q)
            q['snapshot']['media'][self.before['id']][field] = value
            with self.assertRaises(Blocked):
                self.b.resolve_location_no_effect(q)
            self.assert_unresolved()

    def test_original_error_or_changed_receipt_is_not_no_effect_proof(self):
        for receipt in [{'error': 'timeout'}, {**self.before, 'location': 'different'}]:
            self.b.db.execute('UPDATE operations SET receipt=? WHERE id=?', (encoded(receipt), self.op_id))
            with self.assertRaises(Blocked):
                self.b.resolve_location_no_effect(self.q)
            self.assert_unresolved()

    def test_intended_other_field_change_cannot_use_location_recovery(self):
        desired = self.b.operation(self.op_id)['desired']
        desired['priority'] = 9
        self.b.db.execute('UPDATE operations SET desired=? WHERE id=?', (encoded(desired), self.op_id))
        with self.assertRaises(Blocked):
            self.b.resolve_location_no_effect(self.q)
        self.assert_unresolved()

    def test_location_candidates_are_rejected_before_dispatch_consumption(self):
        with patch('bridge.native') as native:
            with self.assertRaises(Blocked):
                self.b.dispatch(self.op_id)
            native.assert_not_called()
        self.b.db.execute("UPDATE operations SET state='prepared',dispatched=0 WHERE id=?", (self.op_id,))
        with self.assertRaises(Blocked):
            self.b.claim(self.op_id, self.r, self.s)
        self.assertEqual(('prepared', 0), (self.b.operation(self.op_id)['state'], self.b.operation(self.op_id)['dispatched']))


if __name__ == '__main__':
    unittest.main()
