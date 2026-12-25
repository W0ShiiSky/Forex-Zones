import os
import io
import time
import logging
import requests
import pandas as pd
import yfinance as yf
import matplotlib
matplotlib.use("Agg")   # draw charts without a screen
import mplfinance as mpf
from matplotlib.patches import Rectangle

logging.getLogger("matplotlib.font_manager").setLevel(logging.ERROR)

TOKEN = os.environ["TG_TOKEN"]
CHAT_ID = os.environ["TG_CHAT_ID"]
ALWAYS_SEND = os.environ.get("ALWAYS_SEND") == "true"   # true on manual test runs

# name, Yahoo symbol, decimals, pip size
PAIRS = [
    ("EUR/USD", "EURUSD=X", 5, 0.0001),
    ("GBP/USD", "GBPUSD=X", 5, 0.0001),
    ("USD/JPY", "USDJPY=X", 3, 0.01),
    ("USD/CHF", "USDCHF=X", 5, 0.0001),
    ("USD/CAD", "USDCAD=X", 5, 0.0001),
    ("AUD/USD", "AUDUSD=X", 5, 0.0001),
    ("NZD/USD", "NZDUSD=X", 5, 0.0001),
]

IMPULSE_ATR = 1.3     # impulse body must be this many times ATR (15m)
MAX_ZONES = 3         # keep newest N zones
CANDLES_SHOWN = 150   # 15m candles on the chart
LOOKBACK = 500        # only look for zones in the last N 15m candles
OHLC = ["Open", "High", "Low", "Close"]

def add_atr(df, n=14):
    prev = df["Close"].shift()
    tr = pd.concat([df.High - df.Low,
                    (df.High - prev).abs(),
                    (df.Low - prev).abs()], axis=1).max(axis=1)
    df["ATR"] = tr.rolling(n).mean()
    return df

def get_bias(symbol):
    """4H trend direction using EMA 20 and EMA 50."""
    h1 = yf.Ticker(symbol).history(period="120d", interval="1h")[OHLC]
    h4 = h1.resample("4h").agg(
        {"Open": "first", "High": "max", "Low": "min", "Close": "last"}
    ).dropna()
    ema20 = h4["Close"].ewm(span=20, adjust=False).mean().iloc[-1]
    ema50 = h4["Close"].ewm(span=50, adjust=False).mean().iloc[-1]
    close = h4["Close"].iloc[-1]
    if ema20 > ema50 and close > ema50:
        return "BULLISH"
    if ema20 < ema50 and close < ema50:
        return "BEARISH"
    return "NEUTRAL"

def get_15m(symbol):
    df = yf.Ticker(symbol).history(period="30d", interval="15m")[OHLC]
    return add_atr(df.dropna())

def find_zones(df, bias):
    zones = []
    start = max(15, len(df) - LOOKBACK)
    for i in range(start, len(df)):
        base, c, atr = df.iloc[i - 1], df.iloc[i], df["ATR"].iloc[i - 1]
        if pd.isna(atr) or abs(c.Close - c.Open) < IMPULSE_ATR * atr:
            continue                       # move not strong enough
        if (base.High - base.Low) > atr:
            continue                       # base candle too big
        if c.Close > c.Open and c.Close > base.High:
            kind = "demand"
        elif c.Close < c.Open and c.Close < base.Low:
            kind = "supply"
        else:
            continue
        # follow the 4H direction
        if bias == "BULLISH" and kind == "supply":
            continue
        if bias == "BEARISH" and kind == "demand":
            continue
        # drop the zone if price later closed through it
        later = df.iloc[i + 1:]
        if kind == "demand" and (later.Close < base.Low).any():
            continue
        if kind == "supply" and (later.Close > base.High).any():
            continue
        zones.append((kind, i - 1, base.Low, base.High))
    return zones[-MAX_ZONES:]

def make_chart(name, df, zones, bias):
    plot_df = df.tail(CANDLES_SHOWN)
    offset = len(df) - len(plot_df)
    fig, axes = mpf.plot(plot_df[OHLC], type="candle", style="charles",
                         returnfig=True, figsize=(10, 6),
                         title=f"{name} 15m zones | 4H bias: {bias}")
    ax = axes[0]
    for kind, idx, low, high in zones:
        x0 = max(idx - offset, 0)
        color = "green" if kind == "demand" else "red"
        ax.add_patch(Rectangle((x0, low), len(plot_df) - x0, high - low,
                               color=color, alpha=0.25))
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=120)
    buf.seek(0)
    return buf

def send_photo(buf, caption):
    r = requests.post(
        f"https://api.telegram.org/bot{TOKEN}/sendPhoto",
        data={"chat_id": CHAT_ID, "caption": caption},
        files={"photo": ("zones.png", buf)},
        timeout=30,
    )
    print("Telegram status:", r.status_code)
    r.raise_for_status()

def run_pair(name, symbol, dec, pip):
    bias = get_bias(symbol)
    df = get_15m(symbol)
    zones = find_zones(df, bias)
    price = df["Close"].iloc[-1]
    prev = df["Close"].iloc[-2]

    # Each run starts fresh, so alert only when price ENTERS a zone
    entered = [z for z in zones
               if z[2] <= price <= z[3] and not (z[2] <= prev <= z[3])]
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
    for kind, idx, low, high in zones:
        if low <= price <= high:
            where = "price is INSIDE"
        elif price > high:
            where = f"{(price - high) / pip:.0f} pips below price"
        else:
            where = f"{(low - price) / pip:.0f} pips above price"
        lines.append(f"{kind.upper()}: {low:.{dec}f} - {high:.{dec}f} ({where})")

    print("\n".join(lines), "\n")
    send_photo(make_chart(name, df, zones, bias), "\n".join(lines))

failed = False
for name, symbol, dec, pip in PAIRS:
    try:
        run_pair(name, symbol, dec, pip)
    except Exception as e:
        print(f"Error for {name}:", e)
        failed = True
    time.sleep(2)

if failed:
    raise SystemExit(1)   # shows a red cross instead of a silent green tick
