"""Point-in-time weekly plan captures, Eastern exchange calendar."""
import datetime as dt
import json
import threading
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
SYMBOLS = ("SPY", "QQQ", "IWM")
_lock = threading.Lock()
_started = False
_status = {}

def scheduler_setting(enabled=None):
    from .job_registry import set_enabled, list_jobs
    if enabled is not None:set_enabled("weekly_plan_capture",enabled)
    return next((j["enabled"] for j in list_jobs() if j["key"]=="weekly_plan_capture"),True)

def slots(now):
    import pandas_market_calendars as mcal
    monday = now.date() - dt.timedelta(days=now.weekday())
    schedule = mcal.get_calendar("NYSE").schedule(monday, monday + dt.timedelta(days=6))
    result = []
    for i, (_, row) in enumerate(schedule.iterrows()):
        op = row.market_open.to_pydatetime().astimezone(ET)
        cl = row.market_close.to_pydatetime().astimezone(ET)
        result.extend([("initial" if i == 0 else "morning", op + dt.timedelta(minutes=30)), ("review", cl - dt.timedelta(minutes=15))])
        if i == len(schedule)-1:
            result.append(("outcome", cl + dt.timedelta(minutes=30)))
    return result

def _capture(symbol, expiry=None):
    from ..scanners.spy_strategies import api_weekly, _json_safe
    from ..db import _connect
    from flask import current_app
    from urllib.parse import urlencode
    args = {"symbol": symbol}
    if expiry: args["expiry"] = expiry
    started = dt.datetime.now(ET)
    with current_app.test_request_context("/spy/weekly?" + urlencode(args)):
        response = api_weekly()
        if isinstance(response, tuple): response = response[0]
        p = response.get_json()
    if not p or p.get("error"): raise RuntimeError(str(p))
    con = _connect()
    try:
        end = (dt.date.fromisoformat(p["expiry"]) + dt.timedelta(days=7)).isoformat()
        expiries = [r[0] for r in con.execute("SELECT DISTINCT expiration FROM options WHERE symbol=? AND expiration BETWEEN ? AND ? ORDER BY expiration", (symbol,p["expiry"],end))]
        raw, changes = {}, {}
        for exp in expiries:
            dates = [r[0] for r in con.execute("SELECT DISTINCT date FROM options WHERE symbol=? AND expiration=? ORDER BY date DESC LIMIT 2",(symbol,exp))]
            raw[exp] = {d:[dict(r) for r in con.execute("SELECT * FROM options WHERE symbol=? AND expiration=? AND date=?",(symbol,exp,d))] for d in dates}
            def totals(rows):
                out = {}
                for r in rows:
                    k = (r["type"],r["strike"])
                    out[k] = out.get(k,0) + (r["oi"] or 0)
                return out
            a = totals(raw[exp][dates[0]])
            b = totals(raw[exp][dates[1]]) if len(dates)>1 else {}
            changes[exp] = [{"type":k[0],"strike":k[1],"oi":a.get(k),"prior_oi":b.get(k),"change":a[k]-b[k] if k in a and k in b else None,"date":dates[0],"prior_date":dates[1] if len(dates)>1 else None} for k in sorted(a.keys() | b.keys())]
    finally:
        con.close()
    p.update(raw_oi_snapshots=raw,raw_oi_changes=changes,capture_started_et=started.isoformat(),capture_finished_et=dt.datetime.now(ET).isoformat(),data_quality={"oi_available":bool(raw),"target_oi_available":bool(raw.get(p["expiry"])),"oi_date_is_provider_snapshot_not_position_timestamp":True})
    return _json_safe(p)

def run_slot(app, kind, scheduled, manual=False, symbols=None, expiry=None, strict=False):
    from ..db import _connect, _ensure_saved_scanner_runs_table, list_saved_scanner_runs
    if not _lock.acquire(blocking=False):
        if strict:raise RuntimeError("Weekly capture already running")
        return
    errors=[]; saved=[]
    try:
        with app.app_context():
            _ensure_saved_scanner_runs_table()
            for symbol in (symbols or SYMBOLS):
                name = f"auto_weekly_{scheduled:%Y%m%d_%H%M}_{kind}_{symbol}" + (f"_{expiry}" if expiry else "")
                try:
                    con = _connect()
                    try:
                        exists = con.execute("SELECT 1 FROM saved_scanner_runs WHERE scanner_key=? AND run_name=?",("weekly_plan",name)).fetchone()
                    finally: con.close()
                    if exists:
                        continue
                    monday = scheduled.date()-dt.timedelta(days=scheduled.weekday())
                    initial = next((r["payload"] for r in list_saved_scanner_runs("weekly_plan",symbol=symbol,limit=200) if r["payload"].get("schedule_kind")=="initial" and monday.isoformat() <= r["payload"].get("scheduled_et","")[:10] <= scheduled.date().isoformat()),None)
                    if kind=="outcome":
                        if initial and initial.get("expiry","")>scheduled.date().isoformat():continue
                        if not initial:
                            message = "Skipped weekly outcome: no initial capture for this week"
                            if _status.get(symbol) != message:
                                app.logger.info("%s: %s", symbol, message)
                            _status[symbol] = message
                            continue
                        import yfinance as yf
                        bars = yf.Ticker(symbol).history(period="5d",interval="5m",prepost=False)
                        start = dt.datetime.fromisoformat(initial["capture_finished_et"])
                        bars = bars[(bars.index>=start)&(bars.index<scheduled)]
                        if bars.empty: raise RuntimeError("No outcome bars")
                        entry = initial["spot"]
                        close, high, low = float(bars.Close.iloc[-1]),float(bars.High.max()),float(bars.Low.min())
                        walls = initial.get("week_outlook") or {}
                        lo, hi = walls.get("range_low_1sd"),walls.get("range_high_1sd")
                        p = {"symbol":symbol,"expiry":initial["expiry"],"spot":close,"capture_started_et":dt.datetime.now(ET).isoformat(),"capture_finished_et":dt.datetime.now(ET).isoformat(),"bias":initial.get("bias"),"confidence":initial.get("confidence"),"outcome":{"entry":entry,"close":close,"high":high,"low":low,"return_pct":100*(close/entry-1) if entry else None,"expected_range_held":low>=lo and high<=hi if lo is not None and hi is not None else None,"support_held":low>=walls["support"] if walls.get("support") is not None else None,"resistance_held":high<=walls["resistance"] if walls.get("resistance") is not None else None,"bars":len(bars),"first_bar":str(bars.index[0]),"last_bar":str(bars.index[-1])}}
                    else:
                        p = _capture(symbol,expiry or (initial.get("expiry") if initial and kind!="initial" else None))
                        if expiry and p.get("expiry")!=expiry:raise RuntimeError("Requested expiry unavailable; no substitute saved")
                        if not initial and kind!="initial":
                            p["partial_week_baseline"]=True
                    p.update(schedule_kind=kind,scheduled_et=scheduled.isoformat(),manual=manual,late_seconds=max(0,(dt.datetime.fromisoformat(p["capture_started_et"])-scheduled).total_seconds()))
                    summary = {k:p.get(k) for k in ("symbol","expiry","spot","bias","confidence","dte","schedule_kind","scheduled_et","data_quality","partial_week_baseline","capture_finished_et","late_seconds")}
                    con = _connect()
                    try:
                        con.execute("BEGIN IMMEDIATE")
                        if not con.execute("SELECT 1 FROM saved_scanner_runs WHERE scanner_key=? AND run_name=?",("weekly_plan",name)).fetchone():
                            con.execute("INSERT INTO saved_scanner_runs(scanner_key,run_name,symbol,summary_json,payload_json,note) VALUES(?,?,?,?,?,?)",("weekly_plan",name,symbol,json.dumps(summary,default=str),json.dumps(p,default=str),"ET weekly intelligence"))
                        con.commit()
                    finally: con.close()
                    _status[symbol]="Saved "+name
                    saved.append(symbol)
                except Exception as exc:
                    _status[symbol]=str(exc)
                    errors.append(symbol+": "+str(exc))
                    app.logger.exception("Weekly capture failed: %s",symbol)
    finally: _lock.release()
    if strict and errors:raise RuntimeError("Saved "+",".join(saved)+"; failed "+"; ".join(errors))
    return "Saved "+",".join(saved) if saved else "Already captured"

JOB="weekly_plan_capture"
DEFAULT={"times":["10:00"],"weekdays":[0],"expiry_week":0,"symbols":["SPY","QQQ","IWM"],"timezone":"America/New_York"}

def config():
    from .job_registry import get_schedule
    return {**DEFAULT,**get_schedule(JOB)}

def execute(app, scheduled=None):
    import pandas_market_calendars as mcal
    cfg=config()
    now=dt.datetime.now(ET)
    manual=scheduled is None
    scheduled=scheduled or now.replace(second=0,microsecond=0)
    monday=scheduled.date()-dt.timedelta(days=scheduled.weekday())+dt.timedelta(weeks=cfg["expiry_week"])
    cal=mcal.get_calendar("NYSE").schedule(monday,monday+dt.timedelta(days=4))
    if cal.empty:raise RuntimeError("No trading session in target expiry week")
    expiry=cal.index[-1].date().isoformat()
    if expiry<now.date().isoformat():raise RuntimeError("Target expiry already passed")
    return run_slot(app,"initial",scheduled,manual=manual,symbols=cfg["symbols"],expiry=expiry,strict=True)

def loop(app):
    import time
    from .job_registry import is_enabled,list_jobs
    attempted=set()
    while True:
        try:
            now=dt.datetime.now(ET)
            cfg=config()
            if is_enabled(JOB):
                for t in cfg["times"]:
                    target=dt.datetime.combine(now.date(),dt.time.fromisoformat(t),ET)
                    key=target.isoformat()
                    if now.weekday() in cfg["weekdays"] and target<=now<target+dt.timedelta(minutes=30) and key not in attempted and not any(j["is_running"] for j in list_jobs() if j["key"]==JOB):
                        import pandas_market_calendars as mcal
                        if not mcal.get_calendar("NYSE").schedule(now.date(),now.date()).empty:
                            # Persisted capture names prevent duplicate saved plans after restart.
                            from .job_registry import mark_start,mark_finished,mark_run,log_run_start,log_run_finish
                            attempted.add(key)
                            mark_start(JOB);rid=None
                            try:
                                rid=log_run_start(JOB);note=execute(app,target)
                                mark_run(JOB,True,note);log_run_finish(rid,True,note)
                            except Exception as e:
                                mark_run(JOB,False,str(e));log_run_finish(rid,False,str(e))
                            finally:mark_finished(JOB)
                attempted={k for k in attempted if k[:10]==now.date().isoformat()}
                due=[(k,t) for k,t in slots(now) if k!="initial" and t.date()==now.date() and t<=now and (now-t).total_seconds()<(7200 if k=="outcome" else 1800)]
                if due:run_slot(app,*due[-1],symbols=cfg["symbols"])
        except Exception:app.logger.exception("Weekly scheduler error")
        time.sleep(30)

def start(app):
    global _started
    if _started:return
    from .job_registry import register_job
    register_job(JOB,"Weekly Plan execution & save","Generate and retain a weekly plan for each configured symbol. Times are Eastern.",kind="time",default_schedule=DEFAULT,group="Daily Snapshots (Watchlist/GEX/OI)",run_now_fn=lambda:execute(app))
    _started=True
    threading.Thread(target=loop,args=(app,),daemon=True,name="weekly-intelligence").start()

def register(app):
    from .weekly_backtest import register as register_backtest
    register_backtest(app)
    from flask import jsonify, request
    from ..db import list_saved_scanner_runs
    @app.route("/weekly-intelligence/settings",methods=["GET","POST"])
    def weekly_intelligence_settings():
        if request.method=="POST":
            enabled=(request.get_json(silent=True) or {}).get("enabled")
            if type(enabled) is not bool:return jsonify(error="Boolean enabled required"),400
            scheduler_setting(enabled)
        return jsonify(enabled=scheduler_setting())
    @app.get("/weekly-intelligence/status")
    def weekly_intelligence_status():
        now=dt.datetime.now(ET)
        cfg=config()
        upcoming=sorted((("initial",t.isoformat()) for i in range(8) for day in [now.date()+dt.timedelta(days=i)] if day.weekday() in cfg["weekdays"] for hh in cfg["times"] for t in [dt.datetime.combine(day,dt.time.fromisoformat(hh),ET)] if t>now),key=lambda x:x[1])
        rows=list_saved_scanner_runs("weekly_plan",limit=200)
        return jsonify({"enabled":scheduler_setting(),"worker_started":_started,"next":upcoming[0] if upcoming else None,"running":_lock.locked(),"status":_status,"runs":[{"name":r["run_name"],**r["summary"],"outcome":r["payload"].get("outcome")} for r in rows if r["payload"].get("schedule_kind")]})
    @app.post("/weekly-intelligence/run")
    def weekly_intelligence_run():
        if _lock.locked(): return jsonify({"error":"Capture already running"}),409
        from .job_registry import run_now
        result=run_now(JOB)
        return jsonify(result), (200 if result.get("ok") else 409)
