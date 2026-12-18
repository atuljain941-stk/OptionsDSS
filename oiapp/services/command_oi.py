"""Read-only daily OI changes for the Command Center. No broker requests."""
from collections import defaultdict
from datetime import date, timedelta
import sqlite3
from .delta_flow import number
from .mrt_bars import schedule_for

SYMBOLS = ("SPY", "QQQ", "IWM")


def sessions(now):
    day = str(now.date())
    calendar = schedule_for(now.year-1, day)
    dates = [str(t)[:10] for t in calendar.index[-4:]]
    if len(dates)<3:
        raise ValueError("Missing NYSE calendar")
    trading = dates[-1]==day
    # Last completed close is the anchor for both comparisons.
    close_day = dates[-2] if trading and now < calendar.market_close.iloc[-1] else dates[-1]
    return dates, trading, close_day


def snapshots(c, symbol, dates, start, end, source):
    # Backfills can use different fetch times per expiration. Select exactly
    # one capture per source, expiration and day before comparing contracts.
    result = defaultdict(dict)
    query = f"""SELECT date,expiration,fetch_ts,{source},type,strike,oi
        FROM options WHERE symbol=? AND date IN (?,?,?) AND expiration BETWEEN ? AND ?
        AND fetch_ts IS NOT NULL ORDER BY date, expiration, fetch_ts DESC"""
    stamps = {}
    for day,expiry,stamp,provider,kind,k,oi in c.execute(query,(symbol,*dates[-3:],start,end)):
        key = (day,expiry,provider or "default")
        if stamp[:10]!=day or stamps.setdefault(key,stamp)!=stamp:
            continue
        side = str(kind).lower()[:1]
        k,oi = number(k),number(oi)
        if side not in ("c","p") or not k or k<0 or oi is None or oi<0 or not oi.is_integer():
            continue
        contracts = result[key]
        contract = (side,k)
        # Ambiguous duplicates cannot establish a trustworthy change.
        contracts[contract] = int(oi) if contract not in contracts else None
    return result


def compare(data, before, after, close):
    best = {}
    for (day,expiry,provider), current in data.items():
        if day!=after:
            continue
        prior = data.get((before,expiry,provider),{})
        keys = [k for k in current.keys() & prior.keys() if current[k] is not None and prior[k] is not None]
        if not keys:
            continue
        # Two providers may cover the same expiry. Prefer wider matched coverage.
        rank = (len(keys),provider=="tastytrade",provider)
        if expiry not in best or rank>best[expiry][0]:
            best[expiry] = rank,current,prior,keys
    if not best:
        return None
    totals = {"c":0,"p":0}
    levels = defaultdict(lambda:dict(c=None,p=None,call_oi=0,put_oi=0))
    matched = possible = 0
    for _,current,prior,keys in best.values():
        matched += len(keys)
        possible += len(current.keys() | prior.keys())
        for side,k in keys:
            change = current[side,k]-prior[side,k]
            totals[side] += change
            if abs(k/close-1) > .03000001:
                continue
            level = levels[k]
            level[side] = (level[side] or 0)+change
            level["call_oi" if side=="c" else "put_oi"] += current[side,k]
    rows = [dict(strike=k,**v) for k,v in sorted(levels.items())]
    def strongest(side, direction):
        candidates = [r for r in rows if (r[side] or 0)*direction>0]
        if direction>0:
            candidates = [r for r in candidates if (r["strike"]-close)*(1 if side=="c" else -1)>0]
        return sorted(candidates,key=lambda r:(-direction*r[side],abs(r["strike"]-close)))[:2]
    return dict(before=before,after=after,totals=totals,matched=matched,possible=possible,
                expiries=sorted(best),rows=rows,below=strongest("p",1),above=strongest("c",1),
                put_drop=strongest("p",-1),call_drop=strongest("c",-1))


def overview(c, now, horizon=7, mode="latest"):
    dates,trading,close_day = sessions(now)
    start = str(now.date())
    end = str(now.date()+timedelta(days=horizon))
    cols = {r[1] for r in c.execute("PRAGMA table_info(options)")}
    source = "data_source" if "data_source" in cols else "NULL"
    output = []
    for symbol in SYMBOLS:
        item = dict(symbol=symbol,close_day=close_day)
        output.append(item)
        try:
            row = c.execute("SELECT close FROM price_cache WHERE symbol=? AND date=? LIMIT 1",
                            (symbol,close_day)).fetchone()
            close = number(row[0]) if row else None
            if not close or close<=0:
                item["error"] = "Missing saved close for "+close_day
                continue
            item["close"] = close
            data = snapshots(c,symbol,dates,start,end,source)
            pairs = [(dates[-2],dates[-1])]
            if trading:
                pairs.append((dates[-3],dates[-2]))
                if mode=="prior":
                    pairs = pairs[1:]
            for before,after in pairs:
                change = compare(data,before,after,close)
                if change:
                    item.update(change,prior=after!=start)
                    break
            else:
                item["error"] = "No matching saved contracts across adjacent sessions"
        except sqlite3.Error:
            item["error"] = "Saved OI or prices unavailable"
    return dict(items=output,start=start,end=end)
