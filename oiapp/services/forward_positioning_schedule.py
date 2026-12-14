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
    for mode,selection in (("today","today"),("next","next")):
        for symbol in ("SPY","QQQ","IWM"):
            try:
                flow.start(symbol,10,mode,570,selection)
            except Exception as exc:
                errors.append(f"{symbol}/{selection}: {exc}")
    if errors:
        raise RuntimeError("; ".join(errors))


def archive_recommendations():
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
        for mode,selection in (("today","today"),("next","next")):
            frame=flow.snapshot(symbol,2,mode,selection)
            if mode=="next" and frame.get("expiry"):
                frame["oi_evidence"]=enrich_oi(DB_PATH,symbol,frame["expiry"],day,frame.get("strikes",[]),asof=now.isoformat())
                frame["forward_direction"]=infer(frame)
            with sqlite3.connect(DB_PATH,timeout=3) as con:
                con.execute("""CREATE TABLE IF NOT EXISTS forward_recommendation_snapshots (
                    day TEXT, symbol TEXT, mode TEXT, captured TEXT, payload TEXT NOT NULL,
                    PRIMARY KEY(day,symbol,mode,captured))""")
                con.execute("INSERT OR IGNORE INTO forward_recommendation_snapshots VALUES(?,?,?,?,?)",
                            (day,symbol,mode,now.isoformat(),json.dumps(frame,allow_nan=False)))


def infer(frame):
    rows=frame.get("strikes",[])
    eligible=[r for r in rows if r.get("coverage",0)>=.7 and r.get("delta") is not None]
    net=sum(r["delta"] for r in eligible)
    gross=sum(abs(r["delta"]) for r in eligible)
    coverage=(frame.get("classified",0)/max(1,frame.get("seen",0)))
    qualified=coverage>=.7 and not frame.get("stale") and not frame.get("gap") and not frame.get("corrections") and gross>0
    return {"bias":("bullish" if net/gross>.15 else "bearish" if net/gross<-.15 else "mixed") if qualified else "insufficient evidence",
            "net":net if eligible else None,"coverage":coverage,
            "existing_oi":sum(r["oi"] for r in eligible if r.get("oi") is not None),
            "note":"Provisional signed flow; existing OI is context, not evidence of trade direction. Subsequent OI required."}
