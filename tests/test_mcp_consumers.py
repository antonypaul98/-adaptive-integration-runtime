import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from air.mcp_check import check
from air.mcp_consumers import add_consumer, main

EXAMPLES = Path(__file__).parents[1] / 'examples' / 'mcp-check'
BASELINE = EXAMPLES / 'baseline.json'
STRING = {'type': 'string'}


def listing(schema):
    return {'tools': [{'name': 't', 'inputSchema': schema}]}


def uses(schema):
    return add_consumer({'consumers': []}, listing(schema), 'bot')[0]['consumers'][0]['uses']['t']


def test_starter_file_lists_every_tool_and_works_in_a_check(tmp_path, capsys):
    path = tmp_path / 'mcp-consumers.json'
    assert main([str(BASELINE), str(path), '--name', 'bot']) == 0
    assert 'added 3 tool(s) to "bot"' in capsys.readouterr().out
    written = json.loads(path.read_text())
    assert written == {'consumers': [{'name': 'bot', 'uses': {
        'search_tickets': ['limit', 'query'], 'create_ticket': ['priority', 'title'], 'export_report': '*'}}]}
    report = check(json.loads(BASELINE.read_text()), json.loads((EXAMPLES / 'current.json').read_text()), written)
    assert report['affected_consumers'] == ['bot']
    assert all(f['affects'] for f in report['findings'] if f['level'] == 'BREAKING')


def test_existing_entries_and_edits_are_kept(tmp_path):
    path = tmp_path / 'c.json'
    before = {'consumers': [{'name': 'bot', 'uses': {'search_tickets': ['query']}, 'feeds': ['résumé']},
                            {'name': 'résumé'}]}
    path.write_text(json.dumps(before), encoding='utf-8')
    assert main([str(BASELINE), str(path), '--name', 'bot', '--tool', 'search_tickets',
                 '--tool', 'create_ticket']) == 0
    bot, other = json.loads(path.read_text(encoding='utf-8'))['consumers']
    assert bot == {'name': 'bot', 'feeds': ['résumé'],
                   'uses': {'search_tickets': ['query'], 'create_ticket': ['priority', 'title']}}
    assert other == {'name': 'résumé'}


def test_nothing_to_add_leaves_the_file_alone(tmp_path, capsys):
    path = tmp_path / 'c.json'
    text = '{"consumers": [{"name": "bot", "uses": {"export_report": "*"}}]}'
    path.write_text(text)
    assert main([str(BASELINE), str(path), '--name', 'bot', '--tool', 'export_report']) == 0
    assert path.read_text() == text
    assert 'File not changed' in capsys.readouterr().out


@pytest.mark.parametrize('content, options, problem', [
    ('{"consumers": [{"name": "bot", "uses": {}}]}', ['--name', 'bot'], 'use --tool to say which'),
    ('{"consumers": []}', ['--name', 'bot', '--tool', 'search_ticket'], 'did you mean "search_tickets"?'),
    ('{"consumers": []}', ['--name', ''], 'invalid consumer name'),
    ('{"agents": []}', ['--name', 'bot'], 'one "consumers" array'),
    ('{"consumers": [\n{"name": "a"},\n]}', ['--name', 'bot'], 'is not valid JSON: check around line '),
])
def test_problems_are_explained_and_change_nothing(tmp_path, capsys, content, options, problem):
    path = tmp_path / 'c.json'
    path.write_text(content)
    assert main([str(BASELINE), str(path), *options]) == 2
    assert problem in capsys.readouterr().err
    assert path.read_text() == content


@pytest.mark.parametrize('schema, expected', [
    ({'type': 'object', 'properties': {'b': STRING, 'a': STRING}, 'additionalProperties': False}, ['a', 'b']),
    ({'$ref': '#/$defs/I', '$defs': {'I': {'type': 'object', 'properties': {'a': STRING}}}}, ['a']),
    ({'type': 'object'}, '*'),
    ({'type': 'object', 'properties': {'': STRING}}, '*'),
    ({'type': 'object', 'properties': {'a': STRING}, 'additionalProperties': STRING}, '*'),
    ({'type': 'object', 'properties': {'a': STRING}, 'patternProperties': {'^x': STRING}}, '*'),
    ({'$ref': 'https://example.com/input.json'}, '*'),
    ({'type': 'object', 'properties': {'a': STRING}, 'anyOf': [
        {'properties': {'b': STRING}, 'required': ['b']}, {'required': ['a']}]}, '*'),
])
def test_arguments_are_named_only_when_all_are_known(schema, expected):
    assert uses(schema) == expected


def test_a_name_the_output_cannot_show_is_escaped(tmp_path):
    result = subprocess.run([sys.executable, '-m', 'air.mcp_consumers', str(BASELINE),
                             str(tmp_path / 'consumers.json'), '--name', '検索'],
                            env={**os.environ, 'PYTHONIOENCODING': 'cp1252'}, capture_output=True, timeout=60,
                            cwd=Path(__file__).parents[1])
    assert result.returncode == 0, result.stderr.decode()
    assert json.loads((tmp_path / 'consumers.json').read_text(encoding='utf-8'))['consumers'][0]['name'] == '検索'
