# Troubleshooting

## MCP client cannot start Macroni

- Confirm the virtual environment exists and contains the installation:
  `python -m pip show macroni-skill`.
- Point the client at the executable inside that same environment. Avoid relying on
  shell activation; MCP hosts generally launch the configured command directly.
- Confirm the client is configured for stdio and that the command is
  `macroni-mcp` (or Python plus the absolute path to `server.py`).
- Check the client's MCP logs for Python import or dependency errors. Do not redirect
  protocol stdout to a log file; stdio is the MCP transport.

## macOS screenshot or input permissions fail

Grant Screen Recording and Accessibility access to the application that launches the
MCP server, such as Terminal or the agent host. Restart that host after changing
permissions. Macroni does not provide a permission-granting tool.

## Windows input is blocked

Windows can block input sent from a process running at a lower integrity level than
the target application. First verify the intended application is focused. Do not run
the agent elevated as a general workaround; doing so expands the consequences of
mistaken or malicious tool calls.

## Clicks do not line up with the screenshot

Coordinates are logical points on the main display, not necessarily screenshot pixels.
Retina scaling, Windows display scaling, and using a screenshot from a different
display or time can cause mismatches. Re-capture the screen and locate the target
again instead of reusing stale coordinates.

## `find_element` cannot locate a target

- Use a crop containing distinctive visual detail; flat-color crops are not useful.
- Make sure the crop comes from the same UI state and is not resized or heavily
  compressed.
- The tool uses local template matching. It does not read labels, infer meaning, or
  inspect an accessibility tree.
- A missing match returns `{"found": false}`. Do not click a guessed coordinate as a
  fallback; inspect a fresh screenshot and choose a safe next step.

## Installation or package build fails

- Use Python 3.10 or later and install from the repository root.
- Upgrade pip with `python -m pip install --upgrade pip`.
- Check the platform-specific installation instructions and Python error output.
- Linux is not currently supported.

## Timeout or cancellation behavior

Set `MACRONI_OPERATION_TIMEOUT_SECONDS` for MCP or
`MacroniOptions(operation_timeout_seconds=...)` for SDK calls only as a result
deadline check. Native desktop calls can remain blocked; Python threads cannot
terminate blocked OS calls safely. Use process isolation for requirements that
need forced cancellation.

## Run safe checks

```bash
python -m pip check
python -m unittest -v
```

These automated tests do not capture the desktop or send input. If permission errors
persist, inspect the MCP host's logs and the operating-system privacy settings; do not
include screenshots, tokens, or other sensitive information in public bug reports.
