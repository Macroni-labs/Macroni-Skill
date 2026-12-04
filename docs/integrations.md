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
server from VS Code and confirm the five Macroni tools appear in the client.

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

## Verify the connection

The client should discover `screenshot`, `find_element`, `click`, `find_and_click`,
and `type_text`. Tool discovery does not capture the screen or send input. Avoid
invoking interaction tools until the correct desktop is visible and the user has
authorized any consequential action.

For install and permission troubleshooting, see
[installation.md](installation.md) and [troubleshooting.md](troubleshooting.md).
