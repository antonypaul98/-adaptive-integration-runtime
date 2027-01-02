"""Installing the MCP tool check must stay small and must keep working."""
from pathlib import Path
import subprocess
import sys
import tomllib

import pytest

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


@pytest.mark.parametrize('module', ['mcp_history', 'mcp_notify', 'mcp_consumers'])
def test_other_commands_start_without_a_database_driver(module):
    result = run(f'from air.{module} import main; main(["--help"])')
    assert result.returncode == 0, result.stderr


def test_database_use_without_the_driver_says_what_to_install():
    result = run('from air.postgres import PostgresConfig; PostgresConfig(dsn="host=localhost")')
    assert result.returncode != 0
    assert 'install adaptive-integration-runtime[postgres]' in result.stderr
