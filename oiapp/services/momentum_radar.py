"""Opt-in, bounded Radar job. No provider calls on page reads."""
import json
import sqlite3
import threading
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
        CREATE TABLE IF NOT EXISTS radar_manual(id INTEGER PRIMARY KEY, body TEXT);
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
    register(KEY, tick, 15, ready=lambda stamp: session_due(stamp,510))
    from . import etf_execution
    etf_execution.install()
    from . import reversal_monitor
    reversal_monitor.install()


def settings(c):
    row = c.execute("SELECT body FROM radar_settings WHERE id=1").fetchone()
    cfg = {**DEFAULT, **json.loads(row[0])} if row else DEFAULT.copy()
    cfg.setdefault("queries",[cfg["query"]] if cfg["query"] else [])
    return cfg


def configure(body):
    ids = body.get("queries",[body.get("query",0)])
    if not isinstance(ids,list):
        raise ValueError("Expected a list of saved scanners")
    ids = list(dict.fromkeys(int(x) for x in ids if int(x)>0))
    if not ids and body.get("enabled"):
        raise ValueError("Choose at least one scanner")
    cfg = dict(queries=ids, query=ids[0] if ids else 0, watchlist=int(body["watchlist"]),
               interval=int(body["interval"]), minimum=float(body["minimum"]),
               enabled=body.get("enabled") is True, telegram=body.get("telegram") is True)
    cfg.update(liquidity.policy(body))
    if not 15<=cfg["interval"]<=3600 or not 1<=cfg["minimum"]<=10:
        raise ValueError("Invalid interval or R/R")
    with db() as c:
        if ids:
            scanners,_ = selection(c,cfg)
            compile_queries(scanners)
        c.execute("INSERT OR REPLACE INTO radar_settings VALUES(1,?)",(json.dumps(cfg),))
    job_registry.set_enabled(KEY,cfg["enabled"])


def selection(c,cfg):
    scanners = []
    for ident in cfg.get("queries",[cfg.get("query")]):
        row = c.execute("SELECT name,query_text,benchmark FROM scanner_definitions WHERE id=?",(ident,)).fetchone()
        if not row:
            raise ValueError(f"Saved scanner {ident} unavailable")
        scanners.append(row)
    symbols = [r[0] for r in c.execute(
        "SELECT DISTINCT upper(symbol) FROM watchlist_symbols WHERE watchlist_id=? ORDER BY 1",(cfg["watchlist"],))]
    if not scanners or not symbols:
        raise ValueError("Select at least one saved scanner and a nonempty watchlist")
    return scanners,symbols


def compile_queries(scanners):
    from ..scanners import scanner_builder as sb
    groups = {}
    for name,query,benchmark in scanners:
        try:
            root = sb._expand_scan_nodes(sb._parse_query(query), ())
            tfs = set(sb._required_timeframes(root))
            if tfs-{"1d","1w"} or sb._collect_function_periods(root,{"rsrank","rs_rank"}):
                raise ValueError("Use daily/weekly queries without cross-sectional ranks")
            price_only = (sb._price_only_filter(root) or
                          query.strip()==sb.BUILTIN_SCANNER_QUERY_MAP["momentum radar - daily discovery"])
            groups.setdefault((benchmark or "SPY").upper(),[]).append((name,root,tfs,price_only))
        except Exception as exc:
            raise ValueError(f"{name}: {exc}") from exc
    return groups


def discover(cfg, previous, day, manual=False):
    from ..scanners import scanner_builder as sb
    from ..scanners.command_center import SECTORS
    with db() as c:
        scanners,symbols = selection(c,cfg)
    groups = compile_queries(scanners)
    counts = {name:0 for name,_,_ in scanners}
    squeeze = sb._parse_query("SqueezeOn()")
    found, errors = [], []
    evaluated = 0
    # Serial by design. Never enqueue the watchlist on the interactive pool.
    for i,symbol in enumerate(symbols):
        if not manual and i % 25 == 0 and (not job_registry.is_enabled(KEY) or job_registry.is_stop_requested(KEY)):
            raise ValueError("Discovery interrupted")
        try:
            matched = []
            first = None
            atr = None
            for benchmark,queries in groups.items():
                try:
                    context = sb._symbol_ctx(symbol,benchmark,["1d"],defer_flow=True,defer_metadata=True)
                    daily = context["timeframes"]["1d"]["series"]
                    if str(daily["close"].index[-1])[:10]!=previous:
                        raise ValueError("Daily history not current")
                    if atr is None:
                        atr = sb._atr_series(daily["high"],daily["low"],daily["close"],14)
                    snapshot = context["timeframes"]["1d"]
                    context["timeframes"]["1d"] = dict(snapshot,series=dict(daily,atr=atr))
                except Exception as exc:
                    errors.append(f"{symbol} ({benchmark}): {exc}"[:160])
                    continue
                enriched = False
                for name,root,tfs,price_only in queries:
                    try:
                        if "1w" in tfs and "1w" not in context["timeframes"]:
                            context["timeframes"]["1w"] = sb._scan_timeframe_snapshot(symbol,benchmark,"1w")[0]
                        if not price_only and not enriched:
                            sb._enrich_scan_metadata(context)
                            sb._enrich_scan_flow(context)
                            enriched = True
                        hit = sb._eval(root,context)
                        evaluated += 1
                        if hit:
                            matched.append(name)
                            counts[name]+=1
                            if first is None:
                                first = context
                    except Exception as exc:
                        errors.append(f"{symbol} ({name}): {exc}"[:160])
            if not matched:
                continue
            ctx = first
            d = ctx["timeframes"]["1d"]["series"]
            close,hi,lo = d["close"],d["high"],d["low"]
            sector = sb._symbol_sector(symbol)
            etf = sb._SECTOR_ETF_BY_NAME.get(sector) or sb._sector_compare_key(sector)
            if etf not in SECTORS:
                etf = next((k for k,v in SECTORS.items() if v==sector),"")
            x, a = float(close.iloc[-1]), float(d["atr"].iloc[-1])
            tags, rank = discovery_tags(ctx, sb._eval(squeeze,ctx))
            weekly = close.resample("W-FRI").last()
            weekly = weekly[weekly.index.strftime("%Y-%m-%d")<=previous]
            levels = [float(op(v.tail(n))) for n in (1,5,20,60) for op,v in ((max,hi),(min,lo))]
            found.append(dict(symbol=symbol,scanners=matched,close=x,sector=etf,tags=tags,atr=a,levels=levels,
                              daily=1 if x>ctx["ema13"] else -1,weekly=1 if weekly.iloc[-1]>weekly.iloc[-3] else -1,
                              rank=rank))
        except Exception as exc:
            errors.append(f"{symbol}: {exc}"[:160])
    if manual and not evaluated and errors:
        raise ValueError("No scanner could evaluate the watchlist. "+errors[0])
    with db() as c:
        items, rejected = liquidity.screen(c,found,previous,day,cfg)
    return dict(items=items, candidates=found, liquidity_policy=liquidity.policy(cfg), rejected=rejected, matches=len(found), scanned=len(symbols), errors=len(errors), examples=errors[:3],
                scanner_counts=counts, watchlist=cfg["watchlist"])


_BAR_LOCK=threading.Lock()
_BAR_CACHE={}

def live(symbols,now):
    # Both scheduled jobs consume the same completed bars. Keep just one slot.
    with _BAR_LOCK:
        slot=int(now.timestamp())//120
        if slot not in _BAR_CACHE:
            _BAR_CACHE.clear()
            _BAR_CACHE[slot]={}
        cached=_BAR_CACHE[slot]
        missing=set(symbols)-cached.keys()
        if missing:
            cached.update(_live_batch(missing,now))
        return {s:cached[s] for s in symbols if s in cached}


_ETF_WARMUP={}
_execution_names=frozenset(("SPY","QQQ","IWM"))


def execution_symbols(names):
    global _execution_names
    with _BAR_LOCK:
        _execution_names=frozenset(names)
        for warm in _ETF_WARMUP.values():
            for stale in warm.keys()-_execution_names:
                del warm[stale]


_MINUTE_LOCK=threading.Lock()
_MINUTES={}

def minute_batch(symbols,now,period):
    """Share completed-minute downloads between fixed and watchlist jobs."""
    from .yf_session import yf
    with _MINUTE_LOCK:
        slot=int(now.timestamp())//60
        if slot not in _MINUTES:
            _MINUTES.clear()
            _MINUTES[slot]={}
        cache=_MINUTES[slot]
        missing=sorted(s for s in symbols if s not in cache or int(cache[s][0][:-1])<int(period[:-1]))
        if missing:
            data=yf.download(missing,period=period,interval="1m",group_by="ticker",
                             threads=4,auto_adjust=False,progress=False,prepost=False,timeout=8)
            for s in missing:
                if s in data and not data[s].Close.dropna().empty:
                    cache[s]=(period,data[s])
        return {s:cache[s][1] for s in symbols if s in cache}


def _live_batch(symbols,now):
    # Prior session supplies early hourly/15m structure and the volume baseline.
    etfs=set(symbols).intersection(_execution_names)
    if now.date() not in _ETF_WARMUP:
        _ETF_WARMUP.clear()
        _ETF_WARMUP[now.date()]={}
    warm=_ETF_WARMUP[now.date()]
    period = "5d" if now.hour*60+now.minute < 632 or etfs-warm.keys() else "1d"
    batch = minute_batch(symbols,now,period)
    result = {}
    for sym in symbols:
        try:
            result[sym] = engine.bars(batch[sym],now)
            if sym in etfs:
                two,*rest=result[sym]
                if period=="5d":
                    warm[sym]=two.loc[two.index.date<now.date()].tail(850)
                else:
                    result[sym]=(pd.concat([warm[sym].tail(250),two.loc[two.index.date==now.date()]]),*rest)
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
    from .etf_execution import SYMBOLS,KEY as etf_key
    dedicated = job_registry.is_enabled(etf_key) if any(i["symbol"] in SYMBOLS for i in items) else False
    for item in items:
        sym = item["symbol"]
        if dedicated and sym in SYMBOLS:
            states[sym] = {"state":"See ETF execution in Command Center"}
            continue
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


def session_due(stamp, start):
    now = datetime.fromtimestamp(stamp,ET)
    if now.weekday()>=5 or not start<=now.hour*60+now.minute<960:
        return False
    day = str(now.date())
    cal = schedule_for(now.year-1,day)
    return not cal.empty and str(cal.index[-1])[:10]==day and now<cal.market_close.iloc[-1]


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
    if not row or "liquidity_policy" not in saved or saved.get("before_schedule"):
        result = discover(cfg,sessions[1],day)
        result["market_close"] = close.isoformat()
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


def manual_status(c):
    row = c.execute("SELECT body FROM radar_manual WHERE id=1").fetchone()
    return json.loads(row[0]) if row else {}


def _status(c, state, message, **extra):
    data = dict(state=state, message=message, stamp=datetime.now(ET).isoformat(), **extra)
    c.execute("INSERT OR REPLACE INTO radar_manual VALUES(1,?)",(json.dumps(data,allow_nan=False),))


def manual_run(cfg, now):
    """One explicit discovery. Off-hours previews never replace scheduled sessions."""
    today = str(now.date())
    calendar = schedule_for(now.year-1,str(now.date()+timedelta(days=14)))
    upcoming = calendar[calendar.market_close>now]
    if upcoming.empty:
        raise ValueError("NYSE calendar unavailable")
    session = upcoming.iloc[0]
    day = str(upcoming.index[0])[:10]
    sessions = [str(t)[:10] for t in calendar.loc[:day].index[-3:][::-1]]
    result = discover(cfg,sessions[1],day,manual=True)
    stamp = datetime.now(ET)
    if stamp>=session.market_close:
        raise ValueError("Session closed during discovery. Run again for the next session.")
    result.update(discovered_at=stamp.isoformat(), market_close=session.market_close.isoformat(),
                  before_schedule=now.hour*60+now.minute<510)
    items = result["items"]
    live_now = day==today and stamp>=session.market_open+timedelta(minutes=2,seconds=5)
    states = {}
    if items and live_now:
        try:
            states = evaluate(items,stamp,sessions,cfg,session.market_close)
        except Exception as exc:
            states = {item["symbol"]:{"state":"Live data unavailable · "+type(exc).__name__} for item in items}
    summary = f'{result["scanned"]} scanned · {len(items)} shortlisted'
    with db() as c:
        if cfg!=settings(c):
            raise ValueError("Settings changed. Run again.")
        if day!=today:
            result.pop("candidates",None)
            _status(c,"done",summary+" · preview for "+day,preview=result,day=day)
            return
        c.execute("INSERT INTO radar_days VALUES(?,?) ON CONFLICT(day) DO UPDATE SET body=excluded.body",
                  (day,json.dumps(result,allow_nan=False)))
        if states:
            # Do not consume the scheduled notifier's deduplication key.
            c.execute("INSERT INTO radar_frames VALUES(?,?,?)",
                      (day,stamp.isoformat(),json.dumps(states,allow_nan=False)))
        _status(c,"done",summary+(" · checked live" if states else " · discovery only"),day=day)


def start_manual():
    # Acquire before returning HTTP 202. Never enqueue a second run or hold
    # the application database open while a provider is working.
    lock = _SQLITE_CONNECT(str(DB_PATH)+".radar-lock",timeout=0,check_same_thread=False)
    try:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise RuntimeError("Radar is busy. Retry after this check finishes.") from exc
        with db() as c:
            cfg = settings(c)
            selection(c,cfg)
            _status(c,"running","Scanning saved watchlist…")

        def worker():
            try:
                manual_run(cfg,datetime.now(ET))
            except Exception as exc:
                with db() as c:
                    _status(c,"error",str(exc)[:240])
            finally:
                lock.close()

        threading.Thread(target=worker,name="radar-manual",daemon=True).start()
    except Exception:
        lock.close()
        raise


def recommendations(items,states,fresh):
    rows = []
    for item in items:
        symbol = item["symbol"]
        plan = states.get(symbol,{})
        state = plan.get("state","Awaiting live check")
        active = fresh and state=="Active"
        row = dict(symbol=symbol, scanners=item.get("scanners",[]), sector=item.get("sector"), liquidity=item.get("liquidity",{}).get("score"),
                   action="WAIT", reason=state if fresh or not plan else "Expired check")
        if active:
            row.update(action="BUY CALL" if plan["sign"]>0 else "BUY PUT",reason=plan["setup"],
                       trade={k:plan[k] for k in ("option","ask","spot","stop","first","target","rr","estimate","option_rr")})
        rows.append(row)
    return sorted(rows,key=lambda row:row["action"]=="WAIT")
