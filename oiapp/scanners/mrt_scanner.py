"""MRT beta: read-only watchlist scan, conditional plans, no execution."""
import sqlite3
import threading
from datetime import datetime,date
from flask import Blueprint,jsonify,request,render_template
from ..config import DB_PATH
from ..services.delta_flow import ET,number
from ..services.mrt_engine import technical,positioning,verticals
from ..services.mrt_quality import earnings_gate,confluence

mrt_bp=Blueprint("mrt",__name__,url_prefix="/mrt-scanner")
LOCK=threading.Lock()

def connection():
    from pathlib import Path
    return sqlite3.connect(Path(DB_PATH).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)

def history(symbol,tf):
    from .scanner_builder import _history_from_local_daily,_history_from_local_intraday
    return (_history_from_local_daily if tf in ("1d","1w") else _history_from_local_intraday)(symbol,tf)

@mrt_bp.route("/")
def page():
    return render_template("mrt_scanner.html")

@mrt_bp.route("/api/watchlists")
def watchlists():
    with connection() as con:
        return jsonify([dict(id=r[0],name=r[1]) for r in con.execute("SELECT id,name FROM watchlists ORDER BY name")])

@mrt_bp.route("/api/scan",methods=["POST"])
def scan():
    if not LOCK.acquire(blocking=False):
        return jsonify(error="MRT scan already running"),409
    try:
        body=request.get_json(silent=True) or {}
        tf=body.get("tf","2h")
        entry_tf=body.get("entry_tf","1h")
        if tf not in ("1h","2h","4h","1d","1w") or entry_tf not in ("1h","2h","4h","1d"):
            raise ValueError("Unsupported cached timeframe")
        expiry=date.fromisoformat(body["expiry"])
        today=datetime.now(ET).date()
        dte=(expiry-today).days
        if not 1<=dte<=45: raise ValueError("Select exact expiration 1–45 calendar days ahead")
        threshold=float(body.get("rsi",20)); stretch=float(body.get("stretch",2)); gap=float(body.get("gap",1.5))
        pop=float(body.get("pop",65))/100; rr=float(body.get("rr",1))
        if not (0<threshold<=100 and 0<stretch<=20 and 0<=gap<=20 and 0<pop<1 and 0<rr<=10):
            raise ValueError("Invalid thresholds")
        earnings_days=int(body.get("earnings_days",30))
        if not 0<=earnings_days<=90: raise ValueError("Invalid earnings buffer")
        with connection() as con:
            symbols=[r[0] for r in con.execute("SELECT DISTINCT symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol",(int(body["watchlist"]),))]
            if len(symbols)>250: raise ValueError("Watchlist limit is 250 symbols")
            candidates=[]; skipped=[]
            for symbol in symbols:
                try:
                    t=technical(history(symbol,tf),tf,threshold,stretch,gap)
                    if not t: skipped.append(dict(symbol=symbol,reason="Insufficient cached indicator history"));continue
                    if t["bias"]: candidates.append(dict(symbol=symbol,**t))
                except Exception as exc: skipped.append(dict(symbol=symbol,reason=type(exc).__name__))
            candidates.sort(key=lambda r:abs(r["stretch"]),reverse=True)
            results=[]
            for t in candidates[:15]:
                try:
                    analyze(con,t,expiry.isoformat(),dte,entry_tf,pop,rr,today,earnings_days)
                except Exception as exc:
                    t.update(status="Analysis unavailable",reason=type(exc).__name__)
                results.append(t)
        results.sort(key=lambda r:r.get("confluence",{}).get("score",0),reverse=True)
        return jsonify(results=results,skipped=skipped,scanned=len(symbols),shortlisted=len(candidates),analyzed=len(results),
                       note="Saved-data beta; no live execution or calibrated MRT probability.")
    except (ValueError,KeyError,TypeError) as exc:
        return jsonify(error=str(exc)),400
    finally:
        LOCK.release()

def analyze(con,t,expiry,dte,entry_tf,pop,rr,today):
    symbol=t["symbol"]; bias=t["bias"]; spot=t["spot"]; atr=t["atr"]
    t.update(expiry=expiry,status="Watch only",trades=[],flow="Unconfirmed")
    t["earnings"]=earnings_gate(con,symbol,today,date.fromisoformat(expiry),earnings_days)
    if not t["earnings"]["pass"]:
        t["reason"]=t["earnings"]["status"];return
    p=positioning(con,symbol,expiry,spot)
    if not p:
        t["reason"]="Exact expiry missing from saved options";return
    t["positioning"]={k:v for k,v in p.items() if k!="rows"}
    wall=p["put_wall" if bias=="bullish" else "call_wall"]
    df=history(symbol,entry_tf)
    if df is None or len(df)<12 or wall is None:
        t["reason"]="Entry history or wall unavailable";return
    df=df.iloc[:-1]
    recent=df.iloc[-5:-1]; last=df.iloc[-1]
    bullish=bias=="bullish"
    trigger=float(recent.High.max() if bullish else recent.Low.min())
    stop=min(float(recent.Low.min()),wall)-.25*atr if bullish else max(float(recent.High.max()),wall)+.25*atr
    target=t["ema13"]; risk=abs(trigger-stop)
    reward=(target-trigger)*(1 if bullish else -1)
    confirmed=bool(last.Close>trigger if bullish else last.Close<trigger)
    t.update(entry=trigger,stop=stop,tp1=target,tp2=t["ema50"],entry_confirmed=confirmed,
             underlying_rr=reward/risk if risk else None,wall_distance_atr=abs(spot-wall)/atr)
    t["confluence"]=confluence(t,p)
    if reward<=0 or risk<=0 or reward/risk<rr:
        t["reason"]="Insufficient underlying reward/risk";return
    if abs(spot-wall)>2*atr:
        t["reason"]="OI wall distant from technical setup";return
    from .greeks_strategy_scanner import _strike_universe
    universe=_strike_universe(symbol,expiry)
    if not universe.get("date"):
        t["reason"]="No option quotes";return
    t["trades"]=verticals(universe,bias,spot,stop,dte/365,min_pop=pop,min_rr=rr)
    t["reason"]="Live flow, quote freshness, earnings and completed-bar alignment require confirmation"
    if t["trades"]: t["status"]="Conditional spread candidates"


@mrt_bp.route("/ui.js")
def ui():
    from flask import Response
    return Response(r"""
const form=document.getElementById('scan'),statusEl=document.getElementById('status'),root=document.getElementById('results');
function node(tag,text,parent){const n=document.createElement(tag);n.textContent=text;parent.append(n);return n;}
function fmt(v){return v==null?'—':typeof v==='number'?Number(v.toFixed(3)).toLocaleString():String(v);}
fetch('/mrt-scanner/api/watchlists').then(r=>r.json()).then(rows=>rows.forEach(w=>{const o=node('option',w.name,form.elements.watchlist);o.value=w.id;})).catch(e=>statusEl.textContent=e.message);
form.onsubmit=async e=>{e.preventDefault();const btn=form.querySelector('button');btn.disabled=true;root.replaceChildren();statusEl.textContent='Scanning cached history…';try{
const r=await fetch('/mrt-scanner/api/scan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(new FormData(form)))});
const d=await r.json();if(!r.ok)throw Error(d.error||r.status);
statusEl.textContent=d.scanned+' scanned · '+d.shortlisted+' shortlisted · '+d.analyzed+' analyzed · '+d.skipped.length+' unavailable';
for(const x of d.results){const a=node('article','',root);node('h2',x.symbol+' · '+x.bias+' · '+x.status,a);node('p',x.reason||'',a);
node('p',['spot','rsidiff90','stretch','ema_gap','ema13','ema50','bar','expiry','entry','stop','tp1','tp2','underlying_rr','entry_confirmed','flow'].map(k=>k+': '+fmt(x[k])).join(' | '),a);
if(x.earnings)node('p','Earnings: '+x.earnings.status+' '+(x.earnings.date||''),a);if(x.confluence)node('p','Confluence '+x.confluence.score+'/100 · '+JSON.stringify(x.confluence.components),a);
if(x.positioning)node('p',Object.entries(x.positioning).map(([k,v])=>k+': '+fmt(v)).join(' | '),a);
if(x.trades?.length){const t=node('table','',a),keys=['strategy','short','long','credit','pop','rr','max_profit','max_loss','breakeven','quote_date'];const h=node('tr','',t);keys.forEach(k=>node('th',k,h));x.trades.forEach(v=>{const tr=node('tr','',t);keys.forEach(k=>node('td',k==='pop'?fmt(v[k]*100)+'%':fmt(v[k]),tr));});}
}
if(d.skipped.length){const details=node('details','',root);node('summary','Unavailable symbols',details);node('pre',JSON.stringify(d.skipped,null,2),details);}
if(!d.results.length)node('p','No candidates passed technical filters.',root);
}catch(e){statusEl.textContent=e.message;}finally{btn.disabled=false;}};
""",mimetype="application/javascript")
