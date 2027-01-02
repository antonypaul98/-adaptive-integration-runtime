# Security

## Report a problem

Please do not put the details in a public issue. If the repository's Security tab
offers "Report a vulnerability", use that. Otherwise
[open an issue](https://github.com/antonypaul98/-adaptive-integration-runtime/issues)
that says only that you have a security report and asks for a private way to send it.

There is no numbered release yet, so fixes go to `main` only.

## What the MCP tool check reads and sends

- `air-mcp`, `air-mcp-history` and `air-mcp-consumers` read and write only the
  files you name. They do not use the network, contact an MCP server or call a tool.
- `air-mcp-notify` uses the network, and only when you turn it on. It sends
  results to the GitHub API for the pull request comment, and to Slack if you
  give it a webhook. It never prints the token or the webhook.
- Results contain tool names, argument names, parts of the schemas and the names
  of your agents. On a public repository the comment, the run summary and a saved
  dashboard are public too.
- Tool lists are treated as untrusted text. Size and depth are limited, names are
  cleaned before they are shown, and links inside schemas are never followed.

Saving a tool list is a separate step, done with the MCP Inspector. That step does
start or contact the server, so use it only with servers you trust.

## The GitHub Action

- It needs `contents: read`, plus `pull-requests: write` if you turn on comments.
- It runs the code of the version you name after `@`. Use a full commit SHA so that
  it cannot change without you.
- It uses `actions/setup-python`, and installing it downloads the build tool
  `setuptools` from PyPI.
