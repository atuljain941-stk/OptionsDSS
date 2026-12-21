"""Interactive gamma-exposure analysis from saved and live option-chain inputs."""
from collections import defaultdict
from datetime import date, timedelta
import math
import sqlite3

from flask import Blueprint, jsonify, render_template, request

from ..config import DB_PATH
from ..services.market_clock import market_today, market_now, parse_market_stamp, sqlite_epoch
from ..services.option_observations import latest_rows
from ..services.gex_engine import compute as compute_gex
from ._spot_cache import _fetch as fetch_live_spot
from ..services.option_models import gex_gamma as _bs_gamma, equity_days_remaining

gex_analysis_bp = Blueprint("gex_analysis", __name__, url_prefix="/gex-analysis")


def _num(value):
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def _latest_stamp(symbol):
    with sqlite3.connect(DB_PATH, timeout=10) as con:
        row = con.execute(f"SELECT fetch_ts FROM options WHERE symbol=? ORDER BY {sqlite_epoch()} DESC,rowid DESC LIMIT 1", (symbol.upper(),)).fetchone()
    return row[0] if row else None


def _stamp_on_or_before(symbol, selected_day):
    """Resolve a calendar date to the latest saved option snapshot on/before it."""
    try:
        selected_day = date.fromisoformat(str(selected_day)[:10]).isoformat()
    except (TypeError, ValueError):
        return None
    with sqlite3.connect(DB_PATH, timeout=10) as con:
        row = con.execute(
            f"SELECT fetch_ts FROM options WHERE symbol=? AND date <= ? ORDER BY {sqlite_epoch()} DESC,rowid DESC LIMIT 1",
            (symbol.upper(), selected_day),
        ).fetchone()
    return row[0] if row else None


def _prior_business_day():
    day = market_today() - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day.isoformat()


def _spot_from_rows(rows):
    spots = [_num(row["underlying"]) for row in rows if _num(row["underlying"]) and _num(row["underlying"]) > 0]
    return spots[-1] if spots else None


def _stored_spot(symbol):
    candidates = (
        "SELECT close FROM intraday_price_cache WHERE symbol=? AND close>0 ORDER BY ts DESC LIMIT 1",
        "SELECT close FROM intraday_2m_price_cache WHERE symbol=? AND close>0 ORDER BY ts_et DESC LIMIT 1",
        "SELECT close FROM price_cache WHERE symbol=? AND close>0 ORDER BY date DESC LIMIT 1",
    )
    with sqlite3.connect(DB_PATH, timeout=10) as con:
        for sql in candidates:
            try:
                row = con.execute(sql, (symbol,)).fetchone()
                value = _num(row[0]) if row else None
                if value and value > 0:
                    return value
            except sqlite3.OperationalError:
                continue
    return None


def _dte(expiration):
    try:
        return (date.fromisoformat(str(expiration)[:10]) - market_today()).days
    except (TypeError, ValueError):
        return None


def _saved_rows(symbol, stamp, expiration):
    if not stamp:
        return []
    with sqlite3.connect(DB_PATH, timeout=10) as con:
        return latest_rows(con, symbol, expiration, parse_market_stamp(stamp).date())


def _oi_by_stamp(symbol, snapshot_stamp, expiration):
    if not snapshot_stamp:
        return {}
    result = defaultdict(int)
    for row in _saved_rows(symbol, snapshot_stamp, expiration):
        if expiration == 'all' and row.get('expiration','') < market_today().isoformat():
            continue
        key = (str(row.get('type') or '').lower()[:1], _num(row.get('strike')))
        if key[1] is not None:
            result[key] += int(_num(row.get('oi')) or 0)
    return dict(result)


def _live_option_fields(symbol, expiration):
    """Best-effort live IV/volume. OI remains from the saved snapshot."""
    if expiration == "all":
        return {}, "Choose one expiration for intraday live option inputs."
    try:
        import yfinance as yf
        chain = yf.Ticker(symbol).option_chain(str(expiration)[:10])
        fields = {}
        for kind, frame in (("call", chain.calls), ("put", chain.puts)):
            for _, row in frame.iterrows():
                strike = _num(row.get("strike"))
                if strike is None:
                    continue
                fields[(kind[:1], strike)] = {
                    "iv": _num(row.get("impliedVolatility")),
                    "volume": _num(row.get("volume")),
                }
        return fields, None if fields else "Live chain returned no usable strike rows."
    except Exception as exc:
        return {}, "Live option chain unavailable: " + str(exc)[:120]


@gex_analysis_bp.route("/")
def page():
    return render_template("gex_analysis.html")


@gex_analysis_bp.route("/api/symbols")
def symbols_api():
    with sqlite3.connect(DB_PATH, timeout=10) as con:
        rows = con.execute(
            "SELECT DISTINCT symbol FROM options WHERE symbol IS NOT NULL AND trim(symbol) != '' ORDER BY symbol"
        ).fetchall()
    return jsonify({"symbols": [row[0] for row in rows]})


@gex_analysis_bp.route("/api/expirations")
def expirations_api():
    symbol = (request.args.get("symbol") or "").upper().strip()
    if not symbol:
        return jsonify({"error": "symbol is required"}), 400
    stamp = _latest_stamp(symbol)
    if not stamp:
        return jsonify({"symbol": symbol, "fetch_ts": None, "expirations": []})
    rows = sorted({r['expiration'] for r in _saved_rows(symbol,stamp,'all') if r.get('expiration') and r['expiration'] >= market_today().isoformat()})
    return jsonify({
        "symbol": symbol,
        "fetch_ts": stamp,
        "expirations": [{"value": row, "dte": _dte(row)} for row in rows],
    })


@gex_analysis_bp.route("/api/data")
def data_api():
    symbol = (request.args.get("symbol") or "").upper().strip()
    expiration = (request.args.get("expiration") or "all").strip()
    mode = (request.args.get("mode") or "saved").lower()
    oi_from_date = (request.args.get("oi_from") or _prior_business_day()).strip()
    oi_to_date = (request.args.get("oi_to") or market_today().isoformat()).strip()
    # This is deliberately a *per-side* count. Both saved and intraday
    # views return every available listed strike in the contiguous ATM window:
    # N strikes at/below spot plus N strikes above it.
    strikes_per_side = max(1, min(60, int(request.args.get("strikes") or 10)))
    if not symbol:
        return jsonify({"error": "symbol is required"}), 400
    if mode not in {"saved", "intraday"}:
        return jsonify({"error": "mode must be saved or intraday"}), 400

    stamp = _latest_stamp(symbol)
    if not stamp:
        return jsonify({"error": f"No saved option chain for {symbol}"}), 404
    rows = _saved_rows(symbol, stamp, expiration)
    spot = fetch_live_spot(symbol)
    spot_source = "live" if spot else None
    if spot is None:
        spot = _spot_from_rows(rows) or _stored_spot(symbol)
        spot_source = "saved fallback" if spot else None
    if not rows or spot is None:
        return jsonify({"error": "Live spot lookup failed and no stored price is available"}), 422

    # OI is a saved baseline for GEX. OI change is a date-to-date comparison
    # of saved snapshots, never an intraday live input.
    oi_from_stamp = _stamp_on_or_before(symbol, oi_from_date) if mode == "saved" else None
    oi_to_stamp = _stamp_on_or_before(symbol, oi_to_date) if mode == "saved" else None
    oi_from = _oi_by_stamp(symbol, oi_from_stamp, expiration)
    oi_to = _oi_by_stamp(symbol, oi_to_stamp, expiration)
    live_fields, live_note = ({}, None)
    market_source = "saved snapshot"
    canonical = None
    if mode == 'intraday' and expiration != 'all':
        from .spy_strategies import _canonical_gex_input
        canonical = _canonical_gex_input(symbol,expiration,spot)
        rows = canonical.get('rows') or rows
        spot = canonical.get('spot') or spot
        live_note = canonical.get('live_error')
        market_source = canonical.get('source') or 'saved fallback'
    elif mode == 'intraday':
        live_fields, live_note = _live_option_fields(symbol, expiration)
        market_source = 'live IV and volume' if live_fields else 'saved fallback'

    by_strike = defaultdict(lambda: {
        "call_gex": 0.0, "put_gex": 0.0,
        "call_oi": 0, "put_oi": 0,
        "call_oi_change": 0, "put_oi_change": 0,
        "call_volume": 0, "put_volume": 0,
    })
    valuation_at = parse_market_stamp(canonical["signature"]["valuation_at"]) if canonical else market_now()
    valued_rows = []
    for saved in rows:
        row = dict(saved)
        side = str(row.get('type') or '').lower()[:1]
        strike = _num(row.get('strike'))
        if side not in {'c','p'} or strike is None or not row.get('expiration') or row['expiration'] < market_today().isoformat():
            continue
        live = live_fields.get((side,strike), {}) if mode == 'intraday' else {}
        if live.get('iv') is not None:
            row['iv'] = live['iv']
        row['volume'] = live.get('volume',row.get('volume'))
        valued_rows.append(row)
        bucket = by_strike[strike]
        prefix = 'call' if side=='c' else 'put'
        bucket[prefix+'_oi'] += int(_num(row.get('oi')) or 0)
        bucket[prefix+'_volume'] += int(_num(row.get('volume')) or 0)
    gex = compute_gex(valued_rows,spot,asof=valuation_at)
    for row in gex['gamma_by_strike']:
        by_strike[row['strike']]['call_gex'] = row['call']
        by_strike[row['strike']]['put_gex'] = row['put']
    # Aggregate the two date snapshots once per strike, not once per expiry.
    for strike,bucket in by_strike.items():
        for side,prefix in (('c','call'),('p','put')):
            bucket[prefix+'_oi_change'] = oi_to.get((side,strike),0)-oi_from.get((side,strike),0) if (side,strike) in oi_from and (side,strike) in oi_to else None

    ordered = sorted(by_strike)
    if not ordered:
        return jsonify({"error": "No call/put gamma rows available"}), 422
    # Use the actual sorted listed strikes, rather than an arithmetic
    # price range, so no available strike inside the requested ATM window is
    # skipped. This same series powers GEX, OI, OI-change, and volume charts.
    below = [strike for strike in ordered if strike <= spot]
    above = [strike for strike in ordered if strike > spot]
    selected = below[-strikes_per_side:] + above[:strikes_per_side]
    window = {
        "kind": "spot_relative",
        "per_side_requested": strikes_per_side,
        "below_available": len(below[-strikes_per_side:]),
        "above_available": len(above[:strikes_per_side]),
        "total_selected": len(selected),
    }

    series = []
    for strike in selected:
        value = by_strike[strike]
        call_gex, put_gex = value["call_gex"], value["put_gex"]
        series.append({
            "strike": strike,
            "net_gamma": call_gex - put_gex,
            "abs_gamma": call_gex + put_gex,
            "call_gamma": call_gex,
            "put_gamma": put_gex,
            "put_gamma_signed": -put_gex,
            "call_oi": value["call_oi"],
            "put_oi": value["put_oi"],
            "call_oi_change": value["call_oi_change"],
            "put_oi_change": value["put_oi_change"],
            "call_volume": value["call_volume"],
            "put_volume": value["put_volume"],
        })

    total_call = sum(v["call_gex"] for v in by_strike.values())
    total_put = sum(v["put_gex"] for v in by_strike.values())
    gross, net = total_call + total_put, total_call - total_put
    pin = gex.get("pin_strike")
    call_wall = max(by_strike, key=lambda k: by_strike[k]["call_gex"]) if total_call else None
    put_wall = max(by_strike, key=lambda k: by_strike[k]["put_gex"]) if total_put else None
    return jsonify({
        "symbol": symbol,
        "expiration": expiration,
        "fetch_ts": stamp,
        "oi_change": {
            "from_date": oi_from_date if mode == "saved" else None,
            "to_date": oi_to_date if mode == "saved" else None,
            "from_fetch_ts": oi_from_stamp,
            "to_fetch_ts": oi_to_stamp,
        },
        "mode": mode,
        "gamma_method": "Current spot/time model from contract IV; saved mode retains saved IV",
        "market_source": market_source,
        "valuation_at": valuation_at.isoformat(),
        "engine_version": gex["engine_version"], "input_hash": gex["input_hash"],
        "model_quality": gex["model_quality"], "model_assumption": gex["assumption"],
        "snapshot_sources": sorted({str(r.get("data_source") or "legacy") for r in valued_rows}),
        "snapshot_dates": sorted({str(r.get("date")) for r in valued_rows}),
        "expiry_snapshots": {r["expiration"]: r.get("fetch_ts") for r in valued_rows},
        "live_note": live_note,
        "spot": spot,
        "spot_source": spot_source,
        "dte": _dte(expiration) if expiration != "all" else None,
        "strike_window": window,
        "series": series,
        "summary": {
            "net_gex": net,
            "abs_gex": gross,
            "call_gex": total_call,
            "put_gex": total_put,
            "gex_ratio": gex["gex_ratio"],
            "call_put_gex_ratio": (total_call / total_put) if total_put else None,
            "gamma_flip": gex["gamma_flip"],
            "sentiment": (total_call / gross * 100) if gross else None,
            "regime": "Unqualified model inputs" if gex["model_quality"] != "OK" else "Positive gamma / mean-reversion tendency" if net > 0 else "Negative gamma / trend-amplification tendency" if net < 0 else "Balanced model gamma",
            "max_gamma_strike": pin,
            "wall_method": "Largest call/put model gamma exposure; scored OI support/resistance is a separate measure",
            "call_wall": call_wall,
            "put_wall": put_wall,
        },
    })


@gex_analysis_bp.route("/api/delta-flow", methods=["GET", "POST"])
def delta_flow_api():
    from ..services import delta_flow_live as flow
    symbol = (request.args.get("symbol") or "SPY").upper()
    if symbol not in flow.SYMBOLS:
        return jsonify({"error": "Unsupported 0DTE symbol"}), 400
    try:
        mode = request.args.get("flow_mode", "today")
        window = int(request.args.get("window", 900))
        if mode not in ("today","next") or window not in (570,840,870,900,930):
            raise ValueError("Invalid flow mode or window")
        selection = request.args.get("forward_expiry", "next")
        if mode == "next":
            from ..services.next_session_flow import resolve_expiry
            from ..services.delta_flow import ET
            from datetime import datetime
            resolve_expiry(datetime.now(ET).date(), selection)
        interval = int(request.args.get("interval", 2))
        width = int(request.args.get("width", 10))
        if interval not in (1, 2, 5, 15, 30) or not 1 <= width <= 20:
            raise ValueError("Invalid interval or strike coverage")
        if request.method == "POST":
            action = (request.get_json(silent=True) or {}).get("action")
            if action == "start":
                if not flow.start(symbol, width, mode, window, selection):
                    return jsonify({"error": "A collector is already active; stop it first"}), 409
            elif action == "start_all":
                for target in ("SPY", "QQQ", "IWM"):
                    flow.start(target, width, mode, window, selection)
            elif action == "stop_all":
                for target in ("SPY", "QQQ", "IWM"):
                    flow.stop(target, mode, selection)
            elif action == "stop":
                flow.stop(symbol, mode, selection)
            else:
                raise ValueError("Unknown action")
        result = flow.snapshot(symbol, interval, mode, selection)
        if mode == "next" and result.get("strikes") and request.args.get("include_oi") == "1":
            from ..services.next_session_flow import enrich_oi
            result["oi_evidence"] = enrich_oi(DB_PATH, symbol, result["expiry"], result["day"], result["strikes"])
        if mode=="next":
            from ..services.forward_positioning_schedule import infer
            result["forward_direction"]=infer(result)
        return jsonify(result)
    except ValueError as exc:
        return jsonify({"error": str(exc)}), 400


@gex_analysis_bp.route("/api/delta-opportunity-history")
def delta_opportunity_history():
    from ..services.delta_opportunity import history
    return jsonify(history(DB_PATH, 200))


@gex_analysis_bp.route("/api/forward-positioning-history")
def forward_positioning_history():
    from ..services.forward_positioning_schedule import history
    return jsonify({"rows":history()})

