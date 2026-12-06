"""Typed vision contracts and observation models."""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from math import isfinite
from typing import Protocol

from PIL import Image

from macro_recorder.core import MacroniError


class VisionError(MacroniError):
    """Base exception for vision operations."""


class ProviderUnavailableError(VisionError):
    """Raised when an optional provider is not installed or permitted."""


class ObservationUnavailableError(VisionError):
    """Raised when an observation cannot be produced."""


class AccessibilityUnavailableError(ProviderUnavailableError):
    """Raised when native accessibility cannot be inspected."""


@dataclass(frozen=True)
class Point:
    x: float
    y: float


@dataclass(frozen=True)
class Bounds:
    x: float
    y: float
    width: float
    height: float

    def __post_init__(self) -> None:
        values = (self.x, self.y, self.width, self.height)
        if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in values):
            raise ValueError("bounds must contain numeric values")
        if any(not isfinite(float(value)) for value in values):
            raise ValueError("bounds must contain finite values")
        if self.x < 0 or self.y < 0:
            raise ValueError("bounds must not have negative coordinates")
        if self.width <= 0 or self.height <= 0:
            raise ValueError("bounds must have positive dimensions")

    @property
    def center(self) -> Point:
        return Point(self.x + self.width / 2, self.y + self.height / 2)

    def as_dict(self) -> dict[str, float]:
        return {"x": self.x, "y": self.y, "width": self.width, "height": self.height}


@dataclass(frozen=True)
class ScreenMetadata:
    logical_width: int
    logical_height: int
    pixel_width: int
    pixel_height: int
    display: str = "primary"

    @property
    def scale_x(self) -> float:
        return self.pixel_width / self.logical_width

    @property
    def scale_y(self) -> float:
        return self.pixel_height / self.logical_height


@dataclass(frozen=True)
class TextRegion:
    text: str
    bounds: Bounds
    confidence: float


@dataclass(frozen=True)
class AccessibilityElement:
    type: str
    label: str
    description: str
    bounds: Bounds
    enabled: bool
    focused: bool
    selected: bool
    parent_id: str | None = None
    role: str = ""


@dataclass(frozen=True)
class UIElement:
    id: str
    type: str
    label: str
    bounds: Bounds
    confidence: float
    source: str
    capabilities: tuple[str, ...]
    description: str = ""

    @property
    def center(self) -> Point:
        return self.bounds.center


@dataclass(frozen=True)
class Observation:
    id: str
    timestamp: str
    screen: ScreenMetadata
    fingerprint: str
    elements: tuple[UIElement, ...]
    text: tuple[TextRegion, ...]
    source_status: tuple[str, ...] = ()

    def find_by_id(self, element_id: str) -> UIElement | None:
        return next((element for element in self.elements if element.id == element_id), None)


@dataclass(frozen=True)
class ElementMatch:
    element: UIElement
    observation: Observation
    ambiguous: bool = False


@dataclass(frozen=True)
class VisionConfig:
    max_cached_observations: int = 4
    min_confidence: float = 0.50
    stale_epsilon: float = 8.0
    change_threshold: float = 12.0

    def __post_init__(self) -> None:
        if (
            isinstance(self.max_cached_observations, bool)
            or not isinstance(self.max_cached_observations, int)
            or not 1 <= self.max_cached_observations <= 32
        ):
            raise ValueError("max_cached_observations must be an integer from 1 to 32")
        if not isfinite(self.min_confidence) or not 0 <= self.min_confidence <= 1:
            raise ValueError("min_confidence must be from 0 to 1")
        if not isfinite(self.stale_epsilon) or self.stale_epsilon < 0:
            raise ValueError("stale_epsilon must be non-negative")
        if not isfinite(self.change_threshold) or not 0 <= self.change_threshold <= 255:
            raise ValueError("change_threshold must be from 0 to 255")


class OCRProvider(Protocol):
    name: str
    available: bool

    def extract(self, image: Image.Image, metadata: ScreenMetadata) -> tuple[TextRegion, ...]: ...


class AccessibilityProvider(Protocol):
    name: str
    available: bool

    def inspect(self, metadata: ScreenMetadata) -> tuple[AccessibilityElement, ...]: ...


class UIDetector(Protocol):
    def detect(
        self,
        image: Image.Image,
        metadata: ScreenMetadata,
        text: tuple[TextRegion, ...],
        accessibility: tuple[AccessibilityElement, ...],
    ) -> tuple[UIElement, ...]: ...


class ExternalProvider(Protocol):
    """Optional replacement provider interface; no provider is registered by default."""

    name: str

    def observe(self, image: Image.Image, metadata: ScreenMetadata) -> tuple[UIElement, ...]: ...


def image_fingerprint(image: Image.Image) -> str:
    digest = sha256()
    digest.update(str(image.size).encode("ascii"))
    digest.update(image.convert("RGB").tobytes())
    return digest.hexdigest()


def validate_bounds(bounds: Bounds, metadata: ScreenMetadata) -> None:
    values = (bounds.x, bounds.y, bounds.width, bounds.height)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in values):
        raise ValueError("bounds must contain numeric values")
    if any(not isfinite(float(value)) for value in values):
        raise ValueError("bounds must contain finite values")
    if bounds.x < 0 or bounds.y < 0:
        raise ValueError("bounds must not have negative coordinates")
    if bounds.width <= 0 or bounds.height <= 0:
        raise ValueError("bounds must have positive dimensions")
    if bounds.x + bounds.width > metadata.logical_width:
        raise ValueError("bounds extend beyond the logical screen width")
    if bounds.y + bounds.height > metadata.logical_height:
        raise ValueError("bounds extend beyond the logical screen height")
