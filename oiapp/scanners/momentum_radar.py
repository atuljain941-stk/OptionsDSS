import json
from datetime import datetime
from flask import Blueprint, jsonify, render_template, request
from ..services import momentum_radar as radar

radar_bp = Blueprint("momentum_radar", __name__, url_prefix="/momentum-radar")


@radar_bp.get("/")
def page():
    with radar.db() as c:
        queries = c.execute("SELECT id,name FROM scanner_definitions ORDER BY name").fetchall()
        lists = c.execute("SELECT id,name FROM watchlists ORDER BY name").fetchall()
        cfg = radar.settings(c)
    return render_template("momentum_radar.html", queries=queries, lists=lists, cfg=cfg, fields=radar.liquidity.FIELDS,
                           today=str(datetime.now(radar.ET).date()))


@radar_bp.post("/settings")
def save():
    try:
        body = request.get_json()
        if not isinstance(body,dict):
            raise ValueError("Expected Radar settings")
        radar.configure(body)
    except (KeyError,TypeError,ValueError,OverflowError) as exc:
        return jsonify(error=str(exc)),400
    return jsonify(ok=True)


@radar_bp.post("/run")
def run_now():
    if not request.is_json:
        return jsonify(error="JSON required"),415
    try:
        radar.start_manual()
    except ValueError as exc:
        return jsonify(error=str(exc)),400
    except RuntimeError as exc:
        return jsonify(error=str(exc)),409
    return jsonify(ok=True),202


@radar_bp.get("/session")
def session():
    now = datetime.now(radar.ET)
    compact = request.args.get("view")=="command"
    day = str(now.date()) if compact else request.args.get("day") or str(now.date())
    with radar.db() as c:
        manual = radar.manual_status(c)
        row = c.execute("SELECT body FROM radar_days WHERE day=?",(day,)).fetchone()
        stamps = [r[0] for r in c.execute("SELECT stamp FROM radar_frames WHERE day=? ORDER BY stamp",(day,))]
        requested = None if compact else request.args.get("stamp")
        stamp = requested or (stamps[-1] if stamps else "")
        frame = c.execute("SELECT body FROM radar_frames WHERE day=? AND stamp=?",(day,stamp)).fetchone()
        history = [] if compact else [dict(time=t,trade=json.loads(body),status=status or "Recorded only")
                   for t,body,status in c.execute("""SELECT a.stamp,a.body,o.status FROM radar_alerts a
                   LEFT JOIN alert_outbox o ON a.outbox=o.id WHERE a.day=? AND a.stamp<=? ORDER BY a.stamp DESC""",
                   (day,stamp))]
    result = json.loads(row[0]) if row else {}
    preview = manual.pop("preview",None)
    showing_preview = bool(preview and not requested and day==str(now.date()) and manual["day"]>day)
    if showing_preview:
        result,frame,stamp,history = preview,None,"",[]
    elif not requested and stamp and stamp<result.get("discovered_at",""):
        frame,stamp = None,""
    states = json.loads(frame[0]) if frame else {}
    close = datetime.fromisoformat(result["market_close"]) if result.get("market_close") else now.replace(hour=16,minute=0,second=0,microsecond=0)
    fresh = bool(frame and day==str(now.date()) and now<close and 0<=(now-datetime.fromisoformat(stamp)).total_seconds()<120)
    if compact:
        return jsonify(rows=radar.recommendations(result.get("items",[]),states,fresh),
                       preview=manual["day"] if showing_preview else None,stamp=stamp,fresh=fresh)
    result.pop("candidates",None)
    for item in result.get("items",[]):
        item.get("liquidity",{}).pop("qualified",None)
    return jsonify(day=result, history=history, stamps=stamps, stamp=stamp,
                   today=str(now.date()),
                   manual=manual,preview=manual["day"] if showing_preview else None,
                   states=states,running=radar.job_registry.is_enabled(radar.KEY),fresh=fresh)


@radar_bp.route("/etfs",methods=["GET","POST"])
def etf_panel():
    from ..services import etf_execution as etfs
    if request.method=="POST":
        try:
            etfs.configure(request.get_json())
        except ValueError as exc:
            return jsonify(error=str(exc)),400
    return jsonify(etfs.view(datetime.now(radar.ET)))


@radar_bp.post("/etfs/replay")
def replay_etf():
    from ..services.etf_pullback import replay
    body=request.get_json(silent=True)
    try:
        day=datetime.strptime(body["day"],"%Y-%m-%d").date().isoformat()
        return jsonify(replay(body["symbol"],day,datetime.now(radar.ET)))
    except (ValueError,TypeError) as exc:
        return jsonify(error=str(exc)[:140]),400
    except Exception:
        return jsonify(error="Historical data unavailable. Check the selected session and stored daily history."),503


@radar_bp.route("/reversals",methods=["GET","POST"])
def reversals():
    from ..services import reversal_monitor as monitor
    now=datetime.now(radar.ET)
    if request.method=="GET":
        return jsonify(monitor.status(now))
    try:
        body=request.get_json(silent=True) or {}
        action=body.get("action")
        if action=="save":
            monitor.save(body)
            return jsonify(monitor.status(now))
        with monitor.guard(replay=action=="replay"):
            if action=="preview":
                return jsonify(monitor.run(now,manual=True))
            if action=="replay":
                return jsonify(monitor.replay(body.get("day",""),now))
        raise ValueError("Unknown action")
    except (ValueError,TypeError,OverflowError) as exc:
        return jsonify(error=str(exc)[:160]),400
    except Exception:
        return jsonify(error="Reversal data unavailable. Check stored prices and market data access."),503
