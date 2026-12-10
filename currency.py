import requests
from mcp.server.mcpserver import MCPServer

mcp = MCPServer("Currency")

FRANKFURTER_URL = "https://api.frankfurter.app/latest"


@mcp.tool()
def convert_currency(amount: float, from_currency: str, to_currency: str) -> dict:
    """Convert an amount between currencies using live Frankfurter exchange
    rates (no API key needed). from_currency and to_currency are 3-letter
    ISO codes, e.g. INR, USD, EUR, AED, GBP."""
    frm = from_currency.strip().upper()
    to = to_currency.strip().upper()

    try:
        resp = requests.get(
            FRANKFURTER_URL,
            params={"amount": amount, "from": frm, "to": to},
            timeout=15,
        )
        payload = resp.json()
    except Exception as e:
        return {"error": f"Currency conversion request failed: {e}"}

    if resp.status_code != 200 or "rates" not in payload:
        return {"error": f"Frankfurter error (HTTP {resp.status_code}): "
                          f"{payload.get('message', payload)}"}

    converted = payload["rates"].get(to)
    if converted is None:
        return {"error": f"No rate found for {frm} -> {to}."}

    return {
        "amount": amount,
        "from": frm,
        "to": to,
        "rate_date": payload.get("date"),
        "converted_amount": converted,
        "summary": f"{amount:,.2f} {frm} = {converted:,.2f} {to} (rate date {payload.get('date')})",
    }


if __name__ == "__main__":
    mcp.run()
