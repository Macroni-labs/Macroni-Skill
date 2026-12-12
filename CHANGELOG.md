# Changelog

Notable project changes are recorded here. This file tracks the current development
state; it does not imply that a packaged release has been published.

## 0.2.0 - Unreleased

### Added (Milestones 5 and 6)

- Persistent workflows (SQLite): create, save, load, list, update, delete, run, pause,
  resume, cancel, execution history and a bounded local "memory" summary, through
  `Macroni.workflows` and 13 MCP tools. See `docs/workflows.md`.
- Workflow runs reuse the task engine; approvals, emergency stop and verification apply.
- Interrupted runs are detected after a restart and marked `interrupted` (never auto-resumed).
- `TaskExecutor.add_listener`, `TaskStoreFullError`, `PlanValidationError`,
  `TaskState.INTERRUPTED`, structured verification outcomes
  (`success`/`failed`/`timeout`/`unavailable`), per-step retry history.

### Fixed (Milestone 5 review blockers)

- Resume: pause is now a request while a task executes; concurrent execute/resume of one
  task is rejected; resume re-validates dependencies and refuses steps with unknown outcome.
- Verification: `verify()` no longer raises `TypeError`; `screen_changed`/`screen_unchanged`
  compare against a baseline observation instead of always succeeding; provider
  unavailability and timeouts are distinct outcomes; unavailable conditions fail the task
  instead of silently skipping steps.
- Cancellation: remaining steps are marked cancelled; cancelled tasks never run or resume.
- Retry: input actions can no longer be configured to retry (rejected at plan time);
  security denials are never retried; retry counts are no longer double-counted; reasons
  are recorded.
- Malformed plans: all structure, parameter and type errors surface as
  `PlanValidationError`; the executor re-validates; failed creation leaves no task behind.
- Emergency stop: an unreadable permission state now fails closed (was fail-open).
- Task store: bounded (default 1,000), evicts only finished tasks, rejects duplicate IDs,
  raises `TaskStoreFullError` when full of active tasks.

### Changed

- `previous_succeeded`/`previous_failed` conditions without `step_id` now refer to the
  step's last dependency (previously they never matched).
- Retry settings on input actions are rejected at plan time instead of being ignored.

## Earlier unreleased work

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
