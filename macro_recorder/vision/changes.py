"""Synthetic screenshot comparison and change summaries."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np
from PIL import Image

from .core import Bounds, Observation


@dataclass(frozen=True)
class ScreenChange:
    kind: str
    bounds: Bounds
    confidence: float
    summary: str


class ChangeDetector:
    def compare(
        self,
        before: Observation | None,
        after: Observation,
        before_image: Image.Image | None = None,
        after_image: Image.Image | None = None,
        threshold: float = 12.0,
    ) -> tuple[ScreenChange, ...]:
        if before is None:
            return (
                ScreenChange(
                    "initial",
                    Bounds(0, 0, after.screen.logical_width, after.screen.logical_height),
                    1.0,
                    "initial screen observation",
                ),
            )
        if before.fingerprint == after.fingerprint:
            return ()
        if before_image is None or after_image is None:
            return (
                ScreenChange(
                    "changed",
                    Bounds(0, 0, after.screen.logical_width, after.screen.logical_height),
                    0.75,
                    "screen fingerprint changed",
                ),
            )

        before_array = cv2.cvtColor(np.asarray(before_image.convert("RGB")), cv2.COLOR_RGB2GRAY)
        after_array = cv2.cvtColor(np.asarray(after_image.convert("RGB")), cv2.COLOR_RGB2GRAY)
        if before_array.shape != after_array.shape:
            return (
                ScreenChange(
                    "changed",
                    Bounds(0, 0, after.screen.logical_width, after.screen.logical_height),
                    0.75,
                    "screen size changed",
                ),
            )
        difference = cv2.absdiff(before_array, after_array)
        _, changed = cv2.threshold(difference, threshold, 255, cv2.THRESH_BINARY)
        changed_ratio = float(np.count_nonzero(changed)) / float(changed.size)
        if changed_ratio < 0.001:
            return ()
        contours, _ = cv2.findContours(changed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        scale_x = after.screen.pixel_width / after.screen.logical_width
        scale_y = after.screen.pixel_height / after.screen.logical_height
        changes: list[ScreenChange] = []
        for contour in contours:
            x, y, width, height = cv2.boundingRect(contour)
            if width < 4 or height < 4:
                continue
            bounds = Bounds(x / scale_x, y / scale_y, width / scale_x, height / scale_y)
            kind = self._classify_region(before, after, bounds)
            changes.append(
                ScreenChange(
                    kind,
                    bounds,
                    min(1.0, max(0.5, changed_ratio * 4)),
                    f"{kind} in changed region",
                )
            )
        return tuple(sorted(changes, key=lambda item: item.bounds.y)[:100])

    @staticmethod
    def _classify_region(
        before: Observation,
        after: Observation,
        bounds: Bounds,
    ) -> str:
        before_ids = {
            element.id
            for element in before.elements
            if bounds.x <= element.center.x <= bounds.x + bounds.width
            and bounds.y <= element.center.y <= bounds.y + bounds.height
        }
        after_ids = {
            element.id
            for element in after.elements
            if bounds.x <= element.center.x <= bounds.x + bounds.width
            and bounds.y <= element.center.y <= bounds.y + bounds.height
        }
        if not before_ids and after_ids:
            return "added"
        if before_ids and not after_ids:
            return "removed"
        if before_ids and after_ids:
            return "changed"
        return "layout"
