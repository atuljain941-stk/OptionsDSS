"""Candle-based EMA overlay. No database writes or startup tasks."""
import threading
import time
from datetime import datetime, timedelta
from .delta_flow import ET, ema, number
from .tastytrade_feed import feed

LOCK = threading.Lock()
CACHE = {}
BUSY = False


def fetch(key):
    global BUSY
    symbol, interval = key
    try:
        # Fetch enough regular-session history even for 30-minute candles.
        start = datetime.now(ET)-timedelta(days=max(10, interval*3))
        candles = feed.get_candles(symbol, f"{interval}m", start, extended_hours=False,
                                   overall_timeout=35)
        now = time.time()
        values = {}
        for candle in candles:
            t = number(candle.time)
            p = number(candle.close)
            if t and p is not None and p>0:
                t = int(t/1000 if t>1e12 else t)
                if t+interval*60 <= now:
                    values[t] = p
        with LOCK:
            CACHE[key] = (now, sorted(values.items())[-1200:], None)
    except Exception:
        with LOCK:
            old = CACHE.get(key,(0,[],None))
            CACHE[key] = (time.time(),old[1],"Candle refresh failed")
    finally:
        with LOCK:
            BUSY = False


def overlay(symbol, interval, rows, result):
    global BUSY
    key = (symbol,interval)
    with LOCK:
        fetched, values, error = CACHE.get(key,(0,[],None))
        if not BUSY and time.time()-fetched>max(30,interval*60):
            BUSY = True
            threading.Thread(target=fetch,args=(key,),daemon=True,name="delta-flow-ema").start()
    closes = dict(values)
    day = datetime.now(ET).date()
    existing = {int(datetime.fromisoformat(row["time"]).timestamp()) for row in rows}
    for t, price in values:
        dt = datetime.fromtimestamp(t, ET)
        if dt.date() == day and 570 <= dt.hour*60+dt.minute < 960 and t not in existing:
            rows.append({"time":dt.isoformat(), "price":price, "call":None, "put":None})
    rows.sort(key=lambda row: row["time"])
    # Native completed candles take precedence. Do not seed from sparse flow bars.
    stamps = sorted(closes)
    e13 = ema([closes[t] for t in stamps],13)
    e50 = ema([closes[t] for t in stamps],50)
    lookup = {t:(a,b,i) for i,(t,a,b) in enumerate(zip(stamps,e13,e50))}
    for row in rows:
        t = int(datetime.fromisoformat(row["time"]).timestamp())
        row["ema13"] = row["ema50"] = None
        if t in lookup:
            a,b,i = lookup[t]
            row["price"] = closes[t]
            if i>=499:
                row.update(ema13=a,ema50=b)
        elif stamps and t==stamps[-1]+interval*60 and len(stamps)>=500 and row["price"] is not None:
            row.update(ema13=e13[-1]+2/14*(row["price"]-e13[-1]),
                       ema50=e50[-1]+2/51*(row["price"]-e50[-1]))
    result["ema_status"] = error or ("500+ native candles available" if len(stamps)>=500 else "Waiting for 500 native candles")
