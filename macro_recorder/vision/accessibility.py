"""Accessibility provider interfaces and platform implementations."""

from __future__ import annotations

import sys
from typing import Any, cast

from .core import (
    AccessibilityElement,
    AccessibilityUnavailableError,
    Bounds,
    ScreenMetadata,
)


class UnsupportedAccessibilityProvider:
    name = "unsupported"
    available = False

    def inspect(self, metadata: ScreenMetadata) -> tuple[AccessibilityElement, ...]:
        raise AccessibilityUnavailableError(
            "native accessibility inspection is unsupported on this platform"
        )


class MacOSAccessibilityProvider:
    name = "macos_ax"

    def __init__(self) -> None:
        self.available = sys.platform == "darwin"

    def inspect(self, metadata: ScreenMetadata) -> tuple[AccessibilityElement, ...]:
        if not self.available:
            raise AccessibilityUnavailableError("macOS accessibility is unavailable outside macOS")
        try:
            from AppKit import NSWorkspace
            from ApplicationServices import (
                AXUIElementCopyAttributeValue,
                AXUIElementCreateApplication,
            )
        except ImportError as exc:
            raise AccessibilityUnavailableError(
                "macOS accessibility dependencies are unavailable"
            ) from exc

        app = NSWorkspace.sharedWorkspace().frontmostApplication()
        if app is None:
            return ()
        root = AXUIElementCreateApplication(app.processIdentifier())
        if root is None:
            return ()
        return self._inspect_element(
            root,
            AXUIElementCopyAttributeValue,
            metadata,
            parent_id=None,
            depth=0,
        )

    def _inspect_element(
        self,
        element: object,
        copy_attribute: object,
        metadata: ScreenMetadata,
        parent_id: str | None,
        depth: int,
    ) -> tuple[AccessibilityElement, ...]:
        if depth > 8:
            return ()
        attributes = self._attributes(element, copy_attribute)
        role = str(attributes.get("AXRole", ""))
        label = str(attributes.get("AXTitle", attributes.get("AXDescription", "")))
        description = str(attributes.get("AXDescription", ""))
        bounds = self._bounds(attributes.get("AXPosition"), attributes.get("AXSize"), metadata)
        if bounds is None:
            return ()
        element_id = f"ax_{depth}_{len(role)}_{len(label)}"
        result = [
            AccessibilityElement(
                type=self._role_type(role),
                label=label,
                description=description,
                bounds=bounds,
                enabled=bool(attributes.get("AXEnabled", True)),
                focused=bool(attributes.get("AXFocused", False)),
                selected=bool(attributes.get("AXSelected", False)),
                parent_id=parent_id,
                role=role,
            )
        ]
        children = attributes.get("AXChildren", ())
        if isinstance(children, (list, tuple)):
            for child in children[:100]:
                result.extend(
                    self._inspect_element(
                        child,
                        copy_attribute,
                        metadata,
                        parent_id=element_id,
                        depth=depth + 1,
                    )
                )
        return tuple(result)

    @staticmethod
    def _attributes(element: object, copy_attribute: object) -> dict[str, object]:
        attribute_names = (
            "AXRole",
            "AXTitle",
            "AXDescription",
            "AXPosition",
            "AXSize",
            "AXEnabled",
            "AXFocused",
            "AXSelected",
            "AXChildren",
        )
        attributes: dict[str, object] = {}
        if not callable(copy_attribute):
            return attributes
        for name in attribute_names:
            try:
                value = copy_attribute(element, name)
            except (TypeError, ValueError, OSError):
                continue
            if isinstance(value, tuple) and len(value) == 2:
                error, value = value
                if error:
                    continue
            if value is not None:
                attributes[name] = value
        return attributes

    @staticmethod
    def _role_type(role: str) -> str:
        mapping = {
            "AXButton": "button",
            "AXTextField": "text_field",
            "AXSearchField": "search_field",
            "AXCheckBox": "checkbox",
            "AXRadioButton": "radio_button",
            "AXPopUpButton": "dropdown",
            "AXMenu": "menu",
            "AXTabGroup": "tabs",
            "AXWindow": "window",
        }
        return mapping.get(role, "unknown")

    @staticmethod
    def _bounds(position: object, size: object, metadata: ScreenMetadata) -> Bounds | None:
        if position is None or size is None:
            return None
        try:
            if hasattr(position, "x") and hasattr(position, "y"):
                position_value = cast(Any, position)
                x = float(position_value.x)
                y = float(position_value.y)
            elif isinstance(position, (list, tuple)) and len(position) >= 2:
                x = float(position[0])
                y = float(position[1])
            else:
                return None
            if hasattr(size, "width") and hasattr(size, "height"):
                size_value = cast(Any, size)
                width = float(size_value.width)
                height = float(size_value.height)
            elif isinstance(size, (list, tuple)) and len(size) >= 2:
                width = float(size[0])
                height = float(size[1])
            else:
                return None
        except (AttributeError, IndexError, KeyError, TypeError, ValueError):
            return None
        if x < 0 or y < 0 or width <= 0 or height <= 0:
            return None
        if x + width > metadata.logical_width or y + height > metadata.logical_height:
            return None
        return Bounds(x, y, width, height)
