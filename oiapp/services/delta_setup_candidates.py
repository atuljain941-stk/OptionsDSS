"""Experimental matched price/flow/gamma setup candidates."""
from datetime import datetime
from statistics import median
from math import sqrt


def features(snapshot, now, interval=2):
    rows=[r for r in snapshot.get("rows",[]) if datetime.fromisoformat(r["time"]).timestamp()+interval*60<=now]
    if len(rows)<8 or any(r.get("price") is None or r["price"]<=0 for r in rows[-8:]):
        return {}
    recent=rows[-8:]
    if any((datetime.fromisoformat(b["time"])-datetime.fromisoformat(a["time"])).total_seconds()!=interval*60 for a,b in zip(recent,recent[1:])):
        return {}
    prices=[r["price"] for r in recent]
    noise=median(abs(b-a) for a,b in zip(prices[:-3],prices[1:-2]))
    move=prices[-1]-prices[-3]
    vals=[r.get("imbalance") for r in recent[-2:]]
    imbalance=sum(vals)/2 if all(v is not None for v in vals) else None
    z=move/(noise*sqrt(2)) if noise>0 else None
    return {"bar":recent[-1]["time"],"price":prices[-1],"imbalance":imbalance,"price_noise_units":z,
            "status":"Insufficient flow" if imbalance is None or z is None else "Mixed" if abs(imbalance)<15 else "Absorption watch" if abs(z)<.5 or z*imbalance<0 else "Effective flow",
            "rows":recent}


def candidates(snapshot, now, interval=2):
    f=features(snapshot,now,interval)
    if not f:return []
    rows=f["rows"]; a,b,c=rows[-3:]; p=c["price"]
    g=snapshot.get("gex_snapshot") or {}
    try: age=now-datetime.fromisoformat(g["captured_at"]).timestamp()
    except (KeyError,ValueError,TypeError): age=-1
    gamma_ok=0<=age<=300 and g.get("gex_quality")=="OK" and g.get("expiry")==snapshot.get("expiry")
    walls=sorted({w["strike"] for side in ("call","put") for w in g.get("walls",{}).get(side,[])}) if gamma_ok else []
    quality=snapshot.get("minute_quality",{})
    start=int(datetime.fromisoformat(a["time"]).timestamp())
    end=int(datetime.fromisoformat(c["time"]).timestamp())+interval*60
    counts=[quality.get(str(t),[0,0]) for t in range(start,end,60)]
    total=sum(v[0] for v in counts)
    estimated=sum(snapshot.get("minute_estimated",{}).get(str(t),0) for t in range(start,end,60))
    provider=(sum(v[1] for v in counts)-estimated)/max(1,total)
    flow_ok=provider>=.7 and all(v[0] for v in counts) and not any(snapshot.get(k) for k in ("stale","gap","corrections")) and snapshot.get("status")=="collecting"
    out=[]
    for sign in (1,-1):
        side="bullish" if sign==1 else "bearish"
        if any(r.get("ema13") is None or r.get("ema50") is None for r in (a,b,c)):continue
        reversal=sign*(b["price"]-a["price"])<0 and sign*(p-b["price"])>0 and sign*(p-c["ema13"])>0
        continuation=sign*(c["ema13"]-c["ema50"])>0 and sign*(b["price"]-a["price"])<0 and sign*(p-a["price"])>0
        crossed=[w for w in walls if sign*(b["price"]-w)<=0<sign*(p-w)]
        flow=flow_ok and f["imbalance"] is not None and sign*f["imbalance"]>=15 and f["status"]=="Effective flow"
        stop=min(a["price"],b["price"]) if sign==1 else max(a["price"],b["price"])
        risk=sign*(p-stop)
        if risk<=0:continue
        ahead=[w for w in walls if sign*(w-p)>0]
        room=min(abs(w-p) for w in ahead)/risk if ahead else None
        for kind,hit in (("reversal",reversal),("continuation",continuation),("gamma breakout" if sign==1 else "gamma breakdown",bool(crossed) and sign*(c["ema13"]-c["ema50"])>0)):
            if hit:
                out.append({"setup":side+" "+kind,"direction":side,"bar":f["bar"],"entry":p,"stop":stop,"target":p+sign*risk,"price_baseline":kind in ("reversal","continuation"),"flow_pass":flow,"gamma_pass":gamma_ok,"rr_warning":"Limited gamma room" if room is not None and room<1 else None,"gamma_room_r":room,"provider_coverage":provider})
    return out

