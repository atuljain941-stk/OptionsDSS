"""On-demand 0DTE prototype. Separate event consumer avoids stealing shared
DXLink queues. Reuses authenticated session and event loop; no startup work.
Only observed, classified prints contribute; coverage starts at activation.
"""
import asyncio
import threading
import time
from datetime import datetime
from collections import defaultdict
from .delta_flow import ET, number, classify, signed_delta, ema
from .tastytrade_feed import feed
from .delta_flow_history import save, load, analytics
from ..config import DB_PATH

LOCK = threading.RLock()
STATE = {}
ACTIVE = None
SYMBOLS = {"SPY", "QQQ", "IWM", "SPX"}


def stamp(event):
    t = number(getattr(event, "time", None))
    return t / 1000 if t and t > 1e12 else t


def start(symbol, width):
    global ACTIVE
    with LOCK:
        if ACTIVE is not None and not ACTIVE.done():
            return False
        now = datetime.now(ET)
        if now.weekday() >= 5 or not (570 <= now.hour*60+now.minute < 960):
            raise ValueError("Collection is restricted to regular session hours ET.")
        state = {"status": "connecting", "started": time.time(), "day": now.date().isoformat(),
                 "contracts": 0, "seen": 0, "classified": 0, "missing": 0,
                 "corrections": 0, "last": None, "bars": {}, "error": None}
        STATE[symbol] = state
        feed._ensure_loop()
        ACTIVE = asyncio.run_coroutine_threadsafe(collect(symbol, width, state), feed._loop)
        return True


async def persist(symbol, state):
    with LOCK:
        copy = {**state, 'bars': {k:list(v) for k,v in state['bars'].items()}}
    try:
        await asyncio.to_thread(save, DB_PATH, symbol, copy)
    except Exception:
        with LOCK:
            state['archive_error'] = 'Archive write failed; retry at next checkpoint'


async def collect(symbol, width, state):
    try:
        from tastytrade import DXLinkStreamer
        from tastytrade.dxfeed import TimeAndSale, Greeks
        from tastytrade.instruments import get_option_chain
        session = await asyncio.to_thread(feed.get_session)
        snap = await asyncio.to_thread(feed.get_snapshot, symbol)
        spot = number(snap.get("last"))
        if not spot or spot <= 0:
            raise ValueError("Underlying spot unavailable")
        chain = await get_option_chain(session, symbol)
        options = [o for k, rows in chain.items() if str(k)[:10] == state["day"] for o in rows]
        # SPX AM-settled contracts must not be treated as live PM 0DTE.
        if symbol == "SPX":
            options = [o for o in options if str(o.streamer_symbol).startswith(".SPXW")]
        strikes = sorted({float(o.strike_price) for o in options})
        selected = set([s for s in strikes if s <= spot][-width:] + [s for s in strikes if s > spot][:width])
        meta = {}
        for o in options:
            if float(o.strike_price) not in selected:
                continue
            multiplier = number(getattr(o, "shares_per_contract", None))
            kind = str(getattr(o.option_type, "value", o.option_type)).upper()
            if multiplier and kind in ("C", "P", "CALL", "PUT"):
                meta[o.streamer_symbol] = ("call" if kind in ("C", "CALL") else "put", multiplier)
        if not meta:
            raise ValueError("No eligible same-day contracts with verified multiplier")
        with LOCK:
            state["contracts"] = len(meta)
        greeks, underlying, seen = {}, None, set()
        async with DXLinkStreamer(session) as stream:
            await stream.subscribe(Greeks, list(meta))
            await stream.subscribe(TimeAndSale, list(meta)+[symbol])
            with LOCK:
                state["status"] = "collecting"
            async def greek_loop():
                while True:
                    g = await stream.get_event(Greeks)
                    t = stamp(g)
                    if t and g.event_symbol in meta:
                        old = greeks.get(g.event_symbol)
                        if old is None or t >= old[0]:
                            greeks[g.event_symbol] = (t, number(g.delta))
            async def tape_loop():
                nonlocal underlying
                while True:
                    e = await stream.get_event(TimeAndSale)
                    t = stamp(e)
                    name = e.event_symbol
                    if not t or datetime.fromtimestamp(t, ET).date().isoformat() != state["day"] or t < state["started"]:
                        continue
                    dt = datetime.fromtimestamp(t, ET)
                    if not 570 <= dt.hour*60+dt.minute < 960:
                        continue
                    if getattr(e, "valid_tick", None) is not True:
                        continue
                    typ = str(getattr(getattr(e, "type", None), "value", getattr(e, "type", None))).upper()
                    if typ not in ("NEW", "0"):
                        with LOCK:
                            state["corrections"] += 1
                        continue
                    p = number(e.price)
                    if name == symbol:
                        if p and (underlying is None or t >= underlying[0]):
                            underlying = (t, p)
                            with LOCK:
                                state["bars"].setdefault(int(t//60)*60, [None,0.,0.])[0] = p
                        continue
                    if name not in meta:
                        continue
                    idx = getattr(e, "index", None)
                    if idx is None:
                        continue
                    key = (name, idx)
                    if key in seen:
                        continue
                    if len(seen) >= 500000:
                        raise RuntimeError("Session event limit reached")
                    seen.add(key)
                    with LOCK:
                        state["seen"] += 1
                        state["last"] = time.time()
                    if getattr(e, "spread_leg", None) is not False:
                        continue
                    g = greeks.get(name)
                    if not g or not underlying or not 0 <= t-g[0] <= 10 or not 0 <= t-underlying[0] <= 10:
                        with LOCK:
                            state["missing"] += 1
                        continue
                    side, method = classify(getattr(e, "aggressor_side", None), p,
                                            getattr(e, "bid_price", None), getattr(e, "ask_price", None))
                    kind, multiplier = meta[name]
                    value = signed_delta(side, e.size, multiplier, g[1], underlying[1], kind)
                    if value is not None:
                        with LOCK:
                            state["classified"] += 1
                            bar = state["bars"].setdefault(int(t//60)*60, [None,0.,0.])
                            bar[1 if kind == "call" else 2] += value
            tasks = [asyncio.create_task(greek_loop()), asyncio.create_task(tape_loop())]
            last_save = time.monotonic()
            try:
                while True:
                    done, _ = await asyncio.wait(tasks, timeout=2, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                    if time.monotonic()-last_save >= 60:
                        await persist(symbol, state)
                        last_save = time.monotonic()
                    now = datetime.now(ET)
                    if now.date().isoformat() != state["day"] or now.hour*60+now.minute >= 960:
                        break
            finally:
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        with LOCK:
            state["error"] = type(exc).__name__ + ": collection unavailable; inspect SDK and entitlements"
    finally:
        with LOCK:
            state["status"] = "error" if state["error"] else "stopped"
        await persist(symbol, state)


def stop():
    with LOCK:
        if ACTIVE is not None and not ACTIVE.done():
            ACTIVE.cancel()


def snapshot(symbol, interval, day=None):
    with LOCK:
        s = STATE.get(symbol)
        if day and (not s or s['day'] != day):
            s = None
    if day and s is None:
        s = load(DB_PATH, symbol, day)
    with LOCK:
        if not s:
            return {"status":"not_started", "rows":[], "coverage":"No collection"}
        result = {k:v for k,v in s.items() if k != "bars"}
        bars = sorted((t, list(v)) for t,v in s["bars"].items())
    grouped = {}
    for t, (p,c,u) in bars:
        b = grouped.setdefault(t//(interval*60)*(interval*60), [None,0.,0.])
        if p is not None:
            b[0] = p
        b[1] += c
        b[2] += u
    rows, c, u = [], 0., 0.
    for t,(p,dc,du) in sorted(grouped.items()):
        c += dc
        u += du
        rows.append({"time":datetime.fromtimestamp(t, ET).isoformat(), "price":p,
                     "call":c if result["classified"] else None, "put":u if result["classified"] else None})
    for row,e13,e50 in zip(rows,ema([r["price"] for r in rows],13),ema([r["price"] for r in rows],50)):
        row.update(ema13=e13,ema50=e50)
    result.update(rows=rows,coverage="Selected ATM strikes; observed since activation only",
                  stale=not result["last"] or time.time()-result["last"]>15)
    minute_rows, mc, mp = [], 0., 0.
    for t,(p,dc,dp) in bars:
        mc += dc
        mp += dp
        minute_rows.append({'time':datetime.fromtimestamp(t, ET).isoformat(), 'price':p, 'call':mc if result['classified'] else None, 'put':mp if result['classified'] else None})
    result.update(analytics(minute_rows, result['classified']/max(1,result['seen']), (result['stale'] and result['status'] != 'historical') or bool(result['corrections'])))
    return result
