import asyncio
import sys
from contextlib import AsyncExitStack

from anthropic import AsyncAnthropic
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from dotenv import load_dotenv
load_dotenv()

SERVERS = ["joyair.py"]          # Step 5: add "dracair.py", "aerogo.py"
MODEL = "claude-sonnet-5-5"

PREFERENCES = """
- Budget: prefer the cheapest option unless it's very inconvenient
- Seat: window
- Meal: Asian Vegetarian, otherwise Vegetarian
"""

SYSTEM = f"""You are FlyGPT, a flight-booking agent. Today is 2026-12-07.
Always search every airline you have tools for before recommending anything.
Choose the flight that best fits the user's preferences and explain why.
Ask for the passenger's name before booking. After booking, reply with a
clear confirmation (airline, flight, route, date/time, class, seat, meal, ref).

User preferences:
{PREFERENCES}"""


async def main():
    llm = AsyncAnthropic()
    async with AsyncExitStack() as stack:
        tools, owner = [], {}

        # 1. Connect to every airline server and collect their tools
        for path in SERVERS:
            params = StdioServerParameters(command=sys.executable, args=[path])
            read, write = await stack.enter_async_context(stdio_client(params))
            session = await stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            airline = path.removesuffix(".py")
            for t in (await session.list_tools()).tools:
                name = f"{airline}__{t.name}"            # e.g. joyair__search_flights
                tools.append({"name": name,
                              "description": f"[{airline}] {t.description or ''}",
                              "input_schema": t.input_schema})
                owner[name] = (session, t.name)

        print("Agent ready. Tools:", ", ".join(owner))
        messages = []

        # 2. Chat loop
        while True:
            user = input("\nYou: ").strip()
            if user.lower() in {"quit", "exit"}:
                break
            messages.append({"role": "user", "content": user})

            # 3. Agent loop: let the LLM call tools until it has an answer
            while True:
                resp = await llm.messages.create(
                    model=MODEL, max_tokens=2000, system=SYSTEM,
                    tools=tools, messages=messages)
                messages.append({"role": "assistant", "content": resp.content})

                if resp.stop_reason != "tool_use":
                    print("\nAgent:", "".join(b.text for b in resp.content if b.type == "text"))
                    break

                results = []
                for block in resp.content:
                    if block.type == "tool_use":
                        session, real_name = owner[block.name]
                        print(f"  -> {block.name}({block.input})")
                        r = await session.call_tool(real_name, block.input)
                        text = "\n".join(c.text for c in r.content if c.type == "text")
                        results.append({"type": "tool_result", "tool_use_id": block.id,
                                        "content": text, "is_error": bool(r.is_error)})
                messages.append({"role": "user", "content": results})


asyncio.run(main())