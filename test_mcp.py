import asyncio
import sys
from mcp import ClientSession
from mcp.client.stdio import stdio_client, StdioServerParameters
async def main():
    server_params = StdioServerParameters(
        command=sys.executable,
        args=["server.py"],
    )
    print("Connecting to Macroni MCP server...")
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            print("\nConnection successful!")
            result = await session.list_tools()
            print("\nAvailable Macroni tools:")
            for tool in result.tools:
                print(f"- {tool.name}")
            print(f"\nTotal tools discovered: {len(result.tools)}")
            # Test actual screenshot execution
            print("\nTesting screenshot tool...")
            screenshot = await session.call_tool("screenshot", {})
            print("Screenshot call completed!")
            print("Returned content blocks:", len(screenshot.content))
            for item in screenshot.content:
                print("Content type:", item.type)
                if item.type == "text":
                    print("Response:", item.text[:100])
            if screenshot.is_error:
                print("Screenshot tool returned an error!")
if __name__ == "__main__":
    asyncio.run(main())