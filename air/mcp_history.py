"""Keep a history of ``air-mcp`` reports and turn it into one dashboard page.

History is a local JSON Lines file. The page is a single HTML file with no
scripts and no external requests, so it can be opened, emailed or hosted as is.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from datetime import datetime, timezone
from html import escape
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any, Iterable
from urllib.parse import urlsplit

from air.mcp_check import (LEVELS, REPORT_VERSION, CheckError, _constant, _name, _pairs,
                           _printable, _summary, load_json)
from air.mcp_version import add_version_option

HISTORY_VERSION = 'air-mcp-history-v1'
MAX_HISTORY_BYTES = 200_000_000
KEEP_PER_SERVER = 200
SHOW_PAST_CHECKS = 30
SHOW_FINDINGS = 200


def _valid(record: Any) -> bool:
    """Check everything the page relies on, since history files can be edited."""
    def texts(value, *keys):
        return isinstance(value, dict) and all(isinstance(value.get(k), str) for k in keys)
    if not texts(record, 'server', 'checked_at', 'link') or record.get('history_version') != HISTORY_VERSION:
        return False
    try:
        if datetime.fromisoformat(record['checked_at']).utcoffset() is None:
            return False
    except ValueError:
        return False
    report = record.get('report')
    return (isinstance(report, dict) and isinstance(report.get('passed'), bool)
            and isinstance(report.get('counts'), dict)
            and all(type(report['counts'].get(level.lower())) is int for level in LEVELS)
            and isinstance(report.get('consumers_checked'), bool)
            and isinstance(report.get('notes'), list) and all(isinstance(n, str) for n in report['notes'])
            and isinstance(report.get('findings'), list)
            and all(texts(f, 'level', 'tool', 'message', 'hint') and f['level'] in LEVELS
                    and isinstance(f.get('affects'), list)
                    and all(texts(a, 'consumer') and isinstance(a.get('direct'), bool)
                            and isinstance(a.get('path'), list) and all(isinstance(p, str) for p in a['path'])
                            for a in f['affects'])
                    for f in report['findings']))


def read_history(path: Path) -> list[dict[str, Any]]:
    try:
        if path.stat().st_size > MAX_HISTORY_BYTES:
            raise CheckError('the history file is too large')
        lines = path.read_text(encoding='utf-8').split('\n')
    except FileNotFoundError:
        return []
    except (OSError, UnicodeDecodeError):
        raise CheckError('cannot read the history file') from None
    records = []
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            record = json.loads(line, object_pairs_hook=_pairs, parse_constant=_constant)
        except (ValueError, RecursionError):
            record = None
        if not _valid(record):
            raise CheckError(f'line {number} of the history file is not a valid record')
        records.append(record)
    return records


def _replace(path: Path, text: str) -> None:
    """Write the whole file or leave the old one untouched."""
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as output:
            temporary = output.name
            output.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except OSError:
        if temporary:
            Path(temporary).unlink(missing_ok=True)
        raise CheckError(f'cannot write {path}') from None


def add_report(path: Path, report: Any, server: str, *, checked_at: datetime, link: str = '') -> None:
    if not isinstance(report, dict) or report.get('report_version') != REPORT_VERSION:
        raise CheckError('expected a JSON report from air-mcp')
    # Safe changes are kept as a count: they need no action and would dominate the file.
    kept = [f for f in report.get('findings') or [] if not isinstance(f, dict) or f.get('level') != 'SAFE']
    record = {'history_version': HISTORY_VERSION, 'server': _name(server, 'server name'),
              'checked_at': checked_at.astimezone(timezone.utc).isoformat(timespec='seconds'),
              'link': link, 'report': {**report, 'findings': kept}}
    if not _valid(record):
        raise CheckError('the report is incomplete')
    remaining, kept_records = defaultdict(lambda: KEEP_PER_SERVER), []
    for item in reversed([*read_history(path), record]):
        if remaining[item['server']] > 0:
            remaining[item['server']] -= 1
            kept_records.append(item)
    _replace(path, ''.join(json.dumps(r, sort_keys=True) + '\n' for r in reversed(kept_records)))


# --- Page ------------------------------------------------------------------------

STYLE = '''
:root{color-scheme:light dark;--bg:#f6f7f5;--card:#fff;--ink:#1c2321;--soft:#5a6663;--line:#dde2df;
--bad:#b3261e;--badbg:#fbeae8;--warn:#8a5300;--warnbg:#fbf0dd;--good:#1d6b45;--goodbg:#e5f3eb}
@media(prefers-color-scheme:dark){:root{--bg:#141917;--card:#1d2422;--ink:#e8edeb;--soft:#a3b0ac;--line:#33403c;
--bad:#ffb4ab;--badbg:#4a1f1b;--warn:#f4c27a;--warnbg:#433014;--good:#8ed8ae;--goodbg:#173a28}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:1040px;margin:0 auto;padding:32px 20px 64px}h1{font-size:28px;line-height:1.2;margin:0 0 4px}
h2{font-size:20px;margin:40px 0 12px}h3{font-size:18px;margin:0;overflow-wrap:anywhere}p{margin:4px 0}
.soft{color:var(--soft)}.small{font-size:14px}.card{background:var(--card);border:1px solid var(--line);
border-radius:10px;padding:20px;margin:0 0 16px}.top{display:flex;gap:12px;align-items:center;flex-wrap:wrap}
.tag{display:inline-block;border-radius:5px;padding:2px 8px;font-size:13px;font-weight:600;white-space:nowrap}
.bad{color:var(--bad);background:var(--badbg)}.warn{color:var(--warn);background:var(--warnbg)}
.good{color:var(--good);background:var(--goodbg)}.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;margin-top:12px;font-size:15px}
th{text-align:left;font-size:13px;color:var(--soft);font-weight:600}
th,td{border-bottom:1px solid var(--line);padding:8px 12px 8px 0;vertical-align:top;overflow-wrap:break-word}
.card>table:first-child{margin-top:0}tr:last-child td{border-bottom:0}td:first-child{white-space:nowrap}summary{cursor:pointer;margin-top:12px}
a{color:inherit}code{font:14px ui-monospace,monospace}
@media(max-width:640px){thead{display:none}tr{display:block;border-bottom:1px solid var(--line);padding:10px 0}
tr:last-child{border-bottom:0}td{display:block;border:0;padding:2px 0}td[data-label]:before{content:attr(data-label)": ";color:var(--soft)}}
'''
TONES = {'BREAKING': 'bad', 'SECURITY': 'bad', 'REVIEW': 'warn', 'SAFE': 'good'}
WORDS = {'BREAKING': 'Breaking', 'SECURITY': 'Security', 'REVIEW': 'Review', 'SAFE': 'Safe'}


def _text(value: str) -> str:
    return escape(_printable(value))


def _tool(name: str) -> str:
    """Let long names wrap at underscores instead of mid-word."""
    return f'<code>{_text(name).replace("_", "_<wbr>")}</code>'


def _when(record: dict) -> datetime:
    return datetime.fromisoformat(record['checked_at']).astimezone(timezone.utc)


def _time(value: datetime) -> str:
    return f'<time datetime="{value.isoformat()}">{value.day} {value:%b %Y, %H:%M} UTC</time>'


def _status(report: dict) -> str:
    counts = report['counts']
    if not report['passed']:
        return '<span class="tag bad">Failed</span>'
    # A check can pass because it was told not to fail; do not paint that green.
    if counts['breaking'] or counts['security']:
        return '<span class="tag bad">Passed with breaking changes</span>'
    if counts['review']:
        return '<span class="tag warn">Passed, needs review</span>'
    return '<span class="tag good">Passed</span>'


def _link(record: dict) -> str:
    try:
        parts = urlsplit(record['link'])
        safe = parts.scheme == 'https' and bool(parts.netloc)
    except ValueError:
        safe = False
    return f' · <a href="{escape(record["link"])}">Full run</a>' if safe else ''


def _rows(report: dict) -> str:
    affects_known = report['consumers_checked']
    head = '<th>Level</th><th>Tool</th><th>What changed</th>' + ('<th>Affects</th>' if affects_known else '')
    rows = []
    for finding in report['findings'][:SHOW_FINDINGS]:
        hint = f' <span class="soft">({_text(finding["hint"])})</span>' if finding['hint'] else ''
        row = (f'<td><span class="tag {TONES[finding["level"]]}">{WORDS[finding["level"]]}</span></td>'
               f'<td>{_tool(finding["tool"])}</td><td>{_text(finding["message"])}{hint}</td>')
        if affects_known:
            people = ', '.join(_text(a['consumer']) + ('' if a['direct'] else ' <span class="soft">(indirectly)</span>')
                               for a in finding['affects'])
            row += f'<td data-label="Affects">{people or "none declared"}</td>'
        rows.append(f'<tr>{row}</tr>')
    hidden = len(report['findings']) - SHOW_FINDINGS
    more = f'<p class="soft small">{hidden} more changes are in the full report.</p>' if hidden > 0 else ''
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{"".join(rows)}</tbody></table></div>{more}'


def _server_card(name: str, records: list[dict]) -> str:
    latest, past = records[0], records[1:]
    report = latest['report']
    parts = [f'<section class="card"><div class="top"><h3>{_text(name)}</h3>{_status(report)}</div>',
             f'<p class="soft small">Checked {_time(_when(latest))}{_link(latest)}</p>',
             f'<p>{_text(_summary(report))}</p>']
    parts += [f'<p class="soft small">{_text(note)}</p>' for note in report['notes']]
    if report['findings']:
        parts.append(f'<details{"" if report["passed"] else " open"}><summary>Changes to look at</summary>'
                     f'{_rows(report)}</details>')
    if past:
        rows = ''.join(f'<tr><td>{_time(_when(r))}</td><td>{_status(r["report"])}</td>'
                       f'<td>{_text(_summary(r["report"]))}{_link(r)}</td></tr>' for r in past[:SHOW_PAST_CHECKS])
        label = f'latest {SHOW_PAST_CHECKS} of {len(past)}' if len(past) > SHOW_PAST_CHECKS else str(len(past))
        parts.append(f'<details><summary>Past checks ({label})</summary><div class="scroll"><table><thead><tr>'
                     f'<th>When</th><th>Result</th><th>Changes</th></tr></thead><tbody>{rows}</tbody></table></div></details>')
    return ''.join(parts) + '</section>'


def _count(number: int, one: str, many: str) -> str:
    return f'{number} {one if number == 1 else many}'


def render_page(records: list[dict], *, title: str, generated_at: datetime) -> str:
    groups = defaultdict(list)
    for record in records:
        groups[record['server']].append(record)
    for group in groups.values():
        group.reverse()  # the file is oldest first; reversing also settles equal times
        group.sort(key=_when, reverse=True)
    latest = {name: group[0]['report'] for name, group in groups.items()}
    order = sorted(groups, key=lambda n: (latest[n]['passed'], n))
    failing = sum(not report['passed'] for report in latest.values())

    risk = defaultdict(lambda: defaultdict(set))
    for server in order:
        for finding in latest[server]['findings']:
            if finding['level'] in ('BREAKING', 'SECURITY'):
                for item in finding['affects']:
                    risk[item['consumer']][server].add(finding['tool'])
    if not records:
        body = '<div class="card"><p>No checks yet. Results appear here after the first check.</p></div>'
    else:
        headline = (f'{_count(failing, "server needs", "servers need")} attention' if failing
                    else 'No server is failing its latest check')
        body = (f'<p><strong>{headline}</strong> out of {_count(len(groups), "server", "servers")} checked.</p>' if failing
                else f'<p><strong>{headline}.</strong> {_count(len(groups), "server", "servers")} checked.</p>')
        if risk:
            rows = ''.join(
                f'<tr><td><strong>{_text(agent)}</strong></td><td>' + '<br>'.join(
                    f'{_text(server)}: ' + ', '.join(_tool(t) for t in sorted(tools))
                    for server, tools in servers.items()) + '</td></tr>'
                for agent, servers in sorted(risk.items()))
            body += ('<h2>Agents at risk</h2><div class="card scroll"><table><thead><tr><th>Agent or workflow</th>'
                     f'<th>Changed tools it relies on</th></tr></thead><tbody>{rows}</tbody></table></div>')
        elif not any(report['consumers_checked'] for report in latest.values()):
            body += ('<p class="soft">Declare which agents use which tools to see who is affected.</p>')
        body += '<h2>Servers</h2>' + ''.join(_server_card(n, groups[n]) for n in order)
    return ('<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{_text(title)}</title><style>{STYLE}</style></head><body><main><h1>{_text(title)}</h1>'
            f'{body}<p class="soft small">Page made {_time(generated_at.astimezone(timezone.utc))} by air-mcp. '
            'It shows what servers declare, not how they behave.</p></main></body></html>\n')


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='air-mcp-history', description='Keep air-mcp results and build a dashboard.')
    add_version_option(parser)
    commands = parser.add_subparsers(dest='command', required=True)
    add = commands.add_parser('add', help='add one JSON report to the history file')
    add.add_argument('history', type=Path)
    add.add_argument('report', type=Path, help='file written by air-mcp --report')
    add.add_argument('--server', required=True, help='name shown on the dashboard')
    page = commands.add_parser('page', help='build the dashboard from the history file')
    page.add_argument('history', type=Path)
    page.add_argument('output', type=Path)
    page.add_argument('--title', default='MCP tool checks')
    args = parser.parse_args(argv)
    now, env = datetime.now(timezone.utc), os.environ
    try:
        if args.command == 'add':
            run = env.get('GITHUB_RUN_ID', '')
            link = f'{env.get("GITHUB_SERVER_URL", "https://github.com")}/{env.get("GITHUB_REPOSITORY", "")}/actions/runs/{run}'
            add_report(args.history, load_json(args.report), args.server, checked_at=now, link=link if run else '')
        else:
            if not args.history.exists():
                raise CheckError('the history file does not exist')
            _replace(args.output, render_page(read_history(args.history), title=args.title, generated_at=now))
    except CheckError as exc:
        sys.stderr.write(f'air-mcp-history: {exc}\n')
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
