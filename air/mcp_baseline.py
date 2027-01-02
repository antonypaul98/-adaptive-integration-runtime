"""Save a new tool list as the baseline, unless it would hide a breaking change.

Redirecting a server's output straight over the baseline loses the old list when
the server fails to start, and accepts breaking changes nobody has looked at.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Iterable

from air.mcp_check import (CheckError, _in, _print, _printable, check, load_json, parse_tools,
                           render_text, report_bug)
from air.mcp_history import _replace
from air.mcp_version import add_version_option


def merge(previous: dict[str, dict], current: dict[str, dict]) -> str | None:
    """The new file's text, or None when nothing changed.

    Tools keep their place in the file, so version control shows only real changes.
    """
    def text(tools, **options):
        return json.dumps({'tools': list(tools)}, ensure_ascii=False, **options)
    kept = [name for name in previous if name in current]
    tools = [current[name] for name in [*kept, *(name for name in current if name not in previous)]]
    # Compared as text because Python treats 1 and true as equal.
    if text(tools, sort_keys=True) == text(previous.values(), sort_keys=True):
        return None
    return text(tools, indent=2) + '\n'


def update(path: Path, current: Any, consumers: Any = None, *, accept: bool = False) -> tuple[str, int]:
    """Create or replace the baseline. Returns what to tell the user and the exit code."""
    with _in('current'):
        new = parse_tools(current)
    if not new:
        raise CheckError('the current list has no tools, so it was not saved; the server may have failed to start')
    exists = path.exists()
    previous = load_json(path) if exists else current
    # A first baseline is compared with itself, which finds schemas the check could not read later.
    report = check(previous, current, consumers, fail_on='never' if accept else 'breaking')
    text = merge(parse_tools(previous) if exists else {}, new)
    if text is None:
        return f'{_printable(str(path))}: already up to date. File not changed.\n', 0
    shown = render_text(report) if exists else ''
    if not report['passed']:
        return (f'{shown}\n{_printable(str(path))}: not changed, because of {report["blocking_count"]} blocking '
                'change(s). Update your agents, then run this again with --accept.\n'), 1
    _replace(path, text)
    return f'{shown}{_printable(str(path))}: saved {len(new)} tool(s).\n', 0


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='air-mcp-baseline',
        description='Create a baseline, or replace it with a new tool list after checking what changed.',
        epilog='Exit codes: 0 saved or already up to date, 1 not saved because of blocking changes, '
               '2 not saved (invalid input or a bug).')
    add_version_option(parser)
    parser.add_argument('baseline', type=Path, help='baseline file to create or update')
    parser.add_argument('current', type=Path, help='new tools/list JSON')
    parser.add_argument('--consumers', type=Path, help='JSON file declaring which agents use which tools')
    parser.add_argument('--accept', action='store_true',
                        help='save the new list even if it has breaking or security changes')
    args = parser.parse_args(argv)
    try:
        message, code = update(args.baseline, load_json(args.current),
                               load_json(args.consumers) if args.consumers else None, accept=args.accept)
    except CheckError as exc:
        sys.stderr.write(_printable(f'air-mcp-baseline: {exc}') + '\n')
        return 2
    except Exception:  # Python would exit with 1, which means "blocking changes found"
        return report_bug('air-mcp-baseline')
    _print(message)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
