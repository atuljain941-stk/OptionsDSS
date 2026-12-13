"""Stored-chain exposure estimates, not observed dealer inventory."""
import math
from statistics import median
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
                    cells[key] = {"oi":oi,"gamma":g,"delta":d,"spot":spot,"gamma_unit":gamma*100*spot**2*.01*(1 if side=="c" else -1) if gamma is not None and gamma>=0 and spot else None,"delta_unit":abs(delta)*100*spot*(1 if side=="c" else -1) if delta is not None and abs(delta)<=1 and spot else None}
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
        def driven(side,k,metric):
            if not before:
                return None
            vals = []
            for exp in expiries:
                a = snapshots[exp,now].get((side,k),{})
                b = snapshots[exp,before].get((side,k),{})
                change = diff(a.get("oi"),b.get("oi"))
                unit = a.get(metric+"_unit")
                if change is None or unit is None:
                    return None
                vals.append(change*unit)
            return sum(vals)
        out = {}
        for metric in ("oi","gamma","delta"):
            out[metric] = {}
            for side in ("c","p"):
                current = [value(now,side,k,metric) for k in strikes]
                previous = [value(before,side,k,metric) for k in strikes] if before else [None]*len(strikes)
                out[metric][side] = current
                out[metric][side+"_change"] = [diff(a,b) for a,b in zip(current,previous)]
                if metric != "oi":
                    out[metric][side+"_oi_driven"] = [driven(side,k,metric) for k in strikes]
                out[metric][side+"_history"] = [[diff(value(b,side,k,metric),value(a,side,k,metric)) for k in strikes] for a,b in zip(dates,dates[1:])]
        def totals(metric,side):
            vals = [cell.get(metric) for exp in expiries for (s,k),cell in snapshots[exp,now].items() if s==side]
            return sum(vals) if vals and all(v is not None for v in vals) else None
        calls, puts = totals("oi","c"), totals("oi","p")
        spots = [cell["spot"] for exp in expiries for cell in snapshots[exp,now].values() if cell.get("spot")]
        def wall(side):
            values = {}
            for exp in expiries:
                for (s,k),cell in snapshots[exp,now].items():
                    if s==side and cell.get("oi") is not None:
                        values[k] = values.get(k,0)+cell["oi"]
            return max(values,key=values.get) if values else None
        summary = {"spot":median(spots) if spots else None,"pcr":puts/calls if calls and puts is not None else None,"call_wall":wall("c"),"put_wall":wall("p")}
        for metric in ("gamma","delta"):
            a,b = totals(metric,"c"), totals(metric,"p")
            summary["net_"+metric] = a+b if a is not None and b is not None else None
        return {"summary":summary,"strikes":strikes,"expiries":expiries,"latest":now,"prior":before,"dates":dates[1:],"metrics":out}
    finally:
        con.close()
