# Changelog

Notable project changes are recorded here. This file tracks the current development
state; it does not imply that a packaged release has been published.

## Unreleased

### Added

- A public context-managed Python SDK, MCP screen/mouse/keyboard tools, and diagnostics.
- Local interactive approvals bound to action parameters, one-time tokens, audit events,
  and a persistent emergency stop.
- `macroni` and `macroni-approve` command-line entry points.
- Packaging, architecture, API, integration, installation, security, and troubleshooting
  documentation.
- GitHub Actions CI and release-artifact validation.
- Ruff, mypy, pytest/coverage, Bandit, and pip-audit configuration.
- Adaptive local vision observation, optional OCR, accessibility provider
  adapters, UI detection, visual changes, and SDK/MCP element interactions.
- Autonomous process-bound task execution with deterministic planning, verification,
  bounded recovery, pause/resume/cancel, and structured reports.

### Preserved capabilities

- MCP tools for screenshots, local reference-image matching, mouse clicks, and literal
  text input.
- macOS and Windows desktop backends.

### Limitations

- Window/application enumeration and management are not implemented.
- MCP handlers are synchronous; active operations cannot be safely interrupted and
  hard per-operation timeouts are not available.
- MCP client integration examples have not been independently tested against every
  listed client.
