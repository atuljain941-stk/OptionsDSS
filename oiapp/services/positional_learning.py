"""Local research; expiration intrinsic payoff, not actual fills."""
import json
from datetime import datetime
from .delta_flow import ET

def ensure(c):
    c.execute("CREATE TABLE IF NOT EXISTS positional_universe(symbol TEXT PRIMARY KEY)")
    c.execute("CREATE TABLE IF NOT EXISTS positional_lifecycle(symbol TEXT PRIMARY KEY, captured TEXT, state TEXT, payload TEXT)")
    c.execute("""CREATE TABLE IF NOT EXISTS positional_trials(
        captured TEXT,symbol TEXT,expiry TEXT,trade_key TEXT,payload TEXT,outcome REAL,
        PRIMARY KEY(captured,symbol,expiry,trade_key))""")

def record(c,stamp,r):
    ensure(c)
    c.execute("INSERT OR REPLACE INTO positional_lifecycle VALUES(?,?,?,?)",(r["symbol"],stamp,r.get("status","Watch"),json.dumps(r,default=str)))
    for x in r.get("expiries",[]):
        for t in x.get("trades",[]):
            key=json.dumps([t.get(k) for k in ("strategy","short","long")])
            payload=dict(t,state=r.get("state"),qualified=x.get("status")=="Ready",spot=r.get("features",{}).get("spot"))
            c.execute("INSERT OR IGNORE INTO positional_trials VALUES(?,?,?,?,?,NULL)",(stamp,r["symbol"],x["expiry"],key,json.dumps(payload)))

def payoff(t,s):
    kind=t.get("strategy")
    if kind=="iron condor":
        try:
            p,c=map(float,t["short"].replace(" P","").replace(" C","").split("/"))
            pl,cl=map(float,t["long"].replace(" P","").replace(" C","").split("/"))
            return 100*(t["credit"]-max(p-s,0)+max(pl-s,0)-max(s-c,0)+max(s-cl,0))
        except (ValueError,KeyError,TypeError):return None
    if kind not in ("bull put","bear call","long call","long put","bull call debit spread","bear put debit spread"):return None
    sign=1 if "call" in kind else -1
    intrinsic=lambda k:max(0,sign*(s-float(k)))
    if "credit" in t:return 100*(t["credit"]-intrinsic(t["short"])+intrinsic(t["long"]))
    if "debit" in t:return 100*(intrinsic(t["long"])-(intrinsic(t["short"]) if t.get("short") is not None else 0)-t["debit"])
    return None

def research(c):
    ensure(c)
    today=datetime.now(ET).date().isoformat()
    for stamp,symbol,expiry,key,raw in c.execute("SELECT captured,symbol,expiry,trade_key,payload FROM positional_trials WHERE outcome IS NULL AND expiry<? LIMIT 2000",(today,)).fetchall():
        row=c.execute("SELECT close FROM price_cache WHERE symbol=? AND date=?",(symbol,expiry)).fetchone()
        if not row or row[0] is None:continue
        value=payoff(json.loads(raw),row[0])
        if value is not None:c.execute("UPDATE positional_trials SET outcome=? WHERE captured=? AND symbol=? AND expiry=? AND trade_key=?",(value,stamp,symbol,expiry,key))
    groups={}
    for raw,outcome in c.execute("SELECT payload,outcome FROM positional_trials WHERE outcome IS NOT NULL"):
        t=json.loads(raw);risk=t.get("max_loss")
        if not risk or risk<=0:continue
        k=t["strategy"]+(" / qualified" if t.get("qualified") else " / watch")
        g=groups.setdefault(k,dict(n=0,wins=0,total_r=0))
        g["n"]+=1;g["wins"]+=int(outcome>0);g["total_r"]+=outcome/risk
    for g in groups.values():g.update(win_rate=g["wins"]/g["n"],mean_r=g["total_r"]/g["n"])
    return {"policies":groups,"pending":c.execute("SELECT count(*) FROM positional_trials WHERE outcome IS NULL").fetchone()[0],"note":"Hypothetical expiration intrinsic payoff; correlated alternatives, no fees, assignment or execution model."}
