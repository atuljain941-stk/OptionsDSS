"""Descriptive diagnostics and exploratory filters; no production mutations."""
from collections import defaultdict
import math

def number(v):
    try:
        v=float(v)
        return v if math.isfinite(v) else None
    except (ValueError,TypeError):return None

ALIASES={"rsidiff90":("rsidiff90","rsi_diff90","rsi_ema_diff"),"iv_rank":("iv_rank","ivr"),"relative_strength":("relative_strength","rs_vs_spy"),"relative_volume":("relative_volume","rvol"),"ema13":("ema13",),"ema50":("ema50",),"vix":("vix",),"pcr":("pcr",),"oi_change":("oi_change","net_oi_change"),"market_regime":("market_regime",),"sector_regime":("sector_regime",),"gex_regime":("gex_regime","gamma_regime")}

def features(payload):
    opp=payload.get("opportunity") or {}
    if not isinstance(opp,dict):return {}
    out={}
    for name,aliases in ALIASES.items():
        for a in aliases:
            v=opp.get(a)
            if name.endswith("regime"):
                if isinstance(v,str) and v:out[name]=v;break
            elif number(v) is not None:out[name]=number(v);break
    spot=number(opp.get("price") or opp.get("spot") or opp.get("close"))
    e13=out.get("ema13");e50=out.get("ema50")
    if spot and e13:out["close_ema13_pct"]=100*(spot/e13-1)
    if e13 and e50:out["ema13_ema50_pct"]=100*(e13/e50-1)
    return out

def stats(rows):
    opts=[r for r in rows if "estimated_pnl" in r]
    dirs=[r for r in rows if "direction_win" in r]
    gains=sum(max(0,r["estimated_pnl"]) for r in opts);loss=-sum(min(0,r["estimated_pnl"]) for r in opts)
    return {"n":len(rows),"evaluated":sum(r["status"]=="evaluated" for r in rows),"option_n":len(opts),"option_win_pct":round(100*sum(r["option_win"] for r in opts)/len(opts),2) if opts else None,"direction_n":len(dirs),"direction_win_pct":round(100*sum(r["direction_win"] for r in dirs)/len(dirs),2) if dirs else None,"pnl":round(gains-loss,2) if opts else None,"expectancy":round((gains-loss)/len(opts),2) if opts else None,"profit_factor":round(gains/loss,2) if loss else None,"ror":round(sum(r["ror"] for r in opts)/len(opts),2) if opts else None}

def dte_band(v):
    v=number(v)
    if v is None or v<0:return "Unknown"
    for end,label in [(7,"0–7"),(14,"8–14"),(30,"15–30"),(45,"31–45")]:
        if v<=end:return label
    return "46+"

def analyze(results):
    groups=defaultdict(list);quality=defaultdict(int);coverage=defaultdict(int);unique={}
    for r in results:
        unique[r["alert_id"]]=r
        for field,val in (("Strategy",r.get("trade_type")),("DTE",dte_band(r.get("dte"))),("Direction",r.get("direction")),("Grade",r.get("grade")),("Setup",r.get("setup")),("Setup × Strategy",str(r.get("setup"))+" / "+str(r.get("trade_type"))),("Grade × Strategy",str(r.get("grade"))+" / "+str(r.get("trade_type"))),("Market regime",r.get("regime",{}).get("market_daily")),("Market weekly (SPY)",r.get("regime",{}).get("market_weekly")),("Sector regime",r.get("regime",{}).get("sector_daily")),("Stock regime",r.get("regime",{}).get("stock_daily")),("Regime × Setup × Strategy × Grade"," / ".join(str(x or "Unknown") for x in (r.get("regime",{}).get("market_daily"),r.get("setup"),r.get("trade_type"),r.get("grade"))))):
            groups[(r["source"],r["horizon"],field,str(val or "Unknown"))].append(r)
        for field,val in (r.get("features") or {}).items():
            if isinstance(val,(int,float)):
                step=10 if field in ("rsidiff90","iv_rank","vix") else 2 if field.endswith("_pct") else 1
                lo=math.floor(val/step)*step;val=f"{lo:g} to {lo+step:g}"
            groups[(r["source"],r["horizon"],field,str(val))].append(r)
        if r.get("reason"):quality[r["reason"]]+=1
        if r.get("option_quality"):quality[r["option_quality"]]+=1
    for r in unique.values():
        for f in (r.get("features") or {}):coverage[f]+=1
    breakdown=[{"source":s,"horizon":h,"factor":f,"value":v,**stats(a)} for (s,h,f,v),a in groups.items()]
    # Same alert cohort across selected daily horizons, by source.
    cohorts=[]
    for source in sorted({r["source"] for r in results}):
        rows=[r for r in results if r["source"]==source and r["horizon"]!="expiry"]
        hs=sorted({r["horizon"] for r in rows},key=int)
        sets=[{r["alert_id"] for r in rows if r["horizon"]==h and "direction_win" in r} for h in hs]
        common=set.intersection(*sets) if sets else set()
        for h in hs:cohorts.append({"source":source,"horizon":h,**stats([r for r in rows if r["horizon"]==h and r["alert_id"] in common])})
    experiments=[]
    for source in sorted({r["source"] for r in results}):
        rows=sorted([r for r in results if r["source"]==source and r["horizon"]=="expiry" and "estimated_pnl" in r],key=lambda r:r["alert_date"])
        if len(rows)<60:continue
        split=rows[int(len(rows)*.7)]["alert_date"]
        train=[r for r in rows if r["alert_date"]<split and r.get("target","")<split]
        test=[r for r in rows if r["alert_date"]>=split]
        if len(train)<20 or len(test)<10:continue
        for field,thresholds in {"score":[50,60,70,80,90],"pop":[55,60,65,70,75],"iv_rank":[20,30,40,50],"relative_volume":[1,1.2,1.5,2],"close_ema13_pct":[2,4,6,8],"rsidiff90":[10,15,20,25,30]}.items():
            def value(r):return number(r.get(field) if field in ("score","pop") else (r.get("features") or {}).get(field))
            a=[r for r in train if value(r) is not None];b=[r for r in test if value(r) is not None]
            if len(a)<20 or len(b)<10:continue
            def passes(r,t):return abs(value(r))<=t if field=="close_ema13_pct" else abs(value(r))>=t if field=="rsidiff90" else value(r)>=t
            candidates=[]
            for t in thresholds:
                x=[r for r in a if passes(r,t)]
                if 20<=len(x)<len(a):candidates.append((stats(x)["expectancy"],t))
            if not candidates:continue
            gain,t=max(candidates);x=[r for r in b if passes(r,t)]
            if len(x)<10 or len(x)==len(b):continue
            baseline=stats(b);filtered=stats(x)
            experiments.append({"source":source,"factor":field,"threshold":t,"operator":"abs <=" if field=="close_ema13_pct" else "abs >=" if field=="rsidiff90" else ">=","split":split,"train_n":len(a),"test_n":len(b),"filtered_n":len(x),"baseline":baseline,"filtered":filtered,"improved":gain>stats(a)["expectancy"] and filtered["expectancy"]>baseline["expectancy"],"note":"Exploratory; only existing alerts, no rejected candidates or production changes."})
    return {"breakdown":breakdown,"cohorts":cohorts,"quality":dict(quality),"coverage":dict(coverage),"unique_alerts":len(unique),"experiments":experiments}
