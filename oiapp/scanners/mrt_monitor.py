"""Read-only status routes never fetch market data or start monitoring."""
from flask import Blueprint, jsonify, render_template, request
from ..services import mrt_monitor as monitor

bp = Blueprint("mrt_live", __name__, url_prefix="/mrt-live")


@bp.get("/")
def page():
    return render_template("mrt_live.html")


@bp.get("/api/status")
def status():
    return jsonify(monitor.view())


@bp.post("/api/settings")
def save():
    if not request.is_json:
        return jsonify(error="JSON required"), 415
    try:
        cfg = monitor.save(request.get_json())
        return jsonify(config=cfg, ok=True)
    except (TypeError, ValueError, OverflowError) as exc:
        return jsonify(error=str(exc)), 400


@bp.get("/api/watchlists")
def watchlists():
    return jsonify(lists=monitor.watchlists())


@bp.get("/api/watchlists/<int:ident>")
def watchlist(ident):
    try:
        return jsonify(symbols=monitor.import_watchlist(ident))
    except (TypeError, ValueError) as exc:
        return jsonify(error=str(exc)), 400


@bp.get("/api/calendars")
def calendars():
    import pandas_market_calendars as mcal
    return jsonify(calendars=mcal.get_calendar_names(), roots=monitor.data.ROOTS)
