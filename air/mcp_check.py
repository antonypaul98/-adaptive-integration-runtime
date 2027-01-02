"""Find MCP tool changes that break the agents and workflows relying on them.

Compares two saved ``tools/list`` results using AIR's existing schema
compatibility rules, then reports which declared consumers are affected. It only
reads local JSON files: it never contacts an MCP server and never calls a tool.
"""
from __future__ import annotations

import argparse
import codecs
from collections import Counter, deque
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from fractions import Fraction
import json
from math import ceil, floor, isfinite
from pathlib import Path
import re
import sys
import traceback
from types import SimpleNamespace
from typing import Any, Iterable

from air.change_intelligence import (
    ANNOTATIONS, ContractError, _Engine, _json, _normalize, _schema_shape)
from air.mcp_alternatives import KEYWORDS, TYPED, changed_match, combine, describe, forms, lost_forms, needs
from air.mcp_references import EXTERNAL, References
from air.mcp_version import add_version_option, installed_version

REPORT_VERSION = 'air-mcp-check-v1'
ISSUES = 'https://github.com/antonypaul98/-adaptive-integration-runtime/issues'
MAX_INPUT_BYTES = 8_000_000
MAX_TOOLS = 2000
MAX_SCHEMA_NODES = 100_000
MAX_DEPTH = 60
LEVELS = ('BREAKING', 'SECURITY', 'REVIEW', 'SAFE')
FAIL_LEVELS = {'breaking': {'BREAKING', 'SECURITY'},
               'review': {'BREAKING', 'SECURITY', 'REVIEW'},
               'never': set()}
ENGINE_LEVELS = {'BREAKING': 'BREAKING', 'SECURITY_RELEVANT': 'SECURITY',
                 'REVIEW_REQUIRED': 'REVIEW', 'NON_BREAKING': 'SAFE'}
# Defaults defined by the MCP specification for omitted tool annotations.
HINTS = {'readOnlyHint': False, 'destructiveHint': True,
         'idempotentHint': False, 'openWorldHint': True}
# How libraries such as TypeBox write "any name" as a pattern.
ANY_NAME = {'', '.*', '^.*$', '^(.*)$', r'^[\s\S]*$'}
# Zod 4 puts this limit on every whole number; Zod 3 and other libraries do not.
JAVASCRIPT_INTEGER_LIMIT = 2 ** 53 - 1


class CheckError(ValueError):
    """An input problem the user can fix.

    Messages may name a tool, a consumer or a $ref, but include no other file content.
    """


@contextmanager
def _in(where: str):
    """Say which file, tool or consumer an input problem is in."""
    try:
        yield
    except CheckError as exc:
        raise CheckError(f'{where}: {exc}') from None


@dataclass
class Finding:
    level: str
    code: str
    tool: str
    direction: str  # tool, input or output
    field: str
    message: str
    hint: str = ''
    affects: list[dict[str, Any]] = field(default_factory=list)


# --- Loading -----------------------------------------------------------------

def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise CheckError('the JSON contains a duplicate key')
        result[key] = value
    return result


def _constant(_):
    raise CheckError('the JSON contains a non-finite number')


def _float(text):
    value = float(text)
    if not isfinite(value):
        raise CheckError('the JSON contains a number that is too large')
    return value


def _whole_characters(value: Any) -> Any:
    """Replace halves of a character with "?". Servers that cut text by length can split an emoji."""
    text = json.dumps(value, ensure_ascii=False)
    try:
        text.encode()
    except UnicodeEncodeError:
        return json.loads(text.encode(errors='replace'), object_pairs_hook=_pairs)
    return value


def load_json(path: Path) -> Any:
    try:
        with path.open('rb') as source:
            raw = source.read(MAX_INPUT_BYTES + 1)
    except FileNotFoundError:
        raise CheckError(f'{path} does not exist') from None
    except OSError:
        raise CheckError(f'cannot read {path}') from None
    if len(raw) > MAX_INPUT_BYTES:
        raise CheckError(f'{path} is larger than {MAX_INPUT_BYTES} bytes')
    if not raw.strip():
        raise CheckError(f'{path} is empty; the command that saved it may have failed')
    # Windows PowerShell 5 saves redirected output as UTF-16.
    encoding = 'utf-16' if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)) else 'utf-8-sig'
    try:
        return _whole_characters(json.loads(raw.decode(encoding), object_pairs_hook=_pairs,
                                            parse_constant=_constant, parse_float=_float))
    except CheckError as exc:
        raise CheckError(f'{path}: {exc}') from None
    except json.JSONDecodeError as exc:
        raise CheckError(f'{path} is not valid JSON: check around line {exc.lineno}') from None
    except (UnicodeDecodeError, RecursionError):
        raise CheckError(f'{path} is not valid JSON') from None
    except ValueError:  # Python refuses to read whole numbers of thousands of digits
        raise CheckError(f'{path}: the JSON contains a number that is too large') from None


def _name(value: Any, what: str) -> str:
    if (not isinstance(value, str) or not value or len(value) > 256
            or not value.isprintable()):
        raise CheckError(f'invalid {what}')
    return value


def parse_tools(value: Any) -> dict[str, dict[str, Any]]:
    """Accept a tools/list result, its JSON-RPC envelope, or a bare tool list."""
    if isinstance(value, dict) and isinstance(value.get('result'), dict):
        value = value['result']
    if isinstance(value, dict):
        if value.get('nextCursor'):
            raise CheckError('the tool list is only one page (nextCursor is set); save every page')
        value = value.get('tools')
    if not isinstance(value, list):
        raise CheckError('expected an MCP tools/list result with a "tools" array')
    if len(value) > MAX_TOOLS:
        raise CheckError(f'more than {MAX_TOOLS} tools')
    tools = {}
    for number, tool in enumerate(value, 1):
        with _in(f'tool number {number}'):
            if not isinstance(tool, dict):
                raise CheckError('every tool must be a JSON object')
            name = _name(tool.get('name'), 'tool name')
        with _in(f'tool "{name}"'):
            if name in tools:
                raise CheckError('the same tool name appears twice')
            if not isinstance(tool.get('inputSchema'), dict):
                raise CheckError('every tool needs an inputSchema object')
            if not isinstance(tool.get('outputSchema', {}), dict):
                raise CheckError('outputSchema must be an object')
            if not isinstance(tool.get('annotations') or {}, dict):
                raise CheckError('annotations must be an object')
        tools[name] = tool
    return tools


# --- Schema preparation --------------------------------------------------------

def _nullable(schema: dict) -> dict:
    kinds = schema['type'] if isinstance(schema['type'], list) else [schema['type']]
    result = {**schema, 'type': [*kinds, *([] if 'null' in kinds else ['null'])]}
    if isinstance(schema.get('enum'), list) and None not in schema['enum']:
        result['enum'] = [*schema['enum'], None]
    return result


def _kind(value: Any) -> str:
    """The narrowest JSON Schema type of a literal value."""
    for kind, types in (('null', type(None)), ('boolean', bool), ('integer', int),
                        ('string', str), ('array', list), ('object', dict)):
        if isinstance(value, types):
            return kind
    return 'integer' if value.is_integer() else 'number'


def _fixed_values(schema: dict) -> dict:
    """Treat ``const`` as a one-value enum, and name the type its values imply.

    Libraries differ on whether they write the type next to the values.
    """
    if 'const' in schema and ('enum' not in schema or isinstance(schema['enum'], list)
                              and _json(schema['const']) in map(_json, schema['enum'])):
        schema = {**{k: v for k, v in schema.items() if k != 'const'}, 'enum': [schema['const']]}
    values = schema.get('enum')
    if not isinstance(values, list) or not values:
        return schema
    implied = {_kind(v) for v in values}
    if 'number' in implied:
        implied.discard('integer')
    declared = schema.get('type', sorted(implied))
    allowed = {k for k in (declared if isinstance(declared, list) else [declared]) if isinstance(k, str)}
    if 'number' in allowed:
        allowed.add('integer')
    if not implied <= allowed:
        return schema
    return {**schema, 'type': sorted(implied) if len(implied) > 1 else implied.pop()}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and isfinite(value)


# For each end of a range: the inclusive and exclusive keyword, and which way is stricter.
LIMITS = (('minimum', 'exclusiveMinimum', 1), ('maximum', 'exclusiveMaximum', -1))


def _whole(kinds: Any) -> bool:
    """Whether the only numbers of these types are whole numbers."""
    return kinds == 'integer' or isinstance(kinds, list) and 'integer' in kinds and 'number' not in kinds


def _step(value: Any) -> Fraction | None:
    """A "multipleOf" value exactly as written: 0.1 is one tenth, not the nearest binary number."""
    return Fraction(repr(value)) if _is_number(value) and value > 0 else None


def _one_step(schema: dict) -> dict:
    """Use one spelling for "multipleOf", and drop it where it restricts nothing."""
    step, kinds = _step(schema.get('multipleOf')), schema.get('type')
    if step is None:
        return schema
    schema = dict(schema)
    if step.denominator == 1:  # a multiple of a whole number is a whole number
        if kinds == 'number':
            schema['type'] = kinds = 'integer'
        elif isinstance(kinds, list) and 'number' in kinds:
            schema['type'] = kinds = ['integer', *(k for k in kinds if k not in ('integer', 'number'))]
    if _whole(kinds):  # the whole multiples of 3/2 are the multiples of 3
        step = Fraction(step.numerator)
    if step == 1 and _whole(kinds):
        del schema['multipleOf']
    elif step.denominator == 1:
        schema['multipleOf'] = step.numerator
    return schema


def _one_limit_per_end(schema: dict) -> dict:
    """Keep the stricter of an inclusive and an exclusive limit, as an inclusive one for whole numbers."""
    schema = dict(schema)
    whole = _whole(schema.get('type'))
    for inclusive, exclusive, sign in LIMITS:
        if isinstance(schema.get(exclusive), bool):  # JSON Schema draft 4
            if schema.pop(exclusive) and inclusive in schema:
                schema[exclusive] = schema.pop(inclusive)
        limit = schema.get(exclusive)
        if not _is_number(limit):
            continue
        if whole:  # above 0 is the same as at least 1
            limit = floor(limit) + 1 if sign > 0 else ceil(limit) - 1
            del schema[exclusive]
            if not _is_number(schema.get(inclusive)) or limit * sign > schema[inclusive] * sign:
                schema[inclusive] = limit
        elif _is_number(schema.get(inclusive)):
            del schema[inclusive if limit * sign >= schema[inclusive] * sign else exclusive]
    return schema


def _rules_except(kinds: list | None) -> frozenset[str]:
    """Keywords that do nothing for values of these types. "format" is also used on numbers, such as int64."""
    if kinds is None or not all(isinstance(k, str) for k in kinds):
        return frozenset()
    return TYPED.difference({'format'}, *(KEYWORDS.get(k, ()) for k in kinds))


def _without_no_ops(schema: dict) -> dict:
    """Drop keywords whose value restricts nothing, and use one spelling for fixed-length lists."""
    kinds = schema.get('type')
    idle = _rules_except(kinds if isinstance(kinds, list) else None if kinds is None else [kinds])
    schema = {k: v for k, v in schema.items() if k not in idle}
    if isinstance(schema.get('items'), list):  # JSON Schema draft 7 and earlier
        schema['prefixItems'] = schema.pop('items')
        if 'additionalItems' in schema:
            schema['items'] = schema.pop('additionalItems')
    if schema.get('items') is True:
        del schema['items']
    positions = schema.get('prefixItems', [])
    if isinstance(positions, list):
        rules = [*positions, schema.get('items')]
        refused = next((i for i, rule in enumerate(rules) if rule is False), None)
        if refused is not None:  # "nothing is allowed here" is a limit on the length
            limit = schema.get('maxItems')
            schema['maxItems'] = min(limit, refused) if _is_number(limit) else refused
            positions = positions[:refused]
            if 'prefixItems' in schema:
                schema['prefixItems'] = positions
    longest = schema.get('maxItems')
    if (isinstance(positions, list) and isinstance(longest, (int, float))
            and longest <= len(positions)):
        schema.pop('items', None)  # no room for further items, so their rule never applies
    if _is_number(longest) and longest <= 1:
        schema.pop('uniqueItems', None)  # no room for a duplicate
    for key in ('minLength', 'minItems', 'minProperties', 'uniqueItems'):
        if schema.get(key) in (0, False):
            del schema[key]
    if schema.get('propertyNames') in ({}, True, {'type': 'string'}):  # names are always strings
        del schema['propertyNames']
    patterns = schema.get('patternProperties')
    if isinstance(patterns, dict) and len(patterns) == 1 and ANY_NAME >= patterns.keys() and not schema.get('properties'):
        schema['additionalProperties'] = schema.pop('patternProperties').popitem()[1]
    if schema.get('additionalProperties') == {}:
        schema['additionalProperties'] = True
    elif schema.get('additionalProperties') == {'not': {}}:
        schema['additionalProperties'] = False
    return schema


def _simplify(schema: dict) -> dict:
    """Rewrite equivalent JSON Schema spellings into the forms the engine compares."""
    schema = _one_limit_per_end(_one_step(_fixed_values(_without_no_ops(schema))))
    for key in ('anyOf', 'oneOf', 'allOf'):
        options = schema.get(key)
        if not isinstance(options, list) or not all(isinstance(o, dict) for o in options):
            continue
        rest = {k: v for k, v in schema.items() if k != key}
        if len(options) == 1:
            combined = combine(rest, options[0])
            if combined is not None:
                return _simplify(combined)
        if key == 'allOf' or rest.keys() & {'type', 'enum'}:
            continue
        real = [o for o in options if o != {'type': 'null'}]
        # "X or null" is how Pydantic and Zod describe optional arguments.
        if (len(real) == 1 and len(options) == 2 and 'type' in real[0]
                and not (rest.keys() & real[0].keys())):
            return {**rest, **_nullable(real[0])}
        if (len(options) > 1 and all(set(o) == {'type'} and isinstance(o['type'], str)
                                     for o in options)
                and (key == 'anyOf' or not {'integer', 'number'} <= {o['type'] for o in options})):
            return {**rest, 'type': sorted({o['type'] for o in options})}
    return schema


def prepare_schema(root: dict) -> dict:
    """Inline local references and drop text that does not affect compatibility."""
    budget = [MAX_SCHEMA_NODES]
    references = References(root)

    def walk(value, stack, depth, base, mapping=False):
        budget[0] -= 1
        if budget[0] < 0 or depth > MAX_DEPTH:
            raise CheckError('the schema is too large or too deeply nested')
        if isinstance(value, list):
            return [walk(item, stack, depth + 1, base) for item in value]
        if not isinstance(value, dict):
            return value
        if mapping:  # keys are argument names, not schema keywords
            return {k: walk(v, stack, depth + 1, base) for k, v in value.items()}
        base = references.base(value, base)
        ref = value.get('$ref')
        if isinstance(ref, str):
            siblings = {k: v for k, v in value.items() if k != '$ref' and k not in ANNOTATIONS}
            try:
                found = references.resolve(ref, base)
            except LookupError:
                raise CheckError(f'$ref "{_show(ref)}" cannot be resolved inside that schema') from None
            if isinstance(found, str):
                target = {EXTERNAL: found}
            elif found.path in stack:
                return {'x-recursive-reference': found.path}
            else:
                target = walk(found.schema, stack + (found.path,), depth + 1, found.base)
            if not siblings or not isinstance(target, dict):
                return target
            siblings = {k: v for k, v in walk(siblings, stack, depth + 1, base).items()
                        if k not in target or _json(v) != _json(target[k])}
            if siblings.keys() & target.keys():
                return {'allOf': [target, siblings]}
            return {**target, **siblings}
        result = {}
        for key, item in value.items():
            if key in ANNOTATIONS or key in ('$schema', '$defs', 'definitions', '$id', '$anchor', '$comment'):
                continue
            if key in ('enum', 'const', 'default'):
                result[key] = item
            else:
                result[key] = walk(item, stack, depth + 1, base,
                                   mapping=key in ('properties', 'patternProperties',
                                                   'dependentSchemas'))
        return _simplify(result)

    prepared = _normalize(walk(root, (), 0, ''))
    try:
        _schema_shape(prepared, '3.1.0')
    except (ContractError, RecursionError):
        raise CheckError('the schema is not valid JSON Schema') from None
    return prepared


def _prepare(listing: str, tool: str, definition: dict, part: str = 'inputSchema') -> dict:
    with _in(f'{listing}: tool "{tool}": {part}'):
        return prepare_schema(definition[part])


def _uses_external(tool: dict) -> bool:
    schemas = [tool[part] for part in ('inputSchema', 'outputSchema') if part in tool]
    return any('"$ref"' in _json(s) and f'"{EXTERNAL}"' in _json(prepare_schema(s)) for s in schemas)


def _descriptions(schema: Any, where: str = '', depth: int = 0) -> dict[str, str]:
    """Descriptions written directly on arguments, keyed by readable path."""
    result = {}
    if not isinstance(schema, dict) or depth > MAX_DEPTH:
        return result
    properties = schema.get('properties')
    for key, item in (properties.items() if isinstance(properties, dict) else ()):
        here = f'{where}.{key}' if where else key
        if isinstance(item, dict):
            if isinstance(item.get('description'), str):
                result[here] = item['description']
            result.update(_descriptions(item, here, depth + 1))
    positions = schema['items'] if isinstance(schema.get('items'), list) else schema.get('prefixItems')
    for index, item in enumerate(positions if isinstance(positions, list) else ()):
        here = f'{where}[{index}]'
        if isinstance(item, dict) and isinstance(item.get('description'), str):
            result[here] = item['description']
        result.update(_descriptions(item, here, depth + 1))
    if isinstance(schema.get('items'), dict):
        result.update(_descriptions(schema['items'], where + '[]', depth + 1))
    if isinstance(schema.get('additionalProperties'), dict):
        result.update(_descriptions(schema['additionalProperties'], f'{where}.*' if where else '*', depth + 1))
    return result


COMPOSITION = ('anyOf', 'oneOf', 'allOf', 'not', 'if', 'then', 'else', 'x-recursive-reference', EXTERNAL)


def _mentioned(schema: dict, keyword: str) -> set[str]:
    """Names listed under ``keyword`` by any alternative of this schema."""
    names = set()
    for key in ('anyOf', 'oneOf', 'allOf'):
        for option in schema.get(key, ()):
            if isinstance(option, dict):
                names |= {*option.get(keyword, ())} | _mentioned(option, keyword)
    return names


def _split_alternatives(old: dict, new: dict) -> tuple[dict, dict]:
    """Set aside the alternatives of two objects, leaving the fields listed beside them.

    A field that only moved between the two places was neither added nor removed.
    """
    def beside(schema, other):
        rest = {k: v for k, v in schema.items() if k not in ('anyOf', 'oneOf')}
        fields, required = rest.get('properties', {}), rest.get('required', [])
        moved = _mentioned(other, 'properties') - other.get('properties', {}).keys()
        if other.get('additionalProperties') is False:
            moved = set()  # the object refuses every field not listed beside it
        rest['properties'] = {k: v for k, v in fields.items() if k not in moved}
        moved = _mentioned(other, 'required') - {*other.get('required', [])}
        rest['required'] = [k for k in required if k not in moved]
        return {**rest, 'x-alternatives': schema}
    return beside(old, new), beside(new, old)


def _by_position(old: dict, new: dict) -> bool:
    """Whether both sides can be lists, and one has rules by position, as in [x, y], or must be empty."""
    def lists(schema):
        kinds = schema.get('type', 'array')
        return 'array' in (kinds if isinstance(kinds, list) else [kinds])
    rules = [s['prefixItems'] for s in (old, new) if 'prefixItems' in s]
    return bool(rules or 0 in (old.get('maxItems'), new.get('maxItems'))) and lists(old) and lists(new) and all(
        isinstance(r, list) and all(isinstance(rule, (dict, bool)) for rule in r) for r in rules)


def _set_aside(old: Any, new: Any) -> tuple[Any, Any]:
    """Replace schemas the engine cannot judge with a marker that asks for review.

    Without this, comparing a plain object with a list of alternatives would
    claim that every field was removed, when the alternatives may still have it.
    """
    if not isinstance(old, dict) or not isinstance(new, dict) or _json(old) == _json(new):
        return old, new
    def alternatives(schema):
        return {k: schema[k] for k in COMPOSITION if k in schema}
    a, b = alternatives(old), alternatives(new)
    if _json(a) != _json(b) and any(
            side and (EXTERNAL in side or not schema.keys() & {'type', 'properties'}) for side, schema in ((a, old), (b, new))):
        return {'x-alternatives': old}, {'x-alternatives': new}
    if old.get('type') == new.get('type') == 'object' and any(
            _json(old.get(k)) != _json(new.get(k)) for k in ('anyOf', 'oneOf')):
        old, new = _split_alternatives(old, new)
    old, new = dict(old), dict(new)
    if isinstance(old.get('properties'), dict) and isinstance(new.get('properties'), dict):
        old['properties'], new['properties'] = dict(old['properties']), dict(new['properties'])
        for key in old['properties'].keys() & new['properties'].keys():
            old['properties'][key], new['properties'][key] = _set_aside(
                old['properties'][key], new['properties'][key])
    if _by_position(old, new):
        old, new = ({**{k: v for k, v in s.items() if k not in ('prefixItems', 'items')},
                     'x-positions': {k: s[k] for k in ('prefixItems', 'items', 'maxItems') if k in s}}
                    for s in (old, new))
    elif 'items' in old and 'items' in new:
        old['items'], new['items'] = _set_aside(old['items'], new['items'])
    return old, new


# --- Comparison ----------------------------------------------------------------

def _readable(location: str) -> tuple[str, str]:
    """Turn a JSON pointer into (``filters.tags[]``, keyword that changed)."""
    tokens = [t.replace('~1', '/').replace('~0', '~') for t in location.split('/')[1:]]
    path, keyword, index = '', '', 0
    while index < len(tokens):
        token = tokens[index]
        if token in ('properties', 'required') and index + 1 < len(tokens):
            path = f'{path}.{tokens[index + 1]}' if path else tokens[index + 1]
            index += 2
        elif token == 'prefixItems' and index + 1 < len(tokens):
            path, index = f'{path}[{tokens[index + 1]}]', index + 2
        elif token == 'items':
            path, index = path + '[]', index + 1
        elif token == 'additionalProperties' and index + 1 < len(tokens):
            path, index = f'{path}.*' if path else '*', index + 1  # any value of a free-form object
        else:
            keyword, index = token, index + 1
    return path, keyword


def _show(value: Any) -> str:
    if isinstance(value, list):
        return ' or '.join(str(v) if isinstance(v, str) else _json(v) for v in value)
    text = value if isinstance(value, str) else _json(value)
    return text if len(text) <= 80 else text[:77] + '...'


def _subject(where: str, sending: bool) -> str:
    if not where:
        return 'the input' if sending else 'the result'
    if where == '[]':
        return 'each item of the result'
    return f'{"argument" if sending else "result field"} "{where}"'


def _describe(change, where: str, keyword: str, sending: bool) -> tuple[str, str]:
    """Return (level, sentence). MCP-specific levels override the OpenAPI ones."""
    level = ENGINE_LEVELS[change.classification.value]
    old, new = json.loads(change.old_json), json.loads(change.new_json)
    kind = change.change_type
    subject = _subject(where, sending)
    if kind == 'PROPERTY_REMOVED':
        # Servers may silently ignore unknown arguments, so this is never safe.
        return 'BREAKING', f'{subject} was removed'
    if kind == 'PROPERTY_ADDED':
        if sending and level != 'BREAKING':
            return 'SAFE', f'optional {subject} was added'
        if sending:
            return 'BREAKING', f'new required {subject} was added'
        return level, f'{subject} was added'
    if kind == 'REQUIRED_PROPERTY_ADDED':
        return level, f'{subject} is now ' + ('required' if sending else 'always present')
    if kind == 'REQUIRED_PROPERTY_REMOVED':
        return level, f'{subject} is now optional' if sending else f'{subject} may now be missing'
    if kind in ('TYPE_CHANGED', 'NULLABILITY_CHANGED') and isinstance(old, (list, type(None))):
        return level, (f'{subject} changed type from {_show(old) if old else "any"} '
                       f'to {_show(new) if new else "any"}')
    if kind == 'ENUM_VALUES_REMOVED':
        return level, f'{subject} no longer allows {_show(old)}'
    if kind == 'ENUM_VALUES_ADDED':
        return level, f'{subject} can now be {_show(new)}'
    if kind == 'ENUM_CONSTRAINT_CHANGED':
        return level, (f'{subject} is now limited to {_show(new)}' if change.new_present
                       else f'{subject} is no longer limited to fixed values')
    if kind == 'SCHEMA_BOUND_CHANGED':
        if level == 'BREAKING' and not (change.old_present and change.new_present) and abs(
                new if change.new_present else old) == JAVASCRIPT_INTEGER_LIMIT:
            return 'REVIEW', (f'{subject} ' + ('now has' if change.new_present else 'no longer has')
                              + ' the standard JavaScript whole-number limit (2^53 - 1), '
                                'which only matters for very large numbers')
        before = _show(old) if change.old_present else 'unset'
        after = _show(new) if change.new_present else 'unset'
        return level, f'{keyword} of {subject} changed from {before} to {after}'
    if kind == 'ADDITIONAL_PROPERTIES_CHANGED':
        # Only callers sending undeclared arguments are affected by closing an object.
        return ('REVIEW' if new is False and sending else 'SAFE',
                f'{subject} now ' + ('rejects' if new is False else 'accepts') + ' undeclared fields')
    if keyword == 'x-alternatives':
        return 'REVIEW', f'{subject} changed in a way that needs a person to compare'
    return 'REVIEW' if level == 'SAFE' else level, f'{keyword or "schema"} of {subject} changed'


def _compare_limits(tool: str, changes: list, direction: str) -> tuple[list[Finding], set[str]]:
    """Judge exclusive limits, which may replace inclusive ones. Also returns the locations covered."""
    keywords = {name: (end, name) for end in LIMITS for name in end[:2]}
    ends: dict[tuple, dict] = {}
    for change in changes:
        parent, _, name = change.location.rpartition('/')
        # An argument may itself be called "minimum"; its change has another type.
        if name in keywords and change.change_type in ('SCHEMA_BOUND_CHANGED', 'UNSUPPORTED_FIELD_CHANGED'):
            ends.setdefault((parent, keywords[name][0]), {})[name] = change
    findings, covered = [], set()
    for (parent, (inclusive, exclusive, sign)), pair in ends.items():
        if exclusive not in pair:
            continue
        # Each side has at most one limit per end, so the changes hold all of them.
        sides = []
        for side in ('old', 'new'):
            values = [(json.loads(getattr(c, f'{side}_json')), name == exclusive)
                      for name, c in pair.items() if getattr(c, f'{side}_present')]
            sides.append(values[0] if values else None)
        if not all(side is None or _is_number(side[0]) for side in sides):
            continue
        covered |= {change.location for change in pair.values()}
        before, after = ((float('-inf'), False) if side is None else (side[0] * sign, side[1]) for side in sides)
        if before == after:
            continue
        def text(side):
            if side is None:
                return 'unset'
            return ('' if not side[1] else 'above ' if sign > 0 else 'below ') + _show(side[0])
        where, sending = _readable(parent)[0], direction == 'input'
        findings.append(Finding(
            'BREAKING' if (after > before) == sending else 'SAFE', 'SCHEMA_BOUND_CHANGED', tool, direction, where,
            f'{inclusive} of {_subject(where, sending)} changed from {text(sides[0])} to {text(sides[1])}'))
    return findings, covered


def _compare_rules(tool: str, changes: list, direction: str) -> tuple[list[Finding], set[str]]:
    """Judge "multipleOf" and "uniqueItems". Also returns the locations covered."""
    at = {c.location: c for c in changes}
    sending = direction == 'input'

    def sides(location):
        change = at.get(location)
        return [json.loads(v) for v in (change.old_json, change.new_json)] if change else [None, None]

    findings, covered = [], set()
    for change in changes:
        where, keyword = _readable(change.location)
        parent = change.location.rpartition('/')[0]
        if (change.change_type != 'UNSUPPORTED_FIELD_CHANGED' or keyword not in ('multipleOf', 'uniqueItems')
                or f'{parent}/enum' in at):  # fixed values may already follow the rule
            continue
        subject, values = _subject(where, sending), sides(change.location)
        if keyword == 'uniqueItems':
            if not all(v in (None, True) for v in values):
                continue
            covered.add(change.location)
            if any(_is_number(v) and v <= 1 for v in sides(f'{parent}/maxItems')):
                continue  # one side has no room for a duplicate, which the change of maxItems says
            narrower = values[1] is True
            message = f'{subject} ' + (('no longer accepts' if narrower else 'now accepts') if sending else
                                       ('no longer has' if narrower else 'may now have')) + ' duplicates'
        else:
            # Without the rule, a whole number is still a multiple of 1.
            steps = [_step(v) if v is not None else Fraction(1) if _whole(kinds) else None
                     for v, kinds in zip(values, sides(f'{parent}/type'))]
            if any(v is not None and step is None for v, step in zip(values, steps)):
                continue
            covered.add(change.location)
            before, after = steps
            narrower = after is not None and (before is None or (before / after).denominator != 1)
            wider = before is not None and (after is None or (after / before).denominator != 1)
            # From 4 to 6 is both: each side has values that the other does not.
            narrower = narrower if sending else not wider
            message = (f'multipleOf of {subject} changed from '
                       + ' to '.join('unset' if v is None else _show(v) for v in values))
        findings.append(Finding('BREAKING' if narrower == sending else 'SAFE', 'SCHEMA_RULE_CHANGED',
                                tool, direction, where, message))
    return findings, covered


def _idle_rules(changes: list) -> set[str]:
    """Locations of rules for a type of value that only one side has.

    Text becoming "text or a list of at least 1" breaks nobody: no one sent a list.
    Where such a rule does matter, the change of type is already reported.
    """
    return {c.location.removesuffix('type') + keyword for c in changes
                 if c.change_type in ('TYPE_CHANGED', 'NULLABILITY_CHANGED') and c.location.endswith('/type')
                 for keyword in _rules_except(json.loads(c.old_json)) | _rules_except(json.loads(c.new_json))}


def _compare_schema(tool: str, old: dict, new: dict, direction: str) -> list[Finding]:
    part = f'{direction}Schema'
    old, new = _prepare('baseline', tool, old, part), _prepare('current', tool, new, part)
    # MCP requires inputs to be objects, so an omitted type is not "any". Since version
    # 2026-07-28 a result can be any JSON value, so there only its fields imply an object.
    old, new = ({'type': 'object', **s} if direction == 'input' or s.keys() & KEYWORDS['object'] else s
                for s in (old, new))
    if _json(old) == _json(new):
        return []
    return _compare_prepared(tool, old, new, direction)


def _compare_prepared(tool: str, old: dict, new: dict, direction: str, location: str = '') -> list[Finding]:
    old, new = _set_aside(old, new)
    sending = direction == 'input'
    empty = SimpleNamespace(warnings=[])
    engine = _Engine(empty, empty)
    try:
        engine.schema(old, new, location, None, 'request' if sending else 'response')
    except ContractError:
        raise CheckError(f'tool "{tool}": the {direction}Schema could not be compared') from None

    idle = _idle_rules(engine.changes)
    changes = [c for c in engine.changes if not any(
        c.location == rule or c.location.startswith(rule + '/') for rule in idle)] if idle else engine.changes
    presence = {c.location for c in changes if c.change_type in ('PROPERTY_ADDED', 'PROPERTY_REMOVED')}
    findings, covered = _compare_limits(tool, changes, direction)
    judged, rules = _compare_rules(tool, changes, direction)
    findings, covered = findings + judged, covered | rules
    moved = {}
    for change in changes:
        if change.location in covered:
            continue
        if change.change_type.startswith('ADDITIONAL_PROPERTIES_'):
            path = change.location.removeprefix(location)
            judged = _compare_free_form(tool, change, _parent(old, path), _parent(new, path), direction)
            if judged is not None:
                findings += [f for f in judged if f not in findings]
                continue
        if change.location.endswith('/x-positions') and change.change_type == 'UNSUPPORTED_FIELD_CHANGED':
            findings += [f for f in _compare_positions(tool, change, direction) if f not in findings]
            continue
        if change.change_type.startswith('REQUIRED_PROPERTY_'):
            parent, _, key = change.location.rpartition('/required/')
            if f'{parent}/properties/{key}' in presence:
                continue  # already reported as an added or removed field
        where, keyword = _readable(change.location)
        if keyword == 'x-alternatives':
            broken, complete = _compare_alternatives(tool, change, where, direction)
            findings += [f for f in broken if f not in findings]
            if complete:
                continue
        level, message = _describe(change, where, keyword, sending)
        finding = Finding(level, change.change_type, tool, direction, where, message)
        if finding in findings:
            continue  # the same sentence covers both the minimum and the maximum
        findings.append(finding)
        if change.location in presence:
            value = json.loads(change.new_json if change.new_present else change.old_json)
            parent = change.location.rpartition('/properties/')[0]
            moved.setdefault(parent, {}).setdefault(change.change_type, []).append(
                (finding, value.get('type') if isinstance(value, dict) else None))
    for group in moved.values():
        gone, came = group.get('PROPERTY_REMOVED', []), group.get('PROPERTY_ADDED', [])
        if len(gone) == len(came) == 1 and gone[0][1] == came[0][1]:
            gone[0][0].hint = f'possibly renamed to "{came[0][0].field}"'
    return findings


def _parent(schema: Any, path: str) -> dict:
    """The schema holding the keyword at the end of a JSON pointer, or {} where this side has none."""
    for key in path.split('/')[1:-1]:
        schema = schema.get(key.replace('~1', '/').replace('~0', '~'), {})
    return schema


def _compare_free_form(tool: str, change, old: dict, new: dict, direction: str) -> list[Finding] | None:
    """Judge the values of an object in which callers choose the names, such as environment variables.

    Returns None when it is not certain which values the change affects.
    """
    before, after = json.loads(change.old_json), json.loads(change.new_json)
    if isinstance(before, dict) and isinstance(after, dict):
        return _compare_prepared(tool, before, after, direction, change.location)
    unclear = {*COMPOSITION, 'x-alternatives', 'patternProperties'}
    if (unclear & (old.keys() | new.keys()) or 'object' not in old.get('type', ())
            or 'propertyNames' in old and new.get('properties')):
        return None
    sending = direction == 'input'
    if sending and before is True and (not change.location.count('/') > 1
                                       or old.get('properties') or old.get('required')):
        return None  # callers were told which fields exist, or that there are none
    if before is not False and after is not False:
        return _compare_prepared(tool, *({} if v is True else v for v in (before, after)),
                                 direction, change.location)
    if not sending or isinstance(before, bool) and isinstance(after, bool) and after:
        return None
    where = _readable(change.location)[0]
    verb = 'rejects' if after is False else 'accepts'
    return [Finding('BREAKING' if after is False else 'SAFE', 'ADDITIONAL_PROPERTIES_CHANGED', tool,
                    direction, where, f'{_subject(where, sending)} now {verb} undeclared fields')]


def _compare_positions(tool: str, change, direction: str) -> list[Finding]:
    """Judge lists with a rule for each position, such as coordinates, one position at a time."""
    sides = [json.loads(change.old_json), json.loads(change.new_json)]
    parent = change.location.rpartition('/')[0]
    shortest = min(side.get('maxItems', float('inf')) for side in sides)
    count = max(len(side.get('prefixItems', ())) for side in sides)
    findings = []
    for index in range(count + 1):  # the last round is for every item after those with their own rule
        if index >= shortest:
            break  # only one side can be this long, which the change of maxItems says
        rules = []
        for side in sides:
            own = side.get('prefixItems', ())
            rule = own[index] if index < len(own) else side.get('items', True)
            rules.append({} if rule is True else rule)
        place = f'/prefixItems/{index}' if index < count else '/items'
        findings += _compare_prepared(tool, *rules, direction, parent + place)
    return findings


def _compare_alternatives(tool: str, change, where: str, direction: str) -> tuple[list[Finding], bool]:
    """Report alternatives that are certainly gone, and whether nothing else changed."""
    old, new = forms(json.loads(change.old_json)), forms(json.loads(change.new_json))
    if not old or not new:
        return [], False
    sending = direction == 'input'
    parent = change.location.rpartition('/')[0]
    # Callers send the old forms; for results, the server sends the new ones.
    sent, accepted = (old, new) if sending else (new, old)

    def breaking(form, match):
        pair = (form, match) if sending else (match, form)
        return [f for f in _compare_prepared(tool, *pair, direction, parent) if f.level == 'BREAKING']

    findings = []
    lost = lost_forms(sent, accepted, lambda form, match: bool(breaking(form, match)))
    for form in lost:
        match = changed_match(form, sent, accepted)
        if match is not None and match['type'] == form['type']:
            findings += breaking(form, match)
            continue
        similar = [a for a in accepted if a['type'] == form['type']]
        changes = breaking(form, similar[0]) if sending and len(similar) == 1 else []
        if changes and all(f.code == 'PROPERTY_REMOVED' for f in changes):
            findings += changes  # the value may still be accepted, but these fields are no longer declared
            continue
        missing = needs(form, accepted)
        if missing:
            problem = f'{"now needs" if sending else "no longer always has"} one of: {"; ".join(missing)}'
        else:
            problem = f'{"no longer accepts" if sending else "can now be"} {_show(describe(form))}'
        findings.append(Finding('BREAKING', 'ALTERNATIVE_REMOVED' if sending else 'ALTERNATIVE_ADDED',
                                tool, direction, where, f'{_subject(where, sending)} {problem}'))
    unchanged = {_json(f) for f in sent if f not in lost}
    findings = [f for i, f in enumerate(findings) if f not in findings[:i]]
    return findings, bool(lost) and unchanged == {_json(f) for f in accepted}


def _compare_tool(name: str, old: dict, new: dict) -> list[Finding]:
    findings = _compare_schema(name, old, new, 'input')
    if 'outputSchema' in old and 'outputSchema' in new:
        findings += _compare_schema(name, old, new, 'output')
    elif 'outputSchema' in old:
        findings.append(Finding('BREAKING', 'OUTPUT_SCHEMA_REMOVED', name, 'output', '',
                                'the tool no longer declares a structured result'))
    elif 'outputSchema' in new:
        _prepare('current', name, new, 'outputSchema')
        findings.append(Finding('SAFE', 'OUTPUT_SCHEMA_ADDED', name, 'output', '',
                                'the tool now declares a structured result'))
    if (old.get('description') or '') != (new.get('description') or ''):
        findings.append(Finding('REVIEW', 'DESCRIPTION_CHANGED', name, 'tool', '',
            'the description changed; models read it to decide when and how to call the tool'))
    before, after = _descriptions(old['inputSchema']), _descriptions(new['inputSchema'])
    for path in sorted(before.keys() & after.keys()):
        if before[path] != after[path]:
            findings.append(Finding('REVIEW', 'ARGUMENT_DESCRIPTION_CHANGED', name, 'input', path,
                                    f'the description of argument "{path}" changed'))
    return findings + _compare_hints(name, old.get('annotations') or {}, new.get('annotations') or {})


def _compare_hints(tool: str, old: dict, new: dict) -> list[Finding]:
    """One finding per tool. Hints are claims by the server, not guarantees."""
    def traits(hints):
        value = {k: hints[k] if isinstance(hints.get(k), bool) else d for k, d in HINTS.items()}
        writes = not value['readOnlyHint']
        # The specification gives these two meaning only for tools that write.
        return {'can change data': writes,
                'can destroy data': writes and value['destructiveHint'],
                'can reach outside systems': value['openWorldHint'],
                'is unsafe to retry': writes and not value['idempotentHint']}
    before, after = traits(old), traits(new)
    gained = [t for t in after if after[t] and not before[t]]
    lost = [t for t in after if before[t] and not after[t]]
    findings = []
    if gained:
        findings.append(Finding('REVIEW' if gained == ['is unsafe to retry'] else 'SECURITY',
            'RISK_INCREASED', tool, 'tool', '', 'the server now says this tool ' + ' and '.join(gained)))
    if lost:
        findings.append(Finding('SAFE', 'RISK_REDUCED', tool, 'tool', '',
            'the server no longer says this tool ' + ' or '.join(lost)))
    return findings


def compare_tools(previous: dict[str, dict], current: dict[str, dict]) -> list[Finding]:
    findings = []
    removed, added = sorted(previous.keys() - current.keys()), sorted(current.keys() - previous.keys())
    for tool in added:
        _prepare('current', tool, current[tool])
        findings.append(Finding('SAFE', 'TOOL_ADDED', tool, 'tool', '', 'the tool was added'))
    for tool in removed:
        shape = _json(_prepare('baseline', tool, previous[tool]))
        twins = [n for n in added if _json(_prepare('current', n, current[n])) == shape]
        findings.append(Finding('BREAKING', 'TOOL_REMOVED', tool, 'tool', '', 'the tool was removed',
            hint=f'possibly renamed to "{twins[0]}"' if len(twins) == 1 else ''))
    for tool in sorted(previous.keys() & current.keys()):
        findings += _compare_tool(tool, previous[tool], current[tool])
    findings.sort(key=lambda f: (LEVELS.index(f.level), f.tool, f.direction, f.field, f.code))
    return findings


# --- Who is affected -------------------------------------------------------------

def parse_consumers(value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(value, dict) or set(value) != {'consumers'} or not isinstance(value['consumers'], list):
        raise CheckError('the consumers file must be an object with one "consumers" array')
    consumers = {}
    for number, item in enumerate(value['consumers'], 1):
        with _in(f'consumer number {number}'):
            if not isinstance(item, dict) or not {'name'} <= set(item) <= {'name', 'uses', 'feeds'}:
                raise CheckError('a consumer needs a "name" and may only add "uses" and "feeds"')
            name = _name(item['name'], 'consumer name')
        with _in(f'consumer "{name}"'):
            if name in consumers:
                raise CheckError('the same consumer name appears twice')
            uses, feeds = item.get('uses', {}), item.get('feeds', [])
            if not isinstance(uses, dict) or not isinstance(feeds, list):
                raise CheckError('"uses" must be an object and "feeds" must be an array')
            for tool, arguments in uses.items():
                _name(tool, 'tool name in "uses"')
                if arguments != '*' and not (isinstance(arguments, list)
                                             and all(isinstance(a, str) and a for a in arguments)):
                    raise CheckError(f'tool "{tool}" in "uses" needs "*" or a list of argument names')
            consumers[name] = {'uses': uses, 'feeds': [_name(f, 'name in "feeds"') for f in feeds]}
    for name, consumer in consumers.items():
        for target in consumer['feeds']:
            if target not in consumers:
                raise CheckError(f'consumer "{name}": "feeds" names "{target}", which is not declared')
    return consumers


def _touches(finding: Finding, arguments: Any) -> bool:
    if arguments == '*' or finding.direction != 'input' or not finding.field:
        return True
    if finding.code in ('PROPERTY_ADDED', 'REQUIRED_PROPERTY_ADDED') and finding.level == 'BREAKING':
        # A caller that does not send a newly required argument is exactly who breaks.
        # Inside a nested object that holds only if the caller sends the object.
        parent = re.sub(r'\.?[^.]*$', '', finding.field)
        return not parent or any(_related(parent, a) for a in arguments)
    return any(_related(finding.field, a) for a in arguments)


def _related(a: str, b: str) -> bool:
    def parts(path):
        return [p for p in re.split(r'\.|\[\d*\]', path) if p]
    a, b = parts(a), parts(b)
    shared = min(len(a), len(b))
    return all(x == y or '*' in (x, y) for x, y in zip(a[:shared], b[:shared]))


def attach_consumers(findings: list[Finding], consumers: dict[str, dict]) -> None:
    for finding in findings:
        if finding.level == 'SAFE':
            continue
        direct = sorted(n for n, c in consumers.items()
                        if finding.tool in c['uses'] and _touches(finding, c['uses'][finding.tool]))
        seen, queue = set(direct), deque((n, [n]) for n in direct)
        while queue:
            name, path = queue.popleft()
            finding.affects.append({'consumer': name, 'direct': len(path) == 1, 'path': path})
            for target in sorted(consumers[name]['feeds']):
                if target not in seen:
                    seen.add(target)
                    queue.append((target, [*path, target]))


# --- Reporting -------------------------------------------------------------------

def check(previous: Any, current: Any, consumers: Any = None, *,
          fail_on: str = 'breaking', affected_only: bool = False) -> dict[str, Any]:
    """Compare two tool lists. ``passed`` is the CI verdict."""
    if fail_on not in FAIL_LEVELS:
        raise CheckError('fail_on must be breaking, review or never')
    if affected_only and consumers is None:
        raise CheckError('affected-only needs a consumers file')
    with _in('baseline'):
        old = parse_tools(previous)
    with _in('current'):
        new = parse_tools(current)
    findings = compare_tools(old, new)
    notes = []
    vague = sorted({f.tool for f in findings if f.code == 'PROPERTY_ADDED' and f.level == 'BREAKING'
                    and f.direction == 'input' and 'properties' not in old[f.tool]['inputSchema']})
    if vague:
        notes.append(f'the baseline does not describe the arguments of {len(vague)} changed tool(s), so '
                     'their "new required" results may be old arguments: ' + ', '.join(vague))
    external = [name for name in sorted(old.keys() | new.keys())
                if any(name in listing and _uses_external(listing[name]) for listing in (old, new))]
    if external:
        notes.append(f'{len(external)} tool(s) keep some rules at another address, which is never fetched, so '
                     'changes to those rules are not seen: ' + ', '.join(external))
    if consumers is not None:
        declared = parse_consumers(consumers)
        attach_consumers(findings, declared)
        for name, consumer in declared.items():
            for tool in sorted(consumer['uses'].keys() - old.keys()):
                notes.append(f'{name} declares tool "{tool}", which is not in the baseline')
    blocking = [f for f in findings if f.level in FAIL_LEVELS[fail_on]
                and (f.affects or not affected_only)]
    counts = Counter(f.level for f in findings)
    return {
        'report_version': REPORT_VERSION,
        'passed': not blocking,
        'fail_on': fail_on,
        'affected_only': affected_only,
        'tools': {'previous': len(old), 'current': len(new)},
        'counts': {level.lower(): counts[level] for level in LEVELS},
        'blocking_count': len(blocking),
        'consumers_checked': consumers is not None,
        'affected_consumers': sorted({a['consumer'] for f in findings for a in f.affects}),
        'findings': [asdict(f) for f in findings],
        'notes': notes,
    }


def _affects_text(finding: dict) -> str:
    return ', '.join(a['consumer'] if a['direct'] else
                     f'{a["consumer"]} (through {" > ".join(a["path"][:-1])})'
                     for a in finding['affects'])


def _summary(report: dict) -> str:
    counts = report['counts']
    return (f'{counts["breaking"]} breaking, {counts["security"]} security, '
            f'{counts["review"]} to review, {counts["safe"]} safe')


def _printable(text: str) -> str:
    """Keep third-party names on one line so they cannot forge log commands."""
    return ''.join(c if c.isprintable() else repr(c)[1:-1] for c in text)


def render_text(report: dict) -> str:
    lines = [f'MCP tool check {"passed" if report["passed"] else "FAILED"}: {_summary(report)}']
    for finding in report['findings']:
        hint = f' ({finding["hint"]})' if finding['hint'] else ''
        lines.append(f'{finding["level"]:<8} {finding["tool"]}: {finding["message"]}{hint}')
        if finding['affects']:
            lines.append(f'         affects {_affects_text(finding)}')
    lines += [f'Note: {note}' for note in report['notes']]
    return '\n'.join(map(_printable, lines)) + '\n'


def _markdown(text: str) -> str:
    """Names come from third-party servers: show them literally, never as markup."""
    text = re.sub(r'([\\`*_{}\[\]()#+!|~>-])', r'\\\1', _printable(text))
    return text.replace('&', '&amp;').replace('<', '&lt;').replace('@', '&#64;')


def render_markdown(report: dict) -> str:
    lines = [f'## MCP tool check {"passed" if report["passed"] else "failed"}', '', _summary(report) + '.']
    if report['affected_consumers']:
        lines += ['', '**Affected:** ' + ', '.join(map(_markdown, report['affected_consumers']))]
    if report['findings']:
        affects = report['consumers_checked']
        lines += ['', '| Level | Tool | Change |' + (' Affects |' if affects else ''),
                  '|---|---|---|' + ('---|' if affects else '')]
        for finding in report['findings']:
            hint = f' ({finding["hint"]})' if finding['hint'] else ''
            row = [finding['level'], _markdown(finding['tool']), _markdown(finding['message'] + hint)]
            if affects:
                row.append(_markdown(_affects_text(finding)) or 'none declared')
            lines.append('| ' + ' | '.join(row) + ' |')
    if report['notes']:
        lines += [''] + [f'- {_markdown(note)}' for note in report['notes']]
    return '\n'.join(lines) + '\n'


RENDERERS = {'text': render_text, 'markdown': render_markdown,
             'json': lambda report: json.dumps(report, indent=2, sort_keys=True) + '\n'}


def _print(text: str) -> None:
    """Escape what the output cannot show. Windows often has no Japanese, for example, in a pipe."""
    encoding = getattr(sys.stdout, 'encoding', None) or 'utf-8'
    sys.stdout.write(text.encode(encoding, 'backslashreplace').decode(encoding))


def report_bug(command: str) -> int:
    traceback.print_exc()
    sys.stderr.write(f'{command}: stopped by a bug in air-mcp {installed_version()}, so there is no result. '
                     f'Please report it at {ISSUES}\n')
    return 2


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='air-mcp', description='Find MCP tool changes that break your agents.',
        epilog='Exit codes: 0 passed, 1 blocking changes found, 2 no result (invalid input or a bug).')
    add_version_option(parser)
    parser.add_argument('baseline', type=Path, help='saved tools/list JSON your agents were built against')
    parser.add_argument('current', type=Path, help='new tools/list JSON')
    parser.add_argument('--consumers', type=Path, help='JSON file declaring which agents use which tools')
    parser.add_argument('--fail-on', choices=tuple(FAIL_LEVELS), default='breaking')
    parser.add_argument('--affected-only', action='store_true',
                        help='only fail when a declared consumer is affected')
    parser.add_argument('--format', choices=tuple(RENDERERS), default='text')
    parser.add_argument('--summary', type=Path, help='also append a Markdown report to this file')
    parser.add_argument('--report', type=Path, help='also write the JSON report to this file')
    args = parser.parse_args(argv)
    try:
        report = check(load_json(args.baseline), load_json(args.current),
                       load_json(args.consumers) if args.consumers else None,
                       fail_on=args.fail_on, affected_only=args.affected_only)
        if args.summary:
            with args.summary.open('a', encoding='utf-8') as output:
                output.write(render_markdown(report))
        if args.report:
            args.report.write_text(RENDERERS['json'](report), encoding='utf-8')
    except CheckError as exc:
        sys.stderr.write(_printable(f'air-mcp: {exc}') + '\n')
        return 2
    except OSError:
        sys.stderr.write('air-mcp: cannot write the summary or report file\n')
        return 2
    except Exception:  # Python would exit with 1, which means "blocking changes found"
        return report_bug('air-mcp')
    _print(RENDERERS[args.format](report))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
