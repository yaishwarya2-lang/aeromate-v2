import os
import requests
from dotenv import load_dotenv

load_dotenv()
key = os.getenv("SERPAPI_API_KEY")   # use the same name as in your .env

print("Key loaded:", bool(key))

r = requests.get("https://serpapi.com/search.json", params={
    "engine": "google_flights",
    "departure_id": "AMD",
    "arrival_id": "DXB",
    "outbound_date": "2027-01-07",
    "type": "2",
    "api_key": key,
})
print("SerpApi status:", r.status_code)
print(r.text[:300])