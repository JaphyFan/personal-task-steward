import copy
from datetime import datetime, timezone
import tempfile
import unittest
import uuid
from bridge import Bridge, Blocked, projection, normalized, native_fields, write_fields, source_row, observed, source_link, encoded, sid
import json
import hashlib

class Tests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.b=Bridge(self.tmp.name+'/registry.sqlite')
        self.c={'provider':'eventkit','sync_mode':'limited','source_ds':str(uuid.uuid4()),'account_id':'a','list_id':'l','timezone':'Asia/Shanghai',
                'title_property':'Task name','active_statuses':['Not Started','In Progress'],
                'done_status':'Done','archived_status':'Archived','completion_timestamp_policy':'preserve'}
        self.b.initialize(self.c)
        self.r={'url':'https://app.notion.com/p/'+uuid.uuid4().hex,'Task name':'test','Status':'Not Started',
                'Guard':'keep','_body_hash':'hash','_page_last_edited_at':'2026-10-16T00:00:00Z'}
        self.s={'complete':True,'account_id':'a','list_id':'l','tasks':[]}
    def tearDown(self): self.tmp.cleanup()
    def task(self,r=None):
        d=projection(r or self.r,self.c)
        f=native_fields(d,self.c)
        return {'id':str(uuid.uuid4()),'account_id':'a','list_id':'l','list_name':'list','url':f['url'],'name':f['name'],'body':f['body'],
                'completed':f['completed'],'due_has_time':d['native_has_time'],'due_date':f['due_date'] or f['allday_due_date'],
                'allday_due_date':f['allday_due_date'],'remind_me_date':f['remind_me_date'],
                'priority':f['priority'],'flagged':False,'alarms':([{'absolute':f['remind_me_date'],'relative':0}] if f['remind_me_date'] else []),'modification_date':'2026-10-16T00:00:00Z'}
    def pair(self):
        op=self.b.plan([self.r],self.s,True)['operations'][0]
        self.b.claim(op['id'],self.r,self.s)
        t=self.task(); self.s['tasks']=[t]
        self.b.verify(op['id'],self.r,self.s)
        self.s['media']={t['id']:{'parent_count':0,'child_count':0}}
        return t
    def test_repeat_is_zero(self):
        self.pair();self.assertEqual([],self.b.plan([self.r],self.s,True)['operations'])

    def test_done_keeps_alarm_and_notes_even_when_completion_projection_has_new_summary(self):
        self.r.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0})
        task=self.pair();task['completed']=True
        op=self.b.plan([self.r],self.s,True)['operations'][0]
        done={**self.r,'Status':'Done'}
        self.b.claim(op['id'],self.r,self.s);self.b.verify(op['id'],done,self.s)
        self.assertEqual([],self.b.plan([done],self.s,True)['operations'])
        self.assertEqual('2099-05-01T01:00:00+00:00',task['remind_me_date'])

    def test_done_keeps_historical_start_without_due_even_during_a_core_write(self):
        task=self.pair();task['start_date']='2020-05-01T01:00:00+00:00'
        self.b.db.execute('UPDATE pairs SET target=?',(encoded(task),))
        done={**self.r,'Status':'Done'}
        op=self.b.plan([done],self.s,True)['operations'][0]
        request=self.b.claim(op['id'],done,self.s)
        self.assertEqual({'completed':True},request['desired'])
        task['completed']=True
        self.b.verify(op['id'],done,self.s)
        self.assertEqual('2020-05-01T01:00:00+00:00',task['start_date'])
        self.assertEqual([],self.b.plan([done],self.s,True)['operations'])

    def test_relative_alarm_uses_observed_start_not_business_due(self):
        task=self.task()
        task.update(due_date='2099-05-01T03:00:00Z',start_date='2099-05-01T01:00:00Z',
            alarms=[{'absolute':None,'relative':-600}],remind_me_date=None)
        self.assertEqual(['2099-05-01T00:50:00+00:00'],normalized(task,self.c)['reminders'])
        task.pop('start_date')
        with self.assertRaisesRegex(Blocked,'relative'): normalized(task,self.c)
    def test_injected_native_dispatch_preserves_single_send(self):
        op=self.b.plan([self.r],self.s,True)['operations'][0]
        self.b.claim(op['id'],self.r,self.s)
        calls=[]
        self.b.native_runner=lambda q: (calls.append(q) or {'state':'PASS','id':'target'})
        self.b.dispatch(op['id'])
        self.assertEqual(1,len(calls))
        self.assertEqual('create',calls[0]['action'])
        with self.assertRaises(Blocked):self.b.dispatch(op['id'])
        self.assertEqual(1,len(calls))
    def test_claim_and_unknown_never_replay(self):
        op=self.b.plan([self.r],self.s,True)['operations'][0]
        self.b.claim(op['id'],self.r,self.s)
        with self.assertRaises(Blocked):self.b.claim(op['id'],self.r,self.s)
        with self.assertRaises(Blocked):self.b.plan([self.r],self.s,True)
        with self.assertRaises(Blocked):self.b.cancel(op['id'])
        with self.assertRaises(Blocked):self.b.verify(op['id'],self.r,self.s)
    def test_missing_target_stops_no_new_op(self):
        self.pair();self.s['tasks']=[]
        with self.assertRaises(Blocked):self.b.plan([self.r],self.s,True)
        self.assertEqual([],self.b.status()['pending'])
    def test_completion_protects_business_and_body(self):
        t=self.pair();t['completed']=True
        drift={**self.r,'Guard':'changed'}
        with self.assertRaises(Blocked):self.b.plan([drift],self.s,True)
        drift={**self.r,'_body_hash':'new'}
        with self.assertRaises(Blocked):self.b.plan([drift],self.s,True)
        op=self.b.plan([self.r],self.s,True)['operations'][0]
        q=self.b.claim(op['id'],self.r,self.s)
        self.assertEqual({'Status':'Done'},q['properties'])
        with self.assertRaises(Blocked):self.b.verify(op['id'],{**self.r,'Status':'Done','Guard':'bad'},self.s)
        self.b.verify(op['id'],{**self.r,'Status':'Done','_page_last_edited_at':'later'},self.s)
    def test_target_edit_or_move_stops(self):
        t=self.pair();t['name']='changed'
        with self.assertRaises(Blocked):self.b.plan([self.r],self.s,True)
        t['name']=self.r['Task name'];t['list_id']='elsewhere'
        with self.assertRaises(Blocked):self.b.plan([self.r],self.s,True)
    def test_archive_preserves_not_done(self):
        self.pair();r={**self.r,'Status':'Archived'}
        op=self.b.plan([r],self.s,True)['operations'][0]
        self.assertFalse(op['desired']['completed'])
        self.assertIsNone(op['desired']['reminder'])
        self.assertIn('已归档',op['desired']['body'])
    def test_archive_clears_schedule_without_reopening_completed_reminder(self):
        self.r.update({'date:Due:start':'2099-05-01','date:Due:is_datetime':0})
        task=self.pair()
        task.update(completed=True, completion_date='2026-12-06T09:19:29.000Z')
        self.b.db.execute('UPDATE pairs SET target=?',(encoded(task),))
        archived={**self.r,'Status':'Archived'}
        op=self.b.plan([archived],self.s,True)['operations'][0]
        request=self.b.claim(op['id'],archived,self.s)
        self.assertTrue(op['desired']['completed'])
        self.assertEqual([],op['desired']['reminders'])
        self.assertNotIn('completed',request['desired'])
    def test_dates_and_no_overdue_alarm(self):
        now=datetime(2026,10,16,1,tzinfo=timezone.utc)
        r={**self.r,'date:Due:start':'2026-10-17','date:Due:is_datetime':0}
        d=projection(r,self.c,now);self.assertEqual('2026-10-17T01:00:00+00:00',d['reminder'])
        self.assertEqual('2026-10-17',d['due'])
        r['date:Due:start']='2026-10-15';self.assertIsNone(projection(r,self.c,now)['reminder'])
        r.update({'date:Due:start':'2026-10-17T14:15:00+08:00','date:Due:is_datetime':1})
        self.assertEqual('2026-10-17T06:15:00+00:00',projection(r,self.c,now)['reminder'])
        r['date:Due:end']='2026-10-18'
        with self.assertRaises(Blocked):projection(r,self.c,now)
    def test_scope_and_unregistered_records_block(self):
        s={**self.s,'tasks':[self.task()]}
        with self.assertRaises(Blocked):self.b.plan([self.r],s,True)
        with self.assertRaises(Blocked):self.b.plan([self.r],self.s,False)
        with self.assertRaises(Blocked):self.b.initialize({**self.c,'list_id':'new'})
    def test_range_start_requires_exact_source_permission(self):
        r={**self.r,'date:Due:start':'2099-10-24T13:00:00+08:00',
           'date:Due:end':'2099-10-24T16:00:00+08:00','date:Due:is_datetime':1}
        original=copy.deepcopy(r)
        with self.assertRaises(Blocked):projection(r,self.c)
        c={**self.c,'date_range_start_source_ids':[sid(r['url'])]}
        d=projection(r,c)
        self.assertEqual('2099-10-24T05:00:00+00:00',d['native_due'])
        self.assertEqual(d['native_due'],d['reminder'])
        self.assertEqual(r,original)
        with self.assertRaises(Blocked):projection({**r,'url':'https://app.notion.com/p/'+uuid.uuid4().hex},c)
    def test_range_start_rejects_invalid_or_untimed_endpoints(self):
        r={**self.r,'date:Due:start':'2099-10-24T13:00:00+08:00',
           'date:Due:end':'2099-10-24T16:00:00+08:00','date:Due:is_datetime':1}
        c={**self.c,'date_range_start_source_ids':[sid(r['url'])]}
        for end in ['2099-10-24T12:00:00+08:00','2099-10-24T13:00:00+08:00','2099-10-24T16:00:00']:
            with self.assertRaises(Blocked):projection({**r,'date:Due:end':end},c)
        with self.assertRaises(Blocked):projection({**r,'date:Due:start':'2099-10-24T13:00:00'},c)
        with self.assertRaises(Blocked):projection({**r,'date:Due:is_datetime':0},c)
    def test_duplicate_source_and_unknown_creation_reconcile(self):
        with self.assertRaises(Blocked):self.b.plan([self.r,self.r],self.s,True)
        op=self.b.plan([self.r],self.s,True)['operations'][0]
        self.b.claim(op['id'],self.r,self.s)
        self.s['tasks']=[self.task(),self.task()]
        with self.assertRaises(Blocked):self.b.verify(op['id'],self.r,self.s)
        self.s['tasks']=self.s['tasks'][:1]
        self.b.verify(op['id'],self.r,self.s)
    def test_eventkit_all_day_alarm_separate(self):
        r={**self.r,'date:Due:start':'2099-10-17','date:Due:is_datetime':0}
        d=projection(r,self.c)
        self.assertEqual('2099-10-16T16:00:00+00:00',d['native_due'])
        self.assertEqual('2099-10-17T01:00:00+00:00',d['reminder'])
        t=self.task(r);self.assertEqual(observed(d),normalized(t,self.c))
        t['due_date']='2099-10-17T09:00:00+08:00'
        self.assertNotEqual(observed(d),normalized(t,self.c))
    def test_archive_preserves_source_due_in_notes(self):
        r={**self.r,'Status':'Archived','date:Due:start':'2099-10-17','date:Due:is_datetime':0}
        d=projection(r,self.c);self.assertIn('2099-10-17',d['body'])
        self.assertIsNone(d['native_due']);self.assertIsNone(d['native_day']);self.assertIsNone(d['reminder'])
    def test_retired_checkbox_is_not_business_completion(self):
        self.pair();r={**self.r,'Status':'Archived'}
        op=self.b.plan([r],self.s,True)['operations'][0];self.b.claim(op['id'],r,self.s)
        t=self.task(r);t['id']=self.s['tasks'][0]['id'];self.s['tasks']=[t];self.b.verify(op['id'],r,self.s)
        t['completed']=True
        plan=self.b.plan([r],self.s,True)
        self.assertTrue(all(o['kind']=='target_update' for o in plan['operations']))
    def test_midnight_date_type_change_writes_components(self):
        r={**self.r,'date:Due:start':'2020-10-17','date:Due:is_datetime':0}
        t=self.task(r)
        updated={**r,'date:Due:start':'2020-10-17T00:00:00+08:00','date:Due:is_datetime':1}
        fields=write_fields(projection(updated,self.c),t,self.c)
        self.assertIn('due_date',fields)
        self.assertEqual('2020-10-16T16:00:00+00:00',fields['due_date'])
    def test_day_transport_keeps_local_date(self):
        r={**self.r,'date:Due:start':'2099-10-17','date:Due:is_datetime':0}
        fields=native_fields(projection(r,self.c),self.c)
        self.assertEqual('2099-10-17T00:00:00+08:00',fields['allday_due_date'])
    def test_connector_appended_schema_keeps_complete_body(self):
        ds=self.c['source_ds'];body='正文\n</page> is literal content'
        text=f'<parent-data-source url="collection://{ds}"/>\n<properties>\n'+json.dumps(self.r)+'\n</properties>\n<iconMetadata>null</iconMetadata>\n<content>\n'+body+'\n</content>\n</page>\n\n<parent-data-source-schema url="collection://'+ds+'">\nSQL schema\n</parent-data-source-schema>'
        p={'id':self.r['url'],'text':text,'page_last_edited_at':'now'}
        result=source_row(p,ds)
        self.assertEqual(hashlib.sha256(body.encode()).hexdigest(),result['_body_hash'])
        p['text']=text.replace('schema url="collection://'+ds,'schema url="collection://'+str(uuid.uuid4()))
        with self.assertRaises(Blocked):source_row(p,ds)

    def test_notes_only_business_content(self):
        r={**self.r,'Outcome':'准备好材料','date:Due:start':'2099-05-01'}
        body=projection(r,self.c)['body']
        self.assertEqual('准备好材料',body)
        self.assertNotIn('NotionAppleBridge',body)
        self.assertNotIn('Notion Due:',body)
        self.assertEqual(r['url'],source_link(projection(r,self.c)['url']))

    def test_old_note_content_is_cleared_after_explicit_url_migration(self):
        t=self.pair()
        old='NotionAppleBridge/v1\nNotion: '+self.r['url']+'\nNotion Due: '+encoded({'kind':None,'value':None,'timezone':'Asia/Shanghai'})
        t['body']=old
        self.b.db.execute('UPDATE pairs SET target=?',(encoded(t),))
        op=self.b.plan([self.r],self.s,True)['operations'][0]
        self.assertEqual({'body':''},write_fields(op['desired'],t,self.c))

    def test_shared_list_requires_managed_source_and_identity_scope(self):
        t=self.pair();c={**self.c,'managed_only':True,'source_ids':[sid(self.r['url'])]}
        self.b.db.execute('UPDATE config SET value=?',(encoded(c),))
        q=self.b.snapshot_request()
        self.assertEqual([self.r['url']],q['source_urls'])
        self.assertEqual([t['id']],q['target_ids'])
        with self.assertRaises(Blocked):self.b.plan([self.r],self.s,True)
        self.s.update({k:q[k] for k in ('source_urls','target_ids')})
        self.assertEqual([],self.b.plan([self.r],self.s,True)['operations'])

    def test_authorized_relocation_preserves_dates_and_audit(self):
        t=self.pair();after={**t,'list_id':'personal','body':''}
        self.b.db.execute('UPDATE config SET value=?',(encoded({**self.c,'source_ids':[sid(self.r['url'])]}),))
        q={'operation_id':str(uuid.uuid4()),'source_id':source_link(t['url']).rsplit('/',1)[1],
           'source':self.r,'before':copy.deepcopy(t),'after':after,'receipt':{'before':copy.deepcopy(t),'after':after},'destination_list_id':'personal'}
        q['source_id']=sid(q['source_id'])
        bad=copy.deepcopy(q);bad['after']['remind_me_date']='2099-01-01T00:00:00Z';bad['receipt']['after']=bad['after']
        with self.assertRaises(Blocked):self.b.accept_relocation(bad)
        self.assertEqual('l',self.b.config()['list_id'])
        result=self.b.accept_relocation(q)
        self.assertEqual('verified',result['state'])
        self.assertEqual('personal',self.b.config()['list_id'])
        self.assertEqual([],self.b.status()['pending'])
        with self.assertRaises(Blocked):self.b.accept_relocation(q)

if __name__=='__main__':unittest.main()
