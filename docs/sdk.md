# Python SDK

The public import is `from macroni import Macroni`. The SDK wraps the implemented
screen, mouse, keyboard, and active-window backend operations; it does not add
window enumeration, application management, or workflow playback.

## Basic use

```python
from macroni import Macroni

with Macroni() as macroni:
    image = macroni.screen.capture()
    display = macroni.screen.get_info()
    active_window = macroni.windows.get_active()
```

`screen.capture()` returns a Pillow `Image`; `screen.get_info()` returns a typed
`ScreenInfo`; `windows.get_active()` returns the active window/application label when
available. The same names work over the current MCP service where applicable.

## Input permissions

Screen observation is low risk. Input methods require approval by default. An
interactive local operator approves a specific action and parameter set, and the
caller then supplies the one-time token:

```python
from macroni import Macroni, MacroniOptions, PermissionDeniedError

with Macroni(config=MacroniOptions()) as macroni:
    action = {"x": 500, "y": 300, "button": "left", "clicks": 1}
    request = macroni.request_approval("click", action)
    print(f"Ask the local operator to approve request {request.request_id}")
    token = input("Enter the one-time token from macroni-approve: ")
    macroni.mouse.click(500, 300, approval_token=token)
```

Run `macroni-approve approve <request-id>` in a local interactive terminal outside
the agent session. The operator sees the exact action parameters and must type the
confirmation phrase. Medium-risk operations include clicks, typing, pointer movement,
and scrolling. Dragging, named key presses, and hotkeys are high-risk and can never
be enabled through an automatic policy. Approval tokens are parameter-bound, expire
within five minutes, and are one-time.

Do not set `SecurityEngine(allow_medium_risk=True)` when an independent approval step
is required. The MCP server never enables that policy.

## Implemented methods

- `macroni.screen.capture() -> PIL.Image.Image`
- `macroni.screen.get_info() -> ScreenInfo`
- `macroni.mouse.click(x, y, button="left", approval_token=None)`
- `macroni.mouse.double_click(x, y, approval_token=None)`
- `macroni.mouse.right_click(x, y, approval_token=None)`
- `macroni.mouse.move(x, y, approval_token=None)`
- `macroni.mouse.drag(start_x, start_y, end_x, end_y, approval_token=None)`
- `macroni.mouse.scroll(x, y, dx, dy, approval_token=None)`
- `macroni.keyboard.type_text(text, approval_token=None) -> int`
- `macroni.keyboard.press_key(key, approval_token=None)`
- `macroni.keyboard.hotkey(keys, approval_token=None)`
- `macroni.windows.get_active() -> str`
- `macroni.request_approval(action, parameters)`
- `macroni.get_permissions()`, `macroni.get_audit_log()`,
  `macroni.emergency_stop()`

`press_key` accepts one character or one of `alt`, `backspace`, `caps_lock`, `cmd`,
`ctrl`, `delete`, `down`, `end`, `enter`, `esc`, `home`, `left`, `page_down`,
`page_up`, `right`, `shift`, `space`, `tab`, `up`, and `f1` through `f12`.
`hotkey` accepts a tuple of at least two such keys/characters, e.g.
`("ctrl", "c")`. Use `cmd` for the macOS Command key.

## Configuration and errors

`MacroniOptions(approval_database=...)` selects an approval SQLite database path;
when omitted, Macroni uses the platform application-data directory. `MACRONI_STATE_DIR`
overrides the parent directory for both MCP and SDK processes.
`MacroniOptions(operation_timeout_seconds=...)` adds a post-operation deadline check.
It does not terminate native OS calls already in progress.

Inject `ComputerController` to test without controlling a real desktop:

```python
Macroni(controller=my_mocked_controller)
```

`Macroni` is a context manager and rejects operations after closing. Invalid inputs
raise `ValueError`; invalid configuration raises `ConfigurationError`; denied actions
raise `PermissionDeniedError`; backend exceptions propagate to the caller.

The synchronous desktop backends do not currently provide safe hard timeouts or
mid-operation cancellation. The active-window method returns one backend label and is
not a window-list API. Platform permission checks are described in
[installation.md](installation.md) and [security.md](security.md).

## Workflows

`macroni.workflows` exposes `create`, `save`, `load`, `list`, `update`, `delete`, `run`,
`status`, `pause`, `resume`, `cancel`, `history`, `memory`, `clear_history` and
`delete_run`. The database opens lazily on first use at
`MacroniOptions(workflow_database=...)` (default: the Macroni state directory). Runs
execute through `macroni.tasks`' engine. Full reference: [workflows.md](workflows.md).

## Autonomous tasks

```python
with Macroni() as macroni:
    task = macroni.tasks.create(
        "wait 0.01 seconds",
    )
    task = macroni.tasks.plan(task.id)
    task = macroni.tasks.execute(task.id)
    report = macroni.tasks.report(task.id)
```

Tasks and reports are process-bound. SDK and MCP entrypoints use separate in-memory
stores and do not share task IDs across processes. Natural-language planning is
limited to documented conservative forms; structured plans are required for complex
dependencies and conditions. Consequential steps require approval tokens by step ID.
Pause and cancel are cooperative checkpoints; active native calls are not killed.

## Vision API

```python
with Macroni() as macroni:
    observation = macroni.vision.observe()
    buttons = macroni.vision.find_button("Save")
    if buttons:
        macroni.vision.click_element(
            buttons[0].element.id,
            approval_token=approval_token,
        )
```

`observe()` returns typed elements, text regions, screen metadata, and source status.
Element IDs are valid only for their observation. `click_element()` re-observes and
rejects stale, moved, ambiguous, or low-confidence elements. It routes the resulting
left click through the existing medium-risk approval mechanism.

OCR is optional; install `macroni-skill[ocr]` for the Tesseract provider and install
the Tesseract executable. macOS accessibility is available as a provider adapter,
but native behavior must be verified against the local host. Windows/Linux native
accessibility and external vision providers remain unsupported unless explicitly
implemented and configured.
