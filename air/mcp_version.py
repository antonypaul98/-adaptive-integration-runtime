"""Say which copy of ``air-mcp`` is installed.

Installing from GitHub gives the same version number until a release, so the
commit that pip recorded is shown too. Without it a stale copy looks current.
"""
from __future__ import annotations

import argparse
from importlib import metadata
import json

PACKAGE = 'adaptive-integration-runtime'


def installed_version() -> str:
    try:
        package = metadata.distribution(PACKAGE)
        version = package.version
    except metadata.PackageNotFoundError:
        return 'unknown version (not installed)'
    try:
        commit = json.loads(package.read_text('direct_url.json') or '{}')['vcs_info']['commit_id']
        return f'{version} (commit {commit[:12]})'
    except (ValueError, KeyError, TypeError):  # installed from a folder or a package file
        return version


class _ShowVersion(argparse.Action):
    """Look the version up only when asked, so that it can never stop a check."""

    def __call__(self, parser, *_):
        print(f'{parser.prog} {installed_version()}')
        parser.exit()


def add_version_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument('--version', action=_ShowVersion, nargs=0, default=argparse.SUPPRESS,
                        help='show the installed version and exit')
