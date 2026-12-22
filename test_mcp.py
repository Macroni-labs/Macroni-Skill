import base64
import io
import math
import os
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.server.mcpserver.exceptions import ToolError
from PIL import Image

import server
from macro_recorder import ApprovalStore, SecurityEngine
from macro_recorder.vision import (
    Bounds,
    ElementMatch,
    Observation,
    ScreenMetadata,
    UIElement,
)


class MCPDiscoveryTests(unittest.IsolatedAsyncioTestCase):
    def test_server_help_exits_without_starting_stdio(self):
        completed = subprocess.run(
            [sys.executable, "server.py", "--help"],
            check=False,
            capture_output=True,
            text=True,
            timeout=10,
        )
        self.assertEqual(completed.returncode, 0)
        self.assertIn("macroni-mcp", completed.stdout)

    async def test_tools_are_discoverable_with_typed_button_schema(self):
        parameters = StdioServerParameters(command=sys.executable, args=["server.py"])
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                result = await session.list_tools()

        tools = {tool.name: tool for tool in result.tools}
        self.assertEqual(
            set(tools),
            {
                "screenshot",
                "capture_screen",
                "get_screen_info",
                "find_element",
                "click",
                "find_and_click",
                "type_text",
                "double_click",
                "right_click",
                "move_mouse",
                "drag",
                "scroll",
                "press_key",
                "hotkey",
                "get_active_window",
                "get_permissions",
                "request_approval",
                "get_audit_log",
                "emergency_stop",
                "doctor",
                "observe_screen",
                "extract_screen_text",
                "find_text",
                "find_ui_element",
                "find_button",
                "find_input_field",
                "inspect_element",
                "get_screen_changes",
                "compare_screens",
                "click_element",
                "create_task",
                "plan_task",
                "execute_task",
                "get_task_status",
                "pause_task",
                "resume_task",
                "cancel_task",
                "verify_task_step",
                "get_task_report",
                "create_workflow",
                "update_workflow",
                "list_workflows",
                "get_workflow",
                "delete_workflow",
                "run_workflow",
                "get_workflow_run",
                "pause_workflow_run",
                "resume_workflow_run",
                "cancel_workflow_run",
                "get_workflow_history",
                "get_workflow_memory",
                "clear_workflow_history",
                "find_element_by_text",
                "find_elements_by_type",
                "number_elements",
                "click_text",
                "list_apps",
                "list_windows",
                "launch_app",
                "focus_window",
            },
        )
        self.assertEqual(
            tools["click"].input_schema["properties"]["button"]["enum"],
            ["left", "right", "middle"],
        )
        self.assertEqual(
            tools["find_and_click"].input_schema["properties"]["button"]["enum"],
            ["left", "right", "middle"],
        )
        self.assertEqual(tools["get_permissions"].output_schema["type"], "object")
        self.assertEqual(tools["capture_screen"].output_schema["type"], "object")
        self.assertEqual(tools["emergency_stop"].output_schema["type"], "object")

    async def test_server_returns_structured_data_and_protocol_errors(self):
        with TemporaryDirectory() as state_directory:
            environment = os.environ.copy()
            environment["MACRONI_STATE_DIR"] = state_directory
            parameters = StdioServerParameters(
                command=sys.executable,
                args=["server.py"],
                env=environment,
            )
            async with stdio_client(parameters) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    permissions = await session.call_tool("get_permissions", {})
                    invalid_request = await session.call_tool(
                        "request_approval",
                        {"action": "unsupported_action", "parameters": {}},
                    )
                    stopped = await session.call_tool("emergency_stop", {})

        self.assertFalse(permissions.is_error)
        self.assertEqual(
            permissions.structured_content["approval_method"],
            "interactive local macroni-approve command",
        )
        self.assertTrue(invalid_request.is_error)
        self.assertEqual(stopped.structured_content, {"stopped": True})


class InputValidationTests(unittest.TestCase):
    def test_mcp_task_create_status_and_report_contract(self):
        executor = Mock()
        task = Mock()
        task.id = "task_001"
        task.description = "observe"
        task.state.value = "ready"
        task.current_step_id = None
        task.created_at = "2026-12-07T00:00:00+00:00"
        task.updated_at = task.created_at
        task.started_at = None
        task.finished_at = None
        task.retry_count = 0
        task.error = None
        task.steps = []
        task.verification_results = []
        executor.execute.return_value = task
        executor.report.return_value = Mock(
            task_id="task_001",
            status=Mock(value="ready"),
            total_steps=0,
            completed_steps=0,
            failed_steps=0,
            skipped_steps=0,
            retry_count=0,
            verification_results=(),
            duration_seconds=0.0,
            failure=None,
        )
        with patch.object(server, "_get_task_executor", return_value=executor):
            created = server.create_task("observe")
            status = server.get_task_status(created["id"])
            report = server.get_task_report(created["id"])
        self.assertEqual(created["description"], "observe")
        self.assertEqual(status["id"], created["id"])
        self.assertEqual(report["task_id"], "task_001")

    def test_vision_observation_and_click_element_contracts(self):
        element = UIElement(
            id="element_001",
            type="button",
            label="Continue",
            bounds=Bounds(40, 40, 20, 10),
            confidence=0.98,
            source="accessibility",
            capabilities=("inspect", "click"),
        )
        observation = Observation(
            id="observation_001",
            timestamp="2026-12-06T00:00:00+00:00",
            screen=ScreenMetadata(100, 100, 100, 100),
            fingerprint="a" * 64,
            elements=(element,),
            text=(),
        )
        engine = Mock()
        engine.observe.return_value = observation
        engine.resolve_click.return_value = ElementMatch(element, observation)
        engine.get_screen_changes.return_value = ()
        engine.inspect_element.return_value = element
        with patch.object(server, "_get_vision_engine", return_value=engine):
            observed = server.observe_screen()
            inspected = server.inspect_element("element_001")
            changes = server.get_screen_changes()
        self.assertEqual(observed["elements"][0]["label"], "Continue")
        self.assertEqual(inspected["type"], "button")
        self.assertEqual(changes, {"changes": []})

    def test_click_element_requires_parameter_bound_approval(self):
        element = UIElement(
            id="element_001",
            type="button",
            label="Continue",
            bounds=Bounds(40, 40, 20, 10),
            confidence=0.98,
            source="accessibility",
            capabilities=("inspect", "click"),
        )
        observation = Observation(
            id="observation_001",
            timestamp="2026-12-06T00:00:00+00:00",
            screen=ScreenMetadata(100, 100, 100, 100),
            fingerprint="a" * 64,
            elements=(element,),
            text=(),
        )
        parameters = {
            "element_id": element.id,
            "observation_id": observation.id,
            "screen_fingerprint": observation.fingerprint,
            "bounds": element.bounds.as_dict(),
            "center": {"x": element.center.x, "y": element.center.y},
            "element_type": element.type,
            "label": element.label,
            "source": element.source,
            "button": "left",
            "clicks": 1,
        }
        with TemporaryDirectory() as directory:
            store = ApprovalStore(Path(directory) / "approvals.sqlite3")
            security = SecurityEngine(approval_store=store)
            original_security = server._security
            server._security = security
            engine = Mock()
            engine.resolve_click.return_value = ElementMatch(element, observation)
            controller = Mock()
            try:
                with (
                    patch.object(server, "_get_vision_engine", return_value=engine),
                    patch.object(server, "_computer_controller", return_value=controller),
                ):
                    request = server.request_approval("click_element", parameters)
                    token = store.approve(
                        request["request_id"],
                        approved_by="test operator",
                        expires_in_seconds=60,
                    )
                    result = server.click_element(element.id, approval_token=token)
                    self.assertEqual(result["id"], element.id)
                    with self.assertRaises(ToolError):
                        server.click_element(element.id, approval_token=token)
            finally:
                server._security = original_security
            controller.click.assert_called_once_with(50.0, 45.0, "left")

    def test_medium_risk_mcp_actions_require_approval(self):
        for operation in (
            lambda: server.click(10, 10),
            lambda: server.type_text("hello"),
        ):
            with self.subTest(operation=operation), self.assertRaises(ToolError):
                operation()

    def test_click_authorizes_before_initializing_desktop_controller(self):
        original_security = server._security
        server._security = SecurityEngine()
        try:
            with patch.object(server, "_computer_controller") as controller:
                with self.assertRaises(ToolError):
                    server.click(10, 10)
                controller.assert_not_called()
        finally:
            server._security = original_security

    def test_local_approval_executes_exactly_once(self):
        parameters = {"x": 10, "y": 20, "button": "left", "clicks": 1}
        with TemporaryDirectory() as directory:
            store = ApprovalStore(Path(directory) / "approvals.sqlite3")
            security = SecurityEngine(approval_store=store)
            original_security = server._security
            server._security = security
            try:
                controller = Mock()
                with patch.object(server, "_computer_controller", return_value=controller):
                    request = server.request_approval("click", parameters)
                    token = store.approve(
                        request["request_id"],
                        approved_by="test operator",
                        expires_in_seconds=60,
                    )
                    self.assertIn("clicked", server.click(10, 20, approval_token=token))
                    with self.assertRaises(ToolError):
                        server.click(10, 20, approval_token=token)
                controller.click.assert_called_once_with(10, 20, "left")
            finally:
                server._security = original_security

    def test_permission_and_diagnostics_tools_are_structured(self):
        permissions = server.get_permissions()
        self.assertEqual(
            permissions["approval_method"],
            "interactive local macroni-approve command",
        )
        self.assertFalse(permissions["approve_action_available_to_agent"])
        report = server.doctor()
        self.assertIn("diagnostics", report)
        self.assertTrue(
            all({"name", "status", "detail"} <= item.keys() for item in report["diagnostics"])
        )

    def test_reference_image_is_decoded(self):
        buffer = io.BytesIO()
        Image.new("RGB", (4, 3), "white").save(buffer, format="PNG")

        image = server._b64_to_image(base64.b64encode(buffer.getvalue()).decode("ascii"))

        self.assertEqual(image.size, (4, 3))
        self.assertEqual(image.mode, "RGB")

    def test_invalid_reference_image_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "valid supported image"):
            server._b64_to_image("not-base64!")

        with self.assertRaisesRegex(ValueError, "valid supported image"):
            server._b64_to_image(base64.b64encode(b"not an image").decode("ascii"))

    def test_reference_image_pixel_limit_is_enforced(self):
        buffer = io.BytesIO()
        Image.new("1", (5000, 4001), 0).save(buffer, format="PNG")

        with self.assertRaisesRegex(ValueError, "20 megapixel"):
            server._b64_to_image(base64.b64encode(buffer.getvalue()).decode("ascii"))

    def test_click_validation_rejects_bad_button_and_out_of_bounds_coordinates(self):
        for button in ("invalid", None):
            with self.subTest(button=button), self.assertRaisesRegex(ValueError, "button"):
                server._validate_click(10, 10, button, 100, 100)

        for x, y in (
            (-1, 0),
            (100, 10),
            (10, 100),
            (math.inf, 10),
            ("10", 10),
            (True, 10),
            (10**10000, 10),
        ):
            with self.subTest(x=x, y=y), self.assertRaises(ValueError):
                server._validate_click(x, y, "left", 100, 100)

    def test_click_validation_accepts_in_bounds_coordinates(self):
        server._validate_click(0, 0, "middle", 100, 100)
        server._validate_click(99.9, 99.9, "right", 100, 100)


if __name__ == "__main__":
    unittest.main()
