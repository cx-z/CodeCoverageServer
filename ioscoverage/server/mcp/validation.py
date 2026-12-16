"""Strict bounded JSON and the deliberately small JSON Schema vocabulary we publish."""
import json
import math
import re

from ioscoverage.storage.coverage_store import CoverageStoreError


MAX_JSON_DEPTH = 64


def strict_json(raw):
    """Bounds nesting and rejects duplicate fields, invalid Unicode and all nonfinite numbers."""
    # Bound the decoder's recursion before calling it, ignoring delimiters in strings.
    depth = 0
    quoted = False
    escaped = False
    for char in raw:
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in '[{':
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise ValueError('JSON nesting limit exceeded')
        elif char in ']}':
            depth -= 1

    def pairs(values):
        result = {}
        for key, value in values:
            if key in result:
                raise ValueError('duplicate field')
            result[key] = value
        return result

    def constant(_):
        raise ValueError('nonfinite number')

    def finite(value):
        number = float(value)
        if not math.isfinite(number):
            raise ValueError('nonfinite number')
        return number

    try:
        result = json.loads(raw, object_pairs_hook=pairs, parse_constant=constant, parse_float=finite)
    except RecursionError as error:
        raise ValueError('JSON nesting limit exceeded') from error
    pending = [result]
    while pending:
        value = pending.pop()
        if isinstance(value, str):
            # Escaped lone surrogates must not reach response IDs, logs or SQLite.
            value.encode('utf-8', errors='strict')
        elif isinstance(value, dict):
            pending.extend(value.keys())
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)
    return result


def validate(value, schema, root=None):
    """Validates exactly the schema features used by MCP contracts, failing closed."""
    def bad():
        raise CoverageStoreError('invalid_fields', 'request fields do not match the tool schema')

    root = schema if root is None else root
    if '$ref' in schema:
        schema = root['$defs'][schema['$ref'].split('/')[-1]]
    kind = schema.get('type')
    types = {'object': dict, 'array': list, 'string': str, 'integer': int, 'boolean': bool,
             'null': type(None), 'number': (int, float)}
    if isinstance(kind, list):
        if not any(isinstance(value, types[t]) and not (t in ('integer','number') and isinstance(value,bool)) for t in kind):
            bad()
    elif kind and (not isinstance(value, types[kind]) or kind in ('integer', 'number') and isinstance(value, bool)):
        bad()
    if 'enum' in schema and value not in schema['enum']:
        bad()
    if isinstance(value, dict):
        properties = schema.get('properties', {})
        if not set(schema.get('required', ())) <= set(value):
            bad()
        if schema.get('additionalProperties') is False and not set(value) <= set(properties):
            bad()
        for key in value.keys() & properties.keys():
            validate(value[key], properties[key], root)
    if isinstance(value, list):
        if len(value) > schema.get('maxItems', 1000000):
            bad()
        for item in value:
            validate(item, schema.get('items', {}), root)
    if isinstance(value, str):
        if not schema.get('minLength', 0) <= len(value) <= schema.get('maxLength', 1000000):
            bad()
        if 'pattern' in schema and re.fullmatch(schema['pattern'], value) is None:
            bad()
    if type(value) in (int, float):
        if not schema.get('minimum', float('-inf')) <= value <= schema.get('maximum', float('inf')):
            bad()
