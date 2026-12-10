import asyncio
import json
import os
import re
import sys
import threading
from contextlib import AsyncExitStack

import streamlit as st
from dotenv import load_dotenv

load_dotenv()

from anthropic import AsyncAnthropic
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from memory import (
    init_db, memory_summary, get_preferences, recent_trips,
    save_preference, save_trip, forget,
)
import audit

# ---- Config ----
SERVERS = ["realflights.py", "weather.py", "currency.py"]
MODEL = "claude-sonnet-5-5"
USER_ID = "default"              # fixed until there's a login system
TARGET_CURRENCIES = ["USD", "EUR", "GBP", "AUD", "SGD"]

init_db()
audit.init_db()

# Tools listed here will never execute automatically, no matter what Claude
# decides - a human must click Confirm first. REQUIRED_FIELDS lets the agent
# reject an incomplete attempt on its own, before it ever reaches a human.
SENSITIVE_TOOLS = {"book_flight"}
REQUIRED_FIELDS = {"book_flight": ["flight_no", "passenger_name", "seat", "meal"]}

PREFERENCES = """
- Budget: prefer the cheapest option unless it's very inconvenient
- Seat: window
- Meal: Asian Vegetarian, otherwise Vegetarian
"""

SYSTEM = f"""You are AeroMate, a flight-booking assistant. Today is 2026-12-08.
Search real-time flight options for whatever route and date the user asks
about, and recommend the one that best fits their preferences, explaining why.
Ask for the passenger's name before booking.

IMPORTANT: booking is SIMULATED ONLY - there is no real reservation system
behind it. Always tell the user clearly, in your own words, that any
"booking" is a demo confirmation and not a real ticket, both before and
after you book.

You also have weather and currency-conversion tools. Use them on your own
whenever they would help - e.g. after finding flights, check the
destination's weather for the travel date, or convert the price into a
currency the user mentioned - without waiting to be asked separately for
each step. Only do this when it's actually useful, not on every message.

User preferences:
{PREFERENCES}"""


# ---------------------------------------------------------------------------
# A background thread running its own asyncio event loop forever.
# Streamlit reruns the whole script on every interaction, but this thread
# (and the MCP connections living on its loop) survives across reruns
# because it's stashed in st.session_state, not recreated each time.
# ---------------------------------------------------------------------------
class LoopThread:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_forever()

    def run_coro(self, coro):
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return future.result()


class AgentSession:
    """Owns the MCP connections, the Claude client, and the conversation
    history. One instance lives for the whole browser session.

    send() / approve_pending() / reject_pending() each return a dict:
      {"status": "done", "text": ..., "steps": [...]}
      {"status": "needs_approval", "pending": {...}, "steps": [...]}

    "needs_approval" means the agent wants to call a tool in
    SENSITIVE_TOOLS and is paused, waiting for a human decision. The real
    tool is only ever called from approve_pending().

    call_tool() is separate: it's for the UI calling a read-only tool
    directly (weather, currency) to render a dedicated card, without
    going through the chat/LLM loop at all. Never use it for a tool in
    SENSITIVE_TOOLS - the approval gate above is the only path for those.
    """

    def __init__(self):
        self.loop_thread = LoopThread()
        self.llm = AsyncAnthropic()
        self.tools = []
        self.owner = {}
        self.direct = {}
        self.messages = []
        self.pending = None
        self._stack = None
        self.loop_thread.run_coro(self._connect())

    async def _connect(self):
        self._stack = AsyncExitStack()
        await self._stack.__aenter__()
        for path in SERVERS:
            # The MCP SDK does NOT inherit the parent's environment by
            # default (it deliberately only passes a minimal safe set,
            # e.g. PATH) - without this, RAPIDAPI_KEY/ANTHROPIC_API_KEY
            # from .env or Streamlit Cloud secrets never reach the
            # subprocess, no matter how correctly they're configured.
            params = StdioServerParameters(command=sys.executable, args=[path], env=dict(os.environ))
            read, write = await self._stack.enter_async_context(stdio_client(params))
            session = await self._stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            airline = path.removesuffix(".py")
            for t in (await session.list_tools()).tools:
                name = f"{airline}__{t.name}"
                self.tools.append({"name": name,
                                   "description": f"[{airline}] {t.description or ''}",
                                   "input_schema": t.input_schema})
                self.owner[name] = (session, t.name)
                self.direct[t.name] = session

    def send(self, user_text: str):
        return self.loop_thread.run_coro(self._start_turn(user_text))

    def approve_pending(self, edited_input: dict | None = None):
        return self.loop_thread.run_coro(self._resolve_pending(approved=True, edited_input=edited_input))

    def reject_pending(self):
        return self.loop_thread.run_coro(self._resolve_pending(approved=False))

    def call_tool(self, real_name: str, tool_input: dict) -> dict:
        return self.loop_thread.run_coro(self._call_tool(real_name, tool_input))

    async def _call_tool(self, real_name: str, tool_input: dict) -> dict:
        session = self.direct.get(real_name)
        if session is None:
            return {"error": f"No tool named {real_name} is connected."}
        r = await session.call_tool(real_name, tool_input)
        text = "\n".join(c.text for c in r.content if c.type == "text")
        audit.log(USER_ID, real_name, tool_input, needed_approval=False,
                  outcome="error" if r.is_error else "auto")
        try:
            return json.loads(text)
        except Exception:
            return {"error": text}

    async def _start_turn(self, user_text: str):
        self.messages.append({"role": "user", "content": user_text})
        return await self._run_loop(steps=[])

    async def _resolve_pending(self, approved: bool, edited_input: dict | None = None):
        pending = self.pending
        self.pending = None
        results = list(pending["results_so_far"])
        steps = list(pending["steps_so_far"])

        if approved:
            final_input = edited_input or pending["input"]
            r = await pending["session"].call_tool(pending["real_name"], final_input)
            text = "\n".join(c.text for c in r.content if c.type == "text")
            is_error = bool(r.is_error)
            audit.log(USER_ID, pending["real_name"], final_input, needed_approval=True,
                      outcome="error" if is_error else "approved")
        else:
            text = ("The user reviewed this booking and declined to confirm it. "
                    "Do not book it. Ask what they'd like to change.")
            is_error = True
            audit.log(USER_ID, pending["real_name"], pending["input"], needed_approval=True,
                      outcome="declined")

        steps.append({"tool": pending["name"], "input": pending["input"], "output": text})
        results.append({"type": "tool_result", "tool_use_id": pending["tool_use_id"],
                        "content": text, "is_error": is_error})
        self.messages.append({"role": "user", "content": results})
        return await self._run_loop(steps=steps)

    async def _run_loop(self, steps: list):
        while True:
            mem = memory_summary(USER_ID)
            system_text = f"{SYSTEM}\n\n{mem}" if mem else SYSTEM
            resp = await self.llm.messages.create(
                model=MODEL, max_tokens=2000, system=system_text,
                tools=self.tools, messages=self.messages)
            # Claude's thinking blocks are cryptographically signed against the
            # exact system prompt they were created under. Our system prompt
            # includes memory_summary(), which can change turn to turn (a new
            # trip or preference gets saved), so replaying an old thinking
            # block against a new system prompt makes the API reject the
            # whole request. We don't use thinking content for anything, so
            # just drop it before storing history - never replay it.
            keep = [b for b in resp.content if b.type not in ("thinking", "redacted_thinking")]
            self.messages.append({"role": "assistant", "content": keep})

            if resp.stop_reason != "tool_use":
                final_text = "".join(b.text for b in resp.content if b.type == "text")
                return {"status": "done", "text": final_text, "steps": steps}

            results = []
            for block in resp.content:
                if block.type != "tool_use":
                    continue
                session, real_name = self.owner[block.name]

                if real_name in SENSITIVE_TOOLS:
                    missing = [f for f in REQUIRED_FIELDS.get(real_name, [])
                               if not str(block.input.get(f, "")).strip()]
                    if missing:
                        # Incomplete -> reject automatically, no human needed yet.
                        text = (f"Cannot proceed: missing required field(s) "
                                f"{', '.join(missing)}. Ask the user for these "
                                f"before trying to book again.")
                        steps.append({"tool": block.name, "input": block.input, "output": text})
                        results.append({"type": "tool_result", "tool_use_id": block.id,
                                        "content": text, "is_error": True})
                        audit.log(USER_ID, real_name, block.input, needed_approval=True,
                                  outcome="incomplete")
                        continue

                    # Complete -> pause here. The real tool call happens only
                    # inside _resolve_pending(), after a human clicks Confirm.
                    self.pending = {
                        "tool_use_id": block.id, "name": block.name,
                        "real_name": real_name, "input": block.input,
                        "session": session,
                        "results_so_far": results, "steps_so_far": steps,
                    }
                    return {"status": "needs_approval", "pending": self.pending, "steps": steps}

                r = await session.call_tool(real_name, block.input)
                text = "\n".join(c.text for c in r.content if c.type == "text")
                steps.append({"tool": block.name, "input": block.input, "output": text})
                results.append({"type": "tool_result", "tool_use_id": block.id,
                                "content": text, "is_error": bool(r.is_error)})
                audit.log(USER_ID, real_name, block.input, needed_approval=False,
                          outcome="error" if r.is_error else "auto")

            self.messages.append({"role": "user", "content": results})


def render_steps(steps):
    if not steps:
        return
    with st.expander(f"{len(steps)} tool call(s)", icon=":material/build:"):
        for s in steps:
            st.markdown(f"**{s['tool']}**`({s['input']})`")
            st.code(s["output"], language="json")


SEATS = ["Window", "Aisle", "Middle", "No preference"]
MEALS = ["Asian Vegetarian", "Vegetarian", "Non-Vegetarian", "No meal"]


def build_search_prompt(origin: str, destination: str, date_str: str) -> str:
    return (
        f"Search flights from {origin} to {destination} on {date_str}. "
        f"Show the options in a markdown table (flight, departs, arrives, "
        f"duration, stops, price) and give your recommendation with a one-line "
        f"reason. Do not ask me any questions yet - just show results."
    )


def build_booking_prompt(flight_no: str, name: str, seat: str, meal: str) -> str:
    return (
        f"Book flight {flight_no} for passenger {name}, seat preference "
        f"{seat}, meal preference {meal}. Remind me this is a simulated "
        f"booking, not a real ticket."
    )


def extract_searched_flights(steps: list) -> list:
    """Pull the parsed flight list out of the search_flights tool step, so a
    later booking can be matched against real price/origin/destination/date.
    Returns [] if nothing parses cleanly."""
    for s in steps:
        if s["tool"].endswith("search_flights"):
            try:
                return json.loads(s["output"]).get("results", [])
            except Exception:
                return []
    return []


def parse_price(price_str: str) -> float | None:
    """Pull the numeric amount out of a formatted price like '₹56,789'."""
    digits = re.sub(r"[^\d.]", "", price_str or "")
    return float(digits) if digits else None


def save_booked_trip(booking_input: dict):
    """Log a confirmed booking to memory, enriching it with details from the
    last search results when the flight number matches."""
    flight_no = str(booking_input.get("flight_no", "")).strip().lower()
    match = next(
        (f for f in st.session_state.get("last_search_flights", [])
         if str(f.get("flight_no", "")).strip().lower() == flight_no),
        None,
    )
    last_search = st.session_state.get("last_search", {})
    save_trip(
        USER_ID,
        origin=match["from"] if match else last_search.get("origin", ""),
        destination=match["to"] if match else last_search.get("destination", ""),
        travel_date=match["date"] if match else last_search.get("date", ""),
        flight=booking_input.get("flight_no", ""),
        price=match["price"] if match else "N/A",
    )


@st.cache_data(ttl=600, show_spinner=False)
def fetch_weather(_agent: AgentSession, place: str, iso_date: str) -> dict:
    return _agent.call_tool("get_weather", {"city_or_airport": place, "date": iso_date})


@st.cache_data(ttl=600, show_spinner=False)
def fetch_conversion(_agent: AgentSession, amount: float, from_currency: str, to_currency: str) -> dict:
    return _agent.call_tool(
        "convert_currency",
        {"amount": amount, "from_currency": from_currency, "to_currency": to_currency},
    )


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------
st.set_page_config(page_title="AeroMate", page_icon=":material/flight:", layout="wide")

st.title("AeroMate", icon=":material/flight:")
st.caption("Your AI flight-booking assistant — real-time search, human-approved bookings.")

if "agent" not in st.session_state:
    with st.spinner("Connecting to airline, weather and currency servers..."):
        st.session_state.agent = AgentSession()
    st.session_state.search_result = None   # last search text + steps
    st.session_state.booking_result = None  # last booking/assistant text + steps
    st.session_state.pending_card = None    # mirrors agent.pending, for display
    st.session_state.last_search = {}       # origin/destination/date of the last search
    st.session_state.last_search_flights = []  # parsed flight list from the last search

with st.sidebar:
    st.subheader("AeroMate", icon=":material/flight:")
    st.caption("Flights, weather & currency · human-approved booking")

    if st.button("Start over", icon=":material/refresh:", width="stretch"):
        st.session_state.agent.messages = []
        st.session_state.agent.pending = None
        st.session_state.search_result = None
        st.session_state.booking_result = None
        st.session_state.pending_card = None
        st.rerun()

    st.subheader("What AeroMate remembers", icon=":material/psychology:")

    prefs = get_preferences(USER_ID)
    with st.container(border=True):
        st.markdown("**Preferences**")
        if prefs:
            for k, v in prefs.items():
                st.caption(f"{k.title()}: **{v}**")
        else:
            st.caption("No preferences saved yet.")

    trips = recent_trips(USER_ID)
    with st.container(border=True):
        st.markdown("**Recent trips**")
        if trips:
            for t in trips:
                st.markdown(f"{t['origin']} → {t['destination']} · {t['travel_date'] or ''}")
                st.caption(f"{t['flight'] or ''} · {t['price'] or ''}")
        else:
            st.caption("No trips yet.")

    if st.button("Forget me", icon=":material/delete:", width="stretch"):
        forget(USER_ID)
        st.rerun()

# ---------------------------------------------------------------------------
# 1. Search form
# ---------------------------------------------------------------------------
with st.container(border=True):
    st.subheader("Search flights", icon=":material/search:")
    with st.form("search_form"):
        c1, c2, c3 = st.columns(3)
        origin = c1.text_input("From", placeholder="e.g. Indore or IDR")
        destination = c2.text_input("To", placeholder="e.g. Dubai or DXB")
        date = c3.date_input("Date", format="DD/MM/YYYY")
        search_clicked = st.form_submit_button(
            "Search flights", icon=":material/travel_explore:", width="stretch")

    if search_clicked:
        if not origin.strip() or not destination.strip():
            st.warning("Enter both a departure and a destination.")
        else:
            with st.spinner(f"Searching {origin} → {destination}..."):
                date_str = date.strftime("%d %b %Y")
                prompt = build_search_prompt(origin.strip(), destination.strip(), date_str)
                result = st.session_state.agent.send(prompt)
            st.session_state.booking_result = None
            if result["status"] == "needs_approval":
                st.session_state.pending_card = result["pending"]
            else:
                st.session_state.search_result = result
                st.session_state.last_search = {
                    "origin": origin.strip(), "destination": destination.strip(),
                    "date": date_str, "iso_date": date.strftime("%Y-%m-%d"),
                }
                st.session_state.last_search_flights = extract_searched_flights(result["steps"])
            st.rerun()

# ---------------------------------------------------------------------------
# 2. Results, plus destination weather and a currency conversion of the
#    cheapest fare - called directly so they're always visible, regardless
#    of whether the chat model decides to reach for those tools itself.
# ---------------------------------------------------------------------------
with st.container(border=True):
    st.subheader("Results", icon=":material/flight_takeoff:")
    if st.session_state.search_result:
        st.markdown(st.session_state.search_result["text"])
        render_steps(st.session_state.search_result["steps"])

        flights = st.session_state.last_search_flights
        if flights:
            weather_col, currency_col = st.columns(2)
            search = st.session_state.last_search

            with weather_col, st.container(border=True):
                st.markdown("**Weather at destination**")
                weather = fetch_weather(
                    st.session_state.agent, search.get("destination", ""), search.get("iso_date", ""))
                if weather.get("summary"):
                    st.metric(
                        weather["condition"],
                        f"{weather['temp_min_c']:.0f}–{weather['temp_max_c']:.0f}°C",
                        border=False,
                    )
                    st.caption(weather["summary"])
                else:
                    st.caption(weather.get("error", "Weather not available for this search."))

            with currency_col, st.container(border=True):
                st.markdown("**Convert cheapest price**")
                target = st.selectbox(
                    "Currency", TARGET_CURRENCIES, key="target_currency",
                    label_visibility="collapsed")
                price_value = parse_price(flights[0].get("price", ""))
                if price_value is not None:
                    conv = fetch_conversion(st.session_state.agent, price_value, "INR", target)
                    if conv.get("converted_amount") is not None:
                        st.metric(
                            target, f"{conv['converted_amount']:,.2f}",
                            f"from ₹{price_value:,.0f}", border=False)
                    else:
                        st.caption(conv.get("error", "Conversion not available for this currency."))
                else:
                    st.caption("Could not read a numeric price to convert.")
    else:
        st.caption("Run a search above to see live options here.")

# ---------------------------------------------------------------------------
# 3. Pending approval card (shown whenever a booking needs a human decision)
# ---------------------------------------------------------------------------
if st.session_state.pending_card:
    pending = st.session_state.pending_card
    with st.container(border=True):
        st.subheader("Confirm booking", icon=":material/lock:")
        st.warning(
            "Simulated booking — no real ticket is issued. Review the details "
            "below before confirming.", icon=":material/warning:")
        with st.form("approval_form"):
            edited = {}
            for field, value in pending["input"].items():
                edited[field] = st.text_input(field.replace("_", " ").title(), value=str(value))
            col1, col2 = st.columns(2)
            confirm = col1.form_submit_button(
                "Confirm (simulated)", icon=":material/check_circle:", width="stretch")
            decline = col2.form_submit_button(
                "Decline", icon=":material/cancel:", width="stretch")

        if confirm:
            result = st.session_state.agent.approve_pending(edited_input=edited)
            st.session_state.pending_card = None
            if result["status"] == "needs_approval":
                st.session_state.pending_card = result["pending"]
            else:
                st.session_state.booking_result = result
                save_booked_trip(edited)
            st.rerun()

        if decline:
            result = st.session_state.agent.reject_pending()
            st.session_state.pending_card = None
            if result["status"] == "needs_approval":
                st.session_state.pending_card = result["pending"]
            else:
                st.session_state.booking_result = result
            st.rerun()

# ---------------------------------------------------------------------------
# 4. Booking form (only once a search has produced results, and nothing is
#    currently pending approval)
# ---------------------------------------------------------------------------
elif st.session_state.search_result:
    with st.container(border=True):
        st.subheader("Book a flight", icon=":material/confirmation_number:")
        st.caption("Enter the flight number from the table above.")
        with st.form("booking_form"):
            b1, b2 = st.columns(2)
            flight_no = b1.text_input("Flight number", placeholder="e.g. IndiGo 496744")
            passenger_name = b2.text_input("Passenger name")
            b3, b4 = st.columns(2)
            seat = b3.selectbox("Seat preference", SEATS, index=0)
            meal = b4.selectbox("Meal preference", MEALS, index=0)
            remember = st.checkbox("Remember my seat and meal")
            book_clicked = st.form_submit_button(
                "Request booking (simulated)", icon=":material/send:", width="stretch")

        if book_clicked:
            if not flight_no.strip() or not passenger_name.strip():
                st.warning("Enter both a flight number and a passenger name.")
            else:
                if remember:
                    save_preference(USER_ID, "seat", seat)
                    save_preference(USER_ID, "meal", meal)
                with st.spinner("Processing..."):
                    prompt = build_booking_prompt(flight_no.strip(), passenger_name.strip(), seat, meal)
                    result = st.session_state.agent.send(prompt)
                if result["status"] == "needs_approval":
                    st.session_state.pending_card = result["pending"]
                else:
                    st.session_state.booking_result = result
                st.rerun()

# ---------------------------------------------------------------------------
# 5. Booking outcome
# ---------------------------------------------------------------------------
if st.session_state.booking_result:
    with st.container(border=True):
        st.subheader("Booking status", icon=":material/receipt_long:")
        st.markdown(st.session_state.booking_result["text"])
        render_steps(st.session_state.booking_result["steps"])
