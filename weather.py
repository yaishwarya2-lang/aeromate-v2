import requests
from mcp.server.mcpserver import MCPServer

mcp = MCPServer("Weather")

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"

# IATA code -> city name, just enough to feed the geocoding lookup.
# Kept separate from realflights.py's map on purpose (different file, no shared state).
AIRPORT_TO_CITY = {
    "AMD": "Ahmedabad", "IDR": "Indore", "BOM": "Mumbai", "DEL": "Delhi",
    "BLR": "Bangalore", "MAA": "Chennai", "HYD": "Hyderabad", "CCU": "Kolkata",
    "PNQ": "Pune", "GOI": "Goa", "JAI": "Jaipur", "COK": "Kochi", "LKO": "Lucknow",
    "DXB": "Dubai", "AUH": "Abu Dhabi", "SHJ": "Sharjah", "DOH": "Doha",
    "SIN": "Singapore", "BKK": "Bangkok", "KUL": "Kuala Lumpur",
    "LHR": "London", "CDG": "Paris", "FRA": "Frankfurt",
    "JFK": "New York", "YYZ": "Toronto", "SYD": "Sydney",
}

# Open-Meteo's WMO weather codes, condensed to plain English.
WEATHER_CODES = {
    0: "Clear sky", 1: "Mainly clear", 2: "Partly cloudy", 3: "Overcast",
    45: "Fog", 48: "Depositing rime fog",
    51: "Light drizzle", 53: "Moderate drizzle", 55: "Dense drizzle",
    61: "Slight rain", 63: "Moderate rain", 65: "Heavy rain",
    71: "Slight snow", 73: "Moderate snow", 75: "Heavy snow",
    80: "Slight rain showers", 81: "Moderate rain showers", 82: "Violent rain showers",
    95: "Thunderstorm", 96: "Thunderstorm with hail", 99: "Thunderstorm with heavy hail",
}


def _place_name(query: str) -> str:
    """3-letter airport code -> city name; anything else is passed through as-is."""
    key = query.strip()
    if len(key) == 3 and key.isalpha():
        return AIRPORT_TO_CITY.get(key.upper(), key)
    return key


@mcp.tool()
def get_weather(city_or_airport: str, date: str) -> dict:
    """Short weather forecast (Open-Meteo, no API key needed) for a city name
    or 3-letter airport code, on a given date (YYYY-MM-DD). Open-Meteo only
    forecasts about 16 days ahead - dates further out will return an error."""
    place = _place_name(city_or_airport)

    try:
        geo = requests.get(GEOCODE_URL, params={"name": place, "count": 1}, timeout=15).json()
    except Exception as e:
        return {"error": f"Geocoding request failed: {e}"}

    matches = geo.get("results")
    if not matches:
        return {"error": f"Could not find a location for '{city_or_airport}'."}
    loc = matches[0]
    resolved_name = ", ".join(p for p in (loc.get("name"), loc.get("country")) if p)

    try:
        fc = requests.get(FORECAST_URL, params={
            "latitude": loc["latitude"],
            "longitude": loc["longitude"],
            "daily": "weathercode,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
            "timezone": "auto",
            "start_date": date,
            "end_date": date,
        }, timeout=15).json()
    except Exception as e:
        return {"error": f"Forecast request failed: {e}"}

    daily = fc.get("daily") or {}
    dates = daily.get("time", [])
    if date not in dates:
        return {"error": f"No forecast available for {date} at {resolved_name}. "
                          f"Open-Meteo only forecasts about 16 days ahead."}

    i = dates.index(date)
    code = daily["weathercode"][i]
    tmax = daily["temperature_2m_max"][i]
    tmin = daily["temperature_2m_min"][i]
    rain_chance = (daily.get("precipitation_probability_max") or [None])[i]
    condition = WEATHER_CODES.get(code, "Unknown conditions")

    summary = f"{resolved_name} on {date}: {condition}, {tmin:.0f}-{tmax:.0f}°C"
    if rain_chance is not None:
        summary += f", {rain_chance}% chance of rain"

    return {
        "location": resolved_name,
        "date": date,
        "condition": condition,
        "temp_min_c": tmin,
        "temp_max_c": tmax,
        "rain_chance_percent": rain_chance,
        "summary": summary,
    }


if __name__ == "__main__":
    mcp.run()
