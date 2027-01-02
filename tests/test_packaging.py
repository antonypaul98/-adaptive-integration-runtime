"""Installing the MCP tool check must stay small and must keep working."""
from importlib import import_module, metadata
from pathlib import Path
import re
import subprocess
import sys
import tomllib

import pytest

from air.mcp_version import PACKAGE, installed_version

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / 'examples' / 'mcp-check'
# None in sys.modules makes every later import of that name fail, as if it were not installed.
WITHOUT_DRIVER = 'import sys; sys.modules["psycopg"] = None; '


def run(code, *args):
    return subprocess.run([sys.executable, '-c', WITHOUT_DRIVER + code, *args],
                          cwd=ROOT, capture_output=True, text=True, timeout=60)


def test_plain_install_needs_no_other_package():
    project = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']
    assert project['dependencies'] == []
    # setuptools is removing the older {text = ...} form, which would stop installs.
    assert project['license'] == 'Apache-2.0'
    assert project['license-files'] == ['LICENSE']


def test_check_runs_without_a_database_driver():
    result = run('from air.mcp_check import main; sys.exit(main(sys.argv[1:]))',
                 str(EXAMPLES / 'baseline.json'), str(EXAMPLES / 'current.json'))
    assert result.returncode == 1, result.stderr
    assert 'MCP tool check FAILED: 5 breaking' in result.stdout


@pytest.mark.parametrize('module', ['mcp_history', 'mcp_notify', 'mcp_consumers', 'mcp_baseline'])
def test_other_commands_start_without_a_database_driver(module):
    result = run(f'from air.{module} import main; main(["--help"])')
    assert result.returncode == 0, result.stderr


def test_database_use_without_the_driver_says_what_to_install():
    result = run('from air.postgres import PostgresConfig; PostgresConfig(dsn="host=localhost")')
    assert result.returncode != 0
    assert 'install adaptive-integration-runtime[postgres]' in result.stderr


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """Pretend pip installed the package, leaving the given record of where it came from."""
    def install(record):
        folder = tmp_path / 'x.dist-info'
        folder.mkdir()
        (folder / 'METADATA').write_text(f'Metadata-Version: 2.4\nName: {PACKAGE}\nVersion: 1.2.3\n')
        if record is not None:
            (folder / 'direct_url.json').write_text(record)
        monkeypatch.setattr(metadata, 'distribution', lambda name: metadata.PathDistribution(folder))
    return install


@pytest.mark.parametrize('command', ['mcp_check', 'mcp_history', 'mcp_notify', 'mcp_consumers', 'mcp_baseline'])
def test_every_command_shows_the_installed_commit(installed, capsys, command):
    # Before a release the number never changes, so only the commit tells an old copy from a new one.
    installed('{"url": "https://example.com/air", "vcs_info": {"vcs": "git", "commit_id": "%s"}}' % ('ab12' * 10))
    with pytest.raises(SystemExit) as stopped:
        import_module(f'air.{command}').main(['--version'])
    assert stopped.value.code == 0
    name = {'mcp_check': 'air-mcp'}.get(command, 'air-' + command.replace('_', '-'))
    assert capsys.readouterr().out == f'{name} 1.2.3 (commit ab12ab12ab12)\n'


@pytest.mark.parametrize('record', [None, '{"url": "file:///air", "dir_info": {}}', '[]', 'not json'])
def test_version_without_a_recorded_commit(installed, record):
    installed(record)
    assert installed_version() == '1.2.3'


def test_version_when_run_from_a_folder_without_installing(monkeypatch):
    def missing(name):
        raise metadata.PackageNotFoundError(name)
    monkeypatch.setattr(metadata, 'distribution', missing)
    assert installed_version() == 'unknown version (not installed)'


def test_changelog_starts_with_the_current_version():
    project = tomllib.loads((ROOT / 'pyproject.toml').read_text())['project']
    newest = re.search(r'^## (\S+)', (ROOT / 'CHANGELOG.md').read_text(), re.M)
    assert newest[1] == project['version']
