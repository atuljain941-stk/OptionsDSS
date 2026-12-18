"""Opt-in, bounded Radar job. No provider calls on page reads."""
import json
import sqlite3
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
import pandas as pd
from ..config import DB_PATH, _SQLITE_CONNECT
from . import radar_liquidity as liquidity
from . import alert_outbox, job_registry, radar_engine as engine
from .delta_flow import ET
from .mrt_bars import schedule_for
from .positioning_access import positioning
from .momentum_engine import discovery_tags

KEY = "momentum_radar"
DEFAULT = dict(query=0, watchlist=0, interval=30, minimum=2, **liquidity.DEFAULTS, enabled=False, telegram=False)


@contextmanager
def db():
    with closing(sqlite3.connect(DB_PATH, timeout=5)) as con:
        with con:
            yield con


def install():
    alert_outbox._ensure_table()
    with db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS radar_settings(id INTEGER PRIMARY KEY, body TEXT);
        CREATE TABLE IF NOT EXISTS radar_days(day TEXT PRIMARY KEY, body TEXT);
        CREATE TABLE IF NOT EXISTS radar_frames(day TEXT, stamp TEXT, body TEXT, PRIMARY KEY(day,stamp));
        CREATE TABLE IF NOT EXISTS radar_alerts(day TEXT, symbol TEXT, sign INTEGER, setup TEXT,
          stamp TEXT, body TEXT, outbox INTEGER, PRIMARY KEY(day,symbol,sign,setup));
        """)
    if job_registry._get_state_row(KEY) is None:
        job_registry.set_enabled(KEY, False)
    job_registry.register_job(KEY, "Momentum Radar", "08:30 ET discovery and completed candle monitoring",
                              "interval", {"interval_min": .25}, group="Scanners", run_now_fn=tick, editable=False)
    from .unified_scheduler import register
    register(KEY, tick, 15)


def settings(c):
    row = c.execute("SELECT body FROM radar_settings WHERE id=1").fetchone()
    return {**DEFAULT, **json.loads(row[0])} if row else DEFAULT.copy()


def configure(body):
    cfg = dict(query=int(body["query"]), watchlist=int(body["watchlist"]),
               interval=int(body["interval"]), minimum=float(body["minimum"]),
               enabled=body.get("enabled") is True, telegram=body.get("telegram") is True)
    cfg.update(liquidity.policy(body))
    if not 15<=cfg["interval"]<=3600 or not 1<=cfg["minimum"]<=10:
        raise ValueError("Invalid interval or R/R")
    with db() as c:
        if cfg["enabled"]:
            selection(c,cfg)
        c.execute("INSERT OR REPLACE INTO radar_settings VALUES(1,?)",(json.dumps(cfg),))
    job_registry.set_enabled(KEY,cfg["enabled"])


def selection(c,cfg):
    row = c.execute("SELECT query_text,benchmark FROM scanner_definitions WHERE id=?",(cfg["query"],)).fetchone()
    symbols = [r[0].upper() for r in c.execute(
        "SELECT DISTINCT symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol",(cfg["watchlist"],))]
    if not row or not symbols:
        raise ValueError("Select a saved query and nonempty watchlist")
    return row[0], row[1] or "SPY", symbols


def discover(cfg, previous, day):
    from ..scanners import scanner_builder as sb
    from ..scanners.command_center import SECTORS
    with db() as c:
        query, benchmark, symbols = selection(c,cfg)
    root = sb._expand_scan_nodes(sb._parse_query(query), ())
    tfs = sb._required_timeframes(root)
    if set(tfs)-{"1d","1w"} or sb._collect_function_periods(root,{"rsrank","rs_rank"}):
        raise ValueError("Use a daily/weekly query without cross-sectional ranks")
    calls = sb._collect_function_nodes(root, {"squeezeon","squeeze_on","ttmsqueeze"})
    squeeze = next((node for node in calls if not node.args),None) or sb._parse_query("SqueezeOn()")
    price_only = sb._price_only_filter(root) or query.strip() == sb.BUILTIN_SCANNER_QUERY_MAP["momentum radar - daily discovery"]
    found, errors = [], []
    # Serial by design. Never enqueue the watchlist on the interactive pool.
    for i,symbol in enumerate(symbols):
        if i % 25 == 0 and (not job_registry.is_enabled(KEY) or job_registry.is_stop_requested(KEY)):
            raise ValueError("Discovery interrupted")
        try:
            ctx = sb._symbol_ctx(symbol,benchmark,tfs,defer_flow=True,defer_metadata=True)
            d = ctx["timeframes"]["1d"]["series"]
            close, hi, lo = d["close"],d["high"],d["low"]
            if str(close.index[-1])[:10] != previous:
                raise ValueError("Daily history not current")
            d = dict(d,atr=sb._atr_series(hi,lo,close,14))
            ctx["timeframes"]["1d"] = dict(ctx["timeframes"]["1d"],series=d)
            if not price_only:
                sb._enrich_scan_metadata(ctx)
                sb._enrich_scan_flow(ctx)
            if not sb._eval(root,ctx):
                continue
            sector = sb._symbol_sector(symbol)
            etf = sb._SECTOR_ETF_BY_NAME.get(sector) or sb._sector_compare_key(sector)
            if etf not in SECTORS:
                etf = next((k for k,v in SECTORS.items() if v==sector),"")
            x, a = float(close.iloc[-1]), float(d["atr"].iloc[-1])
            tags, rank = discovery_tags(ctx, sb._eval(squeeze,ctx))
            weekly = close.resample("W-FRI").last()
            weekly = weekly[weekly.index.strftime("%Y-%m-%d")<=previous]
            levels = [float(op(v.tail(n))) for n in (1,5,20,60) for op,v in ((max,hi),(min,lo))]
            found.append(dict(symbol=symbol,close=x,sector=etf,tags=tags,atr=a,levels=levels,
                              daily=1 if x>ctx["ema13"] else -1,weekly=1 if weekly.iloc[-1]>weekly.iloc[-3] else -1,
                              rank=rank))
        except Exception as exc:
            errors.append(f"{symbol}: {exc}"[:160])
    with db() as c:
        items, rejected = liquidity.screen(c,found,previous,day,cfg)
    return dict(items=items, candidates=found, liquidity_policy=liquidity.policy(cfg), rejected=rejected, matches=len(found), scanned=len(symbols), errors=len(errors), examples=errors[:3],
                query=query, watchlist=cfg["watchlist"])


def live(symbols,now):
    from .yf_session import yf
    # Prior session supplies early hourly/15m structure and the volume baseline.
    period = "5d" if now.hour*60+now.minute < 632 else "1d"
    batch = yf.download(sorted(symbols), period=period, interval="1m", group_by="ticker",
                        threads=4, auto_adjust=False, progress=False, prepost=False, timeout=8)
    result = {}
    for sym in symbols:
        try:
            result[sym] = engine.bars(batch[sym],now)
        except (KeyError,IndexError,ValueError,TypeError):
            continue
    return result


def shortlist(c, plan, now, sessions, cfg):
    symbol = plan["symbol"]
    for expiry, eligible in list(plan["qualified_strikes"].items())[:4]:
        dte = (datetime.fromisoformat(expiry).date()-now.date()).days
        if not cfg["dte_min"]<=dte<=cfg["dte_max"]:
            continue
        p = positioning(c,symbol,expiry,plan["entry"],lookback=1)
        if not p or (str(p["fetch_ts"])[:10],str(p["prior_fetch"])[:10]) not in zip(sessions,sessions[1:]):
            continue
        try:
            candidate = plan.copy()
            engine.support(candidate,p,sessions[1],sessions[0],cfg["minimum"])
        except ValueError:
            continue
        kind = "c" if plan["sign"]>0 else "p"
        strikes = sorted([r["strike"] for r in p["rows"] if r["kind"]==kind and r["oi"]>=cfg["strike_oi"]
                          and r["strike"] in eligible[kind]
                          and 0<plan["sign"]*(r["strike"]/plan["entry"]-1)<=.030000001],
                         key=lambda k:abs(k-plan["entry"]))[:5]
        if strikes:
            plan.update(candidate)
            plan.pop("qualified_strikes")
            return symbol,expiry,strikes
    raise ValueError("No fresh supportive OI/GEX or liquid strikes")


def evaluate(items,now,sessions,cfg,close):
    from .delta_flow_live import recent_net
    market_delta = recent_net("SPY",now)
    symbols = {r[k] for r in items for k in ("symbol","sector") if r[k]} | {"SPY"}
    data = live(symbols,now)
    states, pending = {}, []
    for item in items:
        sym = item["symbol"]
        try:
            plan = engine.signal(item,data[sym],data["SPY"][3],data[item["sector"]][3],cfg["minimum"])
            if market_delta is not None and plan["sign"]*market_delta < 0:
                raise ValueError("Opposing SPY delta flow")
            plan["market_delta"] = market_delta
            plan["qualified_strikes"] = item["liquidity"]["qualified"]
            pending.append(plan)
            states[sym] = {"state":"Live batch capacity"}
        except (KeyError,IndexError):
            states[sym] = {"state":"Missing live bars or sector"}
        except ValueError as e:
            states[sym] = {"state":str(e)}
    requests = {}
    with db() as c:
        for p in sorted(pending,key=lambda p:p["score"],reverse=True):
            if len(requests)>=5:
                break
            sym = p["symbol"]
            try:
                requests[sym] = shortlist(c,p,now,sessions,cfg)
                states[sym] = p
            except Exception as exc:
                states[sym] = {"state":str(exc)[:150]}
    if requests:
        try:
            from .mrt_live import validate
            tape = validate(list(requests.values()), seconds=12, liquidity=True)
        except Exception as exc:
            for sym in requests:
                states[sym] = dict(states[sym],state="DXLink unavailable: "+type(exc).__name__)
            return states
        stamp = datetime.now(ET)
        for sym,(_,expiry,strikes) in requests.items():
            try:
                if stamp >= close or (stamp-now).total_seconds()>90:
                    raise ValueError("Expired signal")
                trade = engine.contract(states[sym],tape.get(sym,{}),strikes,expiry,stamp,cfg["minimum"],cfg)
                states[sym] = dict(trade,state="Active")
            except ValueError as exc:
                states[sym] = dict(states[sym],state=str(exc))
    return states


def record(c, day, now, states, telegram):
    stamp = now.isoformat()
    c.execute("INSERT INTO radar_frames VALUES(?,?,?)",(day,stamp,json.dumps(states,allow_nan=False)))
    for sym,p in states.items():
        if p["state"]!="Active":
            continue
        key = (day,sym,p["sign"],p["setup"])
        cur = c.execute("INSERT OR IGNORE INTO radar_alerts VALUES(?,?,?,?,?,?,NULL)",
                        (*key,stamp,json.dumps(p)))
        if cur.rowcount and telegram:
            oid = alert_outbox.enqueue_in_transaction(c,engine.message(p),KEY,{"expires":now.timestamp()+120})
            c.execute("UPDATE radar_alerts SET outbox=? WHERE day=? AND symbol=? AND sign=? AND setup=?",
                      (oid,*key))


def tick():
    if not job_registry.is_enabled(KEY):
        return
    # Separate, OS-released SQLite lock. Never lock the application DB during I/O.
    with closing(_SQLITE_CONNECT(str(DB_PATH)+".radar-lock",timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            return
        return run(datetime.now(ET))


def run(now):
    day = str(now.date())
    with db() as c:
        cfg = settings(c)
        if not cfg["enabled"] or not 510<=now.hour*60+now.minute<960:
            return
        schedule = schedule_for(now.year-1,day)
        if schedule.empty or str(schedule.index[-1])[:10]!=day:
            return
        sessions = [str(t)[:10] for t in schedule.index[-3:][::-1]]
        close = schedule.market_close.iloc[-1]
        if now>=close:
            return
        row = c.execute("SELECT body FROM radar_days WHERE day=?",(day,)).fetchone()
        last = c.execute("SELECT MAX(stamp) FROM radar_frames WHERE day=?",(day,)).fetchone()[0]
    saved = json.loads(row[0]) if row else {}
    # Upgrade legacy sessions once. Explicit policy changes re-screen saved
    # matches where possible; no universe scan on ordinary monitoring ticks.
    if not row or "liquidity_policy" not in saved:
        result = discover(cfg,sessions[1],day)
        with db() as c:
            if settings(c)!=cfg or not job_registry.is_enabled(KEY):
                return
            c.execute("INSERT INTO radar_days VALUES(?,?) ON CONFLICT(day) DO UPDATE SET body=excluded.body",(day,json.dumps(result,allow_nan=False)))
        return {"discovered":len(result["items"])}
    items = saved["items"]
    if saved["liquidity_policy"] != liquidity.policy(cfg):
        with db() as c:
            items, rejected = liquidity.screen(c,saved["candidates"],sessions[1],day,cfg)
            saved.update(items=items,liquidity_policy=liquidity.policy(cfg))
            saved["rejected"] = rejected
            c.execute("UPDATE radar_days SET body=? WHERE day=?",(json.dumps(saved),day))
    if not items or now<schedule.market_open.iloc[-1]+timedelta(minutes=2,seconds=5):
        return
    if last:
        prior = datetime.fromisoformat(last)
        if (now-prior).total_seconds()<cfg["interval"] or int(now.timestamp())//120==int(prior.timestamp())//120:
            return
    # Allow providers a few seconds to finalize the last minute.
    if now.timestamp()%120 < 5:
        return
    states = evaluate(items,now,sessions,cfg,close)
    with db() as c:
        if settings(c)==cfg and job_registry.is_enabled(KEY):
            record(c,day,now,states,cfg["telegram"])
