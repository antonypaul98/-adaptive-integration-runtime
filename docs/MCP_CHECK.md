# MCP tool check

`air-mcp` compares two saved lists of an MCP server's tools, flags the changes
that break agents, and names the agents and workflows that are affected.

## Use it on your computer

You need Python 3.11 or newer and Git. There is nothing to clone:

```sh
python3 -m venv air-mcp-env
. air-mcp-env/bin/activate
python -m pip install git+https://github.com/antonypaul98/-adaptive-integration-runtime
```

On Windows, activate with `air-mcp-env\Scripts\activate`. If you use pipx,
`pipx install` with the same `git+https` address works too.

To update later, add `--force-reinstall`. Without it pip keeps the copy you have,
even with `--upgrade`, because the version number only changes with a release:

```sh
python -m pip install --force-reinstall git+https://github.com/antonypaul98/-adaptive-integration-runtime
```

With pipx, use `pipx install --force` and the same address. `air-mcp --version`
shows the commit you have; the [changelog](../CHANGELOG.md) says what changed.

Try it on the example files:

```sh
curl -fsS --remote-name-all "https://raw.githubusercontent.com/antonypaul98/-adaptive-integration-runtime/main/examples/mcp-check/{baseline,current,consumers}.json"
air-mcp baseline.json current.json --consumers consumers.json
```

This example fails on purpose: it reports 5 breaking changes and who they affect.

## Save a server's tools

Use the official MCP Inspector, which needs a current Node.js 22 or 24. In an
empty folder:

```sh
npm install --no-save @modelcontextprotocol/inspector@2.21.0 @playwright/mcp@0.0.88
npx mcp-inspector --cli npx playwright-mcp --method tools/list > mcp-baseline.json
```

Install both first, as shown: starting a server through `npx -y` can time out while
it downloads. The second command starts the server, so only run it for servers you trust.

For a server with a web address, install only the Inspector and give it the address:

```sh
npx mcp-inspector --cli https://example.com/mcp --transport http --method tools/list > mcp-baseline.json
```

Copy `mcp-baseline.json` to the top folder of your repository and commit it: it
is the contract your agents were built against. Later, save the list again as
`current.json` and compare the two:

```sh
air-mcp mcp-baseline.json current.json
```

When you have dealt with the changes, make the new list your baseline:

```sh
air-mcp-baseline mcp-baseline.json current.json
```

It shows what changed and saves the new list. If a change is BREAKING or SECURITY
it keeps the old baseline until you run it again with `--accept`. It also
keeps the old one if the new list is empty or invalid, for example because the
server failed to start. Add `--consumers mcp-consumers.json` to see who is affected.

## Use it as a GitHub Action

Commit `mcp-baseline.json` first, then add this as `.github/workflows/mcp-tools.yml`:

```yaml
name: MCP tools
on:
  pull_request:
  schedule:
    - cron: '17 6 * * *'
permissions:
  contents: read
jobs:
  check:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-node@v4
        with:
          node-version: 24
      - name: Save the server's current tools
        run: |
          cd "$(mktemp -d)"
          npm install --no-save @modelcontextprotocol/inspector@2.21.0 @playwright/mcp@latest
          npx mcp-inspector --cli npx playwright-mcp --method tools/list > "$RUNNER_TEMP/current.json"
      - uses: antonypaul98/-adaptive-integration-runtime@main
        with:
          baseline: mcp-baseline.json
          current: ${{ runner.temp }}/current.json
```

To name the agents affected, [say who uses what](#say-who-uses-what-optional) and
add `consumers: mcp-consumers.json` under `with`.

`main` is the newest version, and no numbered release exists yet. Replace `main`
with a full commit SHA to stop the checker itself from changing. The
results appear on the workflow run's summary page. The action runs on Linux and
macOS runners.

## Get told about problems (optional)

**Pull request comment.** Add the permission and the option. The comment is
updated in place on each new commit.

```yaml
permissions:
  contents: read
  pull-requests: write
```

```yaml
          comment: true
```

GitHub gives pull requests from forks a read-only token, so those show a warning
instead of a comment. The workflow run summary still has the results.

**Slack.** Create an [incoming webhook](https://api.slack.com/messaging/webhooks),
save it as a repository secret named `SLACK_WEBHOOK`, and add:

```yaml
          slack-webhook: ${{ secrets.SLACK_WEBHOOK }}
```

A message is sent each time the check fails, so a scheduled check repeats it
until you fix the agent and save a new baseline. A delivery problem shows a
warning and never changes the check's result.

## Dashboard (optional)

The dashboard is one HTML file showing the agents at risk, each server's latest
result and its past checks. It loads nothing from the internet.

```sh
air-mcp mcp-baseline.json current.json --consumers mcp-consumers.json --report report.json
air-mcp-history add history.jsonl report.json --server "Playwright"
air-mcp-history page history.jsonl dashboard.html
```

In the GitHub Action, keep the history between runs and save the page. Leave out
`consumers`, here and above, if you have no consumers file.

```yaml
      - uses: actions/cache/restore@v4
        with:
          path: air-history.jsonl
          key: air-history-${{ github.run_id }}
          restore-keys: air-history-
      - uses: antonypaul98/-adaptive-integration-runtime@main
        with:
          baseline: mcp-baseline.json
          current: ${{ runner.temp }}/current.json
          consumers: mcp-consumers.json
          server-name: Playwright
          history: air-history.jsonl
          dashboard: dashboard.html
      - uses: actions/cache/save@v4
        if: always() && github.event_name == 'schedule'
        with:
          path: air-history.jsonl
          key: air-history-${{ github.run_id }}
      - uses: actions/upload-artifact@v4
        if: always()
        with:
          name: mcp-dashboard
          path: dashboard.html
```

Download `mcp-dashboard` from the workflow run to open it. GitHub deletes a cache
nobody has used for seven days, so copy the history file elsewhere if you must
keep it. Anyone who can read the repository can see these results.

To check several servers, use the same history file with a different
`server-name` for each. The newest 200 checks per server are kept.

## Say who uses what (optional)

Start the file from your baseline, naming the agent and the tools it uses:

```sh
air-mcp-consumers mcp-baseline.json mcp-consumers.json --name support-agent --tool search_tickets
```

Repeat `--tool` for more tools, or leave it out to list them all. Run it again
for each agent; what is already in the file stays. It lists every argument a tool
has, because it cannot know which ones your agent sends. Delete those it does not
send, or you will be told about changes that do not affect it.

You can also write `mcp-consumers.json` yourself, next to the baseline:

```json
{
  "consumers": [
    {"name": "support-agent", "uses": {"search_tickets": ["query"]}, "feeds": ["weekly-summary"]},
    {"name": "weekly-summary"}
  ]
}
```

- `uses` lists the arguments a consumer sends, such as `filters.tags`. Use `"*"`
  for all of them.
  A result shown as `env.*` means any value inside `env`, when callers choose the
  names in it, as with environment variables or headers. `point[1]` means the
  second item of a list with its own rule for each position, and `tags[]` any item.
- `feeds` lists consumers that depend on this one's output.
- `affected-only: true` fails the build only when a declared consumer is hit.
  Leave it off if the file might be incomplete.

## What the levels mean

| Level | Examples | Fails by default |
|---|---|---|
| BREAKING | tool or argument removed, new required argument, narrower type or limit, one accepted form dropped (text or a list becomes only text), result field removed | Yes |
| SECURITY | the server now says a read-only tool can change or destroy data | Yes |
| REVIEW | description, default or pattern changed; a schema too complex to judge | With `fail-on: review` |
| SAFE | new tool, new optional argument, wider type or limit | No |

"Breaking" is judged against callers relying on the saved baseline. An agent that
re-reads the tool list before every call may adapt to some of these changes.

A rule counts only for values that were possible before: when text becomes "text
or a number of at least 1", nobody was sending a number, so that is SAFE.

When an argument accepts several forms, a dropped form is BREAKING only if some
value is certainly refused. Anything less clear stays REVIEW. The same goes for
the input as a whole, such as "needs an ID or an email". Such a change counts for
every consumer of the tool, including those that send the form that still works.

A result can be any kind of value, as MCP allows since version 2026-07-28. If a
server stops saying what kind of value a result is, that is BREAKING.

When callers choose the names inside an object, as with environment variables, a
new rule for its values is BREAKING, and so is no longer accepting such names. If
the baseline lists some of its fields, or this concerns the tool's input as a whole,
that is REVIEW, because only callers sending unlisted fields are affected.

Some certain breaks still show as REVIEW: a changed rule for names that match a pattern.

Different spellings of the same rule are not reported, so upgrading the library
that writes a server's schemas causes fewer false alarms. Zod 4 also adds the
standard JavaScript limit (2^53 - 1) to whole numbers; that is REVIEW, because
it only matters for very large numbers such as some 64-bit IDs.

## Limits

- It compares what servers declare. It does not call tools, so it cannot see a
  behavior change that leaves the declaration untouched.
- Safety hints are claims made by the server, not guarantees.
- It never fetches anything a schema points to at another address. Those tools are
  still checked, and a note names them, but changes at that address are not seen.
- It knows only the consumers you declare. "None declared" does not mean nobody
  is affected.
- "Possibly renamed" is a guess from matching shapes, and never lowers a level.

Exit codes: `0` passed, `1` blocking changes, `2` no result, because
the input is invalid or the checker itself failed.
