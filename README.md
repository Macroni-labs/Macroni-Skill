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
- Click, double-click, right-click, move, drag, scroll, type text, press supported
  keys, and send hotkeys through the platform controller.
- Report primary-screen dimensions and the active application/window label where
  supported.
- Enforce local action approvals, audit decisions, and persist an emergency stop.
- Use a public context-managed Python SDK: `from macroni import Macroni`.
- Observe local screen structure through the public `macroni.vision` namespace.
- Create, plan, execute, pause, resume, cancel, verify, and report multi-step tasks.
- Save reusable workflows in a local SQLite database, run them through the same
  approval-gated task engine, and inspect persistent execution history
  ([docs/workflows.md](docs/workflows.md)).
- Run environment diagnostics with `macroni doctor`.
- Run locally over MCP stdio; no cloud service or built-in LLM is required.

Window enumeration/focus, application enumeration/launching, Windows/Linux native
accessibility, semantic/model-based vision, and recording of user actions are not
implemented. Macroni does not learn: workflow "memory" is a bounded record of earlier
runs, not an adaptive capability. Tesseract OCR is optional and macOS accessibility is adapter-backed
but not independently hardware-validated yet.

## Compatibility

| Platform | Status | Notes |
|---|---|---|
| macOS ARM64 | Implemented | CI runner target available; hardware/permission behavior depends on the local host |
| macOS x86_64 | Implemented | Backend code is shared; native runner validation is CI/platform-dependent |
| Windows x64 | Implemented | Elevated-window input and desktop permissions remain host-dependent |
| Linux x64 | Unsupported | The backend returns `UnsupportedOperationError`; no desktop operations are claimed |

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

## Available MCP tools

| Tool | Purpose | Important inputs |
|---|---|---|
| `capture_screen`, `get_screen_info`, `find_element` | Screen observation. Legacy `screenshot` is retained. | Reference images: at most 10 MiB and 20 megapixels |
| `click`, `double_click`, `right_click`, `move_mouse`, `drag`, `scroll` | Mouse controls. `find_and_click` is also retained. | Finite in-bounds logical coordinates |
| `type_text`, `press_key`, `hotkey` | Keyboard input. | Literal text or supported keys |
| `get_active_window` | Return active application/window label when available. | None |
| `get_permissions`, `request_approval`, `get_audit_log`, `emergency_stop` | Local permission and safety controls. | Exact action parameters for approval |
| `doctor` | Report environment readiness without screenshot capture. | None |
| `create_task`, `plan_task`, `execute_task`, `get_task_status`, `pause_task`, `resume_task`, `cancel_task`, `verify_task_step`, `get_task_report` | Process-bound autonomous tasks. | Structured steps; approval tokens per step |
| `create_workflow`, `update_workflow`, `list_workflows`, `get_workflow`, `delete_workflow`, `run_workflow`, `get_workflow_run`, `pause_workflow_run`, `resume_workflow_run`, `cancel_workflow_run`, `get_workflow_history`, `get_workflow_memory`, `clear_workflow_history` | Persistent workflows and history. | Step list; `confirm=true` for deletion |

Coordinates use logical points on the main display. The current matcher is visual
template matching, not OCR, accessibility-tree inspection, or general semantic UI
understanding. Macroni does not expose window/app enumeration, app launching, or
arbitrary window focusing because those operations are not implemented.

## Security

Macroni enforces authorization in the MCP server and SDK. Input operations require
one-time local approval by default; high-risk drag/key actions cannot be automatically
enabled. The agent can request approval but cannot approve or reset the emergency
stop through MCP. A local operator reviews exact parameters and confirms via
`macroni-approve` in an independent interactive terminal. Do not let the agent control
that terminal. Read the [security notes](docs/security.md) before connecting Macroni.

## Workflows (Python SDK)

```python
from macroni import Macroni

with Macroni() as macroni:
    macroni.workflows.save(
        "check-ready",
        [
            {"id": "look", "action": "observe"},
            {
                "id": "ok",
                "action": "verify",
                "dependencies": ["look"],
                "parameters": {"kind": "text_present", "text": "Ready", "timeout_seconds": 5},
            },
        ],
    )
    run = macroni.workflows.run("check-ready")
    print(run.state)  # completed / failed / ...
    print(macroni.workflows.memory("check-ready"))  # outcomes and recent failures
```

Input actions in a workflow still need a one-time local approval token per step
(`run(name, {"step_id": token})`). Approval tokens are never stored.

## Tests

The automated tests use mocked computer interaction:

```bash
python -m unittest -v
```

The SDK API is documented in [docs/sdk.md](docs/sdk.md), and the MCP contract is in
[docs/mcp.md](docs/mcp.md).

## Project structure

- `server.py` registers MCP tools and starts the stdio server.
- `macroni/` provides the public Python SDK.
- `macro_recorder/osapi.py` selects an operating-system backend.
- `macro_recorder/security.py` enforces local approvals and audit recording.
- `macro_recorder/diagnostics.py` implements `macroni doctor`.
- `macro_recorder/approval_cli.py` provides local operator controls.
- `macro_recorder/macos.py` and `macro_recorder/windows.py` provide screen and input APIs.
- `macro_recorder/matching.py` performs local template matching.
- `macro_recorder/autonomy/` plans, validates and executes tasks.
- `macro_recorder/workflows/` stores workflows and history in SQLite.
- `docs/` describes installation, architecture, tool behavior, security, and support.

The `macro_recorder` package currently contains platform I/O and matching primitives;
it does not record user actions; workflows are written as explicit step lists.

## Roadmap

1. **MCP and Python SDK:** complete and validate public contracts, local approvals, and
   diagnostics (current milestone).
2. **Cross-platform controls:** add only platform-backed operations with independent
   platform tests.
3. **Visual observation:** structured accessibility/OCR observation.
4. **Task execution:** bounded state, verification, and safe recovery (implemented).
5. **Workflow memory:** user-controlled persistence and reusable workflows (implemented).
6. **Release readiness:** CI, security review, broader platform tests, and packaging.

## Contributing and license

See [CONTRIBUTING.md](CONTRIBUTING.md) for development guidance and
[SECURITY.md](SECURITY.md) for vulnerability reporting. Macroni is licensed under
[Apache-2.0](LICENSE).
