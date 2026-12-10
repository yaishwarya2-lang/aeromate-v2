"""Makes ONE airport lookup and shows whether the provider is rate-limiting you."""
import os
import requests
from dotenv import load_dotenv

load_dotenv()
KEY = os.getenv("RAPIDAPI_KEY")  # change this name if your .env uses a different one

if not KEY:
    raise SystemExit("No key found. Check the variable name in your .env file.")

resp = requests.get(
    "https://sky-scrapper.p.rapidapi.com/api/v1/flights/searchAirport",
    params={"query": "Indore", "locale": "en-US"},
    headers={"x-rapidapi-key": KEY, "x-rapidapi-host": "sky-scrapper.p.rapidapi.com"},
    timeout=20,
)

print("Status:", resp.status_code)
for name, value in resp.headers.items():
    if any(word in name.lower() for word in ("limit", "remaining", "retry", "reset")):
        print(f"{name}: {value}")
print("Body preview:", resp.text[:200])
