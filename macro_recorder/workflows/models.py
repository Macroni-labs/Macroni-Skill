"""Workflow definitions, validation and run records."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from math import isfinite
from typing import Any

from macro_recorder.autonomy.models import TaskStep
from macro_recorder.autonomy.planner import TaskPlanner
from macro_recorder.autonomy.store import TaskStore
from macro_recorder.autonomy.validation import MAX_STEPS_PER_TASK, PlanValidationError

MAX_NAME_LENGTH = 100
MAX_DESCRIPTION_LENGTH = 1000
MAX_DEFINITION_BYTES = 256 * 1024
MAX_TAGS = 10
MAX_TAG_LENGTH = 40
CONFIG_KEYS = frozenset({"default_timeout_seconds", "tags"})
_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _.\-]*$")

ACTIVE_RUN_STATES = frozenset({"created", "ready", "running", "paused", "verifying", "recovering"})
TERMINAL_RUN_STATES = frozenset({"completed", "failed", "cancelled", "interrupted"})


class WorkflowError(ValueError):
    """Raised for invalid workflow definitions or operations."""


class WorkflowNotFoundError(KeyError):
    """Raised when a workflow or run does not exist."""


class WorkflowConflictError(WorkflowError):
    """Raised on duplicate names, stale revisions or deleting an active workflow."""


class WorkflowStorageError(RuntimeError):
    """Raised when the workflow database is unavailable, unsafe or corrupted."""


@dataclass(frozen=True)
class Workflow:
    id: str
    name: str
    description: str
    steps: tuple[dict[str, Any], ...]
    config: dict[str, Any]
    revision: int
    created_at: str
    updated_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "steps": [dict(step) for step in self.steps],
            "config": dict(self.config),
            "revision": self.revision,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


@dataclass(frozen=True)
class WorkflowRun:
    id: str
    workflow_id: str | None
    workflow_name: str
    workflow_revision: int
    task_id: str | None
    state: str
    created_at: str
    started_at: str | None = None
    finished_at: str | None = None
    error: dict[str, Any] | None = None
    retry_count: int = 0
    steps: tuple[dict[str, Any], ...] = ()
    verification_results: tuple[dict[str, Any], ...] = ()
    retries: tuple[dict[str, Any], ...] = ()
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "workflow_id": self.workflow_id,
            "workflow_name": self.workflow_name,
            "workflow_revision": self.workflow_revision,
            "task_id": self.task_id,
            "state": self.state,
            "created_at": self.created_at,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "error": self.error,
            "retry_count": self.retry_count,
            "steps": [dict(step) for step in self.steps],
            "verification_results": [dict(item) for item in self.verification_results],
            "retries": [dict(item) for item in self.retries],
            "warnings": list(self.warnings),
        }


def validate_name(name: object) -> str:
    if not isinstance(name, str) or not name.strip():
        raise WorkflowError("workflow name must be a non-empty string")
    name = name.strip()
    if len(name) > MAX_NAME_LENGTH or not _NAME_PATTERN.match(name):
        raise WorkflowError(
            f"workflow name must be 1-{MAX_NAME_LENGTH} characters of letters, digits, "
            "spaces, '.', '_' or '-'"
        )
    return name


def validate_description(description: object) -> str:
    if not isinstance(description, str):
        raise WorkflowError("workflow description must be a string")
    if len(description) > MAX_DESCRIPTION_LENGTH:
        raise WorkflowError("workflow description is too long")
    return description


def validate_config(config: object) -> dict[str, Any]:
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise WorkflowError("workflow config must be an object")
    unknown = set(config) - CONFIG_KEYS
    if unknown:
        raise WorkflowError(f"unsupported workflow config keys: {', '.join(sorted(unknown))}")
    result: dict[str, Any] = {}
    if "default_timeout_seconds" in config:
        value = config["default_timeout_seconds"]
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not isfinite(value)
            or not 0 < value <= 3600
        ):
            raise WorkflowError("default_timeout_seconds must be from 0 to 3600")
        result["default_timeout_seconds"] = float(value)
    if "tags" in config:
        tags = config["tags"]
        if (
            not isinstance(tags, list)
            or len(tags) > MAX_TAGS
            or not all(isinstance(tag, str) and 0 < len(tag) <= MAX_TAG_LENGTH for tag in tags)
        ):
            raise WorkflowError(
                f"tags must be a list of at most {MAX_TAGS} non-empty strings "
                f"of at most {MAX_TAG_LENGTH} characters"
            )
        result["tags"] = list(tags)
    return result


def _canonical_step(step: TaskStep) -> dict[str, Any]:
    data: dict[str, Any] = {
        "id": step.id,
        "action": step.action,
        "parameters": dict(step.parameters),
        "dependencies": list(step.dependencies),
        "expected_outcome": step.expected_outcome,
        "max_retries": step.max_retries,
        "allow_retry": step.allow_retry,
        "timeout_seconds": step.timeout_seconds,
    }
    if step.condition is not None:
        data["condition"] = dict(step.condition)
    if step.verification is not None:
        data["verification"] = step.verification.to_dict()
    return data


def normalize_steps(
    steps: object, config: dict[str, Any] | None = None
) -> tuple[dict[str, Any], ...]:
    """Validate raw step definitions through the task planner and return canonical form.

    Approval tokens are never accepted: they are one-time, parameter-bound credentials
    and must not be stored in a workflow definition.
    """
    if not isinstance(steps, list) or not steps:
        raise WorkflowError("workflow steps must be a non-empty list")
    if len(steps) > MAX_STEPS_PER_TASK:
        raise WorkflowError(f"workflow exceeds {MAX_STEPS_PER_TASK} steps")
    default_timeout = (config or {}).get("default_timeout_seconds")
    prepared: list[Any] = []
    for raw in steps:
        if isinstance(raw, dict):
            if "approval_token" in raw:
                raise WorkflowError("workflow steps must not contain approval tokens")
            if default_timeout is not None and "timeout_seconds" not in raw:
                raw = {**raw, "timeout_seconds": default_timeout}
        prepared.append(raw)
    planner = TaskPlanner(TaskStore(max_tasks=1))
    try:
        task = planner.create("workflow validation", prepared)
        planner.plan(task)
    except PlanValidationError as exc:
        raise WorkflowError(f"invalid workflow steps: {exc}") from exc
    canonical = tuple(_canonical_step(step) for step in task.steps)
    try:
        encoded = json.dumps(canonical, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise WorkflowError("workflow steps must be JSON-serializable") from exc
    if len(encoded.encode("utf-8")) > MAX_DEFINITION_BYTES:
        raise WorkflowError("workflow definition is too large")
    return canonical
