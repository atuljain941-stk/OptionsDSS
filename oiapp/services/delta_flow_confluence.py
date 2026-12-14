"""Point-in-time gamma confluence. No probability or dealer inventory claims."""
from datetime import datetime
from .delta_flow import ET


def confluence(assessment, rows, interval, state, now=None):
    now = datetime.now(ET).timestamp() if now is None else now
    out = dict(assessment)
    out["levels"] = [dict(v) for v in assessment.get("levels",[])]
    g = state.get("gex_snapshot") or {}
    try:
        age = now-datetime.fromisoformat(g["captured_at"]).timestamp()
    except (KeyError,ValueError,TypeError):
        age = None
    valid = age is not None and 0<=age<=300 and g.get("expiry")==state.get("expiry") and g.get("gex_quality")=="OK"
    out["gex_qualified"] = valid
    if not valid:
        if out.get("confirmed"):
            out.update(confirmed=False,status=out["direction"].title()+" reversal watch")
        out["gex_note"]="No qualified recent gamma snapshot"
        return out
    points=[r for r in rows if datetime.fromisoformat(r["time"]).timestamp()+interval*60<=now and r.get("price") is not None]
    if len(points)<3:
        return out
    f=points[-1]
    spot=f["price"]
    walls=sorted({v["strike"] for side in ("call","put") for v in g.get("walls",{}).get(side,[])})
    out["gex_note"]="Estimated gamma concentrations, not guaranteed support/resistance"
    out["gamma_regime"]=g.get("regime")
    out["nearest_gamma"]=min(walls,key=lambda x:abs(x-spot)) if walls else None
    if not out.get("direction") and out.get("status")=="No qualified reversal":
        a,b,c=points[-3:]
        if any(r.get(k) is None for r in (a,b,c) for k in ("call","put","ema13","ema50")):
            return out
        if any((datetime.fromisoformat(y["time"])-datetime.fromisoformat(x["time"])).total_seconds()!=interval*60 for x,y in ((a,b),(b,c))):
            return out
        net=lambda r:r["call"]+r["put"]
        for direction in (1,-1):
            if direction*(c["price"]-b["price"])>0 and direction*(c["price"]-c["ema13"])>0 and direction*(c["ema13"]-c["ema50"])>0 and direction*(net(c)-net(b))>0 and direction*(net(b)-net(a))>0:
                crossed=[w for w in walls if direction*(b["price"]-w)<=0<direction*(c["price"]-w)]
                if crossed:
                    out.update(direction="bullish" if direction==1 else "bearish",status=("Bullish" if direction==1 else "Bearish")+" gamma breakout watch",confirmed=False,levels=[{"label":"Gamma trigger","price":min(crossed,key=lambda w:abs(w-spot))}])
                    break
    if out.get("direction"):
        sign=1 if out["direction"]=="bullish" else -1
        ahead=sorted((w for w in walls if sign*(w-spot)>0),key=lambda w:abs(w-spot))
        if ahead:
            out["levels"].append({"label":"Next gamma reaction","price":ahead[0]})
            stop=next((v["price"] for v in out["levels"] if v["label"]=="Invalidation"),None)
            if stop is not None and abs(spot-stop)>0:
                out["gamma_room_r"]=abs(ahead[0]-spot)/abs(spot-stop)
                if out["gamma_room_r"]<1 and out.get("confirmed"):
                    out.update(confirmed=False,status=out["direction"].title()+" reversal watch — limited gamma room")
    return out


def compare_forward(prior, current):
    q=(prior or {}).get("summary") or {}
    if q.get("read") not in ("positive observed delta","negative observed delta","balanced"):
        return {"status":"Prior forward flow unqualified"}
    if current.get("stale") or current.get("gap") or current.get("corrections") or current.get("status")!="collecting" or current.get("classified",0)/max(1,current.get("seen",0))<.7:
        return {"status":"Current flow unqualified"}
    previous=q.get("net_delta")
    recent=next((m.get("net") for m in current.get("momentum",[]) if m["minutes"]==15),None)
    if previous is None or recent is None:
        return {"status":"Awaiting comparable flow"}
    return {"status":"Aligned" if previous*recent>0 else "Contradicted" if previous*recent<0 else "Neutral","prior_net":previous,"current_15m_net":recent,"prior_day":prior.get("day")}
