"""Audit regressions: terminal cleanup and one-shot adapter outcomes."""
import copy
import hashlib
import json
import unittest
from bridge import Blocked, encoded, projection
import native_features
import reminder_roles
import test_bridge

class TerminalTests(unittest.TestCase):
    setUp=test_bridge.Tests.setUp
    tearDown=test_bridge.Tests.tearDown
    task=test_bridge.Tests.task
    pair=test_bridge.Tests.pair

    def test_terminal_bad_date_cannot_block_alarm_cleanup(self):
        old=self.pair()
        for state in ('Done','Archived'):
            row={**self.r,'Status':state,'date:Due:start':'broken','date:Due:end':'broken',
                 '_reminder_plan':{'rules':[{'kind':'minutes','minutes':20},{'kind':'due'}]}}
            self.assertEqual([],projection(row,self.c)['reminders'])
            self.assertIsNone(reminder_roles.desired(row,self.c))
            saved=copy.deepcopy(old);saved['completed']=True
            result=reminder_roles.desired(row,self.c,saved)
            self.assertTrue(result['completed']);self.assertEqual([],result['reminders'])

    def test_paired_terminal_invalid_timed_due_does_not_parse_new_schedule(self):
        self.pair()
        row={**self.r,'Status':'Done','date:Due:start':'broken','date:Due:end':'broken','date:Due:is_datetime':1}
        result=self.b.plan([row],self.s,True)
        self.assertTrue(result['operations'][0]['desired']['completed'])
        self.assertEqual([],result['operations'][0]['desired']['reminders'])

    def test_terminal_native_policy_ignores_missing_due(self):
        for state in ('Done','Archived'):
            desired=native_features.desired({'Status':state,'_native_policy':{'urgent':True,'early_minutes':10,'recurrence':{'frequency':'daily'}}})
            self.assertEqual({'urgent':False,'early_minutes':None,'recurrence':None},desired)

    def test_unpaired_terminal_bad_date_creates_nothing(self):
        self.assertEqual([],self.b.plan([{**self.r,'Status':'Done','date:Due:start':'bad'}],self.s,True)['operations'])

class CoreOutcomes(unittest.TestCase):
    setUp=test_bridge.Tests.setUp
    tearDown=test_bridge.Tests.tearDown
    task=test_bridge.Tests.task
    pair=test_bridge.Tests.pair

    def operation(self):
        self.pair();self.r={**self.r,'Task name':self.r['Task name']+' changed'}
        op=self.b.plan([self.r],self.s,True)['operations'][0]
        self.b.claim(op['id'],self.r,self.s)
        return op

    def response(self,q):
        return {'adapter':'eventkit','protocol':1,'outcome':'not_saved','phase':'pre_save','error':'target drift',
                'request_sha256':hashlib.sha256(encoded(q).encode()).hexdigest(),
                'binding':{k:q.get(k) for k in ('operation_id','action','account_id','list_id','id','expected','desired')}}

    def test_bound_live_pre_save_refusal_cancels_and_preserves_evidence(self):
        op=self.operation()
        def run(q):
            receipt=json.loads(self.b.operation(op['id'])['receipt'])
            self.assertEqual(encoded(q),receipt['native_request_bytes'])
            return self.response(q)
        self.b.native_runner=run
        result=self.b.dispatch(op['id'])
        self.assertEqual('cancelled',self.b.operation(op['id'])['state'])
        self.assertEqual('not_saved',result['outcome'])
        with self.assertRaises(Blocked):self.b.dispatch(op['id'])
        self.assertEqual(1,len(self.b.plan([self.r],self.s,True)['operations']))

    def test_wrong_hash_or_save_phase_stays_unknown(self):
        for changes in ({'request_sha256':'wrong','state':'cancelled'},{'phase':'save_started'},{'outcome':'unknown'},{'binding':{}}):
            with self.subTest(changes=changes):
                op=self.operation()
                self.b.native_runner=lambda q:{**self.response(q),**changes}
                returned=self.b.dispatch(op['id'])
                self.assertNotEqual('cancelled',returned.get('state'))
                self.assertEqual('unknown',self.b.operation(op['id'])['state'])
                self.b.db.execute('DELETE FROM operations');self.b.db.execute('DELETE FROM pairs');self.s['tasks']=[];self.s.pop('media',None)

    def test_concurrent_verified_never_cancelled(self):
        op=self.operation()
        def run(q):
            self.b.db.execute("UPDATE operations SET state='verified' WHERE id=?",(op['id'],))
            return self.response(q)
        self.b.native_runner=run;self.b.dispatch(op['id'])
        self.assertEqual('verified',self.b.operation(op['id'])['state'])

    def test_legacy_exception_stays_unknown(self):
        op=self.operation()
        def run(q):raise Blocked('save not issued')
        self.b.native_runner=run
        with self.assertRaises(Blocked):self.b.dispatch(op['id'])
        self.assertEqual('unknown',self.b.operation(op['id'])['state'])

class RecoveryOrderTests(unittest.TestCase):
    def test_stop_before_both_independent_observations(self):
        from recovery_evidence import stopped_before_observations
        from datetime import datetime,timezone,timedelta
        now=datetime.now(timezone.utc)
        at=lambda seconds:(now+timedelta(seconds=seconds)).isoformat()
        stop={'execution_stopped':True,'stop_evidence':'runner exited','stopped_at':at(-3)}
        stopped_before_observations(at(-5),stop,at(-2),at(-1))
        for core,media in ((at(-4),at(-1)),(at(-2),at(-4)),(at(10),at(-1)),(at(-2).split('+')[0],at(-1))):
            with self.subTest(core=core,media=media),self.assertRaises(Blocked):
                stopped_before_observations(at(-5),stop,core,media)
        with self.assertRaises(Blocked):stopped_before_observations(at(-5),{**stop,'stopped_at':at(-5)},at(-2),at(-1))

class TransportOutcomes(unittest.TestCase):
    def test_cli_nonzero_delivers_only_structured_outcome(self):
        import bridge
        from types import SimpleNamespace
        from unittest.mock import patch
        value={'adapter':'eventkit','protocol':1,'outcome':'not_saved','phase':'pre_save'}
        request={'provider':'eventkit','action':'update'}
        with patch('bridge.subprocess.run',return_value=SimpleNamespace(returncode=2,stdout=encoded(value),stderr='')):
            self.assertEqual(value,bridge.native(request))
        with patch('bridge.subprocess.run',return_value=SimpleNamespace(returncode=2,stdout='{"error":"save not issued"}',stderr='')):
            with self.assertRaises(Blocked):bridge.native(request)

    def test_retired_alarm_enable_preserves_configuration_and_ledger(self):
        case=test_bridge.Tests();case.setUp()
        try:
            before=case.b.config();count=case.b.db.execute('SELECT COUNT(*) FROM operations').fetchone()[0]
            with self.assertRaisesRegex(Blocked,'retired'):case.b.enable_multi({})
            self.assertEqual(before,case.b.config())
            self.assertEqual(count,case.b.db.execute('SELECT COUNT(*) FROM operations').fetchone()[0])
        finally:case.tearDown()
