import os
import time
import requests

TOKEN = os.environ["TG_TOKEN"]
CHAT_ID = os.environ["TG_CHAT_ID"]
TD_KEY = os.environ["TD_KEY"]
ALWAYS_SEND = os.environ.get("ALWAYS_SEND") == "true"   # true on manual test runs

# name, Twelve Data symbol, decimals, pip size
PAIRS = [
    ("EUR/USD", "EUR/USD", 5, 0.0001),
    ("GBP/USD", "GBP/USD", 5, 0.0001),
]

IMPULSE_ATR = 1.3   # impulse body must be this many times ATR (15m)
MAX_ZONES = 3       # keep newest N zones

def candles(symbol, interval, n):
    r = requests.get(
        "https://api.twelvedata.com/time_series",
        params={"symbol": symbol, "interval": interval,
                "outputsize": n, "apikey": TD_KEY},
        timeout=20,
    ).json()
    if r.get("status") == "error":
        raise RuntimeError(r.get("message"))
    rows = r["values"][::-1]   # oldest first
    return [{"o": float(x["open"]), "h": float(x["high"]),
             "l": float(x["low"]), "c": float(x["close"])} for x in rows]

def ema(values, span):
    k = 2 / (span + 1)
    e = values[0]
    for v in values[1:]:
        e = v * k + e * (1 - k)
    return e

def get_bias(symbol):
    cs = candles(symbol, "4h", 200)
    closes = [c["c"] for c in cs]
    e20, e50, last = ema(closes, 20), ema(closes, 50), closes[-1]
    if e20 > e50 and last > e50:
        return "BULLISH"
    if e20 < e50 and last < e50:
        return "BEARISH"
    return "NEUTRAL"

def atr_series(cs, n=14):
    tr = [None]
    for i in range(1, len(cs)):
        p = cs[i - 1]["c"]
        tr.append(max(cs[i]["h"] - cs[i]["l"],
                      abs(cs[i]["h"] - p), abs(cs[i]["l"] - p)))
    out = [None] * len(cs)
    for i in range(n, len(cs)):
        out[i] = sum(tr[i - n + 1:i + 1]) / n
    return out

def find_zones(cs, bias):
    atr = atr_series(cs)
    zones = []
    for i in range(max(15, len(cs) - 500), len(cs)):
        base, c, a = cs[i - 1], cs[i], atr[i - 1]
        if a is None or abs(c["c"] - c["o"]) < IMPULSE_ATR * a:
            continue
        if (base["h"] - base["l"]) > a:
            continue
        if c["c"] > c["o"] and c["c"] > base["h"]:
            kind = "demand"
        elif c["c"] < c["o"] and c["c"] < base["l"]:
            kind = "supply"
        else:
            continue
        if bias == "BULLISH" and kind == "supply":
            continue
        if bias == "BEARISH" and kind == "demand":
            continue
        later = cs[i + 1:]
        if kind == "demand" and any(x["c"] < base["l"] for x in later):
            continue
        if kind == "supply" and any(x["c"] > base["h"] for x in later):
            continue
        zones.append((kind, base["l"], base["h"]))
    return zones[-MAX_ZONES:]

def send(msg):
    r = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendMessage",
        data={"chat_id": CHAT_ID, "text": msg},
        timeout=10,
    )
    print("Telegram status:", r.status_code)

def run_pair(name, symbol, dec, pip):
    bias = get_bias(symbol)
    cs = candles(symbol, "15min", 500)
    zones = find_zones(cs, bias)
    price = cs[-1]["c"]
    prev = cs[-2]["c"]

    # Each run starts fresh, so alert only on the candle where price ENTERS a zone
    entered = [z for z in zones
               if z[1] <= price <= z[2] and not (z[1] <= prev <= z[2])]
    if not entered and not ALWAYS_SEND:
        print(f"{name}: no new zone entry (bias {bias}, price {price:.{dec}f})")
        return

    icon = {"BULLISH": "🟢", "BEARISH": "🔴", "NEUTRAL": "⚪"}[bias]
    lines = [f"{name} | 4H bias: {icon} {bias}", f"Price: {price:.{dec}f}"]
    if entered:
        lines.append("🚨 Price just ENTERED a zone")
    if bias == "NEUTRAL":
        lines.append("4H trend unclear. Zones are not filtered by direction.")
    if not zones:
        lines.append("No fresh 15m zones found.")
    for kind, low, high in zones:
        if low <= price <= high:
            where = "price is INSIDE"
        elif price > high:
            where = f"{(price - high) / pip:.0f} pips below price"
        else:
            where = f"{(low - price) / pip:.0f} pips above price"
        lines.append(f"{kind.upper()}: {low:.{dec}f} - {high:.{dec}f} ({where})")

    msg = "\n".join(lines)
    print(msg, "\n")
    send(msg)

for name, symbol, dec, pip in PAIRS:
    try:
        run_pair(name, symbol, dec, pip)
    except Exception as e:
        print(f"Error for {name}:", e)
    time.sleep(2)
