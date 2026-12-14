"""Experimental positioning hypotheses; never infer participant identity."""
import json
from datetime import datetime
from .delta_flow import ET
from .next_session_flow import enrich_oi
from ..config import DB_PATH

def assess(symbol, target, forward, spot, prior_close, asof):
    f=forward or {}
    rows=[dict(r) for r in f.get("strikes",[])]
    evidence={}
    if f.get("day") and rows:
        evidence=enrich_oi(DB_PATH,symbol,target,f["day"],rows,asof=asof)
    q=f.get("summary") or {}
    net=q.get("net_delta")
    coverage=q.get("coverage") or 0
    qualified=coverage>=.7 and q.get("read") in ("positive observed delta","negative observed delta")
    bias=("bullish" if net>0 else "bearish" if net<0 else "mixed") if qualified and net is not None else "unknown"
    findings=[]
    for r in rows:
        old,new=r.get("oi"),r.get("later_oi")
        buy,sell=r.get("buy",0),r.get("sell",0)
        imbalance=(buy-sell)/(buy+sell) if buy+sell else None
        change=r.get("oi_change")
        label="unknown"
        if change is not None and imbalance is not None and abs(imbalance)>=.2 and r.get("coverage",0)>=.7:
            label=("possible long buildup" if imbalance>0 else "possible short buildup") if change>0 else ("possible short covering" if imbalance>0 else "possible long unwinding") if change<0 else "net OI unchanged"
        findings.append(dict(strike=r["strike"],kind=r["kind"],change=change,retention=new/old if old and new is not None else None,imbalance=imbalance,hypothesis=label,interval_verified=False))
    findings.sort(key=lambda r:abs(r["change"] or 0),reverse=True)
    return dict(bias=bias,coverage=coverage,net=net,source_day=f.get("day"),oi_evidence=evidence,findings=findings[:12],reference=spot,prior_close=prior_close,confidence="provisional" if bias!="unknown" else "insufficient evidence",probability=None,note="OI fetch timestamps do not establish publication interval; hypotheses only. Wait for opening price structure and live flow.")

def save_and_grade(con,payload,stamp):
    con.execute("""CREATE TABLE IF NOT EXISTS premarket_positioning_trials (
        day TEXT,symbol TEXT,captured TEXT,payload TEXT NOT NULL,outcome TEXT,
        PRIMARY KEY(day,symbol,captured))""")
    today=datetime.now(ET).date().isoformat()
    for x in payload["instruments"]:
        p=x.get("positioning_assessment")
        if p and payload["date"]==today and datetime.now(ET).hour*60+datetime.now(ET).minute<570:
            con.execute("INSERT OR IGNORE INTO premarket_positioning_trials VALUES(?,?,?,?,NULL)",(today,x["ticker"],stamp,json.dumps(p,default=str)))
    for day,symbol,captured,raw in con.execute("SELECT day,symbol,captured,payload FROM premarket_positioning_trials WHERE day<? AND outcome IS NULL",(today,)).fetchall():
        p=json.loads(raw)
        row=con.execute("SELECT open,high,low,close FROM price_cache WHERE symbol=? AND date=?",(symbol,day)).fetchone()
        if not row or any(v is None for v in row) or row[0]<=0:continue
        o,h,l,c=row
        move=(c/o-1)*100
        sign=1 if p["bias"]=="bullish" else -1 if p["bias"]=="bearish" else 0
        result=dict(open=o,high=h,low=l,close=c,open_to_close_pct=move,direction_correct=sign*move>0 if sign else None)
        con.execute("UPDATE premarket_positioning_trials SET outcome=? WHERE day=? AND symbol=? AND captured=?",(json.dumps(result),day,symbol,captured))
