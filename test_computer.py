import unittest

from PIL import Image

from macro_recorder import ComputerController, ConfigurationError, MacroniError


class FakeBackend:
    def __init__(self):
        self.events = []

    def grab_screen(self):
        return Image.new("RGB", (100, 100), "black")

    def glide_to(self, x, y, fast=False):
        self.events.append(("move", x, y))

    def mouse_button(self, name, down, x, y, clicks=1):
        self.events.append(("button", name, down, x, y, clicks))

    def key_event(self, data, down):
        self.events.append(("key", data.get("char", data.get("name")), down))

    def front_app(self):
        return "Example"

    def scroll(self, x, y, dx, dy):
        self.events.append(("scroll", x, y, dx, dy))


class ComputerControllerTests(unittest.TestCase):
    def test_screen_and_front_app(self):
        controller = ComputerController(FakeBackend(), (100, 100))
        self.assertEqual(controller.screen.width, 100)
        self.assertEqual(controller.front_app(), "Example")
        self.assertEqual(controller.screenshot().size, (100, 100))

    def test_front_app_rejects_invalid_backend_result(self):
        backend = FakeBackend()
        backend.front_app = lambda: None
        controller = ComputerController(backend, (100, 100))
        with self.assertRaisesRegex(MacroniError, "invalid active-window label"):
            controller.front_app()

    def test_validated_click(self):
        backend = FakeBackend()
        controller = ComputerController(backend, (100, 100))
        controller.click(10, 20, "right", 2)

        self.assertEqual(
            backend.events[-4:],
            [
                ("button", "right", True, 10, 20, 1),
                ("button", "right", False, 10, 20, 1),
                ("button", "right", True, 10, 20, 2),
                ("button", "right", False, 10, 20, 2),
            ],
        )

    def test_click_rejects_invalid_input(self):
        controller = ComputerController(FakeBackend(), (100, 100))
        with self.assertRaises(ValueError):
            controller.click(-1, 20)
        with self.assertRaises(ValueError):
            controller.click(10, 20, "invalid")
        with self.assertRaises(ValueError):
            controller.click(10, 20, clicks=3)

    def test_type_text_and_scroll(self):
        backend = FakeBackend()
        controller = ComputerController(backend, (100, 100))
        self.assertEqual(controller.type_text("ab"), 2)
        controller.scroll(10, 20, 0, 1)
        self.assertEqual(backend.events[-1], ("scroll", 10, 20, 0, 1))

    def test_drag_releases_mouse_and_key_combinations_release_in_reverse(self):
        backend = FakeBackend()
        controller = ComputerController(backend, (100, 100))
        controller.drag(1, 2, 30, 40)
        controller.hotkey(("ctrl", "c"))

        self.assertIn(("button", "left", True, 1, 2, 1), backend.events)
        self.assertIn(("button", "left", False, 30, 40, 1), backend.events)
        self.assertEqual(
            backend.events[-4:],
            [
                ("key", "ctrl", True),
                ("key", "c", True),
                ("key", "c", False),
                ("key", "ctrl", False),
            ],
        )

    def test_key_and_scroll_validation(self):
        controller = ComputerController(FakeBackend(), (100, 100))
        with self.assertRaisesRegex(ValueError, "unsupported key"):
            controller.press_key("not_a_key")
        with self.assertRaisesRegex(ValueError, "scroll offsets"):
            controller.scroll(10, 10, float("inf"), 0)

    def test_invalid_screen_configuration(self):
        with self.assertRaises(ConfigurationError):
            ComputerController(FakeBackend(), (0, 100))
