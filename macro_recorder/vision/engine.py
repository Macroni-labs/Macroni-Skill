"""Adaptive local vision observation engine."""

from __future__ import annotations

from datetime import datetime, timezone
from math import isfinite
from threading import RLock
from uuid import uuid4

from PIL import Image

from macro_recorder.computer import ComputerController

from .changes import ChangeDetector, ScreenChange
from .core import (
    AccessibilityElement,
    AccessibilityProvider,
    ElementMatch,
    ExternalProvider,
    Observation,
    ObservationUnavailableError,
    OCRProvider,
    ProviderUnavailableError,
    ScreenMetadata,
    TextRegion,
    UIDetector,
    UIElement,
    VisionConfig,
    image_fingerprint,
    validate_bounds,
)
from .detector import OpenCVUIDetector


class ElementNotFoundError(ObservationUnavailableError):
    """Raised when an element is absent from an observation."""


class StaleElementError(ObservationUnavailableError):
    """Raised when an element has changed or moved since it was observed."""


class AmbiguousElementError(ObservationUnavailableError):
    """Raised when text or element matching identifies multiple candidates."""


class LowConfidenceElementError(ObservationUnavailableError):
    """Raised when an element match is below the configured confidence."""


class VisionEngine:
    """Compose screenshot, OCR, accessibility, detection, and change providers."""

    def __init__(
        self,
        controller: ComputerController,
        *,
        ocr: OCRProvider | None = None,
        accessibility: AccessibilityProvider | None = None,
        detector: UIDetector | None = None,
        external: ExternalProvider | None = None,
        changes: ChangeDetector | None = None,
        config: VisionConfig | None = None,
    ) -> None:
        self.controller = controller
        self.ocr = ocr
        self.accessibility = accessibility
        self.detector = detector or OpenCVUIDetector()
        self.external = external
        self.changes = changes or ChangeDetector()
        self.config = config or VisionConfig()
        self._lock = RLock()
        self._observations: list[Observation] = []
        self._images: dict[str, Image.Image] = {}

    @property
    def latest(self) -> Observation | None:
        with self._lock:
            return self._observations[-1] if self._observations else None

    def observe(self) -> Observation:
        with self._lock:
            image = self.controller.screenshot()
            screen = self.controller.screen
            metadata = ScreenMetadata(
                logical_width=screen.width,
                logical_height=screen.height,
                pixel_width=image.width,
                pixel_height=image.height,
            )
            text: tuple[TextRegion, ...] = ()
            accessibility: tuple[AccessibilityElement, ...] = ()
            status: list[str] = []

            if self.ocr is not None:
                try:
                    if not self.ocr.available:
                        status.append(f"{self.ocr.name}:unavailable")
                    else:
                        text = self.ocr.extract(image, metadata)
                        status.append(f"{self.ocr.name}:available")
                except ProviderUnavailableError:
                    status.append(f"{self.ocr.name}:unavailable")
            if self.accessibility is not None:
                try:
                    if not self.accessibility.available:
                        status.append(f"{self.accessibility.name}:unavailable")
                    else:
                        accessibility = self.accessibility.inspect(metadata)
                        status.append(f"{self.accessibility.name}:available")
                except ProviderUnavailableError:
                    status.append(f"{self.accessibility.name}:unavailable")

            elements = self.detector.detect(image, metadata, text, accessibility)
            if self.external is not None:
                try:
                    external_elements = self.external.observe(image, metadata)
                    validated_external: list[UIElement] = []
                    for element in external_elements:
                        try:
                            validate_bounds(element.bounds, metadata)
                        except ValueError:
                            continue
                        if not isfinite(element.confidence) or not 0 <= element.confidence <= 1:
                            continue
                        validated_external.append(element)
                    elements = tuple(self._merge_elements(elements, tuple(validated_external)))
                    status.append(f"{self.external.name}:available")
                except ProviderUnavailableError:
                    status.append(f"{self.external.name}:unavailable")

            elements = tuple(
                element for element in elements if element.confidence >= self.config.min_confidence
            )
            observation_id = f"observation_{uuid4().hex}"
            numbered: list[UIElement] = []
            for index, element in enumerate(elements, start=1):
                numbered.append(
                    UIElement(
                        id=f"{observation_id}_element_{index:03d}",
                        type=element.type,
                        label=element.label,
                        bounds=element.bounds,
                        confidence=element.confidence,
                        source=element.source,
                        capabilities=element.capabilities,
                        description=element.description,
                    )
                )
            for index, region in enumerate(text, start=1):
                try:
                    validate_bounds(region.bounds, metadata)
                except ValueError:
                    continue
                numbered.append(
                    UIElement(
                        id=f"{observation_id}_text_{index:03d}",
                        type="text",
                        label=region.text,
                        bounds=region.bounds,
                        confidence=region.confidence,
                        source="ocr",
                        capabilities=("inspect",),
                    )
                )
            elements = tuple(numbered)
            observation = Observation(
                id=observation_id,
                timestamp=datetime.now(timezone.utc).isoformat(),
                screen=metadata,
                fingerprint=image_fingerprint(image),
                elements=elements,
                text=text,
                source_status=tuple(status),
            )
            self._observations.append(observation)
            self._images[observation.id] = image
            if len(self._observations) > self.config.max_cached_observations:
                removed = self._observations.pop(0)
                self._images.pop(removed.id, None)
            return observation

    def find_text(self, query: str, limit: int = 20) -> tuple[ElementMatch, ...]:
        if not isinstance(query, str) or not query.strip():
            raise ValueError("text query must be a non-empty string")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        observation = self.observe()
        needle = query.strip().casefold()
        matches: list[ElementMatch] = []
        for element in observation.elements:
            if element.type == "text" and needle in element.label.casefold():
                matches.append(ElementMatch(element, observation))
                if len(matches) >= limit:
                    break
        if len(matches) > 1:
            matches = [ElementMatch(match.element, match.observation, True) for match in matches]
        return tuple(matches)

    def find_element(self, label: str, limit: int = 20) -> tuple[ElementMatch, ...]:
        if not isinstance(label, str) or not label.strip():
            raise ValueError("element label must be a non-empty string")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        observation = self.observe()
        needle = label.strip().casefold()
        matches = [
            ElementMatch(element, observation)
            for element in observation.elements
            if needle in element.label.casefold() or needle in element.type.casefold()
        ]
        matches = matches[:limit]
        if len(matches) > 1:
            matches = [ElementMatch(match.element, match.observation, True) for match in matches]
        return tuple(matches)

    def find_element_by_text(
        self,
        query: str,
        limit: int = 20,
    ) -> tuple[ElementMatch, ...]:
        return self.find_element(query, limit=limit)

    def find_elements_by_type(
        self,
        element_type: str,
        limit: int = 20,
    ) -> tuple[ElementMatch, ...]:
        if not isinstance(element_type, str) or not element_type.strip():
            raise ValueError("element_type must be a non-empty string")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        observation = self.observe()
        needle = element_type.strip().casefold()
        matches = [
            ElementMatch(element, observation)
            for element in sorted(
                observation.elements,
                key=lambda element: (element.center.y, element.center.x),
            )
            if needle in element.type.casefold()
        ]
        matches = matches[:limit]
        if len(matches) > 1:
            matches = [ElementMatch(match.element, match.observation, True) for match in matches]
        return tuple(matches)

    def number_elements(self) -> dict[str, object]:
        observation = self.observe()
        elements = sorted(
            observation.elements,
            key=lambda element: (element.center.y, element.center.x),
        )
        return {
            "observation_id": observation.id,
            "elements": [
                {
                    "number": number,
                    "id": element.id,
                    "type": element.type,
                    "label": element.label,
                    "bounds": {
                        "x": element.bounds.x,
                        "y": element.bounds.y,
                        "width": element.bounds.width,
                        "height": element.bounds.height,
                    },
                    "center": {
                        "x": element.center.x,
                        "y": element.center.y,
                    },
                    "confidence": element.confidence,
                    "source": element.source,
                    "capabilities": list(element.capabilities),
                }
                for number, element in enumerate(elements, start=1)
            ],
        }

    def find_button(self, label: str, limit: int = 20) -> tuple[ElementMatch, ...]:
        matches = self.find_element(label, limit=limit)
        return tuple(match for match in matches if match.element.type == "button")

    def find_input_field(self, label: str = "", limit: int = 20) -> tuple[ElementMatch, ...]:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a positive integer")
        if label:
            matches = self.find_element(label, limit=limit)
        else:
            observation = self.observe()
            matches = tuple(
                ElementMatch(element, observation)
                for element in observation.elements
                if element.type in {"text_field", "search_field"}
            )
        return tuple(
            match for match in matches if match.element.type in {"text_field", "search_field"}
        )[:limit]

    def inspect_element(self, element_id: str) -> UIElement:
        if not isinstance(element_id, str) or not element_id.strip():
            raise ValueError("element_id must be a non-empty string")
        observation = self.latest
        if observation is None:
            raise ElementNotFoundError("no current observation is available")
        element = observation.find_by_id(element_id)
        if element is None:
            raise ElementNotFoundError("element ID is missing or belongs to a stale observation")
        return element

    def resolve_click(self, element_id: str) -> ElementMatch:
        old_observation = self.latest
        if old_observation is None:
            raise ElementNotFoundError("no current observation is available")
        old_element = old_observation.find_by_id(element_id)
        if old_element is None:
            raise StaleElementError("element ID is missing or belongs to a stale observation")
        if old_element.confidence < self.config.min_confidence:
            raise LowConfidenceElementError(
                "element confidence is below the configured observation threshold"
            )

        new_observation = self.observe()
        candidates = [
            element
            for element in new_observation.elements
            if element.type == old_element.type
            and element.label == old_element.label
            and element.source == old_element.source
            and abs(element.center.x - old_element.center.x) <= self.config.stale_epsilon
            and abs(element.center.y - old_element.center.y) <= self.config.stale_epsilon
        ]
        if not candidates:
            raise StaleElementError("element moved or changed since the previous observation")
        if len(candidates) > 1:
            raise AmbiguousElementError("multiple elements match the previously observed element")
        candidate = candidates[0]
        if candidate.confidence < self.config.min_confidence:
            raise LowConfidenceElementError(
                "re-observed element confidence is below the configured threshold"
            )
        return ElementMatch(candidate, new_observation)

    def get_screen_changes(
        self,
        previous_observation_id: str | None = None,
    ) -> tuple[ScreenChange, ...]:
        before = None
        if previous_observation_id is not None:
            before = next(
                (
                    observation
                    for observation in self._observations
                    if observation.id == previous_observation_id
                ),
                None,
            )
            if before is None:
                raise ElementNotFoundError("previous observation ID is unknown")
        else:
            with self._lock:
                before = self._observations[-2] if len(self._observations) >= 2 else None
        after = self.observe()
        before_image = self._images.get(before.id) if before is not None else None
        after_image = self._images.get(after.id)
        return self.changes.compare(
            before,
            after,
            before_image,
            after_image,
            threshold=self.config.change_threshold,
        )

    @staticmethod
    def _merge_elements(
        local: tuple[UIElement, ...],
        external: tuple[UIElement, ...],
    ) -> tuple[UIElement, ...]:
        combined = list(local)
        for element in external:
            duplicate = next(
                (
                    item
                    for item in combined
                    if item.type == element.type
                    and abs(item.center.x - element.center.x) <= 8
                    and abs(item.center.y - element.center.y) <= 8
                ),
                None,
            )
            if duplicate is None:
                combined.append(element)
        return tuple(combined)
