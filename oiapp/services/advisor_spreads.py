"""Saved quote candidates; never substitute theoretical premiums."""
from collections import Counter
from .delta_flow import number

def verticals(universe,bias,spot,stop,years,min_pop=0,min_rr=0,max_width=10,policy=None,diagnostics=None):
    from ..scanners.greeks_strategy_scanner import _pop_between_breakevens
    cfg=policy or {}
    counts=diagnostics if diagnostics is not None else Counter()
    def reject(k):counts[k]=counts.get(k,0)+1
    side=universe["puts" if bias=="bullish" else "calls"]
    bull=bias=="bullish"
    def quote(k,short):
        r=side[k]
        b,a,iv=map(number,(r.get("bid"),r.get("ask"),r.get("iv")))
        if b is None or a is None or b<0 or a<=0 or b>a or (short and b==0):
            reject("missing/invalid quote");return None
        if (number(r.get("oi")) or 0)<cfg.get("short_oi" if short else "wing_oi",25 if short else 10):
            reject("low OI");return None
        if a-b>max(cfg.get("absolute",.10),cfg.get("relative",.25)*(a+b)/2):
            reject("wide quote");return None
        if short and (iv is None or not .03<=iv<=3):
            reject("invalid short IV");return None
        return b,a,iv
    from bisect import bisect_left,bisect_right
    strikes=sorted(side)
    shorts={k:quote(k,True) for k in strikes if (k<=stop and k<spot if bull else k>=stop and k>spot)}
    wings={k:quote(k,False) for k in strikes}
    out=[]
    for k,q in shorts.items():
        if q is None:continue
        for wing in strikes[bisect_left(strikes,k-max_width):bisect_right(strikes,k+max_width)]:
            if not (wing<k if bull else wing>k):continue
            w=wings[wing]
            if w is None:continue
            width=abs(k-wing);credit=q[0]-w[1];mid=(q[0]+q[1]-w[0]-w[1])/2
            if not 0<credit<width:
                reject("nonpositive or invalid natural credit");continue
            be=k-credit if bull else k+credit
            if be<=0:reject("invalid breakeven");continue
            pop=_pop_between_breakevens(spot,be if bull else None,None if bull else be,years,q[2])
            rr=credit/(width-credit)
            if pop is None or pop<min_pop or rr<min_rr:reject("POP/RR");continue
            out.append(dict(strategy="bull put" if bull else "bear call",short=k,long=wing,credit=credit,mid_credit=mid,pop=pop,rr=rr,max_profit=credit*100,max_loss=(width-credit)*100,breakeven=be,quote_date=universe["date"]))
    if not shorts:reject("no eligible short strikes")
    return sorted(out,key=lambda t:(t["pop"]>=.65 and t["rr"]>=.6,t["rr"],t["pop"]),reverse=True)[:30]
