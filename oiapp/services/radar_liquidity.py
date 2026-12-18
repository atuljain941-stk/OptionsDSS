"""Radar liquidity policy. No provider calls and no writes."""
from collections import Counter
from datetime import date, timedelta
from math import isfinite
from .delta_flow import number

# Field, label, default, minimum, maximum, increment.
FIELDS = [
    ("total_oi", "Total OI", 20000, 1, 10**10, 1),
    ("total_volume", "Prior volume", 5000, 1, 10**10, 1),
    ("strike_oi", "Contract OI", 500, 1, 10**8, 1),
    ("strike_volume", "Prior contract volume", 100, 1, 10**8, 1),
    ("live_volume", "Today’s contract volume", 50, 1, 10**8, 1),
    ("prior_spread", "Prior spread %", 10., .1, 50, .1),
    ("live_spread", "Live spread %", 5., .1, 50, .1),
    ("per_side", "OTM strikes per side", 2, 1, 50, 1),
    ("delta_min", "Min |delta|", .25, .01, .99, .01),
    ("delta_max", "Max |delta|", .50, .01, .99, .01),
    ("dte_min", "Min DTE", 2, 1, 365, 1),
    ("dte_max", "Max DTE", 21, 1, 365, 1),
    ("quote_age", "Max quote age (s)", 15, 1, 60, 1),
]
DEFAULTS = {k:v for k,_,v,*_ in FIELDS}


def policy(body):
    out = {}
    for key,label,default,lo,hi,_ in FIELDS:
        value = float(body.get(key, default))
        if not isfinite(value) or not lo<=value<=hi or (isinstance(default,int) and not value.is_integer()):
            raise ValueError("Invalid "+label)
        out[key] = type(default)(value)
    if out["delta_min"]>out["delta_max"] or out["dte_min"]>out["dte_max"]:
        raise ValueError("Minimum exceeds maximum")
    return out


def spread(bid, ask):
    b,a = number(bid),number(ask)
    return 200*(a-b)/(a+b) if b and a and 0<b<=a else float("inf")


def liquid_delta(delta, sign, cfg):
    d = number(delta)
    return d is not None and cfg["delta_min"] <= sign*d <= cfg["delta_max"]


def assess(rows, spot, cfg):
    # Ordered newest first per expiry. Never add different snapshots together.
    stamps, seen, sides = {}, set(), {}
    oi_sum = volume_sum = 0
    for expiry,stamp,kind,k,oi,volume,bid,ask,delta in rows:
        if stamps.setdefault(expiry,stamp)!=stamp:
            continue
        kind = str(kind).lower()[:1]
        k,oi,volume = map(number,(k,oi,volume))
        key = expiry,kind,k
        if kind not in ("c","p") or not k or k<0 or key in seen:
            continue
        seen.add(key)
        oi_sum += max(0,oi or 0)
        volume_sum += max(0,volume or 0)
        sign = 1 if kind=="c" else -1
        if (not oi or oi<cfg["strike_oi"] or not volume or volume<cfg["strike_volume"]
                or not 0<sign*(k/spot-1)<=.030000001 or not liquid_delta(delta,sign,cfg)):
            continue
        width = spread(bid,ask)
        if width<=cfg["prior_spread"]+1e-8:
            sides.setdefault(expiry,{"c":[],"p":[]})[kind].append((width,oi,k))
    if not stamps:
        return None,"No prior-session chain in DTE range"
    if oi_sum<cfg["total_oi"]:
        return None,"Low total OI"
    if volume_sum<cfg["total_volume"]:
        return None,"Low prior volume"
    choices = []
    for expiry,side in sides.items():
        calls,puts = len(side["c"]),len(side["p"])
        if min(calls,puts)<cfg["per_side"]:
            continue
        legs = side["c"]+side["p"]
        avg = sum(w for w,_,_ in legs)/len(legs)
        # Emphasize tight markets and two-sided depth. Cap large-cap outliers.
        depth = min(sum(v for _,v,_ in side[k]) for k in ("c","p"))
        score = (40*max(0,1-avg/cfg["prior_spread"]) + 20*min(1,min(calls,puts)/(2*cfg["per_side"]))
                 + 20*min(1,depth/(4*cfg["per_side"]*cfg["strike_oi"]))
                 + 10*min(1,volume_sum/(4*cfg["total_volume"])) + 10*min(1,oi_sum/(4*cfg["total_oi"])))
        choices.append(dict(expiry=expiry,calls=calls,puts=puts,avg=round(avg,2),score=round(score,1),
                            strikes={k:[leg[2] for leg in side[k]] for k in ("c","p")}))
    if not choices:
        return None,"Insufficient two-sided strikes, quotes or delta"
    choices.sort(key=lambda x:(-x["score"],x["expiry"]))
    qualified = {x["expiry"]:x.pop("strikes") for x in choices}
    return dict(choices[0],oi=oi_sum,volume=volume_sum,qualified=qualified),None


def screen(c, matches, previous, day, cfg):
    start,end = [str(date.fromisoformat(day)+timedelta(days=cfg[k])) for k in ("dte_min","dte_max")]
    tomorrow = str(date.fromisoformat(previous)+timedelta(days=1))
    passed, rejected = [], Counter()
    for item in matches:
        rows = c.execute("""SELECT expiration,fetch_ts,type,strike,oi,volume,bid,ask,delta
            FROM options WHERE symbol=? AND expiration BETWEEN ? AND ?
            AND fetch_ts>=? AND fetch_ts<? ORDER BY expiration,fetch_ts DESC""",
            (item["symbol"],start,end,previous,tomorrow))
        metrics,reason = assess(rows,item["close"],cfg)
        if reason:
            rejected[reason]+=1
        else:
            passed.append(dict(item,liquidity=metrics,priority=item["rank"]+metrics["score"]/25))
    passed.sort(key=lambda x:(bool(x["sector"]),x["priority"]),reverse=True)
    return passed[:25],dict(rejected)
