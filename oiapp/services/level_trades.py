"""Shared completed-bar level assessment for MRT and continuation spreads."""
from datetime import timedelta
import pandas as pd

from .delta_flow import number, ET
from .impulse_cisd import volume_ratio
from .mrt_bars import schedule_for
from .tct_engine import targets


def rules(body):
    values = {k:float(body.get(k,v)) for k,v in
              dict(level_rr=2,level_volume=1.2,level_distance=.75,level_strength=40).items()}
    if not (1<=values["level_rr"]<=10 and .5<=values["level_volume"]<=10
            and .1<=values["level_distance"]<=3 and 0<=values["level_strength"]<=100):
        raise ValueError("Invalid level thresholds")
    return values


def session_days(today):
    sessions = schedule_for((today-timedelta(days=20)).year,str(today))
    return [str(d)[:10] for d in sessions.index[-3:]]


def levels(daily, atr, through):
    """Only use anchors already known before the trigger session."""
    bars = daily.loc[daily.index.strftime("%Y-%m-%d") < through].tail(120)
    if len(bars)<21:
        return []
    points = []
    def add(price,label,weight):
        if number(price) and price>0:
            points.append((float(price),label,weight))
    for field,kind,extreme in (("High","high",max),("Low","low",min)):
        series = bars[field]
        add(series.iloc[-1],"Previous day "+kind,25)
        add(extreme(series.tail(20)),"20D "+kind,45)
        add(extreme(series.tail(60)),"60D "+kind,55)
        for period,name,weight in (("W-FRI","Week",40),("M","Month",50)):
            periods = bars.index.to_period(period)
            completed = series[periods < pd.Period(through,freq=period)]
            if not completed.empty:
                last = completed.index[-1].to_period(period)
                add(extreme(completed[completed.index.to_period(period)==last]),name+" "+kind,weight)
        rolling = series.rolling(5,center=True)
        pivots = rolling.max() if field=="High" else rolling.min()
        for price in series[series==pivots].tail(12):
            add(price,"Swing "+kind,30)
    clusters = []
    for price,label,weight in sorted(points):
        if not clusters or price-clusters[-1]["lo"]>.18*atr:
            clusters.append(dict(lo=price,hi=price,sources=[],base=0))
        z = clusters[-1]
        z["hi"] = price
        z["base"] = max(z["base"],weight)
        if label not in z["sources"]:
            z["sources"].append(label)
    for z in clusters:
        touch = (bars.Low<=z["hi"]+.1*atr) & (bars.High>=z["lo"]-.1*atr)
        outside = (bars.Close>z["hi"]+.35*atr) | (bars.Close<z["lo"]-.35*atr)
        # Count distinct visits followed by displacement within three closed bars.
        reactions = touch & ~touch.shift(1,fill_value=False)
        followed = outside.shift(-1,fill_value=False)|outside.shift(-2,fill_value=False)|outside.shift(-3,fill_value=False)
        z["reactions"] = int((reactions & followed).sum())
        z["strength"] = min(85,z.pop("base")+min(20,10*(len(z["sources"])-1))+min(20,5*z["reactions"]))
    return clusters


def positioning_check(ev, bias, dates):
    w = ev.get("windows",{}).get("1",{})
    support,opposite = w.get("support") or {},w.get("opposite") or {}
    a,b = support.get("state"),opposite.get("state")
    pair = ev.get("pair",[])
    reason = None
    if len(pair)!=2 or pair not in (dates[-2:],dates[-3:-1]):
        reason = "Missing or stale adjacent-session OI"
    elif not ev.get("same_source"):
        reason = "OI snapshots have mixed or changed providers"
    elif not a or not b:
        reason = "Insufficient matched OI on both sides"
    elif a not in ("build","stable") or b not in ("unwind","stable"):
        reason = "Conflicting or mixed local OI changes"
    elif a!="build" and b!="unwind":
        reason = "No fresh buildup or opposing unwind"
    return dict(dates=pair,put=support if bias=="bullish" else opposite,
                call=opposite if bias=="bullish" else support,confirmed=not reason,reason=reason)


def reaction(bars, zones, sign, atr, continuation, cfg):
    last = bars.iloc[-1]
    prior = bars.iloc[-5:-1]
    price = float(last.Close)
    trigger = float(prior.High.max() if sign>0 else prior.Low.min())
    confirmed = bool(sign*(price-trigger)>0 and sign*(price-last.Open)>0)
    rv = volume_ratio(bars,len(bars)-1)
    choices = []
    # Mirror bearish prices so break, hold and rejection rules are symmetric.
    closes = sign*bars.Close.iloc[-5:]
    lows = (bars.Low if sign>0 else -bars.High).iloc[-5:]
    highs = (bars.High if sign>0 else -bars.Low).iloc[-5:]
    for zone in zones:
        lo,hi = sorted([sign*zone["lo"],sign*zone["hi"]])
        distance = sign*price-hi
        if abs(distance)>cfg["level_distance"]*atr:
            continue
        touched = lows.iloc[-3:].min()<=hi+.12*atr and highs.iloc[-3:].max()>=lo
        crossed = closes.iloc[-2]<=hi and distance>0
        held = closes.iloc[-3:].min()>hi
        prior_break = any(closes.iloc[i-1]<=hi<closes.iloc[i] and
                          closes.iloc[i:].min()>hi and lows.iloc[i+1:].min()<=hi+.12*atr
                          for i in range(1,4))
        compression = (lows.iloc[:-1].is_monotonic_increasing and
                       lows.iloc[-2]>lows.iloc[0] and closes.iloc[-2]<=lo)
        kind = "Compression" if compression else "Testing"
        if continuation and distance>0:
            if prior_break:
                kind = "Break and retest"
            elif crossed:
                kind = "Breakout" if sign>0 else "Breakdown"
            elif touched and held:
                kind = "Pullback held"
        elif not continuation and touched and distance>0 and closes.iloc[0]>hi:
            kind = "Failed break" if lows.iloc[-3:].min()<lo else "Rejection"
        ready = kind not in ("Testing","Compression")
        choices.append((ready,zone["strength"],-abs(distance),kind,zone))
    result = dict(state="No nearby level",entry=price,trigger=trigger,confirmed=confirmed,rvol=rv)
    if not choices:
        return result
    ready,_,_,kind,z = max(choices,key=lambda c:c[:3])
    result.update(state=kind,zone=z,ready=ready)
    return result


def prepare(t, daily, bars, dates, cfg, continuation):
    if daily is None or bars is None or len(bars)<12:
        raise ValueError("Missing completed price history")
    def session(stamp):
        stamp = pd.Timestamp(stamp)
        if stamp.tzinfo is not None:
            stamp = stamp.tz_convert(ET)
        return str(stamp.date())
    day = session(bars.index[-1])
    if day not in dates[-2:] or session(daily.index[-1]) not in dates[-2:]:
        raise ValueError("Stale price history")
    if t.get("bar") and session(t["bar"]) not in dates[-2:]:
        raise ValueError("Stale setup candles")
    zones = levels(daily,t["atr"],day)
    sign = 1 if t["bias"]=="bullish" else -1
    return zones,reaction(bars,zones,sign,t["atr"],continuation,cfg)


def evaluate(t, daily, bars, p, ev, dates, cfg, continuation, prepared=None):
    """Store evidence even on rejection. Never infer trade direction from OI alone."""
    sign = 1 if t["bias"]=="bullish" else -1
    atr = t["atr"]
    t["fresh_oi"] = positioning_check(ev,t["bias"],dates)
    zones,result = prepared or prepare(t,daily,bars,dates,cfg,continuation)
    t["level_plan"] = result
    t.update(entry_confirmed=result["confirmed"], entry=result["entry"],stop=None,tp1=None,tp2=None)
    z = result.get("zone")
    if not z:
        return "No nearby structural level or entry already extended"
    x = result["entry"]
    edge = z["lo"] if sign>0 else z["hi"]
    wall = p["put_gamma_wall" if sign>0 else "call_gamma_wall"]
    result["strength"] = z["strength"] + (15 if wall and abs(wall-edge)<=.3*atr else 0)
    low,high = float(bars.Low.tail(3).min()),float(bars.High.tail(3).max())
    stop = (min(edge,low) if sign>0 else max(edge,high))-sign*.1*atr
    t["stop"] = stop
    risk = sign*(x-stop)
    ahead = {}
    for other in zones:
        if other is z:
            continue
        near = other["lo"] if sign>0 else other["hi"]
        if sign*(near-x)>0:
            ahead[near] = ", ".join(other["sources"])
        elif other["lo"]<=x<=other["hi"]:
            return "Entry inside another structural zone"
    goal = targets(p["rows"],x,atr,t["bias"],0)
    if goal:
        ahead[goal["wall"]] = "Options concentration: "+", ".join(goal["evidence"])
        if goal["next_wall"]:
            ahead.setdefault(goal["next_wall"],"Options concentration")
    if not continuation:
        for key in ("ema13","ema50"):
            if sign*(t[key]-x)>0:
                ahead.setdefault(t[key],key.upper())
    ordered = sorted(ahead,key=lambda k:sign*(k-x))
    if ordered and risk>0:
        target = ordered[0]-sign*.05*atr
        result.update(next_level=ordered[0],target_source=ahead[ordered[0]],room_atr=sign*(target-x)/atr)
        t.update(tp1=target,tp2=ordered[1] if len(ordered)>1 else None,underlying_rr=sign*(target-x)/risk)
    if not result["ready"]:
        return "Awaiting level reaction"
    if not result["confirmed"]:
        return "Awaiting completed four-bar structure break"
    if not result["rvol"] or result["rvol"]<cfg["level_volume"]:
        return "Insufficient entry volume confirmation"
    if result["strength"]<cfg["level_strength"]:
        return "Insufficient level strength"
    if not ordered or risk<=0 or t["underlying_rr"]<cfg["level_rr"]:
        return "Insufficient room to next level"
    if abs(x-t["spot"])>atr or abs(x-result["trigger"])>.5*atr:
        return "Late entry or stale setup price"
    if not t["fresh_oi"]["confirmed"]:
        return t["fresh_oi"]["reason"]
    if str(p.get("fetch_ts"))[:10]!=t["fresh_oi"]["dates"][-1]:
        return "Positioning snapshot mismatch"
    return None
