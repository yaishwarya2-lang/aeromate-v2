import os
import random
import string

import requests
from mcp.server.mcpserver import MCPServer

# Load .env when this MCP server runs as its own process, so it sees the key too.
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

mcp = MCPServer("RealFlights")

SERPAPI_KEY = os.environ.get("SERPAPI_API_KEY", "")
SERPAPI_URL = "https://serpapi.com/search.json"

# City names -> IATA codes, so "Ahmedabad" works as well as "AMD"
CITY_TO_IATA = {
    "AHMEDABAD": "AMD", "INDORE": "IDR", "MUMBAI": "BOM", "DELHI": "DEL",
    "NEW DELHI": "DEL", "BANGALORE": "BLR", "BENGALURU": "BLR",
    "CHENNAI": "MAA", "HYDERABAD": "HYD", "KOLKATA": "CCU", "PUNE": "PNQ",
    "GOA": "GOI", "JAIPUR": "JAI", "KOCHI": "COK", "LUCKNOW": "LKO",
    "DUBAI": "DXB", "ABU DHABI": "AUH", "SHARJAH": "SHJ", "DOHA": "DOH",
    "SINGAPORE": "SIN", "BANGKOK": "BKK", "KUALA LUMPUR": "KUL",
    "LONDON": "LHR", "PARIS": "CDG", "FRANKFURT": "FRA",
    "NEW YORK": "JFK", "TORONTO": "YYZ", "SYDNEY": "SYD",
}


def _resolve_airport(query: str) -> str:
    """Turn a city name or IATA code into an IATA code. No API call needed."""
    key = query.strip().upper()
    if len(key) == 3 and key.isalpha():
        return key
    if key in CITY_TO_IATA:
        return CITY_TO_IATA[key]
    raise ValueError(f"Unknown airport or city: {query}. Please use the 3-letter airport code.")


def _format_price(price) -> str:
    if isinstance(price, (int, float)):
        return f"₹{price:,.0f}"
    return "N/A"


@mcp.tool()
def search_flights(origin: str, destination: str, date: str) -> dict:
    """Search REAL, live flight options (Google Flights data via SerpApi) for
    any route and date - not a fixed/sample list. origin and destination can
    be an IATA airport code ('SIN', 'LHR') or a city name ('Singapore',
    'London'). date is YYYY-MM-DD. Prices are one-way, 1 adult, in INR."""
    if not SERPAPI_KEY:
        return {"error": "SERPAPI_API_KEY is not set. Add it to .env (and to your "
                          "Streamlit Cloud secrets if deployed) and restart."}

    try:
        o = _resolve_airport(origin)
        d = _resolve_airport(destination)
    except Exception as e:
        return {"error": f"Could not resolve airport/city: {e}"}

    try:
        resp = requests.get(SERPAPI_URL, params={
            "engine": "google_flights",
            "departure_id": o,
            "arrival_id": d,
            "outbound_date": date,
            "type": "2",          # one-way
            "adults": 1,
            "currency": "INR",
            "hl": "en",
            "gl": "in",
            "api_key": SERPAPI_KEY,
        }, timeout=30)
        payload = resp.json()
    except Exception as e:
        return {"error": f"Flight search request failed: {e}"}

    if resp.status_code != 200 or "error" in payload:
        return {"error": f"SerpApi error (HTTP {resp.status_code}): "
                         f"{payload.get('error', 'unknown error')}"}

    options = payload.get("best_flights", []) + payload.get("other_flights", [])
    if not options:
        return {"note": f"No flights found for {o} -> {d} on {date}.",
                "raw_sample": str(payload.get("search_metadata", {}))[:500]}

    flights = []
    for opt in options:
        try:
            legs = opt["flights"]
            first, last = legs[0], legs[-1]
            flights.append({
                "flight_no": " / ".join(leg.get("flight_number", "") for leg in legs),
                "airline": " + ".join(dict.fromkeys(leg.get("airline", "Unknown") for leg in legs)),
                "from": first["departure_airport"].get("id", o),
                "to": last["arrival_airport"].get("id", d),
                "date": date,
                "depart": first["departure_airport"].get("time"),
                "arrive": last["arrival_airport"].get("time"),
                "duration_minutes": opt.get("total_duration"),
                "stops": len(legs) - 1,
                "layovers": [
                    f"{l.get('id', l.get('name', ''))} ({l.get('duration', '?')} min"
                    f"{', overnight' if l.get('overnight') else ''})"
                    for l in opt.get("layovers", [])
                ],
                "price": _format_price(opt.get("price")),
                "_price_value": opt.get("price") or float("inf"),
            })
        except Exception:
            continue  # skip any option that doesn't match the expected shape

    if not flights:
        return {"note": "Flights were returned but none parsed cleanly - "
                         "raw sample below for debugging.",
                "raw_sample": str(options[0])[:1500]}

    # Cheapest first, capped so the LLM's context stays small
    flights.sort(key=lambda f: f["_price_value"])
    flights = flights[:6]
    for f in flights:
        f.pop("_price_value", None)

    return {"results": flights, "count": len(flights)}


@mcp.tool()
def book_flight(flight_no: str, passenger_name: str, seat: str, meal: str) -> dict:
    """SIMULATED booking only. No real airline reservation is made - there is
    no public API that lets an individual actually ticket a real seat.
    Use this only after a human has reviewed and approved the exact details.
    seat and meal are preferences only (no live seat map or meal data exists
    for these real-time search results)."""
    ref = "SIM-" + "".join(random.choices(string.ascii_uppercase + string.digits, k=6))
    return {
        "booking_ref": ref,
        "status": "SIMULATED - this is a demo confirmation, not a real reservation",
        "flight_no": flight_no,
        "passenger": passenger_name,
        "seat": seat,
        "meal": meal,
    }


if __name__ == "__main__":
    mcp.run()