import copy
import hashlib
import json
from pathlib import Path
from datetime import datetime, timezone, timedelta
import unittest
from unittest.mock import patch
from bridge import Blocked, encoded, sid, source_row
import media
import test_bridge


class MediaTests(unittest.TestCase):
    def setUp(self):
        test_bridge.Tests.setUp(self)
        p=patch('shortcuts_io.installed_template',return_value={'shortcut_id':'00000000-0000-4000-A000-000000000001','template_sha256':'a'*64})
        p.start();self.addCleanup(p.stop)
    tearDown = test_bridge.Tests.tearDown
    task = test_bridge.Tests.task
    pair = test_bridge.Tests.pair

    def page(self, content=''):
        properties = {k:v for k,v in self.r.items() if not k.startswith('_')}
        return {'id':self.r['url'],'page_last_edited_at':'2026-10-21T08:00:00Z',
          'text':f'<parent-data-source url="collection://{self.c["source_ds"]}"/>\n<properties>\n'+encoded(properties)+'\n</properties>\n<content>\n'+content+'\n</content>\n</page>'}

    def start(self, tags=None, content=''):
        if tags is not None: self.r['Tags'] = tags
        page = self.page(content)
        self.r = source_row(page,self.c['source_ds'])
        self.target = self.pair()
        self.observe([],[])
        return page

    def observe(self, tags, images):
        self.s['media'] = {self.target['id']:{'target_id':self.target['id'],'complete':True,
            'url':self.r['url'],'tags':tags,'images':images,'evidence':'independent native readback',
            'observed_at':datetime.now(timezone.utc).isoformat()}}

    def issue(self,page):
        op=media.plan(self.b,{'page':page,'snapshot':self.s})['operations'][0]
        self.b.claim(op['id'],self.r,self.s)
        packet=self.b.dispatch(op['id'])
        return op,packet

    def test_native_tags_flow_and_repeat(self):
        page=self.start(['考试'])
        op,p=self.issue(page)
        self.assertEqual({'tags':['考试']},p['fields'])
        self.assertEqual('unknown',self.b.operation(op['id'])['state'])
        with self.assertRaises(Blocked):self.b.dispatch(op['id'])
        with self.assertRaises(Blocked):self.b.cancel(op['id'])
        self.observe(['考试'],[])
        self.b.verify(op['id'],self.r,self.s)
        self.assertEqual([],media.plan(self.b,{'page':page,'snapshot':self.s})['operations'])
        self.assertEqual([],self.b.status()['pending'])

    def test_unknown_wrong_readback_never_retries(self):
        page=self.start(['考试']);op,_=self.issue(page)
        with self.assertRaises(Blocked):self.b.verify(op['id'],self.r,self.s)
        with self.assertRaises(Blocked):self.b.plan([self.r],self.s,True)
        with self.assertRaises(Blocked):media.plan(self.b,{'page':page,'snapshot':self.s})
        self.assertEqual('unknown',self.b.operation(op['id'])['state'])

    def test_core_or_source_mutation_blocks_verification(self):
        page=self.start(['考试']);op,_=self.issue(page);self.observe(['考试'],[])
        self.target['priority']=9
        with self.assertRaises(Blocked):self.b.verify(op['id'],self.r,self.s)
        self.target['priority']=0
        with self.assertRaises(Blocked):self.b.verify(op['id'],{**self.r,'Status':'Done'},self.s)
        self.b.verify(op['id'],self.r,self.s)

    def test_native_additions_protected(self):
        page=self.start(['考试'])
        self.observe(['个人新增'],[])
        with self.assertRaises(Blocked):media.plan(self.b,{'page':page,'snapshot':self.s})
        self.observe(['考试'],[])
        media.plan(self.b,{'page':page,'snapshot':self.s})
        self.observe(['考试','个人新增'],[])
        with self.assertRaises(Blocked):media.plan(self.b,{'page':page,'snapshot':self.s})
        with self.assertRaises(Blocked):self.b.plan([self.r],self.s,True)

    def test_timestamp_and_complete_readback_required(self):
        page=self.start(['考试']);op,_=self.issue(page);self.observe(['考试'],[])
        value=self.s['media'][self.target['id']]
        value['observed_at']='2020-01-01T00:00:00Z'
        with self.assertRaises(Blocked):self.b.verify(op['id'],self.r,self.s)
        self.observe(['考试'],[]);self.s['media'][self.target['id']]['complete']=False
        with self.assertRaises(Blocked):self.b.verify(op['id'],self.r,self.s)

    def test_changed_metadata_between_plan_and_claim(self):
        page=self.start(['考试'])
        op=media.plan(self.b,{'page':page,'snapshot':self.s})['operations'][0]
        self.observe(['手改'],[])
        with self.assertRaises(Blocked):self.b.claim(op['id'],self.r,self.s)
        self.assertEqual('prepared',self.b.operation(op['id'])['state'])

    def test_notions_native_image_block_and_asset_identity(self):
        ref='notion-file-block://space/file?name=photo.png'
        page=self.start(content='## 任务资料\n<image source="'+ref+'" />')
        self.assertEqual([hashlib.sha256(ref.encode()).hexdigest()],self.r['_task_details']['image_refs'])
        self.b.db.execute('UPDATE config SET value=?',(encoded({**self.c,'source_ids':[sid(self.r['url'])]}),))
        local=Path(self.tmp.name)/'image.png';local.write_bytes(b'\x89PNG\r\n\x1a\nfixture')
        key=self.r['_task_details']['image_refs'][0]
        media.assets(self.b,{'page':page,'assets':[{'source_key':key,'path':str(local)}]})
        op,p=self.issue(page)
        digest=hashlib.sha512(local.read_bytes()).hexdigest()
        self.assertEqual({'images':[digest]},p['fields'])
        self.assertEqual(local.read_bytes(),Path(p['image_files'][0]).read_bytes())
        self.observe([],[digest]);self.b.verify(op['id'],self.r,self.s)
        self.assertEqual([],media.plan(self.b,{'page':page,'snapshot':self.s})['operations'])

    def test_missing_original_does_not_downgrade(self):
        page=self.start(content='## 任务资料\n<image source="notion-file-block://x/y" />')
        with self.assertRaises(Blocked):media.plan(self.b,{'page':page,'snapshot':self.s})
        self.assertEqual([],self.b.status()['pending'])

    def test_clearing_tags_is_an_explicit_native_change(self):
        page=self.start(['考试']);self.observe(['考试'],[])
        media.plan(self.b,{'page':page,'snapshot':self.s})
        self.r['Tags']=[];page=self.page();self.r=source_row(page,self.c['source_ds'])
        core=self.b.plan([self.r],self.s,True)
        if core['operations']:
            op=core['operations'][0];self.b.claim(op['id'],self.r,self.s)
            self.target['body']='';self.b.verify(op['id'],self.r,self.s)
        op,p=self.issue(page)
        self.assertEqual({'tags':[]},p['fields']);self.observe([],[])
        self.b.verify(op['id'],self.r,self.s)

    def test_duplicate_images_not_hidden(self):
        with self.assertRaises(Blocked):
            media.observation({'target_id':'x','tags':['a','a'],'images':[],'complete':True,'evidence':'read','observed_at':'2026-10-21T00:00:00Z'},'x')
        value=media.observation({'target_id':'x','url':'','tags':[],'images':['a'*128,'a'*128],'complete':True,'evidence':'read','observed_at':'2026-10-21T00:00:00Z'},'x')
        self.assertEqual(2,len(value['images']))

    def test_body_tag_fallback_only_without_schema_field(self):
        page=self.start(content='## 任务资料\n标签：["考试","材料"]')
        self.assertEqual(['材料','考试'],media.desired(self.b,self.r)['tags'])
        with self.assertRaises(Blocked):media.desired(self.b,{**self.r,'Tags':['工作']})


    def test_silent_dispatch_persists_before_write_and_verifies_separately(self):
        page=self.start(['考试'])
        op=media.plan(self.b,{'page':page,'snapshot':self.s})['operations'][0]
        self.b.claim(op['id'],self.r,self.s)
        obs=self.s['media'][self.target['id']]
        def execute(*args, **kwargs):
            self.assertFalse(self.b.db.in_transaction)
            self.assertEqual('unknown',self.b.operation(op['id'])['state'])
            self.assertEqual(1,self.b.operation(op['id'])['dispatched'])
            self.assertEqual(1,args[2]['write_tags'])
            self.assertEqual(0,args[2]['write_images'])
            return {**obs,'tags':['考试']}
        with patch.object(self.b,'snapshot_request',return_value={}),patch('bridge.native',return_value=self.s),patch('shortcuts_io.read',return_value=obs),patch('shortcuts_io.run',side_effect=execute) as run:
            self.b.dispatch(op['id'],'00000000-0000-4000-A000-000000000001')
            with self.assertRaises(Blocked):self.b.dispatch(op['id'],'00000000-0000-4000-A000-000000000001')
            self.assertEqual(1,run.call_count)
        self.observe(['考试'],[])
        self.b.verify(op['id'],self.r,self.s)

    def test_silent_timeout_is_unknown_without_retry(self):
        page=self.start(['考试'])
        op=media.plan(self.b,{'page':page,'snapshot':self.s})['operations'][0]
        self.b.claim(op['id'],self.r,self.s)
        obs=self.s['media'][self.target['id']]
        with patch.object(self.b,'snapshot_request',return_value={}),patch('bridge.native',return_value=self.s),patch('shortcuts_io.read',return_value=obs),patch('shortcuts_io.run',side_effect=RuntimeError('timeout')) as run:
            with self.assertRaises(Blocked):self.b.dispatch(op['id'],'00000000-0000-4000-A000-000000000001')
            with self.assertRaises(Blocked):self.b.dispatch(op['id'],'00000000-0000-4000-A000-000000000001')
            self.assertEqual(1,run.call_count)
        self.assertEqual('unknown',self.b.operation(op['id'])['state'])

    def test_no_effect_resolution_requires_stop_and_exact_fresh_readback(self):
        page=self.start(['考试'])
        op=media.plan(self.b,{'page':page,'snapshot':self.s})['operations'][0]
        self.b.claim(op['id'],self.r,self.s)
        obs=self.s['media'][self.target['id']]
        with patch.object(self.b,'snapshot_request',return_value={}),patch('bridge.native',return_value=self.s),patch('shortcuts_io.read',return_value=obs),patch('shortcuts_io.run',side_effect=RuntimeError('timeout')):
            with self.assertRaises(Blocked):self.b.dispatch(op['id'],'00000000-0000-4000-A000-000000000001')
        self.observe([],[])
        q={'id':op['id'],'page':page,'snapshot':self.s}
        with self.assertRaises(Blocked):media.resolve_unchanged(self.b,q)
        q.update(execution_stopped=True,stop_evidence='test runner confirms cancelled',stopped_at=datetime.now(timezone.utc).isoformat())
        self.s['core_observed_at']=datetime.now(timezone.utc).isoformat()
        with self.assertRaisesRegex(Blocked,'stopped'):media.resolve_unchanged(self.b,q)
        self.observe(['个人新增'],[])
        with self.assertRaises(Blocked):media.resolve_unchanged(self.b,q)
        self.observe([],[])
        self.s['core_observed_at']=json.loads(self.b.operation(op['id'])['receipt'])['issued_at']
        with self.assertRaisesRegex(Blocked,'stopped'):media.resolve_unchanged(self.b,q)
        self.s['core_observed_at']=datetime.now(timezone.utc).isoformat()
        self.assertEqual('cancelled',media.resolve_unchanged(self.b,q)['state'])
        self.assertEqual(1,self.b.operation(op['id'])['dispatched'])
        self.assertEqual([],self.b.status()['pending'])
        with self.assertRaises(Blocked):self.b.dispatch(op['id'])

if __name__=='__main__':unittest.main()
