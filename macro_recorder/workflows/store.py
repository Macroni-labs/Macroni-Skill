"""SQLite persistence for workflows, execution history and bounded memory."""

from __future__ import annotations

import json
import logging
import os
import sqlite3
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

from macro_recorder.autonomy.models import Task, utc_now
from macro_recorder.security import default_state_directory

from .models import (
    TERMINAL_RUN_STATES,
    Workflow,
    WorkflowConflictError,
    WorkflowError,
    WorkflowNotFoundError,
    WorkflowRun,
    WorkflowStorageError,
    normalize_steps,
    validate_config,
    validate_description,
    validate_name,
)

_logger = logging.getLogger("macroni.workflows")

SCHEMA_VERSION = 1
DEFAULT_MAX_WORKFLOWS = 200
DEFAULT_MAX_RUNS = 1000
MAX_JSON_BYTES = 16 * 1024
MAX_RECENT_FAILURES = 5

_SCHEMA = """
CREATE TABLE workflows (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    description TEXT NOT NULL,
    steps_json TEXT NOT NULL,
    config_json TEXT NOT NULL,
    revision INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE runs (
    id TEXT PRIMARY KEY,
    workflow_id TEXT,
    workflow_name TEXT NOT NULL,
    workflow_revision INTEGER NOT NULL,
    task_id TEXT,
    state TEXT NOT NULL,
    created_at TEXT NOT NULL,
    started_at TEXT,
    finished_at TEXT,
    error_json TEXT,
    retry_count INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX runs_workflow ON runs (workflow_id, created_at);
CREATE TABLE run_steps (
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    position INTEGER NOT NULL,
    step_id TEXT NOT NULL,
    action TEXT NOT NULL,
    state TEXT NOT NULL,
    retry_count INTEGER NOT NULL,
    result_json TEXT,
    error_json TEXT,
    started_at TEXT,
    finished_at TEXT,
    PRIMARY KEY (run_id, position)
);
CREATE TABLE run_verifications (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    step_id TEXT,
    outcome TEXT NOT NULL,
    result_json TEXT NOT NULL
);
CREATE TABLE run_retries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    step_id TEXT NOT NULL,
    attempt INTEGER NOT NULL,
    reason_code TEXT,
    reason TEXT,
    at TEXT
);
"""


def _dumps(value: Any) -> str:
    try:
        text = json.dumps(value, default=str, allow_nan=False)
    except (TypeError, ValueError):
        text = json.dumps({"unserializable": True})
    if len(text.encode("utf-8")) > MAX_JSON_BYTES:
        return json.dumps({"truncated": True})
    return text


def _loads(text: str | None) -> Any:
    return None if text is None else json.loads(text)


class WorkflowStore:
    """Local-first SQLite store. Holds no credentials, tokens or screenshots."""

    def __init__(
        self,
        path: str | Path | None = None,
        *,
        max_workflows: int = DEFAULT_MAX_WORKFLOWS,
        max_runs: int = DEFAULT_MAX_RUNS,
    ) -> None:
        if max_workflows < 1 or max_runs < 1:
            raise ValueError("max_workflows and max_runs must be positive")
        self.path = (
            Path(path) if path is not None else default_state_directory() / "workflows.sqlite3"
        )
        self.max_workflows = max_workflows
        self.max_runs = max_runs
        self._checked = False

    # ------------------------------------------------------------------ connection

    def _check_location(self) -> None:
        if self.path.is_symlink() or self.path.parent.is_symlink():
            raise WorkflowStorageError("workflow database path must not be a symbolic link")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.path.parent.is_symlink():
            raise WorkflowStorageError("workflow database directory must not be a symbolic link")
        if os.name != "nt":
            parent = self.path.parent.stat()
            if parent.st_mode & 0o077:
                raise WorkflowStorageError(
                    "workflow database directory must not be accessible to group or other users"
                )
            if parent.st_uid != os.geteuid():
                raise WorkflowStorageError(
                    "workflow database directory must be owned by the current user"
                )
            if self.path.exists():
                info = self.path.stat(follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid():
                    raise WorkflowStorageError(
                        "workflow database must be a regular file owned by the current user"
                    )

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        try:
            self._check_location()
            connection = sqlite3.connect(self.path, timeout=5)
        except (OSError, sqlite3.Error) as exc:
            raise WorkflowStorageError(f"workflow storage unavailable: {exc}") from exc
        try:
            connection.row_factory = sqlite3.Row
            connection.execute("PRAGMA foreign_keys = ON")
            self._migrate(connection)
            if os.name != "nt":
                self.path.chmod(stat.S_IRUSR | stat.S_IWUSR)
            yield connection
        except sqlite3.Error as exc:
            raise WorkflowStorageError(f"workflow storage error: {exc}") from exc
        finally:
            connection.close()

    def _migrate(self, connection: sqlite3.Connection) -> None:
        if not self._checked:
            if connection.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise WorkflowStorageError("workflow database failed its integrity check")
        version = connection.execute("PRAGMA user_version").fetchone()[0]
        if version > SCHEMA_VERSION:
            raise WorkflowStorageError(
                f"workflow database schema {version} is newer than supported {SCHEMA_VERSION}"
            )
        if version < 1:
            with connection:  # one transaction: schema and version change together
                connection.executescript("BEGIN;" + _SCHEMA + f"PRAGMA user_version = {1};COMMIT;")
        self._checked = True

    # ------------------------------------------------------------------- workflows

    @staticmethod
    def _workflow(row: sqlite3.Row) -> Workflow:
        return Workflow(
            id=row["id"],
            name=row["name"],
            description=row["description"],
            steps=tuple(json.loads(row["steps_json"])),
            config=json.loads(row["config_json"]),
            revision=row["revision"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _find(self, connection: sqlite3.Connection, ref: str) -> sqlite3.Row:
        row = connection.execute(
            "SELECT * FROM workflows WHERE id = ? OR name = ?", (ref, ref)
        ).fetchone()
        if row is None:
            raise WorkflowNotFoundError(f"unknown workflow: {ref}")
        return row

    def create_workflow(
        self,
        name: str,
        steps: object,
        description: str = "",
        config: object = None,
    ) -> Workflow:
        name = validate_name(name)
        description = validate_description(description)
        clean_config = validate_config(config)
        canonical = normalize_steps(steps, clean_config)
        now = utc_now()
        workflow_id = f"wf_{uuid4().hex}"
        with self._connection() as connection:
            count = connection.execute("SELECT COUNT(*) FROM workflows").fetchone()[0]
            if count >= self.max_workflows:
                raise WorkflowConflictError(
                    f"workflow limit reached ({self.max_workflows}); delete a workflow first"
                )
            try:
                with connection:
                    connection.execute(
                        "INSERT INTO workflows VALUES (?, ?, ?, ?, ?, 1, ?, ?)",
                        (
                            workflow_id,
                            name,
                            description,
                            json.dumps(canonical),
                            json.dumps(clean_config),
                            now,
                            now,
                        ),
                    )
            except sqlite3.IntegrityError as exc:
                raise WorkflowConflictError(f"a workflow named {name!r} already exists") from exc
            return self._workflow(self._find(connection, workflow_id))

    def get_workflow(self, ref: str) -> Workflow:
        with self._connection() as connection:
            return self._workflow(self._find(connection, ref))

    def list_workflows(self, limit: int = 100) -> tuple[Workflow, ...]:
        with self._connection() as connection:
            rows = connection.execute(
                "SELECT * FROM workflows ORDER BY name LIMIT ?", (max(1, min(limit, 500)),)
            ).fetchall()
        return tuple(self._workflow(row) for row in rows)

    def update_workflow(
        self,
        ref: str,
        *,
        name: str | None = None,
        description: str | None = None,
        steps: object = None,
        config: object = None,
        expected_revision: int | None = None,
    ) -> Workflow:
        with self._connection() as connection:
            row = self._find(connection, ref)
            if expected_revision is not None and row["revision"] != expected_revision:
                raise WorkflowConflictError(
                    f"workflow revision is {row['revision']}, expected {expected_revision}"
                )
            new_name = validate_name(name) if name is not None else row["name"]
            new_description = (
                validate_description(description) if description is not None else row["description"]
            )
            new_config = (
                validate_config(config) if config is not None else json.loads(row["config_json"])
            )
            if steps is not None:
                new_steps = json.dumps(normalize_steps(steps, new_config))
            else:
                new_steps = row["steps_json"]
            try:
                with connection:
                    connection.execute(
                        "UPDATE workflows SET name=?, description=?, steps_json=?, config_json=?, "
                        "revision=revision+1, updated_at=? WHERE id=?",
                        (
                            new_name,
                            new_description,
                            new_steps,
                            json.dumps(new_config),
                            utc_now(),
                            row["id"],
                        ),
                    )
            except sqlite3.IntegrityError as exc:
                raise WorkflowConflictError(
                    f"a workflow named {new_name!r} already exists"
                ) from exc
            return self._workflow(self._find(connection, row["id"]))

    def delete_workflow(self, ref: str, *, delete_history: bool = False) -> None:
        with self._connection() as connection:
            row = self._find(connection, ref)
            active = connection.execute(
                "SELECT COUNT(*) FROM runs WHERE workflow_id = ? AND state IN "
                "('created','ready','running','paused','verifying','recovering')",
                (row["id"],),
            ).fetchone()[0]
            if active:
                raise WorkflowConflictError("workflow has an active run; cancel it first")
            with connection:
                if delete_history:
                    connection.execute("DELETE FROM runs WHERE workflow_id = ?", (row["id"],))
                else:
                    connection.execute(
                        "UPDATE runs SET workflow_id = NULL WHERE workflow_id = ?", (row["id"],)
                    )
                connection.execute("DELETE FROM workflows WHERE id = ?", (row["id"],))

    # ------------------------------------------------------------------------ runs

    def create_run(self, workflow: Workflow, task_id: str | None) -> str:
        run_id = f"run_{uuid4().hex}"
        with self._connection() as connection, connection:
            connection.execute(
                "INSERT INTO runs (id, workflow_id, workflow_name, workflow_revision, task_id, "
                "state, created_at) VALUES (?, ?, ?, ?, ?, 'ready', ?)",
                (run_id, workflow.id, workflow.name, workflow.revision, task_id, utc_now()),
            )
            overflow = connection.execute("SELECT COUNT(*) FROM runs").fetchone()[0] - self.max_runs
            if overflow > 0:  # bounded history: drop the oldest finished runs only
                connection.execute(
                    "DELETE FROM runs WHERE id IN (SELECT id FROM runs WHERE state IN "
                    "('completed','failed','cancelled','interrupted') "
                    "ORDER BY created_at LIMIT ?)",
                    (overflow,),
                )
        return run_id

    def save_snapshot(self, run_id: str, task: Task) -> None:
        """Persist the task's current state. Step parameters are intentionally omitted."""
        with self._connection() as connection, connection:
            cursor = connection.execute(
                "UPDATE runs SET state=?, started_at=?, finished_at=?, error_json=?, "
                "retry_count=? WHERE id=?",
                (
                    task.state.value,
                    task.started_at,
                    task.finished_at,
                    _dumps(task.error) if task.error else None,
                    task.retry_count,
                    run_id,
                ),
            )
            if cursor.rowcount == 0:
                raise WorkflowNotFoundError(f"unknown run: {run_id}")
            connection.execute("DELETE FROM run_steps WHERE run_id = ?", (run_id,))
            connection.execute("DELETE FROM run_verifications WHERE run_id = ?", (run_id,))
            connection.execute("DELETE FROM run_retries WHERE run_id = ?", (run_id,))
            for position, step in enumerate(task.steps):
                connection.execute(
                    "INSERT INTO run_steps VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        run_id,
                        position,
                        step.id,
                        step.action,
                        step.state.value,
                        step.retry_count,
                        _dumps(step.result) if step.result is not None else None,
                        _dumps(step.error) if step.error is not None else None,
                        step.started_at,
                        step.finished_at,
                    ),
                )
                for retry in step.retry_history:
                    connection.execute(
                        "INSERT INTO run_retries (run_id, step_id, attempt, reason_code, "
                        "reason, at) VALUES (?, ?, ?, ?, ?, ?)",
                        (
                            run_id,
                            step.id,
                            retry.get("attempt", 0),
                            retry.get("reason_code"),
                            retry.get("reason"),
                            retry.get("at"),
                        ),
                    )
            for result in task.verification_results:
                connection.execute(
                    "INSERT INTO run_verifications (run_id, step_id, outcome, result_json) "
                    "VALUES (?, ?, ?, ?)",
                    (run_id, result.get("step_id"), str(result.get("outcome", "")), _dumps(result)),
                )

    def _run(self, connection: sqlite3.Connection, row: sqlite3.Row, detail: bool) -> WorkflowRun:
        steps: tuple[dict[str, Any], ...] = ()
        verifications: tuple[dict[str, Any], ...] = ()
        retries: tuple[dict[str, Any], ...] = ()
        if detail:
            steps = tuple(
                {
                    "id": item["step_id"],
                    "action": item["action"],
                    "state": item["state"],
                    "retry_count": item["retry_count"],
                    "result": _loads(item["result_json"]),
                    "error": _loads(item["error_json"]),
                    "started_at": item["started_at"],
                    "finished_at": item["finished_at"],
                }
                for item in connection.execute(
                    "SELECT * FROM run_steps WHERE run_id=? ORDER BY position", (row["id"],)
                )
            )
            verifications = tuple(
                _loads(item["result_json"])
                for item in connection.execute(
                    "SELECT result_json FROM run_verifications WHERE run_id=? ORDER BY id",
                    (row["id"],),
                )
            )
            retries = tuple(
                {
                    "step_id": item["step_id"],
                    "attempt": item["attempt"],
                    "reason_code": item["reason_code"],
                    "reason": item["reason"],
                    "at": item["at"],
                }
                for item in connection.execute(
                    "SELECT * FROM run_retries WHERE run_id=? ORDER BY id", (row["id"],)
                )
            )
        return WorkflowRun(
            id=row["id"],
            workflow_id=row["workflow_id"],
            workflow_name=row["workflow_name"],
            workflow_revision=row["workflow_revision"],
            task_id=row["task_id"],
            state=row["state"],
            created_at=row["created_at"],
            started_at=row["started_at"],
            finished_at=row["finished_at"],
            error=_loads(row["error_json"]),
            retry_count=row["retry_count"],
            steps=steps,
            verification_results=verifications,
            retries=retries,
        )

    def get_run(self, run_id: str) -> WorkflowRun:
        with self._connection() as connection:
            row = connection.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                raise WorkflowNotFoundError(f"unknown run: {run_id}")
            return self._run(connection, row, detail=True)

    def list_runs(self, workflow: str | None = None, limit: int = 50) -> tuple[WorkflowRun, ...]:
        limit = max(1, min(limit, 500))
        with self._connection() as connection:
            if workflow is not None:
                try:
                    wid = self._find(connection, workflow)["id"]
                except WorkflowNotFoundError:
                    wid = workflow  # deleted workflows keep history under their old ID
                rows = connection.execute(
                    "SELECT * FROM runs WHERE workflow_id = ? ORDER BY created_at DESC LIMIT ?",
                    (wid, limit),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM runs ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return tuple(self._run(connection, row, detail=False) for row in rows)

    def recover_interrupted(self) -> int:
        """Mark runs left unfinished by a previous process as interrupted.

        Runs are never resumed automatically: a step that was mid-flight has an unknown
        outcome, so the operator must inspect the history and decide.
        """
        with self._connection() as connection, connection:
            ids = [
                row[0]
                for row in connection.execute(
                    "SELECT id FROM runs WHERE state IN "
                    "('created','ready','running','paused','verifying','recovering')"
                )
            ]
            for run_id in ids:
                connection.execute(
                    "UPDATE run_steps SET state='failed', error_json=? "
                    "WHERE run_id=? AND state='running'",
                    (
                        _dumps(
                            {
                                "code": "interrupted_unknown_outcome",
                                "message": "process ended while this step was running",
                            }
                        ),
                        run_id,
                    ),
                )
                connection.execute(
                    "UPDATE runs SET state='interrupted', finished_at=?, error_json=? WHERE id=?",
                    (
                        utc_now(),
                        _dumps(
                            {
                                "code": "interrupted",
                                "message": "process ended before the run finished",
                            }
                        ),
                        run_id,
                    ),
                )
        if ids:
            _logger.warning("marked %d unfinished workflow run(s) as interrupted", len(ids))
        return len(ids)

    def delete_run(self, run_id: str) -> None:
        with self._connection() as connection:
            row = connection.execute("SELECT state FROM runs WHERE id=?", (run_id,)).fetchone()
            if row is None:
                raise WorkflowNotFoundError(f"unknown run: {run_id}")
            if row["state"] not in TERMINAL_RUN_STATES:
                raise WorkflowConflictError("cannot delete an active run")
            with connection:
                connection.execute("DELETE FROM runs WHERE id=?", (run_id,))

    def clear_history(self, workflow: str | None = None) -> int:
        """Delete finished runs (all, or for one workflow). Active runs are kept."""
        with self._connection() as connection, connection:
            if workflow is None:
                cursor = connection.execute(
                    "DELETE FROM runs WHERE state IN "
                    "('completed','failed','cancelled','interrupted')"
                )
            else:
                try:
                    wid = self._find(connection, workflow)["id"]
                except WorkflowNotFoundError:
                    wid = workflow
                cursor = connection.execute(
                    "DELETE FROM runs WHERE workflow_id = ? AND state IN "
                    "('completed','failed','cancelled','interrupted')",
                    (wid,),
                )
            return cursor.rowcount

    # ---------------------------------------------------------------------- memory

    def memory_summary(self, ref: str) -> dict[str, Any]:
        """Structured recall of what happened before: outcomes and recent failures."""
        with self._connection() as connection:
            row = self._find(connection, ref)
            counts = {
                item["state"]: item["n"]
                for item in connection.execute(
                    "SELECT state, COUNT(*) AS n FROM runs WHERE workflow_id=? GROUP BY state",
                    (row["id"],),
                )
            }
            last = connection.execute(
                "SELECT id, state, finished_at FROM runs WHERE workflow_id=? "
                "ORDER BY created_at DESC LIMIT 1",
                (row["id"],),
            ).fetchone()
            last_success = connection.execute(
                "SELECT id, finished_at FROM runs WHERE workflow_id=? AND state='completed' "
                "ORDER BY created_at DESC LIMIT 1",
                (row["id"],),
            ).fetchone()
            failures = []
            for item in connection.execute(
                "SELECT id, state, finished_at, error_json FROM runs WHERE workflow_id=? "
                "AND state IN ('failed','interrupted') ORDER BY created_at DESC LIMIT ?",
                (row["id"], MAX_RECENT_FAILURES),
            ):
                error = _loads(item["error_json"]) or {}
                failures.append(
                    {
                        "run_id": item["id"],
                        "state": item["state"],
                        "finished_at": item["finished_at"],
                        "code": error.get("code"),
                        "message": error.get("message"),
                        "step_id": error.get("step_id"),
                    }
                )
        return {
            "workflow_id": row["id"],
            "workflow_name": row["name"],
            "revision": row["revision"],
            "config": json.loads(row["config_json"]),
            "runs_by_state": counts,
            "total_runs": sum(counts.values()),
            "last_run": (
                {"run_id": last["id"], "state": last["state"], "finished_at": last["finished_at"]}
                if last
                else None
            ),
            "last_success": (
                {"run_id": last_success["id"], "finished_at": last_success["finished_at"]}
                if last_success
                else None
            ),
            "recent_failures": failures,
        }


__all__ = [
    "DEFAULT_MAX_RUNS",
    "DEFAULT_MAX_WORKFLOWS",
    "SCHEMA_VERSION",
    "WorkflowError",
    "WorkflowStore",
]
