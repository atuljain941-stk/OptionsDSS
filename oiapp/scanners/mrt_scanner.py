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
from ..services import level_trades
from ..services.mrt_engine import technical,positioning,verticals
from ..services.mrt_quality import earnings_gate,confluence

mrt_bp=Blueprint("mrt",__name__,url_prefix="/mrt-scanner")
from .ema_context import bp as ema_context_bp
mrt_bp.register_blueprint(ema_context_bp)
from .cvd import bp as cvd_bp
mrt_bp.register_blueprint(cvd_bp)
LOCK=threading.Lock()

from ..services import scan_prices
from ..services.market_data_access import connection, history

@mrt_bp.route("/")
def page():
    return render_template("mrt_scanner.html",initial_mode="both")

@mrt_bp.route("/momentum")
def momentum_page():
    return render_template("mrt_scanner.html",initial_mode="momentum")

@mrt_bp.route("/api/watchlists")
def watchlists():
    with closing(connection()) as con:
        return jsonify([dict(id=r[0],name=r[1]) for r in con.execute("SELECT id,name FROM watchlists ORDER BY name")])

@mrt_bp.route("/api/scan",methods=["POST"])
@scan_prices.scoped
def scan():
    if not LOCK.acquire(blocking=False):
        return jsonify(error="MRT scan already running"),409
    try:
        started=time.monotonic()
        timings={}
        deadline=started+180
        timed_out=False
        body=request.get_json(silent=True) or {}
        level_cfg=level_trades.rules(body)
        mode=body.get("mode","mrt")
        if mode not in ("mrt","momentum","both"):
            raise ValueError("Select MRT, momentum or both")
        tf=body.get("tf","1d")
        trend=dict(body)
        for name,default in (("rsi",10),("gap",.75),("stretch",1.5)):
            trend[name]=body.get("trend_"+name,body.get(name,default) if mode=="momentum" else default)
        oi_limits=[float(body.get(k,d)) for k,d in (("oi_build_pct",10),("oi_unwind_pct",10),("oi_stable_pct",5))]
        if any(not 0<x<=100 for x in oi_limits):
            raise ValueError("Invalid OI thresholds")
        if mode!="mrt" and not trend.get("setups",["trend"]):
            raise ValueError("Select a trend setup")
        entry_tf=body.get("entry_tf","1h")
        if tf not in ("1h","2h","4h","1d") or entry_tf not in ("1h","2h","4h","1d"):
            raise ValueError("Unsupported cached timeframe")
        today=datetime.now(ET).date()
        sessions=level_trades.session_days(today)
        target_dte=int(body.get("target_dte",30))
        proximity=float(body.get("sr_proximity",0.5))
        if not 1<=target_dte<=45 or not 0<proximity<=10:
            raise ValueError("Invalid target DTE or S/R proximity")
        exclude_earnings=str(body.get("exclude_earnings","1"))!="0"
        threshold=float(body.get("rsi",20)); stretch=float(body.get("stretch",1.5)); gap=float(body.get("gap",1.5))
        filters=body.get("stretch_filters",["rsi","close","gap"])
        logic=body.get("stretch_logic","all")
        if mode=="momentum": filters=["rsi"]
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
            available=set(scan_prices.prepare(symbols))
            if symbols and not available:
                return jsonify(error="No fresh hourly prices available. Alerts withheld.",prices=scan_prices.summary()),503
            timings['preload']=round(time.monotonic()-started-timings['oi_filter']-timings['earnings_filter'],3)
            candidates=[]; skipped=[]; processed=0
            for symbol in symbols:
                if time.monotonic()>=deadline-25:
                    timed_out=True;break
                processed+=1
                try:
                    price=scan_prices.quote(symbol)
                    frame=history(symbol,tf)
                    if frame is None or len(frame)<250:
                        raise ValueError("Insufficient completed "+tf+" history")
                    daily=frame if tf=="1d" else None
                    weekly=None
                    for kind in (("mrt","momentum") if mode=="both" else (mode,)):
                        try:
                            if kind=="momentum":
                                from ..services.momentum_engine import detect
                                t=detect(frame,trend)
                                if not t: continue
                                if weekly is None: weekly=history(symbol,"1w")
                                if weekly is not None and len(weekly)>=50:
                                    from .scanner_builder import _ema
                                    gap_w=float(_ema(weekly.Close,13).iloc[-1]-_ema(weekly.Close,50).iloc[-1])
                                    t["weekly"]="aligned" if (gap_w>0)==(t["bias"]=="bullish") else "opposed"
                                zones=[dict(tf="event" if t.get("event_date") else "ema13",lo=t["level"],hi=t["level"],distance_pct=abs(t["spot"]-t["level"])/t["spot"]*100)]
                            else:
                                t=technical(frame,tf,threshold,stretch,gap,filters,logic)
                                if not t: continue
                                from ..services.mrt_engine import recovery_triggers
                                selected=body.get("recovery_filters",[])
                                if any(k.startswith("weekly_") for k in selected):
                                    weekly=history(symbol,"1w")
                                extra=recovery_triggers(frame,weekly,t,body) if selected else {}
                                current={k:v for k,v in t["stretch_evidence"].items() if k in filters and v}
                                directions=set(extra.values())|set(current.values())
                                if len(directions)>1:t["bias"]=None
                                elif extra and logic=="any":t["bias"]=next(iter(directions))
                                if not t["bias"]:continue
                                t["matched_technical_filters"]={**current,**extra}
                                t["mrt_setup"]="base/recovery" if "base" in extra or "recovery" in extra else "exhaustion"
                                if daily is None: daily=history(symbol,"1d")
                                zones=near_zones(symbol,daily,t,proximity)
                                if not zones:
                                    zones=[z for z in level_trades.levels(daily,t["atr"],str(daily.index[-1])[:10])
                                           if max(z["lo"]-t["spot"],t["spot"]-z["hi"],0)<=proximity*t["spot"]/100]
                                    zones=[dict(z,tf="structure") for z in zones]
                            if zones:
                                candidates.append(dict(symbol=symbol,market_price=price,total_oi=totals[symbol],expiry=expiries[symbol],
                                    earnings=earnings[symbol],zones=zones,setup_tf=tf,entry_tf=entry_tf,trade_class=kind,
                                    level_cfg=level_cfg,sessions=sessions,oi_thresholds=oi_limits,**t))
                        except Exception as exc:
                            skipped.append(dict(symbol=symbol,reason=kind+": "+str(exc)[:150]))
                except Exception as exc: skipped.append(dict(symbol=symbol,reason=str(exc)[:150]))
            timings['technical']=round(time.monotonic()-started-timings['preload']-timings['oi_filter']-timings['earnings_filter'],3)
            candidates.sort(key=lambda r:abs(r.get("rsidiff90") or 0),reverse=True)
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
                    if t.get("spread_eligible"): spread_candidates.append(t)
                except Exception as exc:
                    t.update(status="Analysis unavailable",trades=[],reason=str(exc) if isinstance(exc,ValueError) else type(exc).__name__)
                results.append(t)
            timings["positioning"]=round(time.monotonic()-phase_started,3)
            phase_started=time.monotonic()
            eligible={}
            for t in spread_candidates:
                eligible.setdefault(t["symbol"],[]).append(t)
            for group in eligible.values():
                if len({x["bias"] for x in group})>1:
                    for t in group:
                        t.update(spread_eligible=False,reason="Opposing qualified setups")
                        t["confluence"]["qualified"]=False
                elif len(group)>1:
                    best=max(group,key=lambda x:x["confluence"]["score"])
                    for t in group:
                        if t is not best:
                            t.update(spread_eligible=False,reason="Same direction covered by higher scoring setup")
                            t["confluence"]["qualified"]=False
            spread_candidates=[t for t in spread_candidates if t["spread_eligible"]]
            for t in spread_candidates:
                if time.monotonic()>=deadline:
                    timed_out=True;break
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
        if body.get("validate_live") is True:
            for r in results:
                if not r.get("trades"):continue
                live=r.get("live_validation",{})
                sign=1 if r["bias"]=="bullish" else -1
                if not live.get("qualified") or sign*live.get("delta",0)<=0:
                    r["trades"]=[]
                else:
                    r["trades"]=[v for v in r["trades"] if (v.get("live_credit") or 0)>=v["credit"]]
                if not r["trades"]:
                    r.update(status="Watch only",reason="Live delta or spread credit unconfirmed (top five only)")
                    r["confluence"]["qualified"]=False
        stage_counts["spreads"]=sum(bool(t.get("trades")) for t in results)
        results.sort(key=lambda r:(bool(r.get("trades")),r.get("confluence",{}).get("score",0)),reverse=True)
        return jsonify(prices=scan_prices.summary(),stage_counts=stage_counts,partial=timed_out,timings=timings,elapsed=round(time.monotonic()-started,3),results=results,skipped=skipped,scanned=processed,watchlist_size=watchlist_size,oi_eligible=eligible_count,oi_excluded=watchlist_size-eligible_count,min_total_oi=min_total_oi,earnings_eligible=earnings_eligible,earnings_flagged=rejected,target_dte=target_dte,shortlisted=len(candidates),analyzed=len(results),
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
    daily=history(symbol,"1d")
    df=daily if entry_tf=="1d" else history(symbol,entry_tf)
    from ..services.mrt_positioning import evidence,score
    dates=t.get("sessions") or level_trades.session_days(today)
    cfg=t.get("level_cfg") or level_trades.rules({})
    prepared=level_trades.prepare(t,daily,df,dates,cfg,bool(t.get("setup")))
    anchor=prepared[1].get("zone",t["zones"][0])
    ev=evidence(con,symbol,expiry,prepared[1]["entry"],bias,[anchor],atr,t.get("event_date"),*t.get("oi_thresholds",[10,10,5]))
    if not ev:
        t["reason"]="Historical positioning unavailable";return
    t["historical_positioning"]=ev
    t["confluence"]=score(ev,bias,atr,min_score)
    if t.get("setup"):
        from ..services.momentum_engine import momentum_score
        t["confluence"]=momentum_score(ev,bias,atr,local_bias,t.get("weekly"),min_score,bool(t.get("event_date")))
        t["classification"]="Momentum positioning aligned" if local_bias["confirmation"] else local_bias["classification"]
    reason=level_trades.evaluate(t,daily,df,p,ev,dates,cfg,bool(t.get("setup")),prepared)
    if not reason and t.get("market_price"):
        current=t["market_price"]["price"]
        direction=1 if bias=="bullish" else -1
        risk=direction*(current-t["stop"])
        room=direction*(t["tp1"]-current)
        if risk<=0 or room<cfg["level_rr"]*risk or abs(current-t["entry"])>.5*atr:
            reason="Latest price invalidates entry or reward/risk"
    if reason:
        t["confluence"]["qualified"]=False
        t["reason"]=reason
        return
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

def qualify_spreads(t,dte,pop,rr):
    symbol,expiry,bias,spot,stop=(t[k] for k in ("symbol","expiry","bias","spot","stop"))
    from .greeks_strategy_scanner import _strike_universe
    universe=_strike_universe(symbol,expiry)
    if not universe.get("date"):
        t["reason"]="No option quotes";return
    t["trades"]=verticals(universe,bias,t["entry"],stop,dte/365,min_pop=pop,min_rr=rr)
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
const el=id=>document.getElementById(id), saved=el('saved')
const labels={mrt:'MRT',momentum:'Trend',both:'Both'}
const multi={stretch_filter:'stretch_filters',recovery_filter:'recovery_filters',setup:'setups',trend_indicator:'trend_indicators'}
function switchMode(){
 for(const box of form.querySelectorAll('.mrt,.trend')){
  box.hidden=box.disabled=box.classList.contains('mrt')?el('mode').value==='momentum':el('mode').value==='mrt'
 }
}
el('mode').onchange=switchMode
switchMode()
function config(){
 const fd=new FormData(form), data=Object.fromEntries(fd)
 for(const [key,target] of Object.entries(multi)){data[target]=fd.getAll(key);delete data[key]}
 data.validate_live=form.elements.validate_live.checked
 data.level_schedule=true
 if(data.mode!=='momentum'&&!data.stretch_filters.length)throw Error('Choose a stretch filter')
 if(data.mode!=='mrt'&&!data.setups.length)throw Error('Choose a trend setup')
 return data
}
async function schedules(id=''){
 const [list,global]=await Promise.all(['sources','config'].map(path=>fetch('/signal-notifier/'+path).then(r=>r.json())))
 if(!list.ok)throw Error(list.error)
 el('master').textContent=(global.enabled?'Signal Notifier enabled':'Signal Notifier off · enable it to deliver alerts')+' · NYSE sessions, Eastern time · Manual scans never send alerts.'
 saved.replaceChildren(new Option('New schedule',''))
 for(const source of list.sources.filter(x=>x.kind==='mrt_scanner')){
  let cfg
  try{cfg=JSON.parse(source.query_text)}catch{continue}
  if(!cfg?.level_schedule)continue
  const opt=new Option((source.enabled?'On · ':'Off · ')+source.label,source.id)
  opt.source=source;saved.append(opt)
 }
 saved.value=String(id)
}
saved.onchange=()=>{
 const src=saved.selectedOptions[0]?.source
 if(!src){el('enable').checked=false;return}
 const cfg=JSON.parse(src.query_text)
 form.reset()
 for(const field of form.elements){
  if(!field.name)continue
  if(multi[field.name])field.checked=(cfg[multi[field.name]]||[]).includes(field.value)
  else if(field.type==='checkbox')field.checked=!!cfg[field.name]
  else if(cfg[field.name]!=null)field.value=cfg[field.name]
 }
 el('times').value=src.schedule_times.join(', ')
 el('enable').checked=!!src.enabled
 switchMode()
 statusEl.textContent='Loaded schedule #'+src.id+' · '+(src.last_error||src.last_run_at||'No runs yet')
}
schedules().catch(e=>el('master').textContent=e.message)
el('save').onclick=async()=>{
 if(!form.reportValidity())return
 el('save').disabled=true
 try{
  const cfg=config(),id=saved.value
  const times=[...new Set(el('times').value.split(',').map(x=>x.trim()))].sort()
  if(times.some(x=>!/^([01]\d|2[0-3]):[0-5]\d$/.test(x)))throw Error('Enter ET times like 10:35, 14:35')
  const label=[labels[cfg.mode],form.elements.watchlist.selectedOptions[0].text,cfg.tf+' → '+cfg.entry_tf,times.join(', ')+' ET'].join(' · ')
  const resp=await fetch('/signal-notifier/sources'+(id?'/'+id:''),{method:id?'PUT':'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
    kind:'mrt_scanner',label,enabled:el('enable').checked,watchlist_id:cfg.watchlist,query_text:JSON.stringify(cfg),schedule_kind:'time',schedule_times:times
  })})
  const data=await resp.json()
  if(!data.ok)throw Error(data.error)
  await schedules(data.source.id)
  statusEl.textContent='Saved schedule #'+data.source.id+' · '+label
 }catch(e){statusEl.textContent=e.message}finally{el('save').disabled=false}
}
form.onsubmit=async e=>{e.preventDefault();const btn=form.querySelector('button');btn.disabled=true;root.replaceChildren();statusEl.textContent='Checking prices and scanning completed candles…';try{
const r=await fetch('/mrt-scanner/api/scan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(config())});
const d=await r.json();if(!r.ok)throw Error(d.error||r.status);
statusEl.textContent=(d.partial?'Partial results (time budget reached) · ':'')+d.oi_eligible+'/'+d.watchlist_size+' passed OI filter (min '+d.min_total_oi+') · '+d.earnings_eligible+' passed earnings policy · '+d.scanned+'/'+d.earnings_eligible+' scanned · '+d.shortlisted+' shortlisted · '+d.analyzed+' analyzed · '+d.skipped.length+' unavailable · '+d.elapsed+'s · '+Object.entries(d.timings).map(([k,v])=>k.replaceAll('_',' ')+': '+v.toFixed(2)+'s').join(' · ');
if(d.prices)node('p',d.prices.cached+' prices reused · '+d.prices.refreshed+' refreshed · '+d.prices.unavailable+' unavailable',root);
if(d.stage_counts)node('p',Object.entries(d.stage_counts).map(([k,v])=>k+': '+v).join(' → '),root);
const table=node('table','',root);const head=node('tr','',table);
['Symbol / Bias','Level reaction','Fresh OI changes','Total OI','Expiry','Earnings','S/R zone','Close','RSIDiff90','C–13 ATR','13–50 ATR','Significant call OI','Significant put OI','Positioning confirmation','Trade recommendation','Entry / Stop / Targets','Details'].forEach(k=>node('th',k,head));
for(const x of d.results){
 const tr=node('tr','',table);
 const symbolCell=node('td','',tr);
 const link=node('a',x.symbol,symbolCell);
 if(x.market_price){
  const p=x.market_price
  node('div',fmt(p.price)+' · '+(p.partial?'forming':'closed')+' hourly bar',symbolCell)
  node('small','Bar '+p.bar_start.slice(0,16)+' ET · checked '+p.observed.slice(11,16)+' ET',symbolCell)
 }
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
 if(x.trades?.length)tr.dataset.ready='1'
 const plan=x.level_plan||{},zone=plan.zone,oi=x.fresh_oi
 const level=node('td',plan.state||'Pending',tr)
 if(zone){
  node('small',fmt(zone.lo)+'–'+fmt(zone.hi)+' · '+zone.sources.join(' / '),level)
  node('small','Strength '+fmt(plan.strength)+' · '+zone.reactions+' reactions · RVOL '+fmt(plan.rvol),level)
  node('small','Next '+fmt(plan.next_level)+' · '+(plan.target_source||'—')+' · R/R '+fmt(x.underlying_rr),level)
 }
 const fresh=node('td',oi?.confirmed?'Confirmed':'Watch',tr)
 if(oi){
  node('small',oi.dates.join(' → '),fresh)
  for(const kind of ['put','call']){
   const v=oi[kind]
   node('small',kind+' '+(v?.state||'unknown')+' · Δ '+fmt(v?.change)+' ('+fmt(v?.pct)+'%)',fresh)
  }
  if(oi.reason)node('small',oi.reason,fresh)
 }
 node('small',(labels[x.trade_class]||'')+' · '+x.setup_tf+' → '+x.entry_tf,symbolCell)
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
 for(const v of x.trades||[]){node('div',v.strategy+' '+fmt(v.short)+' / '+fmt(v.long),trade);node('small',x.expiry+' · Credit '+fmt(v.credit)+' · Model POP '+fmt(v.pop*100)+'% · R/R '+fmt(v.rr)+' · Max loss '+fmt(v.max_loss),trade);}
 if(!x.trades?.length)node('div',x.status+' — '+(x.reason||'No qualifying spread'),trade);
 node('td',[x.entry,x.stop,x.tp1,x.tp2].map(fmt).join(' / '),tr);
 const td=node('td','',tr),details=node('details','',td);node('summary','Evidence',details);node('pre',JSON.stringify(x,null,2),details);
}
if(d.skipped.length){const details=node('details','',root);node('summary','Unavailable symbols',details);const t=node('table','',details);const h=node('tr','',t);['Symbol','Reason','Completed bars','Latest bar'].forEach(k=>node('th',k,h));d.skipped.forEach(x=>{const tr=node('tr','',t);['symbol','reason','bars','latest'].forEach(k=>node('td',fmt(x[k]),tr));});}
if(!d.results.length)node('p',d.skipped.length===d.scanned?'No symbols could be evaluated. Check cached candle diagnostics.':'No evaluated candidates passed technical filters.',root);
}catch(e){statusEl.textContent=e.message;}finally{btn.disabled=false;}};
""",mimetype="application/javascript")
