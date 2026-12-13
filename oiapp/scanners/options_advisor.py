"""Read-only, per-symbol options advisor. No automatic execution or collection."""
import re
import time
import json
import threading
from contextlib import closing
from datetime import datetime,date,timedelta
from flask import Blueprint,request,jsonify,render_template
from .mrt_scanner import connection,history
from ..services.delta_flow import ET,number
from ..services.mrt_engine import positioning,verticals
from ..services.mrt_quality import earnings_gate
from ..services.tct_engine import targets
from ..services.advisor_corridor import corridor,condors

advisor_bp=Blueprint("options_advisor",__name__,url_prefix="/options-advisor")
LOCK=threading.Lock()

@advisor_bp.route("/")
def page():
    return render_template("options_advisor.html")

def saved_flow(con,symbol,expiry,today):
    if not con.execute("SELECT 1 FROM sqlite_master WHERE name='forward_flow_closing'").fetchone():
        return None
    row=con.execute("SELECT payload FROM forward_flow_closing WHERE symbol=? AND expiry=? AND day<=? ORDER BY day DESC,started DESC LIMIT 1",(symbol,expiry,today.isoformat())).fetchone()
    if not row:return None
    f=json.loads(row[0])
    return dict(day=f.get("day"),window=f.get("window"),summary=f.get("summary"),status=f.get("status"))

@advisor_bp.route("/api/analyze",methods=["POST"])
def analyze():
    if not LOCK.acquire(False):return jsonify(error="Advisor busy; retry after current symbol"),409
    started=time.monotonic()
    try:
        b=request.get_json(silent=True) or {}
        symbol=str(b.get("symbol","")).strip().upper()
        bias="undetermined";thesis=b.get("thesis","reversal")
        tf=b.get("tf","1d")
        count=int(b.get("count",6));lo=int(b.get("min_dte",1));hi=int(b.get("max_dte",45))
        pop=float(b.get("pop",65))/100;rr=float(b.get("rr",1));lookback=int(b.get("lookback",5))
        earnings=int(b.get("earnings",30));width=float(b.get("width",10))
        if not re.fullmatch(r"[A-Z0-9.^/-]{1,20}",symbol) or thesis not in ("trend","reversal") or tf not in ("1h","2h","4h","1d","1w"):
            raise ValueError("Invalid symbol, bias, thesis or timeframe")
        if not (2<=count<=6 and 1<=lo<=hi<=45 and 0<pop<1 and 0<rr<=10 and 1<=lookback<=20 and 0<=earnings<=90 and 0<width<=100):
            raise ValueError("Invalid analysis thresholds")
        today=datetime.now(ET).date()
        with closing(connection()) as con:
            con.set_progress_handler(lambda: int(time.monotonic()-started>45),10000)
            # Latest saved underlying price, not an option last price.
            row=con.execute("SELECT close,date FROM price_cache WHERE symbol=? AND close>0 AND date<=? ORDER BY date DESC LIMIT 1",(symbol,today.isoformat())).fetchone()
            if not row:return jsonify(error="No saved underlying close"),404
            spot=number(row[0]);price_date=str(row[1])
            expiries=[r[0] for r in con.execute("SELECT DISTINCT expiration FROM options WHERE symbol=? AND expiration BETWEEN ? AND ? ORDER BY expiration LIMIT ?",(symbol,(today+timedelta(days=lo)).isoformat(),(today+timedelta(days=hi)).isoformat(),count))]
            atr=ema13=ema50=None;technical_note=None
            try:
                from .scanner_builder import _atr_series,_ema
                df=history(symbol,tf)
                if df is not None and len(df)>=50:
                    atr=number(_atr_series(df.High,df.Low,df.Close,14).iloc[-1])
                    ema13=number(_ema(df.Close,13).iloc[-1]);ema50=number(_ema(df.Close,50).iloc[-1])
                else:technical_note="Insufficient optional candle context"
            except Exception as exc:technical_note=str(exc)
            if ema13 is not None and ema50 is not None and atr and atr>0:
                if thesis=="trend" and abs(ema13-ema50)>=.25*atr:
                    bias="bullish" if ema13>ema50 else "bearish"
                elif thesis=="reversal" and abs(spot-ema13)>=.25*atr:
                    bias="bullish" if spot<ema13 else "bearish"
            d=1 if bias=="bullish" else -1 if bias=="bearish" else 0
            results=[]; flow_requests=[]
            for expiry in expiries:
                if time.monotonic()-started>40:break
                item=dict(expiry=expiry,dte=(date.fromisoformat(expiry)-today).days,trades=[],status="Watch only")
                results.append(item)
                try:
                    p=positioning(con,symbol,expiry,spot,lookback)
                    if not p:item["reason"]="No saved positioning snapshot";continue
                    item["corridor"]=corridor(p["rows"],spot,atr)
                    item["walls"]={k:v for k,v in p.items() if k!="rows"}
                    item["oi"]={k:sorted([r for r in p["rows"] if r["kind"]==k],key=lambda r:r["oi"],reverse=True)[:3] for k in ("c","p")}
                    from ..services.advisor_migration import migration
                    item["migration"]=migration(con,symbol,expiry,spot,lookback)
                    shifts=item["migration"]["changes"]
                    votes=[d*shifts[k] for k in ("call_oi","put_oi") if shifts.get(k) is not None]
                    item["migration_score"]=sum(1 if v>0 else -1 if v<0 else 0 for v in votes)
                    strikes=sorted({r["strike"] for r in p["rows"]},key=lambda k:abs(k-spot))[:12]
                    flow_requests.append((symbol,expiry,set(strikes)))
                    item["flow"]=saved_flow(con,symbol,expiry,today)
                    item["earnings"]=earnings_gate(con,symbol,today,date.fromisoformat(expiry),earnings)
                    if not item["earnings"]["pass"]:item["reason"]=item["earnings"]["status"];continue
                    calls={};puts={}
                    for kind,k,oi,bid,ask,iv in con.execute("SELECT type,strike,oi,bid,ask,iv FROM options WHERE symbol=? AND expiration=? AND fetch_ts=?",(symbol,expiry,p["fetch_ts"])):
                        side=calls if str(kind).lower().startswith("c") else puts
                        side[float(k)]=dict(oi=oi,bid=bid,ask=ask,iv=iv)
                    universe=dict(date=p["fetch_ts"],calls=calls,puts=puts)
                    lower=item["corridor"]["support"];upper=item["corridor"]["resistance"]
                    if lower and upper and atr and min(lower[0]["strength"],upper[0]["strength"])>=40 and min(lower[0]["distance_atr"],upper[0]["distance_atr"])>=.5 and (not d or (ema13 is not None and ema50 is not None and abs(ema13-ema50)<.75*atr)):
                        item["condors"]=condors(universe,spot,lower[0]["strike"],upper[0]["strike"],item["dte"]/365,pop,rr,width)
                    if not d:
                        item["trades"]=item.get("condors",[])
                        item["reason"]="Range candidate; flow and regime confirmation required" if item["trades"] else "Direction unclear; no qualifying range spread"
                        continue
                    support=[r["strike"] for r in p["rows"] if r["kind"]==("p" if d==1 else "c") and r["oi"]>0 and d*(spot-r["strike"])>0]
                    prefix="put" if d==1 else "call"
                    choices=[p.get(prefix+"_"+metric+"_wall") for metric in ("gamma","delta")]+[p.get(prefix+"_wall")]
                    choices=[k for k in choices if k in support and atr and abs(spot-k)<=2*atr]
                    zones=lower if d==1 else upper
                    near=[z for z in zones if z["distance_atr"] is not None and z["distance_atr"]<=2]
                    wall=near[0]["strike"] if near else (min(choices,key=lambda k:abs(spot-k)) if choices else None)
                    if wall not in support:item["reason"]="No nearby protective OI/GEX/DEX wall";continue
                    if not atr or atr<=0:item["reason"]="ATR unavailable for risk buffer";continue
                    stop=wall-d*.25*atr
                    goal=targets(p["rows"],spot,atr,bias,1.0)
                    target=ema13 if thesis=="reversal" and ema13 is not None and d*(ema13-spot)>0 else (goal["wall"]-d*.1*atr if goal else None)
                    if goal and target is not None and d*(target-goal["wall"])>0:target=goal["wall"]-d*.1*atr
                    item.update(stop=stop,target=target,watch_zone=wall,entry_reference=spot)
                    if target is None or d*(target-spot)<=0:item["reason"]="No directional target";continue
                    item["underlying_rr"]=d*(target-spot)/abs(spot-stop)
                    if item["underlying_rr"]<float(b.get("underlying_rr",.5)):item["reason"]="Insufficient room to target";continue
                    flow=item["flow"] or {};summary=flow.get("summary") or {}
                    net=number(summary.get("net_delta"))
                    if flow.get("day")==today.isoformat() and summary.get("read") in ("positive observed delta","negative observed delta") and net is not None and d*net<0:
                        item["reason"]="Observed archived flow conflicts with thesis";continue
                    # Use one exact snapshot for both quotes and structural evidence.
                    calls={};puts={}
                    for kind,k,oi,bid,ask,iv in con.execute("SELECT type,strike,oi,bid,ask,iv FROM options WHERE symbol=? AND expiration=? AND fetch_ts=?",(symbol,expiry,p["fetch_ts"])):
                        side=calls if str(kind).lower().startswith("c") else puts
                        side[float(k)]=dict(oi=oi,bid=bid,ask=ask,iv=iv)
                    item["trades"]=verticals(dict(date=p["fetch_ts"],calls=calls,puts=puts),bias,spot,stop,item["dte"]/365,min_pop=pop,min_rr=rr,max_width=width)
                    item["status"]="Conditional spread candidates" if item["trades"] else "Watch only"
                    item["reason"]="Reprice and confirm live flow and entry before trading" if item["trades"] else "No spread satisfies liquidity, strike, POP and R/R gates"
                except Exception as exc:item["reason"]=str(exc);item["status"]="Analysis unavailable"
            live={}
            live_error=None
            if b.get("live_flow") is True and flow_requests:
                try:
                    from ..services.mrt_live import validate
                    live=validate(flow_requests,by_expiry=True,seconds=20)
                except Exception as exc:live_error=str(exc)
            for x in results:
                evidence=live.get(x["expiry"])
                x["live_flow"]=evidence
                x["flow_alignment"]="Unconfirmed"
                if d and evidence and evidence.get("qualified"):
                    net=number(evidence.get("delta"))
                    if net is not None:
                        x["flow_alignment"]="Supportive" if d*net>0 else "Conflicting" if d*net<0 else "Neutral"
                if x["flow_alignment"]=="Conflicting" and x["trades"]:
                    x["trades"]=[];x["status"]="Watch only";x["reason"]="Live observed delta conflicts with thesis"
                elif x["trades"] and b.get("live_flow") is True and x["flow_alignment"]!="Supportive":
                    x["reason"]="Live flow unconfirmed; saved spread candidates only"
            for x in results:
                if x.get("condors") and x["flow_alignment"]!="Conflicting" and not (x.get("live_flow") or {}).get("qualified"):
                    existing=x.get("trades",[])
                    x["trades"]=existing+[t for t in x["condors"] if t not in existing]
            for x in results:
                x["trades"]=sorted(x["trades"],key=lambda t:(t["rr"],t["pop"]),reverse=True)[:2]
            ranked=[dict(expiry=x["expiry"],dte=x["dte"],migration_score=x.get("migration_score",0),flow_alignment=x["flow_alignment"],**t) for x in results for t in x["trades"]]
            ranked.sort(key=lambda t:(t["flow_alignment"]=="Supportive",t["migration_score"],t["rr"],t["pop"]),reverse=True)
            return jsonify(live_error=live_error,symbol=symbol,bias=bias,thesis=thesis,spot=spot,price_date=price_date,atr=atr,ema13=ema13,ema50=ema50,technical_note=technical_note,expiries=results,best=ranked[:3],partial=len(results)<len(expiries),elapsed=round(time.monotonic()-started,2),note="Saved snapshots only; gross exposure estimates, not dealer inventory. Live flow, if requested, is a bounded sample; quotes remain saved.")
    except Exception as exc:return jsonify(error=str(exc)),400
    finally:LOCK.release()
