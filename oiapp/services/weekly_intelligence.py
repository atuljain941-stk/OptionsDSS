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
    from ..db import _connect
    c=_connect()
    try:
        c.execute("CREATE TABLE IF NOT EXISTS weekly_scheduler_settings(id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL)")
        if enabled is not None:
            c.execute("INSERT OR REPLACE INTO weekly_scheduler_settings VALUES(1,?)",(int(enabled),))
        row=c.execute("SELECT enabled FROM weekly_scheduler_settings WHERE id=1").fetchone()
        c.commit()
        return bool(row[0]) if row else True
    finally:c.close()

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

def run_slot(app, kind, scheduled, manual=False):
    from ..db import _connect, _ensure_saved_scanner_runs_table, list_saved_scanner_runs
    if not _lock.acquire(blocking=False): return
    try:
        with app.app_context():
            _ensure_saved_scanner_runs_table()
            for symbol in SYMBOLS:
                name = f"auto_weekly_{scheduled:%Y%m%d_%H%M}_{kind}_{symbol}"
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
                        p = _capture(symbol,initial.get("expiry") if initial and kind!="initial" else None)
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
                except Exception as exc:
                    _status[symbol]=str(exc)
                    app.logger.exception("Weekly capture failed: %s",symbol)
    finally: _lock.release()

def loop(app):
    import time
    while True:
        try:
            now=dt.datetime.now(ET)
            due=[(k,t) for k,t in slots(now) if t.date()==now.date() and t<=now and (now-t).total_seconds()<(7200 if k=="outcome" else 1800)]
            if scheduler_setting():
                initial=next((t for k,t in slots(now) if k=="initial" and t.date()==now.date() and t<=now<t.replace(hour=15,minute=30)),None)
                if initial:run_slot(app,"initial",initial)
                if due and due[-1][0]!="initial":run_slot(app,*due[-1])
        except Exception: app.logger.exception("Weekly scheduler error")
        time.sleep(60)

def start(app):
    global _started
    if _started: return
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
        upcoming=[(k,t.isoformat()) for k,t in slots(now) if t>now]
        if not upcoming: upcoming=[(k,t.isoformat()) for k,t in slots(now+dt.timedelta(days=7))]
        rows=list_saved_scanner_runs("weekly_plan",limit=200)
        return jsonify({"enabled":scheduler_setting(),"worker_started":_started,"next":upcoming[0] if upcoming else None,"running":_lock.locked(),"status":_status,"runs":[{"name":r["run_name"],**r["summary"],"outcome":r["payload"].get("outcome")} for r in rows if r["payload"].get("schedule_kind")]})
    @app.post("/weekly-intelligence/run")
    def weekly_intelligence_run():
        if _lock.locked(): return jsonify({"error":"Capture already running"}),409
        threading.Thread(target=run_slot,args=(app,"manual",dt.datetime.now(ET).replace(second=0,microsecond=0),True),daemon=True).start()
        return jsonify({"ok":True})
