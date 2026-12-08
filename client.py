import asyncio
import json
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# sys.executable = the venv's python, so the server gets the same packages
server = StdioServerParameters(command=sys.executable, args=["joyair.py"])


async def main():
    async with stdio_client(server) as (read, write):          # starts joyair.py as a subprocess
        async with ClientSession(read, write) as session:
            await session.initialize()                          # MCP handshake

            tools = await session.list_tools()
            for t in tools.tools:
                print(f"{t.name}: {t.description}")
                print("  schema:", json.dumps(t.input_schema))

            print("\n--- Calling search_flights ---")
            result = await session.call_tool(
                "search_flights",
                {"origin": "SIN", "destination": "LHR", "date": "2026-12-20"},
            )
            for item in result.content:
                print(item.text)


asyncio.run(main())