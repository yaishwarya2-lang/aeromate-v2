import asyncio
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

SYSTEM = f"""You are FlyGPT, a flight-booking assistant. Today is 2026-12-08.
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
            params = StdioServerParameters(command=sys.executable, args=[path])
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


# ---------------------------------------------------------------------------
# UI
# ---------------------------------------------------------------------------
st.set_page_config(page_title="AeroMate", page_icon="✈️")
st.title("✈️ AeroMate")
st.caption("An MCP agent that books flights across your connected airline servers.")

if "agent" not in st.session_state:
    with st.spinner("Connecting to airline servers..."):
        st.session_state.agent = AgentSession()
    st.session_state.history = []
    st.session_state.pending_card = None  # mirrors agent.pending, for display

with st.sidebar:
    st.subheader("Connected tools")
    for name in st.session_state.agent.owner:
        flag = " 🔒 requires approval" if st.session_state.agent.owner[name][1] in SENSITIVE_TOOLS else ""
        st.markdown(f"- `{name}`{flag}")
    st.divider()
    st.subheader("Preferences")
    st.code(PREFERENCES.strip(), language=None)
    st.divider()
    if st.button("Reset conversation"):
        st.session_state.agent.messages = []
        st.session_state.agent.pending = None
        st.session_state.history = []
        st.session_state.pending_card = None
        st.rerun()

for entry in st.session_state.history:
    with st.chat_message(entry["role"]):
        st.markdown(entry["content"])
        render_steps(entry.get("steps"))

# --- Pending approval card: shown instead of chat input while a booking
#     is waiting for a human decision. ---
if st.session_state.pending_card:
    pending = st.session_state.pending_card
    with st.chat_message("assistant"):
        st.warning("This booking is SIMULATED (no real ticket is issued) and "
                   "needs your approval before it's confirmed.")
        with st.form("approval_form"):
            edited = {}
            for field, value in pending["input"].items():
                edited[field] = st.text_input(field.replace("_", " ").title(), value=str(value))
            col1, col2 = st.columns(2)
            confirm = col1.form_submit_button("✅ Confirm (simulated)", use_container_width=True)
            decline = col2.form_submit_button("❌ Decline", use_container_width=True)

<<<<<<< HEAD
        if confirm:
            result = st.session_state.agent.approve_pending(edited_input=edited)
            st.session_state.pending_card = None
            if result["status"] == "needs_approval":
                st.session_state.pending_card = result["pending"]
            else:
                st.session_state.history.append({"role": "assistant", "content": result["text"],
                                                  "steps": result["steps"]})
            st.rerun()

        if decline:
            result = st.session_state.agent.reject_pending()
            st.session_state.pending_card = None
            if result["status"] == "needs_approval":
                st.session_state.pending_card = result["pending"]
            else:
                st.session_state.history.append({"role": "assistant", "content": result["text"],
                                                  "steps": result["steps"]})
            st.rerun()
else:
    if prompt := st.chat_input("Ask about flights..."):
        st.session_state.history.append({"role": "user", "content": prompt})
        with st.chat_message("user"):
            st.markdown(prompt)

        with st.chat_message("assistant"):
            with st.spinner("Thinking..."):
                result = st.session_state.agent.send(prompt)

            if result["status"] == "needs_approval":
                render_steps(result["steps"])
                st.session_state.pending_card = result["pending"]
            else:
                st.markdown(result["text"])
                render_steps(result["steps"])
                st.session_state.history.append({"role": "assistant", "content": result["text"],
                                                  "steps": result["steps"]})
        st.rerun()
=======
    st.session_state.history.append({"role": "assistant", "content": final_text, "steps": steps})
>>>>>>> ff90ad420e7de0af6a1fe06a052e1395d8a4e117
