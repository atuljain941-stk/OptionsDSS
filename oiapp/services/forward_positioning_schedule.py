"""Opt-in daily forward collection using existing bounded collectors."""
from datetime import datetime
from .delta_flow import ET
from .next_session_flow import resolve_expiry

def start_daily():
    import pandas_market_calendars as mcal
    from . import delta_flow_live as flow
    now=datetime.now(ET)
    schedule=mcal.get_calendar("NYSE").schedule(start_date=now.date(),end_date=now.date())
    if schedule.empty or not schedule.iloc[0]["market_open"].timestamp()<=now.timestamp()<schedule.iloc[0]["market_close"].timestamp():
        return
    errors=[]
    # Reserve six slots for the core collectors; extras use remaining capacity.
    expiries={resolve_expiry(now.date(),"next")}
    for mode,selection in (("today","today"),("next","next")):
        for symbol in ("SPY","QQQ","IWM"):
            try:
                flow.start(symbol,10,mode,570,selection)
            except Exception as exc:
                errors.append(f"{symbol}/{selection}: {exc}")
    for selection in ("weekly",):
        expiry=resolve_expiry(now.date(),selection)
        if expiry in expiries:
            continue
        expiries.add(expiry)
        for symbol in ("SPY","QQQ","IWM"):
            with flow.LOCK:
                if sum(not t.done() for t in flow.ACTIVE.values())>=8:
                    break
            try:
                flow.start(symbol,10,"next",570,selection)
            except Exception as exc:
                errors.append(f"{symbol}/{selection}: {exc}")
    if errors:
        raise RuntimeError("; ".join(errors))


def archive_recommendations(frames=None):
    frames=frames or {}
    import sqlite3,json
    from ..config import DB_PATH
    from . import delta_flow_live as flow
    from .next_session_flow import enrich_oi
    now=datetime.now(ET)
    day=now.date().isoformat()
    import pandas_market_calendars as mcal
    if mcal.get_calendar("NYSE").schedule(start_date=day,end_date=day).empty:
        return
    for symbol in ("SPY","QQQ","IWM"):
        with flow.LOCK:
            keys=set((k[1],k[2]) for k,v in flow.STATE.items() if k[0]==symbol and v.get("day")==day)
        keys.update((("today","today"),("next","next")))
        for mode,selection in sorted(keys):
            frame=frames.get((symbol,mode,selection))
            if frame is None:
                frame=flow.snapshot(symbol,2,mode,selection)
            if mode=="next" and frame.get("expiry"):
                frame["oi_evidence"]=enrich_oi(DB_PATH,symbol,frame["expiry"],day,frame.get("strikes",[]),asof=now.isoformat())
                frame["forward_direction"]=infer(frame)
            # Keep decision inputs and final completed price reference, not repeated full candle history.
            frame=dict(frame)
            frame["rows"]=frame.get("rows",[])[-3:]
            frame.pop("minute_notional",None)
            frame.pop("minute_quality",None)
            with sqlite3.connect(DB_PATH,timeout=3) as con:
                con.execute("""CREATE TABLE IF NOT EXISTS forward_recommendation_snapshots (
                    day TEXT, symbol TEXT, mode TEXT, captured TEXT, payload TEXT NOT NULL,
                    PRIMARY KEY(day,symbol,mode,captured))""")
                con.execute("INSERT OR IGNORE INTO forward_recommendation_snapshots VALUES(?,?,?,?,?)",
                            (day,symbol,mode+":"+selection,now.isoformat(),json.dumps(frame,allow_nan=False)))


def infer(frame):
    rows=frame.get("strikes",[])
    eligible=[r for r in rows if r.get("coverage",0)>=.7 and r.get("delta") is not None]
    net=sum(r["delta"] for r in eligible)
    gross=sum(abs(r["delta"]) for r in eligible)
    coverage=(frame.get("classified",0)/max(1,frame.get("seen",0)))
    qualified=coverage>=.7 and not frame.get("stale") and not frame.get("gap") and not frame.get("corrections") and gross>0
    for row in rows:
        row["positioning_inference"]=strike_inference(row)
        row["aggressor_bias"]=("bullish" if row["delta"]>0 else "bearish" if row["delta"]<0 else "mixed") if row in eligible else "unknown"
    return {"bias":("bullish" if net/gross>.15 else "bearish" if net/gross<-.15 else "mixed") if qualified else "insufficient evidence",
            "net":net if eligible else None,"coverage":coverage,
            "existing_oi":sum(r["oi"] for r in eligible if r.get("oi") is not None) if any(r.get("oi") is not None for r in eligible) else None,
            "note":"Provisional signed flow; existing OI is context, not evidence of trade direction. Subsequent OI required."}


def strike_inference(row):
    buy,sell=row.get("buy",0),row.get("sell",0)
    change=row.get("oi_change")
    if row.get("coverage",0)<.7 or buy+sell<=0:
        return "insufficient flow"
    imbalance=(buy-sell)/(buy+sell)
    if abs(imbalance)<.2:
        return "mixed"
    if change is None:
        return "OI comparison unavailable"
    if change==0:
        return "no net OI change"
    # Only use this label when the caller has matched the OI publication
    # interval to the observed trade session. Otherwise retain uncertainty.
    if not row.get("oi_interval_verified"):
        return "unmatched OI interval; direction unconfirmed"
    return ("potential long buildup" if imbalance>0 else "potential short buildup") if change>0 else ("potential short covering" if imbalance>0 else "potential long unwinding")


def history(limit=200):
    import sqlite3,json
    from ..config import DB_PATH
    with sqlite3.connect(DB_PATH,timeout=3) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='forward_recommendation_snapshots'").fetchone():
            return []
        rows=con.execute("SELECT day,symbol,mode,captured,payload FROM forward_recommendation_snapshots ORDER BY captured DESC LIMIT ?",(limit,)).fetchall()
    return [{"grade":grade(f,day,symbol,captured),"day":day,"symbol":symbol,"mode":mode,"captured":captured,"expiry":f.get("expiry"),"direction":f.get("forward_direction"),"opportunity":f.get("opportunity")} for day,symbol,mode,captured,payload in rows for f in [json.loads(payload)]]


def grade(frame,day,symbol,captured):
    """Daily close outcome, never a simulated option trade."""
    import sqlite3
    from ..config import DB_PATH
    direction=(frame.get("forward_direction") or {}).get("bias")
    expiry=frame.get("expiry")
    if direction not in ("bullish","bearish") or not expiry or expiry<=day:
        return {"status":"not applicable"}
    prices=[r["price"] for r in frame.get("rows",[]) if r.get("price") is not None and datetime.fromisoformat(r["time"]).timestamp()+120<=datetime.fromisoformat(captured).timestamp()]
    if not prices or prices[-1]<=0:return {"status":"missing reference"}
    today=datetime.now(ET).date().isoformat()
    with sqlite3.connect(DB_PATH,timeout=2) as con:
        rows=con.execute("SELECT date,close FROM price_cache WHERE symbol=? AND date>? AND date<=? AND date<? ORDER BY date",(symbol,day,expiry,today)).fetchall()
    sign=1 if direction=="bullish" else -1
    outcomes=[{"day":d,"return_pct":sign*(p/prices[-1]-1)*100} for d,p in rows if p is not None]
    return {"status":"observed" if outcomes else "pending","outcomes":outcomes,"reference":prices[-1]}
