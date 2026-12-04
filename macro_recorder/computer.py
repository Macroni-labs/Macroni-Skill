"""Cross-platform computer interaction abstractions."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Protocol

from PIL import Image

from .core import ConfigurationError, MacroniError


@dataclass(frozen=True)
class ScreenInfo:
    width: int
    height: int


class ComputerBackend(Protocol):
    def grab_screen(self) -> Image.Image: ...

    def glide_to(self, x: float, y: float, fast: bool = False) -> None: ...

    def mouse_button(
        self, name: str, down: bool, x: float, y: float, clicks: int = 1
    ) -> None: ...

    def key_event(self, data: dict[str, Any], down: bool) -> None: ...

    def front_app(self) -> str: ...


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

    def click(
        self, x: float, y: float, button: str = "left", clicks: int = 1
    ) -> None:
        if button not in ("left", "right", "middle"):
            raise ValueError("button must be one of: left, right, middle")
        if isinstance(clicks, bool) or not isinstance(clicks, int) or clicks not in (1, 2):
            raise ValueError("clicks must be 1 or 2")
        self.validate_coordinate(x, y)
        self._backend.glide_to(x, y)
        self._backend.mouse_button(button, True, x, y, clicks)
        self._backend.mouse_button(button, False, x, y, clicks)

    def scroll(self, x: float, y: float, dx: float, dy: float) -> None:
        self.validate_coordinate(x, y)
        scroll = getattr(self._backend, "scroll", None)
        if not callable(scroll):
            raise MacroniError("computer backend does not support scrolling")
        scroll(x, y, dx, dy)

    def type_text(self, text: str) -> int:
        if not isinstance(text, str):
            raise ValueError("text must be a string")
        for character in text:
            self._backend.key_event({"char": character}, True)
            self._backend.key_event({"char": character}, False)
        return len(text)

    def front_app(self) -> str:
        value = self._backend.front_app()
        return value if isinstance(value, str) else ""
