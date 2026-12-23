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


def atr(candles, period=14):
    if len(candles) <= period:
        return None
    true_ranges = []
    for index in range(1, len(candles)):
        current = candles[index]
        previous_close = candles[index - 1]["c"]
        true_ranges.append(max(
            current["h"] - current["l"],
            abs(current["h"] - previous_close),
            abs(current["l"] - previous_close),
        ))
    if len(true_ranges) < period:
        return None
    value = sum(true_ranges[:period]) / period
    for current_range in true_ranges[period:]:
        value = ((value * (period - 1)) + current_range) / period
    return value


def calculate(candles):
    if len(candles) < 35:
        return None

    closes = [item["c"] for item in candles]
    price = closes[-1]
    ema50 = ema(closes, 50)
    ema200 = ema(closes, 200)
    rsi_value = rsi(closes, 14)
    macd_value, signal_value, histogram = macd(closes)
    atr_value = atr(candles, 14)

    if ema50 is None:
        trend = "MƏLUMAT AZDIR"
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

    # Yalnız cari qiymətə nisbətən yaxın diapazondakı şamları götür;
    # köhnə və ya anomal kənar qiymətlər S/R səviyyəsini şişirtməsin.
    recent = candles[-50:]
    lower_bound = price * 0.92
    upper_bound = price * 1.08
    relevant = [
        item for item in recent
        if item["h"] <= upper_bound and item["l"] >= lower_bound
    ]
    if len(relevant) < 5:
        relevant = recent[-20:]
    support = min(item["l"] for item in relevant)
    resistance = max(item["h"] for item in relevant)

    if macd_value is None:
        macd_signal = "MƏLUMAT AZDIR"
    elif histogram > 0:
        macd_signal = "ALICILAR"
    elif histogram < 0:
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
        "atr": atr_value,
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
        "<b>TIMEFRAME GÖSTƏRİCİLƏRİ</b>",
        "<i>Hər interval ayrıca göstərilir ki, telefonda rahat oxunsun.</i>",
        "",
    ]

    for name in TIMEFRAME_ORDER:
        item = analyses.get(name)
        if not item:
            lines.append(f"⚪ <b>{name}</b> — Məlumat kifayət deyil")
            lines.append("")
            continue

        lines.append(f"<b>{name} | {item['trend']}</b>")
        lines.append(f"Qiymət: <b>{fmt(item['price'])}</b>")
        lines.append(
            f"EMA50: {fmt(item['ema50'])} | EMA200: {fmt(item['ema200'])}"
        )
        lines.append(
            f"RSI: {fmt(item['rsi'], 1)} | MACD: {item['macd_status']}"
        )
        lines.append(
            f"S/R: {fmt(item['support'])} / {fmt(item['resistance'])}"
        )
        lines.append("")

    lines.extend([
        "<i>EMA — eksponensial hərəkətli orta.</i>",
        "<i>RSI — nisbi güc indeksi; MACD — trend/momentum göstəricisi.</i>",
        "<i>S/R son bağlanmış şamların lokal səviyyələridir, zəmanət deyil.</i>",
    ])
    return "\n".join(lines)


def build_ai_input(analyses):
    rows = []
    for name in TIMEFRAME_ORDER:
        item = analyses.get(name)
        if not item:
            rows.append(f"{name}: məlumat kifayət deyil.")
            continue
        rows.append(
            f"{name}: trend={item['trend']}; qiymət={fmt(item['price'], 3)}; "
            f"EMA50={fmt(item['ema50'], 3)}; EMA200={fmt(item['ema200'], 3)}; "
            f"RSI14={fmt(item['rsi'], 1)}; MACD histogram={fmt(item['macd_hist'], 4)}; "
            f"MACD={item['macd_status']}; support={fmt(item['support'], 3)}; "
            f"resistance={fmt(item['resistance'], 3)}; ATR14={fmt(item['atr'], 3)}; "
            f"bağlanmış şam sayı={item['count']}"
        )
    return "\n".join(rows)


def determine_trade_plan(analyses):
    """Yalnız güclü çoxzamanlı uyğunluqda siqnal verir; əks halda WAIT."""
    required = [analyses.get(name) for name in ("W1", "D1", "H4", "H1", "M30", "M15")]
    if any(item is None for item in required):
        return {"decision": "WAIT", "reason": "Əsas timeframe məlumatları tam deyil."}

    w1, d1, h4, h1, m30, m15 = required
    bullish_core = all(x["trend"] == "BULLISH" for x in (w1, d1, h4))
    bearish_core = all(x["trend"] == "BEARISH" for x in (w1, d1, h4))
    bullish_confirm = all(x["trend"] == "BULLISH" for x in (h1, m30))
    bearish_confirm = all(x["trend"] == "BEARISH" for x in (h1, m30))

    buy_momentum = (
        m15["rsi"] is not None and 50 <= m15["rsi"] <= 68
        and m15["macd_hist"] is not None and m15["macd_hist"] > 0
    )
    sell_momentum = (
        m15["rsi"] is not None and 32 <= m15["rsi"] <= 50
        and m15["macd_hist"] is not None and m15["macd_hist"] < 0
    )

    if bullish_core and bullish_confirm and m15["trend"] == "BULLISH" and buy_momentum:
        decision = "BUY"
        direction = 1
        reason = "W1, D1, H4, H1 və M30 yüksəlişi təsdiqləyir; M15 momentum da müsbətdir."
    elif bearish_core and bearish_confirm and m15["trend"] == "BEARISH" and sell_momentum:
        decision = "SELL"
        direction = -1
        reason = "W1, D1, H4, H1 və M30 enişi təsdiqləyir; M15 momentum da mənfidir."
    else:
        return {
            "decision": "WAIT",
            "reason": "Yüksək və aşağı timeframe-lər tam uyğun deyil və ya momentum təsdiqi yoxdur.",
        }

    entry = m15["price"]
    volatility = m15.get("atr")
    if volatility is None or volatility <= 0:
        return {"decision": "WAIT", "reason": "M15 ATR məlumatı yoxdur; risk səviyyələri hesablana bilmir."}

    risk = 1.5 * volatility
    stop = entry - direction * risk
    return {
        "decision": decision,
        "reason": reason,
        "entry": entry,
        "stop": stop,
        "tp1": entry + direction * risk,
        "tp2": entry + direction * risk * 2,
        "tp3": entry + direction * risk * 3,
        "risk_distance": risk,
        "atr": volatility,
    }


def build_local_analysis(analyses, plan):
    """Gemini cavabı boş/qısa olarsa, faktiki indikatorlardan tam hesabat."""
    lines = [
        "📊 ÜMUMİ BAZAR İSTİQAMƏTİ",
        "Yüksək timeframe-lər (W1, D1, H4) və təsdiq intervalları birlikdə qiymətləndirilib.",
    ]
    for name in ("W1", "D1", "H4", "H1", "M30", "M15", "M5"):
        item = analyses.get(name)
        if not item:
            lines.append(f"{name}: kifayət qədər məlumat yoxdur.")
            continue
        rsi_text = fmt(item["rsi"], 1)
        macd_text = item["macd_status"].lower()
        lines.append(
            f"{name}: {item['trend']}; RSI {rsi_text}; MACD üzrə {macd_text}."
        )

    lines.extend([
        "",
        "📍 DƏSTƏK VƏ MÜQAVİMƏT",
        "Səviyyələr son bağlanmış şamların lokal minimum/maksimumundan hesablanıb. "
        "Qiymət bu zonalara yaxınlaşdıqda şam bağlanışı ilə təsdiq gözlənilməlidir.",
        "",
        f"🎯 TİCARƏT QƏRARI: {plan['decision']}",
        plan.get("reason", ""),
    ])
    if plan["decision"] in ("BUY", "SELL"):
        lines.extend([
            "Qiymətlər son bağlanmış M15 şamına əsaslanan istinad səviyyələridir:",
            f"Entry: {fmt(plan['entry'], 2)}",
            f"Stop Loss: {fmt(plan['stop'], 2)}",
            f"TP1: {fmt(plan['tp1'], 2)} | TP2: {fmt(plan['tp2'], 2)} | TP3: {fmt(plan['tp3'], 2)}",
            "Səviyyələr ATR14 əsasında hesablanıb; əməliyyatdan əvvəl cari qiymət və spred yoxlanmalıdır.",
        ])
    else:
        lines.append("Entry / SL / TP verilmədi: təsdiqlənmiş setup yoxdur.")

    lines.extend([
        "",
        "⚠️ RİSKLƏR",
        "İndikatorlar ehtimal göstərir, gələcək qiyməti zəmanətlə proqnozlaşdırmır. "
        "Xəbər saatlarında volatillik və spred arta bilər. Risk idarəetməsi olmadan əməliyyat açmayın.",
    ])
    return "\n".join(lines)


def get_gemini_analysis(data, plan):
    plan_text = (
        f"QƏTİ QAYDA ƏSASLI QƏRAR: {plan['decision']}. "
        f"Səbəb: {plan.get('reason', '')}"
    )
    if plan["decision"] in ("BUY", "SELL"):
        plan_text += (
            f" Entry={fmt(plan['entry'], 2)}, SL={fmt(plan['stop'], 2)}, "
            f"TP1={fmt(plan['tp1'], 2)}, TP2={fmt(plan['tp2'], 2)}, "
            f"TP3={fmt(plan['tp3'], 2)}. Bu rəqəmləri dəyişmə."
        )
    prompt = f"""
Sən XAUUSD üzrə ehtiyatlı texniki analistsən. Yalnız Azərbaycan dilində cavab ver.
Aşağıdakı göstəricilər bağlanmış şamlardan hesablanıb:

{data}

{plan_text}

CAVAB MÜTLƏQ TAM VƏ PRAKTİK OLSUN (təxminən 350-550 söz).
Bu başlıqları dəqiq ardıcıllıqla istifadə et:
📊 ÜMUMİ BAZAR İSTİQAMƏTİ
⏱ TIMEFRAME ANALİZİ
🟢 ALICILAR / 🔴 SATICILAR
📍 SUPPORT / RESISTANCE
🎯 TİCARƏT QƏRARI: BUY / SELL / WAIT
⚠️ RİSKLƏR

Qaydalar:
- W1, D1, H4 əsas istiqaməti; H1 və M30 təsdiqi; M15 və M5 giriş vaxtlamasını göstərir.
- Hər timeframe üçün trend, RSI və MACD-ni qısa izah et.
- EMA50/EMA200 mövqeyini izah et; EMA200 yoxdursa bunu bildir.
- Timeframe-lər ziddiyyətlidirsə WAIT seç və səbəbini izah et.
- Yekun qərar yuxarıda verilmiş QƏTİ QAYDA ƏSASLI QƏRAR ilə eyni olmalıdır; onu dəyişmə.
- Entry, SL, TP1/TP2/TP3 yalnız yuxarıda verilən hesablanmış səviyyələrdir; onları dəyişmə. WAIT olduqda Entry/SL/TP yazma.
- Qiymət və səviyyə uydurma. Dəqiq gələcək proqnozu vermə.
- Markdown işarələri (#, **), cədvəl və HTML teqləri işlətmə. Telegram üçün sadə mətn və qısa sətirlər yaz.
- Cavabı yarımçıq saxlama; bütün bölmələri tamamla.
""".strip()

    response = request_with_retry(
        "POST",
        GEMINI_URL,
        headers={
            "x-goog-api-key": GEMINI_API_KEY,
            "Content-Type": "application/json",
        },
        json={
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "maxOutputTokens": 2800,
            },
        },
    )

    result = response.json()
    candidates = result.get("candidates") or []
    if not candidates:
        raise RuntimeError(
            "Gemini cavabı yoxdur: " + str(result.get("promptFeedback", result))[:500]
        )

    candidate = candidates[0]
    parts = candidate.get("content", {}).get("parts", [])
    text_parts = [part.get("text", "") for part in parts if part.get("text")]
    answer = "\n".join(text_parts).strip()
    finish_reason = candidate.get("finishReason", "")

    # Çox qısa və ya yarımçıq cavabı etibarlı analiz kimi qəbul etmə.
    required_sections = (
        "ÜMUMİ BAZAR", "TIMEFRAME", "SUPPORT", "TİCARƏT QƏRARI", "RİSK"
    )
    answer_upper = answer.upper()
    missing_sections = [section for section in required_sections if section not in answer_upper]
    if len(answer) < 450 or finish_reason == "MAX_TOKENS" or missing_sections:
        raise RuntimeError(
            f"Gemini cavabı natamamdır (uzunluq={len(answer)}, "
            f"səbəb={finish_reason}, çatışmayan bölmələr={missing_sections})."
        )
    return answer


def send_telegram(message):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    chunks = []
    current = ""

    for line in message.splitlines():
        candidate = (current + "\n" + line).strip() if current else line
        if len(candidate) > TELEGRAM_LIMIT:
            if current:
                chunks.append(current)
            if len(line) > TELEGRAM_LIMIT:
                # Tək uzun sətir olarsa HTML parse rejimini pozmamaq üçün
                # həmin sətri təhlükəsiz mətn kimi parçala.
                safe_line = html.escape(html.unescape(line))
                while len(safe_line) > TELEGRAM_LIMIT:
                    chunks.append(safe_line[:TELEGRAM_LIMIT])
                    safe_line = safe_line[TELEGRAM_LIMIT:]
                current = safe_line
            else:
                current = line
        else:
            current = candidate

    if current:
        chunks.append(current)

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
        time.sleep(0.5)


def main():
    check_secrets()
    print("XAUUSD çoxzamanlı analiz başlayır...")

    datasets = {}
    request_plan = (
        ("M5", 250, 1),
        ("M15", 250, 1),
        ("M30", 250, 1),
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

    try:
        hourly = get_candles("5", 60, limit=500, pages=2)
        datasets["H1"] = hourly
        datasets["H4"] = make_h4(hourly)
        print(f"H1: {len(datasets['H1'])}, H4: {len(datasets['H4'])} bağlanmış şam")
    except Exception as error:
        print(f"H1/H4 məlumatı alınmadı: {error}")
        datasets["H1"] = []
        datasets["H4"] = []

    datasets["W1"] = make_w1(datasets.get("D1", []))
    print(f"W1: {len(datasets['W1'])} tamamlanmış həftəlik şam")

    analyses = {
        name: calculate(datasets.get(name, []))
        for name in TIMEFRAME_ORDER
    }
    if not any(analyses.values()):
        raise RuntimeError("Heç bir timeframe üzrə kifayət qədər məlumat yoxdur.")

    plan = determine_trade_plan(analyses)
    table = build_telegram_table(analyses)
    ai_data = build_ai_input(analyses)

    try:
        ai_text = get_gemini_analysis(ai_data, plan)
        ai_source = "Gemini AI"
    except Exception as error:
        print(f"Gemini cavabı istifadə edilmədi: {error}")
        ai_text = build_local_analysis(analyses, plan)
        ai_source = "Texniki qaydalar (Gemini cavabı natamamdır)"

    # Gemini plain text qaytarır; HTML teqlərinin səhv parse olunmaması üçün escape edilir.
    ai_text = html.escape(ai_text)
    message = (
        table
        + "\n\n🤖 <b>GEMINI AI — İZAHLİ ANALİZ</b>\n"
        + "━━━━━━━━━━━━━━━━━━━━\n"
        + ai_text
        + f"\n\n<i>Mənbə: iTick + {ai_source}</i>"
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
