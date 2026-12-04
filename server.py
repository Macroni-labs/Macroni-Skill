"""
Macroni Agent Tool - an MCP server exposing the same screen-matching core that powers
the Macroni desktop app, as tools an AI agent can call directly.

The core idea Macroni already solves: given a small picture of something on screen,
find it again later even if the window has moved, without a slow/expensive vision call
every single step. This exposes that as four simple tools: screenshot, find_element,
click, and find_and_click (find it, then click it, in one call).

Run it with:   python server.py
"""
import base64
import binascii
import io
import math
import sys
from pathlib import Path
from typing import Literal

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image, UnidentifiedImageError
from mcp.server.mcpserver import MCPServer

from macro_recorder import (
    ActionRisk,
    ComputerController,
    SecurityEngine,
    matching,
    osapi,
)

mcp = MCPServer("macroni-agent-tool", version="0.1.0",
                instructions="Screen tools: screenshot and find_element. "
                             "Mouse tools: click and find_and_click. "
                             "Keyboard tools: type_text. Screen coordinates use logical "
                             "display points. Inspect the screen and obtain user "
                             "authorization before consequential actions.")
_security = SecurityEngine()

_MAX_REFERENCE_IMAGE_BYTES = 10 * 1024 * 1024
_MAX_REFERENCE_IMAGE_PIXELS = 20_000_000
_BUTTONS = ("left", "right", "middle")


def _screen_size() -> tuple[int, int]:
    """Logical screen size in the same coordinate space clicks use (not raw pixels --
    matters on a Retina Mac or a scaled Windows display). Reuses the exact approach
    the main Macroni app already uses: a throwaway Tk root, just to ask the size."""
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    w, h = root.winfo_screenwidth(), root.winfo_screenheight()
    root.destroy()
    return w, h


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


@mcp.tool()
def screenshot() -> str:
    """Take a screenshot of the main screen right now. Returns a base64 PNG."""
    return _image_to_b64(_computer_controller().screenshot())


@mcp.tool()
def find_element(reference_image_base64: str) -> dict:
    """Find a UI element on the CURRENT screen, given a reference picture of it (for
    example, a small crop of a button from an earlier screenshot). Uses fast local
    image matching -- no vision model call needed. Returns {"found": bool, "x": ..,
    "y": ..} in logical screen coordinates (the same space click() expects), or just
    {"found": false} if it can't be found right now. Reference images must be valid
    base64-encoded images no larger than 10 MiB or 20 megapixels."""
    crop = _b64_to_image(reference_image_base64)
    controller = _computer_controller()
    shot = controller.screenshot()
    sw = controller.screen.width
    ev = {"crop": _image_to_b64(crop), "ox": crop.width / 2, "oy": crop.height / 2}
    hit = matching.locate(ev, shot, sw)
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
    _security.require_authorized(
        "click", ActionRisk.MEDIUM, approval_token=approval_token
    )
    _computer_controller().click(x, y, button)
    return f"clicked ({x:.0f}, {y:.0f}) with {button}"


@mcp.tool()
def find_and_click(
    reference_image_base64: str,
    button: Literal["left", "right", "middle"] = "left",
    approval_token: str | None = None,
) -> dict:
    """The main tool: find a UI element from a reference picture, and click it, in one
    call. This is what makes an agent's clicks survive the screen changing between
    steps -- re-locate the real button instead of trusting a remembered position.
    Reference images must be valid base64-encoded images no larger than 10 MiB or
    20 megapixels."""
    if button not in _BUTTONS:
        raise ValueError("button must be one of: left, right, middle")
    _security.require_authorized(
        "find_and_click", ActionRisk.MEDIUM, approval_token=approval_token
    )
    hit = find_element(reference_image_base64)
    if not hit["found"]:
        return hit
    click(hit["x"], hit["y"], button)
    return {"found": True, "clicked": True, "x": hit["x"], "y": hit["y"]}


@mcp.tool()
def type_text(text: str, approval_token: str | None = None) -> str:
    """Type literal text, one character at a time, as if typed on the keyboard.
    Use only after confirming the focused application and obtaining authorization
    before sending messages, submitting forms, or entering sensitive information."""
    _security.require_authorized(
        "type_text", ActionRisk.MEDIUM, approval_token=approval_token
    )
    length = _computer_controller().type_text(text)
    return f"typed {length} characters"


@mcp.tool()
def emergency_stop() -> dict:
    """Immediately deny all subsequent Macroni desktop actions."""
    _security.emergency_stop()
    return {"stopped": True}


def main() -> None:
    """Run the MCP server over stdio."""
    mcp.run()


if __name__ == "__main__":
    main()
