"""Cross-platform computer interaction abstractions."""

from __future__ import annotations

import math
from contextlib import ExitStack
from dataclasses import dataclass
from typing import Any, Protocol

from PIL import Image

from .core import ConfigurationError, MacroniError

_NAMED_KEYS = {
    "alt",
    "backspace",
    "caps_lock",
    "cmd",
    "ctrl",
    "delete",
    "down",
    "end",
    "enter",
    "esc",
    "home",
    "left",
    "page_down",
    "page_up",
    "right",
    "shift",
    "space",
    "tab",
    "up",
    *(f"f{number}" for number in range(1, 13)),
}


def _is_finite_number(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and (not isinstance(value, float) or math.isfinite(value))
    )


@dataclass(frozen=True)
class ScreenInfo:
    width: int
    height: int


def get_primary_screen_size() -> tuple[int, int]:
    """Return logical dimensions using Tk's cross-platform display query."""
    import tkinter as tk

    root = tk.Tk()
    try:
        root.withdraw()
        return root.winfo_screenwidth(), root.winfo_screenheight()
    finally:
        root.destroy()


class ComputerBackend(Protocol):
    def grab_screen(self) -> Image.Image: ...

    def glide_to(self, x: float, y: float, fast: bool = False) -> None: ...

    def mouse_button(
        self, name: str, down: bool, x: float, y: float, clicks: int = 1
    ) -> None: ...

    def key_event(self, data: dict[str, Any], down: bool) -> None: ...

    def front_app(self) -> str: ...

    def scroll(self, x: float, y: float, dx: float, dy: float) -> None: ...


class ComputerController:
    """Validated operations over a platform-specific backend."""

    def __init__(
        self,
        backend: ComputerBackend,
        screen_size: tuple[int, int],
    ) -> None:
        if not isinstance(screen_size, tuple) or len(screen_size) != 2:
            raise ConfigurationError("screen_size must contain width and height")
        width, height = screen_size
        if (
            isinstance(width, bool)
            or isinstance(height, bool)
            or not isinstance(width, int)
            or not isinstance(height, int)
            or width <= 0
            or height <= 0
        ):
            raise ConfigurationError("screen dimensions must be positive integers")
        self._backend = backend
        self._screen = ScreenInfo(width, height)

    @property
    def screen(self) -> ScreenInfo:
        return self._screen

    def screenshot(self) -> Image.Image:
        image = self._backend.grab_screen()
        if not isinstance(image, Image.Image):
            raise MacroniError("computer backend returned an invalid screenshot")
        return image

    def validate_coordinate(self, x: float, y: float) -> None:
        if (
            isinstance(x, bool)
            or isinstance(y, bool)
            or not isinstance(x, (int, float))
            or not isinstance(y, (int, float))
        ):
            raise ValueError("x and y must be numeric screen coordinates")
        if (
            isinstance(x, float)
            and not math.isfinite(x)
            or isinstance(y, float)
            and not math.isfinite(y)
        ):
            raise ValueError("x and y must be finite screen coordinates")
        if not (0 <= x < self._screen.width and 0 <= y < self._screen.height):
            raise ValueError(
                f"coordinates must satisfy 0 <= x < {self._screen.width} "
                f"and 0 <= y < {self._screen.height}"
            )

    def move_mouse(self, x: float, y: float) -> None:
        self.validate_coordinate(x, y)
        self._backend.glide_to(x, y)

    def drag(self, start_x: float, start_y: float, end_x: float, end_y: float) -> None:
        self.validate_drag(start_x, start_y, end_x, end_y)
        self._backend.glide_to(start_x, start_y)
        try:
            self._backend.mouse_button("left", True, start_x, start_y)
            self._backend.glide_to(end_x, end_y)
        finally:
            self._backend.mouse_button("left", False, end_x, end_y)

    def click(
        self, x: float, y: float, button: str = "left", clicks: int = 1
    ) -> None:
        self.validate_click(x, y, button, clicks)
        self._backend.glide_to(x, y)
        for click_number in range(1, clicks + 1):
            try:
                self._backend.mouse_button(button, True, x, y, click_number)
            finally:
                self._backend.mouse_button(button, False, x, y, click_number)

    def validate_click(
        self, x: float, y: float, button: str = "left", clicks: int = 1
    ) -> None:
        if button not in ("left", "right", "middle"):
            raise ValueError("button must be one of: left, right, middle")
        if isinstance(clicks, bool) or not isinstance(clicks, int) or clicks not in (1, 2):
            raise ValueError("clicks must be 1 or 2")
        self.validate_coordinate(x, y)

    def validate_drag(
        self, start_x: float, start_y: float, end_x: float, end_y: float
    ) -> None:
        self.validate_coordinate(start_x, start_y)
        self.validate_coordinate(end_x, end_y)

    def scroll(self, x: float, y: float, dx: float, dy: float) -> None:
        self.validate_scroll(x, y, dx, dy)
        scroll = getattr(self._backend, "scroll", None)
        if not callable(scroll):
            raise MacroniError("computer backend does not support scrolling")
        scroll(x, y, dx, dy)

    def validate_scroll(self, x: float, y: float, dx: float, dy: float) -> None:
        self.validate_coordinate(x, y)
        if any(
            not _is_finite_number(value)
            for value in (dx, dy)
        ):
            raise ValueError("scroll offsets must be finite numbers")
        if not callable(getattr(self._backend, "scroll", None)):
            raise MacroniError("computer backend does not support scrolling")

    def type_text(self, text: str) -> int:
        if not isinstance(text, str):
            raise ValueError("text must be a string")
        for character in text:
            key = {"char": character}
            try:
                self._backend.key_event(key, True)
            finally:
                self._backend.key_event(key, False)
        return len(text)

    def press_key(self, key: str) -> None:
        key_data = self.validate_key(key)
        try:
            self._backend.key_event(key_data, True)
        finally:
            self._backend.key_event(key_data, False)

    def hotkey(self, keys: tuple[str, ...]) -> None:
        key_data = self.validate_hotkey(keys)
        with ExitStack() as cleanup:
            for key in key_data:
                cleanup.callback(self._backend.key_event, key, False)
                self._backend.key_event(key, True)

    @classmethod
    def validate_hotkey(cls, keys: tuple[str, ...]) -> list[dict[str, str]]:
        if not isinstance(keys, tuple) or len(keys) < 2:
            raise ValueError("hotkey requires a tuple of at least two key names")
        if any(not isinstance(key, str) or not key for key in keys):
            raise ValueError("hotkey keys must be non-empty strings")
        return [cls.validate_key(key) for key in keys]

    @staticmethod
    def validate_key(key: str) -> dict[str, str]:
        if not isinstance(key, str) or not key:
            raise ValueError("key must be a non-empty key name")
        if len(key) == 1:
            return {"char": key}
        if key not in _NAMED_KEYS:
            raise ValueError(f"unsupported key name: {key}")
        return {"name": key}

    def front_app(self) -> str:
        value = self._backend.front_app()
        if not isinstance(value, str):
            raise MacroniError("computer backend returned an invalid active-window label")
        return value
