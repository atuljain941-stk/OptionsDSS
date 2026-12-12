"""Persist observed session segments only; no automatic jobs or deletions."""
import json
import sqlite3
from datetime import datetime
from .delta_flow import ET


def save(path, symbol, state):
    payload = json.dumps(state, allow_nan=False)
    with sqlite3.connect(path, timeout=2) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS delta_flow_sessions (
            symbol TEXT NOT NULL, day TEXT NOT NULL, started REAL NOT NULL,
            payload TEXT NOT NULL, PRIMARY KEY(symbol,day,started))""")
        con.execute("""INSERT INTO delta_flow_sessions VALUES (?,?,?,?)
            ON CONFLICT(symbol,day,started) DO UPDATE SET payload=excluded.payload""",
            (symbol,state["day"],state["started"],payload))


def load(path, symbol, day):
    with sqlite3.connect(path, timeout=2) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='delta_flow_sessions'").fetchone():
            return None
        row = con.execute("""SELECT payload FROM delta_flow_sessions
            WHERE symbol=? AND day=? ORDER BY started DESC LIMIT 1""",(symbol,day)).fetchone()
    if not row:
        return None
    state = json.loads(row[0])
    state["bars"] = {int(k):v for k,v in state["bars"].items()}
    state["status"] = "historical"
    return state


def analytics(rows, coverage, stale, threshold=0, now=None):
    """Completed minute bars only. No calibrated probability claims."""
    now = datetime.now(ET).timestamp() if now is None else now
    points = [(datetime.fromisoformat(r["time"]).timestamp(),r) for r in rows]
    points = [(t,r) for t,r in points if t+60 <= now and r["call"] is not None and r["put"] is not None]
    momentum = []
    for minutes in (1,2,5,15,30):
        item = {"minutes":minutes,"call":None,"put":None,"net":None,"acceleration":None}
        if points:
            t,r = points[-1]
            lookup = dict(points)
            prior = lookup.get(t-minutes*60)
            older = lookup.get(t-2*minutes*60)
            if prior:
                c,p = r["call"]-prior["call"],r["put"]-prior["put"]
                item.update(call=c,put=p,net=c+p)
                if older:
                    item["acceleration"] = (c+p-(prior["call"]+prior["put"]-older["call"]-older["put"]))/minutes**2
        momentum.append(item)
    regime = "insufficient data"
    m = momentum[1]
    if coverage >= .7 and not stale and m["net"] is not None:
        c,p = m["call"],m["put"]
        regime = ("bullish" if min(c,p)>threshold else "bearish" if max(c,p)<-threshold
                  else "neutral" if max(abs(c),abs(p))<=threshold else "mixed")
    pivots = {"high":[],"low":[]}
    divergence = None
    for i in range(1,len(points)-1):
        t,r = points[i]
        left,right = points[i-1][1],points[i+1][1]
        if points[i+1][0]-t != 60 or t-points[i-1][0]!=60:
            continue
        if any(x["price"] is None for x in (left,r,right)):
            continue
        kind = "high" if r["price"]>max(left["price"],right["price"]) else "low" if r["price"]<min(left["price"],right["price"]) else None
        if not kind:
            continue
        flow = r["call"]+r["put"]
        if pivots[kind]:
            old_price,old_flow = pivots[kind][-1]
            if (kind=="high" and r["price"]>old_price and flow<old_flow) or (kind=="low" and r["price"]<old_price and flow>old_flow):
                divergence = {"kind":"bearish" if kind=="high" else "bullish","pivot":r["time"],"detected":datetime.fromtimestamp(points[i+1][0]+60,ET).isoformat()}
        pivots[kind].append((r["price"],flow))
    return {"momentum":momentum,"regime":regime,"divergence":divergence if coverage>=.7 and not stale else None}
