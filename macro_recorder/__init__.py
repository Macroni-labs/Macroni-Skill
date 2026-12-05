"""Macroni: record clicks and keys on a Mac and replay them, even after a window moves."""

from .computer import ComputerController, ScreenInfo, get_primary_screen_size
from .core import (
    ConfigurationError,
    ExecutionLifecycle,
    ExecutionState,
    MacroniConfig,
    MacroniError,
    OperationCancelledError,
    OperationTimeoutError,
    UnsupportedOperationError,
)
from .security import (
    ActionRisk,
    ApprovalGrant,
    ApprovalStore,
    AuditEntry,
    PendingApproval,
    PermissionDecision,
    PermissionDeniedError,
    SecurityEngine,
    default_state_directory,
)

__version__ = "0.1.0"

__all__ = [
    "ConfigurationError",
    "ExecutionLifecycle",
    "ExecutionState",
    "MacroniConfig",
    "MacroniError",
    "OperationCancelledError",
    "OperationTimeoutError",
    "UnsupportedOperationError",
    "ComputerController",
    "ScreenInfo",
    "get_primary_screen_size",
    "ActionRisk",
    "ApprovalGrant",
    "ApprovalStore",
    "AuditEntry",
    "PendingApproval",
    "PermissionDecision",
    "PermissionDeniedError",
    "SecurityEngine",
    "default_state_directory",
]
