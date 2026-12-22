"""Local OCR providers with line grouping and layout analysis."""

from __future__ import annotations

from dataclasses import dataclass
from PIL import Image

from .core import (
    Bounds,
    OCRProvider,
    ProviderUnavailableError,
    ScreenMetadata,
    TextRegion,
    validate_bounds,
)


@dataclass(frozen=True)
class TextLine:
    """A grouped line of OCR text with its bounding box."""

    text: str
    bounds: Bounds
    confidence: float


class TesseractOCRProvider:
    name = "tesseract"

    def __init__(self, language: str = "eng") -> None:
        if not isinstance(language, str) or not language.strip():
            raise ValueError("OCR language must be a non-empty string")
        self.language = language.strip()
        self.available = self._check_available()

    def _check_available(self) -> bool:
        try:
            import pytesseract

            pytesseract.get_tesseract_version()
            return True
        except (ImportError, OSError, RuntimeError):
            return False

    def extract(self, image: Image.Image, metadata: ScreenMetadata) -> tuple[TextRegion, ...]:
        if not self.available:
            raise ProviderUnavailableError("Tesseract OCR executable or provider is unavailable")
        try:
            import pytesseract
        except ImportError as exc:
            raise ProviderUnavailableError(
                "Tesseract OCR is unavailable; install the optional pytesseract dependency "
                "and the Tesseract executable"
            ) from exc
        try:
            pytesseract.get_tesseract_version()
        except (pytesseract.TesseractNotFoundError, RuntimeError, OSError) as exc:
            raise ProviderUnavailableError("Tesseract OCR executable is unavailable") from exc

        try:
            data = pytesseract.image_to_data(
                image,
                lang=self.language,
                output_type=pytesseract.Output.DICT,
                config="--psm 11",
            )
        except (pytesseract.TesseractError, OSError, RuntimeError) as exc:
            raise ProviderUnavailableError(
                "Tesseract OCR could not process the current screenshot"
            ) from exc

        regions: list[TextRegion] = []
        for index, raw_text in enumerate(data["text"]):
            text = str(raw_text).strip()
            if not text:
                continue
            confidence = float(data["conf"][index])
            if confidence < 0:
                continue
            left = float(data["left"][index])
            top = float(data["top"][index])
            width = float(data["width"][index])
            height = float(data["height"][index])
            bounds = Bounds(
                left / metadata.scale_x,
                top / metadata.scale_y,
                width / metadata.scale_x,
                height / metadata.scale_y,
            )
            try:
                validate_bounds(bounds, metadata)
            except ValueError:
                continue
            regions.append(TextRegion(text=text, bounds=bounds, confidence=confidence / 100))
        return tuple(regions)

    def extract_lines(
        self, image: Image.Image, metadata: ScreenMetadata
    ) -> tuple[TextLine, ...]:
        """Extract text grouped into lines, merging nearby words on the same row."""
        regions = self.extract(image, metadata)
        if not regions:
            return ()
        # Sort by top then left.
        sorted_regions = sorted(regions, key=lambda r: (r.bounds.y, r.bounds.x))
        lines: list[TextLine] = []
        current_words: list[TextRegion] = []
        current_top: float | None = None
        line_tolerance = max(4.0, metadata.logical_height * 0.02)  # ~2% of screen height

        def flush() -> None:
            nonlocal current_words, current_top
            if not current_words:
                return
            text = " ".join(w.text for w in current_words)
            min_x = min(w.bounds.x for w in current_words)
            min_y = min(w.bounds.y for w in current_words)
            max_x = max(w.bounds.x + w.bounds.width for w in current_words)
            max_y = max(w.bounds.y + w.bounds.height for w in current_words)
            conf = sum(w.confidence for w in current_words) / len(current_words)
            lines.append(
                TextLine(
                    text=text,
                    bounds=Bounds(min_x, min_y, max_x - min_x, max_y - min_y),
                    confidence=conf,
                )
            )
            current_words = []
            current_top = None

        for region in sorted_regions:
            if current_top is None:
                current_words = [region]
                current_top = region.bounds.y
                continue
            if abs(region.bounds.y - current_top) <= line_tolerance:
                current_words.append(region)
            else:
                flush()
                current_words = [region]
                current_top = region.bounds.y
        flush()
        return tuple(lines)


class PassthroughOCRProvider:
    """OCR provider that returns text regions supplied externally (for tests or an
    external VLM that already produced bounding boxes)."""

    name = "passthrough"

    def __init__(self, regions: tuple[TextRegion, ...] = ()) -> None:
        self.available = True
        self._regions = tuple(regions)

    def extract(self, image: Image.Image, metadata: ScreenMetadata) -> tuple[TextRegion, ...]:
        return self._regions
