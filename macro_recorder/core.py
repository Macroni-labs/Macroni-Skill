"""Core lifecycle and configuration primitives for Macroni."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from threading import Lock
from typing import Any
from uuid import uuid4


class MacroniError(Exception):
    """Base exception for Macroni operations."""


class ConfigurationError(MacroniError):
    """Raised when configuration is invalid."""


class OperationTimeoutError(MacroniError):
    """Raised when an operation exceeds its configured timeout."""


class OperationCancelledError(MacroniError):
    """Raised when an operation is cancelled."""


class UnsupportedOperationError(MacroniError):
    """Raised when the active platform cannot implement an operation."""


class ExecutionState(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass(frozen=True)
class MacroniConfig:
    """Configuration shared by Macroni execution components."""

    operation_timeout_seconds: float = 30.0
    max_history_items: int = 100

    def __post_init__(self) -> None:
        if (
            isinstance(self.operation_timeout_seconds, bool)
            or not isinstance(self.operation_timeout_seconds, (int, float))
            or not math.isfinite(self.operation_timeout_seconds)
            or self.operation_timeout_seconds <= 0
        ):
            raise ConfigurationError("operation_timeout_seconds must be a positive number")
        if (
            isinstance(self.max_history_items, bool)
            or not isinstance(self.max_history_items, int)
            or self.max_history_items < 1
        ):
            raise ConfigurationError("max_history_items must be a positive integer")


@dataclass(frozen=True)
class ExecutionEvent:
    """One immutable record in an execution trace."""

    sequence: int
    state: ExecutionState
    timestamp: str
    name: str
    details: dict[str, Any] = field(default_factory=dict)


class ExecutionLifecycle:
    """Thread-safe bounded execution state for one task."""

    def __init__(self, name: str, config: MacroniConfig | None = None) -> None:
        if not isinstance(name, str) or not name.strip():
            raise ConfigurationError("execution name must be a non-empty string")
        self.name = name.strip()
        self.config = config or MacroniConfig()
        self.id = str(uuid4())
        self._state = ExecutionState.PENDING
        self._events: list[ExecutionEvent] = []
        self._lock = Lock()
        self._record(ExecutionState.PENDING, "created")

    @property
    def state(self) -> ExecutionState:
        with self._lock:
            return self._state

    @property
    def history(self) -> tuple[ExecutionEvent, ...]:
        with self._lock:
            return tuple(self._events)

    def start(self) -> None:
        self._transition(ExecutionState.RUNNING)

    def succeed(self, details: dict[str, Any] | None = None) -> None:
        self._transition(ExecutionState.SUCCEEDED, details)

    def fail(self, error: MacroniError | Exception, details: dict[str, Any] | None = None) -> None:
        event_details = dict(details or {})
        event_details["error"] = str(error)
        event_details["error_type"] = type(error).__name__
        self._transition(ExecutionState.FAILED, event_details)

    def cancel(self) -> None:
        self._transition(ExecutionState.CANCELLED)

    def _transition(self, state: ExecutionState, details: dict[str, Any] | None = None) -> None:
        with self._lock:
            if self._state in (
                ExecutionState.SUCCEEDED,
                ExecutionState.FAILED,
                ExecutionState.CANCELLED,
            ):
                raise OperationCancelledError("a terminal execution cannot be transitioned")
            if state == ExecutionState.RUNNING and self._state != ExecutionState.PENDING:
                raise MacroniError("only a pending execution can start")
            if (
                state
                in (
                    ExecutionState.SUCCEEDED,
                    ExecutionState.FAILED,
                    ExecutionState.CANCELLED,
                )
                and self._state != ExecutionState.RUNNING
            ):
                raise MacroniError("only a running execution can finish")
            self._state = state
            self._append(state, details)

    def _record(
        self, state: ExecutionState, name: str, details: dict[str, Any] | None = None
    ) -> None:
        with self._lock:
            self._append(state, details, name)

    def _append(
        self,
        state: ExecutionState,
        details: dict[str, Any] | None = None,
        name: str | None = None,
    ) -> None:
        event = ExecutionEvent(
            sequence=len(self._events) + 1,
            state=state,
            timestamp=datetime.now(timezone.utc).isoformat(),
            name=name or self.name,
            details=dict(details or {}),
        )
        self._events.append(event)
        if len(self._events) > self.config.max_history_items:
            del self._events[: len(self._events) - self.config.max_history_items]
