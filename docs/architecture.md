# Architecture

## Runtime flow

```text
MCP client ──stdio──► server.py ──► SecurityEngine / ApprovalStore
                           │                   │
                           └──► ComputerController ──► osapi
                                      │                 ├── macOS: Quartz, AppKit, pynput
                                      │                 └── Windows: ctypes, Pillow, pynput
                                      └──► matching.py (local template matching)

Python caller ──► macroni.Macroni ──► ComputerController / SecurityEngine
Local operator ──► macroni-approve ──► same private approval database
```

The package installs `macroni-mcp` for stdio MCP service, `macroni` for diagnostics,
and `macroni-approve` for independent local approval and emergency-stop controls.
`python server.py` remains available for source checkouts.

## Public interfaces

- `macro_recorder/core.py` contains execution lifecycle/configuration primitives.
- `macro_recorder/computer.py` validates supported screen, mouse, and keyboard
  operations through `ComputerController`.
- `macro_recorder/osapi.py` selects the macOS or Windows adapter. Linux is unsupported.
- `macro_recorder/security.py` performs risk checks, exact-parameter approval
  consumption, persistent emergency-stop enforcement, and audit recording.
- `macro_recorder/approval_cli.py` requires an interactive local terminal to approve,
  deny, list, or reset the emergency stop. No approval or reset tool is exposed to MCP.
- `macro_recorder/diagnostics.py` checks runtime/backend dependencies and detectable
  permission state without capturing screen data.
- `macroni/__init__.py` provides the context-managed public Python SDK.
- `server.py` registers MCP tools and preserves legacy screenshot/click/text/image
  matching tool behavior while adding structured equivalents and security tools.
- `macro_recorder/vision/` provides typed observations, provider protocols,
  coordinate normalization, OCR/adaptor interfaces, visual detection, change
  detection, and stale-element matching.
- `macro_recorder/workflows/` persists workflow definitions and run history in SQLite and
  runs workflows through the autonomy executor (no separate execution path).
- `macro_recorder/autonomy/` provides task states, deterministic planning,
  dependency validation, bounded execution, fresh verification, recovery, pause,
  cancel, and structured reports.

## Approval and execution

Risk is enforced at the server/SDK operation boundary. Read-only screen inspection is
low risk; pointer movement, clicks, scrolling, and literal text are medium risk;
dragging, named key presses, and hotkeys are high risk. The MCP server does not
automatically allow medium or high-risk input.

An agent can create a pending request containing the exact operation parameters. A
local operator reviews and approves it using `macroni-approve`; that process returns a
cryptographically random, expiring token. The security engine compares the canonical
parameter digest, consumes a matching token atomically once, and rejects replay,
expiry, and parameter changes. The approval database and audit history are stored in
a private local SQLite file shared by server and operator CLI. POSIX permissions are
restricted. `MACRONI_STATE_DIR` changes the parent location.

The emergency stop is persisted in the same store and checked before observations or
input. The local operator CLI is the only supported way to reset it. The CLI is
independent only when the agent cannot control that terminal or execute local
programs; it is not an authenticated user identity service.

The MCP server serializes desktop operations with a process-local lock. This prevents
concurrent calls in one server from interleaving. The SDK serializes operations per
client instance.

## Supported MCP surface and explicit omissions

The service exposes primary-screen capture/metadata, reference-image matching,
click/double-click/right-click, pointer movement, drag, scroll, literal text/key
input, active-window label, permissions, approval request, audit, emergency stop,
and diagnostics. The active-window backends return only a label; there is no
enumeration/focus API. The backends do not implement application list/launch/switch.
Those tools are intentionally not registered.

## Error behavior and limitations

Invalid arguments, denied/expired/replayed approvals, active emergency stop, and
platform errors propagate as MCP tool errors or SDK exceptions. Successful responses
are not synthesized when an operation fails.

Desktop handlers are synchronous. Current OS APIs cannot safely interrupt an input
event already in progress, so MCP cancellation and per-operation hard timeouts are
not advertised as effective. The server serializes calls but does not guarantee
recovery from a host process crash in the middle of an OS event.
Linux is not a desktop backend: `osapi` raises `UnsupportedOperationError` instead
of invoking an unimplemented or fictitious adapter. MCP and SDK timeout configuration
checks elapsed time after native calls return; it cannot forcibly terminate blocked native code.

Screenshots and matching target the primary display. The matcher is local image
template matching, not OCR, accessibility-tree analysis, or semantic UI recognition.
See [sdk.md](sdk.md), [mcp.md](mcp.md), and [security.md](security.md) for user-facing
contracts and operational guidance.
