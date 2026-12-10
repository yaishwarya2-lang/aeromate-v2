"""Append-only audit log: every tool call, approval and decline.

Stored as a table in aeromate_memory.db rather than a separate audit.log
file. Reasons: the app already manages that database with sqlite3 (no new
file-locking code needed), SQLite safely serializes concurrent writes from
the several processes this app runs (the Streamlit app plus the
realflights.py/weather.py/currency.py subprocesses), and keeping one file
means the trail can be queried/filtered later without writing a log parser.
"""
import json
import sqlite3
from datetime import datetime, timezone

DB_PATH = "aeromate_memory.db"

# Any input key containing one of these words has its value redacted before
# being written. None of today's tools actually accept a credential as an
# argument (each server reads its own API key from its environment, never
# from a tool call), so this is defensive/future-proofing, not a live fix.
REDACT_WORDS = ("key", "token", "secret", "password")


def _run(sql, params=(), fetch=False):
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        cur = conn.execute(sql, params)
        rows = [dict(r) for r in cur.fetchall()] if fetch else None
        conn.commit()
        return rows
    finally:
        conn.close()


def init_db():
    """Create the audit_log table once, at app start."""
    _run(
        "CREATE TABLE IF NOT EXISTS audit_log ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, user_id TEXT, "
        "tool TEXT, input TEXT, needed_approval INTEGER, outcome TEXT)"
    )


def _redact(tool_input: dict) -> dict:
    return {
        k: ("***REDACTED***" if any(word in k.lower() for word in REDACT_WORDS) else v)
        for k, v in (tool_input or {}).items()
    }


def log(user_id: str, tool: str, tool_input: dict, needed_approval: bool, outcome: str):
    """Record one tool call. outcome is one of:
    'auto' (ran immediately, no approval needed), 'approved', 'declined',
    'incomplete' (sensitive tool call rejected before a human ever saw it,
    e.g. missing a required field), or 'error'."""
    _run(
        "INSERT INTO audit_log (ts, user_id, tool, input, needed_approval, outcome) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (datetime.now(timezone.utc).isoformat(), user_id, tool,
         json.dumps(_redact(tool_input)), int(needed_approval), outcome),
    )


def recent(limit=20):
    """Most recent entries first - for a future audit-log viewer."""
    return _run(
        "SELECT ts, tool, input, needed_approval, outcome FROM audit_log "
        "ORDER BY id DESC LIMIT ?",
        (limit,), fetch=True,
    )


if __name__ == "__main__":
    init_db()
    log("demo", "search_flights", {"origin": "IDR", "destination": "DXB"}, False, "auto")
    log("demo", "book_flight", {"flight_no": "6E 123", "api_key": "sk-should-not-appear"},
        True, "approved")
    for row in recent(5):
        print(row)
