"""TCT beta: read-only watchlist scan, conditional plans, no execution."""
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime,date
from flask import Blueprint,jsonify,request,render_template
from ..config import DB_PATH
from ..services.delta_flow import ET,number
from ..services.mrt_engine import positioning,verticals
from ..services.tct_engine import technical,targets
from ..services.mrt_quality import earnings_gate

tct_bp=Blueprint("tct",__name__,url_prefix="/tct-scanner")
LOCK=threading.Lock()

def connection():
    from pathlib import Path
    return sqlite3.connect(Path(DB_PATH).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)

def history(symbol,tf):
    from .scanner_builder import _price_cache_daily_history,_market_bars_daily_history,_history_from_local_intraday
    from ..services.mrt_bars import completed
    raw=_price_cache_daily_history(symbol) if tf in ("1d","1w") else _history_from_local_intraday(symbol,"1h")
    if tf in ("1d","1w") and (raw is None or len(raw)<515 or tf=="1w"):
        longer=_market_bars_daily_history(symbol)
        if longer is not None and not longer.empty:
            import pandas as pd
            raw=longer if raw is None or raw.empty else pd.concat([longer,raw]).sort_index(kind="stable")
            raw=raw.loc[~raw.index.duplicated(keep="last")]
    if raw is not None and not raw.empty:
        # Do not silently score likely split discontinuities without verified adjustment.
        ratios=raw["Open"]/raw["Close"].shift(1)
        if ((ratios>1.45)|(ratios<.69)).tail(1200).any():
            raise ValueError("Large price discontinuity; verify split-adjusted history")
    return completed(raw,tf)

@tct_bp.route("/")
def page():
    return render_template("tct_scanner.html")

@tct_bp.route("/api/watchlists")
def watchlists():
    with closing(connection()) as con:
        return jsonify([dict(id=r[0],name=r[1]) for r in con.execute("SELECT id,name FROM watchlists ORDER BY name")])

@tct_bp.route("/api/scan",methods=["POST"])
def scan():
    if not LOCK.acquire(blocking=False):
        return jsonify(error="TCT scan already running"),409
    try:
        started=time.monotonic()
        timings={}
        deadline=started+90
        timed_out=False
        body=request.get_json(silent=True) or {}
        tf=body.get("tf","2h")
        entry_tf=body.get("entry_tf","1h")
        if tf not in ("1h","2h","4h","1d","1w") or entry_tf not in ("1h","2h","4h","1d"):
            raise ValueError("Unsupported cached timeframe")
        expiry=date.fromisoformat(body["expiry"])
        today=datetime.now(ET).date()
        from ..services.mrt_bars import schedule_for
        if expiry.isoformat() not in schedule_for(today.year,expiry.isoformat()).index.strftime("%Y-%m-%d"):
            raise ValueError("Selected expiration is not an exchange trading day; choose a listed expiry")
        dte=(expiry-today).days
        if not 1<=dte<=45: raise ValueError("Select exact expiration 1–45 calendar days ahead")
        cfg={k:float(body.get(k,v)) for k,v in dict(gap_min=.75,gap_max=3,stretch_max=1,rsi_min=5,rsi_max=20,tolerance=.3,bounce=.5,respect=75,room=1.5).items()}
        cfg["respect"]/=100
        cfg.update(lookback=int(body.get("lookback",20)),touches=int(body.get("touches",3)),use_rsi=body.get("use_rsi") is True)
        pop=float(body.get("pop",65))/100;rr=float(body.get("rr",1))
        if not (0<cfg["gap_min"]<=cfg["gap_max"]<=20 and 0<cfg["stretch_max"]<=10 and 0<=cfg["rsi_min"]<=cfg["rsi_max"]<=100 and 0<cfg["tolerance"]<=2 and 0<cfg["bounce"]<=5 and 0<cfg["respect"]<=1 and 10<=cfg["lookback"]<=100 and 1<=cfg["touches"]<=20 and 0<cfg["room"]<=20 and 0<pop<1 and 0<rr<=10):
            raise ValueError("Invalid trend thresholds")
        earnings_days=int(body.get("earnings_days",30))
        if not 0<=earnings_days<=90: raise ValueError("Invalid earnings buffer")
        with closing(connection()) as con:
            symbols=[r[0] for r in con.execute("SELECT DISTINCT symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol",(int(body["watchlist"]),))]
            if len(symbols)>250: raise ValueError("Watchlist limit is 250 symbols")
            from .scanner_builder import _bulk_preload_daily_history,_bulk_preload_intraday_history
            if tf in ('1d','1w'):_bulk_preload_daily_history(symbols)
            else:_bulk_preload_intraday_history(symbols)
            timings['preload']=round(time.monotonic()-started,3)
            candidates=[]; skipped=[]; processed=0
            for symbol in symbols:
                if time.monotonic()>=deadline-25:
                    timed_out=True;break
                processed+=1
                try:
                    frame=history(symbol,tf)
                    t=technical(frame,tf,cfg)
                    if not t:
                        skipped.append(dict(symbol=symbol,reason="Missing or insufficient completed indicator history",bars=0 if frame is None else len(frame),latest=None if frame is None or frame.empty else str(frame.index[-1])))
                        continue
                    if t["bias"]: candidates.append(dict(symbol=symbol,**t))
                except Exception as exc: skipped.append(dict(symbol=symbol,reason=str(exc) if isinstance(exc,ValueError) else type(exc).__name__))
            timings['technical']=round(time.monotonic()-started-timings['preload'],3)
            candidates.sort(key=lambda r:(r["respect"],r["tests"]),reverse=True)
            results=[]
            for t in candidates[:15]:
                if time.monotonic()>=deadline:
                    timed_out=True
                    t.update(status="Technical candidate",reason="Options analysis deferred: time budget",trades=[])
                    results.append(t)
                    continue
                try:
                    analyze(con,t,expiry.isoformat(),dte,entry_tf,pop,rr,today,earnings_days,cfg)
                except Exception as exc:
                    t.update(status="Analysis unavailable",reason=type(exc).__name__)
                results.append(t)
        timings['positioning_and_spreads']=round(time.monotonic()-started-sum(timings.values()),3)
        if body.get("validate_live") is True and not timed_out and time.monotonic()+45<deadline:
            from ..services.mrt_live import validate
            requests=[(r["symbol"],r["expiry"],{k for trade in r["trades"] for k in (trade["short"],trade["long"])}) for r in results if r.get("trades")][:5]
            try:
                evidence=validate(requests) if requests else {}
                for r in results:
                    live=evidence.get(r["symbol"])
                    if not live:continue
                    r["live_validation"]=live
                    r["flow"]="Observed burst; not session confirmation" if live.get("qualified") else "Unconfirmed"
                    for trade in r["trades"]:
                        kind="put" if r["bias"]=="bullish" else "call"
                        q=live["quotes"].get(f"{kind}:{float(trade['short'])}")
                        w=live["quotes"].get(f"{kind}:{float(trade['long'])}")
                        trade["live_credit"]=q["bid"]-w["ask"] if q and w else None
            except Exception as exc:
                for r in results:r["live_error"]=type(exc).__name__
        results.sort(key=lambda r:r.get("confluence",{}).get("score",0),reverse=True)
        return jsonify(partial=timed_out,timings=timings,elapsed=round(time.monotonic()-started,3),results=results,skipped=skipped,scanned=processed,watchlist_size=len(symbols),shortlisted=len(candidates),analyzed=len(results),
                       note="Saved-data beta; no live execution or calibrated TCT probability.")
    except (ValueError,KeyError,TypeError) as exc:
        return jsonify(error=str(exc)),400
    finally:
        LOCK.release()

def analyze(con,t,expiry,dte,entry_tf,pop,rr,today,earnings_days,cfg):
    symbol=t["symbol"]; bias=t["bias"]; spot=t["spot"]; atr=t["atr"]
    t.update(expiry=expiry,status="Watch only",trades=[],flow="Unconfirmed")
    t["earnings"]=earnings_gate(con,symbol,today,date.fromisoformat(expiry),earnings_days)
    if not t["earnings"]["pass"]:
        t["reason"]=t["earnings"]["status"];return
    p=positioning(con,symbol,expiry,spot)
    if not p:
        t["reason"]="Exact expiry missing from saved options";return
    t["positioning"]={k:v for k,v in p.items() if k!="rows"}
    t["significant_oi"]={kind:sorted([row for row in p["rows"] if row["kind"]==kind],key=lambda row:row["oi"],reverse=True)[:3] for kind in ("c","p")}
    wall=p["put_wall" if bias=="bullish" else "call_wall"]
    df=history(symbol,entry_tf)
    if df is None or len(df)<12 or wall is None:
        t["reason"]="Entry history or wall unavailable";return
    recent=df.iloc[-5:-1]; last=df.iloc[-1]
    bullish=bias=="bullish"
    trigger=float(recent.High.max() if bullish else recent.Low.min())
    stop=min(float(recent.Low.min()),wall)-.25*atr if bullish else max(float(recent.High.max()),wall)+.25*atr
    goal=targets(p["rows"],spot,atr,bias,cfg["room"])
    if not goal or not goal["passes"]:
        t["reason"]="No sufficiently distant next concentration";return
    t["target_wall"]=goal
    direction=1 if bullish else -1
    target=goal["wall"]-direction*.1*atr
    risk=direction*(trigger-stop)
    reward=(target-trigger)*(1 if bullish else -1)
    confirmed=bool(last.Close>trigger if bullish else last.Close<trigger)
    t.update(entry=trigger,stop=stop,tp1=target,tp2=goal["next_wall"],entry_confirmed=confirmed,
             underlying_rr=reward/risk if risk else None,wall_distance_atr=abs(spot-wall)/atr)
    parts={"trend":15,"respect":20*t["respect"],"momentum":10 if cfg["use_rsi"] else 0,"target":15,"oi_development":5 if any(r["strike"]==goal["wall"] and (r.get("oi_change") or 0)>0 for r in p["rows"]) else 0,"entry":10 if confirmed else 0}
    t["confluence"]={"score":sum(parts.values()),"components":parts,"note":"Heuristic; unvalidated flow and regime receive no points"}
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
    else: t["reason"]="No spread meets saved quote, liquidity, POP, strike and reward/risk requirements"


@tct_bp.route("/ui.js")
def ui():
    from flask import Response
    return Response(r"""
const form=document.getElementById('scan'),statusEl=document.getElementById('status'),root=document.getElementById('results');
function node(tag,text,parent){const n=document.createElement(tag);n.textContent=text;parent.append(n);return n;}
function fmt(v){return v==null?'—':typeof v==='number'?Number(v.toFixed(3)).toLocaleString():String(v);}
fetch('/tct-scanner/api/watchlists').then(r=>r.json()).then(rows=>rows.forEach(w=>{const o=node('option',w.name,form.elements.watchlist);o.value=w.id;})).catch(e=>statusEl.textContent=e.message);
form.onsubmit=async e=>{e.preventDefault();const btn=form.querySelector('button');btn.disabled=true;root.replaceChildren();statusEl.textContent='Scanning cached history…';try{
const r=await fetch('/tct-scanner/api/scan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...Object.fromEntries(new FormData(form)),use_rsi:form.elements.use_rsi.checked,validate_live:form.elements.validate_live.checked})});
const d=await r.json();if(!r.ok)throw Error(d.error||r.status);
statusEl.textContent=(d.partial?'Partial results (time budget reached) · ':'')+d.scanned+'/'+d.watchlist_size+' scanned · '+d.shortlisted+' shortlisted · '+d.analyzed+' analyzed · '+d.skipped.length+' unavailable · '+d.elapsed+'s · '+JSON.stringify(d.timings);
const table=node('table','',root);const head=node('tr','',table);
['Symbol / Bias','Close','RSIDiff90','C–13 ATR','13–50 ATR','Significant call OI','Significant put OI','Trade recommendation','Entry / Stop / Targets','Details'].forEach(k=>node('th',k,head));
for(const x of d.results){
 const tr=node('tr','',table);
 [x.symbol+' / '+x.bias,x.spot,x.rsidiff90,x.stretch,x.ema_gap].forEach(v=>node('td',fmt(v),tr));
 for(const kind of ['c','p']){
  const td=node('td','',tr),p=x.positioning||{},prefix=kind==='c'?'call':'put';
  for(const r of x.significant_oi?.[kind]||[])node('div',fmt(r.strike)+' : '+fmt(r.oi)+' OI · Δ '+fmt(r.oi_change),td);
  node('small','GEX '+fmt(p[prefix+'_gamma_wall'])+' / DEX '+fmt(p[prefix+'_delta_wall']),td);
 }
 const trade=node('td','',tr);
 for(const v of x.trades||[]){node('div',v.strategy+' '+fmt(v.short)+' / '+fmt(v.long),trade);node('small',x.expiry+' · Credit '+fmt(v.credit)+' · POP '+fmt(v.pop*100)+'% · R/R '+fmt(v.rr)+' · Max loss '+fmt(v.max_loss),trade);}
 if(!x.trades?.length)node('div',x.status+' — '+(x.reason||'No qualifying spread'),trade);
 node('td',[x.entry,x.stop,x.tp1,x.tp2].map(fmt).join(' / '),tr);
 const td=node('td','',tr),details=node('details','',td);node('summary','Evidence',details);node('pre',JSON.stringify(x,null,2),details);
}
if(d.skipped.length){const details=node('details','',root);node('summary','Unavailable symbols',details);const t=node('table','',details);const h=node('tr','',t);['Symbol','Reason','Completed bars','Latest bar'].forEach(k=>node('th',k,h));d.skipped.forEach(x=>{const tr=node('tr','',t);['symbol','reason','bars','latest'].forEach(k=>node('td',fmt(x[k]),tr));});}
if(!d.results.length)node('p',d.skipped.length===d.scanned?'No symbols could be evaluated. Check cached candle diagnostics.':'No evaluated candidates passed technical filters.',root);
}catch(e){statusEl.textContent=e.message;}finally{btn.disabled=false;}};
""",mimetype="application/javascript")
