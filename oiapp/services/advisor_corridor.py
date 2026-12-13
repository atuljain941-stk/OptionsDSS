"""Structural concentration scores, not calibrated support probabilities."""
from .delta_flow import number

def wall_weights(dte):
    if dte<=7:return {"oi":.25,"gamma":.55,"dex":.20}
    if dte<15:return {"oi":.30,"gamma":.45,"dex":.25}
    if dte<=30:return {"oi":.45,"gamma":.25,"dex":.30}
    return {"oi":.50,"gamma":.15,"dex":.35}

def corridor(rows,spot,atr,dte=None):
    weights=wall_weights(dte) if dte is not None else {"oi":.4,"gamma":.4,"dex":.2}
    result={}
    for kind,label,d in (("p","support",1),("c","resistance",-1)):
        side=[r for r in rows if r["kind"]==kind]
        peaks={k:max([r.get(k) or 0 for r in side]+[0]) for k in ("oi","gamma","dex")}
        candidates=[]
        for r in side:
            distance=d*(spot-r["strike"])
            if distance<=0:continue
            ratios={k:(r[k]/peaks[k] if peaks[k] and r.get(k) is not None else None) for k in peaks}
            strength=100*sum(w*(ratios[k] or 0) for k,w in weights.items())
            candidates.append(dict(strike=r["strike"],oi=r["oi"],gamma=r.get("gamma"),dex=r.get("dex"),oi_change=r.get("oi_change"),relative=ratios,strength=strength,distance=distance,distance_pct=100*distance/spot,distance_atr=distance/atr if atr and atr>0 else None))
        candidates.sort(key=lambda r:r["strength"]/(1+(r["distance_atr"] if r["distance_atr"] is not None else r["distance_pct"])),reverse=True)
        result[label]=[r for r in candidates if r["strength"]>=25][:3]
    return result

def condors(universe,spot,lower,upper,years,min_pop,min_rr,width,policy=None,diagnostics=None):
    from .advisor_spreads import verticals
    from ..scanners.greeks_strategy_scanner import _pop_between_breakevens
    puts=verticals(universe,"bullish",spot,lower,years,min_pop=0,min_rr=0,max_width=width,policy=policy,diagnostics=diagnostics)
    calls=verticals(universe,"bearish",spot,upper,years,min_pop=0,min_rr=0,max_width=width,policy=policy,diagnostics=diagnostics)
    out=[]
    for p in puts:
        for c in calls:
            if not p["short"]<spot<c["short"]:continue
            credit=p["credit"]+c["credit"]
            risk=max(p["short"]-p["long"],c["long"]-c["short"])-credit
            if risk<=0:continue
            low=p["short"]-credit;high=c["short"]+credit
            ivs=[number(universe[k][v["short"]].get("iv")) for k,v in (("puts",p),("calls",c))]
            if None in ivs:continue
            pop=_pop_between_breakevens(spot,low,high,years,max(ivs))
            if pop is None or pop<min_pop or credit/risk<min_rr:continue
            out.append(dict(put_short=p["short"],call_short=c["short"],strategy="iron condor",short=str(p["short"])+" P / "+str(c["short"])+" C",long=str(p["long"])+" P / "+str(c["long"])+" C",credit=credit,mid_credit=p["mid_credit"]+c["mid_credit"],max_profit=credit*100,max_loss=risk*100,rr=credit/risk,pop=pop,breakeven=f"{low:.2f} – {high:.2f}",quote_date=universe["date"]))
    return sorted(out,key=lambda r:(r["rr"],r["pop"]),reverse=True)[:3]
