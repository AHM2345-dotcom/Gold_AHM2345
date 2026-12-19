
import os
import time
import requests
from datetime import datetime, timezone, timedelta

ITICK_TOKEN = os.environ["ITICK_TOKEN"]
BOT_TOKEN = os.environ["TELEGRAM_BOT_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
GEMINI_API_KEY = os.environ["GEMINI_API_KEY"]

GEMINI_MODEL = "gemini-3.8-flash"
ITICK_URL = "https://api-free.itick.org/forex/kline"

TIMEFRAMES = {
    "M5": ("2", 5),
    "M15": ("3", 15),
    "M30": ("4", 30),
    "H1": ("5", 60),
    "D1": ("8", 1440),
    "W1": ("9", 10080),
}


def send_telegram(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    r = requests.post(
        url,
        json={"chat_id": CHAT_ID, "text": message},
        timeout=30
    )
    r.raise_for_status()


def get_candles(k_type, limit=250):
    headers = {
        "accept": "application/json",
        "token": ITICK_TOKEN
    }

    params = {
        "region": "GB",
        "code": "XAUUSD",
        "kType": k_type,
        "limit": str(limit)
    }

    r = requests.get(
        ITICK_URL,
        headers=headers,
        params=params,
        timeout=30
    )
    r.raise_for_status()

    result = r.json()

    if result.get("code") != 0 or not result.get("data"):
        raise RuntimeError(f"iTick error: {result}")

    now = datetime.now(timezone.utc)
    candles = []

    for c in result["data"]:
        candle_time = datetime.fromtimestamp(
            c["t"] / 1000, timezone.utc
        )

        candles.append({
            "t": int(c["t"]),
            "o": float(c["o"]),
            "h": float(c["h"]),
            "l": float(c["l"]),
            "c": float(c["c"]),
            "v": float(c.get("v", 0))
        })

    # Yalnız bağlanmış şamlar
    minutes = int(params["limit"])  # overwritten below
    durations = {
        "2": 5, "3": 15, "4": 30,
        "5": 60, "8": 1440, "9": 10080
    }
    duration = durations[k_type]

    candles = [
        c for c in candles
        if datetime.fromtimestamp(
            c["t"] / 1000, timezone.utc
        ) + timedelta(minutes=duration) <= now
    ]

    return sorted(candles, key=lambda x: x["t"])


def make_h4(hourly):
    groups = {}

    for c in hourly:
        dt = datetime.fromtimestamp(
            c["t"] / 1000, timezone.utc
        )

        start_hour = (dt.hour // 4) * 4
        bucket = dt.replace(
            hour=start_hour, minute=0,
            second=0, microsecond=0
        )
        key = int(bucket.timestamp() * 1000)

        groups.setdefault(key, []).append(c)

    result = []

    for key, group in sorted(groups.items()):
        group = sorted(group, key=lambda x: x["t"])

        if len(group) != 4:
            continue

        expected = [
            key + i * 60 * 60 * 1000
            for i in range(4)
        ]

        if [c["t"] for c in group] != expected:
            continue

        result.append({
            "t": key,
            "o": group[0]["o"],
            "h": max(c["h"] for c in group),
            "l": min(c["l"] for c in group),
            "c": group[-1]["c"],
            "v": sum(c["v"] for c in group)
        })

    return result


def ema(values, period):
    if len(values) < period:
        return None

    result = sum(values[:period]) / period
    multiplier = 2 / (period + 1)

    for value in values[period:]:
        result = (
            value - result
        ) * multiplier + result

    return result


def rsi(values, period=14):
    if len(values) < period + 1:
        return None

    changes = [
        values[i] - values[i - 1]
        for i in range(1, len(values))
    ]

    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(changes)):
        avg_gain = (
            avg_gain * (period - 1) + gains[i]
        ) / period

        avg_loss = (
            avg_loss * (period - 1) + losses[i]
        ) / period

    if avg_loss == 0:
        return 100.0

    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def calculate(candles):
    if len(candles) < 35:
        return None

    closes = [c["c"] for c in candles]
    price = closes[-1]

    e50 = ema(closes, 50)
    e200 = ema(closes, 200)

    rsi_value = rsi(closes)

    ema12 = ema(closes, 12)
    ema26 = ema(closes, 26)

    macd_values = []

    if len(closes) >= 40:
        for i in range(26, len(closes) + 1):
            fast = ema(closes[:i], 12)
            slow = ema(closes[:i], 26)
            macd_values.append(fast - slow)

    macd_line = (
        macd_values[-1] if macd_values else None
    )
    signal = ema(macd_values, 9) if len(macd_values) >= 9 else None

    trend = "NEUTRAL"

    if e50 is not None and e200 is not None:
        if price > e50 > e200:
            trend = "BULLISH"
        elif price < e50 < e200:
            trend = "BEARISH"

    elif e50 is not None:
        if price > e50:
            trend = "BULLISH"
        elif price < e50:
            trend = "BEARISH"

    macd_status = "N/A"

    if macd_line is not None and signal is not None:
        macd_status = (
            "BUY" if macd_line > signal else "SELL"
        )

    support = min(c["l"] for c in candles[-50:])
    resistance = max(c["h"] for c in candles[-50:])

    return {
        "price": price,
        "ema50": e50,
        "ema200": e200,
        "rsi": rsi_value,
        "macd": macd_status,
        "trend": trend,
        "support": support,
        "resistance": resistance
    }


def fmt(value):
    return "N/A" if value is None else f"{value:.2f}"


def get_gemini_analysis(data):
    url = (
        "https://generativelanguage.googleapis.com/"
        f"v1beta/models/{GEMINI_MODEL}:generateContent"
    )

    prompt = f"""
Sən XAUUSD üzrə texniki analiz köməkçisisən.

Aşağıdakı real texniki məlumatları təhlil et:

{data}

Azərbaycan dilində cavab ver.

Tələblər:
1. Bütün timeframe-ləri birlikdə təhlil et.
2. Əvvəl əsas trendi müəyyən et.
3. M5 və M15 giriş üçün, M30 və H1 təsdiq üçün,
   H4, D1 və W1 böyük trend üçün istifadə olunsun.
4. Trend ziddiyyətlərini göstər.
5. Support və Resistance zonalarını izah et.
6. RSI və MACD siqnallarını şərh et.
7. BUY, SELL və ya WAIT qərarı ver.
8. Entry, Stop Loss, TP1, TP2, TP3 yalnız
   texniki əsaslandırma olduqda göstərilsin.
9. Məlumat çatışmırsa WAIT yaz.
10. Gələcək qiyməti dəqiq bildiyini iddia etmə.
11. Heç bir göstəricini uydurma.

Cavab strukturu:
📊 ÜMUMİ BAZAR ANALİZİ
📈 TIMEFRAME ANALİZİ
🟢 ALICILAR / 🔴 SATICILAR
📍 SUPPORT / RESISTANCE
🎯 TİCARƏT SİQNALI
⚠️ RİSKLƏR
"""

    response = requests.post(
        url,
        params={"key": GEMINI_API_KEY},
        json={
            "contents": [{
                "parts": [{"text": prompt}]
            }],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": 1200
            }
        },
        timeout=60
    )

    response.raise_for_status()
    result = response.json()

    return result["candidates"][0]["content"]["parts"][0]["text"]


def main():
    datasets = {}

    # M5, M15, M30, H1, D1, W1
    for name, (code, minutes) in TIMEFRAMES.items():
        print(f"Downloading {name}...")
        datasets[name] = get_candles(
            code,
            500 if name in ("H1", "W1") else 250
        )
        time.sleep(0.3)

    # H4 H1 şamlarından yaradılır
    datasets["H4"] = make_h4(datasets["H1"])

    order = ["M5", "M15", "M30", "H1", "H4", "D1", "W1"]

    analyses = {}

    for name in order:
        analyses[name] = calculate(datasets[name])

    if not analyses["M5"]:
        raise RuntimeError("M5 indicator data unavailable")

    # Telegram cədvəli
    lines = [
        "🟡 XAUUSD | MULTI-TIMEFRAME",
        "━━━━━━━━━━━━━━━━━━━━",
        "TF | TREND | EMA50 | EMA200 | RSI | MACD",
        "━━━━━━━━━━━━━━━━━━━━"
    ]

    for name in order:
        a = analyses[name]

        if not a:
            lines.append(f"{name} | DATA INSUFFICIENT")
            continue

        lines.append(
            f"{name} | {a['trend']} | "
            f"{fmt(a['ema50'])} | "
            f"{fmt(a['ema200'])} | "
            f"{fmt(a['rsi'])} | {a['macd']}"
        )

    lines.append("━━━━━━━━━━━━━━━━━━━━")

    lines.append(
        f"M5 Support: {fmt(analyses['M5']['support'])}"
    )
    lines.append(
        f"M5 Resistance: {fmt(analyses['M5']['resistance'])}"
    )

    table = "\n".join(lines)

    # AI üçün məlumat
    ai_data = ""

    for name in order:
        a = analyses[name]

        if not a:
            ai_data += f"\n{name}: DATA INSUFFICIENT\n"
            continue

        ai_data += (
            f"\n{name}: "
            f"Price={fmt(a['price'])}, "
            f"Trend={a['trend']}, "
            f"EMA50={fmt(a['ema50'])}, "
            f"EMA200={fmt(a['ema200'])}, "
            f"RSI={fmt(a['rsi'])}, "
            f"MACD={a['macd']}, "
            f"Support={fmt(a['support'])}, "
            f"Resistance={fmt(a['resistance'])}\n"
        )

    try:
        ai_text = get_gemini_analysis(ai_data)
    except Exception as error:
        ai_text = (
            "⚠️ AI analizi hazır deyil.\n"
            f"Səbəb: {str(error)[:300]}"
        )

    message = (
        table
        + "\n\n"
        + "━━━━━━━━━━━━━━━━━━━━\n"
        + "🧠 AI İZAHLİ ANALİZ\n"
        + "━━━━━━━━━━━━━━━━━━━━\n"
        + ai_text
        + "\n\nSource: iTick + Gemini"
    )

    send_telegram(message)


if __name__ == "__main__":
    main()
