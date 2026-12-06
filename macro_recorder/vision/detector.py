"""Conservative OpenCV and accessibility UI element detection."""

from __future__ import annotations

import cv2
import numpy as np
from PIL import Image

from .core import (
    AccessibilityElement,
    Bounds,
    ScreenMetadata,
    TextRegion,
    UIElement,
)


class OpenCVUIDetector:
    def detect(
        self,
        image: Image.Image,
        metadata: ScreenMetadata,
        text: tuple[TextRegion, ...],
        accessibility: tuple[AccessibilityElement, ...],
    ) -> tuple[UIElement, ...]:
        elements: list[UIElement] = []
        elements.extend(self._from_accessibility(accessibility))
        elements.extend(self._from_visuals(image, metadata, text))
        return tuple(self._deduplicate(elements))

    @staticmethod
    def _from_accessibility(
        accessibility: tuple[AccessibilityElement, ...],
    ) -> list[UIElement]:
        elements: list[UIElement] = []
        for index, item in enumerate(accessibility, start=1):
            if item.type == "unknown":
                continue
            elements.append(
                UIElement(
                    id=f"element_{index:03d}",
                    type=item.type,
                    label=item.label,
                    bounds=item.bounds,
                    confidence=0.98,
                    source="accessibility",
                    capabilities=("inspect", "click")
                    if item.type
                    in {
                        "button",
                        "text_field",
                        "search_field",
                        "checkbox",
                        "radio_button",
                        "dropdown",
                    }
                    else ("inspect",),
                    description=item.description,
                )
            )
        return elements

    @staticmethod
    def _from_visuals(
        image: Image.Image,
        metadata: ScreenMetadata,
        text: tuple[TextRegion, ...],
    ) -> list[UIElement]:
        rgb = np.asarray(image.convert("RGB"))
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
        edges = cv2.Canny(gray, 80, 160)
        contours, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
        elements: list[UIElement] = []
        count = 0
        scale_x = metadata.pixel_width / metadata.logical_width
        scale_y = metadata.pixel_height / metadata.logical_height
        for contour in contours:
            x, y, width, height = cv2.boundingRect(contour)
            logical_width = width / scale_x
            logical_height = height / scale_y
            if width < 12 or height < 12:
                continue
            if logical_width > metadata.logical_width or logical_height > metadata.logical_height:
                continue
            element_type: str | None = None
            capabilities: tuple[str, ...] = ("inspect",)
            if 25 <= logical_width <= 360 and 15 <= logical_height <= 100:
                element_type = "button"
                capabilities = ("inspect", "click")
            elif logical_width >= 80 and 20 <= logical_height <= 60:
                element_type = "text_field"
                capabilities = ("inspect", "click", "type")
            elif 8 <= logical_width <= 35 and 8 <= logical_height <= 35:
                element_type = "checkbox"
                capabilities = ("inspect", "click")
            elif 30 <= logical_width <= 700 and 80 <= logical_height <= 550:
                element_type = "dialog"
                capabilities = ("inspect",)
            if element_type is None:
                continue
            bounds = Bounds(
                x / scale_x,
                y / scale_y,
                logical_width,
                logical_height,
            )
            label = OpenCVUIDetector._label_for_bounds(bounds, text)
            count += 1
            elements.append(
                UIElement(
                    id=f"element_visual_{count:03d}",
                    type=element_type,
                    label=label,
                    bounds=bounds,
                    confidence=0.55 if element_type in {"checkbox", "dialog"} else 0.65,
                    source="opencv",
                    capabilities=capabilities,
                )
            )
        return elements

    @staticmethod
    def _label_for_bounds(bounds: Bounds, text: tuple[TextRegion, ...]) -> str:
        matches: list[str] = []
        for region in text:
            region_center = region.bounds.center
            if (
                bounds.x <= region_center.x <= bounds.x + bounds.width
                and bounds.y <= region_center.y <= bounds.y + bounds.height
            ):
                matches.append(region.text)
        return " ".join(matches[:8]) or ""

    @staticmethod
    def _deduplicate(elements: list[UIElement]) -> list[UIElement]:
        result: list[UIElement] = []
        for element in sorted(elements, key=lambda item: (item.bounds.y, item.bounds.x)):
            duplicate = next(
                (
                    existing
                    for existing in result
                    if existing.type == element.type
                    and abs(existing.bounds.center.x - element.bounds.center.x) <= 8
                    and abs(existing.bounds.center.y - element.bounds.center.y) <= 8
                ),
                None,
            )
            if duplicate is not None:
                if element.confidence > duplicate.confidence:
                    result.remove(duplicate)
                    result.append(element)
                continue
            result.append(element)
        return [
            UIElement(
                id=f"element_{index:03d}",
                type=element.type,
                label=element.label,
                bounds=element.bounds,
                confidence=element.confidence,
                source=element.source,
                capabilities=element.capabilities,
                description=element.description,
            )
            for index, element in enumerate(result, start=1)
        ]
