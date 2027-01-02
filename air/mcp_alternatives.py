"""Decide which alternatives of an ``anyOf``/``oneOf`` schema are provably lost.

"Text or a list of text" becoming "text" breaks every caller that sends a list.
Comparing two sets of alternatives is undecidable in general, so these functions
only answer "yes" when some value is certainly refused. Anything else is left to
the caller, which asks a person to review it.
"""
from __future__ import annotations

from typing import Any, Callable

from air.change_intelligence import _json
from air.mcp_references import EXTERNAL

MAX_PAIRS = 10_000
MAX_ONE_OF = 500
KEYWORDS = {
    'string': {'minLength', 'maxLength', 'pattern', 'format', 'contentEncoding', 'contentMediaType'},
    'number': {'minimum', 'maximum', 'exclusiveMinimum', 'exclusiveMaximum', 'multipleOf'},
    'array': {'items', 'prefixItems', 'minItems', 'maxItems', 'uniqueItems', 'contains',
              'minContains', 'maxContains', 'unevaluatedItems'},
    'object': {'properties', 'required', 'additionalProperties', 'minProperties', 'maxProperties',
               'patternProperties', 'propertyNames', 'dependentSchemas', 'dependentRequired',
               'unevaluatedProperties'},
}
KEYWORDS['integer'] = KEYWORDS['number']
TYPED = frozenset().union(*KEYWORDS.values())
CHECKS = {'boolean': bool, 'string': str, 'array': list, 'object': dict, 'null': type(None)}


def _is(value: Any, kind: str) -> bool:
    if kind in ('integer', 'number'):
        return (isinstance(value, (int, float)) and not isinstance(value, bool)
                and (kind == 'number' or float(value).is_integer()))
    return isinstance(value, CHECKS[kind])


def combine(schema: dict, option: dict) -> dict | None:
    """One schema accepting what both accept; None if merging them could change the meaning."""
    for closed, other in ((schema, option), (option, schema)):
        # "additionalProperties" looks only at the fields listed right next to it.
        if closed.get('additionalProperties', True) is not True and any(
                key in other and _json(other[key]) != _json(closed.get(key))
                for key in ('properties', 'patternProperties')):
            return None
    result = {**schema, **option}
    for key in schema.keys() & option.keys():
        a, b = schema[key], option[key]
        if _json(a) == _json(b):
            continue
        if key == 'required':
            result[key] = sorted({*a, *b})
        elif key == 'properties' and not a.keys() & b.keys():
            result[key] = {**a, **b}
        else:
            return None
    return result


def forms(schema: Any) -> list[dict] | None:
    """Split a schema into alternatives of one type each; None if that is not possible."""
    if not isinstance(schema, dict) or EXTERNAL in schema:
        return None
    for key in ('anyOf', 'oneOf'):
        if key in schema:
            # "discriminator" comes from OpenAPI and only repeats what the alternatives say.
            rest = {k: v for k, v in schema.items() if k not in (key, 'discriminator')}
            result = []
            for option in schema[key]:
                combined = combine(rest, option) if isinstance(option, dict) else None
                split = forms(combined) if combined is not None else None
                if split is None:
                    return None
                # A value matching two "oneOf" options is invalid, so an overlap proves nothing.
                if key == 'oneOf' and (len(result) > MAX_ONE_OF or any(
                        _overlap(a, b) for a in result for b in split)):
                    return None
                result += split
            return _merge_fixed_values(result)
    if 'type' not in schema:
        return None
    result = []
    for kind in schema['type'] if isinstance(schema['type'], list) else [schema['type']]:
        form = {k: v for k, v in schema.items() if k not in TYPED or k in KEYWORDS.get(kind, ())}
        form['type'] = kind
        if 'enum' in form:
            form['enum'] = [v for v in form['enum'] if _is(v, kind)]
            if not form['enum']:
                continue
            if kind == 'null' or kind == 'boolean' and len({*form['enum']}) == 2:
                del form['enum']
        result.append(form)
    return _merge_fixed_values(result)


def _overlap(a: dict, b: dict) -> bool:
    """Whether two simple forms may share a value. Objects are told apart by their fields instead."""
    if a['type'] == 'object' or not _candidates(a, [b]):
        return False
    return not ('enum' in a and 'enum' in b) or bool(
        {_json(v) for v in a['enum']} & {_json(v) for v in b['enum']})


def _merge_fixed_values(items: list[dict]) -> list[dict]:
    """One list of fixed values per type, so splitting a list is not a change."""
    result, merged = [], {}
    for form in items:
        if form.keys() == {'type', 'enum'}:
            merged.setdefault(form['type'], {}).update((_json(v), v) for v in form['enum'])
        else:
            result.append(form)
    return result + [{'type': kind, 'enum': [values[k] for k in sorted(values)]}
                     for kind, values in sorted(merged.items())]


def _candidates(form: dict, accepted: list[dict]) -> list[dict]:
    numbers = {'integer', 'number'}
    return [c for c in accepted if c['type'] == form['type'] or {c['type'], form['type']} == numbers]


def refused(form: dict, accepted: list[dict], breaks: Callable[[dict, dict], bool]) -> bool:
    """True only if some value of ``form`` fits none of the ``accepted`` alternatives."""
    options = _candidates(form, accepted)
    if not options:
        return True
    if len(options) == 1:
        return breaks(form, options[0])
    kind = form['type']
    if 'enum' in form and form.keys() == {'type', 'enum'} or kind in ('string', 'integer', 'number'):
        if not all('enum' in o for o in options):
            return False
        allowed = {_json(v) for o in options for v in o['enum']}
        # Without fixed values of its own the form is open-ended, unless other rules limit it.
        return (not {_json(v) for v in form['enum']} <= allowed if 'enum' in form
                else form.keys() == {'type'})
    if kind == 'array' and form.keys() <= {'type', 'items', 'minItems', 'maxItems'}:
        return form.get('maxItems') != 0 and all(
            o.get('items') is not None and 'prefixItems' not in o for o in options) and _any_refused(
            form.get('items'), [o['items'] for o in options], breaks)
    if kind == 'object' and form.keys() <= {'type', 'properties', 'required', 'additionalProperties'}:
        # Consider the smallest object of this form: only its required fields.
        required = form.get('required', [])
        options = [o for o in options if set(o.get('required', [])) <= set(required)]
        if not options:
            return True
        for name in required:
            rules = []
            for option in options:
                if name in option.get('properties', {}):
                    rules.append(option['properties'][name])
                elif option.get('additionalProperties') is not False or 'patternProperties' in option:
                    rules.append(True)
            if _any_refused(form.get('properties', {}).get(name), rules, breaks):
                return True
    return False


def _any_refused(schema: Any, accepted: list[Any], breaks: Callable[[dict, dict], bool]) -> bool:
    sent, rules = forms(schema), [forms(s) for s in accepted]
    if not sent or any(r is None for r in rules):
        return False
    return bool(lost_forms(sent, [f for r in rules for f in r], breaks))


def lost_forms(sent: list[dict], accepted: list[dict], breaks: Callable[[dict, dict], bool]) -> list[dict]:
    if len(sent) * len(accepted) > MAX_PAIRS:
        return []
    known = {_json(f) for f in accepted}
    unmatched = {_json(f): f for f in sent if _json(f) not in known}
    return [f for f in unmatched.values() if refused(f, accepted, breaks)]


def changed_match(form: dict, sent: list[dict], accepted: list[dict]) -> dict | None:
    """The one alternative that ``form`` was edited into, if that is unambiguous."""
    options = _candidates(form, accepted)
    if len(options) == 1 and _json(options[0]) not in {_json(f) for f in sent}:
        return options[0]
    return None


def describe(form: dict) -> str:
    if 'enum' in form:
        return ' or '.join(v if isinstance(v, str) else _json(v) for v in form['enum'])
    if form['type'] == 'array':
        inner = form.get('items')
        kind = inner.get('type') if isinstance(inner, dict) else None
        return f'a list of {kind}' if isinstance(kind, str) else 'a list'
    if form['type'] == 'object':
        properties, required = form.get('properties', {}), form.get('required', [])
        for name in required:
            rule = properties.get(name)
            if isinstance(rule, dict) and len(rule.get('enum', ())) == 1:
                return f'an object with {name} = {_json(rule["enum"][0])}'
        names = sorted(required or properties)
        return 'an object' + (f' with {", ".join(names[:4])}' if names else '')
    return form['type']


def needs(form: dict, accepted: list[dict]) -> list[str] | None:
    """What objects must now include, if ``form`` required nothing and every alternative does."""
    options = [o.get('required') for o in _candidates(form, accepted)]
    if form['type'] != 'object' or form.get('required') or len(options) < 2 or not all(options):
        return None
    return sorted({' and '.join(sorted(names)) for names in options})
