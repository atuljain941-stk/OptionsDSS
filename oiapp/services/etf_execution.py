"""Up to three configurable instruments. One decision per completed 2m bar, independent of discovery."""
from contextlib import closing
from datetime import datetime, timedelta
import json
import re
import math
from . import execution_futures as futures
import sqlite3

import pandas as pd

from . import etf_pullback as pullback
from . import momentum_radar as radar, radar_engine as engine, alert_outbox, job_registry
from .delta_flow import ET, number
from .market_data_access import history
from .mrt_bars import schedule_for
from .technical_access import technical_series

KEY = "etf_execution"
SYMBOLS = ("SPY","QQQ","IWM")


FUTURES = futures.ROOTS


def selections(raw):
    if not isinstance(raw,(list,tuple)) or not 1<=len(raw)<=3:
        raise ValueError("Choose one to three symbols")
    result=[]
    for value in raw:
        if not isinstance(value,str):
            raise ValueError("Enter a ticker")
        symbol=value.strip().upper()
        alias=re.fullmatch(r"/?([A-Z0-9]+?)1?!",symbol)
        if alias:
            symbol="/"+alias[1]
        if symbol.endswith("=F"):
            symbol="/"+symbol[:-2]
        if symbol not in FUTURES and not re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?",symbol):
            raise ValueError("Use a US ticker or a supported futures root such as /ES, /MGC or /MBT")
        if symbol in result:
            raise ValueError("Choose different symbols")
        result.append(symbol)
    return result


def selected(c):
    row=c.execute("SELECT symbols FROM etf_instruments WHERE id=1").fetchone()
    return selections(json.loads(row[0]) if row else SYMBOLS)


def universe(symbols):
    return (set(symbols)-FUTURES.keys())|{futures.benchmark(s) for s in symbols}|{FUTURES[s][0] for s in symbols if s in FUTURES}


def proxy_plan(plan,frames):
    """Apply the existing equity option gates in proxy units, never mix price scales."""
    proxy,_=FUTURES[plan["symbol"]]
    if proxy not in frames or frames[proxy][0].index[-1]!=pd.Timestamp(plan["bar"]):
        raise ValueError("Missing synchronized "+proxy+" proxy candle")
    ratio=float(frames[proxy][0].Close.iloc[-1])/plan["entry"]
    if not math.isfinite(ratio) or ratio<=0:
        raise ValueError("Invalid proxy price")
    scaled=dict(plan,symbol=proxy)
    for key in ("entry","stop","target","level"):
        scaled[key]=plan[key]*ratio
    return scaled,ratio


def future_trade(native,confirmed,ratio,minimum):
    sym=native["symbol"]
    proxy,tick=FUTURES[sym]
    sign=native["sign"]
    # Round the stop away from entry and the proxy-limited target toward entry.
    align=math.floor if sign>0 else math.ceil
    snap=lambda value: round(align(round(value/tick,8))*tick,8)
    stop=snap(native["stop"])
    target=snap(confirmed["target"]/ratio)
    spot=native["entry"]
    risk=sign*(spot-stop)
    if risk<=0 or sign*(target-spot)<minimum*risk:
        raise ValueError("Insufficient room after futures tick rounding")
    return dict(native,spot=spot,stop=stop,target=target,first=spot+sign*risk,
                rr=round(sign*(target-spot)/risk,2),future=True,proxy=proxy,
                option="Long future" if sign>0 else "Short future",
                build=confirmed["build"],unwind=confirmed["unwind"],walls=confirmed["walls"],delta=confirmed["delta"])


def install():
    with radar.db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS etf_instruments (id INTEGER PRIMARY KEY, symbols TEXT);
        CREATE TABLE IF NOT EXISTS etf_strategy (id INTEGER PRIMARY KEY, mode TEXT);
        CREATE TABLE IF NOT EXISTS etf_preferences (id INTEGER PRIMARY KEY, telegram INTEGER, revision INTEGER);
        CREATE TABLE IF NOT EXISTS etf_decisions (
            day TEXT, bucket INTEGER, stamp TEXT, body TEXT, PRIMARY KEY(day,bucket));
        CREATE TABLE IF NOT EXISTS etf_notifications (
            day TEXT, symbol TEXT, token TEXT, stamp TEXT, outbox INTEGER,
            PRIMARY KEY(day,symbol,token));
        """)
    if job_registry._get_state_row(KEY) is None:
        job_registry.set_enabled(KEY,False)
    job_registry.register_job(KEY,"ETF execution","Up to three symbols · completed 2m",
                              "interval",{"interval_min":.25},group="Scanners",run_now_fn=tick,editable=False)
    from .unified_scheduler import register
    register(KEY,tick,15,ready=ready)


_completed_bucket = None


def ready(stamp):
    now = datetime.fromtimestamp(stamp,ET)
    if now.weekday()>=5 or not 572<=now.hour*60+now.minute<960 or stamp%120<5 or int(stamp)//120==_completed_bucket:
        return False
    day=str(now.date())
    cal=schedule_for(now.year-1,day)
    return not cal.empty and str(cal.index[-1].date())==day and now<cal.market_close.iloc[-1]


def preferences(c):
    row = c.execute("SELECT telegram,revision FROM etf_preferences WHERE id=1").fetchone()
    rows=job_registry.scheduler_rows(KEY)
    state=rows.get(KEY)
    paused=job_registry._GLOBAL_PAUSE_KEY not in rows or bool(rows[job_registry._GLOBAL_PAUSE_KEY]["enabled"])
    mode=c.execute("SELECT mode FROM etf_strategy WHERE id=1").fetchone()
    return dict(symbols=selected(c),mode=mode[0] if mode else "classic",selected=bool(state and state["enabled"]),paused=paused,etf_only=job_registry.paused_etf(rows),enabled=job_registry.enabled_from_rows(KEY,rows),telegram=bool(row and row[0]),revision=row[1] if row else 0)


def configure(body):
    if not isinstance(body,dict) or any(type(body.get(k)) is not bool for k in ("enabled","telegram")):
        raise ValueError("Choose monitoring and Telegram settings")
    if type(body.get("etf_only",False)) is not bool:
        raise ValueError("Invalid ETF exception")
    if body.get("mode","classic") not in ("classic","pullback"):
        raise ValueError("Invalid ETF strategy")
    with radar.db() as c:
        if "symbols" in body:
            names=selections(body["symbols"])
            c.execute("INSERT OR REPLACE INTO etf_instruments VALUES(1,?)",(json.dumps(names),))
        if "mode" in body:
            c.execute("INSERT OR REPLACE INTO etf_strategy VALUES(1,?)",(body["mode"],))
        c.execute("""INSERT INTO etf_preferences VALUES(1,?,1)
                     ON CONFLICT(id) DO UPDATE SET telegram=excluded.telegram,revision=revision+1""",
                  (int(body["telegram"] and body["enabled"]),))
        c.execute("UPDATE alert_outbox SET status='failed',error='ETF settings changed' WHERE source=? AND status='pending'",(KEY,))
        job_registry.set_etf_switch(c,body["enabled"],body.get("etf_only",False))


def view(now):
    day = str(now.date())
    with radar.db() as c:
        cfg = preferences(c)
        row = c.execute("SELECT stamp,body FROM etf_decisions WHERE day=? ORDER BY bucket DESC LIMIT 1",(day,)).fetchone()
        alerts = [dict(symbol=s,status=status,stamp=stamp,message=msg,sent=sent) for s,status,stamp,msg,sent in c.execute(
            """SELECT a.symbol,o.status,a.stamp,o.message,o.sent_at FROM etf_notifications a
               JOIN alert_outbox o ON o.id=a.outbox WHERE a.day=? ORDER BY a.outbox DESC LIMIT 15""",(day,))]
    data = json.loads(row[1]) if row else {}
    current = cfg["enabled"] and data.get("revision")==cfg["revision"]
    rows = []
    for sym in cfg["symbols"]:
        r = data.get("rows",{}).get(sym,{})
        metrics=r.get("rsidiff90",{}) if current else {}
        if current and r.get("state")=="Entry" and r["expires"]<=now.timestamp()<r["expires"]+130:
            r=dict(state="Tracking",reason="Entry expired · no chase",tracking=r["tracking"],expires=r["expires"]+130)
        if not current or now.timestamp()>=r.get("expires",0):
            r = dict(state="Waiting" if cfg["enabled"] else "Off",
                     reason="Awaiting fresh completed bars" if cfg["enabled"] else "Monitoring disabled")
        if sym in FUTURES:
            r=dict(r,proxy=FUTURES[sym][0])
        rows.append(dict(r,symbol=sym,rsidiff90=metrics))
    return dict(**cfg,rows=rows,alerts=alerts,stamp=row[0] if row else None,now=now.timestamp())


def context(sym,previous,replay=False,daily=None):
    if sym not in FUTURES:
        daily = history(sym,"1d")
    elif daily is None:
        raise ValueError("tastytrade daily history unavailable")
    if (replay or sym in FUTURES) and daily is not None:
        daily=daily.loc[daily.index.strftime("%Y-%m-%d")<=previous]
    if daily is None or len(daily)<60 or str(daily.index[-1].date())!=previous:
        raise ValueError("Prior session history unavailable")
    series,atr = technical_series(daily,"1d")
    a = number(atr.iloc[-1])
    if not a or a<=0:
        raise ValueError("ATR unavailable")
    weekly = daily.Close.resample("W-FRI").last()
    weekly = weekly[weekly.index.strftime("%Y-%m-%d")<=previous]
    levels = {}
    for n in (1,5,20,60):
        levels[f"{n}d high"] = float(daily.High.tail(n).max())
        levels[f"{n}d low"] = float(daily.Low.tail(n).min())
    x = float(daily.Close.iloc[-1])
    item = dict(symbol=sym,close=x,levels=list(levels.values()),sources=levels,atr=a,
                daily=1 if x>series["ema13"].iloc[-1] else -1,
                weekly=1 if weekly.iloc[-1]>weekly.iloc[-3] else -1,sector=sym,rank=0)
    return item


def assess(item,data,market,minimum):
    two,q,h,change = data
    last = two.iloc[-1]
    x,a = float(last.Close),item["atr"]
    today = two.loc[two.index.date==two.index[-1].date()]
    q = q[q.index+pd.Timedelta(minutes=15)<=two.index[-1]]
    h = h[h.index+pd.Timedelta(hours=1)<=two.index[-1]]
    levels = dict(item["sources"])
    opening = q[q.index.date==two.index[-1].date()]
    if len(opening):
        levels.update({"OR high":float(opening.High.iloc[0]),"OR low":float(opening.Low.iloc[0])})
    for label,frame in (("15m",q),("1h",h)):
        if len(frame):
            levels[label+" high"] = float(frame.High.iloc[-1])
            levels[label+" low"] = float(frame.Low.iloc[-1])
    nearby = lambda side: min((v for v in levels.values() if side*(v-x)>0),key=lambda v:abs(x-v),default=None)
    r = dict(symbol=item["symbol"],state="Wait",price=x,change=100*change,market=100*market,
             support=nearby(-1),resistance=nearby(1),daily=item["daily"],weekly=item["weekly"],
             rsi=item.get("rsi"),rsi_bar=item.get("rsi_bar"),reason="Between levels")
    for key,f in (("quarter",q),("hour",h)):
        if len(f):
            r[key] = 1 if f.Close.iloc[-1]>f.Open.iloc[-1] else -1
    # Prior range extremes and opening range anchor setups. A single recent
    # candle alone should not generate a proximity alert every two minutes.
    anchors = {k:v for k,v in levels.items() if k in item["sources"] or k.startswith("OR")}
    name,level = min(anchors.items(),key=lambda pair:abs(pair[1]-x))
    evidence = [k for k,v in levels.items() if abs(v-level)<=.03*a]
    r.update(anchor=level,evidence=evidence)
    if abs(x-level)<=.12*a:
        r.update(state="Watch",reason="Near "+name+" · wait for reaction")
    if len(today)<4 or not len(q) or not len(h):
        r["reason"]="Building intraday structure"
        return r,None
    prev = today.iloc[-4:-1]
    sign = 1 if last.Close>last.Open else -1
    side = 1 if name.endswith("high") else -1
    crossed = side*(x-level)>0
    touched = today.High.tail(4).max()>=level if side>0 else today.Low.tail(4).min()<=level
    if not touched or abs(x-level)>.22*a or sign!=(side if crossed else -side) or last.Close==last.Open:
        return r,None
    sweep = (prev.High.max()>level if side>0 else prev.Low.min()<level)
    setup = "Breakout continuation" if crossed else "Failed break" if sweep else ("Resistance rejection" if side>0 else "Support bounce")
    trigger = float(prev.High.max() if sign>0 else prev.Low.min())
    invalid = min(prev.Low.min(),last.Low) if sign>0 else max(prev.High.max(),last.High)
    r.update(state="Armed",sign=sign,setup=setup,trigger=trigger,invalid=float(invalid),reason="Awaiting volume and structure")
    try:
        plan = engine.signal(dict(item,levels=list(levels.values())),data,market,change,minimum)
        if crossed and plan["setup"]!="Continuation BOS":
            raise ValueError("Break lacks trend alignment")
        plan.update(setup=setup)
        r.update(trigger=plan["level"],reason="Checking options and positioning")
        return r,plan
    except ValueError as exc:
        r["reason"]=str(exc)
        if sign*(x-trigger)>0 or r["reason"]=="Regime or relative strength":
            r["state"]="Wait"
        return r,None


def follow(prior,bars):
    """Track a hypothetical plan, never assume an order filled or a target filled."""
    original = prior.get("tracking")
    if not original or original.get("done"):
        return None
    track = dict(original)
    # Only bars starting AFTER publication can prove the level was touched.
    future = bars[bars.index>=pd.Timestamp(track["published"])]
    sign = track["sign"]
    for candle in future.itertuples():
        end = candle.Index.isoformat()
        if end<=track["checked"]:
            continue
        high,low = (candle.High,candle.Low) if sign>0 else (candle.Low,candle.High)
        stopped = sign*(low-track["stop"])<=0
        first = sign*(high-track["first"])>=0
        final = sign*(high-track["target"])>=0
        track["checked"]=end
        if stopped and (final or (first and not track.get("t1"))):
            track.update(status="Both levels touched · order unknown",done=True)
        elif stopped:
            track.update(status="Invalidation touched",done=True)
        elif final:
            track.update(status="T2 touched",done=True,t1=True)
        elif first:
            track.update(status="T1 touched · monitoring T2",t1=True)
        if track.get("done"):
            break
    return track


def tracking(trade,stamp):
    return dict({k:trade[k] for k in ("spot","sign","stop","first","target","option")},
                status="Monitoring original plan",published=stamp.isoformat(),checked=stamp.isoformat())


def evaluate(now,sessions,close,cfg,prior):
    from .delta_flow_live import recent_net
    from .mrt_live import validate
    symbols=cfg.get("symbols",SYMBOLS)
    radar.execution_symbols(universe(symbols))
    try:
        data = radar.live(universe(symbols),now)
    except Exception:
        data = {}
    strategy=cfg.get("mode")=="pullback"
    equities=[s for s in symbols if s not in FUTURES]
    bases=pullback.seeds(equities,*sessions[:2]) if strategy and equities else {}
    snapshots=futures.load(symbols,now)
    rows,plans,requests = {},{},[]

    native={}
    for sym in symbols:
        try:
            if sym in FUTURES:
                snapshot=snapshots.get(sym)
                if not snapshot or "1m" not in snapshot:
                    raise ValueError("No tastytrade futures candles · check CME access")
                if prior.get(sym,{}).get("tracking") and not prior[sym]["tracking"].get("done") and prior[sym].get("contract")!=snapshot["contract"]:
                    raise ValueError("Futures contract changed · review previous plan")
                minutes=snapshot["1m"]
                try:
                    data[sym]=engine.bars(minutes,now)
                except ValueError:
                    raise ValueError("No fresh 2m bar · last minute "+minutes.index[-1].strftime("%m-%d %H:%M ET"))
                if strategy and "15m" in snapshot:
                    bases[sym]=pullback.seed(snapshot["15m"],*sessions[:2],schedule_for(now.year-1,sessions[0]))
            if sym not in data:
                raise ValueError("Missing current bars")
            before=prior.get(sym,{})
            two,q,_,_=data[sym]
            if "card_inputs" in cfg:
                cfg["card_inputs"][sym]=(data[sym],snapshots.get(sym,{}))
            if strategy:
                if sym not in bases:
                    raise ValueError("Missing premarket range or prior 15m history")
                frames=pullback.features(two,q,bases[sym])
                original=before.get("tracking")
                track=pullback.follow(original,frames[0]) if original and not original.get("done") else None
            else:
                track=follow(before,two)
            if track:
                rows[sym]=dict(symbol=sym,state="Review" if track.get("done") else "Tracking",tracking=track,
                               reason=track["status"],price=float(data[sym][0].Close.iloc[-1]))
                continue
            reference=futures.benchmark(sym)
            if reference not in data:
                raise ValueError("Missing "+reference+" market reference")
            item = context(sym,sessions[1],daily=snapshot.get("1d")) if sym in FUTURES else context(sym,sessions[1])
            if strategy:
                row,plan=pullback.assess(item,frames,data[reference][3],cfg["minimum"])
            else:
                row,plan=assess(item,data[sym],data[reference][3],cfg["minimum"])
            row["benchmark"]=reference
            rows[sym]=row
            if not plan:
                continue
            row["state"]="Wait"
            if sym in FUTURES:
                original=plan
                plan,ratio=proxy_plan(original,data)
                native[sym]=(original,ratio)
                item=dict(item,symbol=plan["symbol"],close=plan["entry"])
            flow = recent_net(plan["symbol"],now)
            if flow is not None and flow*plan["sign"]<=0:
                raise ValueError("Opposing rolling delta")
            with radar.db() as c:
                passed,rejected = radar.liquidity.screen(c,[item],sessions[1],sessions[0],cfg)
                if not passed:
                    raise ValueError(next(iter(rejected),"Liquidity unavailable"))
                plan["qualified_strikes"]=passed[0]["liquidity"]["qualified"]
                req=radar.shortlist(c,plan,now,sessions,cfg)
                previous=next((q for q in requests if q[0]==req[0]),None)
                if previous:
                    if previous[1]!=req[1]:
                        raise ValueError("Proxy expiry conflict")
                    previous[2].extend(k for k in req[2] if k not in previous[2])
                else:
                    requests.append((req[0],req[1],list(req[2])))
                plans[sym]=(plan,req)
        except Exception as exc:
            if prior.get(sym,{}).get("tracking") and not prior[sym]["tracking"].get("done"):
                rows[sym]=dict(tracking=prior[sym]["tracking"])
            rows.setdefault(sym,{}).update(state="Wait",reason=str(exc)[:96] if isinstance(exc,ValueError) else "Unavailable · "+type(exc).__name__)
    if requests:
        try:
            tape=validate(requests,seconds=12,liquidity=True)
        except Exception:
            tape={}
        stamp=datetime.now(ET)
        for sym,(p,(underlying,expiry,strikes)) in plans.items():
            try:
                bar_end=datetime.fromisoformat(p["bar"])+timedelta(minutes=2)
                if stamp>=close or not 0<=(stamp-bar_end).total_seconds()<=60:
                    raise ValueError("Late confirmation")
                trade=engine.contract(p,tape.get(underlying,{}),strikes,expiry,stamp,cfg["minimum"],cfg)
                if sym in native:
                    p,ratio=native[sym]
                    trade=future_trade(p,trade,ratio,cfg["minimum"])
                    trade["contract"]=snapshots[sym]["contract"]
                    trade["option"]+=" "+trade["contract"]
                tr=tracking(trade,stamp)
                if strategy:
                    tr.update(levels=p["levels"],original_target=trade["target"],zones=rows[sym]["zones"])
                rows[sym].update(state="Entry",trade=trade,tracking=tr,reason="Confirmed",lag=round((stamp-bar_end).total_seconds(),1),
                                 expires=min(close.timestamp(),stamp.timestamp()+30))
            except (ValueError,KeyError,TypeError) as exc:
                rows[sym]["reason"]=str(exc)[:96]
    for sym,row in rows.items():
        if sym in FUTURES:
            contract=snapshots.get(sym,{}).get("contract")
            if row.get("tracking"):
                contract=prior.get(sym,{}).get("contract") if row["reason"].startswith("Futures contract changed") else contract
            row.update(proxy=FUTURES[sym][0],contract=contract or prior.get(sym,{}).get("contract"))
        row.setdefault("expires",min(close.timestamp(),(int(now.timestamp())//120+1)*120+5))
    return rows


def notice(row,prior):
    sym,state=row["symbol"],row["state"]
    if state=="Review" and row["tracking"].get("done"):
        tr=row["tracking"]
        if prior.get("tracking",{}).get("done"):
            return None,None
        reason=tr["status"].removeprefix("Exit · ")
        return "Exit",f'EXIT · {sym} {tr["option"]} · {reason} · stop {tr.get("trail",tr["stop"]):.2f} · target {tr["target"]:.2f}'
    if state=="Entry":
        t=row["trade"]
        if t.get("future"):
            return "Entry",f'ENTRY · {sym} {t["option"]} · 2m close {t["spot"]:.2f} · SL {t["stop"]:.2f} · T1 {t["first"]:.2f} T2 {t["target"]:.2f} · {t["rr"]}R · {t["proxy"]} proxy · expires '+datetime.fromtimestamp(row["expires"],ET).strftime("%H:%M:%S ET")
        return "Entry","ENTRY · "+engine.message(row["trade"])+" | expires "+datetime.fromtimestamp(row["expires"],ET).strftime("%H:%M:%S ET")
    return None,None


def record(c,now,rows,cfg):
    day=str(now.date())
    prev=c.execute("SELECT body FROM etf_decisions WHERE day=? ORDER BY bucket DESC LIMIT 1",(day,)).fetchone()
    prior=json.loads(prev[0]) if prev else {}
    if prior.get("revision")!=cfg["revision"]:
        prior={}
    stamp=now.isoformat()
    saved=c.execute("INSERT OR IGNORE INTO etf_decisions VALUES(?,?,?,?)",
                    (day,int(now.timestamp())//120,stamp,json.dumps(dict(revision=cfg["revision"],rows=rows),allow_nan=False)))
    if not saved.rowcount or not cfg["telegram"]:
        return
    for sym,row in rows.items():
        old=prior.get("rows",{}).get(sym,{})
        stage,msg=notice(dict(row,symbol=sym),old)
        if not msg:
            continue
        token=f'{stage}:{row["tracking"]["published"]}'
        if c.execute("INSERT OR IGNORE INTO etf_notifications VALUES(?,?,?,?,NULL)",(day,sym,token,stamp)).rowcount:
            oid=alert_outbox.enqueue_in_transaction(c,msg,KEY,{"expires":row["expires"],"event":stage})
            c.execute("UPDATE etf_notifications SET outbox=? WHERE day=? AND symbol=? AND token=?",(oid,day,sym,token))


def tick():
    global _completed_bucket
    if not job_registry.is_enabled(KEY):
        return
    with closing(radar._SQLITE_CONNECT(str(radar.DB_PATH)+".etf-lock",timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            return
        now=datetime.now(ET)
        if now.weekday()>=5 or not 572<=now.hour*60+now.minute<960 or now.timestamp()%120<5:
            return
        day=str(now.date())
        cal=schedule_for(now.year-1,day)
        if cal.empty or str(cal.index[-1].date())!=day or now>=cal.market_close.iloc[-1]:
            return
        with radar.db() as c:
            if c.execute("SELECT 1 FROM etf_decisions WHERE day=? AND bucket=?",(day,int(now.timestamp())//120)).fetchone():
                _completed_bucket=int(now.timestamp())//120
                return
            cfg=preferences(c)
            last=c.execute("SELECT body FROM etf_decisions WHERE day=? ORDER BY bucket DESC LIMIT 1",(day,)).fetchone()
            prior=json.loads(last[0]) if last else {}
            policy=radar.settings(c)
            policy["symbols"]=cfg["symbols"]
            policy["mode"]=cfg["mode"]
            policy["minimum"]=max(2,policy["minimum"])
        sessions=[str(t.date()) for t in cal.index[-3:][::-1]]
        radar.execution_symbols(universe(cfg["symbols"]))
        # A provider may still be finalizing the minute. Retry on the next
        # scheduler tick before spending an options validation window.
        if now.timestamp()%120<35:
            try:
                if not radar.live(universe(cfg["symbols"]),now) and not set(cfg["symbols"])&FUTURES.keys():
                    return
            except Exception:
                return
        policy["card_inputs"]={}
        rows=evaluate(now,sessions,cal.market_close.iloc[-1],policy,prior.get("rows",{}) if prior.get("revision")==cfg["revision"] else {})
        from . import execution_rsi
        inputs=policy["card_inputs"]
        if inputs and execution_rsi.warm(inputs,day):
            try:
                for sym,values in execution_rsi.build(inputs,day,sessions[1],now).items():
                    rows[sym]["rsidiff90"]=values
            except Exception as exc:
                print("[execution] RSIDiff90 unavailable",type(exc).__name__)
            inputs={}
        with radar.db() as c:
            if cfg!=preferences(c) or not cfg["enabled"]:
                return
            record(c,now,rows,cfg)
        _completed_bucket=int(now.timestamp())//120
        if cfg["telegram"]:
            alert_outbox.process_due_alerts(limit=6,source=KEY)

        # Deliver trading alerts before any display-only history warm-up.
        if inputs:
            try:
                metrics=execution_rsi.build(inputs,day,sessions[1],now)
                for sym,values in metrics.items():
                    rows[sym]["rsidiff90"]=values
                if metrics:
                    body=json.dumps(dict(revision=cfg["revision"],rows=rows),allow_nan=False)
                    with radar.db() as c:
                        c.execute("UPDATE etf_decisions SET body=? WHERE day=? AND bucket=? AND stamp=?",
                                  (body,day,_completed_bucket,now.isoformat()))
            except Exception as exc:
                print("[execution] RSIDiff90 unavailable",type(exc).__name__)
