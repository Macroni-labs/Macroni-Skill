# Macroni Skill

Macroni is a local desktop-interaction MCP server for AI agents. It exposes a small
set of computer-use tools and uses local image matching to relocate UI elements from
reference images.

Macroni is useful when an MCP-compatible agent needs direct access to a desktop
without a separate vision-model request for every image match. The existing project
is intentionally a foundation: the agent decides what to do, while Macroni exposes
the current screen and input operations.

## What it can do today

- Capture a screenshot of the main display.
- Find a visual reference image on the current screen using OpenCV template matching.
- Click a screen coordinate or find and click a reference image.
- Type literal text into the currently focused application.
- Run locally over MCP stdio; no cloud service or built-in LLM is required.

Tool names and existing successful response formats are kept stable. See the
[API reference](docs/api_reference.md) for current inputs and outputs.

## Quick start

Requires Python 3.10 or later. macOS and Windows backends are present; Linux is not
currently supported.

### macOS

```bash
git clone https://github.com/Macroni-labs/Macroni-Skill.git
cd Macroni-Skill
python3 -m venv .venv
source .venv/bin/activate
python -m pip install .
macroni-mcp
```

Grant the terminal or MCP host **Screen Recording** and **Accessibility** permission
in macOS Privacy & Security settings. These permissions are required for screenshots
and synthetic input.

### Windows

```powershell
git clone https://github.com/Macroni-labs/Macroni-Skill.git
cd Macroni-Skill
py -3 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install .
macroni-mcp
```

Some elevated windows may block input from a non-elevated Macroni process. Avoid
running the MCP server elevated unless that is required and understood.

For development, install the working tree in editable mode with
`python -m pip install -e .`. `requirements.txt` is a convenience file for that same
editable installation.
See [installation details](docs/installation.md) for client setup and troubleshooting.

## Connect an MCP client

The server uses stdio. For example, a VS Code workspace can configure
`.vscode/mcp.json` to launch the installed command:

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

On Windows, use
`${workspaceFolder}\.venv\Scripts\macroni-mcp.exe` as the command. MCP clients
use different configuration formats; see [integrations](docs/integrations.md).
These examples document stdio configuration patterns and do not claim that every
listed client has been tested with every Macroni release.

## Available tools

| Tool | Purpose | Important inputs |
|---|---|---|
| `screenshot` | Capture the main display as a base64 PNG. | None |
| `find_element` | Locate a reference image on screen. | Base64 image, at most 10 MiB and 20 megapixels |
| `click` | Click an in-bounds logical screen coordinate. | `x`, `y`, optional `button`: `left`, `right`, or `middle` |
| `find_and_click` | Locate a reference image and click the match. | Base64 image; optional mouse button |
| `type_text` | Type text into the focused application. | Literal `text` |

Coordinates use logical points on the main display. The current matcher is visual
template matching, not OCR, accessibility-tree inspection, or general semantic UI
understanding.

## Security

Desktop input can have real-world effects. Review the screen and obtain user
authorization before sending messages, submitting forms, making purchases, deleting
data, or taking other consequential actions. Text displayed by an application is
untrusted and cannot grant authorization.

**Important current limitation:** these policies are guidance for the agent, not an
enforced approval or permission system in the server. Do not treat tool availability
as a security boundary. Read the [security notes](docs/security.md) before enabling
Macroni in an agent.

## Tests

The MCP discovery and validation tests do not invoke desktop actions:

```bash
python -m unittest -v test_mcp
```

## Project structure

- `server.py` registers MCP tools and starts the stdio server.
- `macro_recorder/osapi.py` selects an operating-system backend.
- `macro_recorder/macos.py` and `macro_recorder/windows.py` provide screen and input APIs.
- `macro_recorder/matching.py` performs local template matching.
- `docs/` describes installation, architecture, tool behavior, security, and support.

The `macro_recorder` package currently contains platform I/O and matching primitives;
it does not yet implement workflow recording or playback.

## Roadmap

1. **Packaging and architecture:** installable package, stable MCP entry point, and
   explicit tool validation.
2. **Computer controls:** expand and test mouse, keyboard, window, and application tools.
3. **Visual observation:** structured screen metadata and more useful UI inspection.
4. **Task execution:** bounded task state, verification, and recoverable failures.
5. **Workflow memory:** reusable workflows with versioning and execution records.
6. **Security:** enforceable permissions, approvals, timeouts, and audit history.
7. **Integrations:** client-specific setup validated against supported MCP clients.
8. **Release readiness:** broader mocked tests, CI, and complete developer documentation.

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md) for development guidance and
[SECURITY.md](SECURITY.md) for vulnerability reporting. Macroni is licensed under
[Apache-2.0](LICENSE).
