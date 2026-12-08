import os
import random
import string

import requests
from mcp.server.mcpserver import MCPServer

mcp = MCPServer("RealFlights")

RAPIDAPI_KEY = os.environ.get("RAPIDAPI_KEY", "")
BASE_URL = "https://sky-scrapper.p.rapidapi.com/api/v1/flights"
HEADERS = {
    "X-RapidAPI-Key": RAPIDAPI_KEY,
    "X-RapidAPI-Host": "sky-scrapper.p.rapidapi.com",
}

_AIRPORT_CACHE: dict[str, dict] = {}


def _resolve_airport(query: str) -> dict:
    """Turn a city name or IATA code (e.g. 'Singapore' or 'SIN') into the
    skyId/entityId pair the search endpoint needs. Cached so repeated
    searches for the same airport don't re-call the API."""
    key = query.strip().upper()
    if key in _AIRPORT_CACHE:
        return _AIRPORT_CACHE[key]

    resp = requests.get(f"{BASE_URL}/searchAirport", headers=HEADERS,
                         params={"query": query}, timeout=15)
    resp.raise_for_status()
    results = resp.json().get("data", [])
    if not results:
        raise ValueError(f"No airport or city match found for '{query}'")

    # Prefer an exact airport entry over a city aggregate, when both exist.
    best = next((r for r in results
                 if r.get("navigation", {}).get("entityType") == "AIRPORT"), results[0])
    params = best.get("navigation", {}).get("relevantFlightParams", {})
    out = {"sky_id": params.get("skyId", key), "entity_id": params.get("entityId", "")}
    _AIRPORT_CACHE[key] = out
    return out


def _extract_flight_no(leg: dict) -> str:
    """Best-effort flight number from a leg's first segment. Falls back to
    a short placeholder if the field isn't present in this account's
    response shape."""
    try:
        seg = leg.get("segments", [{}])[0]
        carrier_code = seg.get("marketingCarrier", {}).get("alternateId", "")
        number = seg.get("flightNumber", "")
        if carrier_code or number:
            return f"{carrier_code}{number}"
    except Exception:
        pass
    return leg.get("id", "FLIGHT")[:10]


@mcp.tool()
def search_flights(origin: str, destination: str, date: str) -> dict:
    """Search REAL, live flight options (Skyscanner-sourced data) for any
    route and date - not a fixed/sample list. origin and destination can be
    an IATA airport code ('SIN', 'LHR') or a city name ('Singapore',
    'London'). date is YYYY-MM-DD."""
    if not RAPIDAPI_KEY:
        return {"error": "RAPIDAPI_KEY is not set. Add it to .env (and to your "
                          "Streamlit Cloud secrets if deployed) and restart."}

    try:
        o = _resolve_airport(origin)
        d = _resolve_airport(destination)
    except Exception as e:
        return {"error": f"Could not resolve airport/city: {e}"}

    try:
        resp = requests.get(f"{BASE_URL}/searchFlights", headers=HEADERS, params={
            "originSkyId": o["sky_id"], "destinationSkyId": d["sky_id"],
            "originEntityId": o["entity_id"], "destinationEntityId": d["entity_id"],
            "date": date, "adults": 1, "currency": "USD",
            "countryCode": "US", "market": "en-US",
        }, timeout=20)
        resp.raise_for_status()
        payload = resp.json()
    except Exception as e:
        return {"error": f"Flight search request failed: {e}"}

    itineraries = payload.get("data", {}).get("itineraries", [])
    if not itineraries:
        # The response didn't match the shape this parser expects - hand
        # back a slice of the raw payload so it can be inspected and the
        # parsing below adjusted, instead of silently returning nothing.
        return {"note": "No itineraries parsed from the response. The API may "
                         "use slightly different field names for your account - "
                         "here is a sample of the raw response to debug against.",
                "raw_sample": str(payload)[:1500]}

    flights = []
    for it in itineraries[:5]:  # cap results so the LLM's context stays small
        try:
            leg = it["legs"][0]
            carriers = leg.get("carriers", {}).get("marketing", [{}])
            flights.append({
                "flight_no": _extract_flight_no(leg),
                "airline": carriers[0].get("name", "Unknown"),
                "from": leg.get("origin", {}).get("displayCode", origin.upper()),
                "to": leg.get("destination", {}).get("displayCode", destination.upper()),
                "date": date,
                "depart": leg.get("departure"),
                "arrive": leg.get("arrival"),
                "duration_minutes": leg.get("durationInMinutes"),
                "stops": leg.get("stopCount"),
                "price": it.get("price", {}).get("formatted", "N/A"),
            })
        except Exception:
            continue  # skip any itinerary that doesn't match the expected shape

    if not flights:
        return {"note": "Itineraries were present but none parsed cleanly - "
                         "raw sample below for debugging.",
                "raw_sample": str(itineraries[0])[:1500]}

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
