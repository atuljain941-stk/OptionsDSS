"""Research only: expiry estimates on logged alerts, not portfolio returns."""
from collections import defaultdict, Counter
from itertools import combinations
from .alert_diagnostics import number, stats, dte_band

def metrics(rows):
    m=stats(rows)
    risk=sum(r.get("risk") or 0 for r in rows)
    m["capital_risk_sum"]=round(risk,2)
    m["risk_weighted_ror"]=round(100*m["pnl"]/risk,2) if risk and m["pnl"] is not None else None
    m["symbols"]=len({r["symbol"] for r in rows})
    m["entry_dates"]=len({r["alert_date"] for r in rows})
    return m

def value(r,field):
    if field=="market":return r.get("regime",{}).get("market_daily") if r.get("regime",{}).get("market_coverage",0)>=2 else None
    if field=="sector":return r.get("regime",{}).get("sector_daily")
    if field=="rs20_spy":return r.get("regime",{}).get(field)
    if field=="reward_risk":return 100*r["credit"]/r["risk"] if r.get("risk",0)>0 and r.get("credit") is not None else None
    if field=="dte_band":return dte_band(r.get("dte"))
    return r.get(field,(r.get("features") or {}).get(field))

def passes(r,rule):
    for field,op,target in rule:
        v=value(r,field)
        if op=="=":
            if v!=target:return False
        else:
            v=number(v)
            if v is None:return False
            if op==">=" and v<target:return False
            if op=="<=" and v>target:return False
            if op=="abs<=" and abs(v)>target:return False
    return True

def primitives(rows):
    out=[]
    for f in ("grade","setup","market","sector","dte_band"):
        for v in sorted({str(value(r,f)) for r in rows if value(r,f) not in (None,"","Unknown")}):
            out.append((f,"=",v))
    for f,op,vals in (
        ("score",">=",[60,70,80,90]),("pop",">=",[55,60,65,70,75]),
        ("reward_risk",">=",[.4,.6,.8,1]),("iv_rank",">=",[20,30,40,50]),
        ("relative_volume",">=",[1,1.2,1.5]),("close_ema13_pct","abs<=",[2,4,6,8]),
        ("rs20_spy",">=",[0,2,5]),("rs20_spy","<=",[0,-2,-5])):
        out.extend((f,op,v) for v in vals)
    return out

def report(results, deployable=False):
    groups=defaultdict(list)
    for r in results:
        if r.get("horizon")=="expiry":groups[(r["source"],r["trade_type"])].append(r)
    reports=[]
    for (source,strategy),allrows in groups.items():
        rows=[r for r in allrows if "estimated_pnl" in r and not r.get("option_quality")]
        rows.sort(key=lambda r:(r["alert_date"],r["alert_id"]))
        item={"source":source,"strategy":strategy,"alerts":len(allrows),"eligible":len(rows),"excluded":len(allrows)-len(rows),"baseline":metrics(rows),"findings":[],"candidate":None}
        reports.append(item)
        for field in ("grade","setup","market","sector","dte_band"):
            buckets=defaultdict(list)
            for r in rows:buckets[str(value(r,field) or "Unknown")].append(r)
            for k,a in buckets.items():
                if len(a)>=10:item["findings"].append({"field":field,"value":k,**metrics(a)})
        item["findings"].sort(key=lambda x:x["pnl"])
        if len(rows)<60:
            item["reason"]="Need at least 60 clean expiry outcomes";continue
        split=rows[int(len(rows)*.7)]["alert_date"]
        train=[r for r in rows if r["alert_date"]<split and r.get("target","")<split]
        test=[r for r in rows if r["alert_date"]>=split]
        item.update(split=split,train_n=len(train),test_n=len(test))
        if len(train)<25 or len(test)<15:
            item["reason"]="Insufficient non-overlapping training/test outcomes";continue
        baseline=metrics(train)
        def score(rule):
            a=[r for r in train if passes(r,rule)]
            if len(a)<15 or len(a)>=len(train) or len({r["alert_date"] for r in a})<5:return None
            m=metrics(a)
            if m["pnl"]<=baseline["pnl"] or m["expectancy"]<=baseline["expectancy"]:return None
            return (m["pnl"],rule,m)
        pool=primitives(train)
        if deployable:pool=[p for p in pool if p[0] in ('grade','setup','score','pop','dte_band','market','sector','reward_risk')]
        singles=[x for p in pool if (x:=score([p])) is not None]
        singles.sort(key=lambda x:x[0],reverse=True)
        pairs=[x for a,b in combinations(singles[:12],2) if a[1][0][0]!=b[1][0][0] and (x:=score(a[1]+b[1])) is not None]
        candidates=singles+pairs
        if not candidates:item["reason"]="No training rule improves both total P&L and expectancy";continue
        _,rule,tr=max(candidates,key=lambda x:x[0])
        selected=[r for r in test if passes(r,rule)]
        base=metrics(test);m=metrics(selected)
        sufficient=len(selected)>=10 and m["entry_dates"]>=5 and m["symbols"]>=3 and len(selected)<len(test)
        improved=bool(sufficient and m["pnl"]>base["pnl"] and m["expectancy"]>max(0,base["expectancy"]) and m["risk_weighted_ror"] is not None and base["risk_weighted_ror"] is not None and m["risk_weighted_ror"]>base["risk_weighted_ror"])
        item["candidate"]={"rule":rule,"training":tr,"baseline":base,"filtered":m,"improved":improved,"sufficient":sufficient,"pnl_delta":round(m["pnl"]-base["pnl"],2) if m["pnl"] is not None else None,"alert_ids":[r["alert_id"] for r in selected],"rules_tested":len(candidates),"note":"One training-selected rule tested once on later alerts. Repeated research on same holdout is not independent validation."}
    return sorted(reports,key=lambda x:x["baseline"]["pnl"] if x["baseline"]["pnl"] is not None else 0)
