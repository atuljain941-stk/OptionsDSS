"""Additional research on observed alerts, never modifies scanner configuration."""
from collections import defaultdict
from .advisor import metrics
from .alert_diagnostics import number

def research(results):
    rows=[r for r in results if r.get("horizon")=="expiry" and "estimated_pnl" in r and not r.get("option_quality")]
    groups=defaultdict(list)
    for r in rows:
        p=r.get("strikes") or {};spot=number(r.get("entry"))
        if not spot or r.get("entry_source")!="recorded alert":continue
        distances=[]
        for k,sign in (("short_put",-1),("short_call",1)):
            strike=number(p.get(k))
            if strike is not None:distances.append(sign*(strike/spot-1)*100)
        if distances:
            d=min(distances)
            band="ITM" if d<0 else "0–2%" if d<2 else "2–5%" if d<5 else "5%+"
            groups[(r["source"],r["trade_type"],band)].append(r)
    strikes=[{"source":s,"strategy":t,"distance":d,**metrics(a)} for (s,t,d),a in groups.items()]
    timeline=[]
    for source in sorted({r["source"] for r in rows}):
        a=[r for r in rows if r["source"]==source]
        events=defaultdict(lambda:[0,0,0])
        for r in a:
            risk=r.get("risk") or 0
            events[r["alert_date"]][0]+=risk
            events[r["target"]][1]+=risk
            events[r["target"]][2]+=r["estimated_pnl"]
        capital=peak_capital=equity=peak=drawdown=0
        for day,(opened,closed,pnl) in sorted(events.items()):
            capital+=opened;peak_capital=max(peak_capital,capital);capital-=closed
            equity+=pnl;peak=max(peak,equity);drawdown=max(drawdown,peak-equity)
        counts=defaultdict(int)
        for r in a:counts[r["symbol"]]+=1
        timeline.append({"source":source,"peak_reserved_risk":round(peak_capital,2),"settlement_only_drawdown":round(drawdown,2),"top_symbols":sorted(counts.items(),key=lambda x:-x[1])[:10],"note":"One contract per alert; expiry settlement only, not mark-to-market drawdown. Same-day entries before releases."})
    return {"strike_distance":strikes,"risk_timeline":timeline,"coverage":{"clean_expiry":len(rows),"managed_exit":"Not evaluated: historical executable option quotes and entry-time fills must be verified.","weight_replay":"Not evaluated: exact original scoring inputs and versions required.","universe_replay":"Not evaluated: historical universe membership and rejected candidates required."}}
