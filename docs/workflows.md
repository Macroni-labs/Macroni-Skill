# Workflows and local memory

A workflow is a named, saved list of task steps. Running a workflow creates an ordinary
task and executes it with the same engine as `macroni.tasks`, so approvals, the
security engine, verification, bounded retries, pause/resume/cancel and the emergency
stop all apply unchanged. There is no separate execution path.

Macroni does **not** record your actions and does **not** learn. A workflow is exactly
the steps you (or your agent) wrote. "Memory" is a bounded, queryable record of what
earlier runs did.

## Defining a workflow

Steps use the task step format:

```python
from macroni import Macroni

steps = [
    {"id": "look", "action": "observe"},
    {
        "id": "check",
        "action": "verify",
        "dependencies": ["look"],
        "parameters": {"kind": "text_present", "text": "Ready", "timeout_seconds": 5},
        "allow_retry": True,
        "max_retries": 2,
    },
    {
        "id": "click",
        "action": "click_element",
        "dependencies": ["check"],
        "parameters": {"label": "Continue", "type": "button"},
    },
]

with Macroni() as macroni:
    macroni.workflows.create("continue-flow", steps, description="Press Continue")
    run = macroni.workflows.run("continue-flow", {"click": "<one-time approval token>"})
    print(run.state, [step["state"] for step in run.steps])
```

Supported actions: `screenshot`, `observe`, `find_text`, `find_element`, `find_button`,
`find_input_field`, `wait`, `verify`, `click`, `double_click`, `right_click`,
`move_mouse`, `drag`, `scroll`, `type_text`, `press_key`, `hotkey`, `click_element`.
Required parameters are validated when the workflow is saved. Conditions
(`previous_succeeded`, `previous_failed`, `text_visible`, `text_not_visible`,
`element_visible`) and dependencies are supported. A failed step fails the run;
steps that depend on it are not executed.

Configuration (`config`) accepts only `default_timeout_seconds` (applied at save time to
steps without their own timeout) and `tags`.

### Rules enforced at save time

- Names: 1–100 characters of letters, digits, spaces, `.`, `_`, `-`.
- At most 100 steps; definitions under 256 KiB; at most 200 workflows.
- **Approval tokens are rejected.** They are one-time, parameter-bound credentials; pass
  them to `run`/`resume` instead. Tokens are never written to disk.
- **Retries are allowed only on read-only actions** (`screenshot`, `observe`, `find_*`,
  `wait`, `verify`). Any retry setting on an input action is rejected.
- Step parameters of `type_text` are stored in the definition as written. **Do not put
  passwords or other secrets in a workflow.**

## Operations

| SDK (`macroni.workflows`) | MCP tool | Notes |
|---|---|---|
| `create` / `save` | `create_workflow` | `save` replaces an existing definition of that name |
| `load`, `list` | `get_workflow`, `list_workflows` | by ID or name |
| `update` | `update_workflow` | `expected_revision` guards against overwrites |
| `delete(confirm=True)` | `delete_workflow` | refused while a run is active |
| `run` | `run_workflow` | synchronous; returns when the run finishes or pauses |
| `status` | `get_workflow_run` | persisted run, steps, verifications, retries |
| `pause`, `resume`, `cancel` | `pause_workflow_run`, `resume_workflow_run`, `cancel_workflow_run` | cooperative, between steps |
| `history` | `get_workflow_history` | most recent first |
| `memory` | `get_workflow_memory` | outcomes by state, last success, recent failures |
| `clear_history(confirm=True)` | `clear_workflow_history` | finished runs only |

`confirm=True` is a guard against accidents. It is not a security boundary, because an
agent that can call the tool can pass it. Workflow data is local, but treat deletion
tools as something you may not want to expose to an untrusted agent.

## Persistence

SQLite, local only: `<state dir>/workflows.sqlite3` (override with
`MacroniOptions(workflow_database=...)` or `MACRONI_STATE_DIR`).

- Schema version is tracked with `PRAGMA user_version` (currently 1). A database from a
  newer Macroni is refused rather than modified.
- Writes use transactions. A quick integrity check runs when the database is first
  opened. Corrupted, unreadable or unsafe storage raises `WorkflowStorageError`.
- The directory must be private (`0700`) and owned by you; symbolic links are refused;
  the file is created `0600` on POSIX systems.
- Bounds: 200 workflows, 1,000 runs (oldest *finished* runs are pruned first), 16 KiB
  per stored result.
- Run history stores step IDs, actions, states, results (counts, IDs), errors,
  verification outcomes and retry reasons. It does **not** store step parameters,
  approval tokens, screenshots or keystrokes.

## Interruption and recovery

Runs are executed in memory by the process that started them. If that process ends
mid-run, the next time a workflow manager is used it marks the unfinished run
`interrupted`. A step that was in flight is recorded as failed with
`interrupted_unknown_outcome`, because Macroni cannot know whether its side effect
happened.

Interrupted runs are **never resumed automatically**, and cannot be resumed at all:
inspect `history`/`status`, decide what is safe, and start a new run. A run that is
*paused* in a live process can be resumed with `resume`; pause does not survive a restart.

## Limitations

- Execution is synchronous and cooperative. Pause/cancel take effect between steps; a
  native call already in progress is not interrupted. In the MCP server, a long
  `run_workflow` call occupies the server, so pause/cancel from the same client are only
  practical in SDK use with threads.
- The planner is deterministic and structural; it does not reason about goals.
- No scheduling, triggers, loops or parameterised workflows.
- Workflow retries never repeat input actions, by design.
