"""Read-only, per-symbol options advisor. No automatic execution or collection."""
import re
import time
import json
import threading
from contextlib import closing
from datetime import datetime,date,timedelta
from flask import Blueprint,request,jsonify,render_template
from ..services.market_data_access import connection,history
from ..services.delta_flow import ET,number
from ..services.positioning_access import positioning
from ..services.mrt_quality import earnings_gate
from ..services.tct_engine import targets
from ..services.advisor_corridor import corridor,wall_weights
from ..services.advisor_rank import expected_move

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
        lookback=int(b.get("lookback",5));earnings=int(b.get("earnings",30))
        if not re.fullmatch(r"[A-Z0-9.^/-]{1,20}",symbol) or tf not in ("1h","2h","4h","1d","1w"):
            raise ValueError("Invalid symbol or timeframe")
        if not (2<=count<=6 and 1<=lo<=hi<=45 and 1<=lookback<=20 and 0<=earnings<=90):
            raise ValueError("Invalid analysis thresholds")
        today=datetime.now(ET).date()
        with closing(connection()) as con:
            con.set_progress_handler(lambda: int(time.monotonic()-started>45),10000)
            # Latest saved underlying price, not an option last price.
            row=con.execute("SELECT close,date FROM price_cache WHERE symbol=? AND close>0 AND date<=? ORDER BY date DESC LIMIT 1",(symbol,today.isoformat())).fetchone()
            if not row:return jsonify(error="No saved underlying close"),404
            spot=number(row[0]);price_date=str(row[1])
            from ..services.daily_price_refresh import expected_session
            if price_date < expected_session():
                return jsonify(error=f'Stale underlying price ({price_date}); run Fetch Price first'),422
            expiries=[r[0] for r in con.execute("SELECT DISTINCT expiration FROM options WHERE symbol=? AND expiration BETWEEN ? AND ? ORDER BY expiration LIMIT ?",(symbol,(today+timedelta(days=lo)).isoformat(),(today+timedelta(days=hi)).isoformat(),count))]
            atr=ema13=ema50=None;technical_note=None
            try:
                from ..services.technical_access import technical_series
                df=history(symbol,tf)
                if df is not None and len(df)>=50:
                    series, atr_series = technical_series(df,tf)
                    atr=number(atr_series.iloc[-1])
                    ema13=number(series['ema13'].iloc[-1]);ema50=number(series['ema50'].iloc[-1])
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
                    item["corridor"]=corridor(p["rows"],spot,atr,item["dte"])
                    item["wall_weights"]=wall_weights(item["dte"])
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
                    item["reason"]=item["earnings"]["status"]
                    calls={};puts={}
                    for kind,k,oi,bid,ask,iv in con.execute("SELECT type,strike,oi,bid,ask,iv FROM options WHERE symbol=? AND expiration=? AND fetch_ts=?",(symbol,expiry,p["fetch_ts"])):
                        side=calls if str(kind).lower().startswith("c") else puts
                        side[float(k)]=dict(oi=oi,bid=bid,ask=ask,iv=iv)
                    universe=dict(date=p["fetch_ts"],calls=calls,puts=puts)
                    item["expected_move"]=expected_move(universe,spot,item["dte"])
                    item["strikes"]=p["rows"]
                    item["quotes"]=universe
                    item["status"]="Positioning available"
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
                net=number(evidence.get("delta")) if evidence and evidence.get("qualified") else None
                x["flow_alignment"]="Unconfirmed" if net is None else "Positive" if net>0 else "Negative" if net<0 else "Neutral"
            return jsonify(live_error=live_error,symbol=symbol,bias=bias,thesis=thesis,spot=spot,price_date=price_date,atr=atr,ema13=ema13,ema50=ema50,technical_note=technical_note,expiries=results,best=[],partial=len(results)<len(expiries),elapsed=round(time.monotonic()-started,2),note="Saved snapshots only; gross exposure estimates, not dealer inventory. Live flow, if requested, is a bounded sample; quotes remain saved.")
    except Exception as exc:return jsonify(error=str(exc)),400
    finally:LOCK.release()
