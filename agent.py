import asyncio
import json
import sys
from contextlib import AsyncExitStack

from anthropic import AsyncAnthropic
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from dotenv import load_dotenv
load_dotenv()

from memory import init_db, memory_summary, save_preference, save_trip
import audit

SERVERS = ["realflights.py", "weather.py", "currency.py"]
MODEL = "claude-sonnet-5-5"
USER_ID = "default"               # fixed until there's a login system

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

You also have weather and currency-conversion tools. Use them on your own
whenever they would help answer the question - e.g. after finding flights,
check the destination's weather for the travel date, or convert the price
into a currency the user mentioned - without waiting to be asked separately
for each step. Only do this when it's actually useful, not on every message.

User preferences:
{PREFERENCES}"""

# CLAUDE.md: "The human approval gate on bookings must never be weakened or
# skipped." Any tool listed here pauses for a real [y/N] from the human
# before it runs, no matter how confident the model is. Reads (search_flights,
# get_weather, convert_currency, memory lookups) are NOT in this set, so they
# run automatically - only tools that spend money or book something belong here.
SENSITIVE_TOOLS = {"book_flight"}


def _match_flight(flights, flight_no):
    """Find the parsed search result for this flight number, if we have one."""
    target = str(flight_no).strip().lower()
    return next(
        (f for f in flights if str(f.get("flight_no", "")).strip().lower() == target),
        None,
    )


async def main():
    init_db()
    audit.init_db()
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
                name = f"{airline}__{t.name}"            # e.g. realflights__search_flights
                tools.append({"name": name,
                              "description": f"[{airline}] {t.description or ''}",
                              "input_schema": t.input_schema})
                owner[name] = (session, t.name)

        print("Agent ready. Tools:", ", ".join(owner))
        messages = []
        last_flights = []   # parsed results from the most recent search_flights call

        # 2. Chat loop
        while True:
            user = input("\nYou: ").strip()
            if user.lower() in {"quit", "exit"}:
                break
            messages.append({"role": "user", "content": user})

            # 3. Agent loop: let the LLM call tools until it has an answer
            while True:
                mem = memory_summary(USER_ID)
                system_text = f"{SYSTEM}\n\n{mem}" if mem else SYSTEM
                resp = await llm.messages.create(
                    model=MODEL, max_tokens=2000, system=system_text,
                    tools=tools, messages=messages)
                # Thinking blocks are signed against the exact system prompt
                # they were created under. Our system prompt includes
                # memory_summary(), which can change turn to turn, so an old
                # thinking block replayed against a new system prompt makes
                # the API reject the whole request. Drop it before storing.
                keep = [b for b in resp.content if b.type not in ("thinking", "redacted_thinking")]
                messages.append({"role": "assistant", "content": keep})

                if resp.stop_reason != "tool_use":
                    print("\nAgent:", "".join(b.text for b in resp.content if b.type == "text"))
                    break

                results = []
                for block in resp.content:
                    if block.type != "tool_use":
                        continue
                    session, real_name = owner[block.name]

                    if real_name in SENSITIVE_TOOLS:
                        print(f"\nThe agent wants to book this (simulated): {block.input}")
                        answer = input("Confirm this booking? [y/N] ").strip().lower()
                        if answer != "y":
                            text = ("The user reviewed this booking and declined to confirm "
                                    "it. Do not book it. Ask what they'd like to change.")
                            results.append({"type": "tool_result", "tool_use_id": block.id,
                                            "content": text, "is_error": True})
                            audit.log(USER_ID, real_name, block.input, needed_approval=True,
                                      outcome="declined")
                            continue

                    print(f"  -> {block.name}({block.input})")
                    r = await session.call_tool(real_name, block.input)
                    text = "\n".join(c.text for c in r.content if c.type == "text")
                    results.append({"type": "tool_result", "tool_use_id": block.id,
                                    "content": text, "is_error": bool(r.is_error)})
                    needed_approval = real_name in SENSITIVE_TOOLS
                    if r.is_error:
                        outcome = "error"
                    else:
                        outcome = "approved" if needed_approval else "auto"
                    audit.log(USER_ID, real_name, block.input, needed_approval=needed_approval,
                              outcome=outcome)

                    if real_name == "search_flights":
                        try:
                            last_flights = json.loads(text).get("results", [])
                        except Exception:
                            pass

                    if real_name in SENSITIVE_TOOLS and not r.is_error:
                        match = _match_flight(last_flights, block.input.get("flight_no", ""))
                        save_trip(
                            USER_ID,
                            origin=match["from"] if match else "",
                            destination=match["to"] if match else "",
                            travel_date=match["date"] if match else "",
                            flight=block.input.get("flight_no", ""),
                            price=match["price"] if match else "N/A",
                        )
                        if block.input.get("seat"):
                            save_preference(USER_ID, "seat", block.input["seat"])
                        if block.input.get("meal"):
                            save_preference(USER_ID, "meal", block.input["meal"])

                messages.append({"role": "user", "content": results})


asyncio.run(main())
