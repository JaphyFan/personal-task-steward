import copy
import unittest
import uuid
from bridge import Blocked
import task_graph


class GraphTests(unittest.TestCase):
    def setUp(self):
        self.ds=str(uuid.uuid4());self.a=str(uuid.uuid4());self.b=str(uuid.uuid4())
        self.url=lambda key:'https://app.notion.com/p/'+key.replace('-','')
        self.schema={'url':'collection://'+self.ds,'schema':{k:{'type':'relation','dataSourceUrl':'collection://'+self.ds} for k in ('Parent Task','Subtasks')}}
        self.rows=[{'url':self.url(self.a),'Parent Task':[],'Subtasks':[self.url(self.b)]},
                   {'url':self.url(self.b),'Parent Task':[self.url(self.a)],'Subtasks':[]}]

    def topology(self,rows=None): return task_graph.topology(rows or self.rows,self.schema,'Parent Task','Subtasks',self.ds)

    def test_same_database_relation_edges_are_closed_and_bidirectional(self):
        value=self.topology();self.assertEqual([self.a],value['roots'])
        broken=copy.deepcopy(self.rows);broken[1]['Parent Task']=[]
        with self.assertRaises(Blocked): self.topology(broken)

    def test_missing_schema_or_missing_children_is_not_flat(self):
        self.schema['schema'].pop('Subtasks')
        with self.assertRaisesRegex(Blocked,'schema_not_configured'): self.topology()

    def test_cycles_and_outside_boundary_are_rejected(self):
        broken=copy.deepcopy(self.rows);broken[0]['Parent Task']=[self.url(self.b)];broken[1]['Subtasks']=[self.url(self.a)]
        with self.assertRaisesRegex(Blocked,'cycle'): self.topology(broken)
        with self.assertRaisesRegex(Blocked,'incomplete'): self.topology(self.rows[:1])

    def test_unverified_second_subtask_level_is_rejected_before_native_planning(self):
        grand=str(uuid.uuid4());rows=copy.deepcopy(self.rows)
        rows[1]['Subtasks']=[self.url(grand)]
        rows.append({'url':self.url(grand),'Parent Task':[self.url(self.b)],'Subtasks':[]})
        with self.assertRaisesRegex(Blocked,'native_task_depth_unsupported'):
            self.topology(rows)

    def test_unverified_native_nested_tree_cannot_be_silently_flattened(self):
        grand=str(uuid.uuid4());targets={self.a:{'id':'a'},self.b:{'id':'b'},grand:{'id':'c'}}
        observations={'a':{'parent_count':0,'parent_urls':[],'child_count':1,'child_urls':[self.url(self.b)]},
            'b':{'parent_count':1,'parent_urls':[self.url(self.a)],'child_count':1,'child_urls':[self.url(grand)]},
            'c':{'parent_count':1,'parent_urls':[self.url(self.b)],'child_count':0,'child_urls':[]}}
        with self.assertRaisesRegex(Blocked,'native_task_depth_unsupported'):
            task_graph.native_topology(observations,targets)

    def test_parent_count_detects_an_unregistered_parent_without_url(self):
        targets={self.a:{'id':'a'},self.b:{'id':'b'}}
        observations={'a':{'parent_count':1,'parent_urls':[],'child_count':0,'child_urls':[]},
                      'b':{'parent_count':0,'parent_urls':[],'child_count':0,'child_urls':[]}}
        with self.assertRaisesRegex(Blocked,'opaque'): task_graph.native_topology(observations,targets)

    def test_native_reverse_edges_and_duplicates_are_checked(self):
        targets={self.a:{'id':'a'},self.b:{'id':'b'}}
        observations={'a':{'parent_count':0,'parent_urls':[],'child_count':1,'child_urls':[self.url(self.b)]},
                      'b':{'parent_count':0,'parent_urls':[],'child_count':0,'child_urls':[]}}
        with self.assertRaisesRegex(Blocked,'reverse'): task_graph.native_topology(observations,targets)
