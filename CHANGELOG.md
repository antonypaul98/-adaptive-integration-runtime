# Changelog

What changed in `air-mcp`, for the people who use it.

## 0.1.0 (not released yet)

Until the first release, install from GitHub and use `air-mcp --version` to see
which commit you have.

- `air-mcp` compares two saved MCP tool lists, rates each change as breaking,
  security, review or safe, and names the agents and workflows affected.
- It judges arguments and results, including nested objects, lists, values with
  free-form names, limits, "no duplicates", "multiple of", alternatives (`anyOf`, `oneOf`) and shared definitions
  (`$ref`). What it cannot judge with certainty is marked for review.
- It judges lists with their own rule for each position, such as `[x, y]` coordinates,
  one position at a time.
- It judges new and dropped rules for objects in which callers choose the names, such
  as environment variables, including the way TypeBox writes them.
- An argument that accepts a new type of value is safe, even when that type comes
  with its own limits.
- A GitHub Action runs the check, and can comment on the pull request and alert Slack.
- `air-mcp-history` keeps past results in a local file and builds a dashboard page.
- `air-mcp-consumers` starts the file that says which agent uses which tool.
- `air-mcp-baseline` replaces a saved baseline safely: it keeps the old one when the
  new list is invalid, or has breaking changes you have not accepted.
- `--version` on every command shows the installed version and commit.
- Exit code 1 always means blocking changes. Invalid input or a crash is 2.
- Installing it brings in no other packages.
