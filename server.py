"""
Macroni Agent Tool - an MCP server exposing the same screen-matching core that powers
the Macroni desktop app, as tools an AI agent can call directly.

The core idea Macroni already solves: given a small picture of something on screen,
find it again later even if the window has moved, without a slow/expensive vision call
every single step. This exposes that as four simple tools: screenshot, find_element,
click, and find_and_click (the main one -- find it, then click it, in one call).

Run it with:   python agent_tool/server.py
"""
import base64
import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image
from mcp.server.mcpserver import MCPServer

from macro_recorder import matching, osapi

mcp = MCPServer("macroni-agent-tool", version="0.1.0",
                instructions="Find a UI element from a reference picture and click it, "
                             "even if the screen has changed since the picture was taken.")


def _screen_size():
    """Logical screen size in the same coordinate space clicks use (not raw pixels --
    matters on a Retina Mac or a scaled Windows display). Reuses the exact approach
    the main Macroni app already uses: a throwaway Tk root, just to ask the size."""
    import tkinter as tk
    root = tk.Tk()
    root.withdraw()
    w, h = root.winfo_screenwidth(), root.winfo_screenheight()
    root.destroy()
    return w, h


def _b64_to_image(b64_png):
    return Image.open(io.BytesIO(base64.b64decode(b64_png))).convert("RGB")


def _image_to_b64(img, fmt="PNG"):
    buf = io.BytesIO()
    img.save(buf, fmt)
    return base64.b64encode(buf.getvalue()).decode()


@mcp.tool()
def screenshot() -> str:
    """Take a screenshot of the main screen right now. Returns a base64 PNG."""
    return _image_to_b64(osapi.grab_screen())


@mcp.tool()
def find_element(reference_image_base64: str) -> dict:
    """Find a UI element on the CURRENT screen, given a reference picture of it (for
    example, a small crop of a button from an earlier screenshot). Uses fast local
    image matching -- no vision model call needed. Returns {"found": bool, "x": ..,
    "y": ..} in screen coordinates (the same space click() expects), or just
    {"found": false} if it can't be found right now."""
    shot = osapi.grab_screen()
    sw, _ = _screen_size()
    crop = _b64_to_image(reference_image_base64)
    ev = {"crop": _image_to_b64(crop), "ox": crop.width / 2, "oy": crop.height / 2}
    hit = matching.locate(ev, shot, sw)
    return {"found": True, "x": hit[0], "y": hit[1]} if hit else {"found": False}


@mcp.tool()
def click(x: float, y: float, button: str = "left") -> str:
    """Click at an exact screen position. Use find_element first if you only have a
    picture of the target, not its exact position -- the screen may have changed."""
    osapi.glide_to(x, y)
    osapi.mouse_button(button, True, x, y)
    osapi.mouse_button(button, False, x, y)
    return f"clicked ({x:.0f}, {y:.0f}) with {button}"


@mcp.tool()
def find_and_click(reference_image_base64: str, button: str = "left") -> dict:
    """The main tool: find a UI element from a reference picture, and click it, in one
    call. This is what makes an agent's clicks survive the screen changing between
    steps -- re-locate the real button instead of trusting a remembered position."""
    hit = find_element(reference_image_base64)
    if not hit["found"]:
        return hit
    click(hit["x"], hit["y"], button)
    return {"found": True, "clicked": True, "x": hit["x"], "y": hit["y"]}


@mcp.tool()
def type_text(text: str) -> str:
    """Type literal text, one character at a time, as if typed on the keyboard."""
    for ch in text:
        osapi.key_event({"char": ch}, True)
        osapi.key_event({"char": ch}, False)
    return f"typed {len(text)} characters"


if __name__ == "__main__":
    mcp.run()
