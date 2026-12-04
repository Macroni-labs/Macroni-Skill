"""Macroni: record clicks and keys on a Mac and replay them, even after a window moves."""
from .core import (
    ConfigurationError,
    ExecutionLifecycle,
    ExecutionState,
    MacroniConfig,
    MacroniError,
    OperationCancelledError,
    OperationTimeoutError,
)
from .computer import ComputerController, ScreenInfo
from .security import (
    ActionRisk,
    ApprovalGrant,
    AuditEntry,
    PermissionDecision,
    PermissionDeniedError,
    SecurityEngine,
)

__version__ = "1.0.0"

__all__ = [
    "ConfigurationError",
    "ExecutionLifecycle",
    "ExecutionState",
    "MacroniConfig",
    "MacroniError",
    "OperationCancelledError",
    "OperationTimeoutError",
    "ComputerController",
    "ScreenInfo",
    "ActionRisk",
    "ApprovalGrant",
    "AuditEntry",
    "PermissionDecision",
    "PermissionDeniedError",
    "SecurityEngine",
]
