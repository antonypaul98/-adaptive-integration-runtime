import json
from pathlib import Path

import pytest

from air import mcp_baseline
from air.mcp_baseline import main

EXAMPLES = Path(__file__).parents[1] / 'examples' / 'mcp-check'


def tool(name, **properties):
    return {'name': name, 'inputSchema': {'type': 'object', 'properties': properties}}


@pytest.fixture
def files(tmp_path):
    """Write the two lists (None leaves the file out) and return their paths."""
    def write(baseline, current):
        paths = []
        for name, content in (('baseline', baseline), ('current', current)):
            path = tmp_path / f'{name}.json'
            if content is not None:
                path.write_text(content if isinstance(content, str) else json.dumps(content), encoding='utf-8')
            paths.append(path)
        return paths
    return write


def run(paths, *options):
    return main([*map(str, paths), *options])


def names(path):
    return [t['name'] for t in json.loads(path.read_text(encoding='utf-8'))['tools']]


def test_first_baseline_is_created_from_any_accepted_form(files, capsys):
    paths = files(None, {'jsonrpc': '2.0', 'id': 1, 'result': {'tools': [tool('検索')]}})
    assert run(paths) == 0
    assert json.loads(paths[0].read_text(encoding='utf-8')) == {'tools': [tool('検索')]}
    assert 'saved 1 tool(s)' in capsys.readouterr().out


def test_safe_changes_are_saved_and_tools_keep_their_place(files, capsys):
    paths = files({'tools': [tool('b'), tool('a')]}, {'tools': [tool('c'), tool('a', x={'type': 'string'}), tool('b')]})
    assert run(paths) == 0
    assert names(paths[0]) == ['b', 'a', 'c']
    assert json.loads(paths[0].read_text())['tools'][1] == tool('a', x={'type': 'string'})
    out = capsys.readouterr().out
    assert 'check passed' in out and 'saved 3 tool(s)' in out


def test_blocking_changes_need_accept(files, capsys):
    old, new = ((EXAMPLES / f'{name}.json').read_text() for name in ('baseline', 'current'))
    paths = files(old, new)
    consumers = ['--consumers', str(EXAMPLES / 'consumers.json')]
    assert run(paths, *consumers) == 1
    assert paths[0].read_text() == old
    out = capsys.readouterr().out
    assert 'affects support-agent' in out and 'not changed, because of 5 blocking change(s)' in out
    assert run(paths, *consumers, '--accept') == 0
    assert '5 breaking' in capsys.readouterr().out
    assert sorted(names(paths[0])) == sorted(t['name'] for t in json.loads(new)['tools'])
    assert run(paths) == 0
    assert 'already up to date' in capsys.readouterr().out


def test_a_security_change_needs_accept(files):
    paths = files({'tools': [{**tool('a'), 'annotations': {'readOnlyHint': True}}]},
                  {'tools': [{**tool('a'), 'annotations': {'readOnlyHint': False}}]})
    before = paths[0].read_text()
    assert run(paths) == 1
    assert paths[0].read_text() == before


def test_the_same_tools_leave_the_file_alone(files):
    text = json.dumps({'tools': [tool('b'), tool('a')]}, separators=(',', ':'))
    paths = files(text, {'tools': [tool('a'), tool('b')]})
    assert run(paths) == 0
    assert paths[0].read_text() == text


def test_a_change_python_treats_as_equal_is_saved(files):
    paths = files({'tools': [tool('a', x={'default': 1})]}, {'tools': [tool('a', x={'default': True})]})
    assert run(paths) == 0
    assert json.loads(paths[0].read_text())['tools'][0]['inputSchema']['properties']['x']['default'] is True


@pytest.mark.parametrize('current, problem', [
    ('', 'is empty; the command that saved it may have failed'),
    ('npm error', 'is not valid JSON'),
    ({'tools': []}, 'the server may have failed to start'),
    ({'tools': [tool('a')], 'nextCursor': 'x'}, 'current: the tool list is only one page'),
    (None, 'does not exist'),
])
@pytest.mark.parametrize('baseline', [{'tools': [tool('a')]}, None], ids=['existing', 'first'])
def test_an_unusable_list_never_reaches_the_baseline(files, capsys, baseline, current, problem):
    paths = files(baseline, current)
    before = paths[0].read_text() if baseline else None
    assert run(paths, '--accept') == 2
    assert problem in capsys.readouterr().err
    assert (paths[0].read_text() if paths[0].exists() else None) == before


def test_a_damaged_baseline_is_not_silently_replaced(files, capsys):
    paths = files('{"tools": [', {'tools': [tool('a')]})
    assert run(paths, '--accept') == 2
    assert 'baseline.json is not valid JSON' in capsys.readouterr().err
    assert paths[0].read_text() == '{"tools": ['


def test_a_crash_does_not_look_like_blocking_changes(files, capsys, monkeypatch):
    def broken(*args, **options):
        raise RuntimeError('boom')
    monkeypatch.setattr(mcp_baseline, 'check', broken)
    assert run(files(None, {'tools': [tool('a')]})) == 2
    assert 'air-mcp-baseline: stopped by a bug' in capsys.readouterr().err
