import base64
import io
import math
import sys
import unittest

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from PIL import Image

import server
from macro_recorder import PermissionDeniedError


class MCPDiscoveryTests(unittest.IsolatedAsyncioTestCase):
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
                "find_element",
                "click",
                "find_and_click",
                "type_text",
                "emergency_stop",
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


class InputValidationTests(unittest.TestCase):
    def test_medium_risk_mcp_actions_require_approval(self):
        for operation in (
            lambda: server.click(10, 10),
            lambda: server.type_text("hello"),
        ):
            with self.subTest(operation=operation), self.assertRaises(PermissionDeniedError):
                operation()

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
            (-1, 0), (100, 10), (10, 100), (math.inf, 10), ("10", 10),
            (True, 10), (10**10000, 10),
        ):
            with self.subTest(x=x, y=y), self.assertRaises(ValueError):
                server._validate_click(x, y, "left", 100, 100)

    def test_click_validation_accepts_in_bounds_coordinates(self):
        server._validate_click(0, 0, "middle", 100, 100)
        server._validate_click(99.9, 99.9, "right", 100, 100)


if __name__ == "__main__":
    unittest.main()
