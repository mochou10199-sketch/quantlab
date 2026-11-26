#!/usr/bin/env python3
"""Validate generated contract syntax and examples; no network or third-party dependencies."""
import json
import pathlib
import sys
root = pathlib.Path(__file__).resolve().parent
api = json.loads((root / 'openapi.json').read_text(encoding='utf-8'))
schemas = json.loads((root / 'schemas.json').read_text(encoding='utf-8'))
report = json.loads((root / 'VALIDATION-REPORT.json').read_text(encoding='utf-8'))
errors = []
def check(schema, value, path):
    types = schema.get('type', [])
    types = [types] if isinstance(types, str) else types
    tests = {'object': lambda x: isinstance(x, dict), 'array': lambda x: isinstance(x, list), 'string': lambda x: isinstance(x, str), 'number': lambda x: type(x) in (int, float), 'integer': lambda x: type(x) is int, 'boolean': lambda x: type(x) is bool, 'null': lambda x: x is None}
    if types and not any(tests[t](value) for t in types):
        errors.append(path + ': incorrect type'); return
    if isinstance(value, dict):
        for key in schema.get('required', []):
            if key not in value: errors.append(path + '.' + key + ': missing required field')
        for key, sub in schema.get('properties', {}).items():
            if key in value: check(sub, value[key], path + '.' + key)
    if isinstance(value, list) and 'items' in schema:
        for index, item in enumerate(value): check(schema['items'], item, path + '[' + str(index) + ']')
if api.get('openapi') != '3.1.0': errors.append('unsupported OpenAPI version')
if schemas.get('$schema') != 'https://json-schema.org/draft/2020-12/schema': errors.append('unexpected schema dialect')
seen = set()
for path, methods in api['paths'].items():
    for method, operation in methods.items():
        if not path.startswith('/') or method not in ('get','put','post','delete','options','head','patch','trace'): errors.append('invalid route: ' + path)
        ident = operation['operationId']
        if ident in seen: errors.append('duplicate operationId: ' + ident)
        seen.add(ident)
        bodies = [operation.get('requestBody', {})] + list(operation['responses'].values())
        for body in bodies:
            for media in body.get('content', {}).values():
                if 'example' in media: check(media['schema'], media['example'], ident)
errors.extend(item['path'] + ': ' + item['message'] for item in report['issues'] if item['severity'] == 'blocker')
for error in errors: print(error, file=sys.stderr)
print('Generated contract checks: ' + ('FAILED' if errors else 'PASSED'))
print('Scope: declared types, required fields, examples and routes; not live API testing or full standard certification.')
sys.exit(1 if errors else 0)
