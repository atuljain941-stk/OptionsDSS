"""Research only: no market requests, production mutations or trade execution."""
import json
import sqlite3
from datetime import datetime
from .delta_flow import ET
from ..config import DB_PATH

from .research_stats import metrics, paired_edge

VERSION="lab-v2-session-evidence"
def dataset(con):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='premarket_positioning_trials'").fetchone():return []
    rows=con.execute("""SELECT day,symbol,captured,payload,outcome FROM premarket_positioning_trials
        WHERE day<? ORDER BY day,symbol,captured""",(datetime.now(ET).date().isoformat(),)).fetchall()
    out=[];seen=set()
    for day,symbol,stamp,raw,outcome in rows:
        if (day,symbol) in seen:continue
        seen.add((day,symbol))
        if not outcome:continue
        p,o=json.loads(raw),json.loads(outcome)
        if p.get("bias") not in ("bullish","bearish") or o.get("direction_correct") is None:continue
        out.append(dict(day=day,symbol=symbol,captured=stamp,bias=p["bias"],coverage=p.get("coverage") or 0,
            aligned=p.get("weekly_alignment")=="aligned",rolls=len(p.get("rolls") or []),
            stress=sum(bool(r.get("stress")) for r in p.get("findings",[])),
            correct=bool(o["direction_correct"]),move=o.get("open_to_close_pct")))
    return out

def evaluate(rows):
    days=sorted({r["day"] for r in rows})
    policies={"baseline":lambda r:True,"weekly alignment":lambda r:r["aligned"],
              "coverage 80%":lambda r:r["coverage"]>=.8,"coverage 90%":lambda r:r["coverage"]>=.9,
              "migration evidence":lambda r:r["rolls"]>0,"stress available":lambda r:r["stress"]>0}
    descriptive={k:metrics([r for r in rows if f(r)]) for k,f in policies.items()}
    predictions=[];choices=[]
    for i,day in enumerate(days):
        if i<20:continue
        train=[r for r in rows if r["day"]<day]
        test=[r for r in rows if r["day"]==day]
        eligible=[]
        for name,f in policies.items():
            candidate=[r for r in train if f(r)]
            m=metrics(candidate)
            edge=paired_edge(candidate,train)
            bounds=m['session_return_interval_pct']
            if name!='baseline' and edge['eligible'] and bounds and bounds[0]>0 and len(candidate)>=.3*len(train):
                eligible.append((edge['interval_pct'][0],m['days'],name))
        if not eligible:continue
        name=max(eligible)[2];choices.append(dict(day=day,policy=name))
        predictions.extend(r for r in test if policies[name](r))
    testdays={c["day"] for c in choices}
    baseline=[r for r in rows if r["day"] in testdays]
    return dict(version=VERSION,observations=len(rows),sessions=len(days),descriptive=descriptive,
        walk_forward=dict(challenger=metrics(predictions),baseline=metrics(baseline),choices=choices,
        coverage=len(predictions)/len(baseline) if baseline else None),
        failures=[r for r in rows if not r["correct"]][-30:],
        status="research only" if len(days)>=20 else "collecting evidence",
        promotion="locked; no production changes",note="Selection requires 30 paired sessions, positive session-return bounds and at least 0.05 percentage-point lower-bound advantage after a six-comparison adjustment. Gross underlying returns only; option P/L, costs and R expectancy remain unavailable without verified outcomes.")

def run():
    with sqlite3.connect(DB_PATH,timeout=3) as con:
        rows=dataset(con)
        result=evaluate(rows)
        from .intelligence_research import discover,lead_lag,models
        from .positional_learning import research
        result["positional"]=research(con)
        result.update(discovery=discover(rows),lead_lag=lead_lag(con),ml=models(rows))
        con.execute("CREATE TABLE IF NOT EXISTS intelligence_lab_runs (captured TEXT PRIMARY KEY,payload TEXT NOT NULL)")
        raw=json.dumps(result,sort_keys=True,allow_nan=False)
        old=con.execute("SELECT payload FROM intelligence_lab_runs ORDER BY captured DESC LIMIT 1").fetchone()
        if not old or old[0]!=raw:
            con.execute("INSERT INTO intelligence_lab_runs VALUES(?,?)",(datetime.now(ET).isoformat(),raw))
    return result

def report(include_rows=False):
    with sqlite3.connect(DB_PATH,timeout=3) as con:
        exists=con.execute("SELECT 1 FROM sqlite_master WHERE name='intelligence_lab_runs'").fetchone()
        row=con.execute("SELECT captured,payload FROM intelligence_lab_runs ORDER BY captured DESC LIMIT 1").fetchone() if exists else None
        result=json.loads(row[1]) if row else evaluate([])
        result["captured"]=row[0] if row else None
        if include_rows:result["research_rows"]=dataset(con)
    return result

