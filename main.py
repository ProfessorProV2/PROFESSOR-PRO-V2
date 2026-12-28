# PROFESSOR PRO V2
# OKX public-market scanner + Telegram alerts + virtual signal tracking.
# No exchange trading permissions or private API keys are used.

import os
import time
import json
import logging
from pathlib import Path
from typing import Optional

import requests
import numpy as np
import pandas as pd

OKX_BASE = "https://www.okx.com"# PROFESSOR PRO V2
# OKX public-market scanner + Telegram alerts + virtual signal tracking.
# No exchange trading permissions or private API keys are used.

import os
import time
import json
import logging
from pathlib import Path
from typing import Optional

import requests
import numpy as np
import pandas as pd

OKX_BASE = "https://www.okx.com"
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL", "300"))
BATCH_SIZE = int(os.getenv("BATCH_SIZE", "40"))
REQUEST_PAUSE = float(os.getenv("REQUEST_PAUSE", "0.15"))
MONITOR_INTERVAL = int(os.getenv("MONITOR_INTERVAL", "20"))
STATE_FILE = Path(os.getenv("STATE_FILE", "professor_state.json"))

if not BOT_TOKEN:
    raise RuntimeError("Missing BOT_TOKEN environment variable in Railway.")

TG_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "PROFESSOR-PRO-V2/2.0"})
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s | %(levelname)s | %(message)s"
)
log = logging.getLogger("professor-pro")


def http_json(url, params=None, timeout=15):
    response = SESSION.get(url, params=params, timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    if not payload.get("data") and payload.get("code", "0") != "0":
        raise RuntimeError(f"OKX API error: {payload}")
    return payload


def tg_call(method, data=None, timeout=35):
    response = SESSION.post(f"{TG_URL}/{method}", data=data or {}, timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error: {payload}")
    return payload


def send_message(chat_id, message):
    # Telegram message limit is 4096 characters.
    for start in range(0, len(message), 3900):
        tg_call("sendMessage", {"chat_id": chat_id, "text": message[start:start + 3900]})


def load_state():
    default = {"offset": 0, "subscribers": [], "signals": {}, "last_signal": {}}
    try:
        if STATE_FILE.exists():
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            default.update(data)
    except Exception:
        log.exception("Could not load state; starting with a clean state.")
    return default


state = load_state()


def save_state():
    temp = STATE_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(STATE_FILE)


def get_instruments():
    spot_data = http_json(f"{OKX_BASE}/api/v5/public/instruments", {"instType": "SPOT"})
    swap_data = http_json(f"{OKX_BASE}/api/v5/public/instruments", {"instType": "SWAP"})
    spot = [
        x["instId"] for x in spot_data["data"]
        if x.get("quoteCcy") == "USDT" and x.get("state") == "live"
    ]
    swaps = [
        x["instId"] for x in swap_data["data"]
        if x.get("settleCcy") == "USDT" and x.get("state") == "live"
    ]
    return spot, swaps


def get_candles(inst_id, bar="1H", limit=250):
    payload = http_json(
        f"{OKX_BASE}/api/v5/market/candles",
        {"instId": inst_id, "bar": bar, "limit": str(limit)}
    )
    rows = payload.get("data", [])
    if not rows:
        raise ValueError(f"No candles for {inst_id} {bar}")
    # OKX returns newest first. Convert to oldest first.
    cols = ["time", "open", "high", "low", "close", "volume",
            "volCcy", "volCcyQuote", "confirm"]
    df = pd.DataFrame(rows, columns=cols)
    for col in ["time", "open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["confirm"] = df["confirm"].astype(str)
    df = df.dropna(subset=["time", "open", "high", "low", "close", "volume"])
    df = df[df["confirm"] == "1"].copy()
    return df.sort_values("time").reset_index(drop=True)


def add_indicators(df):
    df = df.copy()
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
    delta = df["close"].diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = -delta.clip(upper=0).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))
    df.loc[(loss == 0) & (gain > 0), "rsi"] = 100
    df.loc[(loss == 0) & (gain == 0), "rsi"] = 50
    exp12 = df["close"].ewm(span=12, adjust=False).mean()
    exp26 = df["close"].ewm(span=26, adjust=False).mean()
    df["macd"] = exp12 - exp26
    df["macd_signal"] = df["macd"].ewm(span=9, adjust=False).mean()
    df["vol_avg20"] = df["volume"].rolling(20).mean()
    prev = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev).abs(),
        (df["low"] - prev).abs()
    ], axis=1).max(axis=1)
    df["atr"] = tr.rolling(14).mean()
    return df


def detect_liquidity(df, lookback=20, recent=5):
    events = []
    start = max(lookback, len(df) - recent - 1)
    for i in range(start, len(df) - 1):
        candle = df.iloc[i]
        previous = df.iloc[i-lookback:i]
        ph, pl = float(previous["high"].max()), float(previous["low"].min())
        high, low = float(candle["high"]), float(candle["low"])
        close, op = float(candle["close"]), float(candle["open"])
        body = abs(close - op)
        upper = high - max(close, op)
        lower = min(close, op) - low
        avg_vol = float(previous["volume"].mean())
        strong_vol = float(candle["volume"]) > avg_vol * 1.2 if avg_vol > 0 else False
        event = None
        if high > ph and close < ph and upper > body:
            event = "سحب سيولة من القمم"
        elif low < pl and close > pl and lower > body:
            event = "سحب سيولة من القيعان"
        elif close > ph and strong_vol:
            event = "اختراق صاعد"
        elif close < pl and strong_vol:
            event = "اختراق هابط"
        if event:
            events.append({"الإشارة": event, "الإغلاق": close})
    return events[-1:]


def score_market_safe(inst_id, market_type="SPOT"):
    df4 = add_indicators(get_candles(inst_id, "4H", 250))
    df1 = add_indicators(get_candles(inst_id, "1H", 250))
    if len(df4) < 210 or len(df1) < 60:
        raise ValueError("بيانات الشموع غير كافية")
    a, b = df4.iloc[-1], df1.iloc[-1]
    buy = sell = 0
    reasons = []
    bullish_trend = a["close"] > a["ema50"] and a["ema50"] > df4["close"].ewm(span=200, adjust=False).mean().iloc[-1]
    bearish_trend = a["close"] < a["ema50"] and a["ema50"] < df4["close"].ewm(span=200, adjust=False).mean().iloc[-1]
    if bullish_trend:
        buy += 25
    elif bearish_trend:
        sell += 25
    else:
        reasons.append("اتجاه 4H غير واضح")

    if b["close"] > b["ema50"]:
        buy += 15
    elif b["close"] < b["ema50"]:
        sell += 15

    rsi = float(b["rsi"])
    if 50 <= rsi <= 70:
        buy += 15
    elif 30 <= rsi < 50:
        sell += 15
    elif rsi > 70:
        reasons.append("RSI متشبع شرائياً")
    elif rsi < 30:
        reasons.append("RSI متشبع بيعياً")

    if b["macd"] > b["macd_signal"]:
        buy += 15
    elif b["macd"] < b["macd_signal"]:
        sell += 15

    avg_volume = float(df1["volume"].iloc[-22:-2].mean())
    if b["volume"] > avg_volume:
        if b["close"] > b["open"]:
            buy += 10
        elif b["close"] < b["open"]:
            sell += 10
    else:
        reasons.append("حجم التداول دون المتوسط")

    events = detect_liquidity(df1)
    bullish = bearish = False
    if events:
        name = events[-1]["الإشارة"]
        bullish = name in ("سحب سيولة من القيعان", "اختراق صاعد")
        bearish = name in ("سحب سيولة من القمم", "اختراق هابط")
        if bullish:
            buy += 20
        if bearish:
            sell += 20
    else:
        reasons.append("لا توجد حركة سيولة مؤكدة")

    signal = "انتظار"
    if bullish and bearish:
        reasons.append("تعارض في السيولة")
    elif buy >= 75 and bullish_trend and not bearish and rsi <= 70:
        signal = "شراء"
        reasons = ["اجتاز شروط الشراء"]
    elif sell >= 75 and bearish_trend and not bullish and rsi >= 30 and market_type == "FUTURES":
        signal = "بيع"
        reasons = ["اجتاز شروط البيع"]
    elif sell >= 75 and market_type != "FUTURES":
        reasons.append("البيع متاح في Futures فقط")
    if signal == "انتظار" and not reasons:
        reasons.append("النقاط أو شروط الاتجاه غير كافية")

    atr = float(b["atr"])
    entry = float(b["close"])
    levels = None
    if np.isfinite(atr) and atr > 0:
        direction = 1 if signal == "شراء" else -1
        if signal in ("شراء", "بيع"):
            risk = 1.5 * atr
            levels = {
                "entry": entry,
                "sl": entry - direction * risk,
                "tp1": entry + direction * 1.5 * atr,
                "tp2": entry + direction * 3.0 * atr,
                "tp3": entry + direction * 4.5 * atr
            }

    return {
        "العملة": inst_id,
        "السوق": market_type,
        "الإشارة": signal,
        "نقاط الشراء": int(buy),
        "نقاط البيع": int(sell),
        "RSI": round(rsi, 2),
        "السبب": "، ".join(reasons),
        "المستويات": levels
    }


def format_signal(result):
    levels = result["المستويات"]
    return (
        "🚨 PROFESSOR PRO V2\n\n"
        f"العملة: {result['العملة']}\n"
        f"السوق: {result['السوق']}\n"
        f"الإشارة: {result['الإشارة']}\n"
        f"نقاط الشراء: {result['نقاط الشراء']}/100\n"
        f"نقاط البيع: {result['نقاط البيع']}/100\n"
        f"RSI: {result['RSI']}\n\n"
        f"الدخول المرجعي: {levels['entry']:.8g}\n"
        f"وقف الخسارة: {levels['sl']:.8g}\n"
        f"TP1: {levels['tp1']:.8g}\n"
        f"TP2: {levels['tp2']:.8g}\n"
        f"TP3: {levels['tp3']:.8g}\n\n"
        "تنبيه: هذه إشارة تحليلية وليست ضماناً للربح."
    )


def broadcast(message):
    failed = []
    for chat_id in list(state["subscribers"]):
        try:
            send_message(chat_id, message)
        except Exception:
            log.exception("Telegram send failed for chat %s", chat_id)
            failed.append(chat_id)
    # Keep subscribers; transient errors should not silently unsubscribe them.
    return not failed


def open_signal(result):
    key = f"{result['العملة']}|{result['السوق']}"
    direction = result["الإشارة"]
    previous = state["last_signal"].get(key)
    if previous == direction:
        return
    levels = result.get("المستويات")
    if not levels:
        return
    signal_id = f"{key}|{int(time.time())}"
    state["signals"][signal_id] = {
        "symbol": result["العملة"],
        "market": result["السوق"],
        "direction": direction,
        "entry": levels["entry"],
        "sl": levels["sl"],
        "tp1": levels["tp1"],
        "tp2": levels["tp2"],
        "tp3": levels["tp3"],
        "tp1_hit": False,
        "tp2_hit": False,
        "created": int(time.time()),
        "status": "OPEN"
    }
    state["last_signal"][key] = direction
    save_state()
    broadcast(format_signal(result))
    log.info("Signal opened: %s %s", key, direction)


def signal_outcome(signal):
    status = signal.get("status", "OPEN")
    if status == "TP3":
        return "WIN"
    if status == "PARTIAL_WIN":
        return "PARTIAL WIN"
    if status == "STOP":
        return "LOSS"
    return "OPEN"


def build_report(day_only=False):
    from datetime import datetime, timezone, timedelta
    libya_tz = timezone(timedelta(hours=2))
    now = datetime.now(libya_tz)
    signals = list(state.get("signals", {}).values())
    if day_only:
        today = now.date().isoformat()
        signals = [
            x for x in signals
            if x.get("closed_at") and
            datetime.fromtimestamp(x["closed_at"], libya_tz).date().isoformat() == today
        ]
        heading = f"📊 التقرير اليومي — {today}"
    else:
        heading = "📊 تقرير PROFESSOR PRO V2 — إجمالي النتائج"

    wins = sum(x.get("status") in ("TP3", "PARTIAL_WIN") for x in signals)
    losses = sum(x.get("status") == "STOP" for x in signals)
    opened = sum(x.get("status") == "OPEN" for x in signals)
    closed = wins + losses
    rate = (wins / closed * 100) if closed else 0.0

    lines = [
        heading,
        "━━━━━━━━━━━━━━",
        f"إجمالي الإشارات: {len(signals)}",
        f"🟢 ناجحة كلياً أو جزئياً: {wins}",
        f"🔴 خاسرة: {losses}",
        f"⏳ مفتوحة: {opened if not day_only else 0}",
        f"نسبة النجاح من المغلقة: {rate:.1f}%",
        "━━━━━━━━━━━━━━",
        "آخر النتائج:"
    ]
    completed = [x for x in signals if x.get("status") != "OPEN"]
    completed.sort(key=lambda x: x.get("closed_at", 0), reverse=True)
    for item in completed[:10]:
        result = signal_outcome(item)
        lines.append(
            f"{item.get('symbol','?')} ({item.get('market','?')}) — "
            f"{item.get('direction','?')} — {result}"
        )
    if not completed:
        lines.append("لا توجد صفقات مغلقة في هذه الفترة.")
    return "\n".join(lines)


def send_daily_report_if_due():
    from datetime import datetime, timezone, timedelta
    now = datetime.now(timezone(timedelta(hours=2)))
    today = now.date().isoformat()
    if now.hour == 0 and state.get("last_daily_report") != today:
        broadcast(build_report(day_only=True))
        state["last_daily_report"] = today
        save_state()


def monitor_signals():
    for signal_id, s in list(state["signals"].items()):
        if s["status"] != "OPEN":
            continue
        try:
            df = get_candles(s["symbol"], "1m", 3)
            if df.empty:
                continue
            candle = df.iloc[-1]
            high, low = float(candle["high"]), float(candle["low"])
            long_side = s["direction"] == "شراء"
            stop_hit = low <= s["sl"] if long_side else high >= s["sl"]
            targets = [
                ("tp1", "TP1", 0.50),
                ("tp2", "TP2", 0.30),
                ("tp3", "TP3", 0.20)
            ]
            # Conservative intrabar rule: if stop and a target are both inside
            # the same 1m candle, stop takes priority because tick order is unknown.
            if stop_hit:
                # After TP1 the stop is moved to entry; classify that closure
                # as a partial win rather than a full loss.
                s["status"] = "PARTIAL_WIN" if s.get("tp1_hit") else "STOP"
                s["closed_at"] = int(time.time())
                if s["status"] == "PARTIAL_WIN":
                    message = (
                        f"🟢 إغلاق جزئي رابح\n{s['symbol']} ({s['market']})\n"
                        "تم بلوغ TP1 ثم إغلاق المتبقي عند نقطة الدخول."
                    )
                else:
                    message = (
                        f"🔴 تقرير إغلاق إشارة\n{s['symbol']}\n"
                        f"السوق: {s['market']}\n"
                        "النتيجة: وقف خسارة.\n"
                        f"سعر الوقف: {s['sl']:.8g}"
                    )
                broadcast(message)
                save_state()
                continue

            changed = False
            for field, label, _fraction in targets:
                if field in ("tp1", "tp2") and s.get(field + "_hit"):
                    continue
                hit = high >= s[field] if long_side else low <= s[field]
                if hit:
                    s[field + "_hit"] = True
                    changed = True
                    broadcast(
                        f"🟢 تحديث PROFESSOR PRO\n{s['symbol']} ({s['market']})\n"
                        f"تم الوصول إلى {label}: {s[field]:.8g}"
                    )
                    if field == "tp1":
                        s["sl"] = s["entry"]  # move remaining risk to breakeven
                    if field == "tp3":
                        s["status"] = "TP3"
                        s["closed_at"] = int(time.time())
                        broadcast(f"🏁 اكتملت الأهداف لإشارة {s['symbol']} حتى TP3 — نتيجة رابحة.")
                        break
            if changed:
                save_state()
        except Exception:
            log.exception("Signal monitor failed for %s", signal_id)
        time.sleep(REQUEST_PAUSE)


def analyze_user_symbol(text):
    symbol = text.upper().strip().replace("/", "-").replace(" ", "")
    if symbol.endswith("-USDT-SWAP"):
        base = symbol[:-10]
    elif symbol.endswith("-USDT"):
        base = symbol[:-5]
    elif symbol.endswith("USDT"):
        base = symbol[:-4]
    else:
        base = symbol.replace("-", "")
    if not base or not base.replace("_", "").isalnum():
        return "صيغة الرمز غير صحيحة. أرسل مثلاً BTC أو ETH أو BTC-USDT."
    spot, swaps = get_instruments()
    answers = []
    for inst_id, market in ((base + "-USDT", "SPOT"), (base + "-USDT-SWAP", "FUTURES")):
        if inst_id not in (spot if market == "SPOT" else swaps):
            continue
        try:
            result = score_market_safe(inst_id, market)
            if result["المستويات"]:
                answers.append(format_signal(result))
            else:
                answers.append(
                    f"{inst_id} ({market})\nالإشارة: انتظار\n"
                    f"شراء: {result['نقاط الشراء']}/100 | بيع: {result['نقاط البيع']}/100\n"
                    f"السبب: {result['السبب']}"
                )
        except Exception as exc:
            answers.append(f"تعذر تحليل {inst_id}: {exc}")
    return "\n\n".join(answers) if answers else f"لم أجد {base}-USDT على أسواق OKX المتاحة."


def handle_updates():
    payload = tg_call("getUpdates", {
        "offset": state["offset"],
        "timeout": 20,
        "allowed_updates": json.dumps(["message"])
    }, timeout=30)
    for update in payload.get("result", []):
        state["offset"] = update["update_id"] + 1
        msg = update.get("message", {})
        chat = msg.get("chat", {})
        chat_id = chat.get("id")
        text_in = (msg.get("text") or "").strip()
        if not chat_id or not text_in or chat.get("type") != "private":
            continue

        if text_in.startswith("/start"):
            if chat_id not in state["subscribers"]:
                state["subscribers"].append(chat_id)
            save_state()
            send_message(chat_id,
                "أهلاً بك في PROFESSOR PRO V2 🚀\n"
                "أرسل رمزاً مثل BTC أو ETH لتحليله.\n"
                "/status - حالة البوت\n/scan - فحص دفعة من السوق")
        elif text_in.startswith("/status"):
            open_count = sum(x["status"] == "OPEN" for x in state["signals"].values())
            send_message(chat_id,
                f"البوت يعمل.\nالمشتركون: {len(state['subscribers'])}\n"
                f"الإشارات قيد المتابعة: {open_count}")
                elif text_in.startswith("/report") or text_in in ("تقرير", "التقرير"):
            send_message(chat_id, build_report())
            send_message(chat_id, build_report())
                    elif text_in.startswith("/report") or text_in in ("تقرير", "التقرير"):
            send_message(chat_id, build_report())
        elif text_in.startswith("/scan"):
        
            send_message(chat_id, "بدأ فحص دفعة من الأسواق...")
            run_scan_batch()
            send_message(chat_id, "انتهى فحص الدفعة.")
        else:
            query = text_in.split(maxsplit=1)[-1] if text_in.startswith("/") else text_in
            send_message(chat_id, f"⏳ جاري تحليل {query.upper()}...")
            try:
                send_message(chat_id, analyze_user_symbol(query))
            except Exception as exc:
                log.exception("User analysis failed")
                send_message(chat_id, f"تعذر إكمال التحليل: {exc}")
    save_state()


spot_pairs, swap_pairs = [], []
all_markets = []
scan_index = 0
last_scan = 0


def run_scan_batch():
    global scan_index
    if not all_markets:
        return
    count = min(BATCH_SIZE, len(all_markets))
    batch = [all_markets[(scan_index + i) % len(all_markets)] for i in range(count)]
    scan_index = (scan_index + count) % len(all_markets)
    log.info("Scanning batch: %s markets", len(batch))
    for inst_id, market_type in batch:
        try:
            result = score_market_safe(inst_id, market_type)
            if result["الإشارة"] in ("شراء", "بيع"):
                open_signal(result)
        except Exception as exc:
            log.warning("Scan failed for %s: %s", inst_id, exc)
        time.sleep(REQUEST_PAUSE)


def main():
    global spot_pairs, swap_pairs, all_markets, last_scan
    log.info("Starting PROFESSOR PRO V2")
    spot_pairs, swap_pairs = get_instruments()
    all_markets = (
        [(x, "SPOT") for x in spot_pairs] +
        [(x, "FUTURES") for x in swap_pairs]
    )
    log.info("Loaded %s Spot and %s Futures instruments", len(spot_pairs), len(swap_pairs))

    # One Telegram polling loop only. Scanner and signal monitoring run in this loop.
    last_scan = 0
    while True:
        try:
            if time.time() - last_scan >= SCAN_INTERVAL:
                run_scan_batch()
                last_scan = time.time()
            monitor_signals()
            send_daily_report_if_due()
            handle_updates()
        except requests.RequestException:
            log.exception("Network error; retrying")
            time.sleep(5)
        except Exception:
            log.exception("Main loop error")
            time.sleep(5)


if __name__ == "__main__":
    main()
BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
SCAN_INTERVAL = int(os.getenv("SCAN_INTERVAL", "300"))
BATCH_SIZE = int(os.getenv("BATCH_SIZE", "40"))
REQUEST_PAUSE = float(os.getenv("REQUEST_PAUSE", "0.15"))
MONITOR_INTERVAL = int(os.getenv("MONITOR_INTERVAL", "20"))
STATE_FILE = Path(os.getenv("STATE_FILE", "professor_state.json"))

if not BOT_TOKEN:
    raise RuntimeError("Missing BOT_TOKEN environment variable in Railway.")

TG_URL = f"https://api.telegram.org/bot{BOT_TOKEN}"
SESSION = requests.Session()
SESSION.headers.update({"User-Agent": "PROFESSOR-PRO-V2/2.0"})
logging.basicConfig(
    level=os.getenv("LOG_LEVEL", "INFO"),
    format="%(asctime)s | %(levelname)s | %(message)s"
)
log = logging.getLogger("professor-pro")


def http_json(url, params=None, timeout=15):
    response = SESSION.get(url, params=params, timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    if not payload.get("data") and payload.get("code", "0") != "0":
        raise RuntimeError(f"OKX API error: {payload}")
    return payload


def tg_call(method, data=None, timeout=35):
    response = SESSION.post(f"{TG_URL}/{method}", data=data or {}, timeout=timeout)
    response.raise_for_status()
    payload = response.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error: {payload}")
    return payload


def send_message(chat_id, message):
    # Telegram message limit is 4096 characters.
    for start in range(0, len(message), 3900):
        tg_call("sendMessage", {"chat_id": chat_id, "text": message[start:start + 3900]})


def load_state():
    default = {"offset": 0, "subscribers": [], "signals": {}, "last_signal": {}}
    try:
        if STATE_FILE.exists():
            data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            default.update(data)
    except Exception:
        log.exception("Could not load state; starting with a clean state.")
    return default


state = load_state()


def save_state():
    temp = STATE_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(STATE_FILE)


def get_instruments():
    spot_data = http_json(f"{OKX_BASE}/api/v5/public/instruments", {"instType": "SPOT"})
    swap_data = http_json(f"{OKX_BASE}/api/v5/public/instruments", {"instType": "SWAP"})
    spot = [
        x["instId"] for x in spot_data["data"]
        if x.get("quoteCcy") == "USDT" and x.get("state") == "live"
    ]
    swaps = [
        x["instId"] for x in swap_data["data"]
        if x.get("settleCcy") == "USDT" and x.get("state") == "live"
    ]
    return spot, swaps


def get_candles(inst_id, bar="1H", limit=250):
    payload = http_json(
        f"{OKX_BASE}/api/v5/market/candles",
        {"instId": inst_id, "bar": bar, "limit": str(limit)}
    )
    rows = payload.get("data", [])
    if not rows:
        raise ValueError(f"No candles for {inst_id} {bar}")
    # OKX returns newest first. Convert to oldest first.
    cols = ["time", "open", "high", "low", "close", "volume",
            "volCcy", "volCcyQuote", "confirm"]
    df = pd.DataFrame(rows, columns=cols)
    for col in ["time", "open", "high", "low", "close", "volume"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["confirm"] = df["confirm"].astype(str)
    df = df.dropna(subset=["time", "open", "high", "low", "close", "volume"])
    df = df[df["confirm"] == "1"].copy()
    return df.sort_values("time").reset_index(drop=True)


def add_indicators(df):
    df = df.copy()
    df["ema50"] = df["close"].ewm(span=50, adjust=False).mean()
    delta = df["close"].diff()
    gain = delta.clip(lower=0).rolling(14).mean()
    loss = -delta.clip(upper=0).rolling(14).mean()
    rs = gain / loss.replace(0, np.nan)
    df["rsi"] = 100 - (100 / (1 + rs))
    df.loc[(loss == 0) & (gain > 0), "rsi"] = 100
    df.loc[(loss == 0) & (gain == 0), "rsi"] = 50
    exp12 = df["close"].ewm(span=12, adjust=False).mean()
    exp26 = df["close"].ewm(span=26, adjust=False).mean()
    df["macd"] = exp12 - exp26
    df["macd_signal"] = df["macd"].ewm(span=9, adjust=False).mean()
    df["vol_avg20"] = df["volume"].rolling(20).mean()
    prev = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev).abs(),
        (df["low"] - prev).abs()
    ], axis=1).max(axis=1)
    df["atr"] = tr.rolling(14).mean()
    return df


def detect_liquidity(df, lookback=20, recent=5):
    events = []
    start = max(lookback, len(df) - recent - 1)
    for i in range(start, len(df) - 1):
        candle = df.iloc[i]
        previous = df.iloc[i-lookback:i]
        ph, pl = float(previous["high"].max()), float(previous["low"].min())
        high, low = float(candle["high"]), float(candle["low"])
        close, op = float(candle["close"]), float(candle["open"])
        body = abs(close - op)
        upper = high - max(close, op)
        lower = min(close, op) - low
        avg_vol = float(previous["volume"].mean())
        strong_vol = float(candle["volume"]) > avg_vol * 1.2 if avg_vol > 0 else False
        event = None
        if high > ph and close < ph and upper > body:
            event = "سحب سيولة من القمم"
        elif low < pl and close > pl and lower > body:
            event = "سحب سيولة من القيعان"
        elif close > ph and strong_vol:
            event = "اختراق صاعد"
        elif close < pl and strong_vol:
            event = "اختراق هابط"
        if event:
            events.append({"الإشارة": event, "الإغلاق": close})
    return events[-1:]


def score_market_safe(inst_id, market_type="SPOT"):
    df4 = add_indicators(get_candles(inst_id, "4H", 250))
    df1 = add_indicators(get_candles(inst_id, "1H", 250))
    if len(df4) < 210 or len(df1) < 60:
        raise ValueError("بيانات الشموع غير كافية")
    a, b = df4.iloc[-1], df1.iloc[-1]
    buy = sell = 0
    reasons = []
    bullish_trend = a["close"] > a["ema50"] and a["ema50"] > df4["close"].ewm(span=200, adjust=False).mean().iloc[-1]
    bearish_trend = a["close"] < a["ema50"] and a["ema50"] < df4["close"].ewm(span=200, adjust=False).mean().iloc[-1]
    if bullish_trend:
        buy += 25
    elif bearish_trend:
        sell += 25
    else:
        reasons.append("اتجاه 4H غير واضح")

    if b["close"] > b["ema50"]:
        buy += 15
    elif b["close"] < b["ema50"]:
        sell += 15

    rsi = float(b["rsi"])
    if 50 <= rsi <= 70:
        buy += 15
    elif 30 <= rsi < 50:
        sell += 15
    elif rsi > 70:
        reasons.append("RSI متشبع شرائياً")
    elif rsi < 30:
        reasons.append("RSI متشبع بيعياً")

    if b["macd"] > b["macd_signal"]:
        buy += 15
    elif b["macd"] < b["macd_signal"]:
        sell += 15

    avg_volume = float(df1["volume"].iloc[-22:-2].mean())
    if b["volume"] > avg_volume:
        if b["close"] > b["open"]:
            buy += 10
        elif b["close"] < b["open"]:
            sell += 10
    else:
        reasons.append("حجم التداول دون المتوسط")

    events = detect_liquidity(df1)
    bullish = bearish = False
    if events:
        name = events[-1]["الإشارة"]
        bullish = name in ("سحب سيولة من القيعان", "اختراق صاعد")
        bearish = name in ("سحب سيولة من القمم", "اختراق هابط")
        if bullish:
            buy += 20
        if bearish:
            sell += 20
    else:
        reasons.append("لا توجد حركة سيولة مؤكدة")

    signal = "انتظار"
    if bullish and bearish:
        reasons.append("تعارض في السيولة")
    elif buy >= 75 and bullish_trend and not bearish and rsi <= 70:
        signal = "شراء"
        reasons = ["اجتاز شروط الشراء"]
    elif sell >= 75 and bearish_trend and not bullish and rsi >= 30 and market_type == "FUTURES":
        signal = "بيع"
        reasons = ["اجتاز شروط البيع"]
    elif sell >= 75 and market_type != "FUTURES":
        reasons.append("البيع متاح في Futures فقط")
    if signal == "انتظار" and not reasons:
        reasons.append("النقاط أو شروط الاتجاه غير كافية")

    atr = float(b["atr"])
    entry = float(b["close"])
    levels = None
    if np.isfinite(atr) and atr > 0:
        direction = 1 if signal == "شراء" else -1
        if signal in ("شراء", "بيع"):
            risk = 1.5 * atr
            levels = {
                "entry": entry,
                "sl": entry - direction * risk,
                "tp1": entry + direction * 1.5 * atr,
                "tp2": entry + direction * 3.0 * atr,
                "tp3": entry + direction * 4.5 * atr
            }

    return {
        "العملة": inst_id,
        "السوق": market_type,
        "الإشارة": signal,
        "نقاط الشراء": int(buy),
        "نقاط البيع": int(sell),
        "RSI": round(rsi, 2),
        "السبب": "، ".join(reasons),
        "المستويات": levels
    }


def format_signal(result):
    levels = result["المستويات"]
    return (
        "🚨 PROFESSOR PRO V2\n\n"
        f"العملة: {result['العملة']}\n"
        f"السوق: {result['السوق']}\n"
        f"الإشارة: {result['الإشارة']}\n"
        f"نقاط الشراء: {result['نقاط الشراء']}/100\n"
        f"نقاط البيع: {result['نقاط البيع']}/100\n"
        f"RSI: {result['RSI']}\n\n"
        f"الدخول المرجعي: {levels['entry']:.8g}\n"
        f"وقف الخسارة: {levels['sl']:.8g}\n"
        f"TP1: {levels['tp1']:.8g}\n"
        f"TP2: {levels['tp2']:.8g}\n"
        f"TP3: {levels['tp3']:.8g}\n\n"
        "تنبيه: هذه إشارة تحليلية وليست ضماناً للربح."
    )


def broadcast(message):
    failed = []
    for chat_id in list(state["subscribers"]):
        try:
            send_message(chat_id, message)
        except Exception:
            log.exception("Telegram send failed for chat %s", chat_id)
            failed.append(chat_id)
    # Keep subscribers; transient errors should not silently unsubscribe them.
    return not failed


def open_signal(result):
    key = f"{result['العملة']}|{result['السوق']}"
    direction = result["الإشارة"]
    previous = state["last_signal"].get(key)
    if previous == direction:
        return
    levels = result.get("المستويات")
    if not levels:
        return
    signal_id = f"{key}|{int(time.time())}"
    state["signals"][signal_id] = {
        "symbol": result["العملة"],
        "market": result["السوق"],
        "direction": direction,
        "entry": levels["entry"],
        "sl": levels["sl"],
        "tp1": levels["tp1"],
        "tp2": levels["tp2"],
        "tp3": levels["tp3"],
        "tp1_hit": False,
        "tp2_hit": False,
        "created": int(time.time()),
        "status": "OPEN"
    }
    state["last_signal"][key] = direction
    save_state()
    broadcast(format_signal(result))
    log.info("Signal opened: %s %s", key, direction)


def monitor_signals():
    for signal_id, s in list(state["signals"].items()):
        if s["status"] != "OPEN":
            continue
        try:
            df = get_candles(s["symbol"], "1m", 3)
            if df.empty:
                continue
            candle = df.iloc[-1]
            high, low = float(candle["high"]), float(candle["low"])
            long_side = s["direction"] == "شراء"
            stop_hit = low <= s["sl"] if long_side else high >= s["sl"]
            targets = [
                ("tp1", "TP1", 0.50),
                ("tp2", "TP2", 0.30),
                ("tp3", "TP3", 0.20)
            ]
            # Conservative intrabar rule: if stop and a target are both inside
            # the same 1m candle, stop takes priority because tick order is unknown.
            if stop_hit:
                s["status"] = "STOP"
                message = (
                    f"🔴 تقرير إغلاق إشارة\n{ s['symbol'] }\n"
                    f"السوق: {s['market']}\n"
                    "النتيجة: وصل السعر إلى وقف الخسارة.\n"
                    f"سعر الوقف: {s['sl']:.8g}"
                )
                broadcast(message)
                save_state()
                continue

            changed = False
            for field, label, _fraction in targets:
                if field in ("tp1", "tp2") and s.get(field + "_hit"):
                    continue
                hit = high >= s[field] if long_side else low <= s[field]
                if hit:
                    s[field + "_hit"] = True
                    changed = True
                    broadcast(
                        f"🟢 تحديث PROFESSOR PRO\n{s['symbol']} ({s['market']})\n"
                        f"تم الوصول إلى {label}: {s[field]:.8g}"
                    )
                    if field == "tp1":
                        s["sl"] = s["entry"]  # move remaining risk to breakeven
                    if field == "tp3":
                        s["status"] = "TP3"
                        broadcast(f"🏁 اكتملت الأهداف لإشارة {s['symbol']} حتى TP3.")
                        break
            if changed:
                save_state()
        except Exception:
            log.exception("Signal monitor failed for %s", signal_id)
        time.sleep(REQUEST_PAUSE)


def analyze_user_symbol(text):
    symbol = text.upper().strip().replace("/", "-").replace(" ", "")
    if symbol.endswith("-USDT-SWAP"):
        base = symbol[:-10]
    elif symbol.endswith("-USDT"):
        base = symbol[:-5]
    elif symbol.endswith("USDT"):
        base = symbol[:-4]
    else:
        base = symbol.replace("-", "")
    if not base or not base.replace("_", "").isalnum():
        return "صيغة الرمز غير صحيحة. أرسل مثلاً BTC أو ETH أو BTC-USDT."
    spot, swaps = get_instruments()
    answers = []
    for inst_id, market in ((base + "-USDT", "SPOT"), (base + "-USDT-SWAP", "FUTURES")):
        if inst_id not in (spot if market == "SPOT" else swaps):
            continue
        try:
            result = score_market_safe(inst_id, market)
            if result["المستويات"]:
                answers.append(format_signal(result))
            else:
                answers.append(
                    f"{inst_id} ({market})\nالإشارة: انتظار\n"
                    f"شراء: {result['نقاط الشراء']}/100 | بيع: {result['نقاط البيع']}/100\n"
                    f"السبب: {result['السبب']}"
                )
        except Exception as exc:
            answers.append(f"تعذر تحليل {inst_id}: {exc}")
    return "\n\n".join(answers) if answers else f"لم أجد {base}-USDT على أسواق OKX المتاحة."


def handle_updates():
    payload = tg_call("getUpdates", {
        "offset": state["offset"],
        "timeout": 20,
        "allowed_updates": json.dumps(["message"])
    }, timeout=30)
    for update in payload.get("result", []):
        state["offset"] = update["update_id"] + 1
        msg = update.get("message", {})
        chat = msg.get("chat", {})
        chat_id = chat.get("id")
        text_in = (msg.get("text") or "").strip()
        if not chat_id or not text_in or chat.get("type") != "private":
            continue

        if text_in.startswith("/start"):
            if chat_id not in state["subscribers"]:
                state["subscribers"].append(chat_id)
            save_state()
            send_message(chat_id,
                "أهلاً بك في PROFESSOR PRO V2 🚀\n"
                "أرسل رمزاً مثل BTC أو ETH لتحليله.\n"
                "/status - حالة البوت\n/scan - فحص دفعة من السوق")
        elif text_in.startswith("/status"):
            open_count = sum(x["status"] == "OPEN" for x in state["signals"].values())
            send_message(chat_id,
                f"البوت يعمل.\nالمشتركون: {len(state['subscribers'])}\n"
                f"الإشارات قيد المتابعة: {open_count}")
                        elif text_in.startswith("/report") or text_in in ("تقرير", "التقرير"):
            send_message(chat_id, build_report())
        elif text_in.startswith("/scan"):
            send_message(chat_id, "بدأ فحص دفعة من الأسواق...")
            run_scan_batch()
            send_message(chat_id, "انتهى فحص الدفعة.")
        else:
            query = text_in.split(maxsplit=1)[-1] if text_in.startswith("/") else text_in
            send_message(chat_id, f"⏳ جاري تحليل {query.upper()}...")
            try:
                send_message(chat_id, analyze_user_symbol(query))
            except Exception as exc:
                log.exception("User analysis failed")
                send_message(chat_id, f"تعذر إكمال التحليل: {exc}")
    save_state()


spot_pairs, swap_pairs = [], []
all_markets = []
scan_index = 0
last_scan = 0


def run_scan_batch():
    global scan_index
    if not all_markets:
        return
    count = min(BATCH_SIZE, len(all_markets))
    batch = [all_markets[(scan_index + i) % len(all_markets)] for i in range(count)]
    scan_index = (scan_index + count) % len(all_markets)
    log.info("Scanning batch: %s markets", len(batch))
    for inst_id, market_type in batch:
        try:
            result = score_market_safe(inst_id, market_type)
            if result["الإشارة"] in ("شراء", "بيع"):
                open_signal(result)
        except Exception as exc:
            log.warning("Scan failed for %s: %s", inst_id, exc)
        time.sleep(REQUEST_PAUSE)


def main():
    global spot_pairs, swap_pairs, all_markets, last_scan
    log.info("Starting PROFESSOR PRO V2")
    spot_pairs, swap_pairs = get_instruments()
    all_markets = (
        [(x, "SPOT") for x in spot_pairs] +
        [(x, "FUTURES") for x in swap_pairs]
    )
    log.info("Loaded %s Spot and %s Futures instruments", len(spot_pairs), len(swap_pairs))

    # One Telegram polling loop only. Scanner and signal monitoring run in this loop.
    last_scan = 0
    while True:
        try:
            if time.time() - last_scan >= SCAN_INTERVAL:
                run_scan_batch()
                last_scan = time.time()
            monitor_signals()
            handle_updates()
        except requests.RequestException:
            log.exception("Network error; retrying")
            time.sleep(5)
        except Exception:
            log.exception("Main loop error")
            time.sleep(5)


if __name__ == "__main__":
    main()
