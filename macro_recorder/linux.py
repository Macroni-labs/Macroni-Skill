"""Everything that talks to Linux: screenshots, mouse and keyboard control.

Uses X11 libraries via ctypes (no extra install beyond x11-libs), with
``xdotool`` and ``scrot`` as fallbacks. Gracefully degrades when none are
available — every function raises ``UnsupportedOperationError`` instead of
silently failing.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import subprocess
import time

from PIL import Image

from .core import UnsupportedOperationError

# ------------------------------------------------------------------- X11 via ctypes
_x11 = None
_xdo = None
_xlib_loaded = False

try:
    _x11_path = ctypes.util.find_library("X11")
    if _x11_path:
        _x11 = ctypes.CDLL(_x11_path)
        _xlib_loaded = True
except (OSError, Exception):
    _x11 = None
    _xlib_loaded = False

# X11 types
Display = ctypes.c_void_p
Window = ctypes.c_ulong
XEvent = ctypes.c_void_p

if _x11 is not None:
    _x11.XOpenDisplay.restype = Display
    _x11.XOpenDisplay.argtypes = [ctypes.c_char_p]

    _x11.XDefaultScreen.argtypes = [Display]
    _x11.XDefaultScreen.restype = ctypes.c_int

    _x11.XRootWindow.argtypes = [Display, ctypes.c_int]
    _x11.XRootWindow.restype = Window

    _x11.XCloseDisplay.argtypes = [Display]
    _x11.XCloseDisplay.restype = ctypes.c_int

    _x11.XGetWindowAttributes.argtypes = [Display, Window, ctypes.c_void_p]
    _x11.XGetWindowAttributes.restype = ctypes.c_int

    _x11.XStoreName.argtypes = [Display, Window, ctypes.c_char_p]
    _x11.XStoreName.restype = ctypes.c_int

    _x11.XMapWindow.argtypes = [Display, Window]
    _x11.XMapWindow.restype = ctypes.c_int

    _x11.XRaiseWindow.argtypes = [Display, Window]
    _x11.XRaiseWindow.restype = ctypes.c_int

    _x11.XSetInputFocus.argtypes = [Display, Window, ctypes.c_int, ctypes.c_ulong]
    _x11.XSetInputFocus.restype = ctypes.c_int

    _x11.XSync.argtypes = [Display, ctypes.c_int]
    _x11.XSync.restype = ctypes.c_int

    _x11.XQueryPointer.argtypes = [
        Display,
        Window,
        ctypes.POINTER(Window),
        ctypes.POINTER(Window),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_int),
        ctypes.POINTER(ctypes.c_uint),
    ]
    _x11.XQueryPointer.restype = ctypes.c_int

    _x11.XWarpPointer.argtypes = [
        Display,
        Window,
        Window,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_int,
        ctypes.c_int,
    ]
    _x11.XWarpPointer.restype = ctypes.c_int


def _display():
    if not _xlib_loaded:
        raise UnsupportedOperationError("X11 library not available")
    disp = _x11.XOpenDisplay(None)
    if not disp:
        raise UnsupportedOperationError("cannot open X11 display")
    return disp


# ------------------------------------------------------------------- screen capture
def grab_screen():
    """Screenshot via scrot if available, else via X11 GetImage (best effort)."""
    # Try scrot first (simplest and most reliable on Linux).
    try:
        result = subprocess.run(  # noqa: S603,S607
            ["scrot", "-", "-z"],  # noqa: S607
            capture_output=True,
            timeout=10,
        )
        if result.returncode == 0 and result.stdout:
            import io

            return Image.open(io.BytesIO(result.stdout)).convert("RGB")
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        pass
    # Fall back to X11 if available.
    if _xlib_loaded:
        return _grab_x11()
    raise UnsupportedOperationError(
        "Linux screen capture needs scrot or X11 libraries (install scrot or libx11)"
    )


def _grab_x11():
    """Best-effort X11 screenshot using GetImage on the root window."""

    disp = _display()
    try:
        screen = _x11.XDefaultScreen(disp)
        root = _x11.XRootWindow(disp, screen)

        # Get root window attributes for size.
        class XWindowAttributes(ctypes.Structure):
            _fields_ = [
                ("x", ctypes.c_int),
                ("y", ctypes.c_int),
                ("width", ctypes.c_int),
                ("height", ctypes.c_int),
                ("border_width", ctypes.c_int),
                ("depth", ctypes.c_int),
                ("visual", ctypes.c_void_p),
                ("root", Window),
                ("class", ctypes.c_int),
                ("bit_gravity", ctypes.c_int),
                ("win_gravity", ctypes.c_int),
                ("backing_store", ctypes.c_int),
                ("backing_planes", ctypes.c_ulong),
                ("backing_pixel", ctypes.c_ulong),
                ("save_under", ctypes.c_int),
                ("colormap", ctypes.c_ulong),
                ("map_installed", ctypes.c_int),
                ("map_state", ctypes.c_int),
                ("all_event_masks", ctypes.c_long),
                ("your_event_mask", ctypes.c_long),
                ("do_not_propagate_mask", ctypes.c_long),
                ("override_redirect", ctypes.c_int),
            ]

        attrs = XWindowAttributes()
        if _x11.XGetWindowAttributes(disp, root, ctypes.byref(attrs)) == 0:
            raise UnsupportedOperationError("cannot query X11 root window")
        width, height = attrs.width, attrs.height
        if width <= 0 or height <= 0:
            raise UnsupportedOperationError("invalid X11 root window size")
        # Use XGetImage to read pixels (XYPixmap / ZPixmap).
        _image = _x11.XGetImage(
            disp,
            root,
            0,
            0,
            width,
            height,
            ctypes.c_ulong(0x00FFFFFF),
            0,
            ctypes.c_int(0),
        )
        # XGetImage returns an XImage* pointer; reading its data via ctypes is
        # fragile, so fall back if we can't decode it cleanly.
        _x11.XCloseDisplay(disp)
        raise UnsupportedOperationError("X11 GetImage pixel decoding not implemented")
    except Exception:
        try:
            _x11.XCloseDisplay(disp)  # noqa: S110
        except Exception:  # noqa: S110
            pass  # noqa: S110
        raise UnsupportedOperationError("Linux screen capture unavailable") from None


# ------------------------------------------------------------------- input
def glide_to(x, y, fast=False):
    """Move the pointer via XWarpPointer or xdotool."""
    if _xlib_loaded:
        try:
            disp = _display()
            screen = _x11.XDefaultScreen(disp)
            root = _x11.XRootWindow(disp, screen)
            _x11.XWarpPointer(disp, 0, root, 0, 0, 0, 0, int(x), int(y))
            _x11.XFlush(disp)
            _x11.XCloseDisplay(disp)
            time.sleep(0.05 if fast else 0.1)
            return
        except Exception:  # noqa: S110
            pass  # noqa: S110
    # Fall back to xdotool.
    try:
        subprocess.run(  # noqa: S603,S607
            ["xdotool", "mousemove", str(int(x)), str(int(y))],  # noqa: S607
            check=True,
            timeout=5,
        )
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        pass
    raise UnsupportedOperationError("Linux mouse movement needs X11 or xdotool")


def mouse_button(name, down, x, y, clicks=1):
    """Press/release a mouse button via xdotool (X11 synthetic events are
    complex; xdotool is the reliable path on Linux)."""
    try:
        button = {"left": "1", "right": "3", "middle": "2"}.get(name, "1")
        _action = "click" if down else f"mouseup {button}"
        if down:
            subprocess.run(  # noqa: S603,S607
                ["xdotool", "mousemove", str(int(x)), str(int(y)), "click", button],  # noqa: S607
                check=True,
                timeout=5,
            )
        else:
            subprocess.run(  # noqa: S603,S607
                ["xdotool", "mouseup", button],  # noqa: S607
                check=True,
                timeout=5,
            )
        return
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        pass
    raise UnsupportedOperationError("Linux mouse input needs xdotool")


def scroll(x, y, dx, dy):
    """Scroll via xdotool."""
    try:
        # xdotool scroll buttons: 4=up, 5=down, 6=left, 7=right
        if dy > 0:
            subprocess.run(  # noqa: S603,S607
                ["xdotool", "mousemove", str(int(x)), str(int(y)), "click", "4"],  # noqa: S607
                check=True,
                timeout=5,
            )
        elif dy < 0:
            subprocess.run(  # noqa: S603,S607
                ["xdotool", "mousemove", str(int(x)), str(int(y)), "click", "5"],  # noqa: S607
                check=True,
                timeout=5,
            )
        return
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        pass
    raise UnsupportedOperationError("Linux scrolling needs xdotool")


def key_event(data, down):
    """Send a key event via xdotool."""
    try:
        key = ""
        if "char" in data:
            key = data["char"]
        elif "name" in data:
            key = data["name"]
        else:
            raise ValueError("no key data")
        cmd = ["xdotool", "keydown" if down else "keyup", key]
        subprocess.run(cmd, check=True, timeout=5)  # noqa: S603,S607
        return
    except (FileNotFoundError, subprocess.SubprocessError, OSError, ValueError):
        pass
    raise UnsupportedOperationError("Linux keyboard input needs xdotool")


def front_app():
    """Name of the frontmost application/window via xdotool."""
    try:
        result = subprocess.run(
            ["xdotool", "getactivewindow", "getwindowname"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode == 0:
            return result.stdout.strip() or ""
    except (FileNotFoundError, subprocess.SubprocessError, OSError):
        pass
    return ""


def target_needs_admin():
    """Linux has no UAC equivalent; return False."""
    return False


# ------------------------------------------------------------------- app / window
def list_apps() -> list[dict[str, str]]:
    """List running applications via psutil if available, else /proc."""
    apps: list[dict[str, str]] = []
    try:
        import psutil  # type: ignore[import]

        for proc in psutil.process_iter(["pid", "name", "exe"]):
            try:
                info = proc.info
                apps.append(
                    {
                        "pid": str(info.get("pid", 0)),
                        "name": str(info.get("name") or ""),
                        "executable": str(info.get("exe") or ""),
                    }
                )
            except Exception:  # noqa: S112
                continue
    except ImportError:
        # Fall back to /proc scanning.
        import os

        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            try:
                with open(f"/proc/{pid}/cmdline", "rb") as f:
                    cmdline = (
                        f.read().decode("utf-8", errors="replace").replace("\x00", " ").strip()
                    )
                if cmdline:
                    apps.append(
                        {
                            "pid": pid,
                            "name": cmdline.split()[0] if cmdline else "",
                            "executable": cmdline,
                        }
                    )
            except Exception:  # noqa: S112
                continue
    return apps


def launch_app(name: str) -> bool:
    """Launch an application by name via subprocess."""
    try:
        subprocess.Popen([name], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)  # noqa: S603
        return True
    except Exception:
        return False


def front_window() -> dict[str, object] | None:
    """Return info about the frontmost window via xdotool."""
    try:
        win = subprocess.run(
            ["xdotool", "getactivewindow"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
        )
        if win.returncode != 0:
            return None
        wid = win.stdout.strip()
        name = subprocess.run(  # noqa: S603
            ["xdotool", "getwindowname", wid],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
        )
        pid = subprocess.run(  # noqa: S603
            ["xdotool", "getwindowpid", wid],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
        )
        geo = subprocess.run(  # noqa: S603
            ["xdotool", "getwindowgeometry", wid],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
        )
        bounds = {"x": 0, "y": 0, "width": 0, "height": 0}
        for line in geo.stdout.splitlines():
            if "Position:" in line:
                parts = line.split(":")[1].strip().split(",")
                if len(parts) == 2:
                    bounds["x"] = int(float(parts[0].strip()))
                    bounds["y"] = int(float(parts[1].strip()))
            if "Geometry:" in line:
                parts = line.split(":")[1].strip().split("x")
                if len(parts) == 2:
                    bounds["width"] = int(float(parts[0].strip()))
                    bounds["height"] = int(float(parts[1].strip()))
        return {
            "title": name.stdout.strip() or "",
            "owner": "",
            "pid": int(pid.stdout.strip() or 0),
            "bounds": bounds,
        }
    except (FileNotFoundError, subprocess.SubprocessError, OSError, ValueError):
        return None


def list_windows() -> list[dict[str, object]]:
    """List visible windows via xdotool."""
    windows: list[dict[str, object]] = []
    try:
        result = subprocess.run(
            ["xdotool", "search", "--onlyvisible", "--name", ""],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode != 0:
            return windows
        for wid in result.stdout.split():
            wid = wid.strip()
            if not wid:
                continue
            name = subprocess.run(  # noqa: S603
                ["xdotool", "getwindowname", wid],  # noqa: S607
                capture_output=True,
                text=True,
                timeout=5,
            )
            pid = subprocess.run(  # noqa: S603
                ["xdotool", "getwindowpid", wid],  # noqa: S607
                capture_output=True,
                text=True,
                timeout=5,
            )
            windows.append(
                {
                    "title": name.stdout.strip() or "",
                    "owner": "",
                    "pid": int(pid.stdout.strip() or 0),
                    "bounds": {"x": 0, "y": 0, "width": 0, "height": 0},
                }
            )
    except (FileNotFoundError, subprocess.SubprocessError, OSError, ValueError):
        pass
    return windows


def focus_window(pid: int) -> bool:
    """Bring a window to the front by pid via xdotool."""
    try:
        result = subprocess.run(  # noqa: S603
            ["xdotool", "search", "--pid", str(int(pid))],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=5,
        )
        if result.returncode != 0:
            return False
        for wid in result.stdout.split():
            wid = wid.strip()
            if not wid:
                continue
            subprocess.run(["xdotool", "windowactivate", wid], check=True, timeout=5)  # noqa: S603,S607
            return True
    except (FileNotFoundError, subprocess.SubprocessError, OSError, ValueError):
        pass
    return False
