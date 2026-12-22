import copy
import unittest
from urllib.parse import parse_qs, urlparse

import test_bridge
from bridge import Blocked, encoded, native_fields, projection, source_row, write_fields
from task_details import DetailsError, note_lines, parse_details, priority, tags


class DetailTests(unittest.TestCase):
    setUp = test_bridge.Tests.setUp
    tearDown = test_bridge.Tests.tearDown
    task = test_bridge.Tests.task
    pair = test_bridge.Tests.pair

    def page(self, content):
        text = f'<parent-data-source url="collection://{self.c["source_ds"]}"/>\n<properties>\n'
        text += encoded({k:v for k,v in self.r.items() if not k.startswith('_')})
        text += '\n</properties>\n<content>\n' + content + '\n</content>\n</page>'
        return {'id':self.r['url'], 'text':text, 'page_last_edited_at':'2026-10-21T07:00:00Z'}

    def test_priority_source_to_native(self):
        for value, expected in [(None,0),('',0),('High',1),('Medium',5),('Low',9)]:
            self.assertEqual(expected, native_fields(projection({**self.r,'Priority':value},self.c),self.c)['priority'])
        for value in ['Urgent',3,True,[],{}]:
            with self.assertRaises(DetailsError):
                priority({'Priority':value})

    def test_priority_only_update_preserves_dates_and_identity(self):
        self.r.update({'Priority':'Low','date:Due:start':'2099-05-01'})
        before = self.pair()
        self.r['Priority'] = 'High'
        op = self.b.plan([self.r],self.s,True)['operations'][0]
        request = self.b.claim(op['id'],self.r,self.s)
        self.assertEqual(before['id'],request['id'])
        self.assertEqual({'priority':1},request['desired'])
        with self.assertRaises(Blocked):
            self.b.verify(op['id'],self.r,self.s)
        self.s['tasks'][0] = {**before,'priority':1}
        self.b.verify(op['id'],self.r,self.s)
        self.assertEqual([],self.b.plan([self.r],self.s,True)['operations'])

    def test_apple_priority_drift_is_not_overwritten(self):
        target = self.pair()
        target['priority'] = 5
        with self.assertRaises(Blocked):
            self.b.plan([self.r],self.s,True)

    def test_empty_priority_clears_previous_value(self):
        self.r['Priority'] = 'High'
        target = self.pair()
        self.r['Priority'] = None
        self.assertEqual({'priority':0},write_fields(projection(self.r,self.c),target,self.c))

    def test_tags_are_exact_sorted_business_text(self):
        self.r['Tags'] = '["学生端","教师端","学生端"]'
        self.assertEqual(['学生端','教师端'],tags(self.r))
        body = projection(self.r,self.c)['body']
        self.assertNotIn('标签：',body)
        self.assertNotIn('#',body)
        for value in ['考试,学习','{}',[None],['a\nb'],[' 考试'],['考试 '],['考试\t']]:
            with self.assertRaises(DetailsError):
                tags({'Tags':value})

    def test_address_and_images_extracted_from_source(self):
        content = ('保留原文\n## 任务资料\n地址：上海市某路 12 号 & 3楼\n'
                   '![准考证](https://example.test/private.png?signature=secret&expires=1)\n'
                   '![](file-upload://image-id)\n## 其他\n保留原文')
        row = source_row(self.page(content),self.c['source_ds'])
        self.assertEqual(['准考证',''],row['_task_details']['images'])
        body = projection(row,self.c)['body']
        self.assertNotIn('图片：',body)
        self.assertNotIn('打开上方',body)
        self.assertNotIn('signature',body)
        self.assertNotIn('file-upload',body)
        link = next(line.removeprefix('地图：') for line in body.splitlines() if line.startswith('地图：'))
        self.assertEqual(['上海市某路 12 号 & 3楼'],parse_qs(urlparse(link).query)['q'])
        self.assertNotIn('secret',encoded(row['_task_details']))

    def test_details_removal_updates_notes_without_dates(self):
        self.r['_task_details'] = {'address':'考场一楼','images':['准考证']}
        self.r['Tags'] = ['考试']
        target = self.pair()
        updated = {**self.r,'Tags':[], '_task_details':{'address':'','images':[]}}
        fields = write_fields(projection(updated,self.c),target,self.c)
        self.assertEqual({'body':''},fields)

    def test_source_details_change_conflicts_with_completion(self):
        target = self.pair()
        target['completed'] = True
        row = copy.deepcopy(self.r)
        row['_task_details'] = {'address':'新考场','images':[]}
        with self.assertRaises(Blocked):
            self.b.plan([row],self.s,True)

    def test_no_section_keeps_existing_source_shape(self):
        row = source_row(self.page('原正文'),self.c['source_ds'])
        self.assertNotIn('_task_details',row)
        self.assertEqual([],note_lines(row))

    def test_summary_uses_actionable_sections_without_machine_content(self):
        from task_details import parse_summary, summary_lines
        content = ('## 完成标准\n- [ ] A4 打印准考证\n- [x] 已报名\n'
                   '## 备注\n携带身份证\n报名：https://example.test/info\n'
                   '## 提醒安排\n时区：Asia/Shanghai\n提醒1：按截止时间\n'
                   '## 任务资料\n![材料](https://example.test/image.png)')
        summary = parse_summary(content, self.r['url'])
        self.assertEqual(['A4 打印准考证', '携带身份证', '报名：https://example.test/info'], summary)
        self.assertEqual(['A4 打印准考证', '携带身份证', '报名：https://example.test/info'],
                         summary_lines({'Outcome': 'A4 打印准考证', '_task_summary': summary}))

    def test_explicit_summary_wins_and_own_url_is_omitted(self):
        from task_details import parse_summary
        content = ('## 执行摘要\n带身份证到一楼\n' + self.r['url'] +
                   '\n## 完成标准\n旧长说明\n## 备注\n其他说明')
        self.assertEqual(['带身份证到一楼'], parse_summary(content, self.r['url']))

    def test_summary_skips_code_completed_images_and_duplicates(self):
        from task_details import parse_summary
        content = ('## 备注\n带证件\n带证件\n```json\n{"password":"hidden"}\n```\n'
                   '- [x] 已完成\n![图](https://example.test/image)\n<empty-block/>')
        self.assertEqual(['带证件'], parse_summary(content, self.r['url']))

    def test_summary_keeps_links_whole_and_signals_truncation(self):
        from task_details import parse_summary
        content = '## 备注\n' + '\n'.join('第 %s 项需要携带材料' % i for i in range(12))
        summary = parse_summary(content, self.r['url'])
        self.assertLessEqual(len(summary), 7)
        self.assertEqual('更多内容见 Notion', summary[-1])

    def test_examples_and_duplicate_sections_do_not_silently_change_task(self):
        self.assertIsNone(parse_details('```text\n## 任务资料\n地址：示例\n```'))
        for content in ['## 任务资料\n地址：A\n地址：B',
                        '## 任务资料\n地址：A\n## 任务资料\n地址：B',
                        '## 任务资料\n未经定义的内容',
                        '## 任务资料\n```text\n地址：示例\n```']:
            with self.assertRaises(DetailsError):
                parse_details(content)


if __name__ == '__main__':
    unittest.main()


class SummarySeparatorTests(unittest.TestCase):
    def test_template_horizontal_rules_do_not_become_notes(self):
        from task_details import parse_summary
        self.assertEqual(['实际内容','普通---文字'],parse_summary('## 备注\n---\n***\n_ _ _\n实际内容\n普通---文字','https://app.notion.com/p/'+'1'*32))
