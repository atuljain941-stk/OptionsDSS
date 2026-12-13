"""Heuristic ranking only; missing evidence earns zero."""
from math import sqrt
from .delta_flow import number

def weights(dte):
    if dte<15:return (30,15,10,20,20,5)
    if dte<=30:return (25,20,15,20,15,5)
    return (25,25,20,20,5,5)

def expected_move(universe,spot,dte):
    ivs=[]
    for side in ("puts","calls"):
        valid=[(abs(k-spot),number(r.get("iv"))) for k,r in universe[side].items()]
        valid=[(dist,iv) for dist,iv in valid if iv is not None and .03<=iv<=3]
        if valid:ivs.append(min(valid)[1])
    return spot*sum(ivs)/len(ivs)*sqrt(dte/365) if len(ivs)==2 else None

def rank(trade,item,results,spot,bias,net):
    direction=trade["direction"]
    zones=trade.get("zones",[])
    em=item.get("expected_move")
    buildup=[]; persistence=[]; distances=[]
    for side,z,short in zones:
        oi=z.get("oi");change=z.get("oi_change")
        # Growth is concentration evidence, not directional trade identification.
        growth=max(0,min(1,change/max(oi,1)*4)) if change is not None and oi else 0
        hist=item.get("migration",{}).get("history",[])
        field=("put" if side=="support" else "call")+"_oi"
        prior=[h[field] for h in hist[:-1] if h.get(field) is not None]
        stable=sum(abs(k-z["strike"])<=spot*.005 for k in prior)/len(prior) if prior else 0
        buildup.append((growth+stable)/2)
        others=[x for x in results if x["expiry"]!=item["expiry"] and x.get("corridor",{}).get(side)]
        persistence.append(sum(any(abs(w["strike"]-z["strike"])<=spot*.005 for w in x["corridor"][side]) for x in others)/len(others) if others else 0)
        distances.append(min(1,abs(short-spot)/em) if em and em>0 else 0)
    parts=[trade["wall_strength"]/100,min(buildup,default=0),min(persistence,default=0),min(distances,default=0),float(net is not None and direction*net>0),float(direction!=0 and direction==bias)]
    names=("wall","buildup_persistence","cross_expiry","expected_move","flow","technical")
    components={k:round(w*v,3) for k,w,v in zip(names,weights(item["dte"]),parts)}
    return round(sum(components.values()),3),components
