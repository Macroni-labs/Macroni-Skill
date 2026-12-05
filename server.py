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
from macro_recorder.diagnostics import diagnostics_as_dict

mcp = MCPServer(
    "macroni-agent-tool",
    version="0.1.0",
    instructions=(
        "Screen tools capture the primary display and report logical dimensions. "
        "Mouse and keyboard tools perform supported local input. Screen observations "
        "are low risk; input requires a one-time, parameter-bound local operator "
        "approval by default. Agents cannot approve requests or reset the emergency "
        "stop. Use get_permissions, request_approval, get_audit_log, emergency_stop, "
        "and doctor for security and diagnostics."
    ),
)
_security = SecurityEngine(
    approval_store=ApprovalStore(default_state_directory() / "approvals.sqlite3")
)
_logger = logging.getLogger("macroni.mcp")
_desktop_lock = RLock()
_Result = TypeVar("_Result")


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
        return matching.locate(ev, shot, controller.screen.width)

    hit = _execute_action("find_element", ActionRisk.LOW, {}, None, locate)
    return {"found": True, "x": hit[0], "y": hit[1]} if hit else {"found": False}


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
        hit_at = matching.locate(ev, shot, controller.screen.width)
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
def emergency_stop() -> EmergencyStopOutput:
    """Immediately deny all subsequent Macroni desktop actions."""
    with _desktop_lock:
        _security.emergency_stop()
    return {"stopped": True}


@mcp.tool()
def doctor() -> DoctorOutput:
    """Report runtime, backend, and permission readiness without capturing a screen."""
    return {"diagnostics": cast(list[DiagnosticOutput], diagnostics_as_dict())}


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
