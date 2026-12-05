"""Public Python SDK for local Macroni computer interaction."""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from threading import RLock
from typing import Any, TypeVar

from PIL import Image

from macro_recorder import (
    ActionRisk,
    ApprovalStore,
    ComputerController,
    OperationCancelledError,
    OperationTimeoutError,
    PendingApproval,
    PermissionDeniedError,
    ScreenInfo,
    SecurityEngine,
    default_state_directory,
    get_primary_screen_size,
)

_Result = TypeVar("_Result")


@dataclass(frozen=True)
class MacroniOptions:
    """Options for an SDK client."""

    approval_database: str | None = None
    operation_timeout_seconds: float = 30.0

    def __post_init__(self) -> None:
        if (
            isinstance(self.operation_timeout_seconds, bool)
            or not isinstance(self.operation_timeout_seconds, (int, float))
            or not math.isfinite(self.operation_timeout_seconds)
            or self.operation_timeout_seconds <= 0
        ):
            raise ValueError("operation_timeout_seconds must be a positive finite number")


class _Screen:
    def __init__(self, client: Macroni) -> None:
        self._client = client

    def capture(self) -> Image.Image:
        return self._client._perform(
            "capture_screen",
            ActionRisk.LOW,
            {},
            None,
            lambda: self._client._controller.screenshot(),
        )

    def get_info(self) -> ScreenInfo:
        return self._client._perform(
            "get_screen_info",
            ActionRisk.LOW,
            {},
            None,
            lambda: self._client._controller.screen,
        )


class _Mouse:
    def __init__(self, client: Macroni) -> None:
        self._client = client

    def click(
        self, x: float, y: float, button: str = "left", approval_token: str | None = None
    ) -> None:
        self._client._controller.validate_click(x, y, button)
        self._client._perform(
            "click",
            ActionRisk.MEDIUM,
            {"x": x, "y": y, "button": button, "clicks": 1},
            approval_token,
            lambda: self._client._controller.click(x, y, button),
        )

    def double_click(self, x: float, y: float, approval_token: str | None = None) -> None:
        self._client._controller.validate_click(x, y, clicks=2)
        self._client._perform(
            "click",
            ActionRisk.MEDIUM,
            {"x": x, "y": y, "button": "left", "clicks": 2},
            approval_token,
            lambda: self._client._controller.click(x, y, clicks=2),
        )

    def right_click(self, x: float, y: float, approval_token: str | None = None) -> None:
        self.click(x, y, "right", approval_token)

    def move(self, x: float, y: float, approval_token: str | None = None) -> None:
        self._client._controller.validate_coordinate(x, y)
        self._client._perform(
            "move_mouse",
            ActionRisk.MEDIUM,
            {"x": x, "y": y},
            approval_token,
            lambda: self._client._controller.move_mouse(x, y),
        )

    def drag(
        self,
        start_x: float,
        start_y: float,
        end_x: float,
        end_y: float,
        approval_token: str | None = None,
    ) -> None:
        self._client._controller.validate_drag(start_x, start_y, end_x, end_y)
        parameters = {
            "start_x": start_x,
            "start_y": start_y,
            "end_x": end_x,
            "end_y": end_y,
        }
        self._client._perform(
            "drag",
            ActionRisk.HIGH,
            parameters,
            approval_token,
            lambda: self._client._controller.drag(start_x, start_y, end_x, end_y),
        )

    def scroll(
        self,
        x: float,
        y: float,
        dx: float,
        dy: float,
        approval_token: str | None = None,
    ) -> None:
        self._client._controller.validate_scroll(x, y, dx, dy)
        parameters = {"x": x, "y": y, "dx": dx, "dy": dy}
        self._client._perform(
            "scroll",
            ActionRisk.MEDIUM,
            parameters,
            approval_token,
            lambda: self._client._controller.scroll(x, y, dx, dy),
        )


class _Keyboard:
    def __init__(self, client: Macroni) -> None:
        self._client = client

    def type_text(self, text: str, approval_token: str | None = None) -> int:
        if not isinstance(text, str):
            raise ValueError("text must be a string")
        return self._client._perform(
            "type_text",
            ActionRisk.MEDIUM,
            {"text": text},
            approval_token,
            lambda: self._client._controller.type_text(text),
        )

    def press_key(self, key: str, approval_token: str | None = None) -> None:
        self._client._controller.validate_key(key)
        self._client._perform(
            "press_key",
            ActionRisk.HIGH,
            {"key": key},
            approval_token,
            lambda: self._client._controller.press_key(key),
        )

    def hotkey(self, keys: tuple[str, ...], approval_token: str | None = None) -> None:
        self._client._controller.validate_hotkey(keys)
        self._client._perform(
            "hotkey",
            ActionRisk.HIGH,
            {"keys": list(keys)},
            approval_token,
            lambda: self._client._controller.hotkey(keys),
        )


class _Windows:
    def __init__(self, client: Macroni) -> None:
        self._client = client

    def get_active(self) -> str:
        return self._client._perform(
            "get_active_window",
            ActionRisk.LOW,
            {},
            None,
            lambda: self._client._controller.front_app(),
        )


class Macroni:
    """Context-managed typed access to supported Macroni desktop operations.

    Supply a controller for tests or custom integrations. The default controller
    lazily loads the current operating-system backend when first used.
    """

    def __init__(
        self,
        *,
        controller: ComputerController | None = None,
        backend: Any | None = None,
        screen_size: tuple[int, int] | None = None,
        security: SecurityEngine | None = None,
        config: MacroniOptions | None = None,
    ) -> None:
        if controller is not None and (backend is not None or screen_size is not None):
            raise ValueError("provide either controller or backend/screen_size")
        self.__controller: ComputerController | None = None
        self.config = config or MacroniOptions()
        self._controller = controller
        self._backend = backend
        self._screen_size = screen_size
        store = (
            ApprovalStore(self.config.approval_database)
            if self.config.approval_database is not None
            else ApprovalStore(default_state_directory() / "approvals.sqlite3")
        )
        self._security = security if security is not None else SecurityEngine(approval_store=store)
        self.screen = _Screen(self)
        self.mouse = _Mouse(self)
        self.keyboard = _Keyboard(self)
        self.windows = _Windows(self)
        self._closed = False
        self._desktop_lock = RLock()

    def __enter__(self) -> Macroni:
        self._ensure_open()
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        self.close()

    def close(self) -> None:
        with self._desktop_lock:
            self._closed = True

    def _ensure_open(self) -> None:
        if self._closed:
            raise RuntimeError("Macroni client is closed")

    @property
    def _controller(self) -> ComputerController:
        self._ensure_open()
        if self.__controller is None:
            if self._backend is None:
                from macro_recorder import osapi

                self._backend = osapi
            if self._screen_size is None:
                self._screen_size = get_primary_screen_size()
            self.__controller = ComputerController(self._backend, self._screen_size)
        return self.__controller

    @_controller.setter
    def _controller(self, value: ComputerController | None) -> None:
        self.__controller = value

    def _perform(
        self,
        action: str,
        risk: ActionRisk,
        parameters: Mapping[str, object],
        approval_token: str | None,
        operation: Callable[[], _Result],
    ) -> _Result:
        with self._desktop_lock:
            self._ensure_open()
            self._security.require_authorized(
                action,
                risk,
                approval_token=approval_token,
                parameters=dict(parameters),
            )
            started = time.monotonic()
            result = operation()
            elapsed = time.monotonic() - started
            if self._security.emergency_stopped:
                raise OperationCancelledError("operation cancelled by emergency stop")
            if elapsed > self.config.operation_timeout_seconds:
                raise OperationTimeoutError(
                    f"operation exceeded {self.config.operation_timeout_seconds:g} seconds"
                )
            return result

    def request_approval(
        self,
        action: str,
        parameters: dict[str, object],
        *,
        expires_in_seconds: float = 300,
    ) -> PendingApproval:
        with self._desktop_lock:
            self._ensure_open()
            return self._security.request_approval(
                action, parameters, expires_in_seconds=expires_in_seconds
            )

    def get_permissions(self) -> dict[str, object]:
        self._ensure_open()
        return {
            "allow_low_risk": self._security.allow_low_risk,
            "allow_medium_risk": self._security.allow_medium_risk,
            "allow_high_risk": self._security.allow_high_risk,
            "emergency_stopped": self._security.emergency_stopped,
            "approval_method": "interactive macroni-approve command",
        }

    def get_audit_log(self) -> tuple[dict[str, object], ...]:
        self._ensure_open()
        if self._security.approval_store is not None:
            return self._security.approval_store.audit_log()
        return tuple(
            {
                "sequence": entry.sequence,
                "timestamp": entry.timestamp,
                "action": entry.action,
                "risk": entry.risk.value,
                "decision": entry.decision.value,
                "reason": entry.reason,
            }
            for entry in self._security.audit
        )

    def emergency_stop(self) -> None:
        with self._desktop_lock:
            self._ensure_open()
            self._security.emergency_stop()


__all__ = ["Macroni", "MacroniOptions", "PermissionDeniedError"]
