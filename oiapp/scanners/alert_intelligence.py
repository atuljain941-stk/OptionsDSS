"""Opt-in Signal Notifier analytics, independent of alert delivery."""
import datetime as dt
import json
import math
import threading
import uuid
from collections import defaultdict
from zoneinfo import ZoneInfo

ET=ZoneInfo("America/New_York")
LOCK=threading.Lock()
STARTED=False
HORIZONS=(1,3,5,10,15,30)
DEFAULT={"sources":{},"continuous":False,"historical":True,"horizons":[1,3,5,10,15,30,"expiry"],"timezone":"America/New_York","start":"","end":""}

def connection():
    from .signal_notifier import _conn
    return _conn()

def ensure(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS alert_intelligence_settings(id INTEGER PRIMARY KEY CHECK(id=1), config TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS alert_intelligence_features(alert_id INTEGER PRIMARY KEY, captured_at TEXT NOT NULL, payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS alert_intelligence_outcomes(alert_id INTEGER, horizon TEXT, payload TEXT NOT NULL, PRIMARY KEY(alert_id,horizon));
    CREATE TABLE IF NOT EXISTS alert_intelligence_runs(id TEXT PRIMARY KEY, created_at TEXT, payload TEXT NOT NULL);
    """)
    c.commit()

def key(r):
    return "id:"+str(r["source_id"]) if r.get("source_id") is not None else "legacy:"+str(r.get("source_kind") or "")+":"+str(r.get("source_label") or r.get("bucket") or "unknown")

def settings(c):
    row=c.execute("SELECT config FROM alert_intelligence_settings WHERE id=1").fetchone()
    return {**DEFAULT,**json.loads(row[0])} if row else dict(DEFAULT)

def sources(c):
    out={}
    for r in c.execute("SELECT id,kind,label,query_text FROM signal_notifier_sources"):
        out["id:"+str(r["id"])]={"label":r["label"],"kind":r["kind"],"query":r["query_text"],"count":0}
    for r in c.execute("SELECT source_id,source_kind,source_label,bucket,COUNT(*) n, MIN(alert_date) first_date, MAX(alert_date) last_date FROM signal_notifier_alerts GROUP BY source_id,source_kind,source_label,bucket"):
        d=dict(r); k=key(d)
        out.setdefault(k,{"label":d["source_label"] or d["bucket"],"kind":d["source_kind"] or "legacy","count":0})
        out[k]["count"]+=d["n"]
        out[k]["first_date"]=min(out[k].get("first_date") or d["first_date"],d["first_date"])
        out[k]["last_date"]=max(out[k].get("last_date") or d["last_date"],d["last_date"])
    return out

def capture(c,alert_id,opp,source_id):
    # Called inside notifier transaction. No external requests or live reconstruction.
    c.execute("CREATE TABLE IF NOT EXISTS alert_intelligence_features(alert_id INTEGER PRIMARY KEY, captured_at TEXT NOT NULL, payload TEXT NOT NULL)")
    source=c.execute("SELECT * FROM signal_notifier_sources WHERE id=?",(source_id,)).fetchone() if source_id is not None else None
    payload={"opportunity":opp,"source":dict(source) if source else None}
    c.execute("INSERT OR IGNORE INTO alert_intelligence_features VALUES(?,?,?)",(alert_id,dt.datetime.now(ET).isoformat(),json.dumps(payload,default=str)))

def evaluate(config, persist=True, backfill=False):
    import pandas_market_calendars as mcal
    from .backtest_engine import _parse_legs_fallback
    from .alert_diagnostics import analyze, features, number
    from .alert_regime import Regimes
    from .scanner_improvement import recommendations
    from .advisor import report as advisor_report
    from .advisor_research import research
    from .advisor_capture import coverage as capture_coverage
    c=connection()
    try:
        ensure(c)
        rows=[dict(r) for r in c.execute("SELECT * FROM signal_notifier_alerts ORDER BY alert_date,id")]
        selected=config.get("sources",{})
        diagnostics={"total_alerts":len(rows),"selected_sources":len(selected),"source_counts":{}}
        for k in selected:
            subset=[r for r in rows if key(r)==k]
            diagnostics["source_counts"][k]={"total":len(subset),"first_date":min((r["alert_date"] for r in subset),default=None),"last_date":max((r["alert_date"] for r in subset),default=None)}
        rows=[r for r in rows if key(r) in selected]
        diagnostics["source_matched"]=len(rows)
        rows=[r for r in rows if (not config.get("start") or r["alert_date"]>=config["start"]) and (not config.get("end") or r["alert_date"]<=config["end"])]
        diagnostics["date_matched"]=len(rows)
        rows=[r for r in rows if config.get("historical") or r.get("sent_at","")>=(config.get("enabled_at") or "")]
        diagnostics["matched_alerts"]=len(rows)
        if not rows:
            diagnostics["message"]="Select at least one source." if not selected else "No alerts match the selected sources." if not diagnostics["source_matched"] else "No selected alerts in this date range. Check source date coverage or clear dates." if not diagnostics["date_matched"] else "Historical alerts excluded by tracking settings."
            return {"config":config,"results":[],"summary":[],"optimization":[],"diagnostics":diagnostics}
        zone=ZoneInfo(config["timezone"])
        now=dt.datetime.now(ET)
        first=min(dt.date.fromisoformat(r["alert_date"]) for r in rows)
        cal=mcal.get_calendar("NYSE").schedule(first-dt.timedelta(days=7),now.date()+dt.timedelta(days=60))
        sessions={d.date():v.market_close.to_pydatetime().astimezone(ET) for d,v in cal.iterrows()}
        dates=sorted(sessions)
        regimes=Regimes(c,first,backfill=backfill)
        prices={}
        results=[]
        for r in rows:
            k=key(r); sym=r["symbol"]; direction=selected[k]
            if direction=="auto":direction={"PS":"bullish","CS":"bearish","CB":"bullish","PB":"bearish","IC":"neutral"}.get(r["trade_type"],"unknown")
            try:
                sent=dt.datetime.fromisoformat(r["sent_at"])
                sent=(sent.replace(tzinfo=zone) if sent.tzinfo is None else sent).astimezone(ET)
            except (ValueError,TypeError):
                diagnostics["invalid_timestamps"]=diagnostics.get("invalid_timestamps",0)+1
                continue
            if sym not in prices:
                prices[sym]={x["date"]:dict(x) for x in c.execute("SELECT * FROM price_cache WHERE symbol=? AND date>=? ORDER BY date",(sym,first.isoformat()))}
            bars=prices[sym]
            entry=r.get("symbol_price")
            entry_source="recorded alert"
            if not entry or entry<=0:
                prior=[d for d in dates if d<sent.date() and str(d) in bars]
                entry=bars[str(prior[-1])]["close"] if prior else None
                entry_source="prior close proxy"
            feature=c.execute("SELECT payload FROM alert_intelligence_features WHERE alert_id=?",(r["id"],)).fetchone()
            try: factors=features(json.loads(feature[0])) if feature else {}
            except (ValueError,TypeError,AttributeError): factors={}
            try:
                original=json.loads(feature[0]).get("opportunity",{}) if feature else {}
                sector=original.get("sector_etf") if isinstance(original,dict) else None
                if not isinstance(sector,str):sector=None
            except (ValueError,TypeError,AttributeError):sector=None
            from .advisor_sector import sector_at
            sector=sector or sector_at(c,sym,sent.date().isoformat())
            context=regimes.alert(sym,sent.date().isoformat(),sector)
            future=[d for d in dates if d>sent.date()]
            for h in config["horizons"]:
                base={"alert_id":r["id"],"source":k,"label":r.get("source_label") or r["bucket"],"symbol":sym,"alert_date":r["alert_date"],"sent_at":sent.isoformat(),"horizon":str(h),"direction":direction,"score":r.get("score"),"pop":r.get("pop"),"dte":r.get("dte"),"trade_type":r["trade_type"],"grade":r.get("grade") or "Unknown","setup":r.get("bucket") or "Unknown","regime":context,"entry":entry,"entry_source":entry_source,"feature_available":bool(feature),"features":factors,"status":"missing"}
                if h=="expiry":
                    try: target=dt.date.fromisoformat(r["expiry"])
                    except (ValueError,TypeError):base["reason"]="No expiry";results.append(base);continue
                    if target>now.date():base.update(status="pending",reason="Expiry not reached");results.append(base);continue
                    target=max((d for d in dates if d<=target),default=None)
                else: target=future[int(h)-1] if len(future)>=int(h) else None
                if target is None or target<sent.date():base["reason"]="Invalid target";results.append(base);continue
                base["target"]=str(target)
                if target not in sessions or sessions[target]>now:base.update(status="pending",reason="Session not closed");results.append(base);continue
                bar=bars.get(str(target))
                if not bar or not bar.get("close"):base["reason"]="Missing exact session close";results.append(base);continue
                close=float(bar["close"]);base["close"]=close
                if entry and entry>0:
                    ret=100*(close/entry-1)
                    base["return_pct"]=round(ret,3)
                    spy_dates,spy_prices=regimes.series("SPY")
                    prior=[d for d in spy_dates if d<sent.date().isoformat()]
                    if prior and str(target) in spy_prices:
                        base["benchmark_prior_close_return_pct"]=round(100*(spy_prices[str(target)]/spy_prices[prior[-1]]-1),3)
                        if entry_source=="recorded alert":base["relative_return_proxy_pct"]=round(ret-base["benchmark_prior_close_return_pct"],3)
                    if direction in ("bullish","bearish") and entry_source=="recorded alert":base["direction_win"]=ret>0 if direction=="bullish" else ret<0
                    path=[bars[str(d)] for d in dates if sent.date()<d<=target and str(d) in bars]
                    highs=[float(b["high"]) for b in path if b.get("high") is not None]
                    lows=[float(b["low"]) for b in path if b.get("low") is not None]
                    if highs and lows:
                        base["post_entry_high"]=max(highs);base["post_entry_low"]=min(lows)
                        if direction=="bullish":base.update(mfe=round(100*(max(highs)/entry-1),3),mae=round(100*(min(lows)/entry-1),3))
                        elif direction=="bearish":base.update(mfe=round(100*(1-min(lows)/entry),3),mae=round(100*(1-max(highs)/entry),3))
                if h=="expiry" and r["trade_type"] in ("PS","CS","IC"):
                    p={n:r.get(n+"_strike") for n in ("short_put","long_put","short_call","long_call")}
                    if all(v is None for v in p.values()):p=_parse_legs_fallback(r["trade_type"],r.get("legs") or "")
                    credit=number(r.get("est_credit"))
                    base["option_quality"]="Missing or invalid credit/strikes"
                    sp,lp,sc,lc=(p[n] for n in ("short_put","long_put","short_call","long_call"))
                    put=r["trade_type"] in ("PS","IC");call=r["trade_type"] in ("CS","IC")
                    valid=(not put or (sp is not None and lp is not None and sp>lp)) and (not call or (sc is not None and lc is not None and lc>sc)) and (not (put and call) or sp<sc)
                    if valid and credit is not None:
                        width=max(sp-lp if put else 0,lc-sc if call else 0)
                        if 0<credit<width:
                            loss=(min(sp-lp,max(0,sp-close)) if put else 0)+(min(lc-sc,max(0,close-sc)) if call else 0)
                            pnl=100*(credit-loss)
                            base.pop("option_quality",None)
                            base["credit"]=credit
                            base["strikes"]=p
                            base["risk"]=100*(width-credit)
                            reported=number(r.get("max_loss_amt"))
                            if reported is not None and abs(reported-(width-credit))>0.05:base["option_quality"]="Reported risk differs from calculated per-share risk"
                            base.update(estimated_pnl=round(pnl,2),ror=round(100*pnl/(100*(width-credit)),2),option_win=pnl>0,pricing="estimated entry credit / expiry intrinsic, before fees")
                base["status"]="evaluated"
                results.append(base)
                
        if persist:
            c.executemany("INSERT OR REPLACE INTO alert_intelligence_outcomes VALUES(?,?,?)",[(x["alert_id"],x["horizon"],json.dumps(x)) for x in results if x["status"]=="evaluated"])
            c.commit()
        def stats(items):
            d=[x for x in items if "direction_win" in x];o=[x for x in items if "estimated_pnl" in x]
            gains=sum(max(0,x["estimated_pnl"]) for x in o);loss=-sum(min(0,x["estimated_pnl"]) for x in o)
            return {"alerts":len(items),"evaluated":sum(x["status"]=="evaluated" for x in items),"direction_n":len(d),"direction_win_pct":round(100*sum(x["direction_win"] for x in d)/len(d),2) if d else None,"option_n":len(o),"option_win_pct":round(100*sum(x["option_win"] for x in o)/len(o),2) if o else None,"estimated_pnl":round(gains-loss,2) if o else None,"profit_factor":round(gains/loss,2) if loss else None,"avg_ror":round(sum(x["ror"] for x in o)/len(o),2) if o else None}
        groups=defaultdict(list)
        for r in results:groups[(r["source"],r["horizon"])].append(r)
        summary=[{"source":k,"horizon":h,**stats(v)} for (k,h),v in groups.items()]
        optimization=[]
        for (k,h),v in groups.items():
            # Fixed chronological split; only propose score thresholds tested on both segments.
            eligible=[x for x in v if ("option_win" if h=="expiry" else "direction_win") in x and x["score"] is not None]
            if len(eligible)<60:continue
            split=eligible[int(len(eligible)*.7)]["alert_date"]
            train=[x for x in eligible if x["alert_date"]<split and x.get("target","")<split];test=[x for x in eligible if x["alert_date"]>=split]
            metric="option_win" if h=="expiry" else "direction_win"
            def rate(a):return sum(x[metric] for x in a)/len(a) if a else 0
            candidates=[]
            for threshold in (50,60,70,80,90):
                a=[x for x in train if x["score"]>=threshold]
                if len(a)>=20 and len(a)<len(train):candidates.append((rate(a)-rate(train),threshold))
            if not candidates:continue
            gain,threshold=max(candidates)
            b=[x for x in test if x["score"]>=threshold]
            if gain>0 and len(b)>=10 and len(b)<len(test) and rate(b)>rate(test):
                optimization.append({"source":k,"horizon":h,"suggested_min_score":threshold,"train_n":len(train),"test_n":len(test),"filtered_test_n":len(b),"baseline_test_win_pct":round(100*rate(test),2),"filtered_test_win_pct":round(100*rate(b),2),"note":"Exploratory score filter; not a production change or proof of profitability."})
        diagnostics["benchmark_fetch_errors"]=regimes.errors
        diagnostics["evaluated"]=sum(x["status"]=="evaluated" for x in results)
        diagnostics["pending"]=sum(x["status"]=="pending" for x in results)
        diagnostics["missing"]=sum(x["status"]=="missing" for x in results)
        diagnostics["message"]="Matched alerts but no evaluable outcomes. Check cached prices and pending dates." if not diagnostics["evaluated"] else "Analysis completed."
        return {"config":config,"results":results,"summary":summary,"optimization":optimization,"diagnostics":diagnostics,"advanced":analyze(results),"improvements":recommendations(results),"analysis_version":8,"capture_coverage":capture_coverage(c),"research":research(results),"advisor_report":advisor_report(results)}
    finally:c.close()

def register(app):
    from .scanner_improvement import register as register_improvement
    register_improvement(app)
    from .advisor_deployment import register as register_deployment
    register_deployment(app)
    from .advisor_sector import register as register_sector
    register_sector(app)
    from .advisor_weight_replay import register as register_weights
    register_weights(app)
    from flask import request,jsonify,render_template
    from .signal_notifier import _ensure_table
    @app.get("/alert-intelligence")
    def alert_intelligence_page():return render_template("alert_intelligence.html")
    @app.route("/alert-intelligence/settings",methods=["GET","POST"])
    def alert_intelligence_settings():
        _ensure_table();c=connection()
        try:
            ensure(c)
            if request.method=="POST":
                p=request.get_json();known=sources(c)
                if not isinstance(p.get("sources"),dict) or any(k not in known or v not in ("auto","bullish","bearish","neutral") for k,v in p["sources"].items()):return jsonify(error="Invalid sources"),400
                if not p.get("horizons") or any(h not in (*HORIZONS,"expiry") for h in p["horizons"]):return jsonify(error="Invalid horizons"),400
                try:
                    ZoneInfo(p["timezone"])
                    for k in ("start","end"):
                        if p.get(k):dt.date.fromisoformat(p[k])
                    if p.get("start") and p.get("end") and p["start"]>p["end"]:raise ValueError()
                except Exception:return jsonify(error="Invalid timezone or dates"),400
                old=settings(c);p["enabled_at"]=old.get("enabled_at") or dt.datetime.now().isoformat() if old.get("continuous") else dt.datetime.now().isoformat()
                c.execute("INSERT OR REPLACE INTO alert_intelligence_settings VALUES(1,?)",(json.dumps(p),));c.commit()
            return jsonify(config=settings(c),sources=sources(c))
        finally:c.close()
    @app.post("/alert-intelligence/run")
    def alert_intelligence_run():
        if not LOCK.acquire(False):return jsonify(error="Evaluation already running"),409
        try:
            c=connection()
            try:ensure(c);p=settings(c)
            finally:c.close()
            result=evaluate(p,backfill=bool((request.get_json(silent=True) or {}).get("backfill")));rid=uuid.uuid4().hex
            result["run_id"]=rid
            c=connection()
            try:c.execute("INSERT INTO alert_intelligence_runs VALUES(?,?,?)",(rid,dt.datetime.now(ET).isoformat(),json.dumps(result)));c.commit()
            finally:c.close()
            return jsonify(result)
        finally:LOCK.release()
    @app.get("/alert-intelligence/runs")
    def alert_intelligence_runs():
        c=connection()
        try:ensure(c);return jsonify([dict(r) for r in c.execute("SELECT id,created_at FROM alert_intelligence_runs ORDER BY created_at DESC LIMIT 100")])
        finally:c.close()
    @app.get("/alert-intelligence/runs/<rid>")
    def alert_intelligence_detail(rid):
        c=connection()
        try:
            ensure(c);r=c.execute("SELECT payload FROM alert_intelligence_runs WHERE id=?",(rid,)).fetchone()
            return jsonify(json.loads(r[0])) if r else (jsonify(error="Not found"),404)
        finally:c.close()

def start(app):
    global STARTED
    if STARTED:return
    STARTED=True
    def loop():
        import time
        while True:
            try:
                with app.app_context():
                    c=connection()
                    try:ensure(c);p=settings(c)
                    finally:c.close()
                    if p["continuous"] and LOCK.acquire(False):
                        try:evaluate(p)
                        finally:LOCK.release()
            except Exception:app.logger.exception("Alert intelligence evaluation")
            time.sleep(3600)
    threading.Thread(target=loop,daemon=True,name="alert-intelligence").start()
