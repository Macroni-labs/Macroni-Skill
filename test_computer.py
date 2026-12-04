import unittest
from PIL import Image

from macro_recorder import ComputerController, ConfigurationError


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
        self.events.append(("key", data["char"], down))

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

    def test_validated_click(self):
        backend = FakeBackend()
        controller = ComputerController(backend, (100, 100))
        controller.click(10, 20, "right", 2)

        self.assertEqual(backend.events[-2][1:], ("right", True, 10, 20, 2))
        self.assertEqual(backend.events[-1][1:], ("right", False, 10, 20, 2))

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

    def test_invalid_screen_configuration(self):
        with self.assertRaises(ConfigurationError):
            ComputerController(FakeBackend(), (0, 100))
