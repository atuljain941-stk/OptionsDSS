"""Point-in-time Momentum Radar decisions. All market timestamps are ET."""
import math
from statistics import NormalDist
import pandas as pd
from .delta_flow import ET, number
from . import radar_liquidity as liquidity
from .impulse_cisd import volume_ratio

OHLCV = dict(Open="first", High="max", Low="min", Close="last", Volume="sum")


def bars(frame, now):
    """Yahoo stamps the open. Drop incomplete buckets, gaps and extended hours."""
    f = frame[list(OHLCV)].dropna().sort_index()
    f.index = f.index.tz_convert(ET)
    f = f.between_time("09:30", "16:00", inclusive="left")
    f = f[(f.index.second == 0) & ~f.index.duplicated(keep=False)]
    f = f[f.index + pd.Timedelta(minutes=1) <= now]

    def group(n):
        grouped = f.resample(f"{n}min", origin="start_day", offset="30min")
        return grouped.agg(OHLCV).loc[grouped.size() == n]

    two = group(2)
    if two.empty or two.index[-1].date() != now.date() or not 120 <= (now-two.index[-1]).total_seconds() < 240:
        raise ValueError("Waiting for current completed 2m")
    if not (two.Low.gt(0) & two.High.ge(two[["Open","Close"]].max(axis=1))
            & two.Low.le(two[["Open","Close"]].min(axis=1))).tail(7).all():
        raise ValueError("Invalid execution bars")
    today = two[two.index.date == now.date()]
    if today.index[0].strftime("%H:%M") != "09:30":
        raise ValueError("Missing opening bar")
    return two, group(15), group(60), float(today.Close.iloc[-1]/today.Open.iloc[0]-1)


def signal(item, data, market, sector, minimum):
    two, quarter, hour, change = data
    last = two.iloc[-1]
    sign = 1 if last.Close > last.Open else -1
    if sign*market < 0 or sign*sector < 0 or sign*(change-market) < 0 or sign*(change-sector) < 0:
        raise ValueError("Regime or relative strength")
    rv = volume_ratio(two.reset_index(drop=True), len(two)-1)
    if not rv or rv < 1.25:
        raise ValueError("Volume")
    prev = two.iloc[-4:-1]
    current = two[two.index.date == two.index[-1].date()]
    if len(prev) < 3 or current.tail(7).index.to_series().diff().dropna().ne(pd.Timedelta(minutes=2)).any():
        raise ValueError("Missing structure")
    # Open of the first candle of the most recent opposing delivery run.
    delivery = None
    for row in reversed(list(two.iloc[-7:-1].itertuples())):
        if sign*(row.Close-row.Open) < 0:
            delivery = row.Open
        elif delivery is not None:
            break
    level = prev.High.max() if sign > 0 else prev.Low.min()
    if (delivery is None or sign*(prev.Close.iloc[-1]-delivery)>0 or sign*(last.Close-delivery) <= 0
            or sign*(last.Close-level) <= 0 or sign*(last.Close-last.Open)<=0):
        raise ValueError("Awaiting CISD and swing break")
    # Use structure known before the trigger, never its own wick as a target.
    quarter = quarter[quarter.index + pd.Timedelta(minutes=15) <= two.index[-1]]
    hour = hour[hour.index + pd.Timedelta(hours=1) <= two.index[-1]]
    q = quarter.iloc[-1]
    h = hour.iloc[-1]
    continuation = sign*(q.Close-q.Open) > 0 and sign*(h.Close-h.Open) > 0
    if not continuation:
        reclaim = q.High if sign > 0 else q.Low
        if sign*(last.Close-reclaim) <= 0 or sign*(prev.Close.iloc[-1]-reclaim) > 0:
            raise ValueError("Awaiting 15m CHoCH")
    stop = min(last.Low, prev.Low.min()) if sign > 0 else max(last.High, prev.High.max())
    entry = float(last.Close)
    atr = item["atr"]
    if not 0 < sign*(entry-stop) <= .32*atr or sign*(entry-level) > .12*atr:
        raise ValueError("Late or wide")
    levels = item["levels"] + [q.High, q.Low, h.High, h.Low]
    opening = quarter[quarter.index.date == two.index[-1].date()]
    if len(opening):
        levels.extend([opening.High.iloc[0], opening.Low.iloc[0]])
    ahead = sorted({float(x) for x in levels if sign*(x-entry)>0}, reverse=sign<0)
    if not ahead or (ahead[0]-entry)/(entry-stop) < minimum:
        raise ValueError("Insufficient room to S/R")
    score = 50 + min(20, round(rv*5)) + 15*(sign == item["daily"]) + 15*(sign == item["weekly"])
    return dict(symbol=item["symbol"], sign=sign, setup="Continuation BOS" if continuation else "Failed momentum CHoCH",
                bar=two.index[-1].isoformat(), entry=entry, stop=float(stop), target=ahead[0],
                score=int(score), pop=None, rvol=round(rv,2), cisd=float(delivery), level=float(level))


def support(plan, p, previous, today, minimum):
    """OI is a proxy. Falling opposing OI cannot distinguish covering from unwinding."""
    if not p or str(p["fetch_ts"])[:10] not in (previous,today) or not p["prior_fetch"]:
        raise ValueError("Stale positioning")
    s, x = plan["sign"], plan["entry"]
    near = [r for r in p["rows"] if abs(r["strike"]/x-1)<=.04 and r["oi_change"] is not None]
    kind = "p" if s>0 else "c"
    build = sum(r["oi_change"] for r in near if r["kind"]==kind)
    unwind = -sum(r["oi_change"] for r in near if r["kind"]!=kind)
    floor, ceiling = p["put_gamma_wall"], p["call_gamma_wall"]
    if not floor or not ceiling or not floor < x < ceiling or build+unwind <= 0 or max(build,unwind)<50:
        raise ValueError("OI/GEX unconfirmed")
    target = min(ceiling,plan["target"]) if s>0 else max(floor,plan["target"])
    if (target-x)/(x-plan["stop"]) < minimum:
        raise ValueError("Gamma wall too near")
    plan.update(target=target, build=build, unwind=unwind, walls=[floor,ceiling], snapshot=p["fetch_ts"])


def price(x, k, years, vol, s):
    sd = vol*math.sqrt(years)
    d = math.log(x/k)/sd + sd/2
    cdf = NormalDist().cdf
    return s*(x*cdf(s*d)-k*cdf(s*(d-sd)))


def contract(plan, tape, strikes, expiry, now, minimum, cfg=liquidity.DEFAULTS):
    s, x = plan["sign"], tape.get("spot")
    if not tape.get("qualified") or s*tape["delta"] <= 0 or not x or not math.isfinite(x):
        raise ValueError("Live delta unconfirmed")
    risk = s*(x-plan["stop"])
    reward = s*(plan["target"]-x)
    if risk<=0 or reward < minimum*risk or s*(x-plan["level"])<=0 or abs(x-plan["entry"])>.3*risk:
        raise ValueError("Entry moved")
    years = (pd.Timestamp(expiry,tz=ET)+pd.Timedelta(hours=16)-now).total_seconds()/31536000
    side = "call" if s>0 else "put"
    choices = []
    for k in strikes:
        q = tape["quotes"].get(f"{side}:{float(k)}")
        if not q or not 0<s*(k/x-1)<=.030000001:
            continue
        if any(not 0<=now.timestamp()-(number(q.get(field)) or 0)<=cfg["quote_age"]
               for field in ("timestamp","greek_time")):
            continue
        if (number(q.get("day_volume")) or 0)<cfg["live_volume"] or not liquidity.liquid_delta(q.get("delta"),s,cfg):
            continue
        a,b = q["ask"],q["bid"]
        if liquidity.spread(b,a)>cfg["live_spread"]+1e-8:
            continue
        # Fit IV to the live mid. Stress a 5% relative IV decline and 30 minutes
        # of decay, cross half spread on exit and pay the full ask on entry.
        lo,hi = .03,3.
        mid = (a+b)/2
        if not price(x,k,years,lo,s)<mid<price(x,k,years,hi,s):
            continue
        for _ in range(30):
            v = (lo+hi)/2
            if price(x,k,years,v,s)<mid:
                lo = v
            else:
                hi = v
        def pnl(y):
            return max(0, price(y,k,years-1800/31536000,.95*v,s)-(a-b)/2)-a
        gain, loss = pnl(plan["target"]), -pnl(plan["stop"])
        if gain>0 and loss>0 and gain/loss >= 1:
            choices.append(dict(option=f"{expiry} {k:g} {side}", ask=a, estimate=round(100*gain/a,1),
                                option_rr=round(gain/loss,2), spread=a-b, contract_delta=q["delta"],
                                day_volume=q["day_volume"], spread_pct=round(liquidity.spread(b,a),2)))
    if not choices:
        raise ValueError("No liquid OTM scenario")
    return dict(plan, **max(choices,key=lambda c:c["option_rr"]), spot=x, rr=round(reward/risk,2),
                delta=tape["delta"], first=x+s*risk)


def message(p):
    return ("{symbol} {setup} | {option} ask {ask:.2f} | entry {spot:.2f} invalid {stop:.2f} "
            "T1 {first:.2f} T2 {target:.2f} | est T2 {estimate:+.1f}% | R/R underlying {rr} option {option_rr}").format(**p)
