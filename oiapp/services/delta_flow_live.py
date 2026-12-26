"""On-demand 0DTE prototype. Separate event consumer avoids stealing shared
DXLink queues. Reuses authenticated session and event loop; no startup work.
Only observed, classified prints contribute; coverage starts at activation.
"""
import asyncio
import math
import copy
import json
import sqlite3
import threading
import time
from datetime import datetime
from collections import defaultdict, deque
from .delta_flow import ET, number, classify, signed_delta, ema
from .tastytrade_feed import feed
from .delta_flow_history import analytics
from .forward_flow_archive import save, summary
from ..config import DB_PATH
from .next_session_flow import resolve_expiry, gamma_notional, strike_update, summarize

LOCK = threading.RLock()
STATE = {}
ACTIVE = {}
HELD = set()  # (key, day) stopped by a person; automatic recording leaves these off
SYMBOLS = {"SPY", "QQQ", "IWM", "SPX"}
MAX_COLLECTORS = 9  # today, next and weekly for each core ETF, all bounded


def checkpoint(key, state):
    with LOCK:
        payload = copy.deepcopy(state)
    with sqlite3.connect(DB_PATH, timeout=3) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS delta_flow_checkpoint (
            symbol TEXT, mode TEXT, selection TEXT, day TEXT, payload TEXT NOT NULL,
            PRIMARY KEY(symbol, mode, selection, day))""")
        con.execute("""INSERT INTO delta_flow_checkpoint VALUES(?,?,?,?,?)
            ON CONFLICT(symbol,mode,selection,day) DO UPDATE SET payload=excluded.payload""",
            (*key, payload["day"], json.dumps(payload, allow_nan=False)))


def restore(key, day):
    with sqlite3.connect(DB_PATH, timeout=2) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='delta_flow_checkpoint'").fetchone():
            return None
        row = con.execute("SELECT payload FROM delta_flow_checkpoint WHERE symbol=? AND mode=? AND selection=? AND day=?", (*key, day)).fetchone()
    if not row:
        return None
    state = json.loads(row[0])
    for field in ("bars", "gamma_bars"):
        state[field] = {int(k): v for k,v in state[field].items()}
    state.update(status="stopped", gap=True)
    return state


async def supervise(key, symbol, width, state):
    async def persist():
        while True:
            await asyncio.sleep(60)
            try:
                await asyncio.to_thread(checkpoint, key, state)
            except Exception:
                with LOCK:
                    state["persistence_error"] = "Checkpoint write failed"
    async def gamma_snapshots():
        from .delta_flow_gex_archive import capture
        while True:
            try:
                snapshot = await asyncio.to_thread(capture, DB_PATH, symbol, state['expiry'], state['day'])
                with LOCK:
                    state['gex_snapshot'] = snapshot
                    state.pop('gex_error',None)
            except Exception as exc:
                with LOCK:
                    state['gex_error'] = type(exc).__name__ + ': gamma snapshot unavailable'
            await asyncio.sleep(120)
    async def journal():
        from .delta_opportunity import record
        while True:
            await asyncio.sleep(60)
            try:
                frame = await asyncio.to_thread(snapshot, symbol, 2, state['mode'], key[2])
                await asyncio.to_thread(record, DB_PATH, symbol, frame)
            except Exception:
                with LOCK:
                    state['journal_error'] = 'Opportunity journal update failed'
    async def gex_reads():
        from .gex_flow_read import SYMBOLS as read_symbols, inputs, record
        if state['mode'] != 'today' or symbol not in read_symbols:
            return
        def once():
            with LOCK:
                current = copy.deepcopy(state)
            spot = next((v[0] for _, v in sorted(current['bars'].items(), reverse=True) if v[0]), None)
            if spot:
                record(DB_PATH, symbol, current, lambda known: inputs(DB_PATH, symbol, current['expiry'], spot, known), time.time())
        while True:
            await asyncio.sleep(60)
            try:
                await asyncio.to_thread(once)
                with LOCK:
                    state.pop('gex_read_error', None)
            except Exception as exc:
                with LOCK:
                    state['gex_read_error'] = type(exc).__name__ + ': GEX reading not saved'
    seen = set()
    read_writer = asyncio.create_task(gex_reads())
    journal_writer = asyncio.create_task(journal())
    writer = asyncio.create_task(persist())
    gamma_writer = asyncio.create_task(gamma_snapshots())
    try:
        for attempt in range(6):
            await collect(symbol, width, state, seen)
            now = datetime.now(ET)
            if not state.get("error") or now.date().isoformat() != state["day"] or now.timestamp() >= state.get("session_close_epoch", now.replace(hour=16,minute=0,second=0,microsecond=0).timestamp()):
                break
            if attempt == 5:
                break
            with LOCK:
                state.update(status="reconnecting", gap=True, reconnect_attempt=attempt+1)
            await asyncio.sleep(min(60, 2**(attempt+1)))
            with LOCK:
                state.update(status="connecting", error=None, activation=time.time())
    finally:
        writer.cancel()
        gamma_writer.cancel()
        journal_writer.cancel()
        read_writer.cancel()
        await asyncio.gather(writer, gamma_writer, journal_writer, read_writer, return_exceptions=True)
        with LOCK:
            if state["status"] in ("connecting", "reconnecting", "collecting"):
                state["status"] = "stopped"
        try:
            await asyncio.to_thread(checkpoint, key, state)
        except Exception:
            with LOCK:
                state["persistence_error"] = "Final checkpoint write failed"


def model_greeks(spot, strike, iv, timestamp, expiry, kind):
    # European approximation for ETF options; zero carry assumed.
    from .option_models import _equity_close
    end = _equity_close(expiry).timestamp()
    seconds = end-timestamp
    if kind not in ('call','put') or not 0.03 <= iv <= 3 or min(spot,strike)<=0 or seconds<60:
        return None
    years = seconds/(365*86400)
    scale = iv*math.sqrt(years)
    d1 = (math.log(spot/strike)+.5*iv*iv*years)/scale
    delta = .5*(1+math.erf(d1/math.sqrt(2)))
    if kind=='put':
        delta -= 1
    gamma = math.exp(-.5*d1*d1)/(math.sqrt(2*math.pi)*spot*scale)
    return delta,gamma


def stamp(event):
    t = number(getattr(event, "time", None))
    return t / 1000 if t and t > 1e12 else t


def start(symbol, width, mode='today', window=900, selection='next'):
    key = (symbol, mode, selection if mode == 'next' else 'today')
    with LOCK:
        HELD.discard((key, datetime.now(ET).date().isoformat()))
        running = ACTIVE.get(key)
        if running is not None and not running.done():
            return True
        if sum(not task.done() for task in ACTIVE.values()) >= MAX_COLLECTORS:
            raise ValueError('Collector capacity reached; stop an unused subscription')
        now = datetime.now(ET)
        from .market_clock import session_bounds
        bounds = session_bounds(now.date())
        if not bounds or not bounds[0] <= now < bounds[1]:
            raise ValueError("Collection is restricted to regular session hours ET.")
        if mode == "next" and now.hour*60+now.minute < window:
            raise ValueError("Selected afternoon window has not started")
        expiry = resolve_expiry(now.date(), selection) if mode == "next" else now.date().isoformat()
        state = {"expiry":expiry, "mode":mode, "window":window, "strike_rows":{}, "gamma_bars":{}, "status": "connecting", "started": time.time(), "day": now.date().isoformat(),
                 "contracts": 0, "seen": 0, "classified": 0, "missing": 0,
                 "diagnostics":{}, "corrections": 0, "last": None, "bars": {}, "error": None}
        previous = STATE.get(key) or restore(key, state['day'])
        if previous and previous["day"] == state["day"] and previous["expiry"] == expiry and previous.get("width") == width and previous.get("window") == window:
            state = {**previous, "status":"connecting", "error":None, "gap":True}
        state["width"] = width
        state["activation"] = time.time()
        state["session_close_epoch"] = bounds[1].timestamp()
        STATE[(symbol,mode,selection if mode=="next" else "today")] = state
        feed._ensure_loop()
        ACTIVE[key] = asyncio.run_coroutine_threadsafe(supervise(key, symbol, width, state), feed._loop)
        return True


def contract_window(options, spot, width):
    strikes = sorted({float(o.strike_price) for o in options})
    selected = set([s for s in strikes if s <= spot][-width:]+[s for s in strikes if s > spot][:width])
    meta = {}
    for option in options:
        if float(option.strike_price) not in selected:
            continue
        multiplier = number(getattr(option,'shares_per_contract',None))
        kind = str(getattr(option.option_type,'value',option.option_type)).upper()
        if multiplier and multiplier > 0 and kind in ('C','P','CALL','PUT'):
            meta[option.streamer_symbol] = ('call' if kind in ('C','CALL') else 'put',multiplier,float(option.strike_price))
    return selected, meta


async def collect(symbol, width, state, seen):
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
        options = [o for k, rows in chain.items() if str(k)[:10] == state["expiry"] for o in rows]
        # SPX AM-settled contracts must not be treated as live PM 0DTE.
        if symbol == "SPX":
            options = [o for o in options if str(o.streamer_symbol).startswith(".SPXW")]
        strikes = sorted({float(o.strike_price) for o in options})
        selected, meta = contract_window(options,spot,width)
        center = min(strikes,key=lambda k:abs(k-spot)) if strikes else spot
        if not meta:
            raise ValueError("No eligible target-expiry contracts with verified multiplier")
        with LOCK:
            state["contracts"] = len(meta)
            state['strike_range'] = [min(selected),max(selected)]
            state['subscription_center'] = center
        greeks, underlying = defaultdict(lambda: deque(maxlen=256)), deque(maxlen=2048)
        async with DXLinkStreamer(session) as stream:
            await stream.subscribe(Greeks, list(meta))
            await stream.subscribe(TimeAndSale, list(meta)+[symbol])
            with LOCK:
                state["status"] = "collecting"
            iv_history = defaultdict(lambda: deque(maxlen=256))
            greek_received = {}
            greek_recovery = {}
            async def greek_loop():
                while True:
                    g = await stream.get_event(Greeks)
                    with LOCK:
                        state["diagnostics"]["greeks"] = state["diagnostics"].get("greeks",0)+1
                        state["diagnostics"]["greek_fields"] = sorted(getattr(type(g),"model_fields",{}))
                    received = time.time()
                    t = stamp(g)
                    if g.event_symbol in meta:
                        greek_received[g.event_symbol] = received
                        with LOCK:
                            detail = state['diagnostics'].setdefault('greek_contracts', {}).setdefault(g.event_symbol, {'updates':0})
                            detail['updates'] += 1
                            detail['last_received'] = received
                            detail['event_age_seconds'] = round(received-t, 2) if t else None
                            detail['valid_delta'] = number(g.delta) is not None
                    if not t or t < 946684800:
                        with LOCK:
                            state["diagnostics"]["greek_receipt_timestamp"] = state["diagnostics"].get("greek_receipt_timestamp",0)+1
                        t = time.time()
                    iv = number(getattr(g,'volatility',None))
                    if g.event_symbol in meta and iv is not None and .03 <= iv <= 3:
                        iv_history[g.event_symbol].append((t,iv))
                    if g.event_symbol in meta and number(g.delta) is not None:
                        greeks[g.event_symbol].append((t, number(g.delta), number(g.gamma)))
            async def tape_loop():
                nonlocal underlying
                while True:
                    e = await stream.get_event(TimeAndSale)
                    with LOCK:
                        state["diagnostics"]["tape"] = state["diagnostics"].get("tape",0)+1
                        state["diagnostics"]["tape_fields"] = sorted(getattr(type(e),"model_fields",{}))
                    t = stamp(e)
                    name = e.event_symbol
                    if not t:
                        with LOCK:
                            state["diagnostics"]["missing_timestamp"] = state["diagnostics"].get("missing_timestamp",0)+1
                        continue
                    if datetime.fromtimestamp(t, ET).date().isoformat() != state["day"] or t < state["activation"]:
                        continue
                    dt = datetime.fromtimestamp(t, ET)
                    if dt.hour*60+dt.minute < (state['window'] if state['mode']=='next' else 570) or t >= state['session_close_epoch']:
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
                        if p and p > 0:
                            underlying.append((t, p))
                            with LOCK:
                                state["diagnostics"]["underlying_ticks"] = state["diagnostics"].get("underlying_ticks",0)+1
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
                        with LOCK:
                            state['diagnostics']['duplicate_trades'] = state['diagnostics'].get('duplicate_trades',0)+1
                        continue
                    if len(seen) >= 500000:
                        raise RuntimeError("Session event limit reached")
                    seen.add(key)
                    with LOCK:
                        state["seen"] += 1
                        quality = state.setdefault("minute_quality", {}).setdefault(str(int(t//60)*60), [0,0])
                        quality[0] += 1
                        state["last"] = time.time()
                    kind, multiplier, strike = meta[name]
                    if getattr(e, "spread_leg", None) is not False:
                        with LOCK:
                            strike_update(state["strike_rows"], name, strike, kind, e.size)
                        continue
                    g = max((v for v in greeks.get(name, ()) if 0 <= t-v[0] <= 120), default=None, key=lambda v:v[0])
                    spot_sample = max((v for v in underlying if 0 <= t-v[0] <= 15), default=None, key=lambda v:v[0])
                    source = 'provider'
                    if not g and spot_sample and symbol in ('SPY','QQQ','IWM'):
                        iv_sample = max((v for v in iv_history.get(name,()) if 0 <= t-v[0] <= 300), default=None,key=lambda v:v[0])
                        estimated = model_greeks(spot_sample[1],strike,iv_sample[1],t,state['expiry'],kind) if iv_sample else None
                        if estimated:
                            g = (t,*estimated)
                            source = 'model'
                    if not g or not spot_sample:
                        with LOCK:
                            reason = "missing_or_stale_greeks" if not g else "missing_or_stale_spot"
                            if not g:
                                samples = greeks.get(name, ())
                                detail = state['diagnostics'].setdefault('greek_contracts', {}).setdefault(name, {'updates':0})
                                detail['rejected'] = detail.get('rejected',0)+1
                                cause = 'no_valid_sample' if not samples else 'future_only' if all(v[0]>t for v in samples) else 'stale_sample'
                                state['diagnostics'][cause] = state['diagnostics'].get(cause,0)+1
                            state["diagnostics"][reason] = state["diagnostics"].get(reason,0)+1
                            state["missing"] += 1
                            strike_update(state["strike_rows"], name, strike, kind, e.size)
                        continue
                    side, method = classify(getattr(e, "aggressor_side", None), p,
                                            getattr(e, "bid_price", None), getattr(e, "ask_price", None))
                    value = signed_delta(side, e.size, multiplier, g[1], spot_sample[1], kind)
                    gamma = gamma_notional(side, e.size, multiplier, g[2], spot_sample[1])
                    with LOCK:
                        strike_update(state["strike_rows"], name, strike, kind, e.size, side, value, gamma)
                    with LOCK:
                        reason = 'classified_'+method if value is not None else 'rejected_'+method
                        state['diagnostics'][reason] = state['diagnostics'].get(reason,0)+1
                    if value is not None:
                        with LOCK:
                            state["classified"] += 1
                            quality[1] += 1
                            state['diagnostics']['delta_source_'+source] = state['diagnostics'].get('delta_source_'+source,0)+1
                            if source == 'model':
                                state['estimated_classified'] = state.get('estimated_classified',0)+1
                                mq = state.setdefault('minute_estimated',{})
                                minute = str(int(t//60)*60)
                                mq[minute] = mq.get(minute,0)+1
                            bar = state["bars"].setdefault(int(t//60)*60, [None,0.,0.])
                            bar[1 if kind == "call" else 2] += value
                            stats = state.setdefault('minute_notional',{}).setdefault(str(int(t//60)*60), {'provider':0.,'model':0.,'absolute':0.,'largest':0.,'large_count':0})
                            stats[source] += value
                            stats['absolute'] += abs(value)
                            stats['largest'] = max(stats['largest'],abs(value))
                            if abs(value)>=1000000:
                                stats['large_count'] += 1
                            if gamma is not None:
                                gb = state["gamma_bars"].setdefault(int(t//60)*60,[0.,0.])
                                gb[0 if kind=="call" else 1] += gamma
            tasks = [asyncio.create_task(greek_loop()), asyncio.create_task(tape_loop())]
            try:
                while True:
                    done, _ = await asyncio.wait(tasks, timeout=2, return_when=asyncio.FIRST_COMPLETED)
                    for task in done:
                        task.result()
                    clock = time.time()
                    # Recenter only after a three-listed-strike move. Preserve
                    # historical totals and disclose uneven activation coverage.
                    if underlying and strikes:
                        current_spot = underlying[-1][1]
                        nearest = min(strikes,key=lambda k:abs(k-current_spot))
                        if abs(strikes.index(nearest)-strikes.index(center)) >= 3:
                            next_selected, next_meta = contract_window(options,current_spot,width)
                            added = sorted(set(next_meta)-set(meta))
                            removed = sorted(set(meta)-set(next_meta))
                            if added or removed:
                                meta.update(next_meta)
                                if added:
                                    await stream.subscribe(Greeks,added)
                                    await stream.subscribe(TimeAndSale,added)
                                if removed:
                                    await stream.unsubscribe(Greeks,removed)
                                    await stream.unsubscribe(TimeAndSale,removed)
                                    for name in removed:
                                        meta.pop(name,None)
                                with LOCK:
                                    state['coverage_changed'] = True
                                    state['gap'] = True  # full-session conclusions stay unqualified
                                    state.setdefault('coverage_changes',[]).append({'at':clock,'added':len(added),'removed':len(removed),'range':[min(next_selected),max(next_selected)]})
                                    state['strike_range'] = [min(next_selected),max(next_selected)]
                                    state['subscription_center'] = nearest
                                    state['contracts'] = len(meta)
                                center = nearest
                    stale_names = [name for name in meta if clock-greek_received.get(name,state['activation'])>120 and clock-greek_recovery.get(name,0)>180]
                    if stale_names:
                        for name in stale_names:
                            greek_recovery[name] = clock
                        with LOCK:
                            state['diagnostics']['greek_recovery_requests'] = state['diagnostics'].get('greek_recovery_requests',0)+len(stale_names)
                        await stream.unsubscribe(Greeks, stale_names)
                        await stream.subscribe(Greeks, stale_names)
                    with LOCK:
                        state['diagnostics']['contracts_with_valid_greeks'] = sum(bool(greeks.get(name)) for name in meta)
                        state['diagnostics']['contracts_without_recent_updates'] = sum(clock-greek_received.get(name,0)>120 for name in meta)
                    now = datetime.now(ET)
                    if now.date().isoformat() != state["day"] or now.timestamp() >= state.get("session_close_epoch", now.replace(hour=16,minute=0,second=0,microsecond=0).timestamp()):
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
            archived = summarize(state["strike_rows"])
        if state["mode"]=="next" and archived:
            try:
                await asyncio.to_thread(save, DB_PATH, symbol, state, archived)
            except Exception:
                with LOCK:
                    state["archive_error"]="Forward snapshot write failed"


def stop(symbol, mode='today', selection='next'):
    key = (symbol, mode, selection if mode == 'next' else 'today')
    with LOCK:
        HELD.add((key, datetime.now(ET).date().isoformat()))
        task = ACTIVE.get(key)
        if task is not None and not task.done():
            task.cancel()


def snapshot(symbol, interval, mode="today", selection="next"):
    with LOCK:
        key = (symbol, mode, selection if mode == 'next' else 'today')
        s = STATE.get(key)
        if not s or s['day'] != datetime.now(ET).date().isoformat():
            s = restore(key, datetime.now(ET).date().isoformat())
        if not s:
            from .delta_flow_candles import overlay
            result = {'status':'not_started', 'rows':[], 'coverage':'No collection'}
            overlay(symbol, interval, result['rows'], result)
            return result
        result = {k:v for k,v in s.items() if k not in ("bars","strike_rows","gamma_bars")}
        result["strikes"] = summarize(s["strike_rows"]) if mode=="next" else []
        if mode=="next":
            result["positioning"] = summary(result["strikes"],s)
            result["matrix"] = [{"expiry":v["expiry"],"day":v["day"],"window":v["window"],"status":v["status"],**summary(summarize(v["strike_rows"]),v)} for k,v in STATE.items() if k[0]==symbol and k[1]=="next" and v["day"]==s["day"]]
        gamma_bars = {t:list(v) for t,v in s["gamma_bars"].items()}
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
    gc,gp=0.,0.
    grouped_gamma={}
    for t,(a,b) in gamma_bars.items():
        key=t//(interval*60)*(interval*60)
        g=grouped_gamma.setdefault(key,[0.,0.]);g[0]+=a;g[1]+=b
    for row in rows:
        key=int(datetime.fromisoformat(row["time"]).timestamp())
        a,b=grouped_gamma.get(key,(0.,0.));gc+=a;gp+=b
        row.update(call_gamma=gc if gamma_bars else None,put_gamma=gp if gamma_bars else None)
    from .delta_flow_candles import overlay
    overlay(symbol, interval, rows, result)
    from .delta_flow_metrics import enrich
    enrich(rows, interval, result)
    result.update(rows=rows,coverage="ATM window recentered; uneven activation coverage, full-session signals unqualified" if result.get("coverage_changed") else "Selected ATM strikes; observed since activation only",
                  stale=not result["last"] or time.time()-result["last"]>15)
    minute_rows, mc, mp = [], 0., 0.
    for t,(p,dc,dp) in bars:
        mc += dc
        mp += dp
        minute_rows.append({'time':datetime.fromtimestamp(t, ET).isoformat(), 'price':p, 'call':mc if result['classified'] else None, 'put':mp if result['classified'] else None})
    from .delta_flow_signals import assess
    from .delta_flow_confluence import confluence, compare_forward
    result["assessment"] = confluence(assess(rows, interval, result), rows, interval, result)
    result.update(analytics(minute_rows, result['classified']/max(1,result['seen']), result['stale'] or bool(result['corrections']) or bool(result.get('gap'))))
    if mode=="today":
        from .forward_flow_archive import prior
        try:
            with sqlite3.connect(DB_PATH,timeout=2) as con:
                result["forward_comparison"] = compare_forward(prior(con,symbol,result["day"]),result)
        except Exception:
            result["forward_comparison"] = {"status":"Prior archive unavailable"}
    from .delta_opportunity import decision
    result["opportunity"] = decision(result)
    return result


def recent_net(symbol, now, minutes=5):
    """Read already-collected completed minutes without starting a feed or overlay."""
    end = int(now.timestamp() // 60) * 60
    with LOCK:
        s = STATE.get((symbol, "today", "today"))
        if (not s or s["day"] != str(now.date()) or s.get("gap") or s["corrections"]
                or not s["last"] or not 0 <= now.timestamp()-s["last"] <= 15
                or s["classified"] < 10 or s["classified"] < .7*s["seen"]):
            return None
        values = [c+p for t, (_,c,p) in s["bars"].items() if end-60*minutes <= t < end]
        return sum(values) if values else None

