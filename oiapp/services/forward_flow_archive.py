"""Explicitly collected forward snapshots; no startup migration or scheduler."""
import json
import sqlite3


def ranking(rows):
    eligible = [r for r in rows if r.get("coverage",0)>=.7 and r.get("delta") is not None]
    return {"positive":sorted((r for r in eligible if r["delta"]>0),key=lambda r:-r["delta"])[:5],
            "negative":sorted((r for r in eligible if r["delta"]<0),key=lambda r:r["delta"])[:5]}


def summary(rows, state):
    volume=sum(r["volume"] for r in rows)
    classified=sum(r["classified_volume"] for r in rows)
    coverage=classified/volume if volume else 0
    net=sum(r["delta"] for r in rows if r["delta"] is not None) if classified else None
    qualified=coverage>=.7 and not state.get("gap") and not state.get("corrections") and not state.get("error")
    return {"volume":volume,"coverage":coverage,"net_delta":net,
            "read":("positive observed delta" if net>0 else "negative observed delta" if net<0 else "balanced") if qualified and net is not None else "insufficient quality",
            "ranking":ranking(rows) if qualified else {"positive":[],"negative":[]},
            "note":"Observed transaction flow only; opening/closing and dealer inventory unknown."}


def save(path,symbol,state,rows):
    payload={"symbol":symbol,"day":state["day"],"expiry":state["expiry"],"window":state["window"],
             "started":state["started"],"last":state.get("last"),"status":state["status"],
             "strikes":rows,"summary":summary(rows,state)}
    with sqlite3.connect(path,timeout=2) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS forward_flow_closing (
            symbol TEXT NOT NULL, day TEXT NOT NULL, expiry TEXT NOT NULL,
            window INTEGER NOT NULL, started REAL NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(symbol,day,expiry,window,started))""")
        con.execute("""INSERT INTO forward_flow_closing VALUES(?,?,?,?,?,?)
            ON CONFLICT(symbol,day,expiry,window,started) DO UPDATE SET payload=excluded.payload""",
            (symbol,state["day"],state["expiry"],state["window"],state["started"],json.dumps(payload,allow_nan=False)))


def prior(con,symbol,target):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='forward_flow_closing'").fetchone():
        return None
    row=con.execute("""SELECT payload FROM forward_flow_closing
        WHERE symbol=? AND expiry=? AND day<? ORDER BY day DESC,started DESC LIMIT 1""",
        (symbol,target,target)).fetchone()
    return json.loads(row[0]) if row else None
