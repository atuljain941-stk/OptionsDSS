"""Point-in-time quote stress and possible rolls; not position ownership."""
import math
from datetime import datetime

def stress(con,symbol,expiry,evidence,findings):
    stamps=[evidence.get(k) for k in ("baseline_fetch","later_fetch")]
    if not all(stamps):return
    cols={r[1] for r in con.execute("PRAGMA table_info(options)")}
    needed={"strike","type","bid","ask","underlying","delta","gamma","theta","iv"}
    if not needed<=cols:return
    maps=[]
    for stamp in stamps:
        m={}
        for r in con.execute("SELECT strike,type,bid,ask,underlying,delta,gamma,theta,iv FROM options WHERE symbol=? AND expiration=? AND fetch_ts=?",(symbol,expiry,stamp)):
            key=(float(r[0]),str(r[1]).lower()[0])
            m[key]=tuple(r[2:]) if key not in m else None
        maps.append(m)
    try: days=(datetime.fromisoformat(stamps[1])-datetime.fromisoformat(stamps[0])).total_seconds()/86400
    except (ValueError,TypeError):return
    if days<=0:return
    for f in findings:
        key=(float(f["strike"]),f["kind"][0])
        a,b=(m.get(key) for m in maps)
        if not a or not b:continue
        try:
            a,b=tuple(map(float,a)),tuple(map(float,b))
        except (ValueError,TypeError):continue
        if not all(math.isfinite(v) for v in a+b):continue
        if not (0<a[0]<=a[1] and 0<b[0]<=b[1] and a[2]>0 and b[2]>0 and a[4]>=0 and a[6]>0 and b[6]>0):continue
        old,new=(a[0]+a[1])/2,(b[0]+b[1])/2
        ds=b[2]-a[2]
        residual=new-old-a[3]*ds-.5*a[4]*ds*ds-a[5]*days
        uncertainty=(a[1]-a[0]+b[1]-b[0])/2
        f["stress"]={"premium_change_pct":100*(new/old-1),"spot_change_pct":100*ds/a[2],"residual":residual,"quote_uncertainty":uncertainty,"iv_change_raw":b[6]-a[6],"read":"possible demand" if residual>uncertainty and b[6]>a[6] else "possible supply" if residual<-uncertainty and b[6]<a[6] else "mixed","note":"Local Greek approximation; theta assumed per calendar day; IV not removed from residual. Not actual position P/L."}

def migration(findings):
    out=[]
    for a in findings:
        if not a.get("change") or a["change"]>=0 or a.get("imbalance") is None or abs(a["imbalance"])<.2:continue
        for b in findings:
            if b["kind"]!=a["kind"] or b["strike"]==a["strike"] or not b.get("change") or b["change"]<=0 or b.get("imbalance") is None or abs(b["imbalance"])<.2 or a["imbalance"]*b["imbalance"]>=0:continue
            ratio=min(-a["change"],b["change"])/max(-a["change"],b["change"])
            if ratio>=.5:
                out.append({"kind":a["kind"],"from":a["strike"],"to":b["strike"],"matched_size_ratio":ratio,"hypothesis":"possible short roll" if a["imbalance"]>0 else "possible long roll","note":"Unlinked trades; OI publication interval unverified"})
    return sorted(out,key=lambda x:-x["matched_size_ratio"])[:5]
