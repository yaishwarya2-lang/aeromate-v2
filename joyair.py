from mcp.server.mcpserver import MCPServer

mcp = MCPServer("JoyAir")

# Fake data stands in for a real airline database
FLIGHTS = [
    {"flight_no": "JA101", "from": "SIN", "to": "LHR", "date": "2026-12-20",
     "depart": "23:45", "class": "Economy", "price_usd": 780,
     "seats_left": ["12A", "12C", "30F"],
     "meals": ["Standard", "Vegetarian", "Asian Vegetarian"]},
    {"flight_no": "JA205", "from": "SIN", "to": "LHR", "date": "2026-12-20",
     "depart": "09:10", "class": "Business", "price_usd": 3200,
     "seats_left": ["2A", "3K"], "meals": ["Chef's Menu", "Vegetarian"]},
    {"flight_no": "JA330", "from": "SIN", "to": "STN", "date": "2026-12-20",
     "depart": "13:30", "class": "Economy", "price_usd": 690,
     "seats_left": ["21A", "21B"], "meals": ["Standard"]},
]
BOOKINGS = {}


@mcp.tool()
def search_flights(origin: str, destination: str, date: str) -> list[dict]:
    """Search JoyAir flights. origin and destination are IATA airport codes
    (e.g. SIN, LHR, STN). date is YYYY-MM-DD."""
    return [f for f in FLIGHTS
            if f["from"] == origin.upper()
            and f["to"] == destination.upper()
            and f["date"] == date]


@mcp.tool()
def book_flight(flight_no: str, passenger_name: str, seat: str, meal: str) -> dict:
    """Book a JoyAir flight. seat must be one of the flight's seats_left,
    meal must be one of its meals."""
    flight = next((f for f in FLIGHTS if f["flight_no"] == flight_no), None)
    if not flight:
        return {"error": f"No flight {flight_no}"}
    if seat not in flight["seats_left"]:
        return {"error": f"Seat {seat} not available", "seats_left": flight["seats_left"]}
    if meal not in flight["meals"]:
        return {"error": f"Meal {meal} not offered", "meals": flight["meals"]}
    flight["seats_left"].remove(seat)
    ref = f"JOY{len(BOOKINGS) + 1:04d}"
    BOOKINGS[ref] = {"flight": flight, "passenger": passenger_name, "seat": seat, "meal": meal}
    return {"booking_ref": ref, **BOOKINGS[ref]}


if __name__ == "__main__":
    mcp.run()  # stdio transport: talks over stdin/stdout