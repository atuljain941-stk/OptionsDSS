"""Saved-data price action scanner; no options or provider calls."""
import hashlib
import json
import sqlite3
import threading
import time
from contextlib import closing
from datetime import datetime,timedelta
import pandas as pd
from flask import Blueprint,jsonify,request,render_template
from ..config import DB_PATH
from ..services.market_data_access import connection,history
from ..services.mrt_bars import completed,schedule_for
from ..services.delta_flow import ET
from ..services.impulse_cisd import VERSION,config,impulses,entry_state,valid

bp=Blueprint("impulse_cisd",__name__,url_prefix="/impulse-cisd")
LOCK=threading.Lock()

def _json(x):return json.dumps(x,sort_keys=True,allow_nan=False)
def _hash(x):return hashlib.sha256(_json(x).encode()).hexdigest()

def _schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS cisd_runs (scope TEXT PRIMARY KEY, captured TEXT NOT NULL, payload TEXT NOT NULL)")
    db.execute("""CREATE TABLE IF NOT EXISTS cisd_events (
        id TEXT PRIMARY KEY, scope TEXT NOT NULL, captured TEXT NOT NULL,
        payload TEXT NOT NULL, delivery TEXT NOT NULL DEFAULT 'pending')""")
    db.execute("CREATE INDEX IF NOT EXISTS idx_cisd_events_scope ON cisd_events(scope,captured)")
    db.execute("""CREATE TABLE IF NOT EXISTS cisd_setups (id TEXT PRIMARY KEY, scope TEXT NOT NULL, first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, stage TEXT NOT NULL, payload TEXT NOT NULL)""")

def _db():
    return sqlite3.connect(DB_PATH,timeout=3)

def _schedule(now):
    return schedule_for(now.year-1,(now.date()+timedelta(days=7)).isoformat())

def _expected(schedule,now,after,tf):
    expected=[]
    for day,row in schedule.loc[pd.Timestamp(after)+pd.Timedelta(days=1):pd.Timestamp(now.date())].iterrows():
        left=row.market_open
        while left<row.market_close:
            right=min(left+pd.Timedelta(hours=int(tf[0])),row.market_close)
            if right<=now:expected.append(left)
            left=right
    return pd.DatetimeIndex(expected)

def _coverage(frame,expected):
    if not len(expected):return True
    if frame is None or frame.empty:return False
    idx=pd.DatetimeIndex(frame.index)
    if idx.tz is None:return False
    return bool(expected.isin(idx).all())

def _event_id(scope,r):
    return _hash([scope,r["symbol"],r["direction"],r["impulse_tf"],r["impulse_start"],
                  r["impulse_end"],r["entry_tf"],r["trigger_time"]])

def _grade(event,frame,schedule,now):
    if frame is None or frame.empty or event.get("outcome"):return event
    trigger=pd.Timestamp(event["trigger_time"])
    if trigger.tz is None:return event
    day=trigger.tz_convert("America/New_York").date()
    expected=_expected(schedule,now,day-timedelta(days=1),event["entry_tf"])
    expected=expected[expected>trigger]
    if not _coverage(frame,expected):return event
    bull=event["direction"]=="bullish"
    for stamp,r in frame.loc[frame.index>trigger].iterrows():
        stop=r.Low<=event["stop"] if bull else r.High>=event["stop"]
        target=r.High>=event["target"] if bull else r.Low<=event["target"]
        if stop or target:
            return {**event,"stage":"Resolved","outcome":"ambiguous" if stop and target else "stop" if stop else "target",
                    "outcome_time":str(stamp),"reason":"Post-confirmation structural level reached"}
    return event

def run(body,save=True):
    c=config(body);wl=int(body["watchlist_id"]);scope=_hash([VERSION,wl,c])
    if not LOCK.acquire(blocking=False):raise RuntimeError("Impulse/CISD scan already running")
    try:
        started=time.monotonic();now=pd.Timestamp(datetime.now(ET));stamp=now.isoformat()
        schedule=_schedule(now);closed=schedule[schedule.market_close<=now]
        last_day=closed.index[-1].date()
        with closing(connection()) as db:
            symbols=[r[0] for r in db.execute("SELECT DISTINCT symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol",(wl,))]
        if not symbols or len(symbols)>300:raise ValueError("Select a watchlist of 1–300 symbols")
        prior_events={}
        if save:
            with closing(_db()) as db:
                _schema(db)
                for payload, in db.execute("SELECT payload FROM cisd_events WHERE scope=?",(scope,)):
                    event=json.loads(payload)
                    if event.get("trigger_time") and not event.get("outcome") and pd.Timestamp(event["trigger_time"]).date()>=now.date()-timedelta(days=60):
                        prior_events.setdefault(event["symbol"],[]).append(event)
                db.commit()
        rows=[];missing=[];graded=[];daily_ok=0;shortlist=0;hourly_loads=0
        for sym in symbols:
            try:
                daily=history(sym,"1d")
                if not valid(daily) or daily.index[-1].date()!=last_day or len(daily)<25:
                    missing.append(dict(symbol=sym,tf="1d",reason="Missing/stale daily history"));continue
                daily_dates=set(pd.DatetimeIndex(daily.index).date)
                if not set(closed.index[-25:].date).issubset(daily_dates):
                    missing.append(dict(symbol=sym,tf="1d",reason="Gaps in recent daily history"));continue
                daily_ok+=1
                setups=[]
                for tf in c["impulse_tfs"]:
                    f=daily if tf=="1d" else completed(daily,"1w",now=now)
                    if not valid(f) or len(f)<25:
                        missing.append(dict(symbol=sym,tf=tf,reason="Insufficient completed impulse history"));continue
                    if tf=="1w":
                        first=f.index[-25]-pd.Timedelta(days=4)
                        expected_days=set(closed.loc[first:f.index[-1]].index.date)
                        if not expected_days.issubset(daily_dates):
                            missing.append(dict(symbol=sym,tf=tf,reason="Gaps in weekly source history"));continue
                    setups.extend(impulses(f,tf,c))
                if not setups and sym not in prior_events:continue
                shortlist+=bool(setups)
                # One H1 read, reuse for H4; no intraday work for rejected symbols.
                hourly_loads+=1
                hourly=history(sym,"1h")
                frames={"1h":hourly}
                if "4h" in c["entry_tfs"]:frames["4h"]=completed(hourly,"4h",now=now)
                for event in prior_events.get(sym,[]):
                    updated=_grade(event,frames.get(event["entry_tf"]),schedule,now)
                    if updated.get("outcome"):graded.append(updated)
                for imp in setups:
                    for tf in c["entry_tfs"]:
                        expected=_expected(schedule,now,imp["impulse_end"],tf)
                        f=frames.get(tf)
                        if len(expected) and not _coverage(f,expected):
                            missing.append(dict(symbol=sym,tf=tf,reason="Missing/stale entry bars since impulse"))
                            r={**imp,"entry_tf":tf,"stage":"Data unavailable","reason":"Incomplete entry history"}
                        elif not len(expected):
                            r={**imp,"entry_tf":tf,"stage":"Awaiting pullback","reason":"No completed entry bars after impulse"}
                        else:r=entry_state(imp,f,tf,c)
                        r["symbol"]=sym
                        if r.get("trigger_time"):r["event_id"]=_event_id(scope,r)
                        rows.append(r)
            except Exception as exc:
                missing.append(dict(symbol=sym,tf="unknown",reason=str(exc)[:200]))
        rank={"Confirmed":0,"CISD watch":1,"Pullback":2,"Awaiting pullback":3,"Confirmed — watch only":4,"Data unavailable":5,"Resolved":6,"Invalidated":7}
        rows.sort(key=lambda r:(rank.get(r["stage"],9),-r.get("rr",0) if r.get("rr") is not None else 0,r["symbol"]))
        result=dict(scope=scope,captured=stamp,config=c,watchlist_id=wl,universe=len(symbols),daily_ok=daily_ok,
                    shortlisted=shortlist,hourly_loads=hourly_loads,missing=missing,rows=rows,
                    elapsed=round(time.monotonic()-started,2),note="Completed saved bars only; price-action research, not POP. Missing coverage is not a rejection.")
        result["resolved_updates"]=len(graded)
        result["backfill_requested"]=[]
        if save:
            # Queue only missing required histories; existing scheduler owns pulls.
            from .scanner_builder import _ensure_backfill_queue_table,_ensure_intraday_backfill_queue_table
            needed=sorted({(m["symbol"],"intraday" if m["tf"] in ("1h","4h") else "daily") for m in missing if m["tf"] in ("1h","4h","1d","1w")})
            if needed:
                try:
                    with closing(_db()) as db:
                        for kind,table,ensure in (("daily","price_backfill_queue",_ensure_backfill_queue_table),("intraday","intraday_backfill_queue",_ensure_intraday_backfill_queue_table)):
                            group=[(sym,) for sym,k in needed if k==kind]
                            if not group:continue
                            ensure(db)
                            db.executemany(f"""INSERT INTO {table}(symbol,queued_at,status) VALUES(?,datetime('now'),'pending')
                                ON CONFLICT(symbol) DO UPDATE SET queued_at=datetime('now'),status='pending'
                                WHERE {table}.status IN ('done','failed') AND {table}.queued_at<datetime('now','-1 day')""",group)
                        db.commit()
                    result["backfill_requested"]=[dict(symbol=sym,kind=kind) for sym,kind in needed]
                except Exception as exc:
                    result["backfill_errors"]=[str(exc)[:120]]
        if save:
            with closing(_db()) as db:
                _schema(db)
                db.execute("INSERT OR REPLACE INTO cisd_runs VALUES(?,?,?)",(scope,stamp,_json(result)))
                for r in rows:
                    setup_id=_hash([scope,r["symbol"],r["direction"],r["impulse_tf"],r["impulse_start"],r["impulse_end"],r["entry_tf"]])
                    db.execute("""INSERT INTO cisd_setups VALUES(?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
                        last_seen=excluded.last_seen,stage=excluded.stage,payload=excluded.payload""",
                        (setup_id,scope,stamp,stamp,r["stage"],_json(r)))
                for r in rows+graded:
                    if r.get("event_id"):
                        db.execute("""INSERT INTO cisd_events(id,scope,captured,payload) VALUES(?,?,?,?)
                            ON CONFLICT(id) DO UPDATE SET payload=excluded.payload WHERE json_extract(cisd_events.payload,'$.outcome') IS NULL""",(r["event_id"],scope,stamp,_json(r)))
                db.commit()
        return result
    finally:LOCK.release()

def publish(result,source_id):
    """One digest per source/run. Separate delivery key per source."""
    from ..services.telegram_alerts import telegram_configured,send_telegram_message
    pending=[]
    with closing(_db()) as db:
        _schema(db)
        db.execute("CREATE TABLE IF NOT EXISTS cisd_deliveries (source_id TEXT,event_id TEXT, sent TEXT, PRIMARY KEY(source_id,event_id))")
        for r in result["rows"]:
            if r["stage"]!="Confirmed":continue
            if db.execute("SELECT 1 FROM cisd_deliveries WHERE source_id=? AND event_id=?",(str(source_id),r["event_id"])).fetchone():continue
            pending.append(r)
        db.commit()
    if not pending:return dict(ok=True,sent=0,candidates=0,alerts=[],missing=len(result["missing"]))
    if not telegram_configured():return dict(ok=False,error="Telegram not configured",sent=0,candidates=len(pending))
    groups={}
    for r in pending:
        groups.setdefault(r["symbol"],[]).append(r)
    lines=[]
    for sym,rs in groups.items():
        detail="; ".join(f'{r["direction"]} {r["impulse_tf"]}/{r["entry_tf"]} @ {r["entry"]:.2f} stop {r["stop"]:.2f} target {r["target"]:.2f} {r["rr"]:.1f}R' for r in rs)
        lines.append((sym+": "+detail,rs))
    chunks=[];batch=[];size=80
    for line,rs in lines:
        if batch and size+len(line)+1>3500:chunks.append(batch);batch=[];size=80
        batch.append((line,rs));size+=len(line)+1
    if batch:chunks.append(batch)
    sent=0;alerts=[]
    for batch in chunks:
        msg="OptionsDSS | Impulse CISD — price action\n"+"\n".join(x[0] for x in batch)
        ok=bool(send_telegram_message(msg).get("ok"))
        if ok:
            with closing(_db()) as db:
                db.executemany("INSERT OR IGNORE INTO cisd_deliveries VALUES(?,?,?)",[(str(source_id),r["event_id"],result["captured"]) for _,rs in batch for r in rs]);db.commit()
            sent+=1
        alerts.append(dict(message=msg,telegram_ok=ok))
    ok=all(a["telegram_ok"] for a in alerts)
    return dict(ok=ok,sent=sent,candidates=len(pending),alerts=alerts,missing=len(result["missing"]),error=None if ok else "One or more Telegram digests failed")

@bp.route("/")
def page():return render_template("impulse_cisd.html")

@bp.route("/api/watchlists")
def watchlists():
    with closing(connection()) as db:
        return jsonify([dict(id=r[0],name=r[1],count=r[2]) for r in db.execute("""SELECT w.id,w.name,COUNT(DISTINCT s.symbol) FROM watchlists w LEFT JOIN watchlist_symbols s ON s.watchlist_id=w.id GROUP BY w.id,w.name ORDER BY w.name""")])

@bp.route("/api/scan",methods=["POST"])
def scan():
    try:return jsonify(run(request.get_json(silent=True) or {}))
    except (ValueError,KeyError,TypeError) as exc:return jsonify(error=str(exc)),400
    except RuntimeError as exc:return jsonify(error=str(exc)),409

@bp.route("/api/latest")
def latest():
    with closing(_db()) as db:
        _schema(db)
        row=db.execute("SELECT payload FROM cisd_runs ORDER BY captured DESC LIMIT 1").fetchone()
        return jsonify(json.loads(row[0]) if row else {"rows":[]})

@bp.route("/api/history")
def events():
    with closing(_db()) as db:
        _schema(db)
        return jsonify(rows=[json.loads(r[0]) for r in db.execute("SELECT payload FROM cisd_events ORDER BY captured DESC LIMIT 200")])
