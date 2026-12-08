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

# ---- Same config as agent.py ----
SERVERS = ["joyair.py"]          # add "dracair.py", "aerogo.py" here later
MODEL = "claude-sonnet-5-5"

PREFERENCES = """
- Budget: prefer the cheapest option unless it's very inconvenient
- Seat: window
- Meal: Asian Vegetarian, otherwise Vegetarian
"""

SYSTEM = f"""You are FlyGPT, a flight-booking agent. Today is 2026-12-08.
Always search every airline you have tools for before recommending anything.
Choose the flight that best fits the user's preferences and explain why.
Ask for the passenger's name before booking. After booking, reply with a
clear confirmation (airline, flight, route, date/time, class, seat, meal, ref).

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
        """Run a coroutine on the background loop and block until it's done."""
        future = asyncio.run_coroutine_threadsafe(coro, self.loop)
        return future.result()


class AgentSession:
    """Owns the MCP connections, the Claude client, and the conversation
    history. One instance lives for the whole browser session."""

    def __init__(self):
        self.loop_thread = LoopThread()
        self.llm = AsyncAnthropic()
        self.tools = []
        self.owner = {}
        self.messages = []  # Anthropic-format message history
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
        """Blocking call from the Streamlit (main) thread. Returns
        (final_text, steps) where steps is a list of tool calls made
        along the way, for display in the UI."""
        return self.loop_thread.run_coro(self._send(user_text))

    async def _send(self, user_text: str):
        self.messages.append({"role": "user", "content": user_text})
        steps = []

        while True:
            resp = await self.llm.messages.create(
                model=MODEL, max_tokens=2000, system=SYSTEM,
                tools=self.tools, messages=self.messages)
            self.messages.append({"role": "assistant", "content": resp.content})

            if resp.stop_reason != "tool_use":
                final_text = "".join(b.text for b in resp.content if b.type == "text")
                return final_text, steps

            results = []
            for block in resp.content:
                if block.type == "tool_use":
                    session, real_name = self.owner[block.name]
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

with st.sidebar:
    st.subheader("Connected tools")
    for name in st.session_state.agent.owner:
        st.markdown(f"- `{name}`")
    st.divider()
    st.subheader("Preferences")
    st.code(PREFERENCES.strip(), language=None)
    st.divider()
    if st.button("Reset conversation"):
        st.session_state.agent.messages = []
        st.session_state.history = []
        st.rerun()

for entry in st.session_state.history:
    with st.chat_message(entry["role"]):
        st.markdown(entry["content"])
        render_steps(entry.get("steps"))

if prompt := st.chat_input("Ask about flights..."):
    st.session_state.history.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    with st.chat_message("assistant"):
        with st.spinner("Thinking..."):
            final_text, steps = st.session_state.agent.send(prompt)
        st.markdown(final_text)
        render_steps(steps)

    st.session_state.history.append({"role": "assistant", "content": final_text, "steps": steps})
