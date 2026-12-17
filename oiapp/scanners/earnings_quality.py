"""Versioned, provisional EQOS; provider estimates are not management guidance."""
import math, json
from datetime import date, datetime, timedelta

WEIGHTS=(25,20,20,15,10,10)
def num(v):
    try:
        v=float(v)
        return v if math.isfinite(v) else None
    except (ValueError,TypeError): return None

def growth(a,b):
    a,b=num(a),num(b)
    return 100*(a-b)/abs(b) if a is not None and b else None

def axis(items):
    vals=[max(-100,min(100,v*k)) for v,k in items if v is not None]
    return round(sum(vals)/len(vals)) if vals else None

def collect(tk,rec,consensus=None,guidance=None):
    q=json.loads(rec.get("quarterly_metrics") or "[]")
    def get(i,k): return num(q[i].get(k)) if len(q)>i else None
    def yoy(k): return growth(get(0,k),get(4,k))
    try:
        cf=tk.quarterly_cashflow
        for row in q:
            cols=[c for c in cf.columns if str(c)[:10]==row["period"]]
            if cols:
                for key,label in (("ocf","Operating Cash Flow"),("fcf","Free Cash Flow")):
                    row[key]=num(cf.loc[label,cols[0]]) if label in cf.index else None
    except Exception: pass
    info={}
    try: info=tk.info or {}
    except Exception: pass
    forward={}
    for attr,key in (("earnings_estimate","eps"),("revenue_estimate","revenue")):
        try:
            frame=getattr(tk,attr)
            forward[key]=num(frame.loc["+1q","growth"])
        except Exception: pass
    revision=None
    try:
        trend=tk.eps_trend
        revision=growth(trend.loc["+1q","current"],trend.loc["+1q","30daysAgo"])
    except Exception: pass
    margin=get(0,"op_margin")
    old=get(4,"op_margin")
    recmean=num(info.get("recommendationMean"))
    metrics={"revenue_yoy":yoy("revenue"),"eps_yoy":yoy("eps"),"ocf_yoy":yoy("ocf"),"fcf_yoy":yoy("fcf"),"ocf":get(0,"ocf"),"fcf":get(0,"fcf"),"margin":margin,"margin_yoy_pp":margin-old if margin is not None and old is not None else None,"eps_surprise":num(rec.get("last_surprise_pct")),"forward_eps_growth":forward.get("eps"),"forward_revenue_growth":forward.get("revenue"),"analyst_revision_pct":revision,"recommendation_mean":recmean,"recommendation":info.get("recommendationKey"),"target":num(info.get("targetMeanPrice")),"management_guidance":None,"revenue_surprise":None}
    consensus=consensus or []
    guidance=guidance or {}
    latest=next((x for x in consensus if x.get("revenue") is not None),{})
    metrics["revenue_estimate"]=latest.get("revenue")
    period_ok=False
    try:
        lag=(date.fromisoformat(rec["last_earn_date"])-date.fromisoformat(q[0]["period"])).days
        period_ok=0<=lag<=100
    except (IndexError,KeyError,ValueError,TypeError): pass
    metrics["revenue_surprise"]=growth(get(0,"revenue"),latest.get("revenue")) if period_ok else None
    metrics["revenue_period_valid"]=period_ok
    metrics["management_guidance"]=guidance.get("status")
    metrics["guidance_source"]=guidance.get("source")
    metrics["guidance_evidence"]=" | ".join(guidance.get("evidence",[])) or None
    metrics["guidance_error"]=guidance.get("error")
    metrics["guidance_ranges"]=json.dumps(guidance.get("ranges",[]))
    for key in ("eps","revenue"):
        observations=[x for x in consensus if x.get(key) is not None]
        for days in (7,15,30):
            cutoff=(date.fromisoformat(rec["last_earn_date"])-timedelta(days=days)).isoformat()
            older=next((x for x in observations if x["captured_at"][:10]<=cutoff),None)
            metrics[f"pre_report_{key}_revision_{days}d"]=growth(observations[0][key],older[key]) if observations and older else None
    m=metrics
    dims=[axis([(m["forward_eps_growth"],400),(m["forward_revenue_growth"],400),({"Raised":80,"Lowered":-80,"Maintained":0,"Withdrawn":-60}.get(m["management_guidance"]),1)]),axis([(m["revenue_yoy"],4),(m["eps_yoy"],4)]),axis([(m["ocf_yoy"],4),(m["fcf_yoy"],4)]),axis([(m["eps_surprise"],5),(m["revenue_surprise"],5)]),axis([(m["margin_yoy_pp"],10)]),axis([(revision,10),((3-recmean) if recmean is not None else None,50)])]
    coverage=sum(w for w,v in zip(WEIGHTS,dims) if v is not None)
    score=round(sum(w*v for w,v in zip(WEIGHTS,dims) if v is not None)/coverage) if coverage>=70 and dims[0] is not None and dims[2] is not None else None
    outlook="Incomplete data" if score is None else "Strong bullish" if score>=50 else "Bullish" if score>=25 else "Strong bearish" if score<=-50 else "Bearish" if score<=-25 else "Mixed / weak"
    return dict(dimensions=dims,coverage=coverage,score=score,outlook=outlook,metrics=metrics,quarters=q,version=2,provisional=True,consensus=consensus)

def ensure(con):
    con.execute("""CREATE TABLE IF NOT EXISTS earnings_quality_history(symbol TEXT NOT NULL, report_date TEXT NOT NULL, payload TEXT NOT NULL, fetched_at TEXT NOT NULL, PRIMARY KEY(symbol,report_date))""")

def save(con,tk,rec):
    if not rec.get("last_earn_date") or num(rec.get("last_eps_actual")) is None: return
    ensure(con)
    from .earnings_free_sources import ensure as ensure_free, frozen, guidance
    ensure_free(con)
    snapshots=frozen(con,rec["symbol"],rec["last_earn_date"])
    con.commit()
    payload=collect(tk,rec,snapshots,guidance(rec["symbol"],rec["last_earn_date"]))
    con.execute("INSERT INTO earnings_quality_history VALUES (?,?,?,?) ON CONFLICT(symbol,report_date) DO UPDATE SET payload=excluded.payload,fetched_at=excluded.fetched_at",(rec["symbol"],rec["last_earn_date"],json.dumps(payload,allow_nan=False),datetime.now().isoformat()))
