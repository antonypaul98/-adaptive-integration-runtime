from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import threading

import pytest

from air import mcp_notify
from air.mcp_check import check
from air.mcp_notify import NotifyError, comment_body, main, post_comment, post_slack, slack_message

EXAMPLES = Path(__file__).parents[1] / 'examples' / 'mcp-check'
BASELINE, CURRENT, CONSUMERS = (
    json.loads((EXAMPLES / f'{n}.json').read_text()) for n in ('baseline', 'current', 'consumers'))
FAILED, PASSED = check(BASELINE, CURRENT, CONSUMERS), check(BASELINE, BASELINE)


@contextmanager
def server(comments=(), status=200):
    """A small stand-in for GitHub's comment API."""
    store, calls = list(comments), []

    class Handler(BaseHTTPRequestHandler):
        def reply(self, value):
            self.send_response(status)
            if status == 302:
                self.send_header('Location', '/elsewhere')
            self.end_headers()
            self.wfile.write(json.dumps(value).encode())

        def handle_any(self):
            body = self.rfile.read(int(self.headers.get('Content-Length') or 0))
            calls.append((self.command, self.path, self.headers.get('Authorization')))
            if self.command == 'GET':
                page = int(self.path.rpartition('=')[2])
                return self.reply(store[(page - 1) * 100:page * 100])
            text = json.loads(body)['body']
            if self.command == 'POST':
                store.append({'id': 900 + len(store), 'user': {'type': 'Bot'}, 'body': text})
            else:
                next(c for c in store if c['id'] == int(self.path.rpartition('/')[2]))['body'] = text
            self.reply({})

        do_GET = do_POST = do_PATCH = handle_any

        def log_message(self, *_):
            pass

    http = HTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=http.serve_forever, daemon=True).start()
    try:
        yield f'http://127.0.0.1:{http.server_port}', store, calls
    finally:
        http.shutdown()
        http.server_close()


@pytest.fixture(autouse=True)
def direct(monkeypatch):
    for name in ('http_proxy', 'HTTP_PROXY', 'all_proxy', 'ALL_PROXY'):
        monkeypatch.delenv(name, raising=False)
    for name in ('AIR_GITHUB_TOKEN', 'AIR_SLACK_WEBHOOK', 'GITHUB_EVENT_PATH', 'GITHUB_RUN_ID'):
        monkeypatch.delenv(name, raising=False)


def comment(report, api, key='baseline.json'):
    return post_comment(report, api=api, repository='o/r', number=7, token='secret', key=key)


def test_comment_is_added_then_updated_in_place():
    with server() as (api, store, calls):
        assert comment(FAILED, api) == 'comment added'
        assert 'search\\_tickets' in store[0]['body']
        assert comment(PASSED, api) == 'comment updated'
        assert len(store) == 1 and 'check passed' in store[0]['body']
        assert {c[2] for c in calls} == {'Bearer secret'}


def test_each_baseline_has_its_own_comment():
    with server() as (api, store, _):
        comment(FAILED, api, 'a.json'), comment(FAILED, api, 'b.json')
        assert len(store) == 2


def test_clean_first_result_stays_quiet():
    with server() as (api, store, _):
        assert comment(PASSED, api) == 'no comment needed'
        assert store == []


def test_a_persons_comment_is_never_replaced():
    with server() as (api, store, _):
        comment(FAILED, api)
        store[0]['user']['type'] = 'User'
        original = store[0]['body'] = store[0]['body'] + 'mine'
        assert comment(PASSED, api) == 'no comment needed'
        assert comment(FAILED, api) == 'comment added'
        assert store[0]['body'] == original


def test_existing_comment_is_found_on_a_later_page():
    others = [{'id': n, 'user': {'type': 'User'}, 'body': None} for n in range(1, 151)]
    with server(others) as (api, store, _):
        comment(FAILED, api)
        assert comment(FAILED, api) == 'comment updated'
        assert len(store) == 151


@pytest.mark.parametrize('status', [302, 403, 500])
def test_delivery_failure_is_reported_without_secrets(status):
    with server(status=status) as (api, _, calls):
        with pytest.raises(NotifyError) as error:
            comment(FAILED, api)
        assert str(error.value) == f'HTTP {status}'
        assert len(calls) == 1  # redirects are not followed


def test_long_reports_fit_in_a_comment():
    old = {'tools': [{'name': f'{"*" * 200}{n}', 'inputSchema': {}} for n in range(1000)]}
    body = comment_body(check(old, {'tools': []}), '<!-- m -->')
    assert len(body) <= mcp_notify.MAX_COMMENT_CHARACTERS
    assert 'more results' in body


def test_slack_message_lists_problems_and_blocks_mentions():
    name = '<!channel> & <http://e|x>'
    text = slack_message(check({'tools': [{'name': name, 'inputSchema': {}}]}, {'tools': []}), 'o/r', 'https://l')['text']
    assert '<!channel>' not in text and '<http://e' not in text
    assert text.endswith('<https://l|See the full report>')
    assert 'affects support-agent' in slack_message(FAILED, 'o/r', '')['text']


@pytest.mark.parametrize('url', [
    'http://hooks.slack.com/services/x', 'https://example.com/x', 'https://hooks.slack.com.example.com/x',
    'https://hooks.slack.com@example.com/x', 'https://[bad', 'text'])
def test_only_slack_receives_slack_messages(url, monkeypatch):
    monkeypatch.setattr(mcp_notify, '_send', lambda *a, **k: pytest.fail('must not send'))
    with pytest.raises(NotifyError) as error:
        post_slack(FAILED, url, 'o/r', '')
    assert url not in str(error.value)


def test_slack_is_sent_only_on_failure(monkeypatch):
    sent = []
    monkeypatch.setattr(mcp_notify, '_send', lambda *a, **k: sent.append(a))
    hook = 'https://hooks.slack.com/services/x'
    assert post_slack(PASSED, hook, 'o/r', '') == 'no message needed' and not sent
    assert post_slack(FAILED, hook, 'o/r', '') == 'message sent'
    assert sent[0][:2] == ('POST', hook)


def test_command_runs_in_an_action(tmp_path, monkeypatch, capsys):
    report, event = tmp_path / 'report.json', tmp_path / 'event.json'
    report.write_text(json.dumps(FAILED))
    event.write_text('{"pull_request": {"number": 7}}')
    assert main([str(report), '--key', 'k']) == 0
    assert capsys.readouterr().out == ''
    with server() as (api, store, _):
        for name, value in {'GITHUB_API_URL': api, 'GITHUB_REPOSITORY': 'o/r', 'AIR_GITHUB_TOKEN': 'secret',
                            'GITHUB_EVENT_PATH': str(event), 'AIR_SLACK_WEBHOOK': 'https://example.com/private'}.items():
            monkeypatch.setenv(name, value)
        assert main([str(report), '--key', 'k']) == 0
        assert len(store) == 1
    output = capsys.readouterr().out
    assert 'Pull request comment: comment added' in output and '::warning' in output
    assert 'secret' not in output and 'private' not in output
    event.write_text('{}')
    monkeypatch.delenv('AIR_SLACK_WEBHOOK')
    assert main([str(report), '--key', 'k']) == 0
    assert main([str(tmp_path / 'missing'), '--key', 'k']) == 2
