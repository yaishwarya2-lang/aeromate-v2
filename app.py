import asyncio
import os
import sys
import threading
from contextlib import AsyncExitStack

import streamlit as st
from dotenv import load_dotenv

load_dotenv()

from anthropic import AsyncAnthropic
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

# ---- Config ----
SERVERS = ["realflights.py"]     # real-time search via Skyscanner-sourced data
MODEL = "claude-sonnet-5-5"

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
    """

    def __init__(self):
        self.loop_thread = LoopThread()
        self.llm = AsyncAnthropic()
        self.tools = []
        self.owner = {}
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

    def send(self, user_text: str):
        return self.loop_thread.run_coro(self._start_turn(user_text))

    def approve_pending(self, edited_input: dict | None = None):
        return self.loop_thread.run_coro(self._resolve_pending(approved=True, edited_input=edited_input))

    def reject_pending(self):
        return self.loop_thread.run_coro(self._resolve_pending(approved=False))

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
        else:
            text = ("The user reviewed this booking and declined to confirm it. "
                    "Do not book it. Ask what they'd like to change.")
            is_error = True

        steps.append({"tool": pending["name"], "input": pending["input"], "output": text})
        results.append({"type": "tool_result", "tool_use_id": pending["tool_use_id"],
                        "content": text, "is_error": is_error})
        self.messages.append({"role": "user", "content": results})
        return await self._run_loop(steps=steps)

    async def _run_loop(self, steps: list):
        while True:
            resp = await self.llm.messages.create(
                model=MODEL, max_tokens=2000, system=SYSTEM,
                tools=self.tools, messages=self.messages)
            self.messages.append({"role": "assistant", "content": resp.content})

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

            self.messages.append({"role": "user", "content": results})


def render_steps(steps):
    if not steps:
        return
    with st.expander(f"🔧 {len(steps)} tool call(s)"):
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


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------
st.set_page_config(page_title="AeroMate", page_icon="🧭", layout="centered")

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700;800&display=swap');

html, body, [class*="css"] { font-family: 'Inter', sans-serif; }

:root {
    --am-primary: #2563eb;
    --am-primary-dark: #1d4ed8;
    --am-accent: #f97316;
    --am-bg-soft: #f8fafc;
}

/* Hero header */
.am-hero {
    background: linear-gradient(135deg, #1e3a8a 0%, #2563eb 55%, #38bdf8 100%);
    border-radius: 18px;
    padding: 28px 32px;
    margin-bottom: 1.4rem;
    box-shadow: 0 8px 24px rgba(30, 58, 138, 0.25);
    color: white;
}
.am-hero h1 {
    margin: 0;
    font-size: 2rem;
    font-weight: 800;
    letter-spacing: -0.02em;
}
.am-hero p {
    margin: 6px 0 0 0;
    opacity: 0.9;
    font-size: 0.95rem;
}

/* Sidebar cards */
.am-card {
    background: white;
    border: 1px solid #e2e8f0;
    border-radius: 12px;
    padding: 14px 16px;
    margin-bottom: 12px;
    box-shadow: 0 1px 3px rgba(0,0,0,0.04);
}
.am-card h4 {
    margin: 0 0 8px 0;
    font-size: 0.8rem;
    text-transform: uppercase;
    letter-spacing: 0.06em;
    color: #64748b;
    font-weight: 700;
}
.am-tool-pill {
    display: inline-block;
    background: #eff6ff;
    color: var(--am-primary-dark);
    border: 1px solid #bfdbfe;
    border-radius: 999px;
    padding: 3px 10px;
    font-size: 0.78rem;
    font-family: monospace;
    margin: 2px 4px 2px 0;
}
.am-tool-pill.locked {
    background: #fff7ed;
    color: #c2410c;
    border-color: #fed7aa;
}

/* Buttons */
.stButton button, .stFormSubmitButton button {
    border-radius: 10px !important;
    font-weight: 600 !important;
}

/* Section cards */
.am-section {
    background: white;
    border: 1px solid #e2e8f0;
    border-radius: 16px;
    padding: 22px 24px;
    margin-bottom: 1.2rem;
    box-shadow: 0 1px 3px rgba(0,0,0,0.04);
}
.am-section h3 {
    margin: 0 0 14px 0;
    font-size: 1.05rem;
    font-weight: 700;
    color: #0f172a;
}
.am-note {
    background: #fff7ed;
    border: 1px solid #fed7aa;
    border-radius: 12px;
    padding: 10px 14px;
    color: #9a3412;
    font-weight: 600;
    font-size: 0.88rem;
    margin-bottom: 14px;
}
.am-empty {
    color: #94a3b8;
    font-size: 0.92rem;
    padding: 8px 0 2px 0;
}

/* Hide default Streamlit chat bubbles if any linger */
[data-testid="stChatMessage"] {
    border-radius: 14px;
    padding: 4px 6px;
}
</style>
""", unsafe_allow_html=True)

st.markdown("""
<div class="am-hero">
    <h1>🧭 AeroMate</h1>
    <p>Your AI flight-booking assistant — real-time search, human-approved bookings.</p>
</div>
""", unsafe_allow_html=True)

if "agent" not in st.session_state:
    with st.spinner("Connecting to airline servers..."):
        st.session_state.agent = AgentSession()
    st.session_state.search_result = None   # last search text + steps
    st.session_state.booking_result = None  # last booking/assistant text + steps
    st.session_state.pending_card = None    # mirrors agent.pending, for display

with st.sidebar:
    st.markdown("### ✈️ AeroMate")
    st.caption("Real-time search · human-approved booking")
    st.divider()

    if st.button("🔄 Start over", use_container_width=True):
        st.session_state.agent.messages = []
        st.session_state.agent.pending = None
        st.session_state.search_result = None
        st.session_state.booking_result = None
        st.session_state.pending_card = None
        st.rerun()

# ---------------------------------------------------------------------------
# 1. Search form
# ---------------------------------------------------------------------------
st.markdown('<div class="am-section"><h3>🔍 Search flights</h3>', unsafe_allow_html=True)
with st.form("search_form"):
    c1, c2, c3 = st.columns([1, 1, 1])
    origin = c1.text_input("From", placeholder="e.g. Indore or IDR")
    destination = c2.text_input("To", placeholder="e.g. Dubai or DXB")
    date = c3.date_input("Date", format="DD/MM/YYYY")
    search_clicked = st.form_submit_button("Search flights", use_container_width=True)
st.markdown('</div>', unsafe_allow_html=True)

if search_clicked:
    if not origin.strip() or not destination.strip():
        st.warning("Enter both a departure and a destination.")
    else:
        with st.spinner(f"Searching {origin} → {destination}..."):
            prompt = build_search_prompt(origin.strip(), destination.strip(), date.strftime("%d %b %Y"))
            result = st.session_state.agent.send(prompt)
        st.session_state.booking_result = None
        if result["status"] == "needs_approval":
            st.session_state.pending_card = result["pending"]
        else:
            st.session_state.search_result = result
        st.rerun()

# ---------------------------------------------------------------------------
# 2. Results
# ---------------------------------------------------------------------------
st.markdown('<div class="am-section"><h3>✈️ Results</h3>', unsafe_allow_html=True)
if st.session_state.search_result:
    st.markdown(st.session_state.search_result["text"])
    render_steps(st.session_state.search_result["steps"])
else:
    st.markdown('<p class="am-empty">Run a search above to see live options here.</p>', unsafe_allow_html=True)
st.markdown('</div>', unsafe_allow_html=True)

# ---------------------------------------------------------------------------
# 3. Pending approval card (shown whenever a booking needs a human decision)
# ---------------------------------------------------------------------------
if st.session_state.pending_card:
    pending = st.session_state.pending_card
    st.markdown('<div class="am-section"><h3>🔒 Confirm booking</h3>', unsafe_allow_html=True)
    st.markdown(
        '<div class="am-note">🔒 Simulated booking — no real ticket is issued. '
        'Review the details below before confirming.</div>', unsafe_allow_html=True)
    with st.form("approval_form"):
        edited = {}
        for field, value in pending["input"].items():
            edited[field] = st.text_input(field.replace("_", " ").title(), value=str(value))
        col1, col2 = st.columns(2)
        confirm = col1.form_submit_button("✅ Confirm (simulated)", use_container_width=True)
        decline = col2.form_submit_button("❌ Decline", use_container_width=True)
    st.markdown('</div>', unsafe_allow_html=True)

    if confirm:
        result = st.session_state.agent.approve_pending(edited_input=edited)
        st.session_state.pending_card = None
        if result["status"] == "needs_approval":
            st.session_state.pending_card = result["pending"]
        else:
            st.session_state.booking_result = result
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
    st.markdown('<div class="am-section"><h3>🧾 Book a flight</h3>', unsafe_allow_html=True)
    st.caption("Enter the flight number from the table above.")
    with st.form("booking_form"):
        b1, b2 = st.columns([1, 1])
        flight_no = b1.text_input("Flight number", placeholder="e.g. IndiGo 496744")
        passenger_name = b2.text_input("Passenger name")
        b3, b4 = st.columns([1, 1])
        seat = b3.selectbox("Seat preference", SEATS, index=0)
        meal = b4.selectbox("Meal preference", MEALS, index=0)
        book_clicked = st.form_submit_button("Request booking (simulated)", use_container_width=True)
    st.markdown('</div>', unsafe_allow_html=True)

    if book_clicked:
        if not flight_no.strip() or not passenger_name.strip():
            st.warning("Enter both a flight number and a passenger name.")
        else:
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
    st.markdown('<div class="am-section"><h3>📋 Booking status</h3>', unsafe_allow_html=True)
    st.markdown(st.session_state.booking_result["text"])
    render_steps(st.session_state.booking_result["steps"])
    st.markdown('</div>', unsafe_allow_html=True)