from datetime import datetime, timedelta, timezone
import json
from pathlib import Path

import pytest

from air import mcp_history
from air.mcp_check import CheckError, check
from air.mcp_check import main as check_main
from air.mcp_history import add_report, main, read_history, render_page

EXAMPLES = Path(__file__).parents[1] / 'examples' / 'mcp-check'
BASELINE, CURRENT, CONSUMERS = (
    json.loads((EXAMPLES / f'{n}.json').read_text()) for n in ('baseline', 'current', 'consumers'))
FAILED, PASSED = check(BASELINE, CURRENT, CONSUMERS), check(BASELINE, BASELINE, CONSUMERS)
NOW = datetime(2027, 1, 1, 12, tzinfo=timezone.utc)


def page(path):
    return render_page(read_history(path), title='Checks', generated_at=NOW)


def test_latest_result_decides_the_status(tmp_path):
    path = tmp_path / 'h.jsonl'
    add_report(path, FAILED, 'Tickets', checked_at=NOW)
    html = page(path)
    assert '1 server needs attention' in html and 'Agents at risk' in html
    assert 'support-agent' in html and 'search_<wbr>tickets' in html
    add_report(path, PASSED, 'Tickets', checked_at=NOW + timedelta(days=1))
    html = page(path)
    assert 'No server is failing' in html and 'Agents at risk' not in html
    assert 'Past checks (1)' in html


def test_same_second_uses_the_last_record_and_failing_servers_come_first(tmp_path):
    path = tmp_path / 'h.jsonl'
    add_report(path, PASSED, 'A', checked_at=NOW)
    add_report(path, PASSED, 'Z', checked_at=NOW)
    add_report(path, FAILED, 'Z', checked_at=NOW)
    html = page(path)
    assert '1 server needs attention' in html
    assert html.index('<h3>Z') < html.index('<h3>A')


def test_a_check_told_never_to_fail_is_not_shown_as_clean(tmp_path):
    path = tmp_path / 'h.jsonl'
    add_report(path, check(BASELINE, CURRENT, fail_on='never'), 'A', checked_at=NOW)
    html = page(path)
    assert 'Passed with breaking changes' in html
    assert 'Declare which agents' in html


def test_history_is_trimmed_per_server(tmp_path, monkeypatch):
    monkeypatch.setattr(mcp_history, 'KEEP_PER_SERVER', 2)
    path = tmp_path / 'h.jsonl'
    add_report(path, PASSED, 'quiet', checked_at=NOW)
    for day in range(4):
        add_report(path, PASSED, 'busy', checked_at=NOW + timedelta(days=day))
    assert [(r['server'], r['checked_at'][:10]) for r in read_history(path)] == [
        ('quiet', '2027-01-01'), ('busy', '2027-01-03'), ('busy', '2027-01-04')]


def test_third_party_text_cannot_become_markup(tmp_path):
    path = tmp_path / 'h.jsonl'
    bad = '<script>alert(1)</script>"'
    report = check({'tools': [{'name': bad, 'inputSchema': {}}]}, {'tools': []},
                   {'consumers': [{'name': bad, 'uses': {bad: '*'}}]})
    add_report(path, report, bad, checked_at=NOW, link='javascript:alert(1)')
    html = render_page(read_history(path), title=bad, generated_at=NOW)
    assert '<script' not in html and 'javascript:' not in html
    assert "default-src 'none'" in html


def test_run_link(tmp_path):
    path = tmp_path / 'h.jsonl'
    add_report(path, PASSED, 'A', checked_at=NOW, link='https://github.com/o/r/actions/runs/1')
    assert 'href="https://github.com/o/r/actions/runs/1"' in page(path)


@pytest.mark.parametrize('change', [
    {'history_version': 'x'}, {'server': 1}, {'checked_at': 'soon'}, {'checked_at': '2027-01-01T00:00:00'},
    {'report': {}}, {'report': {**FAILED, 'counts': {}}}, {'report': {**FAILED, 'findings': [{'level': 'X'}]}}])
def test_damaged_history_is_rejected_and_kept(tmp_path, change):
    path = tmp_path / 'h.jsonl'
    add_report(path, FAILED, 'A', checked_at=NOW)
    path.write_text(json.dumps({**json.loads(path.read_text()), **change}) + '\n')
    before = path.read_text()
    with pytest.raises(CheckError, match='line 1'):
        add_report(path, PASSED, 'A', checked_at=NOW)
    assert path.read_text() == before


def test_commands(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv('GITHUB_RUN_ID', raising=False)
    report, history, output = tmp_path / 'r.json', tmp_path / 'new' / 'h.jsonl', tmp_path / 'd.html'
    assert check_main([str(EXAMPLES / 'baseline.json'), str(EXAMPLES / 'current.json'), '--report', str(report)]) == 1
    assert main(['page', str(history), str(output)]) == 2
    assert main(['add', str(history), str(report), '--server', 'Tickets']) == 0
    assert main(['page', str(history), str(output), '--title', 'Ours']) == 0
    assert '<h1>Ours</h1>' in output.read_text()
    report.write_text('{}')
    assert main(['add', str(history), str(report), '--server', 'Tickets']) == 2
    assert 'Traceback' not in capsys.readouterr().err


def test_empty_history_page():
    assert 'No checks yet' in render_page([], title='T', generated_at=NOW)
