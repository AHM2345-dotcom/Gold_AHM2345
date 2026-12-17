
import os
import requests
from datetime import datetime, timezone, timedelta

ITICK_TOKEN = os.environ["ITICK_TOKEN"]
BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]

def send_telegram(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    r = requests.post(
        url,
        json={"chat_id": CHAT_ID, "text": message},
        timeout=20
    )
    r.raise_for_status()

def main():
    url = "https://api-free.itick.org/forex/kline"

    headers = {
        "accept": "application/json",
        "token": ITICK_TOKEN
    }

    params = {
        "region": "GB",
        "code": "XAUUSD",
        "kType": "2",
        "limit": "10"
    }

    r = requests.get(
        url,
        headers=headers,
        params=params,
        timeout=20
    )
    r.raise_for_status()
    result = r.json()

    if result.get("code") != 0 or not result.get("data"):
        raise RuntimeError(f"iTick error: {result}")

    now = datetime.now(timezone.utc)
    candles = result["data"]

    completed = [
        c for c in candles
        if datetime.fromtimestamp(
            c["t"] / 1000, timezone.utc
        ) + timedelta(minutes=5) <= now
    ]

    if not completed:
        raise RuntimeError("No completed M5 candle found")

    candle = max(completed, key=lambda c: c["t"])

    candle_time = datetime.fromtimestamp(
        candle["t"] / 1000, timezone.utc
    )

    message = (
        "🟡 XAUUSD | M5\n"
        "━━━━━━━━━━━━━━\n"
        f"Open: {candle['o']}\n"
        f"High: {candle['h']}\n"
        f"Low: {candle['l']}\n"
        f"Close: {candle['c']}\n"
        f"Volume: {candle.get('v', 'N/A')}\n\n"
        f"Candle time UTC: {candle_time:%H:%M}\n"
        "Source: iTick\n"
        "Status: Closed candle"
    )

    send_telegram(message)

if __name__ == "__main__":
    main()
