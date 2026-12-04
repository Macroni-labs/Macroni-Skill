"""Permission enforcement and audit primitives for Macroni."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from threading import Lock
from uuid import uuid4

from .core import ConfigurationError, MacroniError


class ActionRisk(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class PermissionDecision(str, Enum):
    ALLOWED = "allowed"
    DENIED = "denied"
    APPROVAL_REQUIRED = "approval_required"


class PermissionDeniedError(MacroniError):
    """Raised when a desktop operation is not authorized."""


@dataclass(frozen=True)
class AuditEntry:
    sequence: int
    timestamp: str
    action: str
    risk: ActionRisk
    decision: PermissionDecision
    reason: str


@dataclass(frozen=True)
class ApprovalGrant:
    token: str
    action: str
    expires_at: datetime
    approved_by: str


class SecurityEngine:
    """In-process action authorization with one-time approval grants."""

    def __init__(
        self,
        *,
        allow_low_risk: bool = True,
        allow_medium_risk: bool = False,
        allow_high_risk: bool = False,
        max_audit_items: int = 1000,
    ) -> None:
        if isinstance(max_audit_items, bool) or not isinstance(max_audit_items, int):
            raise ConfigurationError("max_audit_items must be an integer")
        if max_audit_items < 1:
            raise ConfigurationError("max_audit_items must be positive")
        self.allow_low_risk = allow_low_risk
        self.allow_medium_risk = allow_medium_risk
        self.allow_high_risk = allow_high_risk
        self.max_audit_items = max_audit_items
        self._grants: dict[str, ApprovalGrant] = {}
        self._audit: list[AuditEntry] = []
        self._emergency_stopped = False
        self._lock = Lock()

    @property
    def emergency_stopped(self) -> bool:
        with self._lock:
            return self._emergency_stopped

    @property
    def audit(self) -> tuple[AuditEntry, ...]:
        with self._lock:
            return tuple(self._audit)

    def emergency_stop(self) -> None:
        with self._lock:
            self._emergency_stopped = True
            self._grants.clear()
            self._append_audit(
                "emergency_stop",
                ActionRisk.HIGH,
                PermissionDecision.DENIED,
                "emergency stop activated",
            )

    def reset_emergency_stop(self) -> None:
        with self._lock:
            self._emergency_stopped = False

    def grant(
        self,
        action: str,
        *,
        approved_by: str,
        expires_in_seconds: float = 300,
    ) -> ApprovalGrant:
        if not isinstance(action, str) or not action.strip():
            raise ConfigurationError("action must be a non-empty string")
        if not isinstance(approved_by, str) or not approved_by.strip():
            raise ConfigurationError("approved_by must identify the approving party")
        if (
            isinstance(expires_in_seconds, bool)
            or not isinstance(expires_in_seconds, (int, float))
            or expires_in_seconds <= 0
        ):
            raise ConfigurationError("expires_in_seconds must be positive")
        grant = ApprovalGrant(
            token=str(uuid4()),
            action=action.strip(),
            expires_at=datetime.now(timezone.utc)
            + timedelta(seconds=expires_in_seconds),
            approved_by=approved_by.strip(),
        )
        with self._lock:
            self._grants[grant.token] = grant
        return grant

    def revoke(self, token: str) -> bool:
        with self._lock:
            return self._grants.pop(token, None) is not None

    def authorize(
        self,
        action: str,
        risk: ActionRisk,
        *,
        approval_token: str | None = None,
    ) -> PermissionDecision:
        if not isinstance(action, str) or not action.strip():
            raise ConfigurationError("action must be a non-empty string")
        if not isinstance(risk, ActionRisk):
            raise ConfigurationError("risk must be an ActionRisk")

        with self._lock:
            if self._emergency_stopped:
                return self._deny(action, risk, "emergency stop is active")

            if risk == ActionRisk.LOW and self.allow_low_risk:
                return self._allow(action, risk)
            if risk == ActionRisk.MEDIUM and self.allow_medium_risk:
                return self._allow(action, risk)
            if risk == ActionRisk.HIGH and self.allow_high_risk:
                return self._allow(action, risk)

            grant = self._grants.get(approval_token) if approval_token else None
            if grant is not None:
                if grant.action != action:
                    return self._deny(action, risk, "approval was granted for another action")
                if grant.expires_at <= datetime.now(timezone.utc):
                    self._grants.pop(grant.token, None)
                    return self._deny(action, risk, "approval has expired")
                self._grants.pop(grant.token, None)
                return self._allow(action, risk)

            decision = PermissionDecision.APPROVAL_REQUIRED
            reason = "explicit approval is required"
            self._append_audit(action, risk, decision, reason)
            return decision

    def require_authorized(
        self,
        action: str,
        risk: ActionRisk,
        *,
        approval_token: str | None = None,
    ) -> None:
        decision = self.authorize(
            action, risk, approval_token=approval_token
        )
        if decision != PermissionDecision.ALLOWED:
            raise PermissionDeniedError(
                f"{action} is not authorized: {decision.value}"
            )

    def _allow(self, action: str, risk: ActionRisk) -> PermissionDecision:
        self._append_audit(action, risk, PermissionDecision.ALLOWED, "policy allows operation")
        return PermissionDecision.ALLOWED

    def _deny(
        self, action: str, risk: ActionRisk, reason: str
    ) -> PermissionDecision:
        self._append_audit(action, risk, PermissionDecision.DENIED, reason)
        return PermissionDecision.DENIED

    def _append_audit(
        self,
        action: str,
        risk: ActionRisk,
        decision: PermissionDecision,
        reason: str,
    ) -> None:
        entry = AuditEntry(
            sequence=len(self._audit) + 1,
            timestamp=datetime.now(timezone.utc).isoformat(),
            action=action,
            risk=risk,
            decision=decision,
            reason=reason,
        )
        self._audit.append(entry)
        if len(self._audit) > self.max_audit_items:
            del self._audit[: len(self._audit) - self.max_audit_items]
