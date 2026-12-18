"""Public Python SDK for local Macroni computer interaction."""

from __future__ import annotations

import math
import sys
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
    MacOSAccessibilityProvider,
    OpenCVUIDetector,
    OperationCancelledError,
    OperationTimeoutError,
    PendingApproval,
    PermissionDeniedError,
    ScreenInfo,
    SecurityEngine,
    StaleElementError,
    UnsupportedAccessibilityProvider,
    VisionEngine,
    default_state_directory,
    get_primary_screen_size,
)
from macro_recorder.autonomy import (
    ExecutionReport,
    Task,
    TaskExecutor,
    TaskPlanner,
    TaskStore,
)
from macro_recorder.vision import (
    ElementMatch,
    Observation,
    ScreenChange,
    TesseractOCRProvider,
    UIElement,
    VisionConfig,
)
from macro_recorder.workflows import (  # noqa: E402
    Workflow,
    WorkflowManager,
    WorkflowRun,
    WorkflowStore,
)

_Result = TypeVar("_Result")


@dataclass(frozen=True)
class MacroniOptions:
    """Options for an SDK client."""

    approval_database: str | None = None
    operation_timeout_seconds: float = 30.0
    ocr_provider: Any | None = None
    accessibility_provider: Any | None = None
    external_vision_provider: Any | None = None
    workflow_database: str | None = None
    vision_config: VisionConfig | None = None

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


class _Vision:
    def __init__(self, client: Macroni) -> None:
        self._client = client
        self._engine: VisionEngine | None = None

    @property
    def engine(self) -> VisionEngine:
        if self._engine is None:
            ocr = (
                self._client.config.ocr_provider
                if self._client.config.ocr_provider is not None
                else TesseractOCRProvider()
            )
            if self._client.config.accessibility_provider is not None:
                accessibility = self._client.config.accessibility_provider
            elif sys.platform == "darwin":
                accessibility = MacOSAccessibilityProvider()
            else:
                accessibility = UnsupportedAccessibilityProvider()
            self._engine = VisionEngine(
                self._client._controller,
                ocr=ocr,
                accessibility=accessibility,
                detector=OpenCVUIDetector(),
                external=self._client.config.external_vision_provider,
                config=self._client.config.vision_config,
            )
        return self._engine

    def observe(self) -> Observation:
        return self._client._perform(
            "observe_screen",
            ActionRisk.LOW,
            {},
            None,
            self.engine.observe,
        )

    def find_text(self, query: str, limit: int = 20) -> tuple[ElementMatch, ...]:
        return self._client._perform(
            "find_text",
            ActionRisk.LOW,
            {"query": query, "limit": limit},
            None,
            lambda: self.engine.find_text(query, limit),
        )

    def find_element(self, label: str, limit: int = 20) -> tuple[ElementMatch, ...]:
        return self._client._perform(
            "find_element",
            ActionRisk.LOW,
            {"label": label, "limit": limit},
            None,
            lambda: self.engine.find_element(label, limit),
        )

    def find_button(self, label: str, limit: int = 20) -> tuple[ElementMatch, ...]:
        return self._client._perform(
            "find_button",
            ActionRisk.LOW,
            {"label": label, "limit": limit},
            None,
            lambda: self.engine.find_button(label, limit),
        )

    def find_input_field(self, label: str = "", limit: int = 20) -> tuple[ElementMatch, ...]:
        return self._client._perform(
            "find_input_field",
            ActionRisk.LOW,
            {"label": label, "limit": limit},
            None,
            lambda: self.engine.find_input_field(label, limit),
        )

    def inspect_element(self, element_id: str) -> UIElement:
        return self._client._perform(
            "inspect_element",
            ActionRisk.LOW,
            {"element_id": element_id},
            None,
            lambda: self.engine.inspect_element(element_id),
        )

    def get_screen_changes(
        self,
        previous_observation_id: str | None = None,
    ) -> tuple[ScreenChange, ...]:
        return self._client._perform(
            "get_screen_changes",
            ActionRisk.LOW,
            {"previous_observation_id": previous_observation_id},
            None,
            lambda: self.engine.get_screen_changes(previous_observation_id),
        )

    def click_element(self, element_id: str, approval_token: str | None = None) -> UIElement:
        match = self.engine.resolve_click(element_id)
        element = match.element
        if "click" not in element.capabilities:
            raise ValueError("the resolved element does not support click interaction")
        parameters = {
            "element_id": element_id,
            "observation_id": match.observation.id,
            "screen_fingerprint": match.observation.fingerprint,
            "bounds": element.bounds.as_dict(),
            "center": {"x": element.center.x, "y": element.center.y},
            "element_type": element.type,
            "label": element.label,
            "source": element.source,
            "button": "left",
            "clicks": 1,
        }
        self._client._perform(
            "click_element",
            ActionRisk.MEDIUM,
            parameters,
            approval_token,
            lambda: self._click_verified(match),
        )
        return element

    def _click_verified(self, match: ElementMatch) -> None:
        fresh = self.engine.resolve_click(match.element.id)
        element = fresh.element
        if (
            fresh.observation.fingerprint != match.observation.fingerprint
            or element.bounds != match.element.bounds
            or element.label != match.element.label
            or element.type != match.element.type
            or element.source != match.element.source
        ):
            raise StaleElementError("element changed between approval and execution")
        self._client._controller.click(
            element.center.x,
            element.center.y,
            "left",
        )


class _Tasks:
    def __init__(self, client: Macroni) -> None:
        self._client = client
        self._store = TaskStore()
        self._planner = TaskPlanner(self._store)
        self._executor = TaskExecutor(client, self._store)

    def create(
        self,
        description: str,
        steps: list[dict[str, object]] | None = None,
    ) -> Task:
        self._client._ensure_open()
        return self._planner.create(description, steps)

    def plan(self, task_id: str) -> Task:
        self._client._ensure_open()
        return self._planner.plan(self._store.get(task_id))

    def execute(
        self,
        task_id: str,
        approval_tokens: dict[str, str | list[str]] | None = None,
    ) -> Task:
        self._client._ensure_open()
        return self._executor.execute(task_id, approval_tokens)

    def get(self, task_id: str) -> Task:
        self._client._ensure_open()
        return self._store.get(task_id)

    def pause(self, task_id: str) -> Task:
        self._client._ensure_open()
        return self._executor.pause(task_id)

    def resume(
        self,
        task_id: str,
        approval_tokens: dict[str, str | list[str]] | None = None,
    ) -> Task:
        self._client._ensure_open()
        return self._executor.resume(task_id, approval_tokens)

    def cancel(self, task_id: str) -> Task:
        self._client._ensure_open()
        return self._executor.cancel(task_id)

    def verify(self, task_id: str, step_id: str) -> dict[str, object]:
        self._client._ensure_open()
        return self._executor.verify(task_id, step_id)

    def report(self, task_id: str) -> ExecutionReport:
        self._client._ensure_open()
        return self._executor.report(task_id)


class _Workflows:
    """Persistent workflows. The database is opened lazily on first use."""

    def __init__(self, client: Macroni) -> None:
        self._client = client
        self._manager: WorkflowManager | None = None
        self._lock = RLock()

    def _mgr(self) -> WorkflowManager:
        self._client._ensure_open()
        with self._lock:
            if self._manager is None:
                tasks = self._client.tasks
                self._manager = WorkflowManager(
                    WorkflowStore(self._client.config.workflow_database),
                    tasks._executor,
                    tasks._planner,
                    tasks._store,
                )
            return self._manager

    def create(
        self,
        name: str,
        steps: list[dict[str, Any]],
        description: str = "",
        config: dict[str, Any] | None = None,
    ) -> Workflow:
        return self._mgr().create(name, steps, description, config)

    def save(
        self,
        name: str,
        steps: list[dict[str, Any]],
        description: str = "",
        config: dict[str, Any] | None = None,
    ) -> Workflow:
        return self._mgr().save(name, steps, description, config)

    def load(self, workflow: str) -> Workflow:
        return self._mgr().load(workflow)

    def update(
        self,
        workflow: str,
        *,
        name: str | None = None,
        description: str | None = None,
        steps: list[dict[str, Any]] | None = None,
        config: dict[str, Any] | None = None,
        expected_revision: int | None = None,
    ) -> Workflow:
        return self._mgr().update(
            workflow,
            name=name,
            description=description,
            steps=steps,
            config=config,
            expected_revision=expected_revision,
        )

    def delete(self, workflow: str, *, confirm: bool = False, delete_history: bool = False) -> None:
        self._mgr().delete(workflow, confirm=confirm, delete_history=delete_history)

    def run(
        self,
        workflow: str,
        approval_tokens: dict[str, str | list[str]] | None = None,
    ) -> WorkflowRun:
        return self._mgr().run(workflow, approval_tokens)

    def status(self, run_id: str) -> WorkflowRun:
        return self._mgr().status(run_id)

    def pause(self, run_id: str) -> WorkflowRun:
        return self._mgr().pause(run_id)

    def resume(
        self,
        run_id: str,
        approval_tokens: dict[str, str | list[str]] | None = None,
    ) -> WorkflowRun:
        return self._mgr().resume(run_id, approval_tokens)

    def cancel(self, run_id: str) -> WorkflowRun:
        return self._mgr().cancel(run_id)

    def history(self, workflow: str | None = None, limit: int = 50) -> tuple[WorkflowRun, ...]:
        return self._mgr().history(workflow, limit)

    def memory(self, workflow: str) -> dict[str, Any]:
        return self._mgr().memory(workflow)

    def clear_history(self, workflow: str | None = None, *, confirm: bool = False) -> int:
        return self._mgr().clear_history(workflow, confirm=confirm)

    def delete_run(self, run_id: str, *, confirm: bool = False) -> None:
        self._mgr().delete_run(run_id, confirm=confirm)

    def list(self, limit: int = 100) -> tuple[Workflow, ...]:
        return self._mgr().list(limit)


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
        self.vision = _Vision(self)
        self.tasks = _Tasks(self)
        self.workflows = _Workflows(self)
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


from .agent import Agent, AgentOptions  # noqa: E402
from .brain.loop import Brain, BrainConfig, RunResult  # noqa: E402
from .capture import Capturer  # noqa: F401,E402
from .capture import Frame as CaptureFrame  # noqa: E402
from .cli import main as cli_main  # noqa: E402
from .commands import Command, parse_all  # noqa: E402
from .config import Config, load_config  # noqa: E402
from .providers import create as create_provider  # noqa: E402
from .safety.gate import SafetyGate, Verdict, terminal_confirm  # noqa: E402

__all__ = [
    "Macroni",
    "MacroniOptions",
    "PermissionDeniedError",
    "ExecutionReport",
    "Task",
    "Workflow",
    "WorkflowRun",
    # Agent (LLM-driven brain) additions
    "Agent",
    "AgentOptions",
    "Brain",
    "BrainConfig",
    "RunResult",
    "Capturer",
    "CaptureFrame",
    "cli_main",
    "Command",
    "parse_all",
    "Config",
    "load_config",
    "create_provider",
    "SafetyGate",
    "Verdict",
    "terminal_confirm",
]
