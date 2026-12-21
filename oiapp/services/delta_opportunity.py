"""Live decision journal. Outcomes are underlying close-based, not option P/L."""
import json
import sqlite3
from datetime import datetime
from .delta_flow import ET

VERSION="opportunity-v4-advisory-rr"


def effectiveness(snapshot):
    rows=[r for r in snapshot.get("rows",[]) if r.get("price") is not None and r.get("imbalance") is not None]
    if len(rows)<4:
        return {"status":"Insufficient observations"}
    rows=rows[-4:-1]
    imbalance=sum(r["imbalance"] for r in rows)/len(rows)
    move=(rows[-1]["price"]/rows[0]["price"]-1)*100
    status="Mixed" if abs(imbalance)<15 else "Aligned" if move*imbalance>0 else "Opposed / possible absorption"
    return {"status":status,"imbalance":imbalance,"price_change_pct":move}


def decision(snapshot):
    from .delta_setup_candidates import features, candidates
    now=datetime.now(ET).timestamp()
    interval=snapshot.get("interval",2)
    f=features(snapshot,now,interval)
    setups=candidates(snapshot,now,interval)
    a=snapshot.get("assessment") or {}
    levels={v["label"]:v["price"] for v in a.get("levels",[])}
    direction=a.get("direction")
    entry=levels.get("Structure trigger",levels.get("Gamma trigger"))
    stop=levels.get("Invalidation")
    target=levels.get("Next gamma reaction",levels.get("1R target"))
    sign=1 if direction=="bullish" else -1
    rr=(target-entry)*sign/abs(entry-stop) if None not in (entry,stop,target) and entry!=stop and sign*(entry-stop)>0 else None
    ready=bool(a.get("confirmed") and a.get("gex_qualified") and not snapshot.get("stale") and not snapshot.get("gap") and not snapshot.get("corrections") and snapshot.get("status")=="collecting")
    status="Ready" if ready else "Watch" if direction else "No trade"
    return {"status":status,"setup":a.get("status","Waiting for data"),"direction":direction,
            "entry":entry,"stop":stop,"target":target,"rr":rr,"bar":a.get("time"),
            "rr_advisory": 'Unavailable' if rr is None else 'Low reward/risk' if rr<1 else 'At least 1R',
            "reason": "Completed structure and flow aligned; RR is advisory" if ready else "Await qualified structure and fresh flow" if direction else a.get("status","Waiting for data"),
            "version":VERSION,"candidates":setups,"effectiveness":{k:v for k,v in f.items() if k!="rows"} or effectiveness(snapshot),"forward":snapshot.get("forward_comparison")}


def record(path,symbol,snapshot,now=None):
    now=now or datetime.now(ET).timestamp()
    d=decision(snapshot)
    day=snapshot.get("day")
    expiry=snapshot.get("expiry")
    if not day or not expiry:
        return d
    with sqlite3.connect(path,timeout=3) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS delta_opportunity_journal (
            symbol TEXT, day TEXT, expiry TEXT, version TEXT, bar TEXT, status TEXT,
            captured REAL, payload TEXT NOT NULL, outcome TEXT,
            PRIMARY KEY(symbol,day,expiry,version,bar,status))""")
        con.execute("""CREATE TABLE IF NOT EXISTS delta_setup_trials (
            symbol TEXT, day TEXT, expiry TEXT, version TEXT, bar TEXT, setup TEXT,
            captured REAL, payload TEXT NOT NULL, outcome TEXT,
            PRIMARY KEY(symbol,day,expiry,version,bar,setup))""")
        from .signal_events import record as record_event
        record_event(con,'delta_opportunity',symbol,datetime.fromtimestamp(now,ET).isoformat(),VERSION,
                     {'day':day,'expiry':expiry,'assessment':snapshot.get('assessment'),
                      'stale':snapshot.get('stale'),'gap':snapshot.get('gap'),'corrections':snapshot.get('corrections'),
                      'seen':snapshot.get('seen'),'classified':snapshot.get('classified')},d)
        for candidate in d["candidates"]:
            con.execute("INSERT OR IGNORE INTO delta_setup_trials VALUES(?,?,?,?,?,?,?,?,NULL)",
                        (symbol,day,expiry,VERSION,candidate["bar"],candidate["setup"],now,json.dumps(candidate,allow_nan=False)))
        trials=con.execute("SELECT rowid,captured,payload FROM delta_setup_trials WHERE symbol=? AND day=? AND expiry=? AND outcome IS NULL",(symbol,day,expiry)).fetchall()
        for rowid,captured,payload in trials:
            if now<captured+1800:continue
            c=json.loads(payload)
            points=sorted((datetime.fromisoformat(r["time"]).timestamp()+120,r["price"]) for r in snapshot.get("rows",[]) if r.get("price") is not None and captured<datetime.fromisoformat(r["time"]).timestamp()+120<=captured+1800)
            if len(points)<14 or any(b[0]-a[0]!=120 for a,b in zip(points,points[1:])):continue
            sign=1 if c["direction"]=="bullish" else -1
            risk=abs(c["entry"]-c["stop"])
            result="horizon"
            value=sign*(points[-1][1]-c["entry"])/risk
            for _,p in points:
                if sign*(p-c["stop"])<=0:result="stop";value=sign*(p-c["entry"])/risk;break
                if sign*(p-c["target"])>=0:result="target";value=sign*(p-c["entry"])/risk;break
            con.execute("UPDATE delta_setup_trials SET outcome=? WHERE rowid=?",(json.dumps({"result":result,"close_r":value}),rowid))
        if d["bar"]:
            con.execute("""INSERT OR IGNORE INTO delta_opportunity_journal VALUES(?,?,?,?,?,?,?,?,NULL)""",
                        (symbol,day,expiry,VERSION,d["bar"],d["status"],now,json.dumps({"decision":d,"snapshot":snapshot},allow_nan=False)))
        con.execute("UPDATE delta_opportunity_journal SET outcome=? WHERE status='No trade' AND outcome IS NULL AND symbol=? AND day=?", (json.dumps({"result":"not_applicable"}),symbol,day))
        pending=con.execute("SELECT rowid,captured,payload FROM delta_opportunity_journal WHERE symbol=? AND day=? AND expiry=? AND outcome IS NULL",(symbol,day,expiry)).fetchall()
        for rowid,captured,payload in pending:
            old=json.loads(payload)["decision"]
            if now<captured+1800:
                continue
            points=[]
            for r in snapshot.get("rows",[]):
                t=datetime.fromisoformat(r["time"]).timestamp()+120
                if captured<t<=captured+1800 and r.get("price") is not None:
                    points.append((t,r["price"]))
            points.sort()
            if not points or points[-1][0]<captured+1680:
                continue
            entry,stop,target=old["entry"],old["stop"],old["target"]
            sign=1 if old["direction"]=="bullish" else -1
            result="untriggered"
            triggered=False
            for t,p in points:
                if not triggered and entry is not None and sign*(p-entry)>=0:
                    triggered=True
                if triggered:
                    result="open_at_horizon"
                    if stop is not None and sign*(p-stop)<=0:
                        result="stop_close";break
                    if target is not None and sign*(p-target)>=0:
                        result="target_close";break
            con.execute("UPDATE delta_opportunity_journal SET outcome=? WHERE rowid=?",(json.dumps({"result":result,"horizon_minutes":30,"method":"completed 2m closes only"}),rowid))
    return d


def history(path,limit=100):
    with sqlite3.connect(path,timeout=3) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='delta_opportunity_journal'").fetchone():
            return {"rows":[],"summary":[]}
        rows=con.execute("SELECT symbol,day,expiry,version,status,captured,payload,outcome FROM delta_opportunity_journal ORDER BY captured DESC LIMIT ?",(limit,)).fetchall()
    result=[]
    groups={}
    for symbol,day,expiry,version,status,captured,payload,outcome in rows:
        d=json.loads(payload)["decision"]
        o=json.loads(outcome) if outcome else {}
        result.append(dict(symbol=symbol,day=day,expiry=expiry,version=version,status=status,captured=captured,decision=d,outcome=o.get("result","pending")))
        key=(symbol,version,status,d.get("setup","unknown"))
        g=groups.setdefault(key,{"symbol":symbol,"version":version,"status":status,"setup":key[3],"samples":0,"target":0,"stop":0,"other":0})
        g["samples"]+=1
        g["target"]+=o.get("result")=="target_close"
        g["stop"]+=o.get("result")=="stop_close"
        g["other"]+=o.get("result") not in ("target_close","stop_close")
    return {"rows":result,"summary":list(groups.values()),"comparison":comparison(path)}


def comparison(path):
    with sqlite3.connect(path,timeout=3) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='delta_setup_trials'").fetchone():return []
        rows=con.execute("SELECT payload,outcome FROM delta_setup_trials WHERE outcome IS NOT NULL").fetchall()
    groups={}
    for payload,outcome in rows:
        c=json.loads(payload);o=json.loads(outcome)
        if not c["price_baseline"]:continue
        for name,passed in (("Price only",True),("Price + flow",c["flow_pass"]),("Price + GEX",c["gamma_pass"]),("Price + flow + GEX",c["flow_pass"] and c["gamma_pass"])):
            if not passed:continue
            g=groups.setdefault(name,{"model":name,"samples":0,"targets":0,"sum_r":0.})
            g["samples"]+=1;g["targets"]+=o["result"]=="target";g["sum_r"]+=o["close_r"]
    return [dict(g,avg_r=g["sum_r"]/g["samples"]) for g in groups.values()]

