# AeroMate v2

AeroMate is an MCP-based flight-booking agent (Streamlit UI, Claude agent,
MCP server in realflights.py). v1 lives in a separate repo, mcp-flight-agent.
Never touch or reference v1 files.

## v2 goals, in build order
1. Memory (memory.py, SQLite): saved preferences and past trips, added to the system prompt
2. Weather MCP server (Open-Meteo, no API key)
3. Currency MCP server (Frankfurter, no API key)
4. Planner loop that chains tools across servers
5. Tiered approvals: reads run automatically, spending needs full review
6. Audit log of every tool call, approval and decline

## Rules
- Never commit .env, API keys or aeromate_memory.db
- The human approval gate on bookings must never be weakened or skipped
- Make small changes, one step at a time, and explain each in plain English
- Ask before running git push
- I am an AI product manager learning this code, so prefer simple, readable code