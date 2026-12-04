# Architecture

## Runtime flow

```text
MCP client
    │ stdio
    ▼
macroni-mcp ──► server.py ──► macro_recorder.osapi
                   │                   │
                   │                   ├── macOS: Quartz, AppKit, pynput
                   │                   └── Windows: ctypes, Pillow, pynput
                   ▼
             matching.py ──► Pillow / OpenCV
```

The `macroni-mcp` console command calls `server.main()`, which runs the MCP server over
stdio. `python server.py` remains available for source checkouts and existing clients.
Tool handlers call the existing platform and matching functions directly.

## Modules

- `server.py` registers five MCP tools, validates reference images and click inputs,
  and preserves the existing tool names and success response formats.
- `macro_recorder/osapi.py` selects the backend. It currently selects macOS on Darwin
  and the Windows backend otherwise; Linux is therefore not a supported platform.
- `macro_recorder/macos.py` captures the primary display with Quartz, falls back to
  Pillow capture, and sends mouse and keyboard events using Quartz and `pynput`.
- `macro_recorder/windows.py` captures the primary display with Pillow and sends input
  using `pynput` and Windows APIs.
- `macro_recorder/matching.py` uses OpenCV template matching to locate a supplied
  image crop and converts pixel matches to logical screen coordinates.

Some backend helpers (such as active-application lookup and scrolling) are not exposed
as MCP tools. The repository does not currently contain a macro session recorder or
workflow playback engine despite the `macro_recorder` package name.

## Current interaction contract

1. `screenshot` captures the main display and returns a base64-encoded PNG string.
2. `find_element` decodes a bounded reference image, captures the screen, and reports
   either `{"found": false}` or a match with logical `x` and `y` coordinates.
3. `click` validates an in-bounds point and button before sending mouse input.
4. `find_and_click` locates a reference crop and then clicks its returned point.
5. `type_text` sends literal characters to the currently focused application.

The handlers are synchronous, but the server has no explicit desktop-operation lock.
Concurrent MCP calls can therefore interleave actions on the shared desktop; agents
should serialize input operations until coordination is implemented server-side.

## Boundaries and extension guidance

The MCP server is the agent-facing boundary. It does not contain a planner, call an
LLM, interpret arbitrary on-screen text as instructions, or decide whether a user has
authorized a consequential action. The external agent is responsible for task
planning and user authorization; server-side permission enforcement remains future work.

New platform operations should first be implemented behind a small cross-platform
interface in `macro_recorder/osapi.py`, with platform-specific implementations in the
backend modules. Expose an MCP tool only after its arguments, response shape, failure
behavior, and security impact are documented and tested with mocked desktop APIs.
Avoid adding unused package trees or placeholder providers.

## Current limitations

- Screenshot capture and coordinate calculations target the main display.
- Matching is local template matching, not OCR, accessibility inspection, or semantic
  understanding.
- There is no window enumeration/focus API exposed over MCP.
- There is no workflow persistence, task runner, retry engine, audit trail, approval
  gate, or emergency stop in the current server.
- macOS permissions and Windows elevation can prevent screen access or input.
