"""Typed autonomous execution models."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from math import isfinite
from typing import Any


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class TaskState(str, Enum):
    CREATED = "created"
    PLANNING = "planning"
    READY = "ready"
    RUNNING = "running"
    PAUSED = "paused"
    VERIFYING = "verifying"
    RECOVERING = "recovering"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


class StepState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    SKIPPED = "skipped"
    CANCELLED = "cancelled"


TERMINAL_TASK_STATES = frozenset(
    {
        TaskState.COMPLETED,
        TaskState.FAILED,
        TaskState.CANCELLED,
        TaskState.INTERRUPTED,
    }
)

MAX_VERIFICATION_RESULTS = 500
MAX_RETRY_HISTORY = 50


@dataclass(frozen=True)
class Verification:
    kind: str
    text: str | None = None
    element_type: str | None = None
    label: str | None = None
    timeout_seconds: float = 5.0
    poll_seconds: float = 0.25
    confidence: float = 0.50

    def __post_init__(self) -> None:
        if self.kind not in {
            "text_present",
            "text_absent",
            "element_present",
            "screen_changed",
            "screen_unchanged",
        }:
            raise ValueError(f"unsupported verification kind: {self.kind}")
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise ValueError("timeout_seconds must be positive and finite")
        if (
            isinstance(self.poll_seconds, bool)
            or not isinstance(self.poll_seconds, (int, float))
            or not isfinite(self.poll_seconds)
            or self.poll_seconds <= 0
        ):
            raise ValueError("poll_seconds must be positive and finite")
        if (
            isinstance(self.confidence, bool)
            or not isinstance(self.confidence, (int, float))
            or not isfinite(self.confidence)
            or not 0 <= self.confidence <= 1
        ):
            raise ValueError("confidence must be from 0 to 1")
        if self.kind in {"text_present", "text_absent"} and not isinstance(self.text, str):
            raise ValueError(f"{self.kind} requires text")
        if self.kind == "element_present" and (
            not isinstance(self.label, str) or not isinstance(self.element_type, str)
        ):
            raise ValueError("element_present requires element_type and label")

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "text": self.text,
            "element_type": self.element_type,
            "label": self.label,
            "timeout_seconds": self.timeout_seconds,
            "poll_seconds": self.poll_seconds,
            "confidence": self.confidence,
        }


@dataclass
class TaskStep:
    id: str
    action: str
    parameters: dict[str, Any] = field(default_factory=dict)
    dependencies: tuple[str, ...] = ()
    condition: dict[str, Any] | None = None
    expected_outcome: str = ""
    verification: Verification | None = None
    max_retries: int = 0
    allow_retry: bool = False
    timeout_seconds: float = 30.0
    approval_token: str | None = None
    state: StepState = StepState.PENDING
    retry_count: int = 0
    result: dict[str, Any] | None = None
    error: dict[str, Any] | None = None
    started_at: str | None = None
    finished_at: str | None = None
    baseline_fingerprint: str | None = None
    retry_history: list[dict[str, Any]] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("step id must be a non-empty string")
        if not isinstance(self.action, str) or not self.action.strip():
            raise ValueError("step action must be a non-empty string")
        if not isinstance(self.parameters, dict):
            raise ValueError("step parameters must be an object")
        if (
            isinstance(self.max_retries, bool)
            or not isinstance(self.max_retries, int)
            or not 0 <= self.max_retries <= 5
        ):
            raise ValueError("max_retries must be an integer from 0 to 5")
        if not isinstance(self.allow_retry, bool):
            raise ValueError("allow_retry must be a boolean")
        if (
            isinstance(self.timeout_seconds, bool)
            or not isinstance(self.timeout_seconds, (int, float))
            or not isfinite(self.timeout_seconds)
            or not 0 < self.timeout_seconds <= 3600
        ):
            raise ValueError("timeout_seconds must be from 0 to 3600")


@dataclass
class Task:
    id: str
    description: str
    state: TaskState = TaskState.CREATED
    steps: list[TaskStep] = field(default_factory=list)
    created_at: str = field(default_factory=utc_now)
    updated_at: str = field(default_factory=utc_now)
    started_at: str | None = None
    finished_at: str | None = None
    retry_count: int = 0
    current_step_id: str | None = None
    error: dict[str, Any] | None = None
    verification_results: list[dict[str, Any]] = field(default_factory=list)
    pause_requested: bool = False
    cancel_requested: bool = False
    resume_state: TaskState = TaskState.RUNNING

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValueError("task id must be a non-empty string")
        if not isinstance(self.description, str) or not self.description.strip():
            raise ValueError("task description must be a non-empty string")

    def touch(self) -> None:
        self.updated_at = utc_now()

    @property
    def is_terminal(self) -> bool:
        return self.state in TERMINAL_TASK_STATES

    def add_verification_result(self, result: dict[str, Any]) -> None:
        """Record a verification result, keeping the list bounded."""
        self.verification_results.append(result)
        overflow = len(self.verification_results) - MAX_VERIFICATION_RESULTS
        if overflow > 0:
            del self.verification_results[:overflow]


@dataclass(frozen=True)
class ActionResult:
    action: str
    succeeded: bool
    result: dict[str, Any]
    duration_ms: float


@dataclass(frozen=True)
class StepResult:
    step_id: str
    state: StepState
    retries: int
    verification: dict[str, Any] | None
    error: dict[str, Any] | None


@dataclass(frozen=True)
class ExecutionReport:
    task_id: str
    status: TaskState
    total_steps: int
    completed_steps: int
    failed_steps: int
    skipped_steps: int
    retry_count: int
    verification_results: tuple[dict[str, Any], ...]
    duration_seconds: float
    failure: dict[str, Any] | None
