"""Permission enforcement and audit primitives for Macroni."""

from __future__ import annotations

import hashlib
import json
import math
import os
import secrets
import sqlite3
import stat
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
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
    parameters_digest: str
    expires_at: datetime
    approved_by: str


@dataclass(frozen=True)
class PendingApproval:
    request_id: str
    action: str
    parameters: dict[str, object]
    expires_at: datetime


def _parameters_digest(parameters: dict[str, object] | None) -> str:
    if parameters is None:
        parameters = {}
    if not isinstance(parameters, dict):
        raise ConfigurationError("approval parameters must be an object")
    try:
        encoded = json.dumps(
            parameters, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ConfigurationError("approval parameters must contain JSON values") from exc
    if len(encoded) > 16 * 1024 * 1024:
        raise ConfigurationError("approval parameters exceed the 16 MiB limit")
    return hashlib.sha256(encoded).hexdigest()


def default_state_directory() -> Path:
    if state_dir := os.environ.get("MACRONI_STATE_DIR"):
        return Path(state_dir).expanduser()
    if os.name == "nt":
        root = os.environ.get("LOCALAPPDATA")
        return Path(root) / "Macroni" if root else Path.home() / "AppData" / "Local" / "Macroni"
    if os.uname().sysname == "Darwin":
        return Path.home() / "Library" / "Application Support" / "Macroni"
    return Path.home() / ".local" / "share" / "macroni"


class ApprovalStore:
    """Private local persistence for approvals granted by an interactive operator."""

    def __init__(self, path: str | Path | None = None) -> None:
        self.path = (
            Path(path) if path is not None else default_state_directory() / "approvals.sqlite3"
        )

    def _connect(self) -> sqlite3.Connection:
        if self.path.is_symlink():
            raise ConfigurationError("approval database must not be a symbolic link")
        if self.path.parent.is_symlink():
            raise ConfigurationError("approval database directory must not be a symbolic link")
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.path.is_symlink():
            raise ConfigurationError("approval database must not be a symbolic link")
        if self.path.parent.is_symlink():
            raise ConfigurationError("approval database directory must not be a symbolic link")
        if os.name != "nt":
            if self.path.parent.stat().st_mode & 0o077:
                raise ConfigurationError(
                    "approval database directory must not be accessible to group or other users"
                )
            if self.path.parent.stat().st_uid != os.geteuid():
                raise ConfigurationError(
                    "approval database directory must be owned by the current user"
                )
            if self.path.exists():
                file_stat = self.path.stat(follow_symlinks=False)
                if not stat.S_ISREG(file_stat.st_mode):
                    raise ConfigurationError("approval database must be a regular file")
                if file_stat.st_uid != os.geteuid():
                    raise ConfigurationError("approval database must be owned by the current user")
        connection = sqlite3.connect(self.path, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS approval_requests (
                request_id TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                parameters_json TEXT NOT NULL,
                parameters_digest TEXT NOT NULL,
                status TEXT NOT NULL,
                token TEXT UNIQUE,
                approved_by TEXT,
                expires_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE TABLE IF NOT EXISTS security_state (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS approval_audit (
                sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                action TEXT NOT NULL,
                risk TEXT NOT NULL,
                decision TEXT NOT NULL,
                reason TEXT NOT NULL
            )
            """
        )
        connection.commit()
        if os.name != "nt":
            self.path.chmod(stat.S_IRUSR | stat.S_IWUSR)
        return connection

    def emergency_stopped(self) -> bool:
        with closing(self._connect()) as connection:
            row = connection.execute(
                "SELECT value FROM security_state WHERE key='emergency_stopped'"
            ).fetchone()
        return row is not None and row["value"] == "1"

    def set_emergency_stopped(self, stopped: bool, *, record_audit: bool = True) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "INSERT INTO security_state (key, value) VALUES ('emergency_stopped', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                ("1" if stopped else "0",),
            )
            if stopped:
                connection.execute(
                    "DELETE FROM approval_requests WHERE status IN ('pending', 'approved')"
                )
            if record_audit:
                self._record_audit(
                    connection,
                    "emergency_stop" if stopped else "reset_emergency_stop",
                    ActionRisk.HIGH.value,
                    (
                        PermissionDecision.DENIED.value
                        if stopped
                        else PermissionDecision.ALLOWED.value
                    ),
                    "emergency stop activated" if stopped else "reset by local operator",
                )

    def record_audit(self, action: str, risk: str, decision: str, reason: str) -> None:
        with closing(self._connect()) as connection, connection:
            self._record_audit(connection, action, risk, decision, reason)

    def audit_log(self) -> tuple[dict[str, object], ...]:
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT sequence, timestamp, action, risk, decision, reason "
                "FROM approval_audit ORDER BY sequence"
            ).fetchall()
        return tuple(dict(row) for row in rows)

    @staticmethod
    def _record_audit(
        connection: sqlite3.Connection,
        action: str,
        risk: str,
        decision: str,
        reason: str,
    ) -> None:
        connection.execute(
            "INSERT INTO approval_audit (timestamp, action, risk, decision, reason) "
            "VALUES (?, ?, ?, ?, ?)",
            (datetime.now(timezone.utc).isoformat(), action, risk, decision, reason),
        )
        connection.execute(
            "DELETE FROM approval_audit WHERE sequence <= "
            "(SELECT COALESCE(MAX(sequence), 0) - 10000 FROM approval_audit)"
        )

    def request(
        self,
        action: str,
        parameters: dict[str, object],
        *,
        expires_in_seconds: float,
    ) -> PendingApproval:
        if not isinstance(action, str) or not action.strip():
            raise ConfigurationError("action must be a non-empty string")
        if (
            isinstance(expires_in_seconds, bool)
            or not isinstance(expires_in_seconds, (int, float))
            or not 0 < expires_in_seconds <= 3600
        ):
            raise ConfigurationError("expires_in_seconds must be between 0 and 3600")
        digest = _parameters_digest(parameters)
        expires_at = datetime.now(timezone.utc) + timedelta(seconds=expires_in_seconds)
        request_id = str(uuid4())
        with closing(self._connect()) as connection, connection:
            now = datetime.now(timezone.utc).isoformat()
            connection.execute(
                "UPDATE approval_requests SET status='expired' "
                "WHERE status='pending' AND expires_at <= ?",
                (now,),
            )
            connection.execute(
                "DELETE FROM approval_requests WHERE status != 'pending' AND expires_at <= ?",
                (now,),
            )
            pending_count = connection.execute(
                "SELECT COUNT(*) FROM approval_requests WHERE status='pending'"
            ).fetchone()[0]
            if pending_count >= 100:
                raise ConfigurationError("too many pending local approval requests")
            connection.execute(
                """
                INSERT INTO approval_requests
                    (request_id, action, parameters_json, parameters_digest, status, expires_at)
                VALUES (?, ?, ?, ?, 'pending', ?)
                """,
                (
                    request_id,
                    action.strip(),
                    json.dumps(parameters, sort_keys=True, separators=(",", ":")),
                    digest,
                    expires_at.isoformat(),
                ),
            )
        return PendingApproval(request_id, action.strip(), parameters, expires_at)

    def list_pending(self) -> tuple[PendingApproval, ...]:
        now = datetime.now(timezone.utc)
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "UPDATE approval_requests SET status='expired' "
                "WHERE status='pending' AND expires_at <= ?",
                (now.isoformat(),),
            )
            connection.execute(
                "DELETE FROM approval_requests WHERE status != 'pending' AND expires_at <= ?",
                (now.isoformat(),),
            )
            rows = connection.execute(
                "SELECT request_id, action, parameters_json, expires_at "
                "FROM approval_requests WHERE status='pending' ORDER BY expires_at"
            ).fetchall()
        return tuple(
            PendingApproval(
                row["request_id"],
                row["action"],
                json.loads(row["parameters_json"]),
                datetime.fromisoformat(row["expires_at"]),
            )
            for row in rows
        )

    def approve(self, request_id: str, *, approved_by: str, expires_in_seconds: float) -> str:
        if not isinstance(approved_by, str) or not approved_by.strip():
            raise ConfigurationError("approved_by must identify the approving operator")
        if (
            isinstance(expires_in_seconds, bool)
            or not isinstance(expires_in_seconds, (int, float))
            or not math.isfinite(expires_in_seconds)
            or expires_in_seconds <= 0
        ):
            raise ConfigurationError("expires_in_seconds must be positive")
        token = secrets.token_urlsafe(32)
        now = datetime.now(timezone.utc)
        expires_at = now + timedelta(seconds=min(expires_in_seconds, 300))
        expired = False
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT status, expires_at, action FROM approval_requests WHERE request_id=?",
                (request_id,),
            ).fetchone()
            if row is None or row["status"] != "pending":
                raise PermissionDeniedError("approval request is missing or no longer pending")
            if datetime.fromisoformat(row["expires_at"]) <= now:
                connection.execute(
                    "DELETE FROM approval_requests WHERE request_id=?",
                    (request_id,),
                )
                expired = True
            else:
                connection.execute(
                    "UPDATE approval_requests SET status='approved', token=?, approved_by=?, "
                    "expires_at=? WHERE request_id=?",
                    (token, approved_by.strip(), expires_at.isoformat(), request_id),
                )
                self._record_audit(
                    connection,
                    row["action"],
                    "operator",
                    PermissionDecision.ALLOWED.value,
                    "approved by local operator",
                )
        if expired:
            raise PermissionDeniedError("approval request has expired")
        return token

    def deny(self, request_id: str) -> None:
        with closing(self._connect()) as connection, connection:
            row = connection.execute(
                "SELECT action FROM approval_requests WHERE request_id=? AND status='pending'",
                (request_id,),
            ).fetchone()
            cursor = connection.execute(
                "DELETE FROM approval_requests WHERE request_id=? AND status='pending'",
                (request_id,),
            )
            if cursor.rowcount != 1:
                raise PermissionDeniedError("approval request is missing or no longer pending")
            self._record_audit(
                connection,
                row["action"],
                "operator",
                PermissionDecision.DENIED.value,
                "denied by local operator",
            )

    def consume(self, token: str, action: str, parameters: dict[str, object]) -> bool | None:
        digest = _parameters_digest(parameters)
        now = datetime.now(timezone.utc)
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT request_id, action, parameters_digest, expires_at "
                "FROM approval_requests WHERE token=? AND status='approved'",
                (token,),
            ).fetchone()
            if row is None:
                return None
            if datetime.fromisoformat(row["expires_at"]) <= now:
                connection.execute(
                    "DELETE FROM approval_requests WHERE request_id=?",
                    (row["request_id"],),
                )
                return False
            if row["action"] != action or row["parameters_digest"] != digest:
                return False
            connection.execute(
                "DELETE FROM approval_requests WHERE request_id=?",
                (row["request_id"],),
            )
            return True


class SecurityEngine:
    """In-process action authorization with one-time approval grants."""

    def __init__(
        self,
        *,
        allow_low_risk: bool = True,
        allow_medium_risk: bool = False,
        allow_high_risk: bool = False,
        max_audit_items: int = 1000,
        approval_store: ApprovalStore | None = None,
    ) -> None:
        if any(
            not isinstance(value, bool)
            for value in (allow_low_risk, allow_medium_risk, allow_high_risk)
        ):
            raise ConfigurationError("risk policy settings must be booleans")
        if isinstance(max_audit_items, bool) or not isinstance(max_audit_items, int):
            raise ConfigurationError("max_audit_items must be an integer")
        if max_audit_items < 1:
            raise ConfigurationError("max_audit_items must be positive")
        self.allow_low_risk = allow_low_risk
        self.allow_medium_risk = allow_medium_risk
        if allow_high_risk:
            raise ConfigurationError("high-risk actions cannot be automatically allowed")
        self.allow_high_risk = False
        self.max_audit_items = max_audit_items
        self.approval_store = approval_store
        self._audit: list[AuditEntry] = []
        self._emergency_stopped = False
        self._lock = Lock()

    @property
    def emergency_stopped(self) -> bool:
        with self._lock:
            if self.approval_store is None:
                return self._emergency_stopped
            persisted = self.approval_store.emergency_stopped()
            if not persisted:
                self._emergency_stopped = False
            return self._emergency_stopped or persisted

    @property
    def audit(self) -> tuple[AuditEntry, ...]:
        with self._lock:
            return tuple(self._audit)

    def emergency_stop(self) -> None:
        with self._lock:
            self._emergency_stopped = True
            if self.approval_store is not None:
                self.approval_store.set_emergency_stopped(True, record_audit=False)
            self._append_audit(
                "emergency_stop",
                ActionRisk.HIGH,
                PermissionDecision.DENIED,
                "emergency stop activated",
            )

    def reset_emergency_stop(self) -> None:
        with self._lock:
            self._emergency_stopped = False
            if self.approval_store is not None:
                self.approval_store.set_emergency_stopped(False, record_audit=False)
            self._append_audit(
                "reset_emergency_stop",
                ActionRisk.HIGH,
                PermissionDecision.ALLOWED,
                "reset by local operator",
            )

    def request_approval(
        self,
        action: str,
        parameters: dict[str, object],
        *,
        expires_in_seconds: float = 300,
    ) -> PendingApproval:
        if self.approval_store is None:
            raise ConfigurationError("local approval storage is not configured")
        if not isinstance(action, str) or not action.strip():
            raise ConfigurationError("action must be a non-empty string")
        if (
            isinstance(expires_in_seconds, bool)
            or not isinstance(expires_in_seconds, (int, float))
            or not 0 < expires_in_seconds <= 3600
        ):
            raise ConfigurationError("expires_in_seconds must be between 0 and 3600")
        if self.emergency_stopped:
            raise PermissionDeniedError("emergency stop is active")
        request = self.approval_store.request(
            action.strip(), parameters, expires_in_seconds=expires_in_seconds
        )
        risk = ActionRisk.HIGH if action in {"drag", "press_key", "hotkey"} else ActionRisk.MEDIUM
        with self._lock:
            self._append_audit(
                action.strip(),
                risk,
                PermissionDecision.APPROVAL_REQUIRED,
                f"local approval requested: {request.request_id}",
            )
        return request

    def authorize(
        self,
        action: str,
        risk: ActionRisk,
        *,
        approval_token: str | None = None,
        parameters: dict[str, object] | None = None,
    ) -> PermissionDecision:
        if not isinstance(action, str) or not action.strip():
            raise ConfigurationError("action must be a non-empty string")
        if not isinstance(risk, ActionRisk):
            raise ConfigurationError("risk must be an ActionRisk")

        with self._lock:
            persisted_stop = (
                self.approval_store.emergency_stopped()
                if self.approval_store is not None
                else False
            )
            if self.approval_store is not None and not persisted_stop:
                self._emergency_stopped = False
            if self._emergency_stopped or persisted_stop:
                return self._deny(action, risk, "emergency stop is active")

            if risk == ActionRisk.LOW and self.allow_low_risk:
                return self._allow(action, risk)
            if risk == ActionRisk.MEDIUM and self.allow_medium_risk:
                return self._allow(action, risk)
            if risk == ActionRisk.HIGH and self.allow_high_risk:
                return self._allow(action, risk)

            if approval_token and self.approval_store is not None:
                consumed = self.approval_store.consume(approval_token, action, parameters or {})
                if consumed is True:
                    return self._allow(action, risk)
                if consumed is False:
                    return self._deny(
                        action, risk, "approval is expired or parameters do not match"
                    )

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
        parameters: dict[str, object] | None = None,
    ) -> None:
        decision = self.authorize(
            action, risk, approval_token=approval_token, parameters=parameters
        )
        if decision != PermissionDecision.ALLOWED:
            raise PermissionDeniedError(f"{action} is not authorized: {decision.value}")

    def _allow(self, action: str, risk: ActionRisk) -> PermissionDecision:
        self._append_audit(action, risk, PermissionDecision.ALLOWED, "policy allows operation")
        return PermissionDecision.ALLOWED

    def _deny(self, action: str, risk: ActionRisk, reason: str) -> PermissionDecision:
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
        if self.approval_store is not None:
            self.approval_store.record_audit(action, risk.value, decision.value, reason)
