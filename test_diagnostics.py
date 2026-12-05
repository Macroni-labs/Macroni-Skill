import unittest
from types import SimpleNamespace
from unittest.mock import patch

from macro_recorder.diagnostics import _module_available, run_diagnostics


class DiagnosticsTests(unittest.TestCase):
    def test_doctor_does_not_capture_screen_contents(self):
        results = {result.name: result for result in run_diagnostics()}
        self.assertEqual(results["Screen capture"].status, "not checked")
        self.assertIn("does not capture", results["Screen capture"].detail)

    def test_missing_dependency_is_reported(self):
        with patch("macro_recorder.diagnostics.importlib.util.find_spec", return_value=None):
            self.assertFalse(_module_available("missing_optional_backend"))

    def test_platform_backend_reports_missing_modules(self):
        with (
            patch("macro_recorder.diagnostics.platform.system", return_value="Windows"),
            patch(
                "macro_recorder.diagnostics._module_available",
                side_effect=lambda name: name != "cv2",
            ),
        ):
            results = {result.name: result for result in run_diagnostics()}

        self.assertEqual(results["Platform backend"].status, "fail")
        self.assertIn("cv2", results["Platform backend"].detail)

    def test_missing_macos_permissions_are_not_claimed_as_granted(self):
        def permission_module(name):
            return SimpleNamespace(
                CGPreflightScreenCaptureAccess=lambda: False,
                AXIsProcessTrusted=lambda: False,
            )

        with (
            patch("macro_recorder.diagnostics.platform.system", return_value="Darwin"),
            patch("macro_recorder.diagnostics._module_available", return_value=True),
            patch(
                "macro_recorder.diagnostics.importlib.import_module",
                side_effect=permission_module,
            ),
        ):
            results = {result.name: result for result in run_diagnostics()}

        self.assertEqual(results["Screen Recording permission"].status, "fail")
        self.assertEqual(results["Accessibility permission"].status, "fail")

    def test_report_contains_runtime_backend_and_mcp_details(self):
        results = {result.name for result in run_diagnostics()}
        self.assertTrue(
            {
                "Python",
                "Macroni",
                "Operating system",
                "Platform backend",
                "MCP dependency",
                "MCP server command",
            }
            <= results
        )
