"""Market movements from public USD quotes, fetched alongside the edition sources."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from http.client import HTTPException
import json
import logging
from math import isfinite
import re
from urllib.request import Request
from zoneinfo import ZoneInfo

from feeds import bounded_response

MOVE_THRESHOLD = 5
BITCOIN = "BTC"
STOCKS = ("NVDA", "AMD", "MSFT", "GOOGL", "AVGO", "PLTR")
MARKET_ZONE = ZoneInfo("America/New_York")


def quote_json(url):
    request = Request(url, headers={"User-Agent": "SuperRadar/0.1 (lector personal)",
                                    "Accept": "application/json"})
    return json.loads(bounded_response(request))


def recent_change(symbol, now):
    if symbol == BITCOIN:
        data = quote_json("https://api.coingecko.com/api/v3/simple/price?"
                          "ids=bitcoin&vs_currencies=usd&include_24hr_change=true&include_last_updated_at=true")["bitcoin"]
        updated = int(data["last_updated_at"])
        if not -120 <= now - updated <= 6 * 3600:
            return None
        return float(data["usd_24h_change"]), "Últimas 24 h", updated, "CoinGecko"

    response = quote_json(f"https://api.nasdaq.com/api/quote/{symbol}/info?assetclass=stocks")
    data = response["data"]["primaryData"]
    stamp = re.match(r"[A-Za-z]{3} \d{1,2}, \d{4}", data["lastTradeTimestamp"])
    if not stamp:
        return None
    date = datetime.strptime(stamp.group(), "%b %d, %Y").date()
    if not 0 <= (datetime.fromtimestamp(now, MARKET_ZONE).date() - date).days <= 4:
        return None
    change = data["percentageChange"]
    if isinstance(change, str):
        change = change.strip().removesuffix("%")
    return (float(change), "Frente al cierre anterior",
            date.strftime("%d/%m/%Y"), "Nasdaq")


def scan_market(now):
    def movement(symbol):
        try:
            quote = recent_change(symbol, now)
            if quote is not None:
                change, period, updated, provider = quote
                if isfinite(change) and abs(change) >= MOVE_THRESHOLD:
                    return dict(symbol=symbol, change=change, period=period, updated=updated, provider=provider)
        except (OSError, HTTPException, ValueError, TypeError, KeyError, OverflowError) as error:
            logging.warning("Cotización de %s no disponible (%s)", symbol, type(error).__name__)
        return None

    with ThreadPoolExecutor(max_workers=4) as executor:
        alerts = [alert for alert in executor.map(movement, (BITCOIN, *STOCKS)) if alert]
    return sorted(alerts, key=lambda alert: abs(alert["change"]), reverse=True)
