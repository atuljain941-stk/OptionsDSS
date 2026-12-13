"""Stored-chain exposure estimates, not observed dealer inventory."""
import math
from collections import defaultdict
from ..db import _connect

def _number(v):
    try:
        v = float(v)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None

def workspace(symbol, expiries, strikes, days=5, latest=None, prior=None):
    con = _connect()
    try:
        con.execute("BEGIN")
        snapshots = {}
        for exp in expiries:
            dates = con.execute("""SELECT date,MAX(fetch_ts) FROM options
                WHERE symbol=? AND expiration=? AND (? IS NULL OR date<=?)
                GROUP BY date ORDER BY date DESC LIMIT ?""",
                (symbol,exp,latest,latest,days+1)).fetchall()
            if prior and prior not in [r[0] for r in dates]:
                dates += con.execute("""SELECT date,MAX(fetch_ts) FROM options
                    WHERE symbol=? AND expiration=? AND date=? GROUP BY date""",
                    (symbol,exp,prior)).fetchall()
            for day,stamp in dates:
                rows = con.execute("""SELECT type,strike,oi,delta,gamma,underlying
                    FROM options WHERE symbol=? AND expiration=? AND date=?
                    AND fetch_ts IS ?""",(symbol,exp,day,stamp)).fetchall()
                cells = {}
                for typ,k,oi,delta,gamma,spot in rows:
                    side = str(typ).lower()[:1]
                    k = _number(k)
                    if side not in ("c","p") or k is None:
                        continue
                    key = (side,k)
                    if key in cells:
                        raise ValueError("Ambiguous duplicate strike/type in saved chain")
                    oi,delta,gamma,spot = map(_number,(oi,delta,gamma,spot))
                    g = gamma*oi*100*spot**2*.01*(1 if side=="c" else -1) if gamma is not None and oi is not None and spot and gamma>=0 else None
                    d = abs(delta)*oi*100*spot*(1 if side=="c" else -1) if delta is not None and oi is not None and spot and abs(delta)<=1 else None
                    cells[key] = {"oi":oi,"gamma":g,"delta":d}
                snapshots[exp,day] = cells
        if not expiries or any(not any(e==exp for e,d in snapshots) for exp in expiries):
            raise ValueError("Saved chain missing for selected expiry")
        common = set.intersection(*(set(d for e,d in snapshots if e==exp) for exp in expiries))
        dates = sorted(common)
        if not dates:
            raise ValueError("No common saved snapshot date across selected expiries")
        now = dates[-1]
        before = prior if prior in common and prior<now else (dates[-2] if len(dates)>1 and not prior else None)
        def value(day,side,k,metric):
            vals = [snapshots[exp,day].get((side,k),{}).get(metric) for exp in expiries]
            return sum(vals) if all(v is not None for v in vals) else None
        def diff(a,b):
            return a-b if a is not None and b is not None else None
        out = {}
        for metric in ("oi","gamma","delta"):
            out[metric] = {}
            for side in ("c","p"):
                current = [value(now,side,k,metric) for k in strikes]
                previous = [value(before,side,k,metric) for k in strikes] if before else [None]*len(strikes)
                out[metric][side] = current
                out[metric][side+"_change"] = [diff(a,b) for a,b in zip(current,previous)]
                out[metric][side+"_history"] = [[diff(value(b,side,k,metric),value(a,side,k,metric)) for k in strikes] for a,b in zip(dates,dates[1:])]
        return {"strikes":strikes,"expiries":expiries,"latest":now,"prior":before,"dates":dates[1:],"metrics":out}
    finally:
        con.close()
