"""Stored-chain exposure estimates, not observed dealer inventory."""
import math
import json
import sqlite3
from . import analytics_cache as ac
from statistics import median
from datetime import date, datetime, time
from zoneinfo import ZoneInfo
from ..db import _connect

def _number(v):
    try:
        v = float(v)
        return v if math.isfinite(v) else None
    except (ValueError, TypeError):
        return None

def _positive(v):
    v = _number(v)
    return v if v is not None and v > 0 else None


def _years_to_expiry(exp, stamp):
    # Existing collector timestamps are local wall-clock strings; use ET
    # for legacy naive stamps. Explicit timezone offsets are respected.
    try:
        et = ZoneInfo("America/New_York")
        at = datetime.fromisoformat(str(stamp))
        at = at.replace(tzinfo=et) if at.tzinfo is None else at.astimezone(et)
        end = datetime.combine(date.fromisoformat(exp), time(16), tzinfo=et)
        t = (end-at).total_seconds() / (365.0*86400)
        return t if t > 0 else None
    except (ValueError, TypeError):
        return None


def _model_greeks(spot, strike, iv, years, side):
    # Both stored provider IV fields are decimal fractions. No default IV,
    # no one-day floor for 0DTE, and no invented Greeks after expiry.
    if not all(v is not None and v > 0 for v in (spot,strike,iv,years)) or iv > 3:
        return None, None
    sig = iv * math.sqrt(years)
    d1 = (math.log(spot/strike) + .5*sig*sig) / sig
    cdf = .5*(1+math.erf(d1/math.sqrt(2)))
    gamma = math.exp(-.5*d1*d1)/(math.sqrt(2*math.pi)*spot*sig)
    return (cdf if side=="c" else cdf-1), gamma


def _reference_spot(con,symbol,day,stamp,rows):
    spots = [v for row in rows if (v := _positive(row[5])) is not None]
    if spots:
        return median(spots), "snapshot"
    # Only earlier, same-session stored quotes, never today's live price
    # for an old snapshot. Keep fallback provenance explicit.
    if stamp:
        other = con.execute("""SELECT underlying FROM options
            WHERE symbol=? AND date=? AND underlying>0
            AND julianday(fetch_ts)<=julianday(?)
            AND julianday(fetch_ts)>=julianday(?)-30.0/1440
            ORDER BY julianday(fetch_ts) DESC LIMIT 1""",(symbol,day,stamp,stamp)).fetchone()
        if other and _positive(other[0]):
            return _positive(other[0]), "nearby_saved_quote"
    try:
        old = con.execute("SELECT close FROM price_cache WHERE symbol=? AND date<? AND date>=date(?,'-7 days') AND close>0 ORDER BY date DESC LIMIT 1",(symbol,day,day)).fetchone()
        if old and _positive(old[0]):
            return _positive(old[0]), "prior_close_reference"
    except sqlite3.Error:
        pass
    return None, "missing"


def _cell(side,k,oi,delta,gamma,spot,iv,spot_source,years):
    oi,delta,gamma,iv = map(_number,(oi,delta,gamma,iv))
    oi = oi if oi is not None and oi>=0 else None
    delta = delta if delta is not None and ((0<=delta<=1) if side=="c" else (-1<=delta<=0)) else None
    gamma = gamma if gamma is not None and gamma>=0 else None
    ds,gs = ("provider" if delta is not None else "missing"),("provider" if gamma is not None else "missing")
    if spot_source in ("snapshot","nearby_saved_quote") and (delta is None or gamma is None):
        md,mg = _model_greeks(spot,k,iv,years,side)
        if delta is None and md is not None: delta,ds = md,"model"
        if gamma is None and mg is not None: gamma,gs = mg,"model"
    sign = 1 if side=="c" else -1
    gu = gamma*100*spot**2*.01*sign if gamma is not None and spot else None
    du = abs(delta)*100*spot*sign if delta is not None and spot else None
    return {"oi":oi,"gamma":gu*oi if gu is not None and oi is not None else None,
            "delta":du*oi if du is not None and oi is not None else None,
            "spot":spot,"iv":iv,"gamma_unit":gu,"delta_unit":du,
            "gamma_source":gs,"delta_source":ds,"spot_source":spot_source,
            "years":years}


def workspace(symbol, expiries, strikes, days=5, latest=None, prior=None):
    con = _connect()
    cache = None
    try:
        con.execute("BEGIN")
        snapshots = {}
        cache = None
        try:
            cache = ac.connect()
            identity = con.execute('SELECT id FROM analytics_source_identity LIMIT 1').fetchone()
        except sqlite3.Error:
            identity = None
        hits = 0
        for exp in expiries:
            dates = con.execute("""SELECT date,fetch_ts FROM (
                SELECT date,fetch_ts,ROW_NUMBER() OVER (PARTITION BY date ORDER BY julianday(fetch_ts) DESC,fetch_ts DESC) AS rn
                FROM options WHERE symbol=? AND expiration=? AND (? IS NULL OR date<=?)
                GROUP BY date,fetch_ts) WHERE rn=1 ORDER BY date DESC LIMIT ?""",
                (symbol,exp,latest,latest,days+1)).fetchall()
            if prior and prior not in [r[0] for r in dates]:
                dates += con.execute("""SELECT date,fetch_ts FROM options
                    WHERE symbol=? AND expiration=? AND date=? GROUP BY date,fetch_ts
                    ORDER BY julianday(fetch_ts) DESC,fetch_ts DESC LIMIT 1""",
                    (symbol,exp,prior)).fetchall()
            for day,stamp in dates:
                key_cache = exp + ":" + day
                source = None
                if identity and cache:
                    try:
                        rev = con.execute("SELECT revision FROM analytics_oi_date_revision WHERE symbol=? AND date=?", (symbol,day)).fetchone()
                        source = identity[0]+":"+str(rev[0] if rev else 0)+":"+str(stamp)
                        hit = cache.execute("SELECT payload FROM summaries WHERE kind='positioning_chain_v3' AND symbol=? AND cutoff=? AND version=? AND source=?", (symbol,key_cache,ac.VERSION,source)).fetchone()
                        if hit:
                            snapshots[exp,day] = {(side,k):cell for side,k,cell in json.loads(hit[0])}
                            hits += 1
                            continue
                    except (sqlite3.Error,ValueError,TypeError):
                        source = None
                rows = con.execute("""SELECT type,strike,oi,delta,gamma,underlying,iv
                    FROM options WHERE symbol=? AND expiration=? AND date=?
                    AND fetch_ts IS ?""",(symbol,exp,day,stamp)).fetchall()
                cells = {}
                ref_spot, ref_source = _reference_spot(con,symbol,day,stamp,rows)
                years = _years_to_expiry(exp,stamp)
                for typ,k,oi,delta,gamma,spot,iv in rows:
                    side = str(typ).lower()[:1]
                    k = _number(k)
                    if side not in ("c","p") or k is None:
                        continue
                    key = (side,k)
                    if key in cells:
                        raise ValueError("Ambiguous duplicate strike/type in saved chain")
                    own_spot = _positive(spot)
                    cells[key] = _cell(side,k,oi,delta,gamma,own_spot or ref_spot,iv,
                                       "snapshot" if own_spot else ref_source,years)
                snapshots[exp,day] = cells
                if source and cache and ref_source == 'snapshot':
                    try:
                        cache.execute("INSERT OR REPLACE INTO summaries VALUES(?,?,?,?,?,?)",("positioning_chain_v3",symbol,key_cache,ac.VERSION,source,json.dumps([[side,k,cell] for (side,k),cell in cells.items()],allow_nan=False)))
                        cache.commit()
                    except (sqlite3.Error,ValueError):
                        cache.rollback()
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
        all_cells = [cell for exp in expiries for cell in snapshots[exp,now].values()]
        coverage = {metric: {"available":sum(cell.get(metric) is not None for cell in all_cells),
                    "provider":sum(cell.get(metric) is not None and cell.get(metric+"_source")=="provider" for cell in all_cells),
                    "model":sum(cell.get(metric) is not None and cell.get(metric+"_source")=="model" for cell in all_cells),
                    "total":len(all_cells)} for metric in ("gamma","delta")}
        spot_sources = {src:sum(cell.get("spot_source")==src for cell in all_cells)
                        for src in ("snapshot","nearby_saved_quote","prior_close_reference","missing")}
        oi_by_strike = {}
        for exp in expiries:
            for (side,k),cell in snapshots[exp,now].items():
                if cell["oi"] is not None:
                    oi_by_strike[side,k] = oi_by_strike.get((side,k),0)+cell["oi"]
        if oi_by_strike and all(cell["oi"] is not None for cell in all_cells):
            candidates = sorted({k for side,k in oi_by_strike})
            summary["max_pain"] = min(candidates,key=lambda x:sum(oi*max(0,x-k if side=="c" else k-x) for (side,k),oi in oi_by_strike.items()))
        else:
            summary["max_pain"] = None
        contracts = []
        for exp in expiries:
            for (side,k),cell in snapshots[exp,now].items():
                iv = cell.get("iv")
                if cell.get("oi") == 0:
                    continue
                if iv is None or not 0 < iv <= 3 or cell.get("oi") is None or k <= 0 or not cell.get("years"):
                    contracts = None
                    break
                contracts.append((side,k,cell["oi"],cell["years"],iv))
            if contracts is None:
                break
        summary["gamma_flip"] = None
        if contracts and summary["spot"] and not spot_sources.get("prior_close_reference") and not spot_sources.get("missing"):
            prev = None
            crossings = []
            for i in range(41):
                spot = summary["spot"]*(.9+i*.005)
                g = sum(_model_greeks(spot,k,iv,years,side)[1]*oi*(1 if side=="c" else -1) for side,k,oi,years,iv in contracts)
                if prev and prev[1]*g<0:
                    crossings.append(prev[0]+(spot-prev[0])*abs(prev[1])/(abs(prev[1])+abs(g)))
                prev = (spot,g)
            if crossings:
                summary["gamma_flip"] = round(min(crossings,key=lambda x:abs(x-summary["spot"])),2)
        summary["iv_rank"] = None
        if not latest or latest == date.today().isoformat():
            from .iv_context import option_iv_context
            iv = option_iv_context(symbol)
            summary["iv_rank"] = iv.get("iv_rank") if not iv.get("iv_rank_estimated") and str(iv.get("iv_rank_source","")).startswith("option") else None
        for metric in ("gamma","delta"):
            a,b = totals(metric,"c"), totals(metric,"p")
            summary["net_"+metric] = a+b if a is not None and b is not None else None
        from .positioning_readout import analyze
        analysis = analyze(snapshots,expiries,now,before,summary,coverage,spot_sources)
        return {"coverage":coverage,"spot_sources":spot_sources,"analysis":analysis,"cache_hits":hits,"summary":summary,"strikes":strikes,"expiries":expiries,"latest":now,"prior":before,"dates":dates[1:],"metrics":out}
    finally:
        if cache is not None:
            cache.close()
        con.close()
