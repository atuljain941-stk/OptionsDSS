"""Conservative qualification helpers; scores are not probabilities."""
from datetime import date, timedelta

ETF_EXEMPT = {"SPY","QQQ","IWM","DIA","XLK","XLF","XLE","XLV","XLI","XLY","XLP","XLU","XLB","XLRE","XLC"}

def earnings_gate(con,symbol,today,expiry,buffer_days=30):
    if symbol in ETF_EXEMPT:
        return {"pass":True,"status":"ETF; constituent and macro risk remain"}
    try:
        row=con.execute("SELECT next_earn_date FROM earnings_calendar WHERE symbol=?",(symbol,)).fetchone()
        event=date.fromisoformat(str(row[0])[:10]) if row and row[0] else None
    except (ValueError,TypeError,LookupError):
        event=None
    except Exception:
        event=None
    if event is None or event<today:
        return {"pass":False,"status":"Unknown upcoming earnings"}
    limit=max(expiry,today+timedelta(days=buffer_days))
    return {"pass":event>limit,"date":event.isoformat(),"status":"Outside exclusion window" if event>limit else "Earnings exclusion"}

def confluence(t,p):
    bullish=t["bias"]=="bullish"
    prefix="put" if bullish else "call"
    atr=t["atr"]; spot=t["spot"]
    near=lambda k: p.get(k) is not None and abs(p[k]-spot)<=atr
    parts={"technical":25,"oi_wall_proximity":10 if near(prefix+"_wall") else 0,
           "gamma_proximity":10 if near(prefix+"_gamma_wall") else 0,
           "delta_proximity":10 if near(prefix+"_delta_wall") else 0,
           "oi_development":0,"entry":15 if t.get("entry_confirmed") else 0,
           "flow":0,"regime":0}
    wall=p.get(prefix+"_wall")
    if any(r["strike"]==wall and r["kind"]==prefix[0] and (r.get("oi_change") or 0)>0 for r in p.get("rows",[])):
        parts["oi_development"]=5
    return {"score":sum(parts.values()),"components":parts,"maximum":100,
            "note":"Heuristic evidence score; missing flow and regime earn zero; OI growth is not directional proof."}
