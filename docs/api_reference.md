# MCP API reference

Macroni runs as an MCP stdio server. Existing names and successful response shapes
remain available for compatibility; the newer screen and input tools return structured
objects. All coordinates are logical points on the primary display.

## Supported tools

| Category | Tool | Inputs and result |
|---|---|---|
| Screen | `screenshot` | Legacy base64 PNG string. |
| Screen | `capture_screen` | `{ "mime_type": "image/png", "data": "<base64>" }`. |
| Screen | `get_screen_info` | Primary display width, height, and coordinate system. |
| Screen | `find_element` | Bounded reference image; returns `found` and match coordinates. |
| Mouse | `click` | `x`, `y`, optional `button`; accepts an optional one-time approval token. |
| Mouse | `double_click` | `x`, `y`; requires a parameter-bound approval token. |
| Mouse | `right_click` | `x`, `y`; requires a parameter-bound approval token. |
| Mouse | `move_mouse` | `x`, `y`; requires a parameter-bound approval token. |
| Mouse | `drag` | Start/end points; high-risk approval required. |
| Mouse | `scroll` | `x`, `y`, `dx`, `dy`; requires a parameter-bound approval token. |
| Mouse | `find_and_click` | Reference image and optional button; approval is bound to the exact image and button. |
| Keyboard | `type_text` | Literal text; requires approval bound to the exact text. |
| Keyboard | `press_key` | One supported named key or character; high-risk approval required. |
| Keyboard | `hotkey` | List of at least two key names/characters; high-risk approval required. |
| Window | `get_active_window` | Returns the active application/window label where the backend provides it. |
| Security | `get_permissions` | Current risk policy, emergency-stop state, and approval method. |
| Security | `request_approval` | Queues an exact supported action and parameter object for local operator approval. |
| Security | `get_audit_log` | Persisted authorization and local approval events. |
| Security | `emergency_stop` | Stops subsequent observations and input actions; persists across server restarts. |
| Diagnostics | `doctor` | Environment and permission report; does not capture screen contents. |
| Vision | `observe_screen` | Capture and combine available local observation providers. |
| Vision | `extract_screen_text` | Return OCR text regions where an OCR provider is available. |
| Vision | `find_text` | Match text by literal substring. |
| Vision | `find_ui_element`, `find_button`, `find_input_field` | Match typed UI elements with ambiguity metadata. |
| Vision | `inspect_element` | Inspect the latest in-memory element by observation-local ID. |
| Vision | `get_screen_changes`, `compare_screens` | Compare synthetic or successive screenshots. |
| Vision | `click_element` | Re-observe and require parameter-bound approval before clicking. |
| Vision | `find_element_by_text` | Find UI elements by visible text/label (OCR + accessibility), no reference image needed. |
| Vision | `find_elements_by_type` | Find all visible elements of a given type (button, text_field, …). |
| Vision | `number_elements` | Number the latest observation's elements left-to-right, top-to-bottom for agent reference by number. |
| Vision | `click_text` | Click the first element whose text matches, located semantically. |
| Window | `get_active_window` | Returns the active application/window label where the backend provides it. |
| Window | `list_apps` | List running applications (name, pid, executable). |
| Window | `list_windows` | List visible windows (title, owner, pid, bounds). |
| Window | `launch_app` | Launch or bring forward an application by name. |
| Window | `focus_window` | Bring a window to the front by pid or matching title. |
| Task | `create_task`, `plan_task` | Create and validate process-bound structured tasks. |
| Task | `execute_task`, `get_task_status` | Execute and inspect task lifecycle state. |
| Task | `pause_task`, `resume_task`, `cancel_task` | Cooperatively control task lifecycle. |
| Task | `verify_task_step` | Re-observe and verify a configured step condition. |
| Task | `get_task_report` | Return task counts, retries, verification, duration, and failure details. |
| Workflow | `create_workflow`, `update_workflow`, `get_workflow`, `list_workflows` | Save and inspect named step lists (`steps`, optional `description`, `config`); `update_workflow` accepts `expected_revision`. Approval tokens are rejected. |
| Workflow | `delete_workflow` | Requires `confirm=true`; refused while a run is active; `delete_history` optional. |
| Workflow | `run_workflow` | Runs a saved workflow through the task engine; optional `approval_tokens` keyed by step ID. Returns the persisted run. |
| Workflow | `get_workflow_run`, `pause_workflow_run`, `resume_workflow_run`, `cancel_workflow_run` | Inspect or cooperatively control a run in the current process. |
| Workflow | `get_workflow_history`, `get_workflow_memory` | Recent runs; outcome counts, last success and recent failures. |
| Workflow | `clear_workflow_history` | Requires `confirm=true`; deletes finished runs only. |

Window enumeration/focusing, application enumeration/launching, and semantic vision
(OCR + accessibility element finding) are implemented on macOS, Windows, and Linux
(where the required system tools are available).

## Approval flow

Input tools are denied by default until the operator approves the exact action and
parameters. For example, a click request uses:

```json
{
  "action": "click",
  "parameters": {
    "x": 400,
    "y": 250,
    "button": "left",
    "clicks": 1
  }
}
```

The MCP response contains a request ID and a `macroni-approve approve <request-id>`
command. A local operator must run that command in an interactive terminal and type
the confirmation phrase. The command displays the action and parameters. It emits a
short-lived one-time token; pass that token to the corresponding action tool. Tokens
are bound to the exact JSON action parameters, expire within five minutes, and cannot
be replayed.

There are deliberately no MCP `approve_action`, `deny_action`, or
`reset_emergency_stop` tools: an agent must not approve its own request. Use
`macroni-approve list`, `macroni-approve deny <request-id>`, and
`macroni-approve reset-emergency-stop` from a local interactive terminal. Do not
delegate those local operator commands to the agent.

The approval database is stored under the platform's Macroni application-data
directory, with restrictive directory/file permissions on POSIX. Override its parent
with `MACRONI_STATE_DIR`. Pending approvals contain their exact parameters so the
operator can review them; avoid requesting approval for secrets.

## Validation and errors

Reference images must be non-empty, valid base64-encoded images no larger than 10 MiB
or 20 megapixels. Mouse coordinates must be finite and inside the primary screen.
Buttons are `left`, `right`, and `middle`. Named keys are limited to the supported
keys documented in [the SDK guide](sdk.md).

Invalid input, a denied/missing/expired approval, an active emergency stop, or a
backend failure is reported as an MCP tool error; it is not returned as a successful
action response. Verify important actions using a fresh screenshot.

## Lifecycle limitations

Desktop handlers run synchronously. The current backends do not support safe
mid-operation cancellation or enforced per-call timeouts; MCP cancellation cannot
interrupt an OS input event already in progress. The server serializes local desktop
operations so concurrent calls do not interleave.
