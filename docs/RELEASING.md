# Making the first release

Nothing has been released: there is no tag, GitHub release or PyPI package. The
repository owner decides when to do this.

1. Decide on the repository name first. The name is part of every install command
   and of the Action's address, so it is easiest to change before a release.
2. Set the version in `pyproject.toml`, and give the top entry in `CHANGELOG.md`
   the same number and a date. A test fails if the numbers differ.
3. Wait until every check has passed on that exact commit on `main`.
4. Build it and try it in a new environment:

   ```sh
   python -m pip install build
   python -m build
   python -m venv try-it
   try-it/bin/python -m pip install dist/*.whl
   try-it/bin/air-mcp --version
   ```

5. Tag that commit `v0.1.0`, and also `v0`. People use `@v0` in the Action to get
   fixes, so move `v0` to each new 0.x release. Never move a full version tag.
6. Change `@main` to `@v0` in `docs/MCP_CHECK.md`, and the text beside it that says
   there is no release.

## Licences

- This project is Apache-2.0, and the licence file is included in the package.
- `air-mcp` needs no other package to run. `setuptools` (MIT) is used to build it.
- The optional database part (`[postgres]`) installs `psycopg`, which is
  LGPL-3.0-only. It is installed from PyPI, not copied into this project.
