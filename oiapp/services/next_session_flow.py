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
