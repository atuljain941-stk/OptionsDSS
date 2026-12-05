"""Bounded candidate search using entry quotes only."""
import math

def select_trade(chain,prior,spot,width,fee,t,preference,strategy,quote):
    sides={}
    for typ in ("put","call"):
        walls=[(k,r) for (kind,k),r in chain.items() if kind==typ and (k<spot if typ=="put" else k>spot) and (r.get("oi") or 0)>0]
        walls.sort(key=lambda x:(x[1]["oi"],-abs(x[0]-spot)),reverse=True)
        candidates=[]
        for k,r in walls[:5]:
            long=round(k-width if typ=="put" else k+width,8)
            if (typ,long) not in chain:continue
            try:
                legs=[{"type":typ,"side":side,"strike":strike,"entry":quote(chain[(typ,strike)],side),"entry_oi":chain[(typ,strike)].get("oi"),"entry_iv":chain[(typ,strike)].get("iv")} for side,strike in (("sell",k),("buy",long))]
            except ValueError:continue
            cr=legs[0]["entry"]-legs[1]["entry"]
            if 0<cr<width:candidates.append((legs,cr))
        sides[typ]=candidates
    def buildup(typ):
        return sum(max(0,r["oi"]-prior[(typ,k)]["oi"]) for (kind,k),r in chain.items() if kind==typ and (k<spot if typ=="put" else k>spot) and r.get("oi") is not None and prior.get((typ,k),{}).get("oi") is not None)
    a,b=buildup("put"),buildup("call")
    bias="bullish" if a>0 and a>2*b else "bearish" if b>0 and b>2*a else "mixed"
    allowed={"bullish":["PS"],"bearish":["CS"],"mixed":["PS","CS","IC"]}[bias] if strategy=="AUTO" else [strategy]
    pool=[]
    if "PS" in allowed:pool.extend(("PS",l,c) for l,c in sides["put"])
    if "CS" in allowed:pool.extend(("CS",l,c) for l,c in sides["call"])
    if "IC" in allowed:pool.extend(("IC",p+q,a+b) for p,a in sides["put"] for q,b in sides["call"])
    ranked=[]
    for kind,legs,credit in pool:
        net=credit-2*fee*len(legs)/100
        if not 0<net<width:continue
        ivs=[float(l["entry_iv"]) for l in legs if l["side"]=="sell" and l.get("entry_iv") is not None and 0<float(l["entry_iv"])<=5]
        pop=None
        if len(ivs)==sum(l["side"]=="sell" for l in legs):
            sigma=sum(ivs)/len(ivs)
            def cdf(k):
                if k<=0:return 0
                z=(math.log(k/spot)+.5*sigma*sigma*t)/(sigma*math.sqrt(t))
                return .5*(1+math.erf(z/math.sqrt(2)))
            lo=next((l["strike"]-net for l in legs if l["side"]=="sell" and l["type"]=="put"),0)
            hi=next((l["strike"]+net for l in legs if l["side"]=="sell" and l["type"]=="call"),None)
            pop=100*((cdf(hi) if hi is not None else 1)-cdf(lo))
        rr=net/(width-net)
        if preference=="POP" and pop is None:continue
        ranked.append({"strategy":kind,"legs":[dict(l) for l in legs],"credit":credit,"pop":round(pop,2) if pop is not None else None,"rr":round(rr,4),"rank":pop if preference=="POP" else rr})
    if not ranked:raise ValueError("No eligible entry OI candidate with valid quotes and required IV")
    best=max(ranked,key=lambda r:(r["rank"],r["rr"]))
    best.update(count=len(ranked),reason=f"{bias} OI buildup (put {a}, call {b}); ranked by {preference}; missing prior OI treated as no directional evidence")
    return best
