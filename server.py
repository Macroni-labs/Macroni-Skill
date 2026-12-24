"""MCP stdio server for Macroni's screen, input, security, and diagnostics tools."""

import argparse
import base64
import binascii
import io
import logging
import math
import os
import sys
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from threading import RLock
from typing import Literal, TypeAlias, TypeVar, cast

from typing_extensions import TypedDict

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image, UnidentifiedImageError

from macro_recorder import (
    ActionRisk,
    ApprovalStore,
    ComputerController,
    MacroniError,
    OperationCancelledError,
    OperationTimeoutError,
    SecurityEngine,
    default_state_directory,
    get_primary_screen_size,
    matching,
    osapi,
)
from macro_recorder.autonomy import (
    ExecutionReport,
    Task,
    TaskExecutor,
    TaskPlanner,
    TaskStore,
)
from macro_recorder.diagnostics import diagnostics_as_dict
from macro_recorder.vision import (
    MacOSAccessibilityProvider,
    Observation,
    StaleElementError,
    TesseractOCRProvider,
    UIElement,
    UnsupportedAccessibilityProvider,
    VisionEngine,
)
from macro_recorder.workflows import (
    WorkflowManager,
    WorkflowRun,
    WorkflowStore,
)

mcp = MCPServer(
    "macroni-agent-tool",
    version="0.2.0",
    instructions=(
        "Screen tools capture the primary display and report logical dimensions. "
        "Mouse and keyboard tools perform supported local input. Screen observations "
        "are low risk; input requires a one-time, parameter-bound local operator "
        "approval by default. Agents cannot approve requests or reset the emergency "
        "stop. Use get_permissions, request_approval, get_audit_log, emergency_stop, "
        "and doctor for security and diagnostics. Workflow tools save reusable step lists; "
        "running one executes it through the same approval-gated task engine."
    ),
)
_security = SecurityEngine(
    approval_store=ApprovalStore(default_state_directory() / "approvals.sqlite3")
)
_logger = logging.getLogger("macroni.mcp")
_desktop_lock = RLock()
_Result = TypeVar("_Result")
_vision_engine: VisionEngine | None = None
_task_store = TaskStore()
_task_planner = TaskPlanner(_task_store)
_task_executor: TaskExecutor | None = None
_workflow_manager: WorkflowManager | None = None


def _operation_timeout_seconds() -> float:
    raw = os.environ.get("MACRONI_OPERATION_TIMEOUT_SECONDS", "30")
    try:
        value = float(raw)
    except (TypeError, ValueError) as exc:
        raise RuntimeError("MACRONI_OPERATION_TIMEOUT_SECONDS must be a positive number") from exc
    if not math.isfinite(value) or value <= 0:
        raise RuntimeError("MACRONI_OPERATION_TIMEOUT_SECONDS must be a positive finite number")
    return value


class CaptureScreenOutput(TypedDict):
    mime_type: str
    data: str


class ScreenInfoOutput(TypedDict):
    width: int
    height: int
    coordinate_system: str
    display: str


class MatchOutput(TypedDict):
    found: Literal[True]
    x: float
    y: float


class NoMatchOutput(TypedDict):
    found: Literal[False]


MatchResult: TypeAlias = MatchOutput | NoMatchOutput


class FoundAndClickOutput(TypedDict):
    found: Literal[True]
    clicked: bool
    x: float
    y: float


FindAndClickOutput: TypeAlias = FoundAndClickOutput | NoMatchOutput


class ClickOutput(TypedDict):
    clicked: bool
    x: float
    y: float
    clicks: int


class RightClickOutput(TypedDict):
    clicked: bool
    x: float
    y: float
    button: str


class MoveOutput(TypedDict):
    moved: bool
    x: float
    y: float


class DragOutput(TypedDict):
    dragged: bool


class ScrollOutput(TypedDict):
    scrolled: bool
    dx: float
    dy: float


class PressKeyOutput(TypedDict):
    pressed: str


class HotkeyOutput(TypedDict):
    pressed: list[str]


class WindowOutput(TypedDict):
    active_window: str
    available: bool


class PermissionsOutput(TypedDict):
    allow_low_risk: bool
    allow_medium_risk: bool
    allow_high_risk: bool
    emergency_stopped: bool
    approval_method: str
    approve_action_available_to_agent: bool


class ApprovalRequestOutput(TypedDict):
    request_id: str
    action: str
    expires_at: str
    approval_command: str


class AuditEntryOutput(TypedDict):
    sequence: int
    timestamp: str
    action: str
    risk: str
    decision: str
    reason: str


class AuditOutput(TypedDict):
    entries: list[AuditEntryOutput]


class DiagnosticOutput(TypedDict):
    name: str
    status: str
    detail: str


class DoctorOutput(TypedDict):
    diagnostics: list[DiagnosticOutput]


class EmergencyStopOutput(TypedDict):
    stopped: bool


class TextRegionOutput(TypedDict):
    text: str
    bounds: dict[str, float]
    confidence: float


class ElementOutput(TypedDict):
    id: str
    type: str
    label: str
    bounds: dict[str, float]
    center: dict[str, float]
    confidence: float
    source: str
    capabilities: list[str]
    description: str


class ObservationOutput(TypedDict):
    id: str
    timestamp: str
    fingerprint: str
    screen: dict[str, object]
    elements: list[ElementOutput]
    text: list[TextRegionOutput]
    source_status: list[str]


class ElementMatchOutput(TypedDict):
    element: ElementOutput
    observation_id: str
    ambiguous: bool


class ChangeOutput(TypedDict):
    kind: str
    bounds: dict[str, float]
    confidence: float
    summary: str


_MAX_REFERENCE_IMAGE_BYTES = 10 * 1024 * 1024
_MAX_REFERENCE_IMAGE_PIXELS = 20_000_000
_BUTTONS = ("left", "right", "middle")


def _screen_size() -> tuple[int, int]:
    """Logical screen size in the same coordinate space clicks use (not raw pixels --
    matters on a Retina Mac or a scaled Windows display). Reuses the exact approach
    the main Macroni app already uses: a throwaway Tk root, just to ask the size."""
    return get_primary_screen_size()


def _b64_to_image(b64_png: str) -> Image.Image:
    """Decode a bounded, well-formed reference image."""
    if not isinstance(b64_png, str) or not b64_png:
        raise ValueError("reference_image_base64 must be a non-empty base64 string")
    if len(b64_png) > ((_MAX_REFERENCE_IMAGE_BYTES + 2) // 3) * 4:
        raise ValueError("reference image exceeds the 10 MiB size limit")
    try:
        image_bytes = base64.b64decode(b64_png, validate=True)
        if len(image_bytes) > _MAX_REFERENCE_IMAGE_BYTES:
            raise ValueError("reference image exceeds the 10 MiB size limit")
        with Image.open(io.BytesIO(image_bytes)) as image:
            if image.width * image.height > _MAX_REFERENCE_IMAGE_PIXELS:
                raise ValueError("reference image exceeds the 20 megapixel limit")
            image.verify()
        with Image.open(io.BytesIO(image_bytes)) as image:
            return image.convert("RGB")
    except (binascii.Error, UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise ValueError("reference_image_base64 must contain a valid supported image") from exc


def _image_to_b64(img: Image.Image, fmt: str = "PNG") -> str:
    buf = io.BytesIO()
    img.save(buf, fmt)
    return base64.b64encode(buf.getvalue()).decode()


def _validate_click(x: float, y: float, button: str, width: int, height: int) -> None:
    if button not in _BUTTONS:
        raise ValueError("button must be one of: left, right, middle")
    if (
        isinstance(x, bool)
        or isinstance(y, bool)
        or not isinstance(x, (int, float))
        or not isinstance(y, (int, float))
    ):
        raise ValueError("x and y must be numeric screen coordinates")
    if (isinstance(x, float) and not math.isfinite(x)) or (
        isinstance(y, float) and not math.isfinite(y)
    ):
        raise ValueError("x and y must be finite screen coordinates")
    if not (0 <= x < width and 0 <= y < height):
        raise ValueError(f"coordinates must satisfy 0 <= x < {width} and 0 <= y < {height}")


def _computer_controller() -> ComputerController:
    return ComputerController(osapi, _screen_size())


def _execute_action(
    action: str,
    risk: ActionRisk,
    parameters: Mapping[str, object],
    approval_token: str | None,
    operation: Callable[[], _Result],
) -> _Result:
    with _desktop_lock:
        try:
            _security.require_authorized(
                action,
                risk,
                approval_token=approval_token,
                parameters=dict(parameters),
            )
            started = time.monotonic()
            result = operation()
            elapsed = time.monotonic() - started
            if _security.emergency_stopped:
                raise OperationCancelledError("operation cancelled by emergency stop")
            timeout = _operation_timeout_seconds()
            if elapsed > timeout:
                raise OperationTimeoutError(f"operation exceeded {timeout:g} seconds")
            return result
        except (MacroniError, ValueError, OSError) as exc:
            _logger.warning("MCP action %s failed (%s)", action, type(exc).__name__)
            raise ToolError(str(exc)) from exc


def _validate_desktop_input(action: str, validate: Callable[[], object]) -> None:
    try:
        validate()
    except (MacroniError, ValueError, OSError) as exc:
        _logger.info("MCP action %s rejected input (%s)", action, type(exc).__name__)
        raise ToolError(str(exc)) from exc


def _get_vision_engine() -> VisionEngine:
    global _vision_engine
    if _vision_engine is None:
        accessibility = (
            MacOSAccessibilityProvider()
            if sys.platform == "darwin"
            else UnsupportedAccessibilityProvider()
        )
        _vision_engine = VisionEngine(
            _computer_controller(),
            ocr=TesseractOCRProvider(),
            accessibility=accessibility,
        )
    return _vision_engine


def _get_task_executor() -> TaskExecutor:
    global _task_executor
    if _task_executor is None:
        from macroni import Macroni

        _task_executor = TaskExecutor(
            Macroni(controller=_computer_controller(), security=_security),
            _task_store,
        )
    return _task_executor


def _get_workflow_manager() -> WorkflowManager:
    global _workflow_manager
    if _workflow_manager is None:
        _workflow_manager = WorkflowManager(
            WorkflowStore(),
            _get_task_executor(),
            _task_planner,
            _task_store,
        )
    return _workflow_manager


def _workflow_tool(call: Callable[[WorkflowManager], _Result]) -> _Result:
    """Run a workflow operation, converting expected failures to tool errors."""
    try:
        return call(_get_workflow_manager())
    except KeyError as exc:
        raise ToolError(str(exc.args[0]) if exc.args else "not found") from exc
    except (ValueError, RuntimeError) as exc:
        raise ToolError(str(exc)) from exc


def _run_output(run: WorkflowRun) -> dict[str, object]:
    return cast(dict[str, object], run.to_dict())


def _task_output(task: Task) -> dict[str, object]:
    return {
        "id": task.id,
        "description": task.description,
        "state": task.state.value,
        "current_step_id": task.current_step_id,
        "created_at": task.created_at,
        "updated_at": task.updated_at,
        "started_at": task.started_at,
        "finished_at": task.finished_at,
        "retry_count": task.retry_count,
        "error": task.error,
        "steps": [
            {
                "id": step.id,
                "action": step.action,
                "parameters": step.parameters,
                "dependencies": list(step.dependencies),
                "condition": step.condition,
                "expected_outcome": step.expected_outcome,
                "state": step.state.value,
                "retry_count": step.retry_count,
                "result": step.result,
                "error": step.error,
            }
            for step in task.steps
        ],
        "verification_results": task.verification_results,
    }


def _report_output(report: ExecutionReport) -> dict[str, object]:
    return {
        "task_id": report.task_id,
        "status": report.status.value,
        "total_steps": report.total_steps,
        "completed_steps": report.completed_steps,
        "failed_steps": report.failed_steps,
        "skipped_steps": report.skipped_steps,
        "retry_count": report.retry_count,
        "verification_results": list(report.verification_results),
        "duration_seconds": report.duration_seconds,
        "failure": report.failure,
    }


def _element_output(element: UIElement) -> ElementOutput:
    return {
        "id": element.id,
        "type": element.type,
        "label": element.label,
        "bounds": element.bounds.as_dict(),
        "center": {"x": element.center.x, "y": element.center.y},
        "confidence": element.confidence,
        "source": element.source,
        "capabilities": list(element.capabilities),
        "description": element.description,
    }


def _observation_output(observation: Observation) -> ObservationOutput:
    return {
        "id": observation.id,
        "timestamp": observation.timestamp,
        "fingerprint": observation.fingerprint,
        "screen": {
            "logical_width": observation.screen.logical_width,
            "logical_height": observation.screen.logical_height,
            "pixel_width": observation.screen.pixel_width,
            "pixel_height": observation.screen.pixel_height,
            "scale_x": observation.screen.scale_x,
            "scale_y": observation.screen.scale_y,
            "display": observation.screen.display,
        },
        "elements": [_element_output(element) for element in observation.elements],
        "text": [
            {
                "text": region.text,
                "bounds": region.bounds.as_dict(),
                "confidence": region.confidence,
            }
            for region in observation.text
        ],
        "source_status": list(observation.source_status),
    }


@mcp.tool()
def screenshot() -> str:
    """Take a screenshot of the main screen right now. Returns a base64 PNG."""
    return _image_to_b64(
        _execute_action(
            "capture_screen",
            ActionRisk.LOW,
            {},
            None,
            lambda: _computer_controller().screenshot(),
        )
    )


@mcp.tool()
def capture_screen() -> CaptureScreenOutput:
    """Capture the main display and return a structured base64-encoded PNG."""
    encoded = _execute_action(
        "capture_screen",
        ActionRisk.LOW,
        {},
        None,
        lambda: _image_to_b64(_computer_controller().screenshot()),
    )
    return {"mime_type": "image/png", "data": encoded}


@mcp.tool()
def get_screen_info() -> ScreenInfoOutput:
    """Return logical width and height for the primary display."""
    screen = _execute_action(
        "get_screen_info",
        ActionRisk.LOW,
        {},
        None,
        lambda: _computer_controller().screen,
    )
    return {
        "width": screen.width,
        "height": screen.height,
        "coordinate_system": "logical_points",
        "display": "primary",
    }


@mcp.tool()
def find_element(reference_image_base64: str) -> MatchResult:
    """Find a UI element on the CURRENT screen, given a reference picture of it (for
    example, a small crop of a button from an earlier screenshot). Uses fast local
    image matching -- no vision model call needed. Returns {"found": bool, "x": ..,
    "y": ..} in logical screen coordinates (the same space click() expects), or just
    {"found": false} if it can't be found right now. Reference images must be valid
    base64-encoded images no larger than 10 MiB or 20 megapixels."""

    def locate() -> tuple[float, float] | None:
        crop = _b64_to_image(reference_image_base64)
        controller = _computer_controller()
        shot = controller.screenshot()
        ev = {"crop": _image_to_b64(crop), "ox": crop.width / 2, "oy": crop.height / 2}
        return matching.locate(
            ev,
            shot,
            controller.screen.width,
            controller.screen.height,
        )

    hit = _execute_action("find_element", ActionRisk.LOW, {}, None, locate)
    return {"found": True, "x": hit[0], "y": hit[1]} if hit else {"found": False}


@mcp.tool()
def observe_screen() -> ObservationOutput:
    """Capture and observe the primary screen using available local providers."""
    observation = _execute_action(
        "observe_screen",
        ActionRisk.LOW,
        {},
        None,
        lambda: _get_vision_engine().observe(),
    )
    return _observation_output(observation)


@mcp.tool()
def extract_screen_text(limit: int = 100) -> dict[str, list[TextRegionOutput]]:
    """Extract OCR text regions when an OCR provider is available."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
        raise ToolError("limit must be an integer from 1 to 1000")
    observation = _execute_action(
        "extract_screen_text",
        ActionRisk.LOW,
        {"limit": limit},
        None,
        lambda: _get_vision_engine().observe(),
    )
    return {
        "text": [
            {
                "text": region.text,
                "bounds": region.bounds.as_dict(),
                "confidence": region.confidence,
            }
            for region in observation.text[:limit]
        ]
    }


@mcp.tool()
def find_text(query: str, limit: int = 20) -> dict[str, list[ElementMatchOutput]]:
    """Find text regions matching a literal query."""
    matches = _execute_action(
        "find_text",
        ActionRisk.LOW,
        {"query": query, "limit": limit},
        None,
        lambda: _get_vision_engine().find_text(query, limit),
    )
    return {
        "matches": [
            {
                "element": _element_output(match.element),
                "observation_id": match.observation.id,
                "ambiguous": match.ambiguous,
            }
            for match in matches
        ]
    }


@mcp.tool()
def find_ui_element(label: str, limit: int = 20) -> dict[str, list[ElementMatchOutput]]:
    """Find UI elements by label or type."""
    matches = _execute_action(
        "find_ui_element",
        ActionRisk.LOW,
        {"label": label, "limit": limit},
        None,
        lambda: _get_vision_engine().find_element(label, limit),
    )
    return {
        "matches": [
            {
                "element": _element_output(match.element),
                "observation_id": match.observation.id,
                "ambiguous": len(matches) > 1,
            }
            for match in matches
        ]
    }


@mcp.tool()
def find_button(label: str, limit: int = 20) -> dict[str, list[ElementMatchOutput]]:
    """Find button elements by label."""
    matches = _execute_action(
        "find_button",
        ActionRisk.LOW,
        {"label": label, "limit": limit},
        None,
        lambda: _get_vision_engine().find_button(label, limit),
    )
    return {
        "matches": [
            {
                "element": _element_output(match.element),
                "observation_id": match.observation.id,
                "ambiguous": len(matches) > 1,
            }
            for match in matches
        ]
    }


@mcp.tool()
def find_input_field(label: str = "", limit: int = 20) -> dict[str, list[ElementMatchOutput]]:
    """Find text/search fields, optionally filtered by label."""
    matches = _execute_action(
        "find_input_field",
        ActionRisk.LOW,
        {"label": label, "limit": limit},
        None,
        lambda: _get_vision_engine().find_input_field(label, limit),
    )
    return {
        "matches": [
            {
                "element": _element_output(match.element),
                "observation_id": match.observation.id,
                "ambiguous": len(matches) > 1,
            }
            for match in matches
        ]
    }


@mcp.tool()
def inspect_element(element_id: str) -> ElementOutput:
    """Inspect the latest in-memory element result."""
    element = _execute_action(
        "inspect_element",
        ActionRisk.LOW,
        {"element_id": element_id},
        None,
        lambda: _get_vision_engine().inspect_element(element_id),
    )
    return _element_output(element)


@mcp.tool()
def get_screen_changes(
    previous_observation_id: str | None = None,
) -> dict[str, list[ChangeOutput]]:
    """Compare the current screen with a previous observation or the latest pair."""
    changes = _execute_action(
        "get_screen_changes",
        ActionRisk.LOW,
        {"previous_observation_id": previous_observation_id},
        None,
        lambda: _get_vision_engine().get_screen_changes(previous_observation_id),
    )
    return {
        "changes": [
            {
                "kind": change.kind,
                "bounds": change.bounds.as_dict(),
                "confidence": change.confidence,
                "summary": change.summary,
            }
            for change in changes
        ]
    }


@mcp.tool()
def compare_screens(previous_observation_id: str) -> dict[str, list[ChangeOutput]]:
    """Compare the current screen with an explicit prior observation."""
    return get_screen_changes(previous_observation_id)


@mcp.tool()
def click_element(
    element_id: str,
    approval_token: str | None = None,
) -> ElementOutput:
    """Re-observe and click an exact, non-ambiguous, in-bounds UI element."""
    match = _execute_action(
        "resolve_element",
        ActionRisk.LOW,
        {"element_id": element_id},
        None,
        lambda: _get_vision_engine().resolve_click(element_id),
    )
    element = match.element
    if "click" not in element.capabilities:
        raise ToolError("resolved element does not support click interaction")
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
    _execute_action(
        "click_element",
        ActionRisk.MEDIUM,
        parameters,
        approval_token,
        lambda: _click_vision_element(match),
    )
    return _element_output(element)


def _click_vision_element(match: object) -> None:
    from macro_recorder.vision import ElementMatch

    typed_match = cast(ElementMatch, match)
    engine = _get_vision_engine()
    fresh = engine.resolve_click(typed_match.element.id)
    element = fresh.element
    if (
        fresh.observation.fingerprint != typed_match.observation.fingerprint
        or element.bounds != typed_match.element.bounds
        or element.label != typed_match.element.label
        or element.type != typed_match.element.type
        or element.source != typed_match.element.source
    ):
        raise StaleElementError("element changed between approval and execution")
    _computer_controller().click(element.center.x, element.center.y, "left")


@mcp.tool()
def click(
    x: float,
    y: float,
    button: Literal["left", "right", "middle"] = "left",
    approval_token: str | None = None,
) -> str:
    """Click at an exact screen position. Use find_element first if you only have a
    picture of the target, not its exact position -- the screen may have changed.
    Coordinates are logical display points; button must be left, right, or middle."""
    parameters = {"x": x, "y": y, "button": button, "clicks": 1}

    def perform_click() -> None:
        controller = _computer_controller()
        _validate_desktop_input("click", lambda: controller.validate_click(x, y, button))
        controller.click(x, y, button)

    _execute_action(
        "click",
        ActionRisk.MEDIUM,
        parameters,
        approval_token,
        perform_click,
    )
    return f"clicked ({x:.0f}, {y:.0f}) with {button}"


@mcp.tool()
def find_and_click(
    reference_image_base64: str,
    button: Literal["left", "right", "middle"] = "left",
    approval_token: str | None = None,
) -> FindAndClickOutput:
    """The main tool: find a UI element from a reference picture, and click it, in one
    call. This is what makes an agent's clicks survive the screen changing between
    steps -- re-locate the real button instead of trusting a remembered position.
    Reference images must be valid base64-encoded images no larger than 10 MiB or
    20 megapixels."""
    if button not in _BUTTONS:
        raise ValueError("button must be one of: left, right, middle")
    parameters = {"reference_image_base64": reference_image_base64, "button": button}
    controller = _computer_controller()

    def locate_and_click() -> FindAndClickOutput:
        crop = _b64_to_image(reference_image_base64)
        shot = controller.screenshot()
        ev = {"crop": _image_to_b64(crop), "ox": crop.width / 2, "oy": crop.height / 2}
        hit_at = matching.locate(
            ev,
            shot,
            controller.screen.width,
            controller.screen.height,
        )
        if not hit_at:
            return {"found": False}
        controller.click(hit_at[0], hit_at[1], button)
        return {"found": True, "clicked": True, "x": hit_at[0], "y": hit_at[1]}

    return _execute_action(
        "find_and_click",
        ActionRisk.MEDIUM,
        parameters,
        approval_token,
        locate_and_click,
    )


@mcp.tool()
def type_text(text: str, approval_token: str | None = None) -> str:
    """Type literal text, one character at a time, as if typed on the keyboard.
    Use only after confirming the focused application and obtaining authorization
    before sending messages, submitting forms, or entering sensitive information."""
    if not isinstance(text, str):
        raise ValueError("text must be a string")
    length = _execute_action(
        "type_text",
        ActionRisk.MEDIUM,
        {"text": text},
        approval_token,
        lambda: _computer_controller().type_text(text),
    )
    return f"typed {length} characters"


@mcp.tool()
def double_click(x: float, y: float, approval_token: str | None = None) -> ClickOutput:
    """Double-click an in-bounds logical screen coordinate."""
    controller = _computer_controller()
    _validate_desktop_input("double_click", lambda: controller.validate_click(x, y, "left", 2))
    parameters = {"x": x, "y": y, "button": "left", "clicks": 2}
    _execute_action(
        "click",
        ActionRisk.MEDIUM,
        parameters,
        approval_token,
        lambda: controller.click(x, y, clicks=2),
    )
    return {"clicked": True, "x": x, "y": y, "clicks": 2}


@mcp.tool()
def right_click(x: float, y: float, approval_token: str | None = None) -> RightClickOutput:
    """Right-click an in-bounds logical screen coordinate."""
    controller = _computer_controller()
    _validate_desktop_input("right_click", lambda: controller.validate_click(x, y, "right"))
    parameters = {"x": x, "y": y, "button": "right", "clicks": 1}
    _execute_action(
        "click",
        ActionRisk.MEDIUM,
        parameters,
        approval_token,
        lambda: controller.click(x, y, "right"),
    )
    return {"clicked": True, "x": x, "y": y, "button": "right"}


@mcp.tool()
def move_mouse(x: float, y: float, approval_token: str | None = None) -> MoveOutput:
    """Move the pointer to an in-bounds logical screen coordinate."""
    controller = _computer_controller()
    _validate_desktop_input("move_mouse", lambda: controller.validate_coordinate(x, y))
    parameters = {"x": x, "y": y}
    _execute_action(
        "move_mouse",
        ActionRisk.MEDIUM,
        parameters,
        approval_token,
        lambda: controller.move_mouse(x, y),
    )
    return {"moved": True, "x": x, "y": y}


@mcp.tool()
def drag(
    start_x: float,
    start_y: float,
    end_x: float,
    end_y: float,
    approval_token: str | None = None,
) -> DragOutput:
    """Drag the left mouse button between two in-bounds points."""
    controller = _computer_controller()
    _validate_desktop_input(
        "drag",
        lambda: controller.validate_drag(start_x, start_y, end_x, end_y),
    )
    parameters = {
        "start_x": start_x,
        "start_y": start_y,
        "end_x": end_x,
        "end_y": end_y,
    }
    _execute_action(
        "drag",
        ActionRisk.HIGH,
        parameters,
        approval_token,
        lambda: controller.drag(start_x, start_y, end_x, end_y),
    )
    return {"dragged": True}


@mcp.tool()
def scroll(
    x: float,
    y: float,
    dx: float,
    dy: float,
    approval_token: str | None = None,
) -> ScrollOutput:
    """Scroll at an in-bounds logical screen coordinate."""
    controller = _computer_controller()
    _validate_desktop_input("scroll", lambda: controller.validate_scroll(x, y, dx, dy))
    parameters = {"x": x, "y": y, "dx": dx, "dy": dy}
    _execute_action(
        "scroll",
        ActionRisk.MEDIUM,
        parameters,
        approval_token,
        lambda: controller.scroll(x, y, dx, dy),
    )
    return {"scrolled": True, "dx": dx, "dy": dy}


@mcp.tool()
def press_key(key: str, approval_token: str | None = None) -> PressKeyOutput:
    """Press a named supported key or one literal character."""
    controller = _computer_controller()
    _validate_desktop_input("press_key", lambda: controller.validate_key(key))
    parameters = {"key": key}
    _execute_action(
        "press_key",
        ActionRisk.HIGH,
        parameters,
        approval_token,
        lambda: controller.press_key(key),
    )
    return {"pressed": key}


@mcp.tool()
def hotkey(keys: list[str], approval_token: str | None = None) -> HotkeyOutput:
    """Press a key combination, for example [\"ctrl\", \"c\"]."""
    if not isinstance(keys, list):
        raise ValueError("keys must be a list of key names")
    key_tuple = tuple(keys)
    controller = _computer_controller()
    _validate_desktop_input("hotkey", lambda: controller.validate_hotkey(key_tuple))
    parameters = {"keys": keys}
    _execute_action(
        "hotkey",
        ActionRisk.HIGH,
        parameters,
        approval_token,
        lambda: controller.hotkey(key_tuple),
    )
    return {"pressed": keys}


@mcp.tool()
def get_active_window() -> WindowOutput:
    """Return the title/name of the currently focused application where supported."""
    name = _execute_action(
        "get_active_window",
        ActionRisk.LOW,
        {},
        None,
        lambda: _computer_controller().front_app(),
    )
    return {"active_window": name, "available": bool(name)}


@mcp.tool()
def get_permissions() -> PermissionsOutput:
    """Report the enforced risk policy and approval mechanism."""
    return {
        "allow_low_risk": _security.allow_low_risk,
        "allow_medium_risk": _security.allow_medium_risk,
        "allow_high_risk": _security.allow_high_risk,
        "emergency_stopped": _security.emergency_stopped,
        "approval_method": "interactive local macroni-approve command",
        "approve_action_available_to_agent": False,
    }


@mcp.tool()
def request_approval(action: str, parameters: dict[str, object]) -> ApprovalRequestOutput:
    """Queue an action for local operator approval; the agent cannot approve it."""
    supported_actions = {
        "click",
        "type_text",
        "find_and_click",
        "move_mouse",
        "drag",
        "scroll",
        "press_key",
        "hotkey",
        "click_element",
    }
    if not isinstance(action, str) or action not in supported_actions:
        raise ToolError("action is not an approval-supported Macroni operation")
    if not isinstance(parameters, dict):
        raise ToolError("parameters must be an object")
    with _desktop_lock:
        if _security.emergency_stopped:
            raise ToolError("emergency stop is active")
        controller = _computer_controller()
        required_keys = {
            "click": {"x", "y", "button", "clicks"},
            "type_text": {"text"},
            "find_and_click": {"reference_image_base64", "button"},
            "move_mouse": {"x", "y"},
            "drag": {"start_x", "start_y", "end_x", "end_y"},
            "scroll": {"x", "y", "dx", "dy"},
            "press_key": {"key"},
            "hotkey": {"keys"},
            "click_element": {
                "element_id",
                "observation_id",
                "screen_fingerprint",
                "bounds",
                "center",
                "element_type",
                "label",
                "source",
                "button",
                "clicks",
            },
        }[action]
        if parameters.keys() != required_keys:
            raise ToolError(
                f"{action} approval parameters must include exactly {sorted(required_keys)}"
            )
        if action == "click":
            _validate_desktop_input(
                action,
                lambda: controller.validate_click(
                    cast(float, parameters["x"]),
                    cast(float, parameters["y"]),
                    cast(str, parameters["button"]),
                    cast(int, parameters["clicks"]),
                ),
            )
        elif action == "move_mouse":
            _validate_desktop_input(
                action,
                lambda: controller.validate_coordinate(
                    cast(float, parameters["x"]),
                    cast(float, parameters["y"]),
                ),
            )
        elif action == "drag":
            _validate_desktop_input(
                action,
                lambda: controller.validate_drag(
                    cast(float, parameters["start_x"]),
                    cast(float, parameters["start_y"]),
                    cast(float, parameters["end_x"]),
                    cast(float, parameters["end_y"]),
                ),
            )
        elif action == "scroll":
            _validate_desktop_input(
                action,
                lambda: controller.validate_scroll(
                    cast(float, parameters["x"]),
                    cast(float, parameters["y"]),
                    cast(float, parameters["dx"]),
                    cast(float, parameters["dy"]),
                ),
            )
        elif action == "type_text" and not isinstance(parameters["text"], str):
            raise ToolError("type_text approval text must be a string")
        elif action == "find_and_click":
            if not isinstance(parameters["button"], str) or parameters["button"] not in _BUTTONS:
                raise ToolError("button must be one of: left, right, middle")
            _validate_desktop_input(
                action,
                lambda: _b64_to_image(cast(str, parameters["reference_image_base64"])),
            )
        elif action == "press_key":
            _validate_desktop_input(
                action,
                lambda: controller.validate_key(cast(str, parameters["key"])),
            )
        elif action == "hotkey":
            if not isinstance(parameters["keys"], list):
                raise ToolError("hotkey approval keys must be a list")
            _validate_desktop_input(
                action,
                lambda: controller.validate_hotkey(tuple(cast(list[str], parameters["keys"]))),
            )
        elif action == "click_element":
            for key in ("bounds", "center"):
                if not isinstance(parameters[key], dict):
                    raise ToolError(f"{key} must be an object")
            bounds = cast(dict[str, object], parameters["bounds"])
            center = cast(dict[str, object], parameters["center"])
            if set(bounds) != {"x", "y", "width", "height"}:
                raise ToolError("bounds must contain x, y, width, and height")
            if set(center) != {"x", "y"}:
                raise ToolError("center must contain x and y")
            if not all(
                isinstance(value, (int, float)) and not isinstance(value, bool)
                for value in bounds.values()
            ):
                raise ToolError("bounds values must be numeric")
            if not all(
                isinstance(value, (int, float)) and not isinstance(value, bool)
                for value in center.values()
            ):
                raise ToolError("center values must be numeric")
            if parameters["button"] != "left" or parameters["clicks"] != 1:
                raise ToolError("click_element approval must specify one left click")
            _validate_desktop_input(
                action,
                lambda: controller.validate_click(
                    cast(float, center["x"]),
                    cast(float, center["y"]),
                    "left",
                    1,
                ),
            )
        request = _security.request_approval(action, parameters)
    return {
        "request_id": request.request_id,
        "action": request.action,
        "expires_at": request.expires_at.isoformat(),
        "approval_command": "macroni-approve approve " + request.request_id,
    }


@mcp.tool()
def get_audit_log() -> AuditOutput:
    """Return persisted authorization decisions and local approval events."""
    entries = (
        _security.approval_store.audit_log()
        if _security.approval_store is not None
        else [
            {
                "sequence": entry.sequence,
                "timestamp": entry.timestamp,
                "action": entry.action,
                "risk": entry.risk.value,
                "decision": entry.decision.value,
                "reason": entry.reason,
            }
            for entry in _security.audit
        ]
    )
    return {"entries": cast(list[AuditEntryOutput], list(entries))}


@mcp.tool()
def create_task(
    description: str,
    steps: list[dict[str, object]] | None = None,
) -> dict[str, object]:
    """Create and optionally validate a structured autonomous task."""
    try:
        task = _task_planner.create(description, steps)
        if steps is not None:
            _task_planner.plan(task)
        return _task_output(task)
    except (ValueError, KeyError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
def plan_task(task_id: str) -> dict[str, object]:
    """Validate and prepare a task plan for execution."""
    try:
        return _task_output(_task_planner.plan(_task_store.get(task_id)))
    except (ValueError, KeyError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
def execute_task(
    task_id: str,
    approval_tokens: dict[str, str | list[str]] | None = None,
) -> dict[str, object]:
    """Execute a ready task through existing security and vision boundaries."""
    try:
        return _task_output(_get_task_executor().execute(task_id, approval_tokens))
    except (ValueError, KeyError, RuntimeError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
def get_task_status(task_id: str) -> dict[str, object]:
    """Return the current task state and step status."""
    try:
        return _task_output(_task_store.get(task_id))
    except KeyError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
def pause_task(task_id: str) -> dict[str, object]:
    """Request cooperative pause at the next step boundary."""
    try:
        return _task_output(_get_task_executor().pause(task_id))
    except KeyError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
def resume_task(
    task_id: str,
    approval_tokens: dict[str, str | list[str]] | None = None,
) -> dict[str, object]:
    """Resume a paused task."""
    try:
        return _task_output(_get_task_executor().resume(task_id, approval_tokens))
    except (ValueError, KeyError, RuntimeError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
def cancel_task(task_id: str) -> dict[str, object]:
    """Request cooperative cancellation."""
    try:
        return _task_output(_get_task_executor().cancel(task_id))
    except KeyError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
def verify_task_step(task_id: str, step_id: str) -> dict[str, object]:
    """Independently verify a step with a fresh vision observation."""
    try:
        return _get_task_executor().verify(task_id, step_id)
    except (ValueError, KeyError, RuntimeError) as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
def get_task_report(task_id: str) -> dict[str, object]:
    """Return a structured execution report."""
    try:
        return _report_output(_get_task_executor().report(task_id))
    except KeyError as exc:
        raise ToolError(str(exc)) from exc


@mcp.tool()
def create_workflow(
    name: str,
    steps: list[dict[str, object]],
    description: str = "",
    config: dict[str, object] | None = None,
) -> dict[str, object]:
    """Save a reusable workflow. Steps use the task step format; tokens are never stored."""
    return _workflow_tool(lambda m: m.create(name, steps, description, config).to_dict())


@mcp.tool()
def update_workflow(
    workflow: str,
    name: str | None = None,
    description: str | None = None,
    steps: list[dict[str, object]] | None = None,
    config: dict[str, object] | None = None,
    expected_revision: int | None = None,
) -> dict[str, object]:
    """Update a saved workflow (by ID or name); pass expected_revision to avoid overwrites."""
    return _workflow_tool(
        lambda m: m.update(
            workflow,
            name=name,
            description=description,
            steps=steps,
            config=config,
            expected_revision=expected_revision,
        ).to_dict()
    )


@mcp.tool()
def list_workflows(limit: int = 100) -> dict[str, object]:
    """List saved workflows."""
    return _workflow_tool(lambda m: {"workflows": [w.to_dict() for w in m.list(limit)]})


@mcp.tool()
def get_workflow(workflow: str) -> dict[str, object]:
    """Load one workflow definition by ID or name."""
    return _workflow_tool(lambda m: m.load(workflow).to_dict())


@mcp.tool()
def delete_workflow(
    workflow: str, confirm: bool = False, delete_history: bool = False
) -> dict[str, object]:
    """Delete a workflow. Requires confirm=true; history is kept unless delete_history=true."""
    _workflow_tool(lambda m: m.delete(workflow, confirm=confirm, delete_history=delete_history))
    return {"deleted": True}


@mcp.tool()
def run_workflow(
    workflow: str,
    approval_tokens: dict[str, str | list[str]] | None = None,
) -> dict[str, object]:
    """Run a saved workflow through the task engine; input steps still need approval."""
    return _workflow_tool(lambda m: _run_output(m.run(workflow, approval_tokens)))


@mcp.tool()
def get_workflow_run(run_id: str) -> dict[str, object]:
    """Return a workflow run's persisted status, steps, verifications and retries."""
    return _workflow_tool(lambda m: _run_output(m.status(run_id)))


@mcp.tool()
def pause_workflow_run(run_id: str) -> dict[str, object]:
    """Request a cooperative pause of a workflow run."""
    return _workflow_tool(lambda m: _run_output(m.pause(run_id)))


@mcp.tool()
def resume_workflow_run(
    run_id: str,
    approval_tokens: dict[str, str | list[str]] | None = None,
) -> dict[str, object]:
    """Resume a paused workflow run in this process."""
    return _workflow_tool(lambda m: _run_output(m.resume(run_id, approval_tokens)))


@mcp.tool()
def cancel_workflow_run(run_id: str) -> dict[str, object]:
    """Cancel a workflow run at the next step boundary."""
    return _workflow_tool(lambda m: _run_output(m.cancel(run_id)))


@mcp.tool()
def get_workflow_history(workflow: str | None = None, limit: int = 50) -> dict[str, object]:
    """List recent workflow runs, optionally for one workflow."""
    return _workflow_tool(lambda m: {"runs": [run.to_dict() for run in m.history(workflow, limit)]})


@mcp.tool()
def get_workflow_memory(workflow: str) -> dict[str, object]:
    """Summarise earlier outcomes and recent failures for a workflow."""
    return _workflow_tool(lambda m: m.memory(workflow))


@mcp.tool()
def clear_workflow_history(workflow: str | None = None, confirm: bool = False) -> dict[str, object]:
    """Delete finished run history (all, or one workflow). Requires confirm=true."""
    return _workflow_tool(lambda m: {"deleted_runs": m.clear_history(workflow, confirm=confirm)})


@mcp.tool()
def emergency_stop() -> EmergencyStopOutput:
    """Immediately deny all subsequent Macroni desktop actions."""
    with _desktop_lock:
        _security.emergency_stop()
    return {"stopped": True}


@mcp.tool()
def doctor() -> DoctorOutput:
    """Report runtime, backend, and permission readiness without capturing a screen."""
    return {"diagnostics": cast(list[DiagnosticOutput], diagnostics_as_dict())}


class NumberedElementOutput(TypedDict):
    number: int
    id: str
    type: str
    label: str
    bounds: dict[str, float]
    center: dict[str, float]
    confidence: float
    source: str
    capabilities: list[str]


class NumberElementsOutput(TypedDict):
    observation_id: str
    elements: list[NumberedElementOutput]


class ClickTextOutput(TypedDict):
    clicked: bool
    x: float
    y: float
    text: str


@mcp.tool()
def find_element_by_text(query: str, limit: int = 20) -> dict[str, list[ElementMatchOutput]]:
    """Find UI elements by visible text/label without a reference image.

    Uses OCR text, accessibility labels, and visually detected labels so the
    agent can say "click the Submit button" and have it located semantically.
    Returns matches sorted left-to-right, top-to-bottom.
    """
    engine = _get_vision_engine()
    matches = engine.find_element_by_text(query, limit=limit)
    return {
        "matches": [
            {
                "element": _element_output(match.element),
                "observation_id": match.observation.id,
                "ambiguous": match.ambiguous,
            }
            for match in matches
        ]
    }


@mcp.tool()
def find_elements_by_type(
    element_type: str, limit: int = 20
) -> dict[str, list[ElementMatchOutput]]:
    """Find all visible elements of a given type (button, text_field, …)."""
    engine = _get_vision_engine()
    matches = engine.find_elements_by_type(element_type, limit=limit)
    return {
        "matches": [
            {
                "element": _element_output(match.element),
                "observation_id": match.observation.id,
                "ambiguous": match.ambiguous,
            }
            for match in matches
        ]
    }


@mcp.tool()
def number_elements() -> NumberElementsOutput:
    """Number the latest observation's elements left-to-right, top-to-bottom.

    Lets the agent refer to elements by number (e.g. "click #3") instead of
    by opaque ID or reference image.
    """
    engine = _get_vision_engine()
    result = engine.number_elements()
    return cast(NumberElementsOutput, result)


@mcp.tool()
def click_text(query: str, approval_token: str | None = None) -> ClickTextOutput:
    """Click the first visible element whose text matches ``query``.

    Locates text semantically (OCR / accessibility label) and clicks its
    center. No reference image required.
    """
    engine = _get_vision_engine()
    matches = engine.find_element_by_text(query, limit=1)
    if not matches:
        return {"clicked": False, "x": 0.0, "y": 0.0, "text": query}
    element = matches[0].element
    if "click" not in element.capabilities:
        return {"clicked": False, "x": 0.0, "y": 0.0, "text": query}
    parameters = {
        "element_id": element.id,
        "observation_id": matches[0].observation.id,
        "screen_fingerprint": matches[0].observation.fingerprint,
        "bounds": element.bounds.as_dict(),
        "center": {"x": element.center.x, "y": element.center.y},
        "element_type": element.type,
        "label": element.label,
        "source": element.source,
        "button": "left",
        "clicks": 1,
        "text": query,
    }
    _execute_action(
        "click_text",
        ActionRisk.MEDIUM,
        parameters,
        approval_token,
        lambda: _click_text_element(matches[0]),
    )
    return {"clicked": True, "x": element.center.x, "y": element.center.y, "text": query}


def _click_text_element(match: object) -> None:
    from macro_recorder.vision import ElementMatch

    typed_match = cast(ElementMatch, match)
    engine = _get_vision_engine()
    fresh = engine.resolve_click(typed_match.element.id)
    element = fresh.element
    if (
        fresh.observation.fingerprint != typed_match.observation.fingerprint
        or element.bounds != typed_match.element.bounds
        or element.label != typed_match.element.label
        or element.type != typed_match.element.type
        or element.source != typed_match.element.source
        or "click" not in element.capabilities
    ):
        raise StaleElementError("element changed between approval and execution")
    _computer_controller().click(element.center.x, element.center.y, "left")


class AppOutput(TypedDict):
    pid: str
    name: str
    executable: str


class AppsOutput(TypedDict):
    apps: list[AppOutput]


class WindowsOutput(TypedDict):
    windows: list[WindowOutput]


class LaunchAppOutput(TypedDict):
    launched: bool
    name: str


class FocusWindowOutput(TypedDict):
    focused: bool
    target: str


@mcp.tool()
def list_apps() -> AppsOutput:
    """List running applications."""
    apps = osapi.list_apps()
    return {"apps": [cast(AppOutput, a) for a in apps]}


@mcp.tool()
def list_windows() -> WindowsOutput:
    """List visible windows with title, owner, pid, and bounds."""
    windows = osapi.list_windows()
    return {"windows": [cast(WindowOutput, w) for w in windows]}


@mcp.tool()
def launch_app(name: str) -> LaunchAppOutput:
    """Launch or bring forward an application by name."""
    ok = osapi.launch_app(name)
    return {"launched": bool(ok), "name": name}


@mcp.tool()
def focus_window(target: str) -> FocusWindowOutput:
    """Bring a window to the front by pid (numeric) or by matching title."""
    try:
        pid = int(target)
    except ValueError:
        pid = None
    ok = False
    if pid is not None:
        try:
            ok = osapi.focus_window(pid)
        except Exception:
            ok = False
    if not ok:
        # Fallback: match by title.
        for w in osapi.list_windows():
            if target.lower() in str(w.get("title", "")).lower():
                try:
                    raw_pid = w.get("pid", 0)
                    pid_value = raw_pid if isinstance(raw_pid, (str, int, float)) else 0
                    ok = osapi.focus_window(int(pid_value))
                except Exception:
                    ok = False
                break
    return {"focused": bool(ok), "target": target}


def main() -> None:
    """Run the MCP server over stdio."""
    parser = argparse.ArgumentParser(
        prog="macroni-mcp",
        description="Run the Macroni MCP server over stdio.",
    )
    parser.parse_args()
    logging.basicConfig(
        level=os.environ.get("MACRONI_LOG_LEVEL", "WARNING").upper(),
        stream=sys.stderr,
        format="%(levelname)s %(name)s: %(message)s",
    )
    _logger.info("Starting Macroni MCP server over stdio")
    mcp.run()


if __name__ == "__main__":
    main()
