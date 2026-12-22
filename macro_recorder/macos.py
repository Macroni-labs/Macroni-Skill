"""Everything that talks to macOS: screenshots, mouse and keyboard control, the front app."""

import time

import numpy as np
from AppKit import NSWorkspace
from PIL import Image, ImageGrab
from pynput import keyboard, mouse
from Quartz import (
    CGDataProviderCopyData,
    CGDisplayCreateImage,
    CGEventCreateMouseEvent,
    CGEventPost,
    CGEventSetIntegerValueField,
    CGEventSourceCreate,
    CGImageGetBytesPerRow,
    CGImageGetDataProvider,
    CGImageGetHeight,
    CGImageGetWidth,
    CGMainDisplayID,
    kCGEventLeftMouseDown,
    kCGEventLeftMouseUp,
    kCGEventMouseMoved,
    kCGEventOtherMouseDown,
    kCGEventOtherMouseUp,
    kCGEventRightMouseDown,
    kCGEventRightMouseUp,
    kCGEventSourceStateHIDSystemState,
    kCGHIDEventTap,
    kCGMouseButtonCenter,
    kCGMouseButtonLeft,
    kCGMouseButtonRight,
    kCGMouseEventClickState,
)

_mouse, _keys = mouse.Controller(), keyboard.Controller()
_source = CGEventSourceCreate(kCGEventSourceStateHIDSystemState)
_BUTTONS = {
    "left": (kCGEventLeftMouseDown, kCGEventLeftMouseUp, kCGMouseButtonLeft),
    "right": (kCGEventRightMouseDown, kCGEventRightMouseUp, kCGMouseButtonRight),
    "middle": (kCGEventOtherMouseDown, kCGEventOtherMouseUp, kCGMouseButtonCenter),
}

from Quartz import (  # noqa: E402  (window/window-list APIs)
    CGWindowListCopyWindowInfo,
    kCGWindowListExcludeDesktopElements,
    kCGWindowListOptionOnScreenOnly,
)


def target_needs_admin():
    """macOS has no equivalent to Windows UAC elevation blocking synthetic input, so
    this always says no problem here. (Exists so app.py can call it on either OS.)"""
    return False


def grab_screen():
    """A fast screenshot of the main screen (about 40 ms)."""
    try:
        img = CGDisplayCreateImage(CGMainDisplayID())
        w, h, row = CGImageGetWidth(img), CGImageGetHeight(img), CGImageGetBytesPerRow(img)
        data = np.frombuffer(CGDataProviderCopyData(CGImageGetDataProvider(img)), np.uint8)
        return Image.fromarray(data.reshape(h, row // 4, 4)[:, :w, 2::-1].copy())
    except Exception:
        return ImageGrab.grab().convert("RGB")


def front_app():
    """Name of the app in front, or an empty string."""
    try:
        return NSWorkspace.sharedWorkspace().frontmostApplication().localizedName() or ""
    except Exception:
        return ""


def _post(kind, x, y, button=0, clicks=1):
    event = CGEventCreateMouseEvent(_source, kind, (x, y), button)
    CGEventSetIntegerValueField(event, kCGMouseEventClickState, clicks)
    CGEventPost(kCGHIDEventTap, event)


def glide_to(x, y, fast=False):
    """Move the pointer in small steps, so the Dock and menus notice it."""
    sx, sy = _mouse.position
    steps = 3 if fast else 6
    for i in range(1, steps + 1):
        _post(kCGEventMouseMoved, sx + (x - sx) * i / steps, sy + (y - sy) * i / steps)
        time.sleep(0.015)
    _post(kCGEventMouseMoved, x, y)
    time.sleep(0.12 if fast else 0.25)


def mouse_button(name, down, x, y, clicks=1):
    press, release, button = _BUTTONS.get(name, _BUTTONS["left"])
    if not down:
        time.sleep(0.05)  # hold the button long enough to count as a click
    _post(press if down else release, x, y, button, clicks)


def scroll(x, y, dx, dy):
    glide_to(x, y)
    _mouse.scroll(dx, dy)


def key_to_data(key):
    if isinstance(key, keyboard.KeyCode):
        return {"char": key.char} if key.char else {"vk": key.vk}
    return {"name": key.name}


def key_event(data, down):
    if "char" in data:
        key = data["char"]
    elif "vk" in data:
        key = keyboard.KeyCode.from_vk(data["vk"])
    else:
        key = getattr(keyboard.Key, data["name"])
    (_keys.press if down else _keys.release)(key)


def list_apps() -> list[dict[str, str]]:
    """List running applications (bundle id, name, executable path)."""
    workspace = NSWorkspace.sharedWorkspace()
    apps: list[dict[str, str]] = []
    try:
        for app in workspace.runningApplications():
            try:
                apps.append(
                    {
                        "bundle_id": str(app.bundleIdentifier() or ""),
                        "name": str(app.localizedName() or ""),
                        "executable": str(
                            app.executableURL().path() if app.executableURL() else ""
                        ),
                        "active": str(bool(app.isActive())),
                    }
                )
            except Exception:  # noqa: S112
                continue
    except Exception:  # noqa: S110
        pass
    return apps


def launch_app(name: str) -> bool:
    """Launch or bring forward an application by name or bundle id."""
    workspace = NSWorkspace.sharedWorkspace()
    try:
        # Try exact bundle id first.
        for app in workspace.runningApplications():
            if str(app.bundleIdentifier() or "") == name:
                app.activateWithOptions_(0)
                return True
        # Fall back to launching by name.
        workspace.launchApplication_(name)
        return True
    except Exception:
        return False


def front_window() -> dict[str, object] | None:
    """Return info about the frontmost window (title, bounds, owner, pid)."""
    try:
        windows = CGWindowListCopyWindowInfo(
            kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, 0
        )
        if not windows:
            return None
        # Frontmost window has kCGWindowLayer == 0 and is onscreen.
        frontmost = None
        for w in windows:
            try:
                layer = int(w.get("kCGWindowLayer", 0))
                if layer == 0:
                    frontmost = w
                    break
            except Exception:  # noqa: S112
                continue
        if frontmost is None:
            return None
        bounds = frontmost.get("kCGWindowBounds", {})
        return {
            "title": str(frontmost.get("kCGWindowName", "") or ""),
            "owner": str(frontmost.get("kCGWindowOwnerName", "") or ""),
            "pid": int(frontmost.get("kCGWindowOwnerPID", 0) or 0),
            "bounds": {
                "x": float(bounds.get("X", 0)),
                "y": float(bounds.get("Y", 0)),
                "width": float(bounds.get("Width", 0)),
                "height": float(bounds.get("Height", 0)),
            },
        }
    except Exception:
        return None


def list_windows() -> list[dict[str, object]]:
    """List all on-screen windows with title, owner, pid, and bounds."""
    windows: list[dict[str, object]] = []
    try:
        infos = CGWindowListCopyWindowInfo(
            kCGWindowListOptionOnScreenOnly | kCGWindowListExcludeDesktopElements, 0
        )
        if not infos:
            return windows
        for w in infos:
            try:
                bounds = w.get("kCGWindowBounds", {})
                windows.append(
                    {
                        "title": str(w.get("kCGWindowName", "") or ""),
                        "owner": str(w.get("kCGWindowOwnerName", "") or ""),
                        "pid": int(w.get("kCGWindowOwnerPID", 0) or 0),
                        "layer": int(w.get("kCGWindowLayer", 0)),
                        "bounds": {
                            "x": float(bounds.get("X", 0)),
                            "y": float(bounds.get("Y", 0)),
                            "width": float(bounds.get("Width", 0)),
                            "height": float(bounds.get("Height", 0)),
                        },
                    }
                )
            except Exception:  # noqa: S112
                continue
    except Exception:  # noqa: S110
        pass
    return windows


def focus_window(pid: int) -> bool:
    """Bring the window owned by pid to the front."""
    workspace = NSWorkspace.sharedWorkspace()
    try:
        for app in workspace.runningApplications():
            if int(app.processIdentifier() or 0) == int(pid):
                app.activateWithOptions_(0)
                return True
    except Exception:  # noqa: S110
        pass
    return False
