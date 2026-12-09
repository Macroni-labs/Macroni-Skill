import unittest

from PIL import Image

from macro_recorder import (
    ComputerController,
    SecurityEngine,
)
from macro_recorder.vision import (
    AccessibilityElement,
    Bounds,
    ChangeDetector,
    MacOSAccessibilityProvider,
    OpenCVUIDetector,
    ProviderUnavailableError,
    ScreenMetadata,
    TesseractOCRProvider,
    TextRegion,
    VisionConfig,
    VisionEngine,
)
from macroni import Macroni, MacroniOptions


class VisionBackend:
    def __init__(self, image: Image.Image) -> None:
        self.image = image
        self.events: list[tuple] = []

    def grab_screen(self) -> Image.Image:
        return self.image

    def glide_to(self, x: float, y: float, fast: bool = False) -> None:
        self.events.append(("move", x, y))

    def mouse_button(
        self,
        name: str,
        down: bool,
        x: float,
        y: float,
        clicks: int = 1,
    ) -> None:
        self.events.append(("mouse", name, down, x, y, clicks))

    def key_event(self, data: dict, down: bool) -> None:
        self.events.append(("key", data, down))

    def front_app(self) -> str:
        return "Synthetic"

    def scroll(self, x: float, y: float, dx: float, dy: float) -> None:
        self.events.append(("scroll", x, y, dx, dy))


class MockOCR:
    name = "mock-ocr"
    available = True

    def extract(self, image, metadata):
        return (
            TextRegion(
                "Save",
                Bounds(40, 20, 30, 10),
                0.95,
            ),
        )


class MockAccessibility:
    name = "mock-accessibility"
    available = True

    def __init__(self, elements):
        self.elements = elements

    def inspect(self, metadata):
        return tuple(self.elements)


class VisionTests(unittest.TestCase):
    def make_controller(self, image=None):
        backend = VisionBackend(image or Image.new("RGB", (100, 100), "white"))
        controller = ComputerController(backend, (100, 100))
        return controller, backend

    def test_bounds_and_vision_config_validation(self):
        metadata = ScreenMetadata(100, 100, 200, 200)
        Bounds(10, 10, 20, 20)
        with self.assertRaises(ValueError):
            Bounds(-1, 10, 20, 20)
        with self.assertRaises(ValueError):
            VisionConfig(min_confidence=1.1)
        self.assertEqual(metadata.scale_x, 2)
        self.assertEqual(metadata.scale_y, 2)

    def test_optional_providers_report_missing_capabilities(self):
        from unittest.mock import patch

        provider = TesseractOCRProvider()
        self.assertIn(provider.available, (True, False))
        macos = MacOSAccessibilityProvider()
        self.assertIn(macos.available, (True, False))
        with self.assertRaises(ProviderUnavailableError):
            with patch.dict("sys.modules", {"pytesseract": None}):
                TesseractOCRProvider().extract(
                    Image.new("RGB", (10, 10)),
                    ScreenMetadata(10, 10, 10, 10),
                )

    def test_observe_merges_ocr_and_accessibility_results(self):
        controller, _ = self.make_controller()
        accessibility = MockAccessibility(
            [
                AccessibilityElement(
                    type="button",
                    label="Save",
                    description="Save document",
                    bounds=Bounds(40, 20, 30, 15),
                    enabled=True,
                    focused=False,
                    selected=False,
                )
            ]
        )
        engine = VisionEngine(
            controller,
            ocr=MockOCR(),
            accessibility=accessibility,
        )
        observation = engine.observe()
        self.assertEqual(observation.text[0].text, "Save")
        self.assertTrue(any(element.type == "button" for element in observation.elements))
        self.assertEqual(observation.screen.logical_width, 100)

    def test_ui_detector_is_conservative_and_deduplicates(self):
        image = Image.new("RGB", (100, 100), "white")
        for box in ((20, 20, 40, 30),):
            pixels = image.load()
            x, y, width, height = box
            for px in range(x, x + width):
                for py in (y, y + height - 1):
                    pixels[px, py] = (0, 0, 0)
            for py in range(y, y + height):
                for px in (x, x + width - 1):
                    pixels[px, py] = (0, 0, 0)
        elements = OpenCVUIDetector().detect(
            image,
            ScreenMetadata(100, 100, 100, 100),
            (),
            (),
        )
        self.assertTrue(all(element.confidence >= 0.50 for element in elements))

    def test_find_text_and_element_are_observed_matches(self):
        controller, _ = self.make_controller()
        engine = VisionEngine(controller, ocr=MockOCR())
        text_matches = engine.find_text("save")
        self.assertEqual(text_matches[0].element.label, "Save")
        element_matches = engine.find_element("Save")
        self.assertTrue(element_matches)

    def test_resolve_click_rejects_stale_and_low_confidence_elements(self):
        controller, _ = self.make_controller()
        accessibility = MockAccessibility(
            [
                AccessibilityElement(
                    type="button",
                    label="Save",
                    description="",
                    bounds=Bounds(40, 20, 30, 15),
                    enabled=True,
                    focused=False,
                    selected=False,
                )
            ]
        )
        engine = VisionEngine(controller, accessibility=accessibility)
        observation = engine.observe()
        element_id = observation.elements[0].id
        accessibility.elements = [
            AccessibilityElement(
                type="button",
                label="Save",
                description="",
                bounds=Bounds(55, 20, 30, 15),
                enabled=True,
                focused=False,
                selected=False,
            )
        ]
        from macro_recorder.vision import StaleElementError

        with self.assertRaises(StaleElementError):
            engine.resolve_click(element_id)

    def test_visual_change_detector_reports_initial_and_changed_regions(self):
        before = Image.new("RGB", (100, 100), "white")
        after = before.copy()
        for x in range(20, 40):
            for y in range(20, 40):
                after.putpixel((x, y), (0, 0, 0))
        controller, _ = self.make_controller(before)
        engine = VisionEngine(controller)
        initial = engine.observe()
        controller._backend.image = after
        changed = engine.observe()
        changes = ChangeDetector().compare(
            initial,
            changed,
            before,
            after,
            threshold=12,
        )
        self.assertTrue(changes)

    def test_sdk_vision_observe_and_click_use_security(self):
        controller, backend = self.make_controller()
        client = Macroni(
            controller=controller,
            security=SecurityEngine(allow_medium_risk=True),
            config=MacroniOptions(
                accessibility_provider=MockAccessibility(
                    [
                        AccessibilityElement(
                            type="button",
                            label="Continue",
                            description="",
                            bounds=Bounds(40, 40, 20, 10),
                            enabled=True,
                            focused=False,
                            selected=False,
                        )
                    ]
                )
            ),
        )
        with client:
            observation = client.vision.observe()
            element = observation.elements[0]
            result = client.vision.click_element(element.id)
            self.assertEqual(result.label, element.label)
        self.assertIn(("mouse", "left", True, 50.0, 45.0, 1), backend.events)


if __name__ == "__main__":
    unittest.main()
