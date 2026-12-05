"""Historical option-chain replay. Never queries live prices."""
import datetime as dt
import math
import uuid
import time
import sqlite3
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

ET = ZoneInfo("America/New_York")
SYMBOLS = ("SPY", "QQQ", "IWM")

def replay(config, progress=None):
    started=time.monotonic()
    deadline=started+90
    queries=0
    query_seconds=0.0
    import pandas_market_calendars as mcal
    from ..db import _connect
    start, end = (dt.date.fromisoformat(config[k]) for k in ("start","end"))
    if not 0 <= (end-start).days <= 730: raise ValueError("Date range must be 0–730 days")
    if end > dt.datetime.now(ET).date(): raise ValueError("End date cannot be in the future")
    entry_day, exit_day, exit_week, expiry_week = (int(config[k]) for k in ("entry_day","exit_day","exit_week","expiry_week"))
    if entry_day not in range(5) or exit_day not in range(5) or exit_week not in range(5) or expiry_week not in range(5): raise ValueError("Invalid weekday or week offset")
    entry_time, exit_time = (dt.time.fromisoformat(config[k]) for k in ("entry_time","exit_time"))
    zone = ZoneInfo(config.get("source_timezone","America/New_York"))
    tolerance = int(config.get("tolerance",30))
    width = float(config.get("width",5))
    fee = float(config.get("fee",0.65))
    if not 0 <= tolerance <= 120 or not 0 < width <= 100 or not 0 <= fee <= 20: raise ValueError("Invalid tolerance, width or fee")
    strategy = config.get("strategy","IC")
    if strategy not in ("IC","PS","CS","AUTO"): raise ValueError("Invalid strategy")
    symbols = config.get("symbols",list(SYMBOLS))
    if not symbols or any(s not in SYMBOLS for s in symbols): raise ValueError("Invalid symbols")
    calendar = mcal.get_calendar("NYSE").schedule(start-dt.timedelta(days=7),end+dt.timedelta(days=35))
    sessions = {d.date(): (r.market_open.to_pydatetime().astimezone(ET),r.market_close.to_pydatetime().astimezone(ET)) for d,r in calendar.iterrows()}
    from ..config import DB_PATH
    from pathlib import Path
    con = sqlite3.connect(Path(DB_PATH).resolve().as_uri()+'?mode=ro',uri=True,timeout=3)
    con.row_factory=sqlite3.Row
    con.execute('PRAGMA query_only=ON')
    con.set_progress_handler(lambda: int(time.monotonic()>deadline),10000)
    results = []
    tables = ['options']
    if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='weekly_option_history'").fetchone(): tables.insert(0,'weekly_option_history')
    def snapshot(symbol, expiry, target, max_age):
        nonlocal queries,query_seconds
        tick=time.monotonic()
        # Legacy fetch_ts is naive local time; caller explicitly selects its timezone.
        local = target.astimezone(zone).replace(tzinfo=None)
        earliest = local-dt.timedelta(minutes=max_age)
        candidates=[]
        for table in tables:
            # Bound legacy options by its existing symbol/expiry/date index.
            bounds=(symbol,expiry,earliest.strftime("%Y-%m-%d %H:%M:%S"),local.strftime("%Y-%m-%d %H:%M:%S"))
            clause=""
            if table=="options":
                clause=" AND date BETWEEN ? AND ?"
                bounds+=(str(earliest.date()-dt.timedelta(days=1)),str(local.date()+dt.timedelta(days=1)))
            stamp=con.execute(f"SELECT MAX(fetch_ts) FROM {table} WHERE symbol=? AND expiration=? AND fetch_ts BETWEEN ? AND ?"+clause,bounds).fetchone()[0]
            queries+=1
            candidates.append((stamp,table))
        stamp, table = max(candidates,key=lambda x:x[0] or "")
        if not stamp:
            query_seconds+=time.monotonic()-tick
            return None, []
        bounds=(symbol,expiry,stamp)
        clause=""
        if table=="options":
            day=dt.date.fromisoformat(stamp[:10]);clause=" AND date BETWEEN ? AND ?";bounds+=(str(day-dt.timedelta(days=1)),str(day+dt.timedelta(days=1)))
        rows=[dict(r) for r in con.execute(f"SELECT type,strike,oi,underlying,bid,ask,iv FROM {table} WHERE symbol=? AND expiration=? AND fetch_ts=?"+clause+" ORDER BY id DESC",bounds)]
        queries+=1
        query_seconds+=time.monotonic()-tick
        return stamp,rows
    def chain(rows):
        out={}
        for r in rows:
            out.setdefault((str(r["type"]).lower(),float(r["strike"])),r)
        return out
    def quote(row, side):
        bid, ask = row.get("bid"), row.get("ask")
        if bid is not None and ask is not None and float(bid)>float(ask): raise ValueError("Crossed bid/ask")
        value=row.get("bid" if side=="sell" else "ask")
        if value is None or not math.isfinite(float(value)) or float(value)<=0: raise ValueError("Missing executable bid/ask")
        return float(value)
    try:
        monday=start-dt.timedelta(days=start.weekday())
        while monday<=end:
            ed=monday+dt.timedelta(days=entry_day)
            xd=monday+dt.timedelta(days=7*exit_week+exit_day)
            expiry_monday=monday+dt.timedelta(days=7*expiry_week)
            expiry_days=[d for d in sessions if expiry_monday<=d<=expiry_monday+dt.timedelta(days=4)]
            expiry=max(expiry_days) if expiry_days else None
            if start<=ed<=end:
                for symbol in dict.fromkeys(symbols):
                    row={"symbol":symbol,"entry_date":str(ed),"exit_date":str(xd),"expiry":str(expiry),"strategy":strategy}
                    results.append(row)
                    if time.monotonic()>deadline:raise TimeoutError("Replay exceeded 90 seconds; check database contention or indexes")
                    if progress:progress(len(results),symbol,str(ed))
                    try:
                        if ed not in sessions or xd not in sessions or not expiry: raise ValueError("Non-trading entry/exit or expiry week")
                        en=dt.datetime.combine(ed,entry_time,ET); ex=dt.datetime.combine(xd,exit_time,ET)
                        if xd>end or ex>dt.datetime.now(ET) or ex<=en or xd>expiry: raise ValueError("Exit outside range, before entry, or after expiry")
                        if not sessions[ed][0]<=en<=sessions[ed][1] or not sessions[xd][0]<=ex<=sessions[xd][1]: raise ValueError("Time outside exchange session")
                        es,er=snapshot(symbol,str(expiry),en,tolerance)
                        row["entry_snapshot"]=es
                        if not er: raise ValueError("Missing entry chain within time tolerance")
                        xs,xr=snapshot(symbol,str(expiry),ex,tolerance)
                        row["exit_snapshot"]=xs
                        if not xr: raise ValueError("Missing exit chain within time tolerance")
                        ec,xc=chain(er),chain(xr)
                        spots=[float(r["underlying"]) for r in er if r.get("underlying") and float(r["underlying"])>0]
                        if not spots: raise ValueError("Missing entry underlying")
                        spot=spots[0]
                        prior_stamp,pr=snapshot(symbol,str(expiry),sessions[ed][0]-dt.timedelta(seconds=1),7*24*60)
                        pc=chain(pr)
                        def wall(typ):
                            candidates=[(k,r) for (t,k),r in ec.items() if t==typ and (k<spot if typ=="put" else k>spot) and (r.get("oi") or 0)>0]
                            if not candidates: raise ValueError("No OI wall")
                            k,r=max(candidates,key=lambda x:(x[1]["oi"],-abs(x[0]-spot)))
                            prev=pc.get((typ,k),{}).get("oi")
                            return {"strike":k,"oi":r["oi"],"oi_change":r["oi"]-prev if prev is not None else None}
                        put=wall("put") if strategy!="CS" else None
                        call=wall("call") if strategy!="PS" else None
                        row.update(spot=spot,put_wall=put,call_wall=call,prior_snapshot=prior_stamp)
                        chosen=strategy
                        if chosen=="AUTO":
                            a,b=put["oi_change"],call["oi_change"]
                            if a is None or b is None: raise ValueError("AUTO needs prior OI")
                            chosen="PS" if a>0 and a>2*max(b,0) else "CS" if b>0 and b>2*max(a,0) else "IC"
                        row["strategy"]=chosen
                        legs=[]
                        for typ,w in (("put",put),("call",call)):
                            if (chosen=="PS" and typ=="call") or (chosen=="CS" and typ=="put"): continue
                            short=w["strike"]; long=short-width if typ=="put" else short+width
                            for side,k in (("sell",short),("buy",long)):
                                if (typ,k) not in ec or (typ,k) not in xc: raise ValueError("Missing exact strike at entry or exit")
                                a,b=ec[(typ,k)],xc[(typ,k)]
                                ep=quote(a,side); xp=quote(b,"buy" if side=="sell" else "sell")
                                legs.append({"type":typ,"side":side,"strike":k,"entry":ep,"exit":xp,"entry_oi":a.get("oi"),"entry_iv":a.get("iv"),"exit_oi":b.get("oi"),"exit_iv":b.get("iv")})
                        credit=sum(l["entry"]*(1 if l["side"]=="sell" else -1) for l in legs)
                        if not 0<credit<width: raise ValueError("Invalid entry credit")
                        pnl=100*sum((l["entry"]-l["exit"])*(1 if l["side"]=="sell" else -1) for l in legs)-2*fee*len(legs)
                        risk=100*(width-credit)+2*fee*len(legs)
                        row.update(status="completed",legs=legs,credit=round(credit,2),pnl=round(pnl,2),risk=round(risk,2),ror=round(100*pnl/risk,2))
                    except ValueError as e: row.update(status="skipped",reason=str(e))
            monday+=dt.timedelta(days=7)
    finally: con.close()
    done=[r for r in results if r["status"]=="completed"]
    def stats(rows):
        d=[r for r in rows if r["status"]=="completed"]
        return {"count":len(d),"skipped":len(rows)-len(d),"pnl":round(sum(r["pnl"] for r in d),2),"win_rate":round(100*sum(r["pnl"]>0 for r in d)/len(d),2) if d else None,"average_ror":round(sum(r["ror"] for r in d)/len(d),2) if d else None}
    summary=stats(results)
    summary["performance"]={"elapsed_seconds":round(time.monotonic()-started,3),"snapshot_queries":queries,"query_seconds":round(query_seconds,3)}
    from collections import Counter
    summary["skip_reasons"]=dict(Counter(r.get("reason","Unknown") for r in results if r["status"]=="skipped"))
    summary["by_symbol"]={symbol:stats([r for r in results if r["symbol"]==symbol]) for symbol in symbols}
    return {"config":config,"summary":summary,"results":results,"method":"OI-wall replay; AUTO is a simple OI-change rule, not the full live Weekly Plan model. Historical bid/ask, one contract per leg, no synthetic fills."}

def register(app):
    from flask import request,jsonify
    from collections import OrderedDict
    import threading
    pending=OrderedDict()
    pending_lock=threading.Lock()
    from ..db import save_saved_scanner_run,list_saved_scanner_runs
    @app.get("/weekly-backtest/coverage")
    def weekly_backtest_coverage():
        from ..db import _connect
        con=_connect()
        try:
            out=[]
            for table in ("options","weekly_option_history"):
                if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():continue
                for r in con.execute(f"SELECT symbol,MIN(fetch_ts) first_snapshot,MAX(fetch_ts) last_snapshot,COUNT(DISTINCT date) days,COUNT(DISTINCT fetch_ts) snapshots,SUM(CASE WHEN bid>0 AND ask>=bid THEN 1 ELSE 0 END) executable_rows,COUNT(*) total_rows FROM {table} WHERE symbol IN ('SPY','QQQ','IWM') GROUP BY symbol"):
                    out.append({"table":table,**dict(r)})
            return jsonify(out)
        finally:con.close()
    @app.post("/weekly-backtest/run")
    def weekly_backtest_run():
        try:
            config=request.get_json()
            result=replay(config)
            result["saved"]=False
            token=uuid.uuid4().hex
            result["preview_id"]=token
            with pending_lock:
                pending[token]=result
                while len(pending)>20:pending.popitem(last=False)
            return jsonify(result)
        except (sqlite3.OperationalError,TimeoutError) as e:return jsonify(error="Historical replay database timeout/error: "+str(e)),503
        except (ValueError,KeyError,TypeError,ZoneInfoNotFoundError) as e: return jsonify(error=str(e)),400
    @app.post("/weekly-backtest/save")
    def weekly_backtest_save():
        p=request.get_json(silent=True) or {}
        name=str(p.get("name") or "").strip()
        if not name or len(name)>100:return jsonify(error="Enter a run name (1–100 characters)"),400
        try:
            with pending_lock:
                preview=pending.get(p.get("preview_id"))
                if preview is None:return jsonify(error="Preview expired; rerun backtest"),409
                result=dict(preview)
            # Unique storage key preserves previous runs with the same display name.
            key="weekly_backtest_"+uuid.uuid4().hex
            result.update(run_name=key,display_name=name,saved=True)
            saved=save_saved_scanner_run("weekly_backtest",key,result,summary=result["summary"],note=name)
            if saved is None:return jsonify(error="Database is read-only or save failed"),409
            return jsonify(result)
        except (ValueError,KeyError,TypeError,ZoneInfoNotFoundError) as e:return jsonify(error=str(e)),400
    @app.get("/weekly-backtest/saved")
    def weekly_backtest_saved():
        return jsonify([{"name":r["run_name"],"display_name":r["payload"].get("display_name",r["run_name"]),"summary":r["summary"],"config":r["payload"].get("config")} for r in list_saved_scanner_runs("weekly_backtest",limit=100)])
    @app.get("/weekly-backtest/saved/<name>")
    def weekly_backtest_detail(name):
        for r in list_saved_scanner_runs("weekly_backtest",run_name=name,limit=10):
            if r["run_name"]==name: return jsonify(r["payload"])
        return jsonify(error="Not found"),404
