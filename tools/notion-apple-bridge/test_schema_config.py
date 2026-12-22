import copy
import json
from bridge import Bridge,encoded
import unittest
from bridge import Blocked
import test_bridge
import schema_config


class SchemaTests(unittest.TestCase):
    setUp=test_bridge.Tests.setUp
    tearDown=test_bridge.Tests.tearDown

    def schema(self): return {'url':'collection://'+self.c['source_ds'],'schema':{'Task name':{'type':'title'}}}

    def verified_proof(self):
        before=self.schema();op=schema_config.plan(self.b,before)['operation']
        schema_config.apply(self.b,op['id'],before)
        after=copy.deepcopy(before)
        for key,reverse in (('Parent Task','children-id'),('Subtasks','parent-id')):
            after['schema'][key]={'type':'relation','dataSourceUrl':'collection://'+self.c['source_ds'],
                'propertyUrl':'collectionProperty://'+self.c['source_ds']+'/'+reverse}
        schema_config.settle(self.b,op['id'],after)
        return self.b.operation(op['id']),after

    def test_schema_request_is_explicit_once_and_preserves_existing_fields(self):
        before=self.schema();op=schema_config.plan(self.b,before)['operation']
        request=schema_config.apply(self.b,op['id'],before)
        self.assertEqual(self.c['source_ds'],request['connector_request']['data_source_id'])
        self.assertIn('ADD COLUMN "Parent Task"',request['connector_request']['statements'])
        with self.assertRaises(Blocked): schema_config.apply(self.b,op['id'],before)
        after=copy.deepcopy(before)
        for key,reverse in (('Parent Task','children-id'),('Subtasks','parent-id')):
            after['schema'][key]={'type':'relation','dataSourceUrl':'collection://'+self.c['source_ds'],
                'propertyUrl':'collectionProperty://'+self.c['source_ds']+'/'+reverse}
        result=schema_config.settle(self.b,op['id'],after)
        self.assertEqual('SCHEMA_CONFIGURED',result['state']);self.assertEqual('Parent Task',self.b.config()['parent_property'])
        self.assertEqual('SCHEMA_CONFIGURED',schema_config.plan(self.b,after)['state'])

    def test_two_unpaired_self_relations_are_not_dual_configuration(self):
        before=self.schema()
        for key in ('Parent Task','Subtasks'):
            before['schema'][key]={'type':'relation','dataSourceUrl':'collection://'+self.c['source_ds']}
        with self.assertRaisesRegex(Blocked,'dual relation'): schema_config.plan(self.b,before)
        op=schema_config.plan(self.b,self.schema())['operation']
        schema_config.apply(self.b,op['id'],self.schema())
        with self.assertRaisesRegex(Blocked,'dual relation'): schema_config.settle(self.b,op['id'],before)
        self.assertEqual('unknown',self.b.operation(op['id'])['state'])

    def test_unrelated_schema_mutation_is_not_accepted(self):
        before=self.schema();op=schema_config.plan(self.b,before)['operation'];schema_config.apply(self.b,op['id'],before)
        after=copy.deepcopy(before);after['schema']['Task name']['type']='text'
        with self.assertRaises(Blocked): schema_config.settle(self.b,op['id'],after)
        self.assertEqual('unknown',self.b.operation(op['id'])['state'])

    def test_conflicting_existing_relation_names_are_never_replaced(self):
        before=self.schema();before['schema']['Parent Task']={'type':'text'}
        with self.assertRaises(Blocked): schema_config.plan(self.b,before)
        self.assertEqual([],self.b.status()['pending'])

    def test_verified_dual_receipt_binds_another_profile_without_external_write(self):
        before=self.schema();op=schema_config.plan(self.b,before)['operation']
        schema_config.apply(self.b,op['id'],before)
        after=copy.deepcopy(before)
        for key,reverse in (('Parent Task','children-id'),('Subtasks','parent-id')):
            after['schema'][key]={'type':'relation','dataSourceUrl':'collection://'+self.c['source_ds'],
                'propertyUrl':'collectionProperty://'+self.c['source_ds']+'/'+reverse}
        schema_config.settle(self.b,op['id'],after)
        other=Bridge(str(self.b.path)+'.other')
        try:
            other.initialize({**self.c,'list_id':'other'})
            result=schema_config.bind(other,self.b.path,op['id'],after)
            self.assertEqual('SCHEMA_CONFIGURED',result['state'])
            self.assertEqual('other',other.config()['list_id'])
            self.assertEqual('Parent Task',other.config()['parent_property'])
            self.assertEqual('SCHEMA_CONFIGURED',schema_config.plan(other,after)['state'])
            changed=copy.deepcopy(after);changed['schema']['Unrelated']={'type':'text'}
            self.assertEqual('SCHEMA_CONFIGURED',schema_config.bind(other,self.b.path,op['id'],changed)['state'])
            with self.assertRaises(Blocked):schema_config.bind(other,self.b.path,result['operation_id'],after)
        finally: other.db.close()

    def test_first_binding_tolerates_unrelated_current_fields_but_keeps_original_receipt(self):
        op,after=self.verified_proof();after['schema']['Unrelated']={'type':'text'}
        other=Bridge(str(self.b.path)+'.other')
        try:
            other.initialize({**self.c,'list_id':'other'})
            result=schema_config.bind(other,self.b.path,op['id'],after)
            saved=json.loads(other.operation(result['operation_id'])['receipt'])
            self.assertNotIn('Unrelated',saved['readback'])
            self.assertEqual('SCHEMA_CONFIGURED',schema_config.plan(other,after)['state'])
        finally: other.db.close()

    def test_binding_blocks_current_relation_or_inverse_property_drift(self):
        op,after=self.verified_proof()
        for key,field,value in [('Parent Task','dataSourceUrl','collection://other'),
            ('Subtasks','propertyUrl','collectionProperty://'+self.c['source_ds']+'/new-inverse'),
            ('Parent Task','type','text')]:
            with self.subTest(field=field):
                changed=copy.deepcopy(after);changed['schema'][key][field]=value
                with self.assertRaises(Blocked): schema_config.bind(self.b,self.b.path,op['id'],changed)

    def test_binding_rejects_forged_non_dual_statement_even_with_matching_receipt(self):
        op,after=self.verified_proof();wanted={**op['desired'],'statements':'ADD COLUMN "Other" TEXT'}
        receipt=json.loads(op['receipt']);receipt['connector_request']['statements']=wanted['statements']
        self.b.db.execute('UPDATE operations SET desired=?,receipt=? WHERE id=?',(encoded(wanted),encoded(receipt),op['id']))
        with self.assertRaises(Blocked): schema_config.bind(self.b,self.b.path,op['id'],after)

    def test_binding_rejects_incomplete_or_mutated_original_ddl_evidence(self):
        op,after=self.verified_proof();receipt=json.loads(op['receipt'])
        malformed=[('source',{**op['source'],'Parent Task':after['schema']['Parent Task']}),
            ('desired',{**op['desired'],'children_property':'Other'}),
            ('receipt',{k:v for k,v in receipt.items() if k!='issued_at'}),
            ('receipt',{**receipt,'readback':{**receipt['readback'],'Unrelated':{'type':'text'}}}),
            ('receipt',{**receipt,'connector_request':{**receipt['connector_request'],'data_source_id':'other'}})]
        for field,value in malformed:
            with self.subTest(field=field,value=value):
                self.b.db.execute('UPDATE operations SET '+field+'=? WHERE id=?',(encoded(value),op['id']))
                with self.assertRaises(Blocked): schema_config.bind(self.b,self.b.path,op['id'],after)
                self.b.db.execute('UPDATE operations SET '+field+'=? WHERE id=?',(op[field] if field=='receipt' else encoded(op[field]),op['id']))
