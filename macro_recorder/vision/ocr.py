"""Optional local OCR providers."""

from __future__ import annotations

from PIL import Image

from .core import (
    Bounds,
    ProviderUnavailableError,
    ScreenMetadata,
    TextRegion,
    validate_bounds,
)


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
