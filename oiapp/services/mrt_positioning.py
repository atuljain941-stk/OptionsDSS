"""MRT evidence, not inferred institutional trade direction."""
from .positioning_access import _raw_positioning

def evidence(con, symbol, expiry, spot, bias, zones, atr, event_date=None, build_pct=10, unwind_pct=10, stable_pct=5):
    side = "p" if bias=="bullish" else "c"
    opposite = "c" if side=="p" else "p"
    lo=min(z["lo"] for z in zones)
    hi=max(z["hi"] for z in zones)
    source = "data_source" if any(r[1]=="data_source" for r in con.execute("PRAGMA table_info(options)")) else "NULL"
    records = con.execute(f"""WITH latest AS (
        SELECT date,MAX(fetch_ts) AS stamp FROM options WHERE symbol=? AND expiration=?
        GROUP BY date ORDER BY date DESC LIMIT 25)
        SELECT o.date,o.fetch_ts,o.type,o.strike,o.oi,o.gamma,o.delta,{source}
        FROM latest l JOIN options o ON o.date=l.date AND o.fetch_ts=l.stamp
        WHERE o.symbol=? AND o.expiration=? ORDER BY o.date""",(symbol,expiry,symbol,expiry))
    days,providers = {},{}
    for day,stamp,typ,k,oi,g,d,provider in records:
        rows = days.setdefault(day,{})
        providers.setdefault(day,set()).add(provider or "default")
        key = (str(typ).lower()[:1],float(k))
        if key in rows or str(stamp)[:10]!=day or (oi is not None and oi<0):
            raise ValueError("Ambiguous positioning snapshot")
        rows[key] = (oi,g,d)
    result = summarize(list(days.items()),spot,side,opposite,lo,hi,atr,event_date,build_pct,unwind_pct,stable_pct)
    pair = list(days)[-2:]
    result["pair"] = pair
    result["same_source"] = len(pair)==2 and len(providers[pair[0]] | providers[pair[1]])==1
    return result

def summarize(history,spot,side,opposite,lo,hi,atr,event_date=None, build_pct=10, unwind_pct=10, stable_pct=5):
    def relevant(k,s):
        return lo-atr<=k<=hi+atr if s==side else abs(k-spot)<=atr
    def compare(old,new,s):
        keys={k for k in old.keys()|new.keys() if k[0]==s and relevant(k[1],s)}
        if not keys or any(k not in old or k not in new or old[k][0] is None or new[k][0] is None for k in keys):
            return None
        a=sum(old[k][0] for k in keys); b=sum(new[k][0] for k in keys)
        if a<1000: return None
        pct=100*(b-a)/a
        state="build" if pct>=build_pct and b-a>=100 else "unwind" if pct<=-unwind_pct and a-b>=100 else "stable" if abs(pct)<=stable_pct else "mixed"
        return dict(prior=a,current=b,change=b-a,pct=pct,state=state)
    def walls(rows):
        result={}
        for name,index in (("oi",0),("gamma",1),("delta",2)):
            valid=[(k[1],v[0] if index==0 else v[0]*abs(v[index])) for k,v in rows.items() if k[0]==side and relevant(k[1],side) and v[0] is not None and v[index] is not None and v[0]>0 and (index==0 or (v[index]>0 if index==1 else 0<abs(v[index])<=1))]
            result[name]=dict(strike=max(valid,key=lambda x:x[1])[0],strength=max(v for k,v in valid)) if valid else None
        return result
    windows={}
    if history:
        for n in (1,3,5,10):
            if len(history)>n:
                windows[str(n)]={"support":compare(history[-n-1][1],history[-1][1],side),"opposite":compare(history[-n-1][1],history[-1][1],opposite)}
    if event_date and history:
        before=[r for r in history if r[0]<event_date]
        if before and history[-1][0]>event_date:
            windows['event']={'support':compare(before[-1][1],history[-1][1],side),'opposite':compare(before[-1][1],history[-1][1],opposite),'prior_date':before[-1][0],'latest_date':history[-1][0]}
    current=walls(history[-1][1]) if history else {}
    prior=walls(history[-6][1]) if len(history)>=6 else {}
    if event_date:
        before=[r for r in history if r[0]<event_date]
        prior=walls(before[-1][1]) if before else {}
    migration={}
    for k,v in current.items():
        old=prior.get(k)
        migration[k]=dict(current=v,prior=old,shift=v["strike"]-old["strike"] if v and old else None)
    return dict(windows=windows,migration=migration,sessions=len(history),zone=[lo,hi],note="Fixed strike bands; missing contracts are unknown; wall strengths use OI-weighted stored Greeks.")
    
def score(e,bias,atr,min_score=65):
    w=e.get("windows",{}).get("5",{})
    support=w.get("support") or {}; opposite=w.get("opposite") or {}
    parts={"technical":40,"support_oi":15 if support.get("state") in ("stable","build") else 0,"opposite_unwind":15 if opposite.get("state")=="unwind" else 5 if opposite.get("state")=="stable" else 0}
    adverse=False
    for name,weight in (("oi",10),("gamma",10),("delta",10)):
        m=e.get("migration",{}).get(name,{})
        shift=m.get("shift")
        good=shift is not None and (shift>=-atr*.5 if bias=="bullish" else shift<=atr*.5)
        parts[name+"_migration"]=weight if good else 0
        if shift is not None and not good: adverse=True
    qualified=bool(support.get("state") in ("stable","build") and opposite.get("state") in ("stable","unwind") and not adverse and sum(parts.values())>=min_score)
    missing=[k for k in ("oi","gamma","delta") if e.get("migration",{}).get(k,{}).get("shift") is None]
    return dict(score=sum(parts.values()),components=parts,qualified=qualified,missing_migrations=missing,adverse=adverse,note="Heuristic confluence, not probability of profit")


def classify_local(rows, spot, bias, band_pct=3.0, dominance=1.5, greek_pct=2.0, alignment_pct=1.0):
    """Compare nearby positioning; concentrations are not signed dealer inventory."""
    from math import isfinite
    def valid(v):
        return isinstance(v,(int,float)) and isfinite(v) and v>=0
    local=[r for r in rows if abs(r["strike"]-spot)/spot*100<=band_pct]
    totals={}
    walls={}
    for side in ("c","p"):
        group=[r for r in local if r["kind"]==side]
        totals[side]=sum(r["oi"] for r in group if valid(r.get("oi")))
        directional=[r for r in group if (r["strike"]>=spot if side=="c" else r["strike"]<=spot)]
        walls[side]={}
        for field in ("oi","gamma","dex"):
            eligible=[r for r in directional if valid(r.get(field)) and r[field]>0]
            walls[side][field]=max(eligible,key=lambda r:r[field])["strike"] if eligible else None
    supporting="p" if bias=="bullish" else "c"
    opposing="c" if supporting=="p" else "p"
    def aligned(side):
        w=walls[side]
        return all(w[k] is not None for k in ("oi","gamma","dex")) and abs(w["gamma"]-spot)/spot*100<=greek_pct and abs(w["dex"]-spot)/spot*100<=greek_pct and (max(w.values())-min(w.values()))/spot*100<=alignment_pct
    def dominates(side,other):
        return totals[side]>=1000 and totals[side]>=dominance*totals[other]
    contradiction=dominates(opposing,supporting) and aligned(opposing)
    confirmation=dominates(supporting,opposing) and aligned(supporting)
    return dict(local_oi=totals,walls=walls,call_put_ratio=totals["c"]/totals["p"] if totals["p"] else None,
        contradiction=contradiction,confirmation=confirmation,
        classification="Potential bearish continuation" if contradiction and bias=="bullish" else "Potential bullish continuation" if contradiction else "MRT positioning aligned" if confirmation else "Mixed or incomplete positioning",
        note="Gross OI-weighted exposure concentration; not proof of dealer direction.")
