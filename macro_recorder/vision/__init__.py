"""Local-first adaptive vision interfaces and providers."""

from .accessibility import MacOSAccessibilityProvider, UnsupportedAccessibilityProvider
from .changes import ChangeDetector, ScreenChange
from .core import (
    AccessibilityElement,
    AccessibilityProvider,
    AccessibilityUnavailableError,
    Bounds,
    ElementMatch,
    ExternalProvider,
    Observation,
    ObservationUnavailableError,
    OCRProvider,
    Point,
    ProviderUnavailableError,
    ScreenMetadata,
    TextRegion,
    UIElement,
    VisionConfig,
)
from .detector import OpenCVUIDetector
from .engine import (
    AmbiguousElementError,
    ElementNotFoundError,
    LowConfidenceElementError,
    StaleElementError,
    VisionEngine,
)
from .ocr import TesseractOCRProvider

__all__ = [
    "AccessibilityElement",
    "AccessibilityProvider",
    "AccessibilityUnavailableError",
    "Bounds",
    "ChangeDetector",
    "ScreenChange",
    "AmbiguousElementError",
    "ElementMatch",
    "ElementNotFoundError",
    "ExternalProvider",
    "MacOSAccessibilityProvider",
    "OCRProvider",
    "Observation",
    "ObservationUnavailableError",
    "LowConfidenceElementError",
    "OpenCVUIDetector",
    "Point",
    "ProviderUnavailableError",
    "ScreenMetadata",
    "StaleElementError",
    "TesseractOCRProvider",
    "TextRegion",
    "UIElement",
    "UnsupportedAccessibilityProvider",
    "VisionEngine",
    "VisionConfig",
]
