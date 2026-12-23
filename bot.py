
import os
import time
import html
import requests
from io import BytesIO
from datetime import datetime, timezone
from PIL import Image, ImageDraw, ImageFont

# ==========================================================
# XAUUSD TELEGRAM AI BOT
# Multi-timeframe + Technical indicators + White table image
# ==========================================================

ITICK_TOKEN = os.getenv("ITICK_TOKEN", "").strip()
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

ITICK_URL = "https://api-free.itick.org/forex/kline"
GEMINI_MODEL = "gemini-3.8-flash"
GEMINI_URL = (
    f"https://generativelanguage.googleapis.com/v1beta/"
    f"models/{GEMINI_MODEL}:generateContent"
)

ORDER = ["M5", "M15", "M30", "H1", "H4", "D1", "W1"]

# iTick timeframe codes
TF_CODES = {
    "M5": ("2", 5),
    "M15": ("3", 15),
    "M30": ("4", 30),
    "H1": ("5", 60),
    "D1": ("8", 1440),
}

REQUEST_TIMEOUT = 35
MAX_ATTEMPTS = 3
ITICK_INTERVAL = 18
TELEGRAM_LIMIT = 3900

_last_itick = 0.0


# ---------------- HTTP ----------------

def http_request(method, url, itick=False, **kwargs):
    global _last_itick

    for attempt in range(MAX_ATTEMPTS):

        if itick:
            wait = ITICK_INTERVAL - (time.monotonic() - _last_itick)
            if wait > 0:
                print(f"iTick gözləmə: {wait:.1f}s")
                time.sleep(wait)

        try:
            response = requests.request(
                method, url, timeout=REQUEST_TIMEOUT, **kwargs
            )
        except requests.RequestException:
            if attempt == MAX_ATTEMPTS - 1:
                raise
            time.sleep(10 * (attempt + 1))
            continue

        if itick:
            _last_itick = time.monotonic()

        if response.status_code not in (429, 500, 502, 503, 504):
            response.raise_for_status()
            return response

        if attempt < MAX_ATTEMPTS - 1:
            retry = response.headers.get("Retry-After")
            try:
                delay = float(retry) if retry else (
                    60 * (attempt + 1) if response.status_code == 429
                    else 15 * (attempt + 1)
                )
            except (TypeError, ValueError):
                delay = 60 * (attempt + 1)

            delay = max(5, min(delay, 180))
            print(f"HTTP {response.status_code}: {delay}s gözləmə")
            time.sleep(delay)

    raise RuntimeError("HTTP sorğusu uğursuz oldu.")


def check_secrets():
    missing = [
        name for name, value in [
            ("ITICK_TOKEN", ITICK_TOKEN),
            ("TELEGRAM_BOT_TOKEN", BOT_TOKEN),
            ("TELEGRAM_CHAT_ID", CHAT_ID),
            ("GEMINI_API_KEY", GEMINI_API_KEY),
        ] if not value
    ]

    if missing:
        raise RuntimeError("Çatışmayan GitHub Secrets: " + ", ".join(missing))


# ---------------- iTick DATA ----------------

def fetch_page(k_type, limit=500, end_time=None):
    params = {
        "region": "GB",
        "code": "XAUUSD",
        "kType": str(k_type),
        "limit": str(limit),
    }

    if end_time is not None:
        params["et"] = str(end_time)

    response = http_request(
        "GET",
        ITICK_URL,
        itick=True,
        headers={
            "accept": "application/json",
            "token": ITICK_TOKEN,
        },
        params=params,
    )

    result = response.json()

    if result.get("code") not in (0, "0", None):
        raise RuntimeError(f"iTick: {result.get('msg', result)}")

    return result.get("data") or []


def get_candles(k_type, minutes, limit=250, pages=1):
    raw = []
    end_time = None

    for _ in range(pages):
        batch = fetch_page(
            k_type, min(limit, 500), end_time
        )

        if not batch:
            break

        raw.extend(batch)

        oldest = min(int(x["t"]) for x in batch)

        if len(batch) < min(limit, 500):
            break

        end_time = oldest - 1

    unique = {}

    for item in raw:
        try:
            candle = {
                "t": int(item["t"]),
                "o": float(item["o"]),
                "h": float(item["h"]),
                "l": float(item["l"]),
                "c": float(item["c"]),
                "v": float(item.get("v", 0) or 0),
            }
            unique[candle["t"]] = candle
        except (KeyError, ValueError, TypeError):
            continue

    now = int(datetime.now(timezone.utc).timestamp() * 1000)
    duration = minutes * 60 * 1000

    closed = [
        x for x in unique.values()
        if x["t"] + duration <= now
    ]

    return sorted(closed, key=lambda x: x["t"])


# ---------------- BUILD H4 / W1 ----------------

def make_h4(hourly):
    groups = {}
    hour = 3600000
    block = 4 * hour

    for candle in hourly:
        bucket = (candle["t"] // block) * block
        groups.setdefault(bucket, []).append(candle)

    result = []

    for bucket, group in sorted(groups.items()):
        group.sort(key=lambda x: x["t"])

        expected = [bucket + i * hour for i in range(4)]

        if [x["t"] for x in group] != expected:
            continue

        result.append({
            "t": bucket,
            "o": group[0]["o"],
            "h": max(x["h"] for x in group),
            "l": min(x["l"] for x in group),
            "c": group[-1]["c"],
            "v": sum(x["v"] for x in group),
        })

    return result


def make_w1(daily):
    groups = {}
    day = 86400000
    week = 7 * day

    now = int(datetime.now(timezone.utc).timestamp() * 1000)

    for candle in daily:
        dt = datetime.fromtimestamp(
            candle["t"] / 1000, timezone.utc
        )

        monday = dt.replace(
            hour=0, minute=0, second=0, microsecond=0
        )

        start = int(monday.timestamp() * 1000) - dt.weekday() * day
        groups.setdefault(start, []).append(candle)

    result = []

    for start, group in sorted(groups.items()):
        if start + week > now:
            continue

        group.sort(key=lambda x: x["t"])

        if len(group) < 4:
            continue

        result.append({
            "t": start,
            "o": group[0]["o"],
            "h": max(x["h"] for x in group),
            "l": min(x["l"] for x in group),
            "c": group[-1]["c"],
            "v": sum(x["v"] for x in group),
        })

    return result


# ---------------- INDICATORS ----------------

def ema(values, period):
    if len(values) < period:
        return None

    current = sum(values[:period]) / period
    multiplier = 2 / (period + 1)

    for value in values[period:]:
        current += (value - current) * multiplier

    return current


def rsi(values, period=14):
    if len(values) <= period:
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
        return 100.0 if avg_gain > 0 else 50.0

    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def macd(values):
    if len(values) < 35:
        return None, None, None

    def series(period):
        result = [None] * (period - 1)
        current = sum(values[:period]) / period
        result.append(current)
        multiplier = 2 / (period + 1)

        for value in values[period:]:
            current += (value - current) * multiplier
            result.append(current)

        return result

    fast = series(12)
    slow = series(26)

    line = [
        a - b if a is not None and b is not None else None
        for a, b in zip(fast, slow)
    ]

    valid = [x for x in line if x is not None]

    if len(valid) < 9:
        return None, None, None

    signal = ema(valid, 9)
    value = valid[-1]

    return value, signal, value - signal


def atr(candles, period=14):
    if len(candles) <= period:
        return None

    ranges = []

    for i in range(1, len(candles)):
        current = candles[i]
        previous = candles[i - 1]["c"]

        ranges.append(max(
            current["h"] - current["l"],
            abs(current["h"] - previous),
            abs(current["l"] - previous),
        ))

    value = sum(ranges[:period]) / period

    for x in ranges[period:]:
        value = (value * (period - 1) + x) / period

    return value


# ---------------- ANALYSIS ----------------

def calculate(candles):
    if len(candles) < 35:
        return None

    closes = [x["c"] for x in candles]
    price = closes[-1]

    e50 = ema(closes, 50)
    e200 = ema(closes, 200)
    rv = rsi(closes)
    mv, ms, mh = macd(closes)
    av = atr(candles)

    if e50 is None:
        trend = "INSUFFICIENT"
    elif e200 is not None and price > e50 > e200:
        trend = "BULLISH"
    elif e200 is not None and price < e50 < e200:
        trend = "BEARISH"
    elif price > e50:
        trend = "BULLISH"
    elif price < e50:
        trend = "BEARISH"
    else:
        trend = "NEUTRAL"

    recent = candles[-50:]
    lower = price * 0.92
    upper = price * 1.08

    relevant = [
        x for x in recent
        if x["h"] <= upper and x["l"] >= lower
    ]

    if len(relevant) < 5:
        relevant = recent[-20:]

    support = min(x["l"] for x in relevant)
    resistance = max(x["h"] for x in relevant)

    if mh is None:
        momentum = "INSUFFICIENT"
    elif mh > 0:
        momentum = "BUYERS"
    elif mh < 0:
        momentum = "SELLERS"
    else:
        momentum = "NEUTRAL"

    return {
        "price": price,
        "ema50": e50,
        "ema200": e200,
        "rsi": rv,
        "macd": mv,
        "macd_signal": ms,
        "macd_hist": mh,
        "momentum": momentum,
        "trend": trend,
        "support": support,
        "resistance": resistance,
        "atr": av,
        "count": len(candles),
        "time": candles[-1]["t"],
    }


def fmt(value, digits=2):
    return "—" if value is None else f"{value:.{digits}f}"


# ---------------- WHITE TABLE IMAGE ----------------

def create_table_image(analyses):
    width = 1400
    row_height = 115
    header_height = 140
    height = header_height + row_height * 7 + 80

    img = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(img)

    font_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
    bold_path = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

    try:
        font = ImageFont.truetype(font_path, 38)
        bold = ImageFont.truetype(bold_path, 38)
        small = ImageFont.truetype(font_path, 27)
    except OSError:
        font = ImageFont.load_default()
        bold = font
        small = font

    columns = [0, 270, 650, 1030, 1400]

    draw.text(
        (35, 25),
        "XAUUSD MULTI-TIMEFRAME TECHNICAL ANALYSIS",
        fill="black",
        font=bold,
    )

    headers = ["TIMEFRAME", "SUPPORT", "RESISTANCE", "DIRECTION"]

    top = 90
    bottom = top + header_height

    for i, label in enumerate(headers):
        draw.rectangle(
            [columns[i], top, columns[i + 1], bottom],
            outline="black",
            width=4,
        )

        box = draw.textbbox((0, 0), label, font=bold)
        x = columns[i] + (
            columns[i + 1] - columns[i] - (box[2] - box[0])
        ) / 2

        draw.text((x, top + 45), label, fill="black", font=bold)

    for index, name in enumerate(ORDER):
        y1 = bottom + index * row_height
        y2 = y1 + row_height
        item = analyses.get(name)

        if item:
            direction = {
                "BULLISH": "UP",
                "BEARISH": "DOWN",
                "NEUTRAL": "NEUTRAL",
            }.get(item["trend"], "N/A")

            values = [
                name,
                fmt(item["support"]),
                fmt(item["resistance"]),
                direction,
            ]
        else:
            values = [name, "—", "—", "N/A"]

        for i, value in enumerate(values):
            draw.rectangle(
                [columns[i], y1, columns[i + 1], y2],
                outline="black",
                width=4,
            )

            box = draw.textbbox((0, 0), value, font=font)
            x = columns[i] + (
                columns[i + 1] - columns[i] - (box[2] - box[0])
            ) / 2

            y = y1 + (row_height - (box[3] - box[1])) / 2

            draw.text((x, y), value, fill="black", font=font)

    output = BytesIO()
    img.save(output, format="PNG")
    output.seek(0)

    return output


# ---------------- TRADE PLAN ----------------

def determine_plan(analyses):
    names = ["W1", "D1", "H4", "H1", "M30", "M15"]

    if any(analyses.get(x) is None for x in names):
        return {
            "decision": "WAIT",
            "reason": "Əsas timeframe məlumatları tam deyil.",
        }

    w1, d1, h4, h1, m30, m15 = [
        analyses[x] for x in names
    ]

    bullish = all(
        x["trend"] == "BULLISH" for x in (w1, d1, h4, h1, m30, m15)
    )

    bearish = all(
        x["trend"] == "BEARISH" for x in (w1, d1, h4, h1, m30, m15)
    )

    buy_momentum = (
        m15["rsi"] is not None
        and 50 <= m15["rsi"] <= 68
        and m15["macd_hist"] is not None
        and m15["macd_hist"] > 0
    )

    sell_momentum = (
        m15["rsi"] is not None
        and 32 <= m15["rsi"] <= 50
        and m15["macd_hist"] is not None
        and m15["macd_hist"] < 0
    )

    if bullish and buy_momentum:
        decision = "BUY"
        direction = 1
        reason = "Bütün əsas timeframe-lər yüksəlişi təsdiqləyir."
    elif bearish and sell_momentum:
        decision = "SELL"
        direction = -1
        reason = "Bütün əsas timeframe-lər enişi təsdiqləyir."
    else:
        return {
            "decision": "WAIT",
            "reason": "Timeframe uyğunluğu və momentum təsdiqi yoxdur.",
        }

    entry = m15["price"]
    volatility = m15["atr"]

    if volatility is None or volatility <= 0:
        return {
            "decision": "WAIT",
            "reason": "ATR məlumatı yoxdur.",
        }

    risk = 1.5 * volatility

    return {
        "decision": decision,
        "reason": reason,
        "entry": entry,
        "stop": entry - direction * risk,
        "tp1": entry + direction * risk,
        "tp2": entry + direction * risk * 2,
        "tp3": entry + direction * risk * 3,
    }


# ---------------- AI INPUT ----------------

def build_ai_input(analyses):
    rows = []

    for name in ORDER:
        x = analyses.get(name)

        if not x:
            rows.append(f"{name}: məlumat yoxdur")
            continue

        rows.append(
            f"{name}: Trend={x['trend']}; "
            f"Price={fmt(x['price'],3)}; "
            f"EMA50={fmt(x['ema50'],3)}; "
            f"EMA200={fmt(x['ema200'],3)}; "
            f"RSI={fmt(x['rsi'],1)}; "
            f"MACD histogram={fmt(x['macd_hist'],4)}; "
            f"MACD={x['momentum']}; "
            f"Support={fmt(x['support'],3)}; "
            f"Resistance={fmt(x['resistance'],3)}; "
            f"ATR={fmt(x['atr'],3)}; "
            f"Candles={x['count']}"
        )

    return "\n".join(rows)


# ---------------- GEMINI ----------------

def get_gemini_analysis(data, plan):
    fixed = (
        f"QƏTİ QƏRAR: {plan['decision']}. "
        f"Səbəb: {plan['reason']}"
    )

    if plan["decision"] in ("BUY", "SELL"):
        fixed += (
            f" Entry={fmt(plan['entry'])}; "
            f"SL={fmt(plan['stop'])}; "
            f"TP1={fmt(plan['tp1'])}; "
            f"TP2={fmt(plan['tp2'])}; "
            f"TP3={fmt(plan['tp3'])}. Rəqəmləri dəyişmə."
        )

    prompt = f"""
Sən XAUUSD üzrə ehtiyatlı texniki analistsən.
Yalnız Azərbaycan dilində cavab ver.

GÖSTƏRİCİLƏR:
{data}

{fixed}

Bu bölmələri ardıcıllıqla yaz:

📊 ÜMUMİ BAZAR İSTİQAMƏTİ
⏱ TIMEFRAME ANALİZİ
🟢 ALICILAR / 🔴 SATICILAR
📍 SUPPORT / RESISTANCE
🎯 TİCARƏT QƏRARI
⚠️ RİSKLƏR

Tələblər:
- W1, D1, H4 əsas istiqamətdir.
- H1 və M30 təsdiq üçündür.
- M15 və M5 giriş vaxtlaması üçündür.
- Hər timeframe üçün trend, RSI, MACD izah et.
- EMA50 və EMA200 mövqeyini izah et.
- EMA200 yoxdursa bunu bildir.
- Ziddiyyət varsa WAIT səbəbini izah et.
- Qəti qərarı dəyişmə.
- WAIT olduqda Entry, SL və TP yazma.
- Qiymət uydurma.
- Riskləri və mümkün saxta qırılmaları izah et.
- Təxminən 250-400 söz yaz.
- Sadə Telegram mətni istifadə et.
""".strip()

    response = http_request(
        "POST",
        GEMINI_URL,
        headers={
            "x-goog-api-key": GEMINI_API_KEY,
            "Content-Type": "application/json",
        },
        json={
            "contents": [
                {"parts": [{"text": prompt}]}
            ],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": 2200,
            },
        },
    )

    result = response.json()
    candidates = result.get("candidates") or []

    if not candidates:
        raise RuntimeError("Gemini cavabı yoxdur.")

    parts = candidates[0].get("content", {}).get("parts", [])
    answer = "\n".join(
        p.get("text", "") for p in parts if p.get("text")
    ).strip()

    required = [
        "ÜMUMİ BAZAR",
        "TIMEFRAME",
        "SUPPORT",
        "RİSK",
    ]

    upper = answer.upper()

    if len(answer) < 300 or any(x not in upper for x in required):
        raise RuntimeError("Gemini cavabı natamamdır.")

    return answer


# ---------------- LOCAL FALLBACK ----------------

def local_analysis(analyses, plan):
    lines = [
        "📊 ÜMUMİ BAZAR İSTİQAMƏTİ",
        "Trendlər bütün timeframe-lər üzrə müqayisə edilib.",
        "",
        "⏱ TIMEFRAME ANALİZİ",
    ]

    for name in ORDER:
        x = analyses.get(name)

        if not x:
            lines.append(f"{name}: məlumat kifayət deyil.")
            continue

        lines.append(
            f"{name}: {x['trend']}; "
            f"RSI={fmt(x['rsi'],1)}; "
            f"MACD={x['momentum']}; "
            f"EMA50={fmt(x['ema50'])}; "
            f"EMA200={fmt(x['ema200'])}."
        )

    lines.extend([
        "",
        "🟢 ALICILAR / 🔴 SATICILAR",
        "MACD histogram və RSI momentum göstəriciləri ilə qiymətləndirilib.",
        "",
        "📍 SUPPORT / RESISTANCE",
        "Səviyyələr son bağlanmış şamların lokal minimum və maksimumlarından hesablanıb.",
        "",
        f"🎯 TİCARƏT QƏRARI: {plan['decision']}",
        plan["reason"],
    ])

    if plan["decision"] in ("BUY", "SELL"):
        lines.extend([
            f"Entry: {fmt(plan['entry'])}",
            f"Stop Loss: {fmt(plan['stop'])}",
            f"TP1: {fmt(plan['tp1'])}",
            f"TP2: {fmt(plan['tp2'])}",
            f"TP3: {fmt(plan['tp3'])}",
        ])
    else:
        lines.append("Təsdiqlənmiş setup yoxdur. Entry/SL/TP verilmir.")

    lines.extend([
        "",
        "⚠️ RİSKLƏR",
        "İndikatorlar zəmanətli proqnoz deyil. Xəbər vaxtı volatillik və spred arta bilər. Stop Loss və risk idarəetməsi vacibdir.",
    ])

    return "\n".join(lines)


# ---------------- TELEGRAM ----------------

def send_text(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    chunks = []
    current = ""

    for line in message.splitlines():
        candidate = current + ("\n" if current else "") + line

        if len(candidate) > TELEGRAM_LIMIT:
            if current:
                chunks.append(current)
            current = line[:TELEGRAM_LIMIT]
        else:
            current = candidate

    if current:
        chunks.append(current)

    for chunk in chunks:
        response = http_request(
            "POST",
            url,
            json={
                "chat_id": CHAT_ID,
                "text": chunk,
                "disable_web_page_preview": True,
            },
        )

        result = response.json()

        if not result.get("ok"):
            raise RuntimeError(f"Telegram: {result}")

        time.sleep(0.5)


def send_photo(photo, caption):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendPhoto"

    response = requests.post(
        url,
        data={
            "chat_id": CHAT_ID,
            "caption": caption[:1000],
        },
        files={
            "photo": ("xauusd_table.png", photo, "image/png")
        },
        timeout=45,
    )

    response.raise_for_status()
    result = response.json()

    if not result.get("ok"):
        raise RuntimeError(f"Telegram şəkil xətası: {result}")


# ---------------- MAIN ----------------

def main():
    check_secrets()

    print("XAUUSD bot başladı.")

    datasets = {}

    # API sorğularını minimumda saxla.
    request_plan = [
        ("M5", 250, 1),
        ("M15", 250, 1),
        ("M30", 250, 1),
        ("D1", 500, 3),
    ]

    for name, limit, pages in request_plan:
        code, minutes = TF_CODES[name]

        try:
            datasets[name] = get_candles(
                code, minutes, limit, pages
            )
            print(f"{name}: {len(datasets[name])} şam")
        except Exception as error:
            print(f"{name} xətası: {error}")
            datasets[name] = []

    try:
        hourly = get_candles("5", 60, 500, 2)
        datasets["H1"] = hourly
        datasets["H4"] = make_h4(hourly)

        print(
            f"H1: {len(hourly)}; "
            f"H4: {len(datasets['H4'])}"
        )
    except Exception as error:
        print(f"H1/H4 xətası: {error}")
        datasets["H1"] = []
        datasets["H4"] = []

    datasets["W1"] = make_w1(datasets.get("D1", []))

    analyses = {
        name: calculate(datasets.get(name, []))
        for name in ORDER
    }

    if not any(analyses.values()):
        raise RuntimeError("Analiz üçün kifayət qədər məlumat yoxdur.")

    plan = determine_plan(analyses)

    print("Texniki analiz tamamlandı.")
    print("Qərar:", plan["decision"])

    # 1. Cədvəl şəkli
    photo = create_table_image(analyses)

    timestamp = datetime.now(timezone.utc).strftime(
        "%Y-%m-%d %H:%M UTC"
    )

    send_photo(
        photo,
        f"XAUUSD — Çoxzamanlı texniki analiz\n{timestamp}\n"
        "M5 | M15 | M30 | H1 | H4 | D1 | W1",
    )

    # 2. İndikator məlumatları
    ai_data = build_ai_input(analyses)

    # 3. AI analizi
    try:
        analysis = get_gemini_analysis(ai_data, plan)
        source = "Gemini AI"
    except Exception as error:
        print("Gemini fallback:", error)
        analysis = local_analysis(analyses, plan)
        source = "Texniki qaydalar"

    # 4. Qiymət və indikator cədvəli mətn əlavəsi
    indicator_lines = [
        "📈 İNDİKATORLAR",
        "TF | RSI | EMA50 | EMA200 | MACD",
    ]

    for name in ORDER:
        x = analyses.get(name)

        if not x:
            indicator_lines.append(f"{name} | Məlumat yoxdur")
            continue

        indicator_lines.append(
            f"{name} | {fmt(x['rsi'],1)} | "
            f"{fmt(x['ema50'])} | {fmt(x['ema200'])} | "
            f"{x['momentum']}"
        )

    message = (
        "\n".join(indicator_lines)
        + "\n\n"
        + "🤖 GEMINI AI — İZAHLİ ANALİZ\n"
        + "━━━━━━━━━━━━━━━━━━━━\n"
        + analysis
        + f"\n\nMənbə: iTick + {source}"
        + "\nŞamlar: yalnız bağlanmış şamlar."
    )

    send_text(message)

    print("Telegram göndərişi uğurludur.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print("BOT ERROR:", error)

        if BOT_TOKEN and CHAT_ID:
            try:
                send_text(
                    "⚠️ XAUUSD BOT XƏTASI\n"
                    + str(error)[:1000]
                    + "\nGitHub Actions loglarını yoxlayın."
                )
            except Exception as telegram_error:
                print("Telegram xəta bildirişi:", telegram_error)

        raise
