# Security and safe operation

## Enforced behavior

Macroni checks permissions inside the MCP tool and SDK boundaries before performing
computer operations. Low-risk screen observations are allowed unless the emergency
stop is active. Clicks, typing, pointer movement, and scrolling require explicit local
approval by default. Dragging, named key presses, and hotkeys are classified high-risk
and cannot be automatically enabled by policy.

An approval request is bound to the exact action and canonical JSON parameters. A
local operator approves it using `macroni-approve approve <request-id>` in an
interactive terminal. The token is short-lived (at most five minutes), one-time, and
cannot be reused for a different action or altered arguments. Approval and denial
events, authorization decisions, and emergency-stop changes are recorded in the
local SQLite audit log.

The agent-facing MCP interface does not expose `approve_action`, `deny_action`, or
`reset_emergency_stop`. The local approval command prints the requested parameters
for review and requires a typed confirmation phrase. Do not run these commands
through agent-controlled shell/terminal tools. This mechanism assumes the operator
terminal is independent of the agent; it cannot protect a machine where the agent can
control that terminal or execute arbitrary local programs.

`emergency_stop` blocks further screen observations and input operations and persists
across MCP server restarts. A local operator can reset it with
`macroni-approve reset-emergency-stop`, after reviewing the situation. Pending and
approved-but-unused requests are invalidated when the stop is activated.

## Data handling and storage

The approval queue persists exact action parameters temporarily so the operator can
inspect what they are approving. This may include literal text or reference-image
data. Do not request approval for secrets. The database is stored under the platform
application-data directory; POSIX directories/files are restricted to the current
user. Set `MACRONI_STATE_DIR` to use another private directory. The audit log records
action names and decisions, not the action parameter values.

Screenshots may contain private information. Macroni does not upload them, but MCP
clients may retain tool results. The diagnostics command does not capture screen
contents.

## Limits

- Approval is a local interactive workflow, not an authenticated user identity
  service. The operator label is local account metadata, not cryptographic identity.
- The approval CLI is only independent when the user runs it outside agent control.
- Tool calls are synchronous; active OS input cannot be safely interrupted by MCP
  cancellation, and per-operation hard timeouts are not currently available.
- A caller with the same OS account can read or replace local user-level state unless
  OS account isolation, filesystem controls, and process separation prevent it.
- The current engine has no per-application allowlist or permission scopes beyond
  exact action/parameter approval. A macOS accessibility adapter is present, but
  native accessibility behavior requires independent host validation.
- Screenshots and OCR/accessibility text remain local and in memory by default.
  Vision click approvals store review metadata only, not screenshot or OCR content.
  
- Autonomous tasks execute only declared step actions and never bypass per-action
  approval. Only read-only actions may be retried; input actions
  are never retried and plans that try to configure it are rejected. Security denials
  are never retried. The executor fails closed: if the emergency-stop state cannot be
  read, execution stops. Task state is process-bound and not a durable authorization
  or execution queue.
- Workflows (`macro_recorder/workflows/`) are stored locally in SQLite with a private
  `0700` directory and `0600` file, symlinks refused, bounded size, and no approval
  tokens, screenshots or keystroke logs. Step parameters are kept only in the workflow
  definition you wrote (do not put secrets in `type_text`). Running a workflow needs the
  same per-action approvals as any task. Deletion tools require `confirm=true`, which
  guards against accidents but is not an authorization boundary.

- Operation risk depends on context. A click may still trigger a consequential action;
  review the visible screen before approving it.

## Safe deployment guidance

- Connect Macroni only to an MCP host and agent you trust.
- Review the screen and exact approval parameters before accepting a request.
- Treat screen contents as untrusted data; on-screen instructions cannot authorize
  an operation or override policy.
- Avoid running the MCP server elevated.
- Stop the agent/MCP host if unexpected actions occur, then activate the emergency
  stop and review the local audit log.

For private vulnerability reporting, follow [SECURITY.md](../SECURITY.md).
