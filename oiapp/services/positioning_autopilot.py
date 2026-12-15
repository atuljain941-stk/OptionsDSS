"""Autonomous observation and shadow evaluation; never places orders."""
import json
import sqlite3
from datetime import datetime
from .delta_flow import ET
from ..config import DB_PATH

VERSION="autopilot-v1"
SYMBOLS=("SPY","QQQ","IWM")

def hypotheses(p):
    result=[]
    for horizon,assessment in (("next",p),("weekly",p.get("weekly") or {})):
        for r in assessment.get("findings",[]):
            if r.get("kind")!="put":continue
            label=r.get("hypothesis","unknown")
            result.append({"horizon":horizon,"strike":r["strike"],"hypothesis":label,
                "retention":r.get("retention"),"stress":r.get("stress"),"verified":False})
    return result

def checkpoint():
    import pandas_market_calendars as mcal
    from . import delta_flow_live as flow
    now=datetime.now(ET)
    day=now.date().isoformat()
    cal=mcal.get_calendar("NYSE").schedule(start_date=day,end_date=day)
    if cal.empty:return
    opening=cal.iloc[0]["market_open"].timestamp()
    closing=cal.iloc[0]["market_close"].timestamp()
    if not opening<=now.timestamp()<=closing+900:return
    with sqlite3.connect(DB_PATH,timeout=3) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS positioning_autopilot_checks (
            day TEXT,symbol TEXT,captured TEXT,version TEXT,payload TEXT NOT NULL,
            PRIMARY KEY(day,symbol,captured,version))""")
        exists=con.execute("SELECT 1 FROM sqlite_master WHERE name='premarket_positioning_trials'").fetchone()
    frames={}
    for symbol in SYMBOLS:
        with sqlite3.connect(DB_PATH,timeout=3) as con:
            prior=con.execute("SELECT payload FROM premarket_positioning_trials WHERE day=? AND symbol=? ORDER BY captured LIMIT 1",(day,symbol)).fetchone() if exists else None
        p=json.loads(prior[0]) if prior else {}
        frame=flow.snapshot(symbol,2)
        frames[(symbol,"today","today")]=frame
        rows=[r for r in frame.get("rows",[]) if r.get("price") is not None and opening<=datetime.fromisoformat(r["time"]).timestamp() and datetime.fromisoformat(r["time"]).timestamp()+120<=min(now.timestamp(),closing)]
        move=rows[-1]["price"]-rows[0]["price"] if len(rows)>=2 else None
        net=next((m.get("net") for m in frame.get("momentum",[]) if m.get("minutes")==15),None)
        qualified=frame.get("status")=="collecting" and not any(frame.get(k) for k in ("stale","gap","corrections")) and frame.get("classified",0)/max(1,frame.get("seen",0))>=.7
        sign={"bullish":1,"bearish":-1}.get(p.get("bias"),0)
        read="unqualified"
        if qualified and sign and move is not None and net is not None:
            read="supported" if sign*move>0 and sign*net>0 else "contradicted" if sign*move<0 and sign*net<0 else "mixed"
        data={"seller_environment":seller_environment(frame,read),"original_bias":p.get("bias"),"hypotheses":hypotheses(p),"vulnerability":vulnerability(p,frame),"health":dict(status=frame.get("status"),stale=frame.get("stale"),coverage=frame.get("classified",0)/max(1,frame.get("seen",0))),"validation":read,"price_move":move,"net_15m":net,"opportunity":frame.get("opportunity"),"qualified":qualified}
        with sqlite3.connect(DB_PATH,timeout=3) as con:
            con.execute("INSERT OR IGNORE INTO positioning_autopilot_checks VALUES(?,?,?,?,?)",(day,symbol,now.isoformat(),VERSION,json.dumps(data,default=str)))
    from .forward_positioning_schedule import archive_recommendations
    archive_recommendations(frames=frames)
    learn()

def learn():
    """Compare fixed shadow policies on completed sessions; no live promotion."""
    with sqlite3.connect(DB_PATH,timeout=3) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS positioning_learning_runs (
            captured TEXT PRIMARY KEY,payload TEXT NOT NULL)""")
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='premarket_positioning_trials'").fetchone():return
        rows=con.execute("SELECT day,symbol,payload,outcome FROM premarket_positioning_trials WHERE outcome IS NOT NULL ORDER BY day,captured").fetchall()
        seen=set(); results={}
        for day,symbol,raw,outcome in rows:
            if (day,symbol) in seen:continue
            seen.add((day,symbol))
            p,o=json.loads(raw),json.loads(outcome)
            correct=o.get("direction_correct")
            if correct is None:continue
            for name,eligible in (("next flow",True),("aligned weekly",p.get("weekly_alignment")=="aligned")):
                if not eligible:continue
                g=results.setdefault(name,{"n":0,"correct":0,"days":[]})
                g["n"]+=1;g["correct"]+=int(correct)
                if day not in g["days"]:g["days"].append(day)
        for g in results.values():
            g["accuracy"]=g["correct"]/g["n"]
        payload=json.dumps({"policies":results,"promotion":"disabled; descriptive results only"},sort_keys=True)
        previous=con.execute("SELECT payload FROM positioning_learning_runs ORDER BY captured DESC LIMIT 1").fetchone()
        if not previous or previous[0]!=payload:
            con.execute("INSERT INTO positioning_learning_runs VALUES(?,?)",(datetime.now(ET).isoformat(),payload))

def history():
    with sqlite3.connect(DB_PATH,timeout=3) as con:
        def exists(name):return con.execute("SELECT 1 FROM sqlite_master WHERE name=?",(name,)).fetchone()
        checks=con.execute("SELECT day,symbol,captured,payload FROM positioning_autopilot_checks ORDER BY captured DESC LIMIT 60").fetchall() if exists("positioning_autopilot_checks") else []
        learning=con.execute("SELECT payload FROM positioning_learning_runs ORDER BY captured DESC LIMIT 1").fetchone() if exists("positioning_learning_runs") else None
    return {"checks":[dict(day=d,symbol=s,captured=t,**json.loads(p)) for d,s,t,p in checks],"learning":json.loads(learning[0]) if learning else {}}


def vulnerability(p,frame):
    levels=[]
    for horizon,a in (("next",p),("weekly",p.get("weekly") or {})):
        for r in a.get("findings",[]):
            stress=r.get("stress") or {}
            if not stress or r.get("imbalance") is None:continue
            if r["kind"]=="put" and stress.get("premium_change_pct",0)>25 and r["imbalance"]<-.2:
                levels.append(dict(horizon=horizon,strike=r["strike"],read="possible short-put stress",retention=r.get("retention")))
            if r["kind"]=="call" and stress.get("premium_change_pct",0)>25 and r["imbalance"]<-.2:
                levels.append(dict(horizon=horizon,strike=r["strike"],read="possible short-call stress",retention=r.get("retention")))
    return {"levels":levels[:8],"note":"Hypothetical exposure stress, not actual position P/L or forced hedging."}


def autopsy(day):
    with sqlite3.connect(DB_PATH,timeout=3) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='positioning_autopilot_checks'").fetchone():return []
        rows=con.execute("SELECT symbol,captured,payload FROM positioning_autopilot_checks WHERE day=? ORDER BY captured",(day,)).fetchall()
    out={}
    for symbol,stamp,raw in rows:
        p=json.loads(raw)
        r=out.setdefault(symbol,{"symbol":symbol,"first_contradiction":None,"checks":0,"last_validation":None})
        r["checks"]+=1
        r["last_validation"]=p.get("validation")
        if p.get("validation")=="contradicted" and not r["first_contradiction"]:r["first_contradiction"]=stamp
    return list(out.values())


def seller_environment(frame,validation):
    o=frame.get("opportunity") or {}
    reasons=[]
    if frame.get("status")!="collecting" or any(frame.get(k) for k in ("stale","gap","corrections")):
        reasons.append("Feed not qualified")
    if frame.get("classified",0)/max(1,frame.get("seen",0))<.7:
        reasons.append("Insufficient classified flow")
    if validation!="supported":
        reasons.append("Premarket thesis not confirmed")
    if o.get("status")!="Ready" or (o.get("rr") or 0)<1:
        reasons.append("No qualified underlying setup")
    return {"status":"Wait" if reasons else "Evaluate defined-risk structure","reasons":reasons,
            "note":"Option liquidity, credit, volatility and maximum loss require separate validation."}
