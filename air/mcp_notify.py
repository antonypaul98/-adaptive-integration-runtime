"""Share an ``air-mcp`` report as a pull request comment and a Slack message.

This is the only part of the MCP check that uses the network. It contacts the
GitHub API and a Slack webhook, and only when their settings are present.
Secrets come from environment variables and are never printed.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
import http.client
import json
import os
from pathlib import Path
import sys
from typing import Any, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from air.mcp_check import CheckError, _affects_text, _printable, _summary, load_json, render_markdown
from air.mcp_version import add_version_option

SLACK_HOSTS = ('hooks.slack.com', 'hooks.slack-gov.com')
MAX_COMMENT_FINDINGS = 50
MAX_COMMENT_CHARACTERS = 60_000
MAX_SLACK_FINDINGS = 10
MAX_COMMENT_PAGES = 20
MAX_RESPONSE_BYTES = 8_000_000


class NotifyError(Exception):
    """A delivery problem. Messages never include a token, webhook or response."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None  # a redirect could carry a credential to another host


def _send(method: str, url: str, body: Any = None, headers: dict | None = None) -> bytes:
    request = Request(url, method=method, data=None if body is None else json.dumps(body).encode(),
                      headers={'Content-Type': 'application/json', 'User-Agent': 'air-mcp', **(headers or {})})
    try:
        with build_opener(_NoRedirect).open(request, timeout=15) as response:
            return response.read(MAX_RESPONSE_BYTES)
    except HTTPError as exc:
        raise NotifyError(f'HTTP {exc.code}') from None
    except (URLError, OSError, ValueError, http.client.HTTPException):
        raise NotifyError('could not connect') from None


def _shorten(report: dict, limit: int) -> dict:
    hidden = len(report['findings']) - limit
    if hidden <= 0:
        return report
    return {**report, 'findings': report['findings'][:limit],
            'notes': [*report['notes'], f'{hidden} more results are in the workflow run summary']}


def comment_body(report: dict, marker: str) -> str:
    limit = MAX_COMMENT_FINDINGS
    while True:
        body = f'{marker}\n{render_markdown(_shorten(report, limit))}'
        if len(body) <= MAX_COMMENT_CHARACTERS:
            return body
        if limit == 0:
            return f'{marker}\n## MCP tool check {"passed" if report["passed"] else "failed"}\n\n{_summary(report)}.\n'
        limit //= 2


def post_comment(report: dict, *, api: str, repository: str, number: int, token: str, key: str) -> str:
    """Keep one comment per checked baseline, so new commits update it in place."""
    marker = f'<!-- air-mcp {sha256(key.encode()).hexdigest()[:16]} -->'
    headers = {'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json'}
    base = f'{api}/repos/{repository}/issues'
    existing = None
    for page in range(1, MAX_COMMENT_PAGES + 1):
        try:
            comments = json.loads(_send('GET', f'{base}/{number}/comments?per_page=100&page={page}', headers=headers))
            # Anyone can type the marker, so only a bot's comment is ever replaced.
            existing = next((c['id'] for c in comments if c['user']['type'] == 'Bot'
                             and (c['body'] or '').startswith(marker)), None)
        except (ValueError, KeyError, TypeError):
            raise NotifyError('unexpected response') from None
        if existing is not None or len(comments) < 100:
            break
    if existing is None and not report['findings']:
        return 'no comment needed'
    body = {'body': comment_body(report, marker)}
    if existing is None:
        _send('POST', f'{base}/{number}/comments', body, headers)
        return 'comment added'
    _send('PATCH', f'{base}/comments/{int(existing)}', body, headers)
    return 'comment updated'


def slack_message(report: dict, source: str, link: str) -> dict:
    def clean(text):  # Slack reads <...> as links and mentions
        return _printable(text).replace('&', '&amp;').replace('<', '&lt;').replace('>', '&gt;')
    lines = [clean(f'MCP tool check failed for {source}: {_summary(report)}')]
    shown = [f for f in report['findings'] if f['level'] != 'SAFE']
    for finding in shown[:MAX_SLACK_FINDINGS]:
        affects = f' - affects {_affects_text(finding)}' if finding['affects'] else ''
        text = f'{finding["level"]} {finding["tool"]}: {finding["message"]}{affects}'
        lines.append('• ' + clean(text if len(text) <= 300 else text[:297] + '...'))
    if len(shown) > MAX_SLACK_FINDINGS:
        lines.append(f'...and {len(shown) - MAX_SLACK_FINDINGS} more')
    if link:
        lines.append(f'<{link}|See the full report>')
    return {'text': '\n'.join(lines), 'unfurl_links': False}


def post_slack(report: dict, webhook: str, source: str, link: str) -> str:
    if report['passed']:
        return 'no message needed'
    try:
        parts = urlsplit(webhook)
        valid = parts.scheme == 'https' and parts.netloc in SLACK_HOSTS
    except ValueError:
        valid = False
    if not valid:
        raise NotifyError('the webhook must start with https://hooks.slack.com/')
    _send('POST', webhook, slack_message(report, source, link))
    return 'message sent'


def _pull_request(path: str | None) -> int | None:
    if not path:
        return None
    try:
        event = json.loads(Path(path).read_text(encoding='utf-8'))
        number = event['pull_request']['number']
    except (OSError, ValueError, KeyError, TypeError):
        return None
    return number if type(number) is int else None


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog='air-mcp-notify', description='Share an air-mcp JSON report from GitHub Actions.')
    add_version_option(parser)
    parser.add_argument('report', type=Path)
    parser.add_argument('--key', required=True, help='identifies this check, such as the baseline path')
    args = parser.parse_args(argv)
    env = os.environ
    try:
        report = load_json(args.report)
    except CheckError as exc:
        sys.stderr.write(f'air-mcp: {exc}\n')
        return 2
    repository, run = env.get('GITHUB_REPOSITORY', ''), env.get('GITHUB_RUN_ID', '')
    link = f'{env.get("GITHUB_SERVER_URL", "https://github.com")}/{repository}/actions/runs/{run}' if run else ''
    jobs = []
    token, number = env.get('AIR_GITHUB_TOKEN', ''), _pull_request(env.get('GITHUB_EVENT_PATH'))
    if token and number is not None:
        jobs.append(('Pull request comment', lambda: post_comment(
            report, api=env.get('GITHUB_API_URL', 'https://api.github.com'), repository=repository,
            number=number, token=token, key=args.key)))
    webhook = env.get('AIR_SLACK_WEBHOOK', '').strip()
    if webhook:
        jobs.append(('Slack', lambda: post_slack(report, webhook, repository or args.key, link)))
    for name, job in jobs:
        try:
            print(f'{name}: {job()}')
        except NotifyError as exc:
            # Delivery trouble must not change the verdict, but must be visible.
            print(f'::warning title=AIR MCP check::{name} was not delivered ({exc})')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
