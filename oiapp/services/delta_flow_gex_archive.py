"""Additive gamma snapshots for explicitly active flow collectors."""
import json
import sqlite3
from datetime import datetime
from .delta_flow import ET


def capture(path, symbol, expiry, day):
    from ..scanners.gex_pine_export import _market_overview_row
    row = _market_overview_row(symbol, expiry)
    if row.get("expiry") != expiry:
        raise ValueError("Gamma expiry mismatch")
    walls = {}
    for side in ("call","put"):
        walls[side] = sorted((v for v in row.get("gamma_by_strike",[]) if v.get(side,0)>0),
                             key=lambda v:-v[side])[:2]
    payload = {k:row.get(k) for k in ("symbol","expiry","spot","chain_asof","chain_source","gex_quality","net_gex","gamma_flip","regime")}
    payload["walls"] = walls
    payload["gamma_by_strike"] = row.get("gamma_by_strike",[])
    payload["captured_at"] = datetime.now(ET).isoformat()
    with sqlite3.connect(path,timeout=3) as con:
        con.execute("""CREATE TABLE IF NOT EXISTS delta_flow_gex_snapshots (
            symbol TEXT, expiry TEXT, day TEXT, captured_at TEXT, payload TEXT NOT NULL,
            PRIMARY KEY(symbol,expiry,day,captured_at))""")
        previous = latest(con,symbol,expiry,day)
        payload["wall_changes"] = compare(previous,payload)
        con.execute("INSERT OR IGNORE INTO delta_flow_gex_snapshots VALUES(?,?,?,?,?)",
                    (symbol,expiry,day,payload["captured_at"],json.dumps(payload,allow_nan=False)))
    return payload


def latest(con,symbol,expiry,day,prior=False):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='delta_flow_gex_snapshots'").fetchone():
        return None
    op = "<" if prior else "="
    row = con.execute(f"SELECT payload FROM delta_flow_gex_snapshots WHERE symbol=? AND expiry=? AND day{op}? ORDER BY day DESC,captured_at DESC LIMIT 1",(symbol,expiry,day)).fetchone()
    return json.loads(row[0]) if row else None


def compare(previous,current):
    if not previous or previous.get("gex_quality")!="OK" or current.get("gex_quality")!="OK":
        return []
    old = {v["strike"]:v for v in previous.get("gamma_by_strike",[])}
    result = []
    for side,walls in current.get("walls",{}).items():
        prior = (previous.get("walls") or {}).get(side,[])
        for i,wall in enumerate(walls):
            strike = wall["strike"]
            before = old.get(strike,{}).get(side)
            after = wall[side]
            change = (after-before)/before*100 if before and before>0 else None
            result.append({"side":side,"rank":i+1,"strike":strike,"exposure":after,
                           "change_pct":change,"prior_rank_strike":prior[i]["strike"] if i<len(prior) else None,
                           "read":"strengthening" if change is not None and change>=10 else "weakening" if change is not None and change<=-10 else "stable" if change is not None else "no comparable strike"})
    return result
