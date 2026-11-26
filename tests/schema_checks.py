"""Focused dependency-free assertions for the implementation contract's used keywords."""
import re

def check(test, document, schema, value):
    if '$ref' in schema:
        target=document
        for part in schema['$ref'].split('/')[1:]:target=target[part]
        return check(test,document,target,value)
    if 'oneOf' in schema:
        matches=0
        for candidate in schema['oneOf']:
            try:check(test,document,candidate,value);matches+=1
            except AssertionError:pass
        test.assertEqual(matches,1)
        return
    types=schema.get('type',[])
    if isinstance(types,str):types=[types]
    validators={'object':lambda x:isinstance(x,dict),'array':lambda x:isinstance(x,list),'string':lambda x:isinstance(x,str),'number':lambda x:type(x) in (int,float),'integer':lambda x:type(x) is int,'boolean':lambda x:type(x) is bool,'null':lambda x:x is None}
    if types:test.assertTrue(any(validators[t](value) for t in types),str(schema)+': '+str(value))
    if 'enum' in schema:test.assertIn(value,schema['enum'])
    if isinstance(value,dict):
        for name in schema.get('required',[]):test.assertIn(name,value)
        if schema.get('additionalProperties') is False:test.assertFalse(set(value)-set(schema['properties']))
        for key,sub in schema.get('properties',{}).items():
            if key in value:check(test,document,sub,value[key])
    if isinstance(value,list):
        if 'minItems' in schema:test.assertGreaterEqual(len(value),schema['minItems'])
        if 'maxItems' in schema:test.assertLessEqual(len(value),schema['maxItems'])
        if 'items' in schema:
            for item in value:check(test,document,schema['items'],item)
    if isinstance(value,str):
        if 'pattern' in schema:test.assertRegex(value,schema['pattern'])
        if 'minLength' in schema:test.assertGreaterEqual(len(value),schema['minLength'])
        if 'maxLength' in schema:test.assertLessEqual(len(value),schema['maxLength'])
    if type(value) in (int,float):
        if 'minimum' in schema:test.assertGreaterEqual(value,schema['minimum'])
        if 'maximum' in schema:test.assertLessEqual(value,schema['maximum'])
        if 'exclusiveMinimum' in schema:test.assertGreater(value,schema['exclusiveMinimum'])
