"""Picks the right system backend for this computer.
Every other file calls osapi.grab_screen(), osapi.mouse_button(), and so on,
without needing to know whether it is running on macOS, Windows, or Linux."""

import sys

if sys.platform == "darwin":
    from .macos import *  # noqa: F401,F403
elif sys.platform.startswith("win"):
    from .windows import *  # noqa: F401,F403
elif sys.platform.startswith("linux"):
    from .linux import *  # noqa: F401,F403
else:
    from .core import UnsupportedOperationError

    def grab_screen():
        raise UnsupportedOperationError("screen capture is unsupported on this platform")

    def glide_to(x, y, fast=False):
        raise UnsupportedOperationError("mouse movement is unsupported on this platform")

    def mouse_button(name, down, x, y, clicks=1):
        raise UnsupportedOperationError("mouse input is unsupported on this platform")

    def scroll(x, y, dx, dy):
        raise UnsupportedOperationError("scrolling is unsupported on this platform")

    def key_event(data, down):
        raise UnsupportedOperationError("keyboard input is unsupported on this platform")

    def front_app():
        raise UnsupportedOperationError("active-window access is unsupported on this platform")

    def list_apps():
        raise UnsupportedOperationError("app enumeration is unsupported on this platform")

    def launch_app(name):
        raise UnsupportedOperationError("app launching is unsupported on this platform")

    def front_window():
        raise UnsupportedOperationError("window access is unsupported on this platform")

    def list_windows():
        raise UnsupportedOperationError("window enumeration is unsupported on this platform")

    def focus_window(pid):
        raise UnsupportedOperationError("window focus is unsupported on this platform")
