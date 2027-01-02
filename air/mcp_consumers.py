"""Write a starter consumers file for ``air-mcp`` from a saved tool list.

A tool list says what a server offers, not what an agent uses, so the result
names everything the agent could send. Entries already in the file are kept.
"""
from __future__ import annotations

import argparse
from difflib import get_close_matches
import json
from pathlib import Path
import sys
from typing import Any, Iterable

from air.mcp_check import (CheckError, _in, _name, _prepare, _print, _printable, load_json,
                           parse_consumers, parse_tools)
from air.mcp_history import _replace
from air.mcp_version import add_version_option

# With any other rule beside them, the listed arguments may not be all of them.
PLAIN = {'type', 'properties', 'required', 'additionalProperties', 'minProperties', 'maxProperties'}


def arguments(name: str, tool: dict) -> Any:
    """Every argument the tool declares, or "*" when they cannot all be named."""
    schema = _prepare('baseline', name, tool)
    names = list(schema.get('properties', {}))
    if (not names or not all(names) or not schema.keys() <= PLAIN
            or isinstance(schema.get('additionalProperties'), dict)):
        return '*'
    return sorted(names)


def add_consumer(consumers: Any, baseline: Any, name: str, chosen: Iterable[str] = ()) -> tuple[dict, list[str]]:
    """Return the updated consumers file and the tools added to ``name``."""
    with _in('baseline'):
        tools = parse_tools(baseline)
    if not tools:
        raise CheckError('the baseline has no tools')
    chosen = list(dict.fromkeys(chosen))
    for tool in chosen:
        if tool not in tools:
            close = get_close_matches(tool, tools, 1)
            raise CheckError(f'tool "{tool}" is not in the baseline'
                             + (f'; did you mean "{close[0]}"?' if close else ''))
    parse_consumers(consumers)
    items = list(consumers['consumers'])
    position = next((i for i, item in enumerate(items) if item['name'] == name), None)
    if position is None:
        items.append({'name': _name(name, 'consumer name')})
        position = len(items) - 1
    elif not chosen:
        # Adding everything again would bring back the tools someone removed by hand.
        raise CheckError(f'"{name}" is already in the consumers file; use --tool to say which tools to add')
    uses = dict(items[position].get('uses', {}))
    added = [tool for tool in chosen or tools if tool not in uses]
    uses.update((tool, arguments(tool, tools[tool])) for tool in added)
    items[position] = {**items[position], 'uses': uses}
    result = {'consumers': items}
    parse_consumers(result)
    return result, added


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='air-mcp-consumers',
        description='Add an agent to a consumers file, listing the tools and arguments in a saved tool list.')
    add_version_option(parser)
    parser.add_argument('baseline', type=Path, help='saved tools/list JSON')
    parser.add_argument('consumers', type=Path, help='consumers file to create or update')
    parser.add_argument('--name', required=True, help='the agent or workflow to add')
    parser.add_argument('--tool', action='append', default=[],
                        help='a tool it uses; repeat for more (default: every tool)')
    args = parser.parse_args(argv)
    try:
        existing = load_json(args.consumers) if args.consumers.exists() else {'consumers': []}
        result, added = add_consumer(existing, load_json(args.baseline), args.name, args.tool)
        if added:
            _replace(args.consumers, json.dumps(result, indent=2, ensure_ascii=False) + '\n')
    except CheckError as exc:
        sys.stderr.write(_printable(f'air-mcp-consumers: {exc}') + '\n')
        return 2
    if added:
        message = (f'{args.consumers}: added {len(added)} tool(s) to "{args.name}". '
                   'Now delete the tools and arguments it does not use.')
    else:
        message = f'{args.consumers}: nothing to add, "{args.name}" already lists the tool(s). File not changed.'
    _print(_printable(message) + '\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
