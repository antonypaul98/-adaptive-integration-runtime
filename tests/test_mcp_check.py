import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from air.mcp_check import CheckError, check, main, parse_tools, render_markdown, render_text

EXAMPLES = Path(__file__).parents[1] / 'examples' / 'mcp-check'
STRING = {'type': 'string'}
PAIR = {'type': 'array', 'items': [STRING, {'type': 'number'}], 'minItems': 2, 'maxItems': 2}


def obj(properties=None, required=(), **extra):
    return {'type': 'object', 'properties': properties or {}, 'required': list(required), **extra}


def tools(schema=None, name='t', **extra):
    return {'tools': [{'name': name, 'inputSchema': schema or obj(), **extra}]}


def found(old, new, **options):
    return [(f['level'], f['code'], f['field']) for f in check(old, new, **options)['findings']]


@pytest.mark.parametrize('old, new, expected', [
    (obj(), obj({'a': STRING}), ('SAFE', 'PROPERTY_ADDED', 'a')),
    (obj(), obj({'a': STRING}, ['a']), ('BREAKING', 'PROPERTY_ADDED', 'a')),
    (obj({'a': STRING}), obj(), ('BREAKING', 'PROPERTY_REMOVED', 'a')),
    (obj({'a': STRING}, ['a']), obj(), ('BREAKING', 'PROPERTY_REMOVED', 'a')),
    (obj({'a': STRING}), obj({'a': STRING}, ['a']), ('BREAKING', 'REQUIRED_PROPERTY_ADDED', 'a')),
    (obj({'a': STRING}, ['a']), obj({'a': STRING}), ('SAFE', 'REQUIRED_PROPERTY_REMOVED', 'a')),
    (obj({'a': STRING}), obj({'a': {'type': 'integer'}}), ('BREAKING', 'TYPE_CHANGED', 'a')),
    (obj({'a': {'type': 'integer'}}), obj({'a': {'type': 'number'}}), ('SAFE', 'TYPE_CHANGED', 'a')),
    (obj({'a': {'enum': ['x', 'y']}}), obj({'a': {'enum': ['x']}}), ('BREAKING', 'ENUM_VALUES_REMOVED', 'a')),
    (obj({'a': {'enum': ['x']}}), obj({'a': {'enum': ['x', 'y']}}), ('SAFE', 'ENUM_VALUES_ADDED', 'a')),
    (obj({'n': {'type': 'integer', 'maximum': 9}}), obj({'n': {'type': 'integer', 'maximum': 5}}),
     ('BREAKING', 'SCHEMA_BOUND_CHANGED', 'n')),
    (obj({'l': {'type': 'array', 'items': obj({'a': STRING})}}), obj({'l': {'type': 'array', 'items': obj()}}),
     ('BREAKING', 'PROPERTY_REMOVED', 'l[].a')),
    (obj(), obj(additionalProperties=False), ('REVIEW', 'ADDITIONAL_PROPERTIES_CHANGED', '')),
    (obj({'a': {**STRING, 'pattern': 'x'}}), obj({'a': {**STRING, 'pattern': 'y'}}),
     ('REVIEW', 'UNSUPPORTED_FIELD_CHANGED', 'a')),
    (obj({'a': {**STRING, 'default': 'x'}}), obj({'a': {**STRING, 'default': 'y'}}),
     ('REVIEW', 'UNSUPPORTED_FIELD_CHANGED', 'a')),
])
def test_input_changes(old, new, expected):
    assert found(tools(old), tools(new)) == [expected]


@pytest.mark.parametrize('old, new, expected', [
    (obj({'a': STRING}), obj(), ('BREAKING', 'PROPERTY_REMOVED', 'a')),
    (obj(), obj({'a': STRING}), ('SAFE', 'PROPERTY_ADDED', 'a')),
    (obj({'a': {'enum': ['x']}}), obj({'a': {'enum': ['x', 'y']}}), ('BREAKING', 'ENUM_VALUES_ADDED', 'a')),
    (obj({'a': STRING}, ['a']), obj({'a': STRING}), ('BREAKING', 'REQUIRED_PROPERTY_REMOVED', 'a')),
])
def test_output_changes_use_the_opposite_direction(old, new, expected):
    assert found(tools(outputSchema=old), tools(outputSchema=new)) == [expected]


@pytest.mark.parametrize('old, new', [
    ({'type': 'object'}, {'$schema': 'https://json-schema.org/draft/2020-12/schema'}),
    (obj({'a': {'anyOf': [STRING, {'type': 'null'}]}}), obj({'a': {'type': ['null', 'string']}})),
    (obj({'a': {'const': 'x'}}), obj({'a': {'enum': ['x']}})),
    (obj({'a': {'$ref': '#/$defs/A'}}, **{'$defs': {'A': STRING}}), obj({'a': STRING})),
    (obj({'a': {**STRING, 'title': 'A'}}), obj({'a': STRING})),
    # Pydantic has written the same Literal in each of these ways.
    (obj({'a': {'const': 'x'}}), obj({'a': {'const': 'x', **STRING}})),
    (obj({'a': {'const': 'x', 'enum': ['x'], **STRING}}), obj({'a': {'const': 'x', **STRING}})),
    (obj({'a': {'anyOf': [{'const': 'x'}, {'type': 'null'}]}}),
     obj({'a': {'anyOf': [{'const': 'x', **STRING}, {'type': 'null'}]}})),
    (obj({'a': {'enum': [1, 2]}}), obj({'a': {'enum': [1, 2], 'type': 'number'}})),
    # Zod 3 and Zod 4 spellings of one fixed-length list, then the current JSON Schema one.
    (obj({'a': PAIR}), obj({'a': {**PAIR, 'additionalItems': False}})),
    (obj({'a': PAIR}), obj({'a': {'type': 'array', 'prefixItems': PAIR['items'], 'minItems': 2, 'maxItems': 2}})),
    # No items after the listed ones is a limit on the length; a repeated rule adds nothing.
    (obj({'a': {**PAIR, 'maxItems': 2}}), obj({'a': {'type': 'array', 'prefixItems': PAIR['items'], 'minItems': 2, 'items': False}})),
    (obj({'a': {'type': 'array', 'items': STRING, 'maxItems': 2}}),
     obj({'a': {'type': 'array', 'prefixItems': [STRING, STRING], 'maxItems': 2}})),
    (obj({'a': {'type': 'array', 'prefixItems': [STRING], 'items': True}}), obj({'a': {'type': 'array', 'prefixItems': [STRING]}})),
    (obj({'a': {'type': 'array', 'maxItems': 0}}), obj({'a': {'type': 'array', 'items': False}})),
    (obj({'a': {'type': 'object', 'additionalProperties': STRING}}),
     obj({'a': {'type': 'object', 'additionalProperties': STRING, 'propertyNames': STRING}})),
    (obj({'a': {'type': 'object', 'additionalProperties': {}}}), obj({'a': {'type': 'object'}})),
    (obj({'a': STRING}), obj({'a': {**STRING, 'minLength': 0}})),
    (obj({'a': {'type': 'array'}}), obj({'a': {'type': 'array', 'minItems': 0, 'uniqueItems': False}})),
    (obj({'a': {'$ref': '#/$defs/Box%3Cint%3E'}}, **{'$defs': {'Box<int>': STRING}}), obj({'a': STRING})),
    (obj({'a': {'$ref': '#/$defs/A', **STRING}}, **{'$defs': {'A': {'enum': ['x']}}}),
     obj({'a': {'enum': ['x']}})),
    # Every way to point at a definition in the same document.
    (obj({'a': {'$ref': '#name'}}, **{'$defs': {'A': {'$anchor': 'name', **STRING}}}), obj({'a': STRING})),
    (obj({'a': {'$ref': '#name'}}, definitions={'A': {'$id': '#name', **STRING}}), obj({'a': STRING})),
    (obj({'a': {'$ref': 'A'}}, **{'$defs': {'A': {'$id': 'A', **STRING}}}), obj({'a': STRING})),
    (obj({'a': {'$ref': 'item.json#x'}}, **{'$id': 'https://example.com/tool.json', '$defs': {
        'A': {'$id': 'https://example.com/item.json', '$defs': {'X': {'$anchor': 'x', **STRING}}}}}),
     obj({'a': STRING})),
    (obj({'a': {'$ref': '#name'}}, **{'$id': 'urn:example:tool', '$defs': {'A': {'$anchor': 'name', **STRING}}}),
     obj({'a': STRING})),
    (obj({'a': {'$anchor': 'name', **STRING}}), obj({'a': STRING})),
])
def test_equivalent_schemas_are_not_changes(old, new):
    assert found(tools(old), tools(new)) == []


@pytest.mark.parametrize('old, new, expected', [
    ({'const': 'x'}, {'const': 'y', **STRING}, 'BREAKING'),
    ({'const': 'x'}, {'const': 1}, 'BREAKING'),
    ({'const': True}, {'const': 1}, 'BREAKING'),
    ({'enum': ['x', None]}, {'enum': ['x'], **STRING}, 'BREAKING'),
    (STRING, {**STRING, 'minLength': 1}, 'BREAKING'),
    ({'type': 'array'}, {'type': 'array', 'uniqueItems': True}, 'BREAKING'),
    (PAIR, {**PAIR, 'items': [STRING, STRING]}, 'BREAKING'),
    ({**PAIR, 'maxItems': 3}, {**PAIR, 'maxItems': 3, 'additionalItems': False}, 'BREAKING'),
    (PAIR, {**PAIR, 'minItems': 3, 'maxItems': 3}, 'BREAKING'),
    ({'type': 'object'}, {'type': 'object', 'propertyNames': {'pattern': 'x'}}, 'REVIEW'),
])
def test_real_changes_near_equivalent_spellings_are_still_found(old, new, expected):
    assert expected in [level for level, _, _ in found(tools(obj({'a': old})), tools(obj({'a': new})))]


def mapping(values, **extra):
    return {'type': 'object', 'additionalProperties': values, **extra}


@pytest.mark.parametrize('old, new, sent, returned', [
    (STRING, {'type': 'integer'}, 'BREAKING', 'BREAKING'),
    ({'type': 'integer'}, {'type': 'number'}, 'SAFE', 'BREAKING'),
    ({'enum': ['x', 'y']}, {'enum': ['x']}, 'BREAKING', 'SAFE'),
    ({'anyOf': [STRING, {'type': 'array', 'items': STRING}]}, STRING, 'BREAKING', 'REVIEW'),
    ({**STRING, 'pattern': 'x'}, {**STRING, 'pattern': 'y'}, 'REVIEW', 'REVIEW'),
])
def test_values_of_a_free_form_object(old, new, sent, returned):
    old, new = obj({'a': mapping(old)}), obj({'a': mapping(new)})
    assert [(level, where) for level, _, where in found(tools(old), tools(new))] == [(sent, 'a.*')]
    result = found(tools(outputSchema=old), tools(outputSchema=new))
    assert [(level, where) for level, _, where in result] == [(returned, 'a.*')]


def test_fields_inside_the_values_of_a_free_form_object():
    def servers(*required):
        return tools(obj({'servers': mapping(mapping(obj({n: STRING for n in required}, required)))}))
    report = check(servers('url'), servers('url', 'key'), {'consumers': [
        {'name': 'whole', 'uses': {'t': ['servers']}}, {'name': 'inside', 'uses': {'t': ['servers.main.dev.url']}},
        {'name': 'other', 'uses': {'t': ['name']}}]})
    assert [(f['level'], f['message']) for f in report['findings']] == [
        ('BREAKING', 'new required argument "servers.*.*.key" was added')]
    assert report['affected_consumers'] == ['inside', 'whole']


def test_description_inside_a_free_form_object():
    def described(text):
        return tools(obj({'a': mapping(obj({'b': {**STRING, 'description': text}}))}))
    assert found(described('one'), described('two')) == [('REVIEW', 'ARGUMENT_DESCRIPTION_CHANGED', 'a.*.b')]


NUMBER, WHOLE = {'type': 'number'}, {'type': 'integer'}
FREE = {'type': 'object'}


@pytest.mark.parametrize('old, new, sent, returned', [
    (FREE, mapping(STRING), [('BREAKING', 'a.*')], [('SAFE', 'a.*')]),
    (mapping(STRING), FREE, [('SAFE', 'a.*')], [('BREAKING', 'a.*')]),
    (mapping(STRING), mapping(False), [('BREAKING', 'a')], [('REVIEW', 'a')]),
    (mapping(False), mapping(STRING), [('SAFE', 'a')], [('REVIEW', 'a')]),
    # No field was listed, so whatever a caller sends may now be refused.
    (FREE, mapping(False), [('BREAKING', 'a')], [('SAFE', 'a')]),
    (FREE, mapping(False, properties={'x': STRING}), [('BREAKING', 'a'), ('SAFE', 'a.x')], [('SAFE', 'a'), ('SAFE', 'a.x')]),
    (mapping(mapping(True)), mapping(mapping(WHOLE)), [('BREAKING', 'a.*.*')], [('SAFE', 'a.*.*')]),
    # Fields were listed, so only callers sending others are affected.
    (obj({'x': STRING}), mapping(STRING, properties={'x': STRING}), [('REVIEW', 'a')], [('SAFE', 'a.*')]),
    (obj({'x': STRING}), mapping(False, properties={'x': STRING}), [('REVIEW', 'a')], [('SAFE', 'a')]),
    # A pattern or a list of names may still allow what the callers send.
    (FREE, mapping(False, patternProperties={'^x': STRING}), [('REVIEW', 'a'), ('REVIEW', 'a')], None),
    (mapping(STRING, propertyNames={'enum': ['x']}),
     mapping(False, propertyNames={'enum': ['x']}, properties={'x': STRING}), [('REVIEW', 'a'), ('SAFE', 'a.x')], None),
    # A list that has a rule for its items on one side only.
    ({'type': 'array', 'items': mapping(STRING)}, {'type': 'array'}, [('SAFE', 'a[]'), ('SAFE', 'a[].*')], None),
    ({'type': 'array'}, {'type': 'array', 'items': mapping(STRING)}, [('BREAKING', 'a[]'), ('REVIEW', 'a[]')], None),
])
def test_an_object_with_free_form_names(old, new, sent, returned):
    old, new = obj({'a': old}), obj({'a': new})
    assert [(level, where) for level, _, where in found(tools(old), tools(new))] == sent
    if returned is not None:
        result = found(tools(outputSchema=old), tools(outputSchema=new))
        assert [(level, where) for level, _, where in result] == returned


@pytest.mark.parametrize('new', [mapping(STRING), mapping(False)])
def test_a_tool_that_described_no_arguments_gains_a_rule_for_others(new):
    assert [level for level, _, _ in found(tools(FREE), tools(new))] == ['REVIEW']


@pytest.mark.parametrize('pattern', ['^(.*)$', r'^[\s\S]*$', '^.*$'])  # the first two: TypeBox 0.34 and 1
def test_a_pattern_that_allows_any_name(pattern):
    def named(values):
        return obj({'a': {**FREE, 'patternProperties': {pattern: values}}})
    assert found(tools(named(STRING)), tools(obj({'a': mapping(STRING)}))) == []
    assert [f[::2] for f in found(tools(named(STRING)), tools(named(WHOLE)))] == [('BREAKING', 'a.*')]


def test_who_sends_a_value_with_a_name_of_their_own():
    consumers = {'consumers': [{'name': 'bot', 'uses': {'t': ['env.PATH']}}, {'name': 'other', 'uses': {'t': ['name']}}]}
    report = check(tools(obj({'env': FREE, 'name': STRING})), tools(obj({'env': mapping(STRING), 'name': STRING})), consumers)
    assert [f['message'] for f in report['findings']] == ['argument "env.*" changed type from any to string']
    assert report['affected_consumers'] == ['bot']


@pytest.mark.parametrize('old, new, sent, returned, message', [
    (NUMBER, {**NUMBER, 'exclusiveMinimum': 0}, 'BREAKING', 'SAFE', 'minimum of {} changed from unset to above 0'),
    ({**NUMBER, 'exclusiveMaximum': 9}, {**NUMBER, 'exclusiveMaximum': 5}, 'BREAKING', 'SAFE',
     'maximum of {} changed from below 9 to below 5'),
    ({**NUMBER, 'exclusiveMaximum': 5}, NUMBER, 'SAFE', 'BREAKING', 'maximum of {} changed from below 5 to unset'),
    # The same number, now excluded; then a looser limit written the other way.
    ({**NUMBER, 'minimum': 0}, {**NUMBER, 'exclusiveMinimum': 0}, 'BREAKING', 'SAFE',
     'minimum of {} changed from 0 to above 0'),
    ({**NUMBER, 'exclusiveMinimum': 3}, {**NUMBER, 'minimum': 1}, 'SAFE', 'BREAKING',
     'minimum of {} changed from above 3 to 1'),
    (WHOLE, {**WHOLE, 'exclusiveMinimum': 0}, 'BREAKING', 'SAFE', 'minimum of {} changed from unset to 1'),
    ({**WHOLE, 'type': ['integer', 'null'], 'exclusiveMaximum': 10},
     {**WHOLE, 'type': ['integer', 'null'], 'exclusiveMaximum': 4.5}, 'BREAKING', 'SAFE',
     'maximum of {} changed from 9 to 4'),
])
def test_exclusive_limits(old, new, sent, returned, message):
    old, new = obj({'a': old}), obj({'a': new})
    for listings, level, subject in (
            ((tools(old), tools(new)), sent, 'argument "a"'),
            ((tools(outputSchema=old), tools(outputSchema=new)), returned, 'result field "a"')):
        assert [(f['level'], f['message']) for f in check(*listings)['findings']] == [(level, message.format(subject))]


@pytest.mark.parametrize('old, new', [
    ({**WHOLE, 'minimum': 1}, {**WHOLE, 'exclusiveMinimum': 0}),  # Zod min(1) and positive()
    ({**WHOLE, 'maximum': 9}, {**WHOLE, 'maximum': 20, 'exclusiveMaximum': 10}),
    ({**NUMBER, 'minimum': 0, 'exclusiveMinimum': True}, {**NUMBER, 'exclusiveMinimum': 0}),  # draft 4
    ({**NUMBER, 'minimum': 0, 'exclusiveMinimum': False}, {**NUMBER, 'minimum': 0}),
    ({**NUMBER, 'exclusiveMinimum': 5}, {**NUMBER, 'exclusiveMinimum': 5, 'minimum': 5}),
])
def test_the_same_limit_written_differently_is_not_a_change(old, new):
    for a, b in ((old, new), (new, old)):
        assert found(tools(obj({'a': a})), tools(obj({'a': b}))) == []
        assert found(tools(outputSchema=obj({'a': a})), tools(outputSchema=obj({'a': b}))) == []


def test_unusual_limits_do_not_stop_the_check():
    limits = [{**NUMBER, 'exclusiveMinimum': value} for value in ('5', None, [1])]
    assert all(found(tools(obj({'a': NUMBER})), tools(obj({'a': limit}))) == [
        ('REVIEW', 'UNSUPPORTED_FIELD_CHANGED', 'a')] for limit in limits)
    names = obj({'minimum': NUMBER, 'exclusiveMinimum': NUMBER})
    assert found(tools(names), tools(obj())) == [
        ('BREAKING', 'PROPERTY_REMOVED', 'exclusiveMinimum'), ('BREAKING', 'PROPERTY_REMOVED', 'minimum')]


NUMBER, WHOLE, LIST = {'type': 'number'}, {'type': 'integer'}, {'type': 'array'}


@pytest.mark.parametrize('old, new, sent, returned', [
    (LIST, {**LIST, 'uniqueItems': True}, 'BREAKING', 'SAFE'),
    (WHOLE, {**WHOLE, 'multipleOf': 5}, 'BREAKING', 'SAFE'),
    ({**WHOLE, 'multipleOf': 5}, {**WHOLE, 'multipleOf': 10}, 'BREAKING', 'SAFE'),
    ({**WHOLE, 'multipleOf': 4}, {**WHOLE, 'multipleOf': 6}, 'BREAKING', 'BREAKING'),
    # 0.1 / 0.01 is not a whole number in binary arithmetic.
    ({**NUMBER, 'multipleOf': 0.01}, {**NUMBER, 'multipleOf': 0.1}, 'BREAKING', 'SAFE'),
])
def test_duplicates_and_multiples(old, new, sent, returned):
    def level(a, b, output=False):
        a, b = (tools(outputSchema=obj({'a': s})) if output else tools(obj({'a': s})) for s in (a, b))
        ((result, _, _),) = found(a, b)
        return result
    opposite = {'BREAKING': 'SAFE', 'SAFE': 'BREAKING'}
    assert level(old, new) == sent
    assert level(old, new, output=True) == returned
    if sent != returned:
        assert level(new, old) == opposite[sent]
        assert level(new, old, output=True) == opposite[returned]


@pytest.mark.parametrize('old, new', [
    (WHOLE, {**WHOLE, 'multipleOf': 1}),
    (WHOLE, {**WHOLE, 'multipleOf': 0.5}),
    (WHOLE, {**NUMBER, 'multipleOf': 1}),
    ({**WHOLE, 'multipleOf': 5}, {**NUMBER, 'multipleOf': 5}),
    ({'type': ['integer', 'string']}, {'type': ['string', 'integer'], 'multipleOf': 0.5}),
    ({**WHOLE, 'multipleOf': 3}, {**WHOLE, 'multipleOf': 1.5}),
    ({**LIST, 'maxItems': 1}, {**LIST, 'maxItems': 1, 'uniqueItems': True}),
    (STRING, {**STRING, 'minItems': 1, 'multipleOf': 2}),
])
def test_rules_that_restrict_nothing_are_not_changes(old, new):
    assert found(tools(obj({'a': old})), tools(obj({'a': new}))) == []


@pytest.mark.parametrize('old, new', [
    ({**LIST, 'maxItems': 1}, {**LIST, 'uniqueItems': True}),  # no caller could send a duplicate
    (WHOLE, {**NUMBER, 'multipleOf': 0.5}),
    ({**NUMBER, 'multipleOf': 10}, {**NUMBER, 'multipleOf': 1}),
    ({**NUMBER, 'multipleOf': 5}, WHOLE),
    # A rule for a type that nobody could send before.
    (STRING, {'type': ['string', 'array'], 'minItems': 1, 'uniqueItems': True}),
    (STRING, {'type': ['string', 'integer'], 'minimum': 1, 'multipleOf': 5}),
    (STRING, {'type': ['string', 'number'], 'exclusiveMinimum': 0}),
    (STRING, {'type': ['string', 'object'], 'properties': {'id': STRING}, 'required': ['id']}),
])
def test_accepting_more_is_safe_whatever_rules_come_with_it(old, new):
    assert {level for level, _, _ in found(tools(obj({'a': old})), tools(obj({'a': new})))} == {'SAFE'}


def row(*rules, **extra):
    return {'type': 'array', 'prefixItems': list(rules), **extra}


@pytest.mark.parametrize('old, new, sent, returned', [
    (row(NUMBER, NUMBER), row(NUMBER, WHOLE), [('BREAKING', 'a[1]')], [('SAFE', 'a[1]')]),
    (row(NUMBER, NUMBER), row(NUMBER, STRING), [('BREAKING', 'a[1]')], [('BREAKING', 'a[1]')]),
    (row(obj({'x': STRING})), row(obj({'x': STRING}, ['x'])), [('BREAKING', 'a[0].x')], [('SAFE', 'a[0].x')]),
    # One rule for every item becomes a rule for each position, and the reverse.
    ({**LIST, 'items': STRING}, row(STRING, WHOLE, items=STRING), [('BREAKING', 'a[1]')], [('BREAKING', 'a[1]')]),
    (row(WHOLE, WHOLE), {**LIST, 'items': WHOLE}, [('BREAKING', 'a[]')], [('SAFE', 'a[]')]),
    # A third position: nobody could send it before, and the longer limit says the rest.
    (row(NUMBER, NUMBER, maxItems=2), row(NUMBER, NUMBER, STRING, maxItems=3), [('SAFE', 'a')], [('BREAKING', 'a')]),
    (row(NUMBER, NUMBER), row(NUMBER, NUMBER, items=False), [('BREAKING', 'a')], [('SAFE', 'a')]),
    (row(row(NUMBER)), row(row(STRING)), [('BREAKING', 'a[0][0]')], [('BREAKING', 'a[0][0]')]),
    (row({**STRING, 'pattern': 'x'}), row({**STRING, 'pattern': 'y'}), [('REVIEW', 'a[0]')], [('REVIEW', 'a[0]')]),
    ({**LIST, 'items': False}, {**LIST, 'items': WHOLE}, [('SAFE', 'a')], [('BREAKING', 'a')]),
    (STRING, {**row(NUMBER), 'type': ['array', 'string']}, [('SAFE', 'a')], [('BREAKING', 'a')]),
    ({'anyOf': [row(NUMBER), STRING]}, {'anyOf': [row(WHOLE), STRING]}, [('BREAKING', 'a[0]'), ('REVIEW', 'a')], None),
])
def test_rules_by_position_in_a_list(old, new, sent, returned):
    old, new = obj({'a': old}), obj({'a': new})
    assert [(level, where) for level, _, where in found(tools(old), tools(new))] == sent
    if returned is not None:
        result = found(tools(outputSchema=old), tools(outputSchema=new))
        assert [(level, where) for level, _, where in result] == returned


def test_who_sends_a_list_with_a_changed_position():
    consumers = {'consumers': [{'name': 'bot', 'uses': {'t': ['points.x']}}, {'name': 'other', 'uses': {'t': ['name']}}]}
    def points(kind):
        return tools(obj({'points': row(obj({'x': {'type': kind}})), 'name': STRING}))
    report = check(points('number'), points('string'), consumers)
    assert [f['message'] for f in report['findings']] == [
        'argument "points[0].x" changed type from number to string']
    assert report['affected_consumers'] == ['bot']


@pytest.mark.parametrize('key', ['items', 'prefixItems'])
def test_description_of_a_position_in_a_list(key):
    def described(text):
        return tools(obj({'a': {**LIST, key: [STRING, {**STRING, 'description': text}]}}))
    assert found(described('one'), described('two')) == [('REVIEW', 'ARGUMENT_DESCRIPTION_CHANGED', 'a[1]')]


def test_a_changed_type_is_reported_once():
    old, new = obj({'a': obj({'b': STRING, 'c': STRING})}), obj({'a': {**WHOLE, 'minimum': 1}})
    report = check(tools(old), tools(new), {'consumers': [{'name': 'bot', 'uses': {'t': ['a.b']}}]})
    assert [(f['code'], f['field']) for f in report['findings']] == [('TYPE_CHANGED', 'a')]
    assert report['affected_consumers'] == ['bot']


@pytest.mark.parametrize('old, new', [
    ({'enum': [5, 10]}, {**WHOLE, 'multipleOf': 5}),  # the fixed values already follow the rule
    (WHOLE, {**WHOLE, 'multipleOf': 0}),
    (LIST, {**LIST, 'uniqueItems': 'yes'}),
])
def test_rules_that_cannot_be_judged_stay_in_review(old, new):
    levels = {level for level, _, _ in found(tools(obj({'a': old})), tools(obj({'a': new})))}
    assert 'REVIEW' in levels and 'BREAKING' not in levels


def test_javascript_integer_limit_is_one_review_not_a_failure():
    plain, limit = {'type': 'integer'}, 2 ** 53 - 1
    limited = {**plain, 'minimum': -limit, 'maximum': limit}
    old, new = tools(obj({'a': plain})), tools(obj({'a': limited}))
    assert found(old, new) == [('REVIEW', 'SCHEMA_BOUND_CHANGED', 'a')]
    assert check(old, new)['passed']
    assert not check(old, new, fail_on='review')['passed']
    # Any other limit, including one added beside it or replacing it, is a real restriction.
    beside = tools(obj({'a': {**limited, 'maximum': 100}}))
    assert ('BREAKING', 'SCHEMA_BOUND_CHANGED', 'a') in found(old, beside)
    assert found(new, beside) == [('BREAKING', 'SCHEMA_BOUND_CHANGED', 'a')]


def test_change_behind_a_shared_definition_is_found():
    def schema(kind):
        return obj({'a': {'$ref': '#/$defs/A'}}, **{'$defs': {'A': obj({'b': {'type': kind}})}})
    assert found(tools(schema('string')), tools(schema('integer'))) == [('BREAKING', 'TYPE_CHANGED', 'a.b')]


def test_recursive_definition_is_supported():
    def schema(kind):
        node = obj({'v': {'type': kind}, 'next': {'$ref': '#/$defs/N'}})
        return obj({'n': {'$ref': '#/$defs/N'}}, **{'$defs': {'N': node}})
    assert found(tools(schema('string')), tools(schema('string'))) == []
    assert found(tools(schema('string')), tools(schema('integer'))) == [('BREAKING', 'TYPE_CHANGED', 'n.v')]


def test_references_below_an_id_start_at_that_id():
    def schema(kind):
        inner = {'$id': 'https://example.com/a', **obj({'b': {'$ref': '#/$defs/T'}}), '$defs': {'T': {'type': kind}}}
        return obj({'a': {'$ref': 'https://example.com/a'}}, **{'$defs': {'A': inner, 'T': STRING}})
    assert found(tools(schema('string')), tools(schema('integer'))) == [('BREAKING', 'TYPE_CHANGED', 'a.b')]
    # Without its own "T", the path is read from the top of the document instead.
    outer = schema('string')
    del outer['$defs']['A']['$defs']
    assert found(tools(outer), tools(schema('string'))) == []
    outer['$defs']['A']['properties']['b'], outer['$defs']['T'] = {'$ref': '#t'}, {'$anchor': 't', **STRING}
    assert found(tools(outer), tools(schema('string'))) == []


def test_recursive_reference_to_an_anchor():
    def schema(kind, ref):
        node = obj({'v': {'type': kind}, 'next': {'$ref': ref}}, **{'$anchor': 'node'})
        return obj({'n': {'$ref': ref}}, **{'$defs': {'N': node}})
    assert found(tools(schema('string', '#node')), tools(schema('string', '#/$defs/N'))) == []
    assert found(tools(schema('string', '#node')), tools(schema('integer', '#node'))) == [
        ('BREAKING', 'TYPE_CHANGED', 'n.v')]


def test_names_that_are_not_references_are_ignored():
    fake = {'default': {'$anchor': 'x', '$id': 'A'}, **obj({'$anchor': STRING, '$id': STRING})}
    assert found(tools(obj({'a': fake})), tools(obj({'a': fake}))) == []
    with pytest.raises(CheckError, match='cannot be resolved'):
        check(tools(obj({'a': fake, 'b': {'$ref': '#x'}})), tools())


EXTERNAL = {'$ref': 'https://example.com/address.json'}


def test_external_reference_does_not_stop_the_check_and_is_noted():
    def listing(second):
        return {'tools': [*tools(obj({'a': EXTERNAL}))['tools'], *tools(second, name='other')['tools']]}
    report = check(listing(obj({'b': STRING})), listing(obj()))
    assert [(f['level'], f['tool'], f['field']) for f in report['findings']] == [('BREAKING', 'other', 'b')]
    assert report['notes'] == ['1 tool(s) keep some rules at another address, which is never fetched, so '
                               'changes to those rules are not seen: t']


@pytest.mark.parametrize('part', ['inputSchema', 'outputSchema'])
@pytest.mark.parametrize('old, new, field', [
    (obj({'a': EXTERNAL}), obj({'a': {'$ref': 'https://example.com/v2.json'}}), 'a'),
    (obj({'a': EXTERNAL}), obj({'a': obj({'b': STRING}, ['b'])}), 'a'),
    (obj({'a': obj({'b': STRING}, ['b'])}), obj({'a': {**EXTERNAL, 'type': 'object'}}), 'a'),
    (obj(**EXTERNAL), obj({'b': STRING}, ['b']), ''),
])
def test_a_changed_external_reference_asks_for_review(old, new, field, part):
    old, new = tools(**{part: old}) if part == 'outputSchema' else tools(old), (
        tools(**{part: new}) if part == 'outputSchema' else tools(new))
    assert found(old, new) == [('REVIEW', 'UNSUPPORTED_FIELD_CHANGED', field)]


def test_argument_named_like_a_schema_keyword():
    names = ('description', 'title', '$ref', 'properties', 'required', 'items', 'password', 'default')
    old = obj({name: STRING for name in names})
    assert found(tools(old), tools(obj())) == [('BREAKING', 'PROPERTY_REMOVED', n) for n in sorted(names)]


def test_alternatives_ask_for_review_without_inventing_removed_fields():
    plain = obj({'item': obj({'a': STRING})})
    either = obj({'item': {'anyOf': [obj({'a': STRING}), obj({'b': STRING})]}})
    assert found(tools(plain), tools(either)) == [('REVIEW', 'UNSUPPORTED_FIELD_CHANGED', 'item')]


def test_alternatives_do_not_hide_a_removed_sibling():
    old = obj({'a': STRING, 'b': STRING})
    new = obj({'a': STRING}, anyOf=[{'required': ['a']}, {'required': ['c']}])
    assert ('BREAKING', 'PROPERTY_REMOVED', 'b') in found(tools(old), tools(new))


LIST = {'type': 'array', 'items': STRING}


def kind(name, field):
    return obj({'kind': {'const': name}, field: STRING}, ['kind', field])


def either(*options, key='anyOf', **extra):
    return obj({'a': {key: list(options), **extra}})


@pytest.mark.parametrize('old, new, expected', [
    (either(STRING, LIST), obj({'a': STRING}), 'argument "a" no longer accepts a list of string'),
    (either(STRING, LIST), either(STRING, {'type': 'integer'}), 'argument "a" no longer accepts a list of string'),
    (either(obj({'url': STRING}, ['url']), obj({'path': STRING}, ['path'])),
     obj({'a': obj({'url': STRING}, ['url'])}), 'argument "a" no longer accepts an object with path'),
    (either(kind('url', 'u'), kind('file', 'f'), kind('text', 't')), either(kind('url', 'u'), kind('file', 'f')),
     'argument "a" no longer accepts an object with kind = "text"'),
    (either(kind('url', 'u'), kind('file', 'f'), kind('text', 't'), key='oneOf', discriminator={'x': 1}),
     either(kind('url', 'u'), kind('file', 'f'), key='oneOf', discriminator={'x': 2}),
     'argument "a" no longer accepts an object with kind = "text"'),
    (obj({'l': {'type': 'array', 'items': {'anyOf': [STRING, LIST]}}}), obj({'l': LIST}),
     'argument "l[]" no longer accepts a list of string'),
    # An edited alternative is reported by what changed inside it.
    (either(STRING, obj({'x': STRING, 'y': STRING})), either(STRING, obj({'x': STRING})),
     'argument "a.y" was removed'),
])
def test_removed_alternative_is_breaking(old, new, expected):
    report = check(tools(old), tools(new))
    assert expected in [f['message'] for f in report['findings'] if f['level'] == 'BREAKING']
    assert not report['passed']


def test_removed_alternative_is_reported_once():
    assert found(tools(either(STRING, LIST)), tools(obj({'a': STRING}))) == [
        ('BREAKING', 'ALTERNATIVE_REMOVED', 'a')]


def test_result_alternatives_use_the_opposite_direction():
    one, two = obj({'a': STRING}), either(STRING, LIST)
    assert found(tools(outputSchema=one), tools(outputSchema=two)) == [('BREAKING', 'ALTERNATIVE_ADDED', 'a')]
    assert check(tools(outputSchema=two), tools(outputSchema=one))['passed']


@pytest.mark.parametrize('old, new', [
    (obj({'a': STRING}), either(STRING, LIST)),
    (either(STRING, LIST), either(LIST, {'type': 'integer'}, STRING)),
    # One object split into two that together accept the same values.
    (obj({'a': obj({'k': {'enum': ['x', 'y']}}, ['k'])}),
     either(obj({'k': {'const': 'x'}}, ['k']), obj({'k': {'const': 'y'}}, ['k']))),
    (either({'enum': ['x', 'y']}, LIST), either({'const': 'x'}, {'const': 'y'}, LIST)),
    (either({'type': 'integer'}, LIST), either({'type': 'number'}, LIST)),
    (either(LIST, {**STRING, 'pattern': 'x'}), either(LIST, {**STRING, 'pattern': 'y'})),
    # "x" matched both options, so oneOf never accepted it.
    (either({'enum': ['x', 'y']}, {'enum': ['x', 'z']}, LIST, key='oneOf'), either({'enum': ['y', 'z']}, LIST)),
])
def test_alternatives_that_may_still_be_accepted_do_not_fail(old, new):
    report = check(tools(old), tools(new))
    assert report['counts']['breaking'] == 0 and report['passed']


ABC = {'a': STRING, 'b': STRING, 'c': STRING}


def one_of(*names):
    """The form the MCP specification suggests: fields beside alternatives that only require some."""
    return obj(ABC, anyOf=[{'required': [n]} for n in names])


def root(*options, **extra):
    return {'type': 'object', 'anyOf': list(options), **extra}


NEEDS_A, NEEDS_B = obj({'a': STRING}, ['a']), obj({'b': STRING}, ['b'])


@pytest.mark.parametrize('old, new, expected', [
    (one_of('a', 'b', 'c'), one_of('a', 'b'), ['the input no longer accepts an object with c']),
    (one_of('a', 'b'), obj(ABC, ['a']), ['the input no longer accepts an object with b']),
    (root(NEEDS_A, NEEDS_B), NEEDS_A, ['the input no longer accepts an object with b']),
    ({'anyOf': [NEEDS_A, NEEDS_B]}, {'anyOf': [NEEDS_A]}, ['the input no longer accepts an object with b']),
    (obj(ABC), one_of('a', 'b'), ['the input now needs one of: a; b']),
    (obj({'x': root(NEEDS_A, NEEDS_B)}), obj({'x': NEEDS_A}), ['argument "x" no longer accepts an object with b']),
    # A field that is in neither place is gone, whatever happens to the alternatives.
    (obj(ABC), root(obj({'a': STRING}), obj({'b': STRING})), ['argument "c" was removed']),
    # A closed object refuses fields that only its alternatives mention.
    (obj({'a': STRING, 'b': STRING}), obj({'a': STRING}, additionalProperties=False, anyOf=[
        obj({'b': STRING}), {'required': ['a']}]), ['argument "b" was removed']),
    # The remaining alternative accepts "b", but no longer says what it means.
    (root(NEEDS_A, obj({'a': STRING, 'b': STRING}, ['a'])), NEEDS_A, ['argument "b" was removed']),
])
def test_alternatives_for_the_whole_input(old, new, expected):
    findings = check(tools(old), tools(new))['findings']
    assert [f['message'] for f in findings if f['level'] == 'BREAKING'] == expected


@pytest.mark.parametrize('old, new', [
    (NEEDS_A, root(NEEDS_A, NEEDS_B)),
    (obj({'x': NEEDS_A}), obj({'x': root(NEEDS_A, NEEDS_B)})),
    (one_of('a', 'b'), one_of('a', 'b', 'c')),
    (obj(ABC, ['a']), one_of('a', 'b')),
])
def test_new_alternatives_do_not_invent_removed_arguments(old, new):
    report = check(tools(old), tools(new))
    assert report['passed'] and report['counts']['review'] == 1


def test_a_closed_object_is_not_merged_with_its_alternative():
    """"additionalProperties" does not see the fields of an alternative, so "b" is refused."""
    schema = obj({'a': STRING}, additionalProperties=False, anyOf=[obj({'b': STRING})])
    assert not check(tools(obj({'a': STRING, 'b': STRING})), tools(schema))['passed']


@pytest.mark.parametrize('old, new, expected', [
    # Since MCP 2026-07-28 a result can be any JSON value.
    ({}, LIST, []),
    ({'type': 'object'}, {}, ['the result changed type from object to any']),
    (LIST, {'type': 'array', 'items': {'type': 'integer'}},
     ['each item of the result changed type from string to integer']),
    (obj(), LIST, ['the result changed type from object to array']),
    ({'anyOf': [STRING, LIST]}, {'anyOf': [STRING, LIST, {'type': 'null'}]}, ['the result can now be null']),
    ({'enum': ['x']}, {'enum': ['x', 'y']}, ['the result can now be y']),
    (root(NEEDS_A), root(NEEDS_A, NEEDS_B), ['the result can now be an object with b']),
    # Older servers may leave out the type of an object that lists its fields.
    (obj({'a': STRING}), {'properties': {'a': STRING}}, []),
])
def test_results_of_any_type(old, new, expected):
    findings = check(tools(outputSchema=old), tools(outputSchema=new))['findings']
    assert [f['message'] for f in findings if f['level'] in ('BREAKING', 'REVIEW')] == expected


def test_removed_alternative_affects_its_users():
    declared = consumers({'name': 'uses-a', 'uses': {'t': ['a']}}, {'name': 'other', 'uses': {'t': ['b']}})
    assert affected(tools(either(STRING, LIST)), tools(obj({'a': STRING})), declared) == {'uses-a'}


def test_tools_added_removed_and_renamed():
    schema = obj({'a': STRING}, ['a'])
    report = check(tools(schema, 'old'), tools(schema, 'new'))
    assert [(f['level'], f['tool'], f['hint']) for f in report['findings']] == [
        ('BREAKING', 'old', 'possibly renamed to "new"'), ('SAFE', 'new', '')]


def test_renamed_argument_hint():
    report = check(tools(obj({'query': STRING}, ['query'])), tools(obj({'search': STRING}, ['search'])))
    assert 'possibly renamed to "search"' in [f['hint'] for f in report['findings']]


def test_descriptions_need_review():
    old = tools(obj({'a': {**STRING, 'description': 'x'}}), description='x')
    new = tools(obj({'a': {**STRING, 'description': 'y'}}), description='y')
    assert found(old, new) == [('REVIEW', 'ARGUMENT_DESCRIPTION_CHANGED', 'a'), ('REVIEW', 'DESCRIPTION_CHANGED', '')]
    assert check(old, new)['passed']
    assert not check(old, new, fail_on='review')['passed']


@pytest.mark.parametrize('old, new, level', [
    ({'readOnlyHint': True}, {}, 'SECURITY'),
    ({'destructiveHint': False}, None, 'SECURITY'),
    ({}, {'readOnlyHint': True}, 'SAFE'),
    ({'openWorldHint': False}, {'openWorldHint': True}, 'SECURITY'),
    ({'idempotentHint': True}, {}, 'REVIEW'),
])
def test_safety_hints(old, new, level):
    report = check(tools(annotations=old), tools(annotations=new))
    assert [f['level'] for f in report['findings']] == [level]
    assert report['passed'] is (level != 'SECURITY')


def test_hints_without_meaning_are_ignored():
    read = {'readOnlyHint': True}
    assert found(tools(annotations=read), tools(annotations={**read, 'destructiveHint': False})) == []


def consumers(*items):
    return {'consumers': list(items)}


def affected(old, new, declared):
    return {a['consumer'] for f in check(old, new, declared)['findings'] for a in f['affects']}


def test_only_consumers_using_the_argument_are_affected():
    old, new = tools(obj({'a': STRING, 'b': STRING})), tools(obj({'a': STRING}))
    declared = consumers({'name': 'uses-a', 'uses': {'t': ['a']}}, {'name': 'uses-b', 'uses': {'t': ['b']}},
                         {'name': 'uses-all', 'uses': {'t': '*'}}, {'name': 'other', 'uses': {'x': '*'}})
    assert affected(old, new, declared) == {'uses-b', 'uses-all'}


def test_new_required_argument_affects_callers_that_do_not_send_it():
    declared = consumers({'name': 'c', 'uses': {'t': ['a']}})
    assert affected(tools(obj({'a': STRING})), tools(obj({'a': STRING, 'z': STRING}, ['z'])), declared) == {'c'}


def test_nested_required_argument_affects_only_callers_sending_the_object():
    old = tools(obj({'a': STRING, 'f': obj({'x': STRING})}))
    new = tools(obj({'a': STRING, 'f': obj({'x': STRING, 'y': STRING}, ['y'])}))
    declared = consumers({'name': 'plain', 'uses': {'t': ['a']}}, {'name': 'filters', 'uses': {'t': ['f.x']}})
    assert affected(old, new, declared) == {'filters'}


def test_downstream_path_and_cycle():
    declared = consumers({'name': 'a', 'uses': {'t': '*'}, 'feeds': ['b']}, {'name': 'b', 'feeds': ['c']},
                         {'name': 'c', 'feeds': ['a']})
    report = check(tools(), {'tools': []}, declared)
    assert [a['path'] for a in report['findings'][0]['affects']] == [['a'], ['a', 'b'], ['a', 'b', 'c']]


def test_affected_only_gate_and_stale_declaration():
    old, new = tools(obj({'a': STRING, 'b': STRING})), tools(obj({'a': STRING}))
    declared = consumers({'name': 'c', 'uses': {'t': ['a'], 'gone': '*'}})
    report = check(old, new, declared, affected_only=True)
    assert report['passed'] and report['counts']['breaking'] == 1
    assert report['notes'] == ['c declares tool "gone", which is not in the baseline']
    assert not check(old, new, declared)['passed']
    with pytest.raises(CheckError):
        check(old, new, affected_only=True)


def test_vague_baseline_is_reported():
    report = check(tools({'type': 'object'}), tools(obj({'a': STRING}, ['a'])))
    assert 'does not describe the arguments' in report['notes'][0]


def test_accepted_list_shapes():
    listing = tools()
    for value in (listing, listing['tools'], {'jsonrpc': '2.0', 'id': 1, 'result': listing}):
        assert list(parse_tools(value)) == ['t']


@pytest.mark.parametrize('value', [
    None, {}, {'tools': {}}, {'tools': [1]}, {'tools': [{'name': 't'}]}, {**tools(), 'nextCursor': 'x'},
    {'tools': tools()['tools'] * 2}, tools(name=''), tools(name='a\nb'), tools(annotations=[1]),
    tools({'$ref': '#/nope'}), tools({'$ref': '#/type/0'}), tools({'type': 'nope'}),
    tools({'properties': []}), {'error': {'code': 1}},
])
def test_invalid_tool_lists_are_rejected(value):
    with pytest.raises(CheckError):
        check(value, tools(obj({'a': STRING})))


@pytest.mark.parametrize('value', [
    [], {}, {'consumers': [{}]}, consumers({'name': 'a', 'typo': 1}), consumers({'name': 'a', 'feeds': ['b']}),
    consumers({'name': 'a', 'uses': {'t': 'a'}}), consumers({'name': 'a'}, {'name': 'a'}),
])
def test_invalid_consumers_are_rejected(value):
    with pytest.raises(CheckError):
        check(tools(), tools(), value)


@pytest.mark.parametrize('previous, current, declared, expected', [
    ({}, tools(), None, 'baseline: expected an MCP tools/list'),
    (tools(), {'tools': [*tools()['tools'], {'name': 'send'}]}, None, 'current: tool "send": every tool needs'),
    (tools(), {'tools': [*tools()['tools'], 1]}, None, 'current: tool number 2: '),
    (tools({'$ref': '#nope'}), tools(), None, 'baseline: tool "t": inputSchema: $ref "#nope" cannot'),
    (tools(), tools({'type': 'nope'}), None, 'current: tool "t": inputSchema: the schema is not valid'),
    (tools(), tools(name='new', schema={'type': 'nope'}), None, 'current: tool "new": inputSchema: '),
    (tools(name='old', schema={'type': 'nope'}), tools(), None, 'baseline: tool "old": inputSchema: '),
    (tools(), tools(outputSchema={'type': 'nope'}), None, 'current: tool "t": outputSchema: '),
    (tools(outputSchema=obj()), tools(outputSchema={'type': 'nope'}), None, 'current: tool "t": outputSchema: '),
    (tools(), tools(), consumers({'name': 'a', 'typo': 1}), 'consumer number 1: '),
    (tools(), tools(), consumers({'name': 'a', 'uses': {'send': 'x'}}), 'consumer "a": tool "send" in "uses"'),
    (tools(), tools(), consumers({'name': 'a', 'feeds': ['b']}), 'consumer "a": "feeds" names "b"'),
])
def test_input_errors_name_the_list_and_tool(previous, current, declared, expected):
    with pytest.raises(CheckError) as error:
        check(previous, current, declared)
    assert str(error.value).startswith(expected)


def test_unreadable_files_are_explained(tmp_path, capsys):
    baseline, saved = str(EXAMPLES / 'baseline.json'), tmp_path / 'saved.json'
    assert main([baseline, str(saved)]) == 2
    assert 'saved.json does not exist' in capsys.readouterr().err
    saved.write_text('\n')
    assert main([baseline, str(saved)]) == 2
    assert 'saved.json is empty' in capsys.readouterr().err
    saved.write_text(json.dumps(tools({'$ref': '#\n::error::forged'})))
    assert main([baseline, str(saved)]) == 2
    assert '\n::error' not in capsys.readouterr().err


@pytest.mark.parametrize('encoding', ['utf-16', 'utf-8-sig'])  # Windows PowerShell 5, Notepad
def test_lists_saved_on_windows_are_read(tmp_path, encoding):
    saved = tmp_path / 'saved.json'
    saved.write_text((EXAMPLES / 'baseline.json').read_text(encoding='utf-8'), encoding=encoding)
    assert main([str(EXAMPLES / 'baseline.json'), str(saved)]) == 0


def test_reports_neutralise_third_party_text():
    name = 'x|<img src=x> @team [a](http://e)'
    report = check(tools(obj({'a': {'enum': ['ok', 'v\n::error::forged']}}), name),
                   tools(obj({'a': {'enum': ['ok']}}), name))
    assert '\n::error' not in render_text(report)
    markdown = render_markdown(report)
    assert '<img' not in markdown and '@team' not in markdown and '[a](' not in markdown
    assert '\n::error' not in markdown


def test_command_line(tmp_path, capsys):
    paths = [str(EXAMPLES / f'{n}.json') for n in ('baseline', 'current', 'consumers')]
    summary = tmp_path / 'summary.md'
    assert main([paths[0], paths[0]]) == 0
    assert main([paths[0], paths[1], '--consumers', paths[2], '--format', 'json', '--summary', str(summary)]) == 1
    report = json.loads(capsys.readouterr().out.split('\n', 1)[1])
    assert report['affected_consumers'] == ['support-agent', 'weekly-summary']
    assert 'support' in summary.read_text()
    assert main([paths[0], paths[1], '--fail-on', 'never']) == 0
    bad = tmp_path / 'bad.json'
    for content in ('{', '{"tools":[],"tools":[]}', '[NaN]', '[' * 100_000):
        bad.write_text(content)
        assert main([str(bad), paths[0]]) == 2
    assert main([str(tmp_path / 'missing.json'), paths[0]]) == 2


def test_results_do_not_depend_on_tool_order():
    old, new = (json.loads((EXAMPLES / f'{n}.json').read_text()) for n in ('baseline', 'current'))
    expected = check(old, new)
    old['tools'].reverse(), new['tools'].reverse()
    assert check(old, new) == expected


# --- A crash must never look like "blocking changes found" (exit code 1) -----------

@pytest.mark.parametrize('style, shown', [('text', r'\u691c\u7d22'), ('markdown', r'u691c'), ('json', r'\u691c')])
def test_names_the_output_cannot_show_do_not_fail_the_check(tmp_path, style, shown):
    old, new = tmp_path / 'old.json', tmp_path / 'new.json'
    old.write_text('{"tools": []}')
    new.write_text(json.dumps(tools(name='検索'), ensure_ascii=False), encoding='utf-8')
    # The encoding Windows uses in the Americas and Western Europe when output goes to a file or a pipe.
    result = subprocess.run([sys.executable, '-m', 'air.mcp_check', str(old), str(new), '--format', style],
                            env={**os.environ, 'PYTHONIOENCODING': 'cp1252'}, cwd=EXAMPLES.parents[1],
                            capture_output=True, timeout=60)
    assert result.returncode == 0, result.stderr.decode()
    assert shown in result.stdout.decode('cp1252')


@pytest.mark.parametrize('number', ['1e400', '-1e400', '9' * 5000], ids=['large', 'small', 'long'])
def test_a_number_too_large_to_read_is_explained(tmp_path, capsys, number):
    saved = tmp_path / 'saved.json'
    saved.write_text(json.dumps(tools(obj({'n': {'type': 'number', 'maximum': 7}}))).replace('7', number))
    assert main([str(saved), str(saved)]) == 2
    assert 'number that is too large' in capsys.readouterr().err


def test_half_an_emoji_does_not_stop_the_check(tmp_path, capsys):
    old, new = tmp_path / 'old.json', tmp_path / 'new.json'
    old.write_text(json.dumps(tools(obj({'a': {'enum': ['x', 'cut \ud83d']}}), description='cut \ud83d')))
    new.write_text(json.dumps(tools(obj({'a': {'enum': ['x']}}), description='cut \ud83d')))
    assert main([str(old), str(new)]) == 1
    output = capsys.readouterr().out
    assert '1 breaking, 0 security, 0 to review' in output
    assert 'argument "a" no longer allows cut ?' in output


def test_a_whole_emoji_is_left_alone(tmp_path, capsys):
    old, new = tmp_path / 'old.json', tmp_path / 'new.json'
    old.write_text(json.dumps(tools(obj({'a': {'enum': ['x', '😀']}}))))
    new.write_text(json.dumps(tools(obj({'a': {'enum': ['x']}}))))
    assert main([str(old), str(new)]) == 1
    assert 'no longer allows 😀' in capsys.readouterr().out


def test_a_bug_in_the_checker_is_not_reported_as_a_breaking_change(monkeypatch, capsys):
    def broken(*_, **__):
        raise RuntimeError('unexpected')
    monkeypatch.setattr('air.mcp_check.check', broken)
    assert main([str(EXAMPLES / 'baseline.json'), str(EXAMPLES / 'baseline.json')]) == 2
    captured = capsys.readouterr()
    assert 'there is no result' in captured.err and not captured.out
