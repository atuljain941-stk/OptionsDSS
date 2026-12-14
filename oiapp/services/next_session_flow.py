"""Next-session flow helpers. No scheduling or inferred opening interest."""
from datetime import timedelta
from .delta_flow import number


def next_session(day):
    import pandas_market_calendars as mcal
    schedule = mcal.get_calendar("NYSE").schedule(start_date=day+timedelta(days=1), end_date=day+timedelta(days=10))
    if schedule.empty:
        raise ValueError("Next exchange session unavailable")
    return schedule.index[0].date().isoformat()


def gamma_notional(sign, size, multiplier, gamma, spot):
    size, multiplier, gamma, spot = map(number,(size,multiplier,gamma,spot))
    if sign not in (-1,1) or None in (size,multiplier,gamma,spot) or min(size,multiplier,spot)<=0 or gamma<0:
        return None
    return sign*size*multiplier*gamma*spot**2*.01


def strike_update(rows, name, strike, kind, size, side=None, delta=None, gamma=None):
    size = number(size)
    if size is None or size<=0:
        return
    row = rows.setdefault(name, {"contract":name,"strike":strike,"kind":kind,"volume":0,
        "buy":0,"sell":0,"classified_volume":0,"delta":0,"gamma":0,"gamma_volume":0})
    row["volume"] += size
    if side in (-1,1) and delta is not None:
        row["buy" if side==1 else "sell"] += size
        row["classified_volume"] += size
        row["delta"] += delta
        if gamma is not None:
            row["gamma"] += gamma
            row["gamma_volume"] += size


def summarize(rows):
    result = []
    for row in rows.values():
        r = dict(row)
        if not r["classified_volume"]:
            r["delta"] = None
        if not r["gamma_volume"]:
            r["gamma"] = None
        r["coverage"] = r["classified_volume"]/r["volume"] if r["volume"] else 0
        result.append(r)
    return sorted(result,key=lambda r:(r["strike"],r["kind"]))


def resolve_expiry(day, selection):
    from datetime import date
    if selection == "next":
        return next_session(day)
    if selection in ("weekly","next_weekly"):
        import pandas_market_calendars as mcal
        friday = day + timedelta(days=(4-day.weekday())%7)
        if friday == day:
            friday += timedelta(days=7)
        if selection == "next_weekly":
            friday += timedelta(days=7)
        schedule = mcal.get_calendar("NYSE").schedule(start_date=friday-timedelta(days=4),end_date=friday)
        if schedule.empty or schedule.index[-1].date() <= day:
            raise ValueError("Weekly expiry unavailable")
        return schedule.index[-1].date().isoformat()
    if selection in ("1","2","3","4","5","7","14"):
        return (day+timedelta(days=int(selection))).isoformat()
    target = date.fromisoformat(selection)
    if not day < target <= day+timedelta(days=45):
        raise ValueError("Custom expiry must be 1–45 calendar days ahead")
    return target.isoformat()


def enrich_oi(path, symbol, expiry, day, rows, asof=None):
    """Saved snapshot evidence only; fetch date is not publication date."""
    import sqlite3
    from datetime import datetime
    from .delta_flow import ET
    asof = asof or datetime.now(ET).isoformat()
    with sqlite3.connect(path,timeout=2) as con:
        stamps = con.execute("""SELECT MAX(CASE WHEN date(fetch_ts)<=? THEN fetch_ts END),
            MAX(CASE WHEN date(fetch_ts)>? AND datetime(fetch_ts)<=datetime(?) THEN fetch_ts END)
            FROM options WHERE symbol=? AND expiration=?""",(day,day,asof,symbol,expiry)).fetchone()
        maps=[]
        for stamp in stamps:
            values = con.execute("""SELECT strike,type,oi FROM options
                WHERE symbol=? AND expiration=? AND fetch_ts=?""",(symbol,expiry,stamp)).fetchall() if stamp else []
            m={}
            for strike,kind,oi in values:
                key=(float(strike),str(kind).lower()[:1])
                m[key]=number(oi) if key not in m else None
            maps.append(m)
    for row in rows:
        key=(row["strike"],row["kind"][0])
        old,new=maps[0].get(key),maps[1].get(key)
        row.update(oi=old,volume_oi=row["volume"]/old if old and old>0 else None,
                   later_oi=new,oi_change=new-old if old is not None and new is not None else None)
    return {"baseline_fetch":stamps[0],"later_fetch":stamps[1],"note":"Snapshot differences only; publication timing unverified."}
