import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import get_type_hints
from unittest.mock import Mock

from PIL import Image

from macro_recorder import ApprovalStore, ComputerController, SecurityEngine
from macroni import Macroni, MacroniOptions, PermissionDeniedError


class MockBackend:
    def __init__(self):
        self.events = []

    def grab_screen(self):
        return Image.new("RGB", (80, 60), "white")

    def glide_to(self, x, y, fast=False):
        self.events.append(("move", x, y))

    def mouse_button(self, button, down, x, y, clicks=1):
        self.events.append(("mouse", button, down, x, y, clicks))

    def key_event(self, data, down):
        self.events.append(("key", data, down))

    def front_app(self):
        return "Example window"

    def scroll(self, x, y, dx, dy):
        self.events.append(("scroll", x, y, dx, dy))


class PublicSDKTests(unittest.TestCase):
    def test_sdk_task_create_plan_execute_report(self):
        backend = MockBackend()
        client = Macroni(
            controller=ComputerController(backend, (80, 60)),
            security=SecurityEngine(),
        )
        with client:
            task = client.tasks.create("wait 0.01 seconds")
            planned = client.tasks.plan(task.id)
            planned_state = planned.state.value
            executed = client.tasks.execute(task.id)
            report = client.tasks.report(task.id)
        self.assertEqual(planned_state, "ready")
        self.assertEqual(executed.state.value, "completed")
        self.assertEqual(report.total_steps, 1)

    def test_public_sdk_annotations_resolve(self):
        self.assertIn("backend", get_type_hints(Macroni.__init__))

    def test_sdk_options_validate_timeout(self):
        options = MacroniOptions(operation_timeout_seconds=0.5)
        self.assertEqual(options.operation_timeout_seconds, 0.5)
        for timeout in (0, -1, True, float("inf"), float("nan")):
            with self.subTest(timeout=timeout), self.assertRaises(ValueError):
                MacroniOptions(operation_timeout_seconds=timeout)

    def make_client(self, backend=None, security=None):
        backend = backend or MockBackend()
        controller = ComputerController(backend, (80, 60))
        return Macroni(
            controller=controller,
            security=security or SecurityEngine(allow_medium_risk=True),
        ), backend

    def test_public_import_context_and_screen_mouse_keyboard_api(self):
        client, backend = self.make_client()
        with client as macroni:
            self.assertEqual(macroni.screen.capture().size, (80, 60))
            self.assertEqual(macroni.screen.get_info().height, 60)
            macroni.mouse.click(10, 20)
            self.assertEqual(macroni.keyboard.type_text("ok"), 2)
            self.assertEqual(macroni.windows.get_active(), "Example window")
        with self.assertRaisesRegex(RuntimeError, "closed"):
            client.screen.capture()
        self.assertIn(("mouse", "left", True, 10, 20, 1), backend.events)

    def test_sdk_permissions_and_action_error_propagation(self):
        backend = MockBackend()
        client, _ = self.make_client(backend, SecurityEngine())
        with client:
            with self.assertRaises(PermissionDeniedError):
                client.mouse.click(10, 20)
            backend.glide_to = Mock(side_effect=RuntimeError("backend unavailable"))
            allowed_client = Macroni(
                controller=client._controller,
                security=SecurityEngine(allow_medium_risk=True),
            )
            with self.assertRaisesRegex(RuntimeError, "backend unavailable"):
                allowed_client.mouse.click(10, 20)
            allowed_client.close()

    def test_sdk_configuration_support_and_emergency_stop(self):
        client, _ = self.make_client(
            security=SecurityEngine(allow_medium_risk=True),
        )
        self.assertEqual(client.config, MacroniOptions())
        with client:
            self.assertTrue(client.get_permissions()["allow_medium_risk"])
            client.emergency_stop()
            with self.assertRaises(PermissionDeniedError):
                client.mouse.click(1, 1)

    def test_controller_can_be_injected_or_rejected_with_conflicting_inputs(self):
        backend = MockBackend()
        controller = ComputerController(backend, (80, 60))
        with self.assertRaisesRegex(ValueError, "either controller"):
            Macroni(controller=controller, backend=backend, screen_size=(80, 60))

    def test_sdk_uses_local_exact_parameter_approval(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "approvals.sqlite3"
            backend = MockBackend()
            client = Macroni(
                controller=ComputerController(backend, (80, 60)),
                config=MacroniOptions(approval_database=str(path)),
            )
            parameters = {"x": 12, "y": 13, "button": "left", "clicks": 1}
            with client:
                request = client.request_approval("click", parameters)
                store = ApprovalStore(path)
                token = store.approve(
                    request.request_id,
                    approved_by="local operator",
                    expires_in_seconds=60,
                )
                client.mouse.click(12, 13, approval_token=token)
                with self.assertRaises(PermissionDeniedError):
                    client.mouse.click(12, 13, approval_token=token)
            self.assertIn(("mouse", "left", True, 12, 13, 1), backend.events)
