## Access Link:
https://yaishwarya2-lang-mcp-flight-agent-app-pgv6on.streamlit.app/ 


# AeroMate: AI Flight-Booking Agent (MCP) 8 Dec 2026 Aisshwarya Yadav
# Describing the Product:
AeroMate is an AI flight-booking agent that searches live flight prices in real time, through the Model Context Protocol (MCP), and recommends an option against the traveler's stated preferences. Every booking is simulated and gated behind an explicit human approval step before it executes.

**Live portfolio:** https://yaishwarya2-lang-mcp-flight-agent-app-pgv6on.streamlit.app/ 

## The problem

<b>Problem statement</b>: An AI travel assistant is only useful if it can act on live, accurate data, and only trustworthy if it cannot take a consequential action (a booking) on its own.

## Why this problem:
Mock or hallucinated flight data breaks user trust the moment a real price doesn't match, and an LLM that completes a transaction unsupervised is a liability regardless of how good its reasoning is.

## Impact:
• A recommendation built on fake data misleads the traveler, even in a demo </br>
• Unsupervised booking removes the one checkpoint that makes an agentic system shippable </br>
• Without a standard tool-calling protocol, every new data source needs bespoke integration code </br>

## System Architecture:
Claude decides, MCP connects the tools, a human approves every booking
<img width="1344" height="610" alt="image" src="https://github.com/user-attachments/assets/174eebf8-6984-47cc-a694-4a72b59c199b" />
A search request goes straight to the live flight API; a booking request is routed through a human approval gate before anything executes

## Tech stack

| Layer | Technology | Role |
| --- | --- | --- |
| LLM / reasoning | Anthropic Claude (`claude-sonnet-5-5`), Messages API | Interprets intent, selects tools, writes the recommendation |
| Tool protocol | Model Context Protocol (MCP), Python SDK v2 | Standard contract for tool discovery and invocation |
| MCP server | Python (`realflights.py`), `requests` | Exposes `search_flights` / `book_flight`; calls the live flight API |
| Flight data | Sky-Scrapper (RapidAPI) | Real-time flight search and pricing |
| Transport | stdio (subprocess pipes) | Client-server communication channel |
| UI | Streamlit | Search form, results, booking form, approval card |
| Concurrency | Python `asyncio` + `threading` | Persistent async MCP session bridged into Streamlit's sync rerun model |
| Secrets | `python-dotenv`, Streamlit Cloud Secrets | API keys kept out of source control |
| Deployment | GitHub + Streamlit Community Cloud | Hosting and a shareable public link |

## Key Technical Decisions

• **Real-time data over mock data**. A recommendation is only meaningful if the prices behind it are real, so the project was rebuilt around a live pricing API instead of hardcoded flights, after ruling out providers that were shut down (Amadeus Self-Service), required a card (Duffel live mode), or returned fake data (Duffel test mode).
• **Human-in-the-loop as the trust layer**. book_flight is intercepted before execution whenever the agent requests it; a human reviews and edits every field before confirming, and no booking happens without that step.
• **Form-based UI over chat**. Search is a structured task (origin, destination, date), so a form reduces ambiguity and round-trips compared to a conversational interface, without changing the agent logic underneath.
• **Explicit environment passing to the MCP subprocess**. The MCP SDK does not inherit the parent process's full environment by default; StdioServerParameters must be given env=dict(os.environ) explicitly, or correctly configured API keys still never reach the server.

## Metrics to Gauge

| Metric | What it measures | How |
| --- | --- | --- |
| Tool-call success rate | Share of `search_flights` calls returning usable data | Log the `is_error` flag on each tool result |
| Recommendation acceptance | Share of bookings matching the agent's recommended flight | Compare recommended vs. booked flight number |
| Approval / decline ratio | Trust in the agent's booking proposals | Count of confirm vs. decline actions |
| Time to first result | Latency from search submit to results rendered | Timestamp delta around the search call |
| Provider failure rate | Reliability of the third-party data source | Count of 403 / 429 / 5xx responses over time |

## Pitfalls and Mitigations

| Risk | Mitigation |
| --- | --- |
| Free flight APIs shutting down or gating access (Amadeus shutdown, Duffel requiring a card) | Evaluated multiple providers before committing; chose one with genuine free real-time access |
| MCP subprocess silently missing the parent's environment variables | Pass `env=dict(os.environ)` explicitly to `StdioServerParameters` |
| LLM booking a flight without review | Hard-coded approval gate intercepts the sensitive tool before it ever executes |
| API key tied to the wrong RapidAPI "application," causing a false 403 | Isolated the fault with a standalone script calling the API directly, outside the app |
| Secrets leaking into version control | `.env` kept out of git from the first commit, verified before every push |

## Technical Challenges Faced

• **MCP SDK v1 → v2 migration**: FastMCP renamed to MCPServer, import path and field names changed (snake_case)
• **Mock data → real data**: Amadeus Self-Service shut down, Duffel needed a card or returned fake test data → landed on Sky-Scrapper (RapidAPI)
• **Silent env-var bug**: the MCP subprocess didn't inherit RAPIDAPI_KEY / ANTHROPIC_API_KEY by default — fixed with env=dict(os.environ) in StdioServerParameters
• **RapidAPI 403 "not subscribed"**: the key belonged to a different RapidAPI "application" than the one actually subscribed — isolated with a standalone test script, then matched key to app
• **Streamlit reruns vs. a persistent async connection**: solved with LoopThread — a background asyncio loop bridged via run_coroutine_threadsafe
• **Live merge conflict crash:** a bad merge pushed literal <<<<<<< HEAD markers to production — recovered by resending a known-good file rather than hand-editing
• **Secrets hygiene**: .env kept out of GitHub the entire time via .gitignore
• **Chat UI → form UI**: switched for a more usable, less ambiguous booking flow

## Outcome
AeroMate shows that MCP's real value isn't the AI itself — it's the clean separation it enforces between reasoning (the agent) and capability (the server). Real-time data, human oversight, and new integrations (another airline, another data source) can each be added without touching the agent's core logic. The result is a small, auditable pattern that transfers directly to any agentic system that needs to act in the real world safely.

## Author

Aisshwarya Yadav · [LinkedIn](https://www.linkedin.com/in/aisshwaryayadav24) · [yaishwarya2@gmail.com](mailto:yaishwarya2@gmail.com)
