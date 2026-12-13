"""MRT beta: read-only watchlist scan, conditional plans, no execution."""
import sqlite3
import threading
import time
import hashlib
from collections import OrderedDict
import pandas as pd
_ZONE_CACHE=OrderedDict()
from contextlib import closing
from datetime import datetime,date,timedelta
from flask import Blueprint,jsonify,request,render_template
from ..config import DB_PATH
from ..services.delta_flow import ET,number
from ..services.mrt_engine import technical,positioning,verticals
from ..services.mrt_quality import earnings_gate,confluence

mrt_bp=Blueprint("mrt",__name__,url_prefix="/mrt-scanner")
LOCK=threading.Lock()

from ..services.market_data_access import connection, history

@mrt_bp.route("/")
def page():
    return render_template("mrt_scanner.html")

@mrt_bp.route("/momentum")
def momentum_page():
    return render_template("momentum_scanner.html")

@mrt_bp.route("/api/watchlists")
def watchlists():
    with closing(connection()) as con:
        return jsonify([dict(id=r[0],name=r[1]) for r in con.execute("SELECT id,name FROM watchlists ORDER BY name")])

@mrt_bp.route("/api/scan",methods=["POST"])
def scan():
    if not LOCK.acquire(blocking=False):
        return jsonify(error="MRT scan already running"),409
    try:
        started=time.monotonic()
        timings={}
        deadline=float("inf")
        timed_out=False
        body=request.get_json(silent=True) or {}
        momentum=body.get("mode")=="momentum"
        tf="1d"
        entry_tf=body.get("entry_tf","1h")
        if tf not in ("1h","2h","4h","1d","1w") or entry_tf not in ("1h","2h","4h","1d"):
            raise ValueError("Unsupported cached timeframe")
        today=datetime.now(ET).date()
        target_dte=int(body.get("target_dte",30))
        proximity=float(body.get("sr_proximity",0.5))
        if not 1<=target_dte<=45 or not 0<proximity<=10:
            raise ValueError("Invalid target DTE or S/R proximity")
        exclude_earnings=str(body.get("exclude_earnings","1"))!="0"
        threshold=float(body.get("rsi",20)); stretch=float(body.get("stretch",1.5)); gap=float(body.get("gap",1.5))
        filters=body.get("stretch_filters",["rsi","close","gap"])
        logic=body.get("stretch_logic","all")
        if not isinstance(filters,list) or not filters or any(k not in ("rsi","close","gap") for k in filters) or logic not in ("all","any"):
            raise ValueError("Select at least one valid stretch filter")
        pop=float(body.get("pop",65))/100; rr=float(body.get("rr",1))
        if not (0<threshold<=100 and 0<stretch<=20 and 0<gap<=20 and 0<pop<1 and 0<rr<=10):
            raise ValueError("Invalid thresholds")
        earnings_days=int(body.get("earnings_days",30))
        if not 0<=earnings_days<=90: raise ValueError("Invalid earnings buffer")
        min_score=int(body.get("min_score",65))
        if not 0<=min_score<=100: raise ValueError("Invalid confluence score")
        min_total_oi=int(body.get("min_total_oi",5000))
        if min_total_oi<0: raise ValueError("Minimum total OI must be nonnegative")
        with closing(connection()) as con:
            symbols=[r[0] for r in con.execute("SELECT DISTINCT symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol",(int(body["watchlist"]),))]
            if len(symbols)>250: raise ValueError("Watchlist limit is 250 symbols")
            watchlist_size=len(symbols)
            totals={}; expiries={}; earnings={}; rejected=[]
            if symbols:
                ph=",".join("?" for _ in symbols)
                listed=con.execute(f"SELECT DISTINCT symbol,expiration FROM options WHERE symbol IN ({ph}) AND expiration BETWEEN ? AND ?",(*symbols,(today+timedelta(days=max(1,target_dte-10))).isoformat(),(today+timedelta(days=min(45,target_dte+10))).isoformat())).fetchall()
                for sym,exp in listed:
                    distance=abs((date.fromisoformat(exp)-today).days-target_dte)
                    if sym not in expiries or (distance,exp)<(abs((date.fromisoformat(expiries[sym])-today).days-target_dte),expiries[sym]):
                        expiries[sym]=exp
                groups={}
                for sym,exp in expiries.items(): groups.setdefault(exp,[]).append(sym)
                for exp,group in groups.items():
                    ph=",".join("?" for _ in group)
                    rows=con.execute(f"""WITH latest AS (
                        SELECT symbol,MAX(date) day FROM options WHERE expiration=? AND symbol IN ({ph}) GROUP BY symbol
                    ), stamps AS (
                        SELECT o.symbol,l.day,MAX(o.fetch_ts) stamp FROM latest l JOIN options o ON o.symbol=l.symbol AND o.date=l.day
                        WHERE o.expiration=? GROUP BY o.symbol,l.day
                    ) SELECT o.symbol,SUM(o.oi) FROM stamps s JOIN options o ON o.symbol=s.symbol AND o.date=s.day AND o.fetch_ts IS s.stamp
                    WHERE o.expiration=? AND lower(o.type) IN ('call','put','c','p') GROUP BY o.symbol
                    HAVING COUNT(o.oi)=COUNT(*) AND COUNT(*)=COUNT(DISTINCT lower(o.type)||':'||o.strike)""",(exp,*group,exp,exp)).fetchall()
                    totals.update({r[0]:r[1] for r in rows if r[1] is not None})
            symbols=[sym for sym in symbols if sym in totals and totals[sym]>=min_total_oi]
            eligible_count=len(symbols)
            timings['oi_filter']=round(time.monotonic()-started,3)
            for sym in symbols:
                earnings[sym]=earnings_gate(con,sym,today,date.fromisoformat(expiries[sym]),earnings_days)
                if not earnings[sym]["pass"]: rejected.append(dict(symbol=sym,**earnings[sym]))
            if exclude_earnings: symbols=[sym for sym in symbols if earnings[sym]["pass"]]
            earnings_eligible=len(symbols)
            timings['earnings_filter']=round(time.monotonic()-started-timings['oi_filter'],3)
            # Read canonical local history only as each eligible symbol is evaluated.
            timings['preload']=round(time.monotonic()-started-timings['oi_filter']-timings['earnings_filter'],3)
            candidates=[]; skipped=[]; processed=0
            for symbol in symbols:
                if time.monotonic()>=deadline-25:
                    timed_out=True;break
                processed+=1
                try:
                    frame=history(symbol,tf)
                    if momentum:
                        from ..services.momentum_engine import detect
                        t=detect(frame,body)
                        if not t: continue
                        t["oi_thresholds"]=[float(body.get(k,d)) for k,d in (("oi_build_pct",10),("oi_unwind_pct",10),("oi_stable_pct",5))]
                        if any(not 0<x<=100 for x in t["oi_thresholds"]): raise ValueError("Invalid OI thresholds")
                        try:
                            from .scanner_builder import _ema
                            weekly=history(symbol,"1w")
                            if weekly is not None and len(weekly)>=50:
                                gap_w=float(_ema(weekly.Close,13).iloc[-1]-_ema(weekly.Close,50).iloc[-1])
                                t["weekly"]="aligned" if (gap_w>0)==(t["bias"]=="bullish") else "opposed"
                        except ValueError: pass
                    else:
                        t=technical(frame,tf,threshold,stretch,gap,filters,logic)
                    if not t:
                        skipped.append(dict(symbol=symbol,reason="Missing or insufficient completed indicator history",bars=0 if frame is None else len(frame),latest=None if frame is None or frame.empty else str(frame.index[-1])))
                        continue
                    if not momentum:
                        from ..services.mrt_engine import recovery_triggers
                        selected=body.get("recovery_filters",[])
                        weekly=history(symbol,"1w") if any(k.startswith("weekly_") for k in selected) else None
                        extra=recovery_triggers(frame,weekly,t,body) if selected else {}
                        current={k:v for k,v in t["stretch_evidence"].items() if k in filters and v}
                        directions=set(extra.values())|set(current.values())
                        if len(directions)>1:t["bias"]=None
                        elif extra and logic=="any":t["bias"]=next(iter(directions))
                        t["matched_technical_filters"]={**current,**extra}
                        t["mrt_setup"]="base/recovery" if "base" in extra or "recovery" in extra else "exhaustion"
                    if t["bias"]:
                        zones=[dict(tf="event" if t.get("event_date") else "ema13",lo=t["level"],hi=t["level"],distance_pct=abs(t["spot"]-t["level"])/t["spot"]*100)] if momentum else near_zones(symbol,frame,t,proximity)
                        if zones: candidates.append(dict(symbol=symbol,total_oi=totals[symbol],expiry=expiries[symbol],earnings=earnings[symbol],zones=zones,**t))
                except Exception as exc: skipped.append(dict(symbol=symbol,reason=str(exc) if isinstance(exc,ValueError) else type(exc).__name__))
            timings['technical']=round(time.monotonic()-started-timings['preload']-timings['oi_filter']-timings['earnings_filter'],3)
            candidates.sort(key=lambda r:max(abs(r[k])/limit for f,k,limit in (("rsi","rsidiff90",threshold),("close","stretch",stretch),("gap","ema_gap",gap)) if f in filters and r[k] is not None),reverse=True)
            results=[]
            spread_candidates=[]
            phase_started=time.monotonic()
            for t in candidates:
                if time.monotonic()>=deadline:
                    timed_out=True
                    t.update(status="Technical candidate",reason="Options analysis deferred: time budget",trades=[])
                    results.append(t)
                    continue
                try:
                    analyze(con,t,t["expiry"],(date.fromisoformat(t["expiry"])-today).days,entry_tf,pop,rr,today,earnings_days,min_score,defer_spreads=True)
                    if not momentum and t.get("local_positioning",{}).get("contradiction"):
                        t=continuation_candidate(con,t,entry_tf,pop,rr,today,earnings_days,min_score,body)
                    if t.get("spread_eligible"): spread_candidates.append(t)
                except Exception as exc:
                    t.update(status="Analysis unavailable",reason=type(exc).__name__)
                results.append(t)
            timings["positioning"]=round(time.monotonic()-phase_started,3)
            phase_started=time.monotonic()
            for t in spread_candidates:
                try:
                    qualify_spreads(t,(date.fromisoformat(t["expiry"])-today).days,pop,rr)
                except Exception as exc:
                    t.update(status="Spread analysis unavailable",reason=type(exc).__name__)
            timings["spreads"]=round(time.monotonic()-phase_started,3)
        stage_counts=dict(watchlist=watchlist_size,oi=eligible_count,earnings=earnings_eligible,technical=len(candidates),positioning=len(spread_candidates),spreads=sum(bool(t.get("trades")) for t in results))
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
        return jsonify(stage_counts=stage_counts,partial=timed_out,timings=timings,elapsed=round(time.monotonic()-started,3),results=results,skipped=skipped,scanned=processed,watchlist_size=watchlist_size,oi_eligible=eligible_count,oi_excluded=watchlist_size-eligible_count,min_total_oi=min_total_oi,earnings_eligible=earnings_eligible,earnings_flagged=rejected,target_dte=target_dte,shortlisted=len(candidates),analyzed=len(results),
                       note="Saved-data beta; no live execution or calibrated MRT probability.")
    except (ValueError,KeyError,TypeError) as exc:
        return jsonify(error=str(exc)),400
    finally:
        LOCK.release()

def near_zones(symbol, daily, t, proximity):
    from .scanner_builder import _tv_sr_channels
    spot=t["spot"]
    zones=[]
    for tf in ("1d","1w","1m"):
        frame=daily if tf=="1d" else (history(symbol,"1w") if tf=="1w" else daily.resample("ME").agg({"Open":"first","High":"max","Low":"min","Close":"last"}).dropna().iloc[:-1])
        if frame is None or frame.empty: continue
        ctx={"timeframes":{tf:{"series":{k.lower():frame[k] for k in ("Open","High","Low","Close")}}}}
        digest=hashlib.sha256(pd.util.hash_pandas_object(frame[["Open","High","Low","Close"]],index=True).values.tobytes()).hexdigest()
        key=(tf,digest)
        if key not in _ZONE_CACHE:
            _ZONE_CACHE[key]=_tv_sr_channels(ctx,tf_default=tf)
            if len(_ZONE_CACHE)>1024: _ZONE_CACHE.popitem(last=False)
        else: _ZONE_CACHE.move_to_end(key)
        for zone in _ZONE_CACHE[key]:
            lo,hi=float(zone["lo"]),float(zone["hi"])
            if t["bias"]=="bullish" and lo>spot or t["bias"]=="bearish" and hi<spot: continue
            distance=max(lo-spot,spot-hi,0)/spot*100
            if distance<=proximity: zones.append(dict(tf=tf,lo=lo,hi=hi,distance_pct=distance))
    return sorted(zones,key=lambda z:z["distance_pct"])

def analyze(con,t,expiry,dte,entry_tf,pop,rr,today,earnings_days,min_score=65,defer_spreads=False):
    symbol=t["symbol"]; bias=t["bias"]; spot=t["spot"]; atr=t["atr"]
    t.update(expiry=expiry,status="Watch only",trades=[],flow="Unconfirmed")
    t["earnings"]=earnings_gate(con,symbol,today,date.fromisoformat(expiry),earnings_days)
    if not t["earnings"]["pass"]:
        t["reason"]=t["earnings"]["status"];return
    p=positioning(con,symbol,expiry,spot)
    if not p:
        t["reason"]="Exact expiry missing from saved options";return
    t["positioning"]={k:v for k,v in p.items() if k!="rows"}
    from ..services.mrt_positioning import classify_local
    local_bias=classify_local(p["rows"],spot,bias)
    t["local_positioning"]=local_bias
    t["classification"]=local_bias["classification"]
    t["significant_oi"]={kind:sorted([row for row in p["rows"] if row["kind"]==kind],key=lambda row:row["oi"],reverse=True)[:3] for kind in ("c","p")}
    bullish=bias=="bullish"
    zone=t["zones"][0]
    stop=zone["lo"]-.25*atr if bullish else zone["hi"]+.25*atr
    t.update(stop=stop,tp1=t["ema13"],tp2=t["ema50"],entry_confirmed=False)
    try:
        df=history(symbol,entry_tf)
        if df is not None and len(df)>=12:
            recent=df.iloc[-5:-1]; last=df.iloc[-1]
            trigger=float(recent.High.max() if bullish else recent.Low.min())
            t.update(entry=trigger,entry_confirmed=bool(last.Close>trigger if bullish else last.Close<trigger))
    except ValueError:
        pass
    from ..services.mrt_positioning import evidence,score
    ev=evidence(con,symbol,expiry,spot,bias,t["zones"],atr,t.get("event_date"),*t.get("oi_thresholds",[10,10,5]))
    if not ev:
        t["reason"]="Historical positioning unavailable";return
    t["historical_positioning"]=ev
    t["confluence"]=score(ev,bias,atr,min_score)
    if t.get("setup"):
        from ..services.momentum_engine import momentum_score
        t["confluence"]=momentum_score(ev,bias,atr,local_bias,t.get("weekly"),min_score,bool(t.get("event_date")))
        t["classification"]="Momentum positioning aligned" if local_bias["confirmation"] else local_bias["classification"]
    if local_bias["contradiction"]:
        t["confluence"]["qualified"]=False
        t["status"]=local_bias["classification"]
        t["reason"]="Nearby opposing OI and aligned gamma/delta walls contradict MRT; evaluate continuation separately"
        return
    if not local_bias["confirmation"]:
        t["confluence"]["qualified"]=False
        t["reason"]="Local OI and Greek walls do not confirm MRT"
        return
    if not t["confluence"]["qualified"]:
        t["reason"]="OI stability/unwinding or wall migration not confirmed";return
    local=ev.get("migration",{}).get("oi",{}).get("current")
    if not local:
        t["reason"]="Local OI wall unavailable";return
    t["wall_distance_atr"]=abs(spot-local["strike"])/atr
    t["spread_eligible"]=True
    if not defer_spreads: qualify_spreads(t,dte,pop,rr)

def continuation_candidate(con, original, entry_tf, pop, rr, today, earnings_days, min_score, config):
    """Contradicted MRT is a hypothesis, never an automatic opposite trade."""
    from ..services.momentum_engine import detect
    bias="bearish" if original["bias"]=="bullish" else "bullish"
    symbol=original["symbol"]
    settings=dict(config,rsi=config.get("continuation_rsi",10),gap=config.get("continuation_gap",.75),
                  stretch=config.get("continuation_stretch",1.5),
                  setups=["breakout","retest","trend","gap","candle"],
                  trend_indicators=["rsi","gap","pullback"])
    try:
        frame=history(symbol,"1d")
        candidate=detect(frame,settings)
        if not candidate or candidate["bias"]!=bias:
            original["reason"]="Opposing positioning; independent continuation technical setup not confirmed"
            return original
        t=dict(candidate,symbol=symbol,expiry=original["expiry"],total_oi=original["total_oi"],
               original_mrt_bias=original["bias"],original_mrt_evidence=original,
               trade_class="continuation",oi_thresholds=original.get("oi_thresholds",[10,10,5]))
        level=t["level"]
        if (bias=="bullish" and level>=t["spot"]) or (bias=="bearish" and level<=t["spot"]):
            original["reason"]="Continuation invalidation level is on wrong side of spot"
            return original
        t["zones"]=[dict(tf="event" if t.get("event_date") else "ema13",lo=level,hi=level,distance_pct=abs(t["spot"]-level)/t["spot"]*100)]
        from .scanner_builder import _ema
        weekly=history(symbol,"1w")
        if weekly is not None and len(weekly)>=50:
            w=float(_ema(weekly.Close,13).iloc[-1]-_ema(weekly.Close,50).iloc[-1])
            t["weekly"]="aligned" if (w>0)==(bias=="bullish") else "opposed"
        analyze(con,t,t["expiry"],(date.fromisoformat(t["expiry"])-today).days,entry_tf,pop,rr,today,earnings_days,min_score,defer_spreads=True)
        t["classification"]="Continuation from MRT: "+t.get("classification","unconfirmed")
        return t
    except Exception as exc:
        original["reason"]="Continuation validation unavailable: "+type(exc).__name__
        return original

def qualify_spreads(t,dte,pop,rr):
    symbol,expiry,bias,spot,stop=(t[k] for k in ("symbol","expiry","bias","spot","stop"))
    from .greeks_strategy_scanner import _strike_universe
    universe=_strike_universe(symbol,expiry)
    if not universe.get("date"):
        t["reason"]="No option quotes";return
    t["trades"]=verticals(universe,bias,spot,stop,dte/365,min_pop=pop,min_rr=rr)
    t["reason"]="Live flow, quote freshness, earnings and completed-bar alignment require confirmation"
    if t["trades"]: t["status"]="Conditional spread candidates"
    else: t["reason"]="No spread meets saved quote, liquidity, POP, strike and reward/risk requirements"


@mrt_bp.route("/ui.js")
def ui():
    from flask import Response
    return Response(r"""
const form=document.getElementById('scan'),statusEl=document.getElementById('status'),root=document.getElementById('results');
function node(tag,text,parent){const n=document.createElement(tag);n.textContent=text;parent.append(n);return n;}
function fmt(v){return v==null?'—':typeof v==='number'?Number(v.toFixed(3)).toLocaleString():String(v);}
fetch('/mrt-scanner/api/watchlists').then(r=>r.json()).then(rows=>rows.forEach(w=>{const o=node('option',w.name,form.elements.watchlist);o.value=w.id;})).catch(e=>statusEl.textContent=e.message);
document.getElementById('mrt-save-schedule').onclick=async()=>{
 try{
   if(!form.reportValidity())return;
   const config={...Object.fromEntries(new FormData(form)),recovery_filters:[...form.querySelectorAll('[name=recovery_filter]:checked')].map(e=>e.value),trend_indicators:[...form.querySelectorAll('[name=trend_indicator]:checked')].map(e=>e.value),setups:[...form.querySelectorAll('[name=setup]:checked')].map(e=>e.value),stretch_filters:[...form.querySelectorAll('[name=stretch_filter]:checked')].map(e=>e.value),validate_live:false};
   const time=document.getElementById('mrt-schedule-time').value;
   if(!time)throw Error('Select schedule time');
   const response=await fetch('/signal-notifier/sources',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({kind:'mrt_scanner',label:(config.mode==='momentum'?'Momentum ':'MRT ')+config.watchlist,enabled:false,watchlist_id:config.watchlist,query_text:JSON.stringify(config),schedule_kind:'time',schedule_times:[time]})});
   const data=await response.json();
   if(!response.ok||!data.ok)throw Error(data.error||'Schedule save failed');
   statusEl.textContent='Saved disabled schedule #'+data.source.id+'; enable it in Signal Notifier.';
 }catch(e){statusEl.textContent=e.message;}
};
form.onsubmit=async e=>{e.preventDefault();const btn=form.querySelector('button');btn.disabled=true;root.replaceChildren();statusEl.textContent='Scanning cached history…';try{
const r=await fetch('/mrt-scanner/api/scan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...Object.fromEntries(new FormData(form)),stretch_filters:[...form.querySelectorAll("[name=stretch_filter]:checked")].map(e=>e.value),validate_live:form.elements.validate_live.checked})});
const d=await r.json();if(!r.ok)throw Error(d.error||r.status);
statusEl.textContent=(d.partial?'Partial results (time budget reached) · ':'')+d.oi_eligible+'/'+d.watchlist_size+' passed OI filter (min '+d.min_total_oi+') · '+d.earnings_eligible+' passed earnings policy · '+d.scanned+'/'+d.earnings_eligible+' scanned · '+d.shortlisted+' shortlisted · '+d.analyzed+' analyzed · '+d.skipped.length+' unavailable · '+d.elapsed+'s · '+Object.entries(d.timings).map(([k,v])=>k.replaceAll('_',' ')+': '+v.toFixed(2)+'s').join(' · ');
if(d.stage_counts)node('p',Object.entries(d.stage_counts).map(([k,v])=>k+': '+v).join(' → '),root);
const table=node('table','',root);const head=node('tr','',table);
['Symbol / Bias','Total OI','Expiry','Earnings','S/R zone','Close','RSIDiff90','C–13 ATR','13–50 ATR','Significant call OI','Significant put OI','Positioning confirmation','Trade recommendation','Entry / Stop / Targets','Details'].forEach(k=>node('th',k,head));
for(const x of d.results){
 const tr=node('tr','',table);
 const symbolCell=node('td','',tr);
 const link=node('a',x.symbol,symbolCell);
 link.href='/?'+new URLSearchParams({tab:'dashboard',oi_popup:'1',symbol:x.symbol,expiry:x.expiry||''});
 link.target='_blank';link.rel='noopener noreferrer';
 link.style.cssText='color:#60a5fa;font-weight:700;text-decoration:underline';
 link.title='Open OI Viewer for '+x.symbol+' '+(x.expiry||'');
 link.addEventListener('click',e=>{
   if(e.ctrlKey||e.metaKey||e.shiftKey||e.altKey)return;
   e.preventDefault();
   window.open(link.href,'_blank','popup,width=1450,height=900,noopener,noreferrer');
 });
 node('small',' / '+x.bias+(x.setup?' / '+x.setup:''),symbolCell);
 if(x.original_mrt_bias)node('small',' · Original MRT '+x.original_mrt_bias+' → continuation '+x.bias,symbolCell);
 if(x.matched_technical_filters)node('small',' · '+Object.keys(x.matched_technical_filters).join(' OR ')+' · '+x.mrt_setup,symbolCell);
 if(x.setup)node('small',' · '+(x.matched_setups||[]).join(' OR ')+' · '+(x.trend_triggers||[]).join(' OR ')+' · Weekly '+fmt(x.weekly),symbolCell);
 [x.total_oi,x.expiry,x.earnings?.date||x.earnings?.status,(x.zones||[]).map(z=>z.tf+': '+fmt(z.lo)+'-'+fmt(z.hi)).join(' | '),x.spot,x.rsidiff90,x.stretch,x.ema_gap].forEach(v=>node('td',fmt(v),tr));
 for(const kind of ['c','p']){
  const td=node('td','',tr),p=x.positioning||{},prefix=kind==='c'?'call':'put';
  for(const r of x.significant_oi?.[kind]||[])node('div',fmt(r.strike)+' : '+fmt(r.oi)+' OI · Δ '+fmt(r.oi_change),td);
  node('small','GEX '+fmt(p[prefix+'_gamma_wall'])+' / DEX '+fmt(p[prefix+'_delta_wall']),td);
 }
 const ev=x.historical_positioning||{}, w=ev.windows?.event||ev.windows?.['5']||{};
 const pos=node('td','',tr);
 node('div',x.classification||'Positioning unavailable',pos);
 node('small','Local call/put OI '+fmt(x.local_positioning?.local_oi?.c)+' / '+fmt(x.local_positioning?.local_oi?.p),pos);
 node('div','Score '+fmt(x.confluence?.score)+' / 100',pos);
 node('small','Missing wall history: '+(x.confluence?.missing_migrations||[]).join(', '),pos);
 node('small','Support OI '+fmt(w.support?.state)+' '+fmt(w.support?.pct)+'% · Opposite OI '+fmt(w.opposite?.state)+' '+fmt(w.opposite?.pct)+'%',pos);
 for(const [k,v] of Object.entries(ev.migration||{}))node('div',k+' wall '+fmt(v.prior?.strike)+' → '+fmt(v.current?.strike),pos);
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
