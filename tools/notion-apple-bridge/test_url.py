import unittest

import test_bridge
from bridge import projection, native_fields, normalized, Blocked, sid
import shortcuts_io
import media


class URLTests(unittest.TestCase):
    setUp = test_bridge.Tests.setUp
    tearDown = test_bridge.Tests.tearDown
    task = test_bridge.Tests.task
    pair = test_bridge.Tests.pair
    def test_link_is_url_and_notes_are_task_content(self):
        row = {**self.r, 'Outcome': '准备材料'}
        desired = projection(row, self.c)
        self.assertEqual(row['url'], desired.get('url'))
        self.assertEqual('准备材料', desired['body'])
        self.assertEqual(row['url'], native_fields(desired, self.c).get('url'))

    def test_no_content_means_empty_notes(self):
        self.assertEqual('', projection(self.r, self.c)['body'])

    def test_url_initialization_required_without_tags_or_images(self):
        plan = self.b.plan([self.r], self.s, True)
        self.assertEqual('create', plan['operations'][0]['kind'])
        self.assertEqual([sid(self.r['url'])], plan['media_required'])

    def test_unpaired_completed_task_does_not_require_url_initialization(self):
        plan = self.b.plan([{**self.r, 'Status':'Done'}], self.s, True)
        self.assertEqual([], plan['operations'])
        self.assertEqual([], plan['media_required'])

    def test_paired_task_requires_visible_url_even_without_core_changes(self):
        self.pair()
        plan = self.b.plan([self.r], self.s, True)
        self.assertEqual([], plan['operations'])
        self.assertEqual([sid(self.r['url'])], plan['media_required'])

    def test_ordinary_sync_rejects_legacy_link_only(self):
        target = self.task()
        target.pop('url', None)
        target['body'] = 'Notion: ' + self.r['url']
        with self.assertRaises(Blocked):
            normalized(target, self.c)

    def test_native_locator_accepts_empty_notes_with_exact_target_fields(self):
        target = {'id':'id','name':'task','body':'','list_name':'个人','url':self.r['url']}
        request = shortcuts_io.read_request(target)
        self.assertEqual('', request['match_notes'])
        self.assertEqual('task', request['match_title'])
        self.assertEqual('个人', request['match_list'])
        self.assertEqual(0, request['write_url'])

    def test_visible_url_is_part_of_independent_observation(self):
        value = shortcuts_io.parse_readback('URL:\n'+self.r['url']+'\nTags:\n\nImages:\n','id','shortcut')
        self.assertEqual(self.r['url'], value['url'])
        with self.assertRaises(ValueError):
            shortcuts_io.parse_readback('Tags:\n\nImages:\n','id','shortcut')

    def test_missing_visible_url_observation_cannot_count_as_verified(self):
        value={'target_id':'id','tags':[],'images':[],'complete':True,
               'evidence':'read','observed_at':'2026-10-26T00:00:00Z'}
        with self.assertRaises(Blocked):
            media.observation(value,'id')


if __name__ == '__main__':
    unittest.main()
