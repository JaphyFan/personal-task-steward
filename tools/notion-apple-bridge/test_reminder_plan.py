import copy
from datetime import datetime, timezone
from unittest.mock import patch
import uuid

from test_bridge import Tests
from bridge import Blocked, projection, normalized, write_fields, native_fields, observed, encoded, sid, source_row
from reminder_plan import PlanError, parse_section, propose, resolve


class MultiTests(Tests):
    # Reuse fixtures, without re-running inherited tests.
    def setUp(self):
        super().setUp()
        self.c['multi_reminder_mode']='separate_roles'
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        self.r.update({'date:Due:start':'2099-05-10T10:00:00+08:00','date:Due:is_datetime':1})

    def task(self,r=None):
        d=projection(r or self.r,self.c)
        f=native_fields(d,self.c)
        return {'id':str(uuid.uuid4()),'account_id':'a','list_id':'l','list_name':'list','url':f['url'],'name':f['name'],'body':f['body'],
                'completed':f['completed'],'due_has_time':d['native_has_time'],'due_date':d['native_due'],
                'allday_due_date':d['native_day'],'remind_me_date':d['reminder'],'priority':0,
                'alarms':[{'absolute':v,'relative':0} for v in reversed(d['reminders'])],
                'modification_date':'2026-10-16T00:00:00Z'}

    def plan_exam(self):
        self.r['_reminder_plan']=propose(self.r,'考试')['plan']

    def source_page(self,row=None,body=''):
        row=row or self.r
        text=f'<parent-data-source url="collection://{self.c["source_ds"]}"/>\n<properties>\n'+encoded({k:v for k,v in row.items() if not k.startswith('_')})+'\n</properties>\n<content>\n'+body+'\n</content>\n</page>'
        return {'id':row['url'],'text':text,'page_last_edited_at':row['_page_last_edited_at']}

    def test_multi_projection_and_order(self):
        self.plan_exam()
        d=projection(self.r,self.c)
        self.assertEqual(['2099-05-10T01:00:00+00:00'],d['reminders'])
        self.assertEqual(observed(d),normalized(self.task(),self.c))
        self.pair()
        self.assertEqual([],self.b.plan([self.r],self.s,True)['operations'])

    def test_rule_change_without_due_writes_only_alarms(self):
        t=self.pair();self.plan_exam()
        op=self.b.plan([self.r],self.s,True)['operations'][0]
        self.assertEqual({'remind_me_date':op['desired']['reminders'][0]},write_fields(op['desired'],t,self.c))

    def test_due_change_preserves_identity(self):
        self.plan_exam();before=self.pair()
        self.r['date:Due:start']='2099-05-12T10:00:00+08:00'
        op=self.b.plan([self.r],self.s,True)['operations'][0]
        self.b.claim(op['id'],self.r,self.s)
        after=self.task();after['id']=before['id'];self.s['tasks']=[after]
        self.b.verify(op['id'],self.r,self.s)
        self.assertEqual([],self.b.plan([self.r],self.s,True)['operations'])

    def test_partial_expired_and_no_replay(self):
        self.plan_exam()
        d=projection(self.r,self.c,datetime(2099,5,4,tzinfo=timezone.utc))
        self.assertEqual(['2099-05-10T01:00:00+00:00'],d['reminders'])
        self.assertEqual([],projection(self.r,self.c,datetime(2099,5,11,tzinfo=timezone.utc))['reminders'])

    def test_claim_drops_only_elapsed_new_alarm(self):
        self.plan_exam()
        op=self.b.plan([self.r],self.s,True)['operations'][0]
        d=op['desired'];d['reminders'][0]='2000-01-01T00:00:00+00:00'
        self.b.db.execute('UPDATE operations SET desired=? WHERE id=?',(encoded(d),op['id']))
        q=self.b.claim(op['id'],self.r,self.s)
        self.assertIsNone(q['desired']['remind_me_date'])
        self.assertEqual([],self.b.operation(op['id'])['desired']['reminders'])

    def test_server_truncation_cannot_verify(self):
        self.plan_exam();op=self.b.plan([self.r],self.s,True)['operations'][0]
        self.b.claim(op['id'],self.r,self.s)
        t=self.task();t['alarms']=[];t['remind_me_date']=None
        self.s['tasks']=[t]
        with self.assertRaises(Blocked):self.b.verify(op['id'],self.r,self.s)
        self.assertEqual(0,self.b.status()['pairs'])
        self.assertEqual(1,len(self.b.status()['pending']))

    def test_two_requires_capability(self):
        self.plan_exam()
        with self.assertRaises(Blocked):projection(self.r,{**self.c,'multi_reminder_mode':None})

    def test_single_scalar_registry_compatible(self):
        t=self.pair()
        self.assertEqual(observed(projection(self.r,self.c)),normalized(t,self.c))
        self.assertEqual([],self.b.plan([self.r],self.s,True)['operations'])

    def test_raw_terminal_projection_does_not_schedule_new_alarms(self):
        self.plan_exam();t=self.pair()
        for status in ['Done','Archived']:
            r={**self.r,'Status':status};d=projection(r,self.c)
            self.assertEqual([],d['reminders'])
            self.assertIsNone(write_fields(d,t,self.c)['remind_me_date'])
            self.assertEqual(status=='Done',d['completed'])

    def test_completed_writeback_keeps_alarm_history_and_repeat_is_zero(self):
        self.plan_exam();t=self.pair();t['completed']=True
        history=list(t['alarms'])
        op=self.b.plan([self.r],self.s,True)['operations'][0]
        self.assertEqual({'Status':'Done'},self.b.claim(op['id'],self.r,self.s)['properties'])
        self.r['Status']='Done';self.b.verify(op['id'],self.r,self.s)
        self.assertEqual([],self.b.plan([self.r],self.s,True)['operations'])
        self.assertEqual(history,t['alarms'])
        self.assertEqual([],self.b.plan([self.r],self.s,True)['operations'])

    def test_partial_scope_keeps_other_pairs(self):
        first=self.pair()
        other={**self.r,'url':'https://app.notion.com/p/'+uuid.uuid4().hex}
        first_id,other_id=sid(self.r['url']),sid(other['url'])
        self.c.update({'managed_only':True,'source_ids':[first_id,other_id]})
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        q=self.b.snapshot_request([other_id]);snap={**q,'complete':True,'tasks':[]}
        op=self.b.plan([other],snap,True)['operations'][0]
        self.b.claim(op['id'],other,snap)
        target=self.task(other);snap['tasks']=[target]
        self.b.verify(op['id'],other,snap)
        self.assertEqual(2,self.b.status()['pairs'])
        q=self.b.snapshot_request([other_id]);snap={**q,'complete':True,'tasks':[target]}
        self.assertEqual([],self.b.plan([other],snap,True)['operations'])
        self.assertEqual(first['id'],self.b.db.execute('SELECT target_id FROM pairs WHERE source_id=?',(first_id,)).fetchone()[0])

    def test_enroll_is_audited_single_new_source(self):
        self.pair();self.c.update({'managed_only':True,'source_ids':[sid(self.r['url'])]})
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        row={**self.r,'url':'https://app.notion.com/p/'+uuid.uuid4().hex}
        q={'operation_id':str(uuid.uuid4()),'new_task':True,'page':self.source_page(row)}
        self.b.enroll(q)
        self.assertIn(sid(row['url']),self.b.config()['source_ids'])
        self.assertEqual(1,self.b.status()['pairs'])
        with self.assertRaises(Blocked):self.b.enroll(q)

    def test_source_body_parse_and_bad_section_stop(self):
        section=propose(self.r,'考试')['content']
        row=source_row(self.source_page(body='保留正文\n'+section+'\n## 其他\n原内容'),self.c['source_ds'])
        self.assertEqual(propose(self.r,'考试')['plan'],row['_reminder_plan'])
        with self.assertRaises(PlanError):parse_section(section+'\n提醒3：提前 1 分钟')
        with self.assertRaises(PlanError):parse_section(section+'\n'+section)

    def test_connector_escaped_clock_colons_preserve_exact_reminder_semantics(self):
        for rule in ['指定时间 2099-05-10T09:00:00+08:00','提前 1 天 20:00']:
            section='## 提醒安排\n类型：自定义\n时区：Asia/Shanghai\n提醒1：'+rule
            self.assertEqual(parse_section(section),parse_section(section.replace(':',r'\:')))
        for rule in [r'指定时间 2099-05-10T09\:00\:00',r'指定时间 2099-05-10T09\:00\:00+99\:99']:
            with self.assertRaises(PlanError):parse_section('## 提醒安排\n类型：自定义\n时区：Asia/Shanghai\n提醒1：'+rule)

    def test_connector_soft_break_fields_preserve_both_role_rules(self):
        content='## 提醒安排\n\n类型：自定义<br />时区：Asia/Shanghai<br />提醒1：提前 60 分钟<br />提醒2：按截止时间'
        self.assertEqual(parse_section(content.replace('<br />','\n')),parse_section(content))
        with self.assertRaises(PlanError):parse_section(content+'<br />## 伪造标题')

    def test_date_only_exam_does_not_invent_start_time(self):
        row={**self.r,'date:Due:start':'2099-05-10','date:Due:is_datetime':0}
        p=propose(row,'考试',self.c['timezone'])['plan']
        self.assertEqual(['2099-05-03T12:00:00+00:00','2099-05-09T12:00:00+00:00'],resolve(p,row,datetime.now(timezone.utc))['times'])
        timed=propose(self.r,'考试')['plan']
        with self.assertRaises(PlanError):resolve(timed,row,datetime.now(timezone.utc))

    def test_no_due_no_invention_and_title_classification(self):
        row={**self.r,'date:Due:start':None,'Task name':'复习考试资料'}
        p=propose(row)
        self.assertEqual('普通',p['plan']['type'])
        self.assertEqual([],resolve(p['plan'],row,datetime.now(timezone.utc))['times'])
        self.assertEqual('考试',propose({**row,'Task name':'参加英语考试'})['plan']['type'])

    def test_future_title_edit_does_not_rewrite_elapsed_alarms(self):
        self.plan_exam();t=self.pair()
        for alarm in t['alarms']:alarm['absolute']='2000-01-01T00:00:00+00:00' if alarm==t['alarms'][0] else '2000-01-02T00:00:00+00:00'
        t['remind_me_date']=t['alarms'][0]['absolute'] if len(t['alarms'])==1 else None
        self.b.db.execute('UPDATE pairs SET target=?',(encoded(t),))
        self.r['Task name']='更明确的标题'
        op=self.b.plan([self.r],self.s,True)['operations'][0]
        self.assertEqual({'name':self.r['Task name']},write_fields(op['desired'],t,self.c))

    def test_recovery_requires_exact_archived_source(self):
        self.r['Status']='Archived'
        # Establish the original active pair then archive through the normal path.
        active={**self.r,'Status':'Not Started'};self.r=active;self.pair()
        self.r={**self.r,'Status':'Archived'}
        op=self.b.plan([self.r],self.s,True)['operations'][0];self.b.claim(op['id'],self.r,self.s)
        before=self.task();before['id']=self.s['tasks'][0]['id'];self.s['tasks']=[before]
        page=self.source_page();row=source_row(page,self.c['source_ds'])
        self.r['_body_hash']=row['_body_hash']
        self.b.db.execute('UPDATE operations SET source=? WHERE id=?',(encoded(self.r),op['id']))
        self.b.verify(op['id'],self.r,self.s)
        after={**before,'name':'隔离验收'}
        request={'action':'update','id':before['id'],'account_id':'a','list_id':'l','expected':before,'desired':{'name':'隔离验收'}}
        q={'purpose':'isolation_test_cleanup','operation_id':str(uuid.uuid4()),'page':page,'before':before,'steps':[{'request':request,'receipt':after}], 'snapshot':{**self.s,'tasks':[after]}}
        result=self.b.prepare_test_recovery(q)
        recovery=result['operations'][0]
        self.assertEqual('prepared',recovery['state'])
        self.assertEqual(before['id'],recovery['target_before']['id'])
        self.b.claim(recovery['id'],self.r,q['snapshot'])
        self.b.verify(recovery['id'],self.r,self.s)
        self.assertEqual([],self.b.status()['pending'])

    def test_permission_addition_is_exact_and_audited(self):
        from pathlib import Path
        import json
        self.c.update({'managed_only':True,'source_ids':[sid(self.r['url'])]})
        self.b.db.execute('UPDATE config SET value=?',(encoded(self.c),))
        path=Path(self.tmp.name)/'allow.json'
        before={'account_id':'a','list_ids':['l','untouched'],'managed_sources':{'l':[],'untouched':['keep']},'create_names':[]}
        path.write_text(encoded(before))
        q={'source_id':sid(self.r['url']),'operation_id':str(uuid.uuid4())}
        self.assertEqual('verified',self.b.authorize_enrolled(q,path)['state'])
        after=json.loads(path.read_text())
        self.assertEqual([self.r['url']],after['managed_sources']['l'])
        self.assertEqual(['keep'],after['managed_sources']['untouched'])
        self.assertEqual('already_allowed',self.b.authorize_enrolled(q,path)['state'])
        self.assertEqual([],self.b.status()['pending'])

    def test_multi_gate_rejects_later_alarm_loss(self):
        self.plan_exam();receipt=self.task()
        truncated=copy.deepcopy(receipt)
        truncated['alarms']=truncated['alarms'][:1]
        truncated['remind_me_date']=truncated['alarms'][0]['absolute']
        q={'operation_id':str(uuid.uuid4()),'phone_confirmed':True,'phone_evidence':'user response',
           'evidence_id':'test','receipt':receipt,'settled_readback':truncated,'settled_observed_at':'2099-05-11T00:00:00Z'}
        with self.assertRaises(Blocked):self.b.enable_multi(q)
        q['settled_readback']=receipt;q['phone_confirmed']=False
        with self.assertRaises(Blocked):self.b.enable_multi(q)

    def test_multi_gate_rejects_immediate_readback(self):
        self.plan_exam();receipt=self.task()
        q={'operation_id':str(uuid.uuid4()),'phone_confirmed':True,'phone_evidence':'user response',
           'evidence_id':'test','receipt':receipt,'settled_readback':receipt,'settled_observed_at':'2026-10-21T00:00:00Z'}
        with self.assertRaises(Blocked):self.b.enable_multi(q)

# The original suite is run separately; this subclass only contributes new cases.
for name in list(Tests.__dict__):
    if name.startswith('test_') and name not in MultiTests.__dict__:
        setattr(MultiTests,name,None)
del Tests
