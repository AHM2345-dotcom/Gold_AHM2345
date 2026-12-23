import os
import time
import html
import requests
from datetime import datetime, timezone

# ============================================================
# XAUUSD TELEGRAM AI BOT
# iTick rate-limit qorunması; H4/Həftəlik şamlar digər TF-lərdən qurulur.
# GitHub Secrets:
# ITICK_TOKEN, TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, GEMINI_API_KEY
# ============================================================

ITICK_TOKEN = os.getenv("ITICK_TOKEN", "").strip()
BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "").strip()
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()

ITICK_URL = "https://api-free.itick.org/forex/kline"
GEMINI_MODEL = "gemini-3.7-flash"
GEMINI_URL = (
    f"https://generativelanguage.googleapis.com/v1beta/"
    f"models/{GEMINI_MODEL}:generateContent"
)

TIMEFRAME_ORDER = ["M5", "M15", "M30", "H1", "H4", "D1", "W1"]
# W1 iTick-dən ayrıca soruşulmur: D1 şamlarından hesablanır.
# Bu, API sorğularının sayını azaldır və 429 riskini aşağı salır.
TIMEFRAMES = {
    "M5":  ("2", 5),
    "M15": ("3", 15),
    "M30": ("4", 30),
    "H1":  ("5", 60),
    "D1":  ("8", 1440),
}
REQUEST_TIMEOUT = 30
MAX_API_ATTEMPTS = 3
ITICK_MIN_INTERVAL = 16
TELEGRAM_LIMIT = 3900
_last_itick_request = 0.0


def check_secrets():
    missing = []
    for name, value in (
        ("ITICK_TOKEN", ITICK_TOKEN),
        ("TELEGRAM_BOT_TOKEN", BOT_TOKEN),
        ("TELEGRAM_CHAT_ID", CHAT_ID),
        ("GEMINI_API_KEY", GEMINI_API_KEY),
    ):
        if not value:
            missing.append(name)
    if missing:
        raise RuntimeError("GitHub Secrets çatışmır: " + ", ".join(missing))


def request_with_retry(method, url, *, itick=False, **kwargs):
    """
    Ümumi HTTP retry mexanizmi.
    iTick sorğuları arasında ən azı 15 saniyə saxlanılır.
    429 zamanı Retry-After varsa ona əməl edilir.
    """
    global _last_itick_request
    last_response = None

    for attempt in range(MAX_API_ATTEMPTS):
        if itick:
            elapsed = time.monotonic() - _last_itick_request
            wait_for_spacing = ITICK_MIN_INTERVAL - elapsed
            if wait_for_spacing > 0:
                print(
                    f"iTick sorğuları arasında "
                    f"{wait_for_spacing:.1f} saniyə gözlənilir."
                )
                time.sleep(wait_for_spacing)

        try:
            response = requests.request(
                method, url, timeout=REQUEST_TIMEOUT, **kwargs
            )
        except requests.RequestException:
            if attempt >= MAX_API_ATTEMPTS - 1:
                raise
            delay = 10 * (attempt + 1)
            print(f"Şəbəkə xətası. {delay} saniyə sonra yenidən yoxlanılır.")
            time.sleep(delay)
            continue

        if itick:
            _last_itick_request = time.monotonic()

        last_response = response

        if response.status_code not in (429, 500, 502, 503, 504):
            response.raise_for_status()
            return response

        if attempt < MAX_API_ATTEMPTS - 1:
            retry_after = response.headers.get("Retry-After")
            try:
                if retry_after:
                    wait_seconds = float(retry_after)
                elif response.status_code == 429:
                    wait_seconds = 60 * (attempt + 1)
                else:
                    wait_seconds = 15 * (attempt + 1)
            except (TypeError, ValueError):
                wait_seconds = 60 * (attempt + 1)

            wait_seconds = max(5, min(wait_seconds, 180))
            print(
                f"HTTP {response.status_code}; "
                f"{wait_seconds:.0f} saniyə gözlənilir."
            )
            time.sleep(wait_seconds)

    if last_response is not None:
        last_response.raise_for_status()
    raise RuntimeError("API sorğusu uğursuz oldu.")


def fetch_page(k_type, limit=500, end_time=None):
    headers = {
        "accept": "application/json",
        "token": ITICK_TOKEN,
    }
    params = {
        "region": "GB",
        "code": "XAUUSD",
        "kType": str(k_type),
        "limit": str(limit),
    }
    if end_time is not None:
        params["et"] = str(end_time)

    response = request_with_retry(
        "GET", ITICK_URL, itick=True, headers=headers, params=params
    )
    result = response.json()

    if result.get("code") != 0:
        raise RuntimeError(
            f"iTick API xətası: {result.get('msg', result)}"
        )

    data = result.get("data") or []
    return data


def normalize_candle(item):
    return {
        "t": int(item["t"]),
        "o": float(item["o"]),
        "h": float(item["h"]),
        "l": float(item["l"]),
        "c": float(item["c"]),
        "v": float(item.get("v", 0) or 0),
    }


def get_candles(k_type, duration_minutes, limit=250, pages=1):
    raw = []
    end_time = None

    for page in range(pages):
        batch = fetch_page(k_type, limit=min(limit, 500), end_time=end_time)
        if not batch:
            break

        raw.extend(batch)
        oldest = min(int(item["t"]) for item in batch)

        if len(batch) < min(limit, 500):
            break

        end_time = oldest - 1

    unique = {}
    for item in raw:
        try:
            candle = normalize_candle(item)
            unique[candle["t"]] = candle
        except (KeyError, TypeError, ValueError):
            continue

    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    duration_ms = duration_minutes * 60 * 1000

    # Yalnız bağlanmış şamlar: açılış vaxtı + interval <= indiki vaxt.
    closed = [
        candle for candle in unique.values()
        if candle["t"] + duration_ms <= now_ms
    ]
    return sorted(closed, key=lambda candle: candle["t"])


def make_h4(hourly):
    groups = {}
    hour_ms = 60 * 60 * 1000
    four_hours_ms = 4 * hour_ms

    for candle in hourly:
        bucket = (candle["t"] // four_hours_ms) * four_hours_ms
        groups.setdefault(bucket, []).append(candle)

    result = []
    for bucket, group in sorted(groups.items()):
        group.sort(key=lambda item: item["t"])
        expected = [bucket + i * hour_ms for i in range(4)]

        if len(group) != 4:
            continue
        if [item["t"] for item in group] != expected:
            continue

        result.append({
            "t": bucket,
            "o": group[0]["o"],
            "h": max(item["h"] for item in group),
            "l": min(item["l"] for item in group),
            "c": group[-1]["c"],
            "v": sum(item["v"] for item in group),
        })

    return result



def make_w1(daily):
    """
    Həftəlik şamları bağlanmış D1 şamlarından qurur.
    Həftə UTC bazasında bazar ertəsi başlayır.
    Cari, hələ bağlanmamış həftə nəticəyə daxil edilmir.
    """
    groups = {}
    day_ms = 24 * 60 * 60 * 1000
    week_ms = 7 * day_ms
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)

    for candle in daily:
        dt = datetime.fromtimestamp(candle["t"] / 1000, timezone.utc)
        monday = dt.replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        monday_ms = int(monday.timestamp() * 1000) - dt.weekday() * day_ms
        groups.setdefault(monday_ms, []).append(candle)

    result = []
    for week_start, group in sorted(groups.items()):
        if week_start + week_ms > now_ms:
            continue

        group.sort(key=lambda item: item["t"])
        if len(group) < 4:
            continue

        result.append({
            "t": week_start,
            "o": group[0]["o"],
            "h": max(item["h"] for item in group),
            "l": min(item["l"] for item in group),
            "c": group[-1]["c"],
            "v": sum(item["v"] for item in group),
        })

    return result


def ema(values, period):
    if len(values) < period:
        return None

    result = sum(values[:period]) / period
    multiplier = 2 / (period + 1)

    for value in values[period:]:
        result = (value - result) * multiplier + result

    return result


def ema_series(values, period):
    if len(values) < period:
        return None

    result = [None] * (period - 1)
    current = sum(values[:period]) / period
    result.append(current)
    multiplier = 2 / (period + 1)

    for value in values[period:]:
        current = (value - current) * multiplier + current
        result.append(current)

    return result


def rsi(values, period=14):
    if len(values) <= period:
        return None

    changes = [
        values[i] - values[i - 1]
        for i in range(1, len(values))
    ]
    gains = [max(change, 0) for change in changes]
    losses = [max(-change, 0) for change in changes]

    average_gain = sum(gains[:period]) / period
    average_loss = sum(losses[:period]) / period

    for index in range(period, len(changes)):
        average_gain = (
            average_gain * (period - 1) + gains[index]
        ) / period
        average_loss = (
            average_loss * (period - 1) + losses[index]
        ) / period

    if average_loss == 0:
        return 100.0 if average_gain > 0 else 50.0

    relative_strength = average_gain / average_loss
    return 100 - (100 / (1 + relative_strength))


def macd(values):
    fast = ema_series(values, 12)
    slow = ema_series(values, 26)

    if fast is None or slow is None:
        return None, None, None

    macd_line = []
    for fast_value, slow_value in zip(fast, slow):
        if fast_value is None or slow_value is None:
            macd_line.append(None)
        else:
            macd_line.append(fast_value - slow_value)

    valid = [value for value in macd_line if value is not None]
    signal_values = ema_series(valid, 9)
    if signal_values is None:
        return None, None, None

    macd_value = valid[-1]
    signal_value = signal_values[-1]
    return macd_value, signal_value, macd_value - signal_value


def calculate(candles):
    if len(candles) < 35:
        return None

    closes = [item["c"] for item in candles]
    price = closes[-1]
    ema50 = ema(closes, 50)
    ema200 = ema(closes, 200)
    rsi_value = rsi(closes, 14)
    macd_value, signal_value, histogram = macd(closes)

    if ema50 is None:
        trend = "Məlumat azdır"
    elif ema200 is not None and price > ema50 > ema200:
        trend = "BULLISH"
    elif ema200 is not None and price < ema50 < ema200:
        trend = "BEARISH"
    elif price > ema50:
        trend = "BULLISH"
    elif price < ema50:
        trend = "BEARISH"
    else:
        trend = "NEUTRAL"

    recent = candles[-50:]
    support = min(item["l"] for item in recent)
    resistance = max(item["h"] for item in recent)

    if macd_value is None:
        macd_signal = "Məlumat azdır"
    elif macd_value > signal_value:
        macd_signal = "ALICILAR"
    elif macd_value < signal_value:
        macd_signal = "SATICILAR"
    else:
        macd_signal = "NEYTRAL"

    return {
        "price": price,
        "ema50": ema50,
        "ema200": ema200,
        "rsi": rsi_value,
        "macd": macd_value,
        "macd_signal": signal_value,
        "macd_hist": histogram,
        "macd_status": macd_signal,
        "trend": trend,
        "support": support,
        "resistance": resistance,
        "count": len(candles),
        "candle_time": candles[-1]["t"],
    }


def fmt(value, digits=2):
    if value is None:
        return "—"
    return f"{value:.{digits}f}"


def build_telegram_table(analyses):
    lines = [
        "🟡 <b>XAUUSD — ÇOXZAMANLI TEXNİKİ ANALİZ</b>",
        f"🕒 {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')}",
        "",
        "<pre>",
        "TF   TREND     PRICE      EMA50      EMA200     RSI   MACD",
        "------------------------------------------------------------",
    ]

    for name in TIMEFRAME_ORDER:
        item = analyses.get(name)
        if not item:
            lines.append(f"{name:<4} DATA INSUFFICIENT")
            continue

        rsi_text = fmt(item["rsi"], 1)
        lines.append(
            f"{name:<4} {item['trend']:<9} "
            f"{fmt(item['price']):>9} "
            f"{fmt(item['ema50']):>10} "
            f"{fmt(item['ema200']):>10} "
            f"{rsi_text:>5} {item['macd_status']}"
        )

    lines.extend(["</pre>", "", "📍 <b>SUPPORT / RESISTANCE</b>"])
    for name in TIMEFRAME_ORDER:
        item = analyses.get(name)
        if item:
            lines.append(
                f"{name}: Support <b>{fmt(item['support'])}</b> | "
                f"Resistance <b>{fmt(item['resistance'])}</b>"
            )

    lines.append(
        "\n<i>Qeyd: S/R son 50 bağlanmış şamın lokal "
        "minimum/maksimumudur; zəmanətli səviyyə deyil.</i>"
    )
    return "\n".join(lines)


def build_ai_input(analyses):
    rows = []
    for name in TIMEFRAME_ORDER:
        item = analyses.get(name)
        if not item:
            rows.append(f"{name}: məlumat kifayət deyil.")
            continue

        rows.append(
            f"{name}: trend={item['trend']}, price={fmt(item['price'], 3)}, "
            f"EMA50={fmt(item['ema50'], 3)}, "
            f"EMA200={fmt(item['ema200'], 3)}, "
            f"RSI14={fmt(item['rsi'], 1)}, "
            f"MACD={fmt(item['macd'], 4)}, "
            f"MACD signal={fmt(item['macd_signal'], 4)}, "
            f"MACD status={item['macd_status']}, "
            f"support={fmt(item['support'], 3)}, "
            f"resistance={fmt(item['resistance'], 3)}, "
            f"closed candles={item['count']}"
        )

    return "\n".join(rows)


def get_gemini_analysis(data):
    prompt = f"""
Sən XAUUSD bazarını təhlil edən ehtiyatlı texniki analistsən.
Cavabı yalnız Azərbaycan dilində yaz. Aşağıdakı məlumatlar
bağlanmış şamlardan və hesablanmış indikatorlardan götürülüb.

TIMEFRAME MƏLUMATLARI:
{data}

TƏLƏBLƏR:
1. Zaman intervallarını bu ardıcıllıqla təhlil et: M5, M15, M30, H1, H4, D1, W1.
2. Ümumi istiqaməti müəyyən etmək üçün ilk növbədə H4, D1 və W1-i,
   giriş vaxtlaması üçün M5/M15-i, təsdiq üçün M30/H1-i nəzərə al.
3. EMA50/EMA200, RSI və MACD siqnallarının mənasını izah et.
4. Zaman intervalları ziddiyyətlidirsə, bunu açıq bildir və riskin
   artdığını qeyd et.
5. Support və Resistance səviyyələrini şərh et. Bunlar zəmanətli
   səviyyələr deyil.
6. Sonda yalnız bir qərar ver: BUY, SELL və ya WAIT.
7. Entry, Stop Loss, TP1, TP2, TP3 yalnız məlumatlar bunu
   əsaslandırırsa göstər. Əks halda qiymət uydurma və WAIT yaz.
8. Gələcək qiyməti dəqiq bildiyini iddia etmə. Ehtimallara əsaslanan
   texniki ssenari təqdim et.
9. Məlumat çatışmırsa, bunu bildir.

CAVAB STRUKTURU:
📊 ÜMUMİ BAZAR İSTİQAMƏTİ
⏱ TIMEFRAME ANALİZİ
🟢 ALICILAR / 🔴 SATICILAR
📍 SUPPORT / RESISTANCE
🎯 TİCARƏT QƏRARI: BUY / SELL / WAIT
Giriş, Stop Loss və Take Profit (yalnız əsaslandırıla bilirsə)
⚠️ RİSKLƏR
""".strip()

    response = request_with_retry(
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
                "maxOutputTokens": 1600,
            },
        },
    )

    result = response.json()
    candidates = result.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini cavabı yoxdur: {result}")

    parts = (
        candidates[0].get("content", {}).get("parts", [])
    )
    text_parts = [
        part.get("text", "")
        for part in parts
        if part.get("text")
    ]
    if not text_parts:
        raise RuntimeError("Gemini cavabında mətn yoxdur.")

    return "\n".join(text_parts).strip()


def send_telegram(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

    # Telegram mesaj limitinə görə mətn hissələrə bölünür.
    remaining = message.strip()
    chunks = []

    while len(remaining) > TELEGRAM_LIMIT:
        split_at = remaining.rfind("\n", 0, TELEGRAM_LIMIT)
        if split_at < TELEGRAM_LIMIT // 2:
            split_at = TELEGRAM_LIMIT
        chunks.append(remaining[:split_at].strip())
        remaining = remaining[split_at:].strip()

    if remaining:
        chunks.append(remaining)

    for chunk in chunks:
        response = request_with_retry(
            "POST",
            url,
            json={
                "chat_id": CHAT_ID,
                "text": chunk,
                "parse_mode": "HTML",
                "disable_web_page_preview": True,
            },
        )
        result = response.json()
        if not result.get("ok"):
            raise RuntimeError(f"Telegram xətası: {result}")
        time.sleep(0.3)


def main():
    check_secrets()
    print("XAUUSD çoxzamanlı analiz başlayır...")

    datasets = {}

    # M5, M15, M30 və D1 ayrıca alınır.
    # W1 D1-dən qurulur; H4 isə H1-dən qurulur.
    request_plan = (
        ("M5", 250, 1),
        ("M15", 250, 1),
        ("M30", 250, 1),
        # 3 səhifə D1: W1 EMA200 hesablamaq üçün kifayət qədər tarix.
        ("D1", 500, 3),
    )

    for name, limit, pages in request_plan:
        k_type, duration = TIMEFRAMES[name]
        try:
            datasets[name] = get_candles(
                k_type, duration, limit=limit, pages=pages
            )
            print(f"{name}: {len(datasets[name])} bağlanmış şam")
        except Exception as error:
            print(f"{name} məlumatı alınmadı: {error}")
            datasets[name] = []

    # H1 üçün iki səhifə; H4 sonradan H1 şamlarından yaradılır.
    try:
        hourly = get_candles("5", 60, limit=500, pages=2)
        datasets["H1"] = hourly
        datasets["H4"] = make_h4(hourly)
        print(
            f"H1: {len(datasets['H1'])}, "
            f"H4: {len(datasets['H4'])} bağlanmış şam"
        )
    except Exception as error:
        print(f"H1/H4 məlumatı alınmadı: {error}")
        datasets["H1"] = []
        datasets["H4"] = []

    # W1 ayrıca API çağırışı etmədən D1-dən hesablanır.
    datasets["W1"] = make_w1(datasets.get("D1", []))
    print(f"W1: {len(datasets['W1'])} tamamlanmış həftəlik şam")

    analyses = {
        name: calculate(datasets.get(name, []))
        for name in TIMEFRAME_ORDER
    }

    if not any(analyses.values()):
        raise RuntimeError("Heç bir timeframe üzrə kifayət qədər məlumat yoxdur.")

    table = build_telegram_table(analyses)
    ai_data = build_ai_input(analyses)

    try:
        ai_text = get_gemini_analysis(ai_data)
    except Exception as error:
        print(f"Gemini xətası: {error}")
        ai_text = (
            "AI analizi hazırda mümkün olmadı.\n"
            f"Səbəb: {str(error)[:400]}\n"
            "Yuxarıdakı texniki cədvəl iTick məlumatlarından hesablanıb."
        )

    ai_text = html.escape(ai_text)
    message = (
        table
        + "\n\n🤖 <b>GEMINI AI — İZAHLİ ANALİZ</b>\n"
        + "━━━━━━━━━━━━━━━━━━━━\n"
        + ai_text
        + "\n\nMənbə: iTick + Gemini AI"
    )

    send_telegram(message)
    print("Telegram hesabına analiz uğurla göndərildi.")


if __name__ == "__main__":
    try:
        main()
    except Exception as error:
        print(f"BOT ERROR: {error}")
        if BOT_TOKEN and CHAT_ID:
            try:
                send_telegram(
                    "⚠️ <b>XAUUSD bot xətası</b>\n"
                    + html.escape(str(error)[:700])
                    + "\nGitHub Actions loglarını yoxlayın."
                )
            except Exception as telegram_error:
                print(f"Telegram xəta bildirişi göndərilmədi: {telegram_error}")
        raise
