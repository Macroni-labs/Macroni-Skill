"""Workflow management on top of the Milestone 5 task engine.

Every run is a normal task executed by the shared :class:`TaskExecutor`, so approval
tokens, the security engine, verification and the emergency stop apply unchanged.
"""

from __future__ import annotations

import logging
from threading import RLock
from typing import Any

from macro_recorder.autonomy import Task, TaskExecutor, TaskPlanner, TaskStore
from macro_recorder.autonomy.models import TERMINAL_TASK_STATES

from .models import (
    Workflow,
    WorkflowConflictError,
    WorkflowNotFoundError,
    WorkflowRun,
)
from .store import WorkflowStore

_logger = logging.getLogger("macroni.workflows")


class WorkflowManager:
    """Create, persist, run and inspect reusable workflows."""

    def __init__(
        self,
        store: WorkflowStore,
        executor: TaskExecutor,
        planner: TaskPlanner,
        task_store: TaskStore,
    ) -> None:
        self.store = store
        self._executor = executor
        self._planner = planner
        self._task_store = task_store
        self._lock = RLock()
        self._run_by_task: dict[str, str] = {}
        self._warnings: dict[str, list[str]] = {}
        self._recovered = False
        executor.add_listener(self._on_task_update)

    # ------------------------------------------------------------------- recovery

    def recover(self) -> int:
        """Mark runs left unfinished by an earlier process as interrupted (idempotent)."""
        with self._lock:
            if self._recovered:
                return 0
            count = self.store.recover_interrupted()
            self._recovered = True
            return count

    # ------------------------------------------------------------------ definitions

    def create(
        self,
        name: str,
        steps: list[dict[str, Any]],
        description: str = "",
        config: dict[str, Any] | None = None,
    ) -> Workflow:
        return self.store.create_workflow(name, steps, description, config)

    def save(
        self,
        name: str,
        steps: list[dict[str, Any]],
        description: str = "",
        config: dict[str, Any] | None = None,
    ) -> Workflow:
        """Create the workflow, or replace its definition if the name already exists."""
        try:
            return self.store.update_workflow(
                name, description=description, steps=steps, config=config
            )
        except WorkflowNotFoundError:
            return self.store.create_workflow(name, steps, description, config)

    def load(self, ref: str) -> Workflow:
        return self.store.get_workflow(ref)

    def update(
        self,
        ref: str,
        *,
        name: str | None = None,
        description: str | None = None,
        steps: list[dict[str, Any]] | None = None,
        config: dict[str, Any] | None = None,
        expected_revision: int | None = None,
    ) -> Workflow:
        return self.store.update_workflow(
            ref,
            name=name,
            description=description,
            steps=steps,
            config=config,
            expected_revision=expected_revision,
        )

    def delete(self, ref: str, *, confirm: bool = False, delete_history: bool = False) -> None:
        if confirm is not True:
            raise WorkflowConflictError("deleting a workflow requires confirm=True")
        self.store.delete_workflow(ref, delete_history=delete_history)

    # -------------------------------------------------------------------- execution

    def run(
        self,
        ref: str,
        approval_tokens: dict[str, str | list[str]] | None = None,
    ) -> WorkflowRun:
        """Run a saved workflow to completion, failure, pause or cancellation."""
        self.recover()
        workflow = self.store.get_workflow(ref)
        task = self._planner.create(f"workflow: {workflow.name}", [dict(s) for s in workflow.steps])
        try:
            self._planner.plan(task)
            run_id = self.store.create_run(workflow, task.id)
        except Exception:
            self._executor.cancel(task.id)  # a failed start must not occupy a store slot
            raise
        with self._lock:
            self._run_by_task[task.id] = run_id
        try:
            self._executor.execute(task.id, approval_tokens)
        finally:
            self._persist(run_id, task)
        return self._with_warnings(self.store.get_run(run_id))

    def _run_task(self, run_id: str) -> Task:
        run = self.store.get_run(run_id)
        if run.task_id is None:
            raise WorkflowConflictError("run has no live task")
        try:
            return self._task_store.get(run.task_id)
        except KeyError as exc:
            raise WorkflowConflictError(
                f"run {run_id} is {run.state} and its task is no longer in memory; "
                "start a new run instead"
            ) from exc

    def status(self, run_id: str) -> WorkflowRun:
        return self._with_warnings(self.store.get_run(run_id))

    def pause(self, run_id: str) -> WorkflowRun:
        task = self._run_task(run_id)
        self._executor.pause(task.id)
        self._persist(run_id, task)
        return self.status(run_id)

    def resume(
        self,
        run_id: str,
        approval_tokens: dict[str, str | list[str]] | None = None,
    ) -> WorkflowRun:
        task = self._run_task(run_id)
        with self._lock:
            self._run_by_task[task.id] = run_id
        try:
            self._executor.resume(task.id, approval_tokens)
        finally:
            self._persist(run_id, task)
        return self.status(run_id)

    def cancel(self, run_id: str) -> WorkflowRun:
        task = self._run_task(run_id)
        self._executor.cancel(task.id)
        self._persist(run_id, task)
        return self.status(run_id)

    # ------------------------------------------------------------- history / memory

    def history(self, ref: str | None = None, limit: int = 50) -> tuple[WorkflowRun, ...]:
        self.recover()
        return self.store.list_runs(ref, limit)

    def memory(self, ref: str) -> dict[str, Any]:
        self.recover()
        return self.store.memory_summary(ref)

    def clear_history(self, ref: str | None = None, *, confirm: bool = False) -> int:
        if confirm is not True:
            raise WorkflowConflictError("clearing history requires confirm=True")
        return self.store.clear_history(ref)

    def delete_run(self, run_id: str, *, confirm: bool = False) -> None:
        if confirm is not True:
            raise WorkflowConflictError("deleting a run requires confirm=True")
        self.store.delete_run(run_id)

    # --------------------------------------------------------------------- internal

    def _on_task_update(self, task: Task) -> None:
        with self._lock:
            run_id = self._run_by_task.get(task.id)
        if run_id is None:
            return
        self._persist(run_id, task)
        if task.state in TERMINAL_TASK_STATES:
            with self._lock:
                self._run_by_task.pop(task.id, None)

    def _persist(self, run_id: str, task: Task) -> None:
        try:
            self.store.save_snapshot(run_id, task)
        except Exception as exc:  # execution already happened: report, never hide
            _logger.error("could not persist run %s: %s", run_id, exc)
            with self._lock:
                self._warnings.setdefault(run_id, []).append(f"history not saved: {exc}")

    def _with_warnings(self, run: WorkflowRun) -> WorkflowRun:
        with self._lock:
            warnings = tuple(self._warnings.get(run.id, ()))
        if not warnings:
            return run
        from dataclasses import replace

        return replace(run, warnings=warnings)

    def list(self, limit: int = 100) -> tuple[Workflow, ...]:
        return self.store.list_workflows(limit)
