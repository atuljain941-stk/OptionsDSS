"""Conservative close-based flow reversal assessment; no order execution."""
from datetime import datetime
from .delta_flow import ET


def assess(rows, interval, state, now=None):
    now = datetime.now(ET).timestamp() if now is None else now
    step = interval * 60
    out = {"status":"Waiting for flow", "levels":[], "coverage":None}
    points = [(datetime.fromisoformat(r["time"]).timestamp(),r) for r in rows]
    points = [(t,r) for t,r in points if t+step <= now]
    if len(points)<3:
        out['status']='Waiting for 3 completed candles'
        return out
    recent = points[-6:]
    recent = recent[-3:] if len(recent)<6 else recent
    if any(b[0]-a[0]!=step for a,b in zip(recent,recent[1:])):
        out['status']='Nonconsecutive price candles'
        return out
    if any(r.get(k) is None for t,r in recent for k in ("price","call","put")):
        recent = recent[-3:]
        if any(r.get(k) is None for t,r in recent for k in ('price','call','put')):
            out['status']='Waiting for 3 matched price/flow candles'
            return out
    quality = state.get("minute_quality",{})
    counts = [quality.get(str(int(t)),[0,0]) for t in range(int(recent[0][0]),int(recent[-1][0]+step),60)]
    total = sum(v[0] for v in counts)
    coverage = sum(v[1] for v in counts)/max(1,total)
    out["coverage"] = coverage
    estimated = sum(state.get("minute_estimated",{}).get(str(t),0) for t in range(int(recent[0][0]),int(recent[-1][0]+step),60))
    provider_coverage = max(0,sum(v[1] for v in counts)-estimated)/max(1,total)
    out["provider_coverage"] = provider_coverage
    reason = ('Collector inactive' if state.get('status')!='collecting' else 'Stale option feed' if state.get('stale') else 'Trade corrections observed' if state.get('corrections') else 'No recent classified observations' if not total else 'Recent coverage below 70%' if coverage<.7 else None)
    if reason:
        out['status']=reason
        return out
    complete = provider_coverage >= .7 and len(recent)==6 and all(v[0] for v in counts)
    if len(recent)==3:
        a,e,f = [r for t,r in recent]
        b=c=d=a
    else:
        a,b,c,d,e,f = [r for t,r in recent]
    net = lambda r:r["call"]+r["put"]
    prior = [a,b,c,d]
    low = min(r["price"] for r in prior)
    high = max(r["price"] for r in prior)
    trigger_high = max(d["price"],e["price"])
    trigger_low = min(d["price"],e["price"])
    short = net(f)-net(e)
    medium = net(f)-net(c)
    earlier = net(e)-net(a) if len(recent)==3 else net(d)-net(a)
    tol = max(f["price"]*.0005,(high-low)*.15)
    bull = earlier<0 and f["price"]>=low-tol and f["call"]>(e if len(recent)==3 else d)["call"] and short>0
    bear = earlier>0 and f["price"]<=high+tol and f["put"]<(e if len(recent)==3 else d)["put"] and short<0
    out.update(short_net=short, medium_net=medium, time=f["time"])
    if not (bull or bear):
        out["status"]="No qualified reversal"
        return out
    direction = 1 if bull else -1
    trigger = trigger_high if bull else trigger_low
    stop = min(low,e["price"],f["price"])-tol if bull else max(high,e["price"],f["price"])+tol
    ema = f.get("ema13")
    confirmed = complete and direction*(f["price"]-trigger)>0 and ema is not None and direction*(f["price"]-ema)>0 and direction*medium>0
    entry = f["price"] if confirmed else trigger
    risk = abs(entry-stop)
    if risk<=0:
        return out
    out.update(status=("Bullish" if bull else "Bearish")+(" reversal confirmed" if confirmed else " reversal watch"),
               direction="bullish" if bull else "bearish", confirmed=confirmed,
               note="Close-based structure and observed flow; targets are risk multiples, not verified support/resistance.",
               levels=[{"label":"Structure trigger","price":trigger},{"label":"Invalidation","price":stop},{"label":"1R target","price":entry+direction*risk},{"label":"2R target","price":entry+direction*2*risk}])
    if ema is not None:
        out["levels"].append({"label":"EMA13 confirmation","price":ema})
    return out
