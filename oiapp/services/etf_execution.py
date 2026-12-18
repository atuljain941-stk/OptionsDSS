"""Three fixed instruments. One decision per completed 2m bar, independent of discovery."""
from contextlib import closing
from datetime import datetime, timedelta
import json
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


def install():
    with radar.db() as c:
        c.executescript("""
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
    job_registry.register_job(KEY,"ETF execution","SPY, QQQ and IWM · completed 2m",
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
    return dict(mode=mode[0] if mode else "classic",selected=bool(state and state["enabled"]),paused=paused,etf_only=job_registry.paused_etf(rows),enabled=job_registry.enabled_from_rows(KEY,rows),telegram=bool(row and row[0]),revision=row[1] if row else 0)


def configure(body):
    if not isinstance(body,dict) or any(type(body.get(k)) is not bool for k in ("enabled","telegram")):
        raise ValueError("Choose monitoring and Telegram settings")
    if type(body.get("etf_only",False)) is not bool:
        raise ValueError("Invalid ETF exception")
    if body.get("mode","classic") not in ("classic","pullback"):
        raise ValueError("Invalid ETF strategy")
    with radar.db() as c:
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
    for sym in SYMBOLS:
        r = data.get("rows",{}).get(sym,{})
        if current and r.get("state")=="Entry" and r["expires"]<=now.timestamp()<r["expires"]+130:
            r=dict(state="Tracking",reason="Entry expired · no chase",tracking=r["tracking"],expires=r["expires"]+130)
        if not current or now.timestamp()>=r.get("expires",0):
            r = dict(state="Waiting" if cfg["enabled"] else "Off",
                     reason="Awaiting fresh completed bars" if cfg["enabled"] else "Monitoring disabled")
        rows.append(dict(r,symbol=sym))
    return dict(**cfg,rows=rows,alerts=alerts,stamp=row[0] if row else None,now=now.timestamp())


def context(sym,previous,replay=False):
    daily = history(sym,"1d")
    if replay and daily is not None:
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
    if replay:
        return item
    try:
        four = history(sym,"4h")
    except ValueError:
        four = None
    if four is not None and len(four)>=515 and str(four.index[-1].tz_convert(ET).date())>=previous:
        item.update(rsi=number(technical_series(four,"4h")[0]["rsi_diff_90"].iloc[-1]),
                    rsi_bar=four.index[-1].tz_convert(ET).isoformat())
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
    try:
        data = radar.live(set(SYMBOLS),now)
    except Exception:
        data = {}
    strategy=cfg.get("mode")=="pullback"
    bases=pullback.seeds(SYMBOLS,*sessions[:2]) if strategy else {}
    rows,plans,requests = {},{},[]
    for sym in SYMBOLS:
        try:
            if sym not in data:
                raise ValueError("Missing current ETF or SPY bars")
            before=prior.get(sym,{})
            two,q,_,_=data[sym]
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
            if "SPY" not in data:
                raise ValueError("Missing market reference")
            item = context(sym,sessions[1])
            if strategy:
                row,plan=pullback.assess(item,frames,data["SPY"][3],cfg["minimum"])
            else:
                row,plan=assess(item,data[sym],data["SPY"][3],cfg["minimum"])
            rows[sym]=row
            if not plan:
                continue
            row["state"]="Wait"
            flow = recent_net(sym,now)
            if flow is not None and flow*plan["sign"]<=0:
                raise ValueError("Opposing rolling delta")
            with radar.db() as c:
                passed,rejected = radar.liquidity.screen(c,[item],sessions[1],sessions[0],cfg)
                if not passed:
                    raise ValueError(next(iter(rejected),"Liquidity unavailable"))
                plan["qualified_strikes"]=passed[0]["liquidity"]["qualified"]
                requests.append(radar.shortlist(c,plan,now,sessions,cfg))
                plans[sym]=plan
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
        for sym,expiry,strikes in requests:
            try:
                p=plans[sym]
                bar_end=datetime.fromisoformat(p["bar"])+timedelta(minutes=2)
                if stamp>=close or not 0<=(stamp-bar_end).total_seconds()<=60:
                    raise ValueError("Late confirmation")
                trade=engine.contract(p,tape.get(sym,{}),strikes,expiry,stamp,cfg["minimum"],cfg)
                tr=tracking(trade,stamp)
                if strategy:
                    tr.update(levels=p["levels"],original_target=trade["target"],zones=rows[sym]["zones"])
                rows[sym].update(state="Entry",trade=trade,tracking=tr,reason="Confirmed",lag=round((stamp-bar_end).total_seconds(),1),
                                 expires=min(close.timestamp(),stamp.timestamp()+30))
            except (ValueError,KeyError,TypeError) as exc:
                rows[sym]["reason"]=str(exc)[:96]
    for row in rows.values():
        row.setdefault("expires",min(close.timestamp(),(int(now.timestamp())//120+1)*120+5))
    return rows


def notice(row,prior):
    sym,state=row["symbol"],row["state"]
    if state in ("Tracking","Review"):
        tr=row["tracking"]
        old=prior.get("tracking",{})
        if tr["status"]!=old.get("status") or tr["target"]!=old.get("target"):
            return "Review-"+tr["status"]+str(tr["target"]),f'{sym} PLAN · {tr["status"]} · invalid {tr.get("trail",tr["stop"]):.2f} · T1 {tr["first"]:.2f} · T2 {tr["target"]:.2f}'
        return None,None
    if state=="Entry":
        return "Entry","ENTRY · "+engine.message(row["trade"])+" | expires "+datetime.fromtimestamp(row["expires"],ET).strftime("%H:%M:%S ET")
    if prior.get("state")=="Armed" and (state!="Armed" or row.get("sign")!=prior.get("sign")):
        return "Cancel",sym+" · previous setup cancelled · "+row["reason"]
    if state=="Armed":
        return state,f'{sym} ARMED · {row["setup"]} · watch {"above" if row["sign"]>0 else "below"} {row["trigger"]:.2f} · invalid {row["invalid"]:.2f} · no entry'
    if state=="Watch":
        return state,f'{sym} WATCH · {row["anchor"]:.2f} · {row["reason"]} · no entry'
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
        key=old if stage=="Cancel" else row
        if stage.startswith("Review-") or stage=="Entry":
            stage+=row["tracking"]["published"]
        token=f'{stage}:{key.get("sign",0)}:{key.get("anchor",0):.2f}'
        if c.execute("INSERT OR IGNORE INTO etf_notifications VALUES(?,?,?,?,NULL)",(day,sym,token,stamp)).rowcount:
            oid=alert_outbox.enqueue_in_transaction(c,msg,KEY,{"expires":row["expires"]})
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
            policy["mode"]=cfg["mode"]
            policy["minimum"]=max(2,policy["minimum"])
        sessions=[str(t.date()) for t in cal.index[-3:][::-1]]
        # A provider may still be finalizing the minute. Retry on the next
        # scheduler tick before spending an options validation window.
        if now.timestamp()%120<35:
            try:
                if len(radar.live(set(SYMBOLS),now))<len(SYMBOLS):
                    return
            except Exception:
                return
        rows=evaluate(now,sessions,cal.market_close.iloc[-1],policy,prior.get("rows",{}) if prior.get("revision")==cfg["revision"] else {})
        with radar.db() as c:
            if cfg!=preferences(c) or not cfg["enabled"]:
                return
            record(c,now,rows,cfg)
        _completed_bucket=int(now.timestamp())//120
        if cfg["telegram"]:
            alert_outbox.process_due_alerts(limit=6,source=KEY)
