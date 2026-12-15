"""Research qualification. OI alone never establishes directional ownership."""
import json,math
from .delta_flow import number

def qualify(con,symbol,expiry,p,u,f,result,item):
    item["reason"]="No matched directional positioning evidence"
    state=result["state"]
    if state=="range candidate":
        item["reason"]="Range requires independently supported boundaries; not yet verified"
        return
    if not p.get("prior_fetch") or not any(abs(r.get("oi_change") or 0)>=100 for r in p["rows"]):return
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='forward_flow_closing'").fetchone():return
    row=con.execute("SELECT payload FROM forward_flow_closing WHERE symbol=? AND expiry=? AND day=? ORDER BY started DESC LIMIT 1",(symbol,expiry,f["day"])).fetchone()
    if not row:return
    frame=json.loads(row[0]);q=frame.get("summary") or {}
    coverage=number(q.get("coverage"));net=number(q.get("net_delta"))
    sign=1 if "bullish" in state else -1 if "bearish" in state else 0
    if not sign or coverage is None or coverage<.7 or net is None or sign*net<=0:return
    # Require explicit interval verification and matching strike evidence.
    strikes=frame.get("strikes",[])
    matched={(r.get("kind"),r.get("strike")):r for r in p["rows"]}
    evidence=[]
    for r in strikes:
        old=matched.get((r.get("kind"),r.get("strike")))
        d=number(r.get("delta"))
        if old and r.get("oi_interval_verified") is True and (number(r.get("coverage")) or 0)>=.7 and abs(old.get("oi_change") or 0)>=100 and d is not None and sign*d>0:evidence.append(r["strike"])
    if not evidence:return
    item["positioning_evidence"]=evidence
    for t in item["trades"]:
        if "debit" not in t:continue
        side=u["calls" if sign>0 else "puts"]
        iv=number(side.get(t["long"],{}).get("iv"))
        be=number(t.get("breakeven"))
        if iv is None or not .03<=iv<=3 or be is None or be<=0:continue
        from datetime import date,datetime
        from .delta_flow import ET
        years=(date.fromisoformat(expiry)-datetime.now(ET).date()).days/365
        if years<=0:continue
        z=(math.log(be/f["spot"])+.5*iv*iv*years)/(iv*math.sqrt(years))
        cdf=.5*(1+math.erf(z/math.sqrt(2)))
        t["pop"]=1-cdf if sign>0 else cdf
        t["rr"]=t.get("scenario_rr")
        t["probability_note"]="Zero-drift lognormal IV model; scenario RR, not expected return"
    if any(t.get("pop") is not None and t["pop"]>=.65 and (t.get("rr") or 0)>=.6 for t in item["trades"]):
        item["status"]="Ready"
        item["reason"]="Matched positioning and modeled POP/RR; saved quotes only"
