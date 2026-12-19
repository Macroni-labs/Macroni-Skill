# MCP client integrations

Macroni implements an MCP server over stdio. The examples below show how to point an
MCP client at the installed command in a project virtual environment. Client menus,
configuration paths, and support can vary by version; validate the configuration with
the MCP client you use. Macroni has been verified through MCP stdio tool discovery,
not through every client listed here.

## VS Code and GitHub Copilot

Create `.vscode/mcp.json` in the workspace that contains Macroni:

```json
{
  "servers": {
    "macroni": {
      "type": "stdio",
      "command": "${workspaceFolder}/.venv/bin/macroni-mcp"
    }
  }
}
```

For Windows, point `command` to
`${workspaceFolder}\.venv\Scripts\macroni-mcp.exe`. Restart or refresh the MCP
server from VS Code and confirm Macroni's tools appear in the client.

## Claude Code

Use the installed command's absolute path:

```bash
claude mcp add --transport stdio macroni -- /absolute/path/to/Macroni-Skill/.venv/bin/macroni-mcp
```

On Windows, use the absolute path to `.venv\\Scripts\\macroni-mcp.exe` and the syntax
expected by the installed Claude Code version.

## Cline

In Cline's MCP server configuration, add a stdio server with the virtual environment
command:

```json
{
  "mcpServers": {
    "macroni": {
      "command": "/absolute/path/to/Macroni-Skill/.venv/bin/macroni-mcp",
      "args": []
    }
  }
}
```

Use the corresponding `Scripts\macroni-mcp.exe` path on Windows.

## Other MCP-compatible agents

Configure a stdio server with:

- **Command:** the `macroni-mcp` executable inside the environment where Macroni was
  installed.
- **Arguments:** none when using the console command.
- **Working directory:** not required for the installed entry point.

Alternatively, run the source checkout with the environment's Python interpreter and
the absolute path to `server.py`.

Set `MACRONI_STATE_DIR` in the MCP server environment only if you want to move the
private local approval database and audit log from the default application-data
directory. This environment variable is optional; no client-specific Macroni keys
are required.
`MACRONI_OPERATION_TIMEOUT_SECONDS` can set a positive post-operation deadline
check. It does not terminate a blocked native desktop call.

## Verify the connection

The client should discover the supported screen, mouse, keyboard, window, security,
and diagnostics tools described in [api_reference.md](api_reference.md). Macroni
does not expose window/app enumeration, app launching, or focus controls. Tool
discovery does not capture the screen or send input.

Input calls require local operator approval by default. After the agent requests an
approval, the operator must run `macroni-approve approve <request-id>` in a separate,
interactive local terminal, review the exact parameters, and manually provide the
one-time token to the corresponding MCP call. Never let the agent invoke this
approval command or control its terminal.

The MCP handlers are synchronous; mid-operation cancellation and enforced operation
timeouts are not supported by the current platform backends.

For install and permission troubleshooting, see
[installation.md](installation.md) and [troubleshooting.md](troubleshooting.md).

## Workflow tools

The workflow tools (see [workflows.md](workflows.md)) are ordinary MCP tools and appear
through the same stdio server in any client that lists tools. They have been exercised
through the in-process MCP tool functions and the SDK in automated tests, not through
Claude Code, Cline or any other client; do not treat those combinations as verified
until you have tried them.
