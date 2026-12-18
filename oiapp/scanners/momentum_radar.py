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


@radar_bp.get("/session")
def session():
    now = datetime.now(radar.ET)
    day = request.args.get("day") or str(now.date())
    with radar.db() as c:
        row = c.execute("SELECT body FROM radar_days WHERE day=?",(day,)).fetchone()
        stamps = [r[0] for r in c.execute("SELECT stamp FROM radar_frames WHERE day=? ORDER BY stamp",(day,))]
        stamp = request.args.get("stamp") or (stamps[-1] if stamps else "")
        frame = c.execute("SELECT body FROM radar_frames WHERE day=? AND stamp=?",(day,stamp)).fetchone()
        history = [dict(time=t,trade=json.loads(body),status=status or "Recorded only")
                   for t,body,status in c.execute("""SELECT a.stamp,a.body,o.status FROM radar_alerts a
                   LEFT JOIN alert_outbox o ON a.outbox=o.id WHERE a.day=? AND a.stamp<=? ORDER BY a.stamp DESC""",
                   (day,stamp))]
    result = json.loads(row[0]) if row else {}
    result.pop("candidates",None)
    for item in result.get("items",[]):
        item.get("liquidity",{}).pop("qualified",None)
    return jsonify(day=result, history=history, stamps=stamps, stamp=stamp,
                   today=str(now.date()),
                   states=json.loads(frame[0]) if frame else {}, running=radar.job_registry.is_enabled(radar.KEY),
                   fresh=bool(frame and (now-datetime.fromisoformat(stamp)).total_seconds()<120))
