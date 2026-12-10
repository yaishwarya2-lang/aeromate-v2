"""AeroMate v2 memory: remembers traveler preferences and past trips in SQLite.

How it works: the database stores facts. Before each LLM call, memory_summary()
turns those facts into a short piece of text that is added to the system prompt.
The model never "remembers" anything itself; it simply reads what we hand it.
"""
import sqlite3
from datetime import datetime, timezone

DB_PATH = "aeromate_memory.db"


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
    """Create the two tables once, at app start."""
    _run(
        "CREATE TABLE IF NOT EXISTS preferences ("
        "user_id TEXT, key TEXT, value TEXT, PRIMARY KEY (user_id, key))"
    )
    _run(
        "CREATE TABLE IF NOT EXISTS trips ("
        "id INTEGER PRIMARY KEY AUTOINCREMENT, user_id TEXT, booked_at TEXT, "
        "origin TEXT, destination TEXT, travel_date TEXT, flight TEXT, price TEXT)"
    )


def save_preference(user_id, key, value):
    """Insert or update one preference, e.g. ('seat', 'Window')."""
    _run(
        "INSERT INTO preferences (user_id, key, value) VALUES (?, ?, ?) "
        "ON CONFLICT(user_id, key) DO UPDATE SET value = excluded.value",
        (user_id, key, value),
    )


def get_preferences(user_id):
    rows = _run(
        "SELECT key, value FROM preferences WHERE user_id = ?", (user_id,), fetch=True
    )
    return {r["key"]: r["value"] for r in rows}


def save_trip(user_id, origin, destination, travel_date, flight, price):
    """Call this only after the traveler confirms a booking."""
    _run(
        "INSERT INTO trips (user_id, booked_at, origin, destination, travel_date, "
        "flight, price) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (user_id, datetime.now(timezone.utc).isoformat(), origin, destination,
         travel_date, flight, price),
    )


def recent_trips(user_id, limit=3):
    return _run(
        "SELECT origin, destination, travel_date, flight, price FROM trips "
        "WHERE user_id = ? ORDER BY id DESC LIMIT ?",
        (user_id, limit),
        fetch=True,
    )


def memory_summary(user_id):
    """Plain-text memory to append to the system prompt. Empty if nothing is known."""
    prefs = get_preferences(user_id)
    trips = recent_trips(user_id)
    parts = []
    if prefs:
        parts.append("Saved preferences: " + "; ".join(f"{k}={v}" for k, v in prefs.items()) + ".")
    if trips:
        past = "; ".join(
            f"{t['origin']} to {t['destination']} on {t['travel_date']} ({t['flight']}, {t['price']})"
            for t in trips
        )
        parts.append("Recent trips: " + past + ".")
    if not parts:
        return ""
    return (
        "What you remember about this traveler (use it to personalize, "
        "and never invent anything beyond it): " + " ".join(parts)
    )


def forget(user_id):
    """Privacy control: delete everything stored for this traveler."""
    _run("DELETE FROM preferences WHERE user_id = ?", (user_id,))
    _run("DELETE FROM trips WHERE user_id = ?", (user_id,))


if __name__ == "__main__":
    init_db()
    save_preference("demo", "seat", "Window")
    save_preference("demo", "meal", "Asian Vegetarian")
    save_trip("demo", "Mumbai", "Dubai", "2027-01-24", "IndiGo 491455", "$256")
    print(memory_summary("demo"))
    forget("demo")
    print("After forget():", repr(memory_summary("demo")))
