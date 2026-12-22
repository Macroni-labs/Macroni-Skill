"""Windows accessibility provider via UI Automation (COM).

Uses only the standard library (ctypes/comtypes-free) where possible, falling
back to the optional ``pywinauto`` or ``comtypes`` packages when available for
richer tree inspection. Without those, a small COM helper exposes the desktop
and foreground window so the agent can at least read the app in focus.

This keeps Windows on parity with macOS accessibility inspection while staying
dependency-light by default.
"""

from __future__ import annotations

import sys
from typing import Any, cast

from .core import (
    AccessibilityElement,
    AccessibilityUnavailableError,
    Bounds,
    ScreenMetadata,
)


def _com_available() -> bool:
    try:
        import win32com.client  # noqa: F401  (optional)

        return True
    except ImportError:
        return False


def _ctypes_com_available() -> bool:
    """True if we can drive IUIAutomation through ctypes (no extra install)."""
    if sys.platform != "win32":
        return False
    try:
        import ctypes  # noqa: F401
        from ctypes import wintypes  # noqa: F401

        return True
    except ImportError:
        return False


class WindowsAccessibilityProvider:
    """Inspect the Windows UI Automation tree of the foreground application."""

    name = "windows_ui_a"

    def __init__(self) -> None:
        self.available = sys.platform == "win32" and (_com_available() or _ctypes_com_available())
        self._ui_automation: Any = None
        self._desktop: Any = None

    def _ensure(self) -> None:
        if not self.available:
            raise AccessibilityUnavailableError(
                "Windows UI Automation is unavailable on this platform"
            )
        if self._ui_automation is None:
            try:
                import win32com.client  # type: ignore[import]

                self._ui_automation = win32com.client.Dispatch("CUIAutomation.UIAutomation")
                self._desktop = self._ui_automation.GetRootElement()
            except ImportError:
                # Fall back to a minimal ctypes-based handle: we can still
                # report the foreground window even without a full tree walk.
                self._ui_automation = "ctypes"
                self._desktop = None

    def inspect(self, metadata: ScreenMetadata) -> tuple[AccessibilityElement, ...]:
        """Return accessibility elements for the foreground application."""
        if not self.available:
            raise AccessibilityUnavailableError(
                "Windows accessibility inspection is unavailable outside Windows"
            )
        self._ensure()
        if self._ui_automation == "ctypes":
            return self._inspect_ctypes(metadata)
        return self._inspect_com(metadata, cast(Any, self._desktop))

    # ------------------------------------------------------------------ COM path
    def _inspect_com(
        self, metadata: ScreenMetadata, root: Any, depth: int = 0
    ) -> tuple[AccessibilityElement, ...]:
        if depth > 8:
            return ()
        elements: list[AccessibilityElement] = []  # noqa: F841
        try:
            name = cast(Any, root).CurrentName or ""
            class_name = cast(Any, root).CurrentClassName or ""
            automation_id = cast(Any, root).CurrentAutomationId or ""
            control_type = cast(Any, root).CurrentControlType or 0
            bounding = cast(Any, root).CurrentBoundingRectangle
        except Exception:
            return ()
        label = name or automation_id or class_name or ""
        element_type = self._control_type_name(control_type)
        bounds = self._rect_to_bounds(bounding, metadata)
        if bounds is None:
            return ()
        enabled = True
        try:
            enabled = bool(cast(Any, root).IsEnabled)
        except Exception:  # noqa: S110
            pass
        focused = False
        try:
            focused = bool(cast(Any, root).HasKeyboardFocus)
        except Exception:  # noqa: S110
            pass
        element_id = f"win_ax_{depth}_{control_type}_{len(label)}"  # noqa: F841
        result = [
            AccessibilityElement(
                type=element_type,
                label=label,
                description=class_name,
                bounds=bounds,
                enabled=enabled,
                focused=focused,
                selected=False,
                parent_id=None,
                role=f"{control_type}",
            )
        ]
        try:
            children = cast(Any, root).FindAllBuildCache(
                cast(Any, self._ui_automation).TrueCondition,
                cast(Any, self._ui_automation).CacheRequest(),
            )
            count = children.Length if children is not None else 0
            for index in range(min(count, 100)):
                try:
                    child = children.GetElement(index)
                except Exception:  # noqa: S112
                    continue
                result.extend(
                    self._inspect_com(
                        metadata,
                        child,
                        depth=depth + 1,
                    )
                )
        except Exception:  # noqa: S110
            pass
        return tuple(result)

    @staticmethod
    def _control_type_name(control_type: int) -> str:
        mapping = {
            50000: "button",
            50001: "calendar",
            50002: "check_box",
            50003: "combo_box",
            50004: "edit",
            50005: "hyperlink",
            50006: "image",
            50007: "list_item",
            50008: "list",
            50009: "menu",
            50010: "menu_bar",
            50011: "menu_item",
            50012: "progress_bar",
            50013: "radio_button",
            50014: "scroll_bar",
            50015: "slider",
            50016: "spinner",
            50017: "status_bar",
            50018: "tab",
            50019: "tab_item",
            50020: "text",
            50021: "tool_bar",
            50022: "tool_tip",
            50023: "tree",
            50024: "tree_item",
            50025: "window",
            50026: "pane",
            50027: "group",
            50028: "document",
            50029: "split_button",
            50030: "title_bar",
        }
        return mapping.get(control_type, "unknown")

    @staticmethod
    def _rect_to_bounds(rect: Any, metadata: ScreenMetadata) -> Bounds | None:
        try:
            left = float(rect.left)
            top = float(rect.top)
            right = float(rect.right)
            bottom = float(rect.bottom)
        except Exception:
            return None
        width = right - left
        height = bottom - top
        if width <= 0 or height <= 0:
            return None
        try:
            validate = __import__(
                "macro_recorder.vision.core", fromlist=["validate_bounds"]
            ).validate_bounds
        except Exception:
            validate = None  # type: ignore[assignment]
        bounds = Bounds(left, top, width, height)
        if validate is not None:
            try:
                validate(bounds, metadata)
            except ValueError:
                return None
        return bounds

    # ------------------------------------------------------------------ ctypes fallback path
    def _inspect_ctypes(self, metadata: ScreenMetadata) -> tuple[AccessibilityElement, ...]:
        """Minimal fallback: report only the foreground window (no tree walk)."""
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ()
        length = user32.GetWindowTextLengthW(hwnd)
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value or ""
        rect = wintypes.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return ()
        bounds = Bounds(
            float(rect.left),
            float(rect.top),
            float(rect.right - rect.left),
            float(rect.bottom - rect.top),
        )
        element = AccessibilityElement(
            type="window",
            label=title,
            description="foreground window",
            bounds=bounds,
            enabled=True,
            focused=True,
            selected=False,
            parent_id=None,
            role="window",
        )
        return (element,)
