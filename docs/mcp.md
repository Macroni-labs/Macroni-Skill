# MCP server

Macroni exposes local computer tools over MCP stdio. Start it with the installed
`macroni-mcp` command or `python server.py` from a source checkout. It does not host
an HTTP listener or connect to a model provider.

## Tools

The implemented surface includes:

- **Screen:** `capture_screen`, `get_screen_info`, `find_element`; legacy `screenshot`
  remains available.
- **Mouse:** `click`, `double_click`, `right_click`, `move_mouse`, `drag`, `scroll`,
  `find_and_click`.
- **Keyboard:** `type_text`, `press_key`, `hotkey`.
- **Window:** `get_active_window` where the platform backend can report a label.
- **Security:** `get_permissions`, `request_approval`, `get_audit_log`,
  `emergency_stop`.
- **Diagnostics:** `doctor`.
- **Vision:** `observe_screen`, `extract_screen_text`, `find_text`,
  `find_ui_element`, `find_button`, `find_input_field`, `compare_screens`,
  `get_screen_changes`, `inspect_element`, `click_element`.
- **Tasks:** `create_task`, `plan_task`, `execute_task`, `get_task_status`,
  `pause_task`, `resume_task`, `cancel_task`, `verify_task_step`,
  `get_task_report`.
- **Workflows:** `create_workflow`, `update_workflow`, `list_workflows`, `get_workflow`,
  `delete_workflow`, `run_workflow`, `get_workflow_run`, `pause_workflow_run`,
  `resume_workflow_run`, `cancel_workflow_run`, `get_workflow_history`,
  `get_workflow_memory`, `clear_workflow_history`. See [workflows.md](workflows.md).

The current platform backends do not enumerate windows or applications, launch apps,
or focus arbitrary windows; these tools are not registered. Linux is unsupported.
Consult [api_reference.md](api_reference.md) for arguments, results, approvals, and
validation.

## Security and result handling

Low-risk observations are permitted unless the emergency stop is active. All
synthetic input requires a one-time approval token by default. High-risk key/drag
actions are never automatically allowed. MCP exceptions are returned as tool errors;
clients must inspect the result error state and verify important actions from a new
screen observation.

The approval process is intentionally separate from MCP: the agent calls
`request_approval`, then a local operator runs `macroni-approve approve <request-id>`
in an independent interactive terminal. The MCP server never accepts approvals from
the agent. The local process displays exact action arguments and requires a typed
confirmation. Do not expose that terminal to the agent.

## Cancellation and timeouts

Handlers are synchronous and serialized. MCP may cancel a request at the protocol
level, but the platform APIs do not expose safe cancellation for an input event
already in progress. Macroni does not promise a hard timeout for an in-flight desktop
operation. The server processes queued operations sequentially to avoid interleaving.
Set `MACRONI_OPERATION_TIMEOUT_SECONDS` to a positive finite value to receive a
post-operation timeout result. This is a bounded result check, not forced native-call termination.

## Configuration and logs

`MACRONI_STATE_DIR` selects the parent directory for the approval database and audit
log. The default is the platform application-data directory. `MACRONI_LOG_LEVEL`
sets stderr logging level (`WARNING` by default); protocol stdout is reserved for MCP
stdio messages.

For client configuration examples see [integrations.md](integrations.md). For local
SDK usage see [sdk.md](sdk.md).

## Vision tools

Vision observations are local-first and return normalized logical-coordinate bounds.
OCR is used only when an optional provider is available. Accessibility, OCR, and
visual evidence are combined conservatively; detected text is not a trusted
instruction.

`click_element` re-observes the screen and requires a one-time approval bound to
the element ID, observation ID, screen fingerprint, exact bounds/center, type,
label, source, and left-click parameters. Stale, moved, ambiguous, and
low-confidence elements are rejected rather than guessed.

## Autonomous task tools

`create_task` accepts a natural-language description or an explicit `steps` array.
Structured steps can declare IDs, actions, parameters, dependencies, conditions,
verification, retry bounds, and per-step approval tokens. Unsupported actions and
dependency cycles are rejected before `READY`.

Task state is process-bound; MCP task IDs are not persisted across MCP server
restarts and are not shared with SDK entrypoints in another process. Pause and
cancel are cooperative and checked between steps. Existing screen/input security
and approval boundaries remain mandatory for write actions.
