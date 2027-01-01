# oiapp/scanners/gex_pine_export.py
"""GEX Pine Export -- auto-feeds TradingView indicator."""

from flask import Blueprint, jsonify, request, Response, current_app
import math, os, sqlite3
from datetime import date, datetime, timedelta
from ..services.market_clock import market_today, session_bounds
from ..services.option_models import equity_days_remaining
from ..services.gex_engine import iv_percent

gex_pine_bp = Blueprint("gex_pine", __name__, url_prefix="/gex")

_HERE = os.path.dirname(os.path.abspath(__file__))


@gex_pine_bp.route('/pine')
def gex_pine_export():
    """Legacy 22-field CSV, now sourced from the same canonical overview.
    Missing price levels use -1 in CSV only; no artificial gamma flip.
    """
    symbol=(request.args.get('symbol') or 'SPY').upper()
    expiry=request.args.get('expiry') or None
    try:
        row=_market_overview_row(symbol,expiry)
        spot=row['spot'];iv=row['iv_atm']
        sigma=spot*(iv/100)/math.sqrt(365) if iv else None
        strength=row.get('wall_strength') or {}
        call_details=strength.get('top_call_walls') or []
        put_details=strength.get('top_put_walls') or []
        cw=[v['strike'] for v in call_details[:3]];pw=[v['strike'] for v in put_details[:3]]
        cw+=([-1]*(3-len(cw)));pw+=([-1]*(3-len(pw)))
        breakout=round(spot+.4*sigma,2) if sigma else None
        breakdown=round(spot-.5*sigma,2) if sigma else None
        values=[spot,row.get('gamma_flip'),row.get('pin'),row.get('max_pain'),
                spot+sigma if sigma else None,spot-sigma if sigma else None,*cw,*pw,
                row.get('net_gex'),row.get('gross_gex'),row.get('gex_ratio'),row.get('pcr'),iv,row.get('dte'),
                row.get('score'),row.get('confidence'),breakout,breakdown]
        csv=','.join(str(round(float(v),4) if v is not None else -1) for v in values)
        if request.args.get('fmt')=='json':
            return jsonify({**row,'total_gex':row.get('net_gex'),'pin_strike':row.get('pin'),
                'call_walls':cw,'put_walls':pw,'call_wall_details':call_details[:3],'put_wall_details':put_details[:3],
                'wall_method':strength.get('method'),'significant_walls':strength,
                'sigma_high':spot+sigma if sigma else None,'sigma_low':spot-sigma if sigma else None,
                'breakout':breakout,'breakdown':breakdown,'csv':csv})
        return Response(csv,mimetype='text/plain',headers={'Access-Control-Allow-Origin':'*','Cache-Control':'no-cache'})
    except (ValueError,RuntimeError,sqlite3.Error) as exc:
        return jsonify(error=str(exc)),422


def _render_gex_live_dashboard(sym: str, req_path: str, api_base: str):
    """Render the live dashboard without starting a background worker."""

    html_path = os.path.join(_HERE, "gex_live.html")
    with open(html_path) as f:
        tpl = f.read()

    sym_links = " ".join(
        '<a href="' + req_path + '?symbol=' + s + '" style="color:#6366f1">' + s + '</a>'
        for s in ["SPY", "QQQ", "NVDA", "AAPL", "TSLA", "AMZN", "META"]
    )

    html = (tpl
        .replace("{{SYM}}", sym)
        .replace("{{API_BASE}}", api_base)
        .replace("{{REQ_PATH}}", req_path)
        .replace("{{SYM_LINKS}}", sym_links)
    )
    return Response(html, mimetype="text/html")


@gex_pine_bp.route("/live")
def gex_live_dashboard():
    """Live GEX dashboard, backed by a request-time calculation."""
    sym = (request.args.get("symbol") or "SPY").upper()
    return _render_gex_live_dashboard(sym, request.path, "/gex")



# ── GEX Market Overview (on-demand only) ─────────────────────────────────
# Page refresh is read-only. The separately controlled research recorder is
# installed by app_factory and does not depend on page refresh or flow start.

_MARKET_OVERVIEW_SYMBOLS = ("SPY", "QQQ", "IWM")


def _number(value, default=None):
    try:
        number = float(value)
        return number if math.isfinite(number) else default
    except (TypeError, ValueError):
        return default


def _saved_volume_snapshot(symbol, expiry):
    """Last persisted call/put volume for the expiry; read-only."""
    try:
        from ..config import DB_PATH
        con = sqlite3.connect(DB_PATH)
        row = con.execute("SELECT MAX(date) FROM options_daily_latest WHERE symbol=? AND expiration=?", (symbol, expiry)).fetchone()
        saved_date = row[0] if row else None
        if not saved_date:
            con.close()
            return {"date": None, "call_volume": 0, "put_volume": 0}
        totals = con.execute(
            """SELECT SUM(CASE WHEN lower(type)='call' THEN COALESCE(volume, 0) ELSE 0 END),
                      SUM(CASE WHEN lower(type)='put' THEN COALESCE(volume, 0) ELSE 0 END)
                 FROM options_daily_latest WHERE symbol=? AND expiration=? AND date=?""",
            (symbol, expiry, saved_date),
        ).fetchone()
        con.close()
        return {"date": str(saved_date), "call_volume": int((totals or [0, 0])[0] or 0), "put_volume": int((totals or [0, 0])[1] or 0)}
    except Exception:
        return {"date": None, "call_volume": 0, "put_volume": 0}


def _live_volume_snapshot(symbol, expiry):
    """Current option volume for a single selected expiry; never persisted."""
    try:
        import yfinance as yf
        chain = yf.Ticker(symbol).option_chain(expiry)
        calls = int(chain.calls["volume"].fillna(0).sum()) if "volume" in chain.calls else 0
        puts = int(chain.puts["volume"].fillna(0).sum()) if "volume" in chain.puts else 0
        return {"available": True, "call_volume": calls, "put_volume": puts}
    except Exception as exc:
        return {"available": False, "call_volume": 0, "put_volume": 0, "error": str(exc)[:120]}


def _overview_location(spot, gamma_flip, put_wall, call_wall):
    if spot is None:
        return "Spot unavailable"
    if put_wall and call_wall and put_wall <= spot <= call_wall:
        return "Inside put/call-wall range"
    if call_wall and spot > call_wall:
        return "Above call wall"
    if put_wall and spot < put_wall:
        return "Below put wall"
    if gamma_flip:
        return "Above gamma flip" if spot >= gamma_flip else "Below gamma flip"
    return "Location unavailable"


def _overview_trade_read(regime, spot, put_wall, call_wall, live_pcv):
    """Conservative context only; no order is placed by this page."""
    regime_text = (regime or "").lower()
    positive = "positive" in regime_text or "long" in regime_text
    negative = "negative" in regime_text or "short" in regime_text
    inside_walls = bool(put_wall and call_wall and put_wall <= spot <= call_wall)
    if negative:
        return "Wait — negative gamma can expand moves; do not sell premium solely from this view."
    if positive and inside_walls and live_pcv is not None and 0.75 <= live_pcv <= 1.25:
        return "Range setup — consider a defined-risk iron condor only if price action confirms both walls."
    if positive and put_wall and spot and spot <= put_wall * 1.01 and (live_pcv or 0) < 1.0:
        return "Support test — consider a defined-risk bull put spread only after support holds."
    if positive and call_wall and spot and spot >= call_wall * 0.99 and (live_pcv or 0) > 1.0:
        return "Resistance test — consider a defined-risk bear call spread only after resistance holds."
    return "No clear premium-selling setup — wait for price, regime, and volume flow to align."


def _live_chain_rows(symbol, expiry):
    """Compatibility wrapper for the canonical GEX chain normalizer."""
    from .spy_strategies import _live_chain_rows as _shared_live_chain_rows
    from ..services.gex_strike_window import bounded
    with bounded(symbol):
        return _shared_live_chain_rows(symbol, expiry)


def _live_expiries(symbol):
    try:
        import yfinance as yf
        return sorted(str(value)[:10] for value in (yf.Ticker(symbol).options or []) if str(value)[:10])
    except Exception:
        return []


def _first_expiry_on_or_after(expiries, target):
    target = target.isoformat()
    return next((expiry for expiry in sorted(set(expiries or [])) if expiry >= target), None)


def _volume_flow_summary(symbol, expiry, spot, now_et):
    rows, error = _live_chain_rows(symbol, expiry)
    if error:
        return {"available": False, "expiry": expiry, "error": error}
    by_strike = {}
    for row in rows:
        strike = row["strike"]
        bucket = by_strike.setdefault(strike, {"strike": strike, "call_volume": 0, "put_volume": 0, "call_oi": 0, "put_oi": 0})
        side = row["type"]
        bucket[side + "_volume"] += int(row.get("volume") or 0)
        bucket[side + "_oi"] += int(row.get("oi") or 0)
    nearby = [value for value in by_strike.values() if abs(value["strike"] - spot) / max(spot, 1) <= 0.04]
    nearby = nearby or list(by_strike.values())
    calls = sorted(nearby, key=lambda item: item["call_volume"], reverse=True)[:3]
    puts = sorted(nearby, key=lambda item: item["put_volume"], reverse=True)[:3]
    call_total = sum(item["call_volume"] for item in nearby)
    put_total = sum(item["put_volume"] for item in nearby)
    call_lead = calls[0] if calls else None
    put_lead = puts[0] if puts else None
    ready = (now_et.hour, now_et.minute) >= (14, 30)
    if not ready:
        commentary = "Available after 2:30 PM ET; it will use today’s volume in tomorrow-expiry contracts."
    elif not call_lead and not put_lead:
        commentary = "Tomorrow-expiry chain has no usable volume yet."
    else:
        call_text = ("calls at $" + format(call_lead["strike"], ".2f") + " (" + format(call_lead["call_volume"], ",") + ")") if call_lead else "no concentrated calls"
        put_text = ("puts at $" + format(put_lead["strike"], ".2f") + " (" + format(put_lead["put_volume"], ",") + ")") if put_lead else "no concentrated puts"
        if call_total > put_total * 1.35:
            stance = "Call-led flow; watch the leading call strike as tomorrow’s upside magnet/resistance."
        elif put_total > call_total * 1.35:
            stance = "Put-led flow; watch the leading put strike as tomorrow’s downside magnet/support."
        else:
            stance = "Two-sided flow; treat the leading put/call strikes as a possible range until price breaks one."
        commentary = "Today’s tomorrow-expiry flow: " + call_text + "; " + put_text + ". " + stance + " This is volume flow, not confirmed OI buildup."
    return {
        "available": True, "ready": ready, "expiry": expiry,
        "call_volume": call_total, "put_volume": put_total,
        "put_call_volume_ratio": round(put_total / max(call_total, 1), 3),
        "top_calls": calls, "top_puts": puts, "commentary": commentary,
    }


def _norm_cdf(value):
    return 0.5 * (1.0 + math.erf(value / math.sqrt(2.0)))


def _bs_option_value(spot, strike, years, iv_pct, side):
    """Simple European option estimate used only for the Theta Clock model."""
    if not spot or not strike or years <= 0 or iv_pct <= 0:
        return 0.0
    vol = iv_pct / 100.0
    root_t = math.sqrt(years)
    d1 = (math.log(spot / strike) + 0.5 * vol * vol * years) / max(vol * root_t, 1e-12)
    d2 = d1 - vol * root_t
    if side == "call":
        return max(0.0, spot * _norm_cdf(d1) - strike * _norm_cdf(d2))
    return max(0.0, strike * _norm_cdf(-d2) - spot * _norm_cdf(-d1))


def _theta_clock(rows, spot, dte, now_et, net_gex, pin, put_wall, call_wall, live_pcv=None):
    """0DTE time-risk context. It models remaining time value; it is not a dealer inventory feed."""
    if dte != 0:
        return {"available": False, "note": "Theta Clock is shown only for the current 0DTE expiry."}

    bounds = session_bounds(now_et.date())
    if not bounds:
        return {"available": False, "note": "No regular equity session today."}
    opened, closed = bounds
    session_minutes = (closed-opened).total_seconds()/60
    remaining = max(0., (closed-max(opened,now_et)).total_seconds()/60)
    elapsed = max(0., min(session_minutes,(now_et-opened).total_seconds()/60))
    if remaining <= 0:
        return {"available": False, "note": "Regular session is closed; no 0DTE time remains."}

    strikes = sorted({_number(row.get("strike")) for row in rows if _number(row.get("strike")) is not None})
    if not strikes:
        return {"available": False, "note": "No listed strikes are available for the Theta Clock."}
    atm = min(strikes, key=lambda strike: abs(strike - spot))
    atm_rows = [row for row in rows if _number(row.get("strike")) == atm and row.get("type") in {"call", "put"}]
    ivs = []
    for row in atm_rows:
        value = _number(row.get("iv"))
        if value and value > 0:
            ivs.append(iv_percent(row))
    if not ivs:
        return {"available": False, "note": "Observed ATM IV unavailable."}
    iv_pct = sum(ivs) / len(ivs)
    years_left = remaining / (365.0 * 1440.0)
    full_session_years = session_minutes / (365.0 * 1440.0)
    call_iv = next((_number(row.get("iv")) for row in atm_rows if row.get("type") == "call"), None)
    put_iv = next((_number(row.get("iv")) for row in atm_rows if row.get("type") == "put"), None)
    call_iv = (call_iv * 100.0 if call_iv else None) or iv_pct
    put_iv = (put_iv * 100.0 if put_iv else None) or iv_pct
    live_straddle_model = _bs_option_value(spot, atm, years_left, call_iv, "call") + _bs_option_value(spot, atm, years_left, put_iv, "put")
    open_straddle_model = _bs_option_value(spot, atm, full_session_years, call_iv, "call") + _bs_option_value(spot, atm, full_session_years, put_iv, "put")
    daily_em = spot * (iv_pct / 100.0) / math.sqrt(365.0)
    remaining_em = spot * (iv_pct / 100.0) * math.sqrt(years_left)
    positive_gamma = (net_gex or 0) > 0
    inside_walls = bool(put_wall and call_wall and put_wall <= spot <= call_wall)
    if positive_gamma and inside_walls:
        posture = "Range/pin tendency: long premium needs a confirmed break and acceptance beyond a wall; time decay is working against a stalled option buyer."
    elif not positive_gamma:
        posture = "Expansion risk: negative gamma can amplify a move; use the remaining expected move and wall break/hold as the directional risk map."
    else:
        posture = "Mixed structure: use wall acceptance and live volume before choosing long or short premium."
    def distance(level):
        if level is None:
            return None
        dollars = level - spot
        return {"dollars": round(dollars, 2), "remaining_em": round(dollars / max(remaining_em, 0.01), 2)}

    put_distance = distance(put_wall)
    call_distance = distance(call_wall)
    wall_proximity = min(
        abs(put_distance["remaining_em"]) if put_distance else float("inf"),
        abs(call_distance["remaining_em"]) if call_distance else float("inf"),
    )
    flow_note = "Put/call volume is balanced."
    if live_pcv is not None and live_pcv >= 1.25:
        flow_note = "Put volume is relatively heavy; confirm price before treating it as bearish."
    elif live_pcv is not None and live_pcv <= 0.80:
        flow_note = "Call volume is relatively heavy; confirm price before treating it as bullish."

    if remaining <= 45:
        trade_commentary = {
            "label": "Late-session risk control",
            "strategy": "Avoid a fresh long-premium entry unless price has already accepted beyond a wall. Reduce size and take profits faster.",
            "trigger": "A clean break, retest, and hold beyond the relevant wall with price still moving.",
            "invalidation": "Price returns inside the wall range or stalls near the pin.",
            "risk": "With only %d minutes left, time decay can overwhelm a correct but late directional read. %s" % (remaining, flow_note),
        }
    elif positive_gamma and inside_walls:
        near_wall = wall_proximity <= 0.20
        trade_commentary = {
            "label": "Conditional range / pin trade",
            "strategy": "If price remains between the walls, favor a defined-risk iron condor outside them; near a wall, wait for a rejection before a small range-fade.",
            "trigger": "Price holds inside %.2f–%.2f and rejects a wall; avoid entry on a clean acceptance through it." % (put_wall, call_wall),
            "invalidation": "A 5-minute close and retest that holds beyond the put or call wall.",
            "risk": "%s Remaining expected move is %.2f; do not sell premium into an expanding move." % (flow_note, remaining_em),
        }
        if near_wall:
            trade_commentary["strategy"] = "At the nearby wall, wait for a rejection before a small defined-risk range-fade; do not pre-empt a break."
    elif not positive_gamma and call_wall is not None and spot > call_wall:
        trade_commentary = {
            "label": "Conditional upside expansion",
            "strategy": "After a break, retest, and hold above the call wall, use a defined-risk call debit vertical around 0.30 delta; avoid naked short premium.",
            "trigger": "Acceptance above %.2f followed by a successful retest." % call_wall,
            "invalidation": "Price closes back below the call wall; use the EMA13 or the retest low as a management reference.",
            "risk": "%s Negative GEX is a volatility regime label, not proof of dealer positioning." % flow_note,
        }
    elif not positive_gamma and put_wall is not None and spot < put_wall:
        trade_commentary = {
            "label": "Conditional downside expansion",
            "strategy": "After a break, retest, and hold below the put wall, use a defined-risk put debit vertical around 0.30 delta; avoid naked short premium.",
            "trigger": "Acceptance below %.2f followed by a failed retest." % put_wall,
            "invalidation": "Price closes back above the put wall; use the EMA13 or the retest high as a management reference.",
            "risk": "%s Negative GEX is a volatility regime label, not proof of dealer positioning." % flow_note,
        }
    else:
        trade_commentary = {
            "label": "Wait for the wall break",
            "strategy": "No trade inside the structure. Use a defined-risk 0.30-delta debit vertical only after price accepts beyond a wall and retests it.",
            "trigger": "Break, retest, and hold beyond %.2f (downside) or %.2f (upside)." % (put_wall or 0, call_wall or 0),
            "invalidation": "The retest fails and price returns to the pin/range.",
            "risk": "%s Remaining expected move is %.2f; a wall touch alone is not a directional signal." % (flow_note, remaining_em),
        }
    return {
        "available": True, "minutes_remaining": remaining, "minutes_elapsed": elapsed,
        "atm_strike": atm, "atm_iv_pct": round(iv_pct, 2),
        "daily_expected_move": round(daily_em, 2), "remaining_expected_move": round(remaining_em, 2),
        "half_shelves": {"lower": round(spot - 0.5 * daily_em, 2), "upper": round(spot + 0.5 * daily_em, 2)},
        "model_atm_straddle": round(live_straddle_model, 2),
        "model_open_straddle": round(open_straddle_model, 2),
        "model_time_value_spent": round(max(0.0, open_straddle_model - live_straddle_model), 2),
        "pin_distance": distance(pin), "put_wall_distance": put_distance, "call_wall_distance": call_distance,
        "posture": posture, "trade_commentary": trade_commentary,
        "note": "ATM straddle and decay are Black-Scholes time-value estimates using current IV, not historical traded premiums or confirmed dealer hedges.",
    }


def _market_overview_row(symbol, target_expiry=None):
    """Saved GEX/OI plus request-time 0DTE chain and tomorrow-expiry volume."""
    from .spy_strategies import (
        _compute_ta, _compute_gex, _score_gex_walls, _five_factor_score, _walls, _oi_change_filter_context,
        _bs_gamma, _compute_skew_rr, _vix_context, _canonical_gex_input,
        _future_exps,
    )
    from .gex_analysis import _latest_stamp, _saved_rows, _oi_by_stamp, _stamp_on_or_before, _prior_business_day
    try:
        from zoneinfo import ZoneInfo
        now_et = datetime.now(ZoneInfo("America/New_York"))
    except Exception:
        now_et = datetime.now()
    ta = _compute_ta(symbol) or {}
    try:
        from ..services.market import get_spot_snapshot
        spot_snapshot = get_spot_snapshot(symbol) or {}
    except Exception:
        spot_snapshot = {}
    spot = _number(spot_snapshot.get("price"), _number(ta.get("price")))
    if not spot:
        raise ValueError("Live spot is unavailable")

    stamp = _latest_stamp(symbol)
    saved_all = _saved_rows(symbol, stamp, "all") if stamp else []
    saved_expiries = sorted({str(row.get("expiration") or "")[:10] for row in saved_all if str(row.get("expiration") or "")[:10]})
    live_expiries = _live_expiries(symbol)
    today = now_et.date()
    # Use the same expiry universe and canonical 0DTE input as the Day Plan.
    available_expiries = sorted(set(live_expiries + _future_exps(symbol) + saved_expiries))
    expiry = target_expiry or _first_expiry_on_or_after(available_expiries, today)
    if target_expiry and target_expiry not in available_expiries:
        raise ValueError('Selected expiry is not listed')
    if not expiry:
        raise ValueError("No current or future option expiry is available")
    dte = max(0, (datetime.strptime(expiry, "%Y-%m-%d").date() - today).days)
    canonical_input = _canonical_gex_input(symbol, expiry, spot, _number(ta.get("iv_est"), 20.0))
    spot = _number(canonical_input.get("spot"), spot)
    rows = canonical_input.get("rows") or []
    source = canonical_input.get("source") or "saved option snapshot"
    live_rows = rows if canonical_input.get("live_available") else []
    live_error = canonical_input.get("live_error")
    iv_atm = _number(canonical_input.get("iv_atm"), _number(ta.get("iv_est"), 20.0))
    if not rows:
        raise ValueError(live_error or "No option rows for selected expiry")

    # Normalize only; current GEX must not depend on a page-specific OI-change
    # enrichment.  OI-change remains a saved-snapshot diagnostic.
    normalized = []
    for raw in rows:
        side = str(raw.get("type") or "").lower()
        side = "call" if side.startswith("c") else "put" if side.startswith("p") else ""
        strike = _number(raw.get("strike"))
        if not side or strike is None:
            continue
        item = dict(raw)
        item["type"] = side
        normalized.append(item)
    rows = normalized
    gex = _compute_gex(rows, spot, equity_days_remaining(expiry), iv_atm) if rows else {}
    sigma_1d = spot*(iv_atm/100)/math.sqrt(365) if iv_atm else 0.
    wall_strength = _walls(rows,spot,gex_info=gex,sigma_1d=sigma_1d,
                           oi_change_filter=_oi_change_filter_context(symbol,rows,expiry=expiry,source='canonical_gex_input')) if rows else {}
    calls_oi = sum(int(row.get("oi") or 0) for row in rows if row["type"] == "call")
    puts_oi = sum(int(row.get("oi") or 0) for row in rows if row["type"] == "put")
    oi_pcr = round(puts_oi / max(calls_oi, 1), 3)
    skew_rr = _compute_skew_rr(rows, spot, equity_days_remaining(expiry), iv_atm)
    vix_ctx = _vix_context()
    score, confidence, regime, _ = _five_factor_score(
        gex.get("total_gex", 0), oi_pcr, skew_rr, spot,
        gex.get("pin_strike", spot), gex.get("gamma_flip", spot), rows,
        gex_ratio=gex.get("gex_ratio"), max_pain=gex.get("max_pain"),
        dte=dte, vix_level=(vix_ctx or {}).get("level"),
        gex_strength_pct=gex.get("net_gex_share_pct"),
    )
    gex_input_signature = canonical_input.get("signature") or {}
    if gex.get('model_quality') != 'OK':
        gex_input_signature = {**gex_input_signature,'gex_quality':gex.get('model_quality') or 'UNAVAILABLE'}
    if gex_input_signature.get("gex_quality") != "OK" or gex.get("model_quality") != "OK":
        score, confidence, regime = 0, min(confidence, 30), "UNQUALIFIED GEX SNAPSHOT"
    top_puts, top_calls = wall_strength.get("top_put_walls") or [], wall_strength.get("top_call_walls") or []
    oi_walls = _score_gex_walls(rows, spot, gex_info=gex, side=2)
    put_wall = _number(wall_strength.get("support"))
    call_wall = _number(wall_strength.get("resistance"))

    from ..services.gex_overlay_levels import strongest
    top_gex_levels = strongest(gex.get('gamma_by_strike', []))
    gamma_by_strike = {r['strike']:dict(r) for r in gex.get('gamma_by_strike',[])}
    gamma_by_strike = sorted(gamma_by_strike.values(), key=lambda item: abs(item["strike"] - spot))[:36]
    gamma_by_strike.sort(key=lambda item: item["strike"])
    gamma_totals = {"call": round(sum(item["call"] for item in gamma_by_strike), 2), "put": round(sum(item["put"] for item in gamma_by_strike), 2)}

    from ..services.strike_volume import by_strike
    volume = by_strike(canonical_input.get('volume_rows') or [], expected_rows=rows)
    live = {"available": volume['observed_contracts']>0,
            "call_volume": volume['totals']['call'], "put_volume": volume['totals']['put'],
            "quality": volume['quality']}
    saved = _saved_volume_snapshot(symbol, expiry)
    live_pcv = round(volume['put_call_ratio'],3) if volume['put_call_ratio'] is not None else None
    tomorrow_expiry = _first_expiry_on_or_after(live_expiries, today + timedelta(days=1))
    tomorrow_flow = _volume_flow_summary(symbol, tomorrow_expiry, spot, now_et) if tomorrow_expiry else {"available": False, "error": "No tomorrow expiry is listed."}
    return {
        "symbol": symbol, "expiry": expiry, "dte": dte,
        "chain_source": source, "spot": spot,
        "confidence_kind":"heuristic_score_not_calibrated_probability",
        "chain_asof": canonical_input.get("fetched_at"),
        "engine_version": gex.get("engine_version"), "input_hash": gex.get("input_hash"),
        "model_quality": gex.get("model_quality"), "model_assumption": gex.get("assumption"),
        "gex_input": gex_input_signature,
        "gex_quality": gex_input_signature.get("gex_quality"),
        "gex_input_cache_age_seconds": canonical_input.get("cache_age_seconds"),
        "iv_atm": round(iv_atm, 2), "pcr": oi_pcr, "skew_rr": skew_rr,
        "spot_source": spot_snapshot.get("source") or "technical fallback",
        "regime": regime, "gamma_regime": gex.get("regime"), "score": score, "confidence": confidence,
        "net_gex": _number(gex.get("total_gex"), 0),
        "gross_gex": gex.get('gross_gex'), "gex_ratio": gex.get('gex_ratio'),
        "wall_strength": wall_strength,
        "gex_strength": _number(gex.get("regime_strength"), 0),
        "gex_strength_label": gex.get("regime_strength_label"),
        "net_gex_share_pct": _number(gex.get("net_gex_share_pct"), 0),
        "gamma_flip": _number(gex.get("gamma_flip")),
        "pin": _number(gex.get("pin_strike")), "max_pain": _number(gex.get("max_pain")), "put_wall": put_wall, "call_wall": call_wall,
        "oi_walls": {"calls": oi_walls.get('top_call_walls',[])[:2], "puts": oi_walls.get('top_put_walls',[])[:2], "method": oi_walls.get('method')},
        "location": _overview_location(spot, _number(gex.get("gamma_flip")), put_wall, call_wall),
        "gamma_by_strike": gamma_by_strike, "gamma_totals": gamma_totals,
        "volume_by_strike": volume['rows'], "volume_quality": volume['quality'],
        "volume_observed_contracts": volume['observed_contracts'], "volume_expected_contracts": volume['expected_contracts'],
        "volume_asof": canonical_input.get('fetched_at'), "volume_session": today.isoformat(),
        "volume_basis": volume['basis'],
        "top_gex_levels": top_gex_levels, "gex_strength_basis": "Percent of same-side gross GEX in the computed strike window; not a hold probability",
        "live_volume": live, "saved_volume": saved, "live_pcv": live_pcv,
        "tomorrow_flow": tomorrow_flow,
        "theta_clock": _theta_clock(rows, spot, dte, now_et, _number(gex.get("total_gex"), 0), _number(gex.get("pin_strike")), put_wall, call_wall, live_pcv),
        "trade_read": _overview_trade_read(regime, spot, put_wall, call_wall, live_pcv),
    }


def _market_overlay_row(symbol, expiry):
    """Same canonical GEX model, without TA/backfills or Overview commentary."""
    from .spy_strategies import _canonical_gex_input, _compute_gex
    from ..services.market import get_spot_snapshot
    from ..services.gex_overlay_levels import strongest
    spot = _number((get_spot_snapshot(symbol) or {}).get('price'))
    if not spot or spot <= 0:
        raise ValueError('Current spot unavailable for '+symbol)
    data = _canonical_gex_input(symbol, expiry, spot)
    spot = _number(data.get('spot'), spot)
    rows = data.get('rows') or []
    if not rows:
        raise ValueError(data.get('live_error') or 'No option rows for selected expiry')
    model = _compute_gex(rows, spot, equity_days_remaining(expiry), data.get('iv_atm'))
    quality = (data.get('signature') or {}).get('gex_quality') or 'UNAVAILABLE'
    if model.get('model_quality') != 'OK':
        quality = model.get('model_quality') or 'UNAVAILABLE'
    return dict(symbol=symbol, expiry=expiry, spot=spot, gex_quality=quality,
                top_gex_levels=strongest(model.get('gamma_by_strike') or []),
                chain_asof=data.get('fetched_at'), gex_input=data.get('signature') or {})


@gex_pine_bp.route('/overlay-levels')
def gex_overlay_levels():
    expiry = request.args.get('expiry') or str(market_today())
    try:
        datetime.strptime(expiry, '%Y-%m-%d')
    except ValueError:
        return jsonify(error='Invalid expiry'), 400
    from ..services.gex_overlay_cache import overlay_cache
    app = current_app._get_current_object()
    def load_row(symbol):
        with app.app_context():
            return _market_overlay_row(symbol, expiry)
    result = overlay_cache.read((str(market_today()), expiry), load_row)
    return jsonify(result), 202 if result['pending'] else 200, {'Cache-Control': 'no-store'}


@gex_pine_bp.route("/market-overview")
@gex_pine_bp.route("/market-overview/")
def gex_market_overview():
    """Serve immediately; expensive provider refreshes share one background job."""
    if request.args.get("format") != "json":
        # Static HTML: CSS media queries contain {#, a Jinja comment opener.
        return Response(_MARKET_OVERVIEW_TEMPLATE, mimetype="text/html")
    target = request.args.get('expiry')
    if target:
        try:
            datetime.strptime(target, '%Y-%m-%d')
        except ValueError:
            return jsonify({'error':'Invalid expiry'}), 400
    from ..services.gex_overview_cache import overview_cache
    app = current_app._get_current_object()
    def load_row(symbol):
        with app.app_context():
            return _market_overview_row(symbol, target)
    result = overview_cache.read((str(market_today()), target), _MARKET_OVERVIEW_SYMBOLS, load_row)
    result["updated"] = datetime.fromtimestamp(result["snapshot_at"]).isoformat(timespec="seconds") if result["snapshot_at"] else None
    response = jsonify(result)
    response.headers["Cache-Control"] = "no-store"
    return response, 202 if result["pending"] else 200


@gex_pine_bp.route('/zero-dte')
def zero_dte_plan_api():
    """0DTE session plan; provider reads run in the shared background pool."""
    from ..services import zero_dte_data as source
    from ..services.zero_dte_plan import build
    sessions, default = source.choices()
    session = request.args.get('session') or default
    if session not in sessions:
        return jsonify(error='Choose one of the listed sessions', sessions=sessions), 400
    app = current_app._get_current_object()
    def load_plan(symbol):
        with app.app_context():
            return build(source.load(symbol, session))
    result = source.read(session, load_plan)
    result.update(session=session, sessions=sessions)
    return jsonify(result), 202 if result['pending'] else 200, {'Cache-Control': 'no-store'}


@gex_pine_bp.route('/flow-read', methods=['GET', 'POST'])
def gex_flow_read_api():
    """Saved GEX, trade and price readings; POST switches session recording on or off."""
    from ..config import DB_PATH
    from ..services import delta_flow_live as flow
    from ..services import gex_flow_recorder as recorder
    from ..services.gex_flow_read import read
    from ..services.market_clock import market_now
    now = market_now()
    if request.method == 'POST':
        body = request.get_json(silent=True)
        if not isinstance(body, dict) or type(body.get('enabled')) is not bool:
            return jsonify(error='enabled must be true or false'), 400
        recorder.switch(DB_PATH, body['enabled'])
    with flow.LOCK:
        status = {key[0]: state['status'] for key, state in flow.STATE.items() if key[1] == 'today' and state['day'] == str(now.date())}
    try:
        return jsonify(recording=recorder.enabled(DB_PATH), **read(DB_PATH, now, status)), 200, {'Cache-Control': 'no-store'}
    except sqlite3.Error:
        return jsonify(error='Saved readings are unavailable right now'), 503


@gex_pine_bp.route('/shared-indicators')
def overview_shared_indicators():
    from ..services import execution_rsi
    from ..services.market_clock import market_now
    try:
        data=execution_rsi.display(market_now())
        return jsonify(data),200,{'Cache-Control':'no-store'}
    except (ValueError,RuntimeError):
        return jsonify(rows=[],pending=False,error='Shared indicators unavailable'),200,{'Cache-Control':'no-store'}


@gex_pine_bp.route('/pin-references')
def pin_references_api():
    from ..config import DB_PATH
    from ..services.pin_references import read
    expiry=request.args.get('expiry') or str(market_today())
    try:
        datetime.strptime(expiry,'%Y-%m-%d')
    except ValueError:
        return jsonify(error='Invalid expiry'),400
    return jsonify(results=[read(DB_PATH,symbol,expiry) for symbol in _MARKET_OVERVIEW_SYMBOLS]),200,{'Cache-Control':'no-store'}


@gex_pine_bp.route('/strike-snapshots', methods=['GET', 'POST'])
def strike_snapshots_api():
    from ..config import DB_PATH
    from ..services import strike_snapshots as archive
    try:
        if request.method == 'POST':
            body = request.get_json(silent=True)
            if not isinstance(body, dict) or type(body.get('enabled')) is not bool:
                return jsonify(error='enabled must be true or false'), 400
            archive.set_enabled(DB_PATH, body['enabled'])
        result = archive.read(DB_PATH, day=request.args.get('day'),
                              symbol=request.args.get('symbol'),
                              details=request.args.get('download') == '1')
    except ValueError:
        return jsonify(error='Choose a valid date and SPY, QQQ or IWM'), 400
    headers = {'Cache-Control': 'no-store'}
    if request.args.get('download') == '1':
        headers['Content-Disposition'] = 'attachment; filename="strike-snapshots-'+result['day']+'.json"'
    return jsonify(result), 200, headers


@gex_pine_bp.route("/market-overview.js")
def gex_market_overview_script():
    """Same-origin renderer; avoids inline-script CSP restrictions."""
    return Response(
        _MARKET_OVERVIEW_SCRIPT,
        mimetype="application/javascript",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


_MARKET_OVERVIEW_SCRIPT = r"""
var overviewRows=[],mode='net',grid=document.getElementById('grid'),statusEl=document.getElementById('status'),diagnosticEl=document.getElementById('diagnostic'),refreshButton=document.getElementById('refresh'),intervalSelect=document.getElementById('interval');
function diagnostic(message){if(diagnosticEl)diagnosticEl.textContent='Diagnostics v20261012.1: '+message}
window.addEventListener('error',function(e){diagnostic('Browser error — '+(e.message||'unknown error'))});
window.addEventListener('unhandledrejection',function(e){diagnostic('Unhandled request error — '+String(e.reason||'unknown error'))});
diagnostic('browser script started; requesting API…');var n=function(v){return v==null?'—':typeof v==='number'?v.toLocaleString(undefined,{maximumFractionDigits:2}):v};function row(k,v,c){return '<div class="metric '+(c||'')+'"><span>'+k+'</span><b>'+v+'</b></div>'}

const gexRefresh=(()=>{
 const $=id=>document.getElementById(id),jobs=new Map(),manual=new Map();
 let timer=null,closed=false,lastStart=0,enabled=false,active='overview';
 const gap=()=>Math.max(0,Number($('global-lag').value)||0)*1000;
 const seconds=j=>j.paused?0:j.override===null?(enabled?Number($('global-refresh').value):0):j.override;
 function paint(){
   $('global-refresh-status').textContent=[...jobs.values()].map(j=>j.label+': '+(seconds(j)?seconds(j)+'s':'Off')+(j.paused?' (paused)':j.override===null?' (global)':' (override)')+(j.error?' · '+j.error:j.last?' · '+new Date(j.last).toLocaleTimeString():'')).join(' | ');
 }
 function schedule(){
   clearTimeout(timer);timer=null;paint();
   if(closed)return;
   const now=Date.now(),queued=[...manual.values()].filter(t=>!jobs.get(t.id)?.running);
   const due=queued.length?now:Math.min(...[...jobs.values()].filter(j=>!j.running&&seconds(j)>0).map(j=>j.due));
   const urgent=queued.some(t=>t.mutation||t.id===active);
   if(Number.isFinite(due))timer=setTimeout(tick,Math.max(0,due-now,urgent?0:lastStart+gap()-now));
 }
 async function tick(){
   if(closed)return;
   const now=Date.now();
   let task=[...manual.values()].filter(t=>!jobs.get(t.id)?.running).sort((a,b)=>Number(b.mutation)-Number(a.mutation)||Number(b.id===active)-Number(a.id===active))[0];
   if(task)manual.delete(task.slot);
   if(!task){
     const pair=[...jobs].filter(([id,j])=>!j.running&&seconds(j)>0&&j.due<=now).sort((a,b)=>a[1].due-b[1].due)[0];
     if(!pair){schedule();return;}
     task={id:pair[0],fn:pair[1].run};
   }
   const j=jobs.get(task.id),controller=new AbortController();
   j.running=true;j.controller=controller;j.mutation=!!task.mutation;lastStart=now;schedule();
   try{await task.fn(controller.signal);if(!controller.signal.aborted){j.last=Date.now();j.error='';}}
   catch(e){if(!controller.signal.aborted){j.error=String(e.message||e);diagnostic(j.error);}}
   finally{j.due=Date.now()+seconds(j)*1000;j.running=false;j.controller=null;j.mutation=false;schedule();}
 }
 function register(id,label,run){jobs.set(id,{label,run,override:null,paused:false,due:Date.now(),last:0,error:'',running:false});schedule();}
 function request(id,fn,options={}){
   if(!jobs.has(id))return;
   const mutation=!!options.mutation,slot=id+(mutation?':command':':read'),j=jobs.get(id);
   // One pending read and one latest command per view; no unbounded click queue.
   manual.set(slot,{id,slot,fn:fn||j.run,mutation});
   if(j.running&&!j.mutation)j.controller.abort();
   schedule();
 }
 function setOverride(id,value){const j=jobs.get(id);if(!j)return;j.override=value==='inherit'?null:Number(value);j.paused=false;j.due=Date.now();if(j.override===0&&!j.mutation)j.controller?.abort();schedule();}
 function value(id){const j=jobs.get(id);return j?.override===null?'inherit':String(j?.override??0);}
 function setActive(id){active=id;for(const [key,j] of jobs)if(key!==id&&!j.mutation)j.controller?.abort();schedule();}
 $('global-start').onclick=()=>{enabled=true;for(const j of jobs.values()){j.paused=false;j.due=Date.now();}schedule();};
 $('global-stop').onclick=()=>{enabled=false;for(const j of jobs.values()){j.paused=true;j.due=Infinity;if(!j.mutation)j.controller?.abort();}for(const [slot,t] of manual)if(!t.mutation)manual.delete(slot);schedule();};
 $('global-refresh').onchange=()=>{for(const j of jobs.values())if(j.override===null)j.due=Date.now();schedule();};
 $('global-lag').onchange=schedule;
 window.addEventListener('pagehide',()=>{closed=true;clearTimeout(timer);manual.clear();for(const j of jobs.values())if(!j.mutation)j.controller?.abort();});
 window.addEventListener('pageshow',()=>{closed=false;schedule();});
 return {register,request,setOverride,value,setActive,isActive:id=>!closed&&active===id,
         state:()=>({active,pending:manual.size,running:[...jobs].filter(([id,j])=>j.running).map(([id])=>id)})};
})();
window.gexRefresh=gexRefresh;
async function gexFetch(url,options={}){
 const {signal,timeoutMs=15000,...init}=options,controller=new AbortController();let timedOut=false;
 const cancel=()=>controller.abort();if(signal?.aborted)cancel();else signal?.addEventListener('abort',cancel,{once:true});
 const timeout=setTimeout(()=>{timedOut=true;controller.abort();},timeoutMs);
 try{const response=await fetch(url,{...init,signal:controller.signal}),body=await response.text();
     if(controller.signal.aborted)throw new DOMException('Request cancelled','AbortError');
     return new Response([204,205,304].includes(response.status)?null:body,{status:response.status,statusText:response.statusText,headers:response.headers});}
 catch(e){if(timedOut)throw Error('Request timed out after '+Math.round(timeoutMs/1000)+'s');throw e;}
 finally{clearTimeout(timeout);signal?.removeEventListener('abort',cancel);}
}

function gammaSpotPct(data,spot){
  if(spot==null||!Number.isFinite(Number(spot)))return null;
  var step=100/data.length;
  function center(i){var width=Math.max(.55,step*(mode==='split'?.31:.68));return i*step+step*.14+(mode==='split'?width+step*.04:width/2)}
  var p=Number(spot);
  if(p<Number(data[0].strike))return 0;
  if(p>Number(data[data.length-1].strike))return 100;
  for(var i=0;i<data.length;i++){
    var k=Number(data[i].strike);
    if(p===k)return center(i);
    if(i>0&&p<k){var prev=Number(data[i-1].strike);return center(i-1)+(center(i)-center(i-1))*(p-prev)/(k-prev)}
  }
  return center(data.length-1);
}
function gammaChart(x){var data=x.gamma_by_strike||[];if(!data.length)return '<p class=muted>No gamma data for this expiry.</p>';var firstStrike=data[0].strike,lastStrike=data[data.length-1].strike,spotPct=gammaSpotPct(data,x.spot);var values=[];data.forEach(function(d){if(mode==='net')values.push(d.call-d.put);else if(mode==='absolute')values.push(d.call+d.put);else{values.push(d.call);values.push(-d.put)}});var scale=Math.max.apply(null,values.map(Math.abs))||1,split=mode!=='absolute',zero=split?50:92,html='<div class="gamma"><b class="gamma-title">'+({net:'Net gamma exposure',absolute:'Absolute gamma exposure',split:'Call vs put gamma exposure'}[mode])+'</b>';if(split)html+='<i class="gamma-zero" style="top:50%"></i>';data.forEach(function(d,i){var step=100/data.length,left=i*step+step*.14,width=Math.max(.55,step*(mode==='split'?.31:.68));function bar(value,color,shift){var height=Math.max(value?1:0,Math.abs(value)/scale*44),top=value>=0?zero-height:zero;return '<span class="gamma-bar" title="'+x.symbol+' $'+d.strike+' gamma: '+n(value)+'" style="left:'+(left+(shift||0))+'%;width:'+width+'%;top:'+top+'%;height:'+height+'%;background:'+color+'"></span>'}if(mode==='net'){var net=d.call-d.put;html+=bar(net,net>=0?'#5790e8':'#f0646b',0)}else if(mode==='absolute'){html+=bar(d.call+d.put,'#5790e8',0)}else{html+=bar(d.call,'#5790e8',0)+bar(-d.put,'#f0646b',width+step*.08)}});html+='<small class="gamma-label left">'+n(firstStrike)+'</small><small class="gamma-label right">'+n(lastStrike)+'</small>';if(spotPct!==null)html+='<i class="gamma-spotline" style="left:'+spotPct+'%"></i><small class="gamma-label spot" style="left:'+spotPct+'%">Spot '+n(x.spot)+(spotPct===0||spotPct===100?' (outside range)':'')+'</small>';html+='</div>';return html}
function overviewEscape(value){return String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function overviewStamp(x){var t=Date.parse(x.chain_asof||'');return Number.isFinite(t)?t:(typeof x.overview_cached_at==='number'?x.overview_cached_at*1000:null);}
function overviewTime(t){return Number.isFinite(t)?new Date(t).toLocaleString('en-US',{timeZone:'America/New_York',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit'})+' ET':'Time unavailable';}
function gammaReading(x,now=Date.now()){
 var net=typeof x.net_gex==='number'&&Number.isFinite(x.net_gex)?x.net_gex:null,gross=typeof x.gross_gex==='number'&&Number.isFinite(x.gross_gex)&&x.gross_gex>0?x.gross_gex:null;
 var pct=net!==null&&gross!==null?net/gross*100:net!==null&&typeof x.gex_ratio==='number'&&Number.isFinite(x.gex_ratio)?x.gex_ratio*100:net!==null&&typeof x.net_gex_share_pct==='number'&&Number.isFinite(x.net_gex_share_pct)?Math.sign(net)*Math.abs(x.net_gex_share_pct):null;
 var at=overviewStamp(x),fresh=at!==null&&now-at<=120000&&at<=now+15000,qualified=x.gex_quality==='OK'&&(!x.model_quality||x.model_quality==='OK')&&net!==null;
 var state=qualified?(net>0?'positive':net<0?'negative':'balanced'):'unqualified';
 return {net,pct,at,fresh,qualified,state,label:({positive:'Positive gamma',negative:'Negative gamma',balanced:'Balanced gamma',unqualified:'Unqualified GEX'})[state]};
}
var overviewRegimeMemory={};
try{var stored=JSON.parse(sessionStorage.getItem('gex_overview_regime_v1')||'{}');if(stored&&typeof stored==='object'&&!Array.isArray(stored))for(var sym of ['SPY','QQQ','IWM'])if(stored[sym])overviewRegimeMemory[sym]=stored[sym];}catch(_){}
function trackOverviewRegimes(rows,now=Date.now()){
 for(var x of rows){
  if(!['SPY','QQQ','IWM'].includes(x.symbol))continue;
  var r=gammaReading(x,now);if(!r.qualified||!r.fresh)continue;
  var day=new Date(r.at).toLocaleDateString('en-CA',{timeZone:'America/New_York'}),scope=String(x.expiry)+'|'+day,old=overviewRegimeMemory[x.symbol];
  if(old&&old.scope===scope&&r.at<=old.at)continue;
  var notice=old&&old.scope===scope?old.notice:null;
  if(old&&old.scope===scope&&old.state!==r.state)notice={from:old.label,to:r.label,at:r.at,state:r.state};
  overviewRegimeMemory[x.symbol]={scope,at:r.at,state:r.state,label:r.label,notice};
 }
 try{sessionStorage.setItem('gex_overview_regime_v1',JSON.stringify(overviewRegimeMemory));}catch(_){}
}
function gexSummary(x){
 var r=gammaReading(x),klass=r.qualified&&r.fresh?(r.state==='positive'?'good':r.state==='negative'?'bad':'muted'):'muted';
 function dollars(v){if(v===null)return '—';var a=Math.abs(v),unit=a>=1e9?'B':a>=1e6?'M':a>=1e3?'K':'',scale=unit==='B'?1e9:unit==='M'?1e6:unit==='K'?1e3:1;return (v<0?'-':v>0?'+':'')+'$'+n(a/scale)+unit;}
 var html='<div class="overview-gex-summary" data-gex-state="'+r.state+'"><div class="gex-regime-heading"><b class="'+klass+'">'+r.label+'</b><small class="muted">'+(!r.qualified?'Provisional model values':!r.fresh?'Stale snapshot':'As of '+overviewTime(r.at))+'</small></div>';
 html+='<div class="gex-number-row"><span title="Model dollar gamma for a 1% underlying move; positive calls / negative puts assumption">Net GEX <b>'+dollars(r.net)+'</b></span><span title="Signed net gamma divided by gross call plus put gamma">Net / gross <b>'+(r.pct===null?'—':(r.pct>0?'+':'')+n(r.pct)+'%')+'</b></span></div><small class="muted">ATM ±10 strikes · selected expiry · model estimate</small>';
 var saved=overviewRegimeMemory[x.symbol],day=r.at!==null?new Date(r.at).toLocaleDateString('en-CA',{timeZone:'America/New_York'}):null,notice=saved&&saved.scope===String(x.expiry)+'|'+day?saved.notice:null;
 if(notice&&r.qualified&&r.fresh&&notice.at<=r.at){var suggestion=notice.state==='negative'?'Expansion risk increased; favour confirmed breaks over blind fades.':notice.state==='positive'?'Range / pinning bias increased; watch rejection or acceptance at the walls.':'Gamma is balanced; wait for price confirmation.';html+='<p class="gex-regime-change" role="status"><b>Regime changed: '+overviewEscape(notice.from)+' → '+overviewEscape(notice.to)+'</b><br>'+overviewTime(notice.at)+' · '+suggestion+'</p>';}
 return html+'</div>';
}
function volumeChart(x){
 var data=Array.isArray(x.volume_by_strike)?x.volume_by_strike:[],valid=v=>typeof v==='number'&&Number.isFinite(v)&&v>=0;
 data=data.filter(d=>typeof d.strike==='number'&&Number.isFinite(d.strike)&&d.strike>0).slice().sort((a,b)=>a.strike-b.strike);
 var known=data.reduce((v,d)=>v+Number(valid(d.call))+Number(valid(d.put)),0),expected=Math.max(data.length*2,Number(x.volume_expected_contracts)||0),partial=known<expected;
 function total(side){return data.some(d=>valid(d[side]))?data.reduce((v,d)=>v+(valid(d[side])?d[side]:0),0):null;}
 var stamp=Date.parse(x.volume_asof||''),timed=Number.isFinite(stamp),fresh=timed&&Date.now()-stamp<=120000&&stamp<=Date.now()+15000;
 var when=timed?new Date(stamp).toLocaleString('en-US',{timeZone:'America/New_York',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit'})+' ET':'Snapshot time unavailable';
 var summary='<div class="volume-summary"><b>Intraday option volume by strike</b><div>'+(partial?'Observed calls ':'Calls ')+n(total('call'))+' · '+(partial?'observed puts ':'Puts ')+n(total('put'))+' contracts</div><small class="muted">Cumulative session volume · '+when+(timed&&!fresh?' · Stale snapshot':'')+'</small></div>';
 if(!data.some(d=>valid(d.call)||valid(d.put)))return summary+'<p class="muted volume-unavailable">Session volume by strike unavailable. Waiting for current provider session volume; missing values are not zero.</p>';
 var max=Math.max(1,...data.flatMap(d=>[valid(d.call)?d.call:0,valid(d.put)?d.put:0])),left=55,right=500,zero=117,height=76,step=(right-left)/data.length,width=Math.min(16,step*.66);
 var symbol=String(x.symbol||'').replace(/[<>&"']/g,''),html='<div class="strike-volume">'+summary+'<svg viewBox="0 0 520 238" width="100%" role="img" aria-label="'+symbol+' session option volume by strike; calls above zero, puts below zero"><title>'+symbol+' session volume by strike</title><text x="55" y="16" fill="#e5e7eb" font-size="12" font-weight="600">Calls above zero · Puts below zero</text>';
 for(var value of [-max,0,max]){var y=zero-value/max*height;html+='<line x1="'+left+'" x2="'+right+'" y1="'+y+'" y2="'+y+'" stroke="#334155" stroke-dasharray="'+(value?'2 4':'none')+'"/><text x="49" y="'+(y+3)+'" fill="#94a3b8" text-anchor="end" font-size="9">'+(value>0?'+':'')+n(Math.round(value))+'</text>';}
 data.forEach(function(d,i){var center=left+step*(i+.5);for(var side of ['call','put']){var v=d[side];if(!valid(v))continue;var h=v/max*height,y=side==='call'?zero-h:zero;html+='<rect class="volume-bar volume-'+side+'" data-strike="'+d.strike+'" data-volume="'+v+'" x="'+(center-width/2)+'" y="'+y+'" width="'+width+'" height="'+h+'" fill="'+(side==='call'?'#5790e8':'#f0646b')+'"><title>'+symbol+' $'+d.strike+' '+side+' session volume: '+n(v)+' contracts</title></rect>';}
 if(i===0||i===data.length-1||i%Math.max(1,Math.ceil(data.length/5))===0)html+='<text x="'+center+'" y="211" fill="#94a3b8" text-anchor="middle" font-size="9">'+n(d.strike)+'</text>';});
 var spot=typeof x.spot==='number'&&Number.isFinite(x.spot)?x.spot:null;
 if(spot!==null){var centers=data.map((d,i)=>left+step*(i+.5)),at=centers[0];if(spot>=data[data.length-1].strike)at=centers[centers.length-1];else for(var i=1;i<data.length;i++)if(spot<data[i].strike){at=centers[i-1]+(centers[i]-centers[i-1])*(spot-data[i-1].strike)/(data[i].strike-data[i-1].strike);break;}at=Math.max(left,Math.min(right,at));html+='<line x1="'+at+'" x2="'+at+'" y1="28" y2="196" stroke="#60a5fa" stroke-dasharray="4 3"/><text x="500" y="229" text-anchor="end" fill="#60a5fa" font-size="9">Spot '+n(spot)+'</text>';}
 html+='</svg><p class="muted volume-coverage" style="font-size:11px;margin:0">'+(partial?'Partial coverage: '+known+'/'+expected+' contracts; missing values are unavailable':'Coverage: '+known+'/'+expected+' contracts')+' · Selected strike window</p>';
 html+='<details class="volume-details"><summary>Strike volume values</summary><table><thead><tr><th>Strike</th><th>Calls ↑</th><th>Puts ↓</th></tr></thead><tbody>'+data.map(d=>'<tr><td>'+n(d.strike)+'</td><td>'+n(valid(d.call)?d.call:null)+'</td><td>'+n(valid(d.put)?d.put:null)+'</td></tr>').join('')+'</tbody></table></details></div>';return html;
}
function levels(items,side){return(items||[]).map(function(x){return '$'+n(x.strike)+' ('+n(x[side+'_volume'])+')'}).join(', ')||'—'}
function tomorrow(x){var f=x.tomorrow_flow||{};if(!f.available)return '<div class=flow><b>Tomorrow view</b><p class=muted>'+((f.error)||'Tomorrow expiry unavailable.')+'</p></div>';return '<div class=flow><b>Tomorrow view — '+f.expiry+' (today\'s volume)</b><p>'+f.commentary+'</p><p class=muted>Top calls: '+levels(f.top_calls,'call')+'<br>Top puts: '+levels(f.top_puts,'put')+'<br>Tomorrow-expiry P/C volume: '+n(f.put_call_volume_ratio)+'</p></div>'}
function thetaClock(x){var t=x.theta_clock||{};if(!t.available)return '<div class=clock><b>0DTE Theta Clock</b><p class=muted>'+((t.note)||'Unavailable.')+'</p></div>';function d(v){return v==null?'—':(v.dollars>=0?'+':'')+n(v.dollars)+' ('+n(v.remaining_em)+'× remaining EM)'}var c=t.trade_commentary||{};var commentary=c.label?'<div class=trade-commentary><b>Trade commentary — '+c.label+'</b><p><b>Strategy:</b> '+c.strategy+'</p><p><b>Trigger:</b> '+c.trigger+'</p><p><b>Invalidation:</b> '+c.invalidation+'</p><p class=muted>'+c.risk+'</p></div>':'';return '<div class=clock><b>0DTE Theta Clock — '+n(t.minutes_remaining)+' min remaining</b>'+row('ATM / ATM IV',n(t.atm_strike)+' / '+n(t.atm_iv_pct)+'%')+row('Daily / remaining EM',n(t.daily_expected_move)+' / '+n(t.remaining_expected_move))+row('Half-EM shelves',n(t.half_shelves.lower)+' / '+n(t.half_shelves.upper))+row('ATM straddle model now',n(t.model_atm_straddle))+row('Model time value spent',n(t.model_time_value_spent))+row('Pin distance',d(t.pin_distance))+row('Put / call wall distance',d(t.put_wall_distance)+' / '+d(t.call_wall_distance))+'<p><b>Posture:</b> '+t.posture+'</p>'+commentary+'<p class=muted>'+t.note+'</p></div>'}
var overviewRsiRows=[];
function rsiStrip(symbol){
 var row=overviewRsiRows.find(r=>r.symbol===symbol),readings=row?.rsidiff90||{},html='<div class="overview-rsi" data-rsi-symbol="'+symbol+'"><small>RSIDiff90</small><div style="display:grid;grid-template-columns:repeat(6,minmax(0,1fr));gap:4px;text-align:center">';
 for(var tf of ['2m','5m','15m','1h','2h','4h']){
  var point=readings[tf],value=point?.value,valid=typeof value==='number'&&Number.isFinite(value)&&!point?.stale,title=point?.bar?(point.stale?'Awaiting current close; last ':'Closed ')+point.bar+' · shared Trading Command Center reading':'No confirmed Trading Command Center reading';
  html+='<span title="'+title+'"><small style="display:block;color:#94a3b8">'+tf+'</small><b style="color:'+(valid?(value>0?'#60a5fa':'#f87171'):'#94a3b8')+';'+(valid&&Math.abs(value)>20?'text-decoration:underline;':'')+'">'+(valid?(value>0?'+':'')+value.toFixed(2):'—')+'</b></span>';
 }
 html+='</div><small style="display:block;margin-top:8px">(Close − EMA13) / ATR14</small><div class="overview-atr" style="display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:4px;text-align:center">';
 for(var tf of ['15m','1h','2h','4h']){var point=readings[tf],v=point?.price_atr,valid=typeof v==='number'&&Number.isFinite(v)&&!point?.stale;html+='<span title="'+(point?.bar?'Closed '+point.bar+' · (Close − EMA13) / ATR14':'No confirmed shared candle reading')+'"><small style="display:block;color:#94a3b8">'+tf+'</small><b style="color:'+(valid?(v>=0?'#60a5fa':'#f87171'):'#94a3b8')+'">'+(valid?(v>0?'+':'')+v.toFixed(2)+'×':'—')+'</b></span>';}
 return html+'</div></div>';
}
function wallText(items){return (items||[]).slice(0,2).map(w=>'$'+n(w.strike)+' · '+n(w.oi)+' OI').join(' | ')||'—';}
function card(x){
 var l=x.live_volume||{},s=x.saved_volume||{},g=x.gamma_totals||{},q=x.gex_input||{},dc=l.quality==='COMPLETE'&&typeof l.call_volume==='number'&&typeof s.call_volume==='number'?l.call_volume-s.call_volume:null,dp=l.quality==='COMPLETE'&&typeof l.put_volume==='number'&&typeof s.put_volume==='number'?l.put_volume-s.put_volume:null,klass=(x.regime||'').toLowerCase().includes('positive')?'good':'bad',quality=x.gex_quality||'UNKNOWN',netText=n(x.net_gex)+(quality==='OK'?' ('+n(gammaReading(x).pct)+'% net / gross)':' (unqualified)'),walls=x.oi_walls||{};
 var compact='<section class="card overview-card" data-symbol="'+x.symbol+'"><h2>'+x.symbol+' <small class=muted>'+x.expiry+' · Spot '+n(x.spot)+'</small></h2>'+gexSummary(x)+rsiStrip(x.symbol)+row('Call OI walls',wallText(walls.calls))+row('Put OI walls',wallText(walls.puts))+'<div class="overview-key-levels" style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:6px;text-align:center;margin-top:10px">'+[['Balance pin',x.pin],['Max pain',x.max_pain],['Gamma flip',x.gamma_flip]].map(v=>'<span><small class=muted style="display:block">'+v[0]+'</small><b>'+n(v[1])+'</b></span>').join('')+'</div>'+gammaChart(x)+volumeChart(x);
 return compact+'<details class="overview-commentary"><summary>Commentary &amp; details</summary>'+'<p class=muted>Chain: '+x.chain_source+'</p>'+row('GEX snapshot quality',quality)+(quality==='OK'?'':row('Call / put OI balance',n(q.oi_balance_pct)+'%'))+row('Market composite regime',x.regime,klass)+row('Live spot',n(x.spot))+row('Price location',x.location)+row('Net GEX',netText)+row('Gamma flip',n(x.gamma_flip))+row('Balance pin',n(x.pin))+row('Max pain',n(x.max_pain))+row('Scored OI put / call level',n(x.put_wall)+' / '+n(x.call_wall))+row('Session call / put volume'+(l.quality==='PARTIAL'?' (partial)':''),n(l.call_volume)+' / '+n(l.put_volume))+row('Live put/call volume',n(x.live_pcv))+row('Chart call / put gamma',n(g.call)+' / '+n(g.put))+row('Volume vs saved','C '+(dc==null?'—':(dc>=0?'+':'')+n(dc))+' • P '+(dp==null?'—':(dp>=0?'+':'')+n(dp)))+'<p><b>Read:</b> '+x.trade_read+'</p>'+thetaClock(x)+tomorrow(x)+'</details></section>';
}
function draw(){var volumeOpened=new Set([...grid.querySelectorAll('.overview-card')].filter(el=>el.querySelector('.volume-details')?.open).map(el=>el.dataset.symbol));var opened=new Set([...grid.querySelectorAll('.overview-card')].filter(el=>el.querySelector('.overview-commentary')?.open).map(el=>el.dataset.symbol));grid.innerHTML=overviewRows.map(card).join('')||'<p>No GEX data is available.</p>';for(var el of grid.querySelectorAll('.overview-card')){if(opened.has(el.dataset.symbol))el.querySelector('.overview-commentary').open=true;if(volumeOpened.has(el.dataset.symbol)&&el.querySelector('.volume-details'))el.querySelector('.volume-details').open=true;}}document.querySelectorAll('[data-mode]').forEach(function(b){b.onclick=function(){mode=b.dataset.mode;document.querySelectorAll('[data-mode]').forEach(function(x){x.classList.toggle('active',x===b)});draw()}});let overviewPoll=null;
let overviewRsiFlight=null,overviewRsiPoll=null,overviewRsiController=null;
async function loadOverviewRsi(){
 if(overviewRsiFlight)return overviewRsiFlight;
 clearTimeout(overviewRsiPoll);overviewRsiController=new AbortController();
 overviewRsiFlight=(async()=>{
  try{const r=await gexFetch('/gex/shared-indicators',{cache:'no-store',signal:overviewRsiController.signal,timeoutMs:8000});if(!r.ok)return;const data=await r.json();overviewRsiRows=data.rows||[];for(const root of grid.querySelectorAll('[data-rsi-symbol]')){const wrapper=document.createElement('div');wrapper.innerHTML=rsiStrip(root.dataset.rsiSymbol);root.replaceWith(wrapper.firstElementChild);}
   // Poll only the initial warm-up. Recurring updates follow the overview's
   // selected interval, and backend candle/indicator caches are shared.
   if(data.pending&&!overviewRsiRows.some(row=>Object.keys(row.rsidiff90||{}).length)&&gexRefresh.isActive('overview'))overviewRsiPoll=setTimeout(loadOverviewRsi,Math.max(1,data.retry_after||2)*1000);
  }
  catch(_){/* Missing or stale readings stay unavailable; no collector starts. */}
  finally{overviewRsiFlight=null;overviewRsiController=null;}
 })();return overviewRsiFlight;
}
function stopOverviewRsi(){clearTimeout(overviewRsiPoll);overviewRsiController?.abort();}
document.getElementById('global-stop').addEventListener('click',stopOverviewRsi);window.addEventListener('pagehide',stopOverviewRsi);
async function load(signal){
 loadOverviewRsi();
 clearTimeout(overviewPoll);
 statusEl.textContent=overviewRows.length?'Refreshing overview; showing timestamped snapshot…':'Loading overview snapshot…';
 diagnostic('requesting overview snapshot');
 try{
  const r=await gexFetch('/gex/market-overview?format=json',{cache:'no-store',signal}),raw=await r.text();
  if(!r.ok)throw Error('HTTP '+r.status+': '+raw.slice(0,180));
  const d=JSON.parse(raw);if(signal?.aborted)return;
  overviewRows=d.results||[];trackOverviewRegimes(overviewRows);
  window.gexOverviewUpdated=d.snapshot_at?d.snapshot_at*1000:Date.now();window.gexOverviewPending=!!d.pending;
  if(overviewRows.length)draw();
  else grid.textContent=d.pending?'Overview refresh in progress; the flow tabs remain available.':'No overview snapshot available.';
  const errors=(d.errors||[]).map(e=>e.symbol+': '+e.error).join(' | ');
  statusEl.textContent=[d.pending?'Refreshing in background':d.updated?'Snapshot '+d.updated:'Snapshot unavailable',d.stale?'Cached data is stale':'',errors].filter(Boolean).join(' · ');
  diagnostic(overviewRows.length+' snapshot card(s)'+(d.pending?'; background refresh pending':''));
  if(d.pending&&gexRefresh.isActive('overview'))overviewPoll=setTimeout(()=>{if(gexRefresh.isActive('overview'))gexRefresh.request('overview');},Math.max(1,d.retry_after||2)*1000);
 }catch(e){if(e.name==='AbortError')return;statusEl.textContent='Could not load overview: '+e.message;diagnostic(e.message);throw e;}
}
gexRefresh.register('overview','Market Overview',load);
intervalSelect.onchange=()=>gexRefresh.setOverride('overview',intervalSelect.value);
refreshButton.onclick=()=>gexRefresh.request('overview');
document.getElementById('global-stop').addEventListener('click',()=>clearTimeout(overviewPoll));
window.addEventListener('pagehide',()=>clearTimeout(overviewPoll));
gexRefresh.request('overview');
"""


_MARKET_OVERVIEW_TEMPLATE = """<!doctype html>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>GEX Market Overview</title>
<style>
body{background:#0b1120;color:#e5e7eb;font:14px system-ui;margin:24px}.top{display:flex;gap:16px;align-items:center;flex-wrap:wrap}.controls{display:flex;gap:6px}.controls button{background:#1f2937}.controls button.active{background:#2563eb}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:16px;margin-top:18px}.card{background:#111827;border:1px solid #263349;border-radius:10px;padding:16px}.good{color:#60a5fa}.bad{color:#f87171}.muted{color:#9ca3af}.metric{display:flex;justify-content:space-between;gap:12px;padding:5px 0;border-bottom:1px solid #1f2937}button{background:#2563eb;color:white;border:0;border-radius:6px;padding:9px 14px;cursor:pointer}.gamma{position:relative;width:100%;height:260px;margin-top:14px;background:#0b1018;border-radius:7px;overflow:hidden}.gamma-bar{position:absolute;min-height:1px;border-radius:2px 2px 0 0}.gamma-zero{position:absolute;left:4%;right:4%;height:1px;background:#334155}.gamma-spotline{position:absolute;top:24px;bottom:22px;width:2px;background:repeating-linear-gradient(to bottom,#60a5fa 0,#60a5fa 5px,transparent 5px,transparent 9px)}.gamma-title{position:absolute;top:7px;left:12px;font-size:12px}.gamma-label{position:absolute;bottom:7px;color:#94a3b8}.gamma-label.left{left:12px}.gamma-label.right{right:12px}.gamma-label.spot{top:28px;right:12px;bottom:auto;color:#60a5fa}.axis{stroke:#334155;stroke-width:1}.spot{stroke:#60a5fa;stroke-width:2;stroke-dasharray:4 3}.label{fill:#94a3b8;font-size:10px}.chart-title{fill:#e5e7eb;font-size:12px;font-weight:600}.clock{margin-top:12px;padding:10px;border-left:3px solid #60a5fa;background:#101a2b;border-radius:5px}.clock p{margin:6px 0}.trade-commentary{margin-top:10px;padding:9px;border-left:3px solid #fbbf24;background:#1f1a0c;border-radius:4px}.trade-commentary p{margin:5px 0}.flow{margin-top:12px;padding:10px;border-left:3px solid #a78bfa;background:#121827;border-radius:5px}.flow p{margin:6px 0}

@media(max-width:900px){#df-all{grid-template-columns:minmax(0,1fr)!important}}
</style>
<style>.overview-gex-summary{margin:8px 0;padding:10px;border:1px solid #334155;border-radius:7px;background:#0b1422}.gex-regime-heading,.gex-number-row{display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap}.gex-number-row{font-size:12px;margin:6px 0}.gex-regime-change{font-size:12px;line-height:1.4;margin:8px 0 0;padding:8px;border-left:3px solid #fbbf24;background:#29210d}.volume-summary{font-size:12px;margin:14px 0 3px;line-height:1.6}.volume-details{font-size:12px;margin-top:8px}.volume-details summary{cursor:pointer;color:#94a3b8}.volume-details table{width:100%;border-collapse:collapse}.volume-details th,.volume-details td{text-align:right;padding:4px;border-bottom:1px solid #263349}.volume-details th:first-child,.volume-details td:first-child{text-align:left}.overview-rsi{font-size:12px;padding:8px 0;border-bottom:1px solid #1f2937}.overview-card .metric b{text-align:right;overflow-wrap:anywhere}.overview-commentary summary{cursor:pointer;color:#94a3b8;margin-top:12px}.hidden{display:none!important}.toolbar{display:flex;gap:12px;align-items:end;flex-wrap:wrap}.field{display:flex;flex-direction:column;gap:4px}.note{color:#9ca3af;font-size:12px}select,input{background:#111827;color:#e5e7eb;border:1px solid #334155;padding:7px;border-radius:5px}</style>
<details class="card" style="margin-bottom:12px" id="strike-archive"><summary><b>30-minute strike snapshots</b> · SPY / QQQ / IWM · ATM ±10</summary><p class="note">Both calls and puts · nearest listed expiry · regular session open, every 30 minutes and close. Price, change %, completed 30m OHLCV and session VWAP; no 1m history. VWAP uses provider bar VWAP where available, otherwise a labeled 30m HLC3 approximation. Runs with the app, independently of page refresh and flow collectors. Missing slots are not backfilled. OI is a provider observation; its clearing date is unverified.</p><div class="toolbar"><label><input type="checkbox" id="strike-archive-enabled" disabled> Record snapshots (on by default)</label><label class="field">History date<input id="strike-archive-day" type="date"></label><button id="strike-archive-refresh">Refresh history</button><a id="strike-archive-export" href="/gex/strike-snapshots?download=1">Export day JSON</a></div><p id="strike-archive-status" class="note" aria-live="polite">Loading recorder status…</p><div id="strike-archive-history" class="note" style="overflow-x:auto;max-width:100%"></div></details>
<div class=toolbar style="margin-bottom:10px"><label class=field>Global refresh<select id=global-refresh><option value=15>15 sec</option><option value=30>30 sec</option><option value=60 selected>1 min</option><option value=120>2 min</option><option value=300>5 min</option></select></label><label class=field>Lag between tabs<select id=global-lag><option value=0>0 sec</option><option value=2>2 sec</option><option value=5 selected>5 sec</option><option value=10>10 sec</option><option value=15>15 sec</option></select></label><button id=global-start>Start all refresh</button><button id=global-stop>Stop all refresh</button><button id=global-collect-start>Start both flow collectors</button><button id=global-collect-stop>Stop selected flow collectors</button><span id=global-collect-status class=note></span></div><p id=global-refresh-status class=note aria-live=polite></p><div class=controls style="flex-wrap:wrap"><button id=gex-tab class=active>Market Overview</button><button id=read-tab>Market Read</button><button id=plan-tab>0DTE Playbook</button><button id=flow-tab>Delta Flow · 0DTE</button><button id=next-flow-tab>Forward Positioning Intelligence</button></div><div id=gex-panel><div class=top><h2>GEX Market Overview</h2><button id=refresh>Refresh live view</button><a id=apiDebug target=_blank href="/gex/market-overview?format=json" class=muted>Open API debug</a><label class=muted>Auto refresh <select id=interval><option value=inherit selected>Use global</option><option value=0>Off</option><option value=15>15 sec</option><option value=30>30 sec</option><option value=60>1 minute</option><option value=300>5 minutes</option><option value=900>15 minutes</option></select></label><div class=controls><button data-mode=net class=active>Net gamma</button><button data-mode=absolute>Absolute gamma</button><button data-mode=split>Put / call gamma</button></div><span class=muted id=status>Live 0DTE GEX + tomorrow-expiry flow</span></div><p id=diagnostic class=muted>Diagnostics v20260930.4: page loaded; waiting for browser script.</p><div id=grid class=grid><p class=muted>Loading GEX cards…</p></div>
</div><section id="read-panel" class="hidden"></section><section id="plan-panel" class="hidden"></section><section id="flow-panel" class="card hidden"><h2 id="df-title">Delta Flow &amp; Estimated Hedging Pressure</h2><div class="toolbar"><label class="field">Symbol<select id="df-symbol"><option value="ALL">All Symbols</option><option>SPY</option><option>QQQ</option><option>IWM</option></select></label><label class="field">Interval<select id="df-interval"><option>1</option><option selected>2</option><option>5</option><option>15</option><option>30</option></select></label><label class="field">Strikes per side<input id="df-width" type="number" min="1" max="20" value="10"></label><label class="field">Refresh every<select id="df-refresh"><option value="inherit" selected>Use global</option><option value="0">Off</option><option value="2">2 sec</option><option value="5">5 sec</option><option value="10">10 sec</option><option value="15">15 sec</option><option value="30">30 sec</option><option value="60">1 min</option><option value="120">2 min</option><option value="300">5 min</option></select></label><label id="df-window-field" class="field hidden">Afternoon window<select id="df-window"><option value="570" selected>Full session</option><option value="840">2 PM</option><option value="870">2:30 PM</option><option value="900">3 PM</option><option value="930">3:30 PM</option></select></label><label id="df-expiry-field" class="field hidden">Forward expiry<select id="df-expiry"><option value="next">Next session</option><option value="1">1 calendar DTE</option><option value="2">2 calendar DTE</option><option value="3">3 calendar DTE</option><option value="4">4 calendar DTE</option><option value="5">5 calendar DTE</option><option value="7">7 calendar DTE</option><option value="14">14 calendar DTE</option><option value="weekly">Upcoming weekly</option><option value="next_weekly">Following weekly</option><option value="custom">Custom date</option></select><input id="df-custom" type="date" class="hidden"></label><button id="df-oi" class="hidden">Compare saved OI</button><button id="df-start">Start collectors</button><button id="df-stop">Stop collectors</button><button id="df-manual">Refresh now</button></div><p class="note" id="df-status">Collection disabled until explicitly started.</p><div id="df-analytics" class="note"></div><div id="df-opportunity" class="note"></div><details><summary>Opportunity history / outcomes</summary><button id="df-history-load">Load latest 200 observations</button><button id="df-forward-history">Forward positioning outcomes</button><div id="df-history"></div></details><label class="note"><input type="checkbox" id="df-show-assessment" checked> Interpretation</label> <label class="note"><input type="checkbox" id="df-show-levels" checked> Entry / invalidation / targets</label> <label class="note"><input type="checkbox" id="df-show-gex" checked> Top 2 call / put GEX</label> <label class="note"><input type="checkbox" id="df-show-opening-pins" checked> Opening OI max pain / pin</label> <label class="note"><input type="checkbox" id="df-show-activity-pins" checked> Activity proxies (30m)</label><p id="df-pin-status" class="note"></p><div id="df-assessment" class="note"></div><div id="df-chart" style="height:520px"></div><div id="df-all" class="hidden" style="display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:10px;width:100%;min-width:0"></div><div id="df-gamma" class="hidden" style="height:350px"></div><div id="df-positioning" class="note"></div><div id="df-strikes"></div><details><summary>Feed validation diagnostics</summary><pre id="df-diagnostics"></pre></details><p class="note">GEX uses ATM ±10 listed strikes (up to 21); strength is within that window. Partial ATM flow coverage from activation; not actual dealer inventory. EMAs require 500 native completed candles. Corrections are not reconciled; prototype only.</p></section>
<script src="https://cdn.plot.ly/plotly-2.35.2.min.js"></script><script src="/gex/market-overview.js?v=20261230.1"></script><script src="/gex/delta-flow.js?v=20261225.1"></script><script src="/static/zero_dte.js?v=20261226.1"></script><script src="/static/gex_flow.js?v=20261226.2"></script><script src="/static/strike_snapshots.js?v=20261224.1"></script>"""



@gex_pine_bp.route("/delta-flow.js")
def delta_flow_script():
    return Response(_DELTA_FLOW_SCRIPT, mimetype="application/javascript", headers={"Cache-Control": "no-store"})


_DELTA_FLOW_SCRIPT = r"""
(function(){
 const $=id=>document.getElementById(id);let flowMode="today",visible=false; const scheduler=window.gexRefresh;
 const configIds=["df-symbol","df-interval","df-width","df-window","df-expiry","df-custom","df-show-gex","df-show-assessment","df-show-levels","df-show-opening-pins","df-show-activity-pins"];
 function readConfig(){return Object.fromEntries(configIds.map(id=>[id,$(id).type==="checkbox"?$(id).checked:$(id).value]));}
 const configs={today:readConfig(),next:readConfig()}, cached={};
 function saveConfig(){configs[flowMode]=readConfig();}
 function restoreConfig(){for(const [id,v] of Object.entries(configs[flowMode])){if($(id).type==="checkbox")$(id).checked=v;else $(id).value=v;}}
 function selection(c){return c["df-expiry"]==="custom"?c["df-custom"]:c["df-expiry"];}
 function configKey(c){return JSON.stringify(configIds.slice(0,6).map(id=>c[id]));}
 function urlFor(mode,c,symbol,includeOI=false){return "/gex-analysis/api/delta-flow?"+new URLSearchParams({symbol,interval:c["df-interval"],width:c["df-width"],flow_mode:mode,window:c["df-window"],forward_expiry:selection(c),include_oi:includeOI?"1":"0"});}
 async function getFlow(url,action,signal){const res=await gexFetch(url,{...(action?{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({action})}:{}),signal,timeoutMs:15000});const d=await res.json();if(!res.ok)throw Error(d.error||res.status);return d;}
 function todayET(){const parts=new Intl.DateTimeFormat('en-CA',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date());return ['year','month','day'].map(k=>parts.find(p=>p.type===k).value).join('-');}
 async function fetchMode(mode,action=null,includeOI=false,fixedConfig=null,signal){
   const c=fixedConfig||{...configs[mode]},names=c['df-symbol']==='ALL'?['SPY','QQQ','IWM']:[c['df-symbol']];
   const key=configKey(c),results=names.map(()=>({status:'pending'}));let renderQueue=Promise.resolve(),renderError=null,command;
   if(visible&&flowMode===mode)$('df-status').textContent='Loading selected flow snapshots…';
   try{
     // start_all/stop_all already act on all symbols on the server. Send once.
     if(action)command=await getFlow(urlFor(mode,c,names[0],includeOI),action,signal);
     const publish=()=>{
       if(signal?.aborted)return;
       const first=results.find(r=>r.status==='fulfilled')?.value;if(!first)return;
       const expiry=first.expiry||(mode==='today'?todayET():null);
       const packet={first,results:names.length>1?results.slice():null,expiry,key,mode};cached[mode]=packet;
       renderQueue=renderQueue.then(()=>signal?.aborted?undefined:renderPacket(packet)).catch(error=>{renderError=error;});
     };
     await Promise.all(names.map(async(sym,i)=>{
       try{results[i]={status:'fulfilled',value:i===0&&command?command:await getFlow(urlFor(mode,c,sym,includeOI),null,signal)};}
       catch(error){results[i]={status:'rejected',reason:error};}
       publish();
     }));
     if(signal?.aborted)return;
     await renderQueue;
     if(renderError)throw renderError;
     const good=results.filter(r=>r.status==='fulfilled');
     if(!good.length)throw Error(results.map(r=>r.reason?.message||'Unavailable').join(' | '));
     // Optional overlays refresh independently; candle/flow charts render first.
     if((c['df-show-gex']||c['df-show-opening-pins']||c['df-show-activity-pins'])&&action!=='stop_all')for(const expiry of new Set(good.map(r=>r.value.expiry||(mode==='today'?todayET():null)).filter(Boolean)))gammaRefresh(expiry);
     if(good.length<names.length)throw Error('Partial ETF refresh: '+names.filter((s,i)=>results[i].status==='rejected').join(', '));
   }catch(e){if(signal?.aborted)return;if(visible&&flowMode===mode&&key===configKey(configs[mode]))$('df-status').textContent='Could not fully refresh: '+e.message;throw e;}
 }
 async function renderPacket(packet){if(!visible||packet.mode!==flowMode||packet.key!==configKey(configs[flowMode]))return;return refresh(packet);}
 let allowOverlayPoll=true;
 function request(mode=flowMode,action=null,includeOI=false){allowOverlayPoll=true;const c={...configs[mode]};scheduler.request(mode,signal=>fetchMode(mode,action,includeOI,c,signal),{mutation:!!action});}
 scheduler.register("today","0DTE",signal=>fetchMode("today",null,false,null,signal));
 scheduler.register("next","Forward",signal=>fetchMode("next",null,false,null,signal));
 let gammaRows={},gammaFetched=0;
 const gammaCache=new Map(),gammaInFlight=new Map(),gammaRetry=new Map(),gammaErrors=new Map(),gammaControllers=new Map();
 const pinCache=new Map(),pinPending=new Map();
 async function pinRefresh(expiry){
   const prior=pinCache.get(expiry);if(prior&&Date.now()-prior.at<60000)return;
   if(pinPending.has(expiry))return;
   const controller=new AbortController();pinPending.set(expiry,controller);
   try{
     const r=await gexFetch('/gex/pin-references?expiry='+encodeURIComponent(expiry),{cache:'no-store',signal:controller.signal,timeoutMs:8000});
     const data=await r.json();if(!r.ok)throw Error(data.error||r.status);
     if(pinCache.size>=12&&!pinCache.has(expiry))pinCache.delete(pinCache.keys().next().value);
     pinCache.set(expiry,{at:Date.now(),rows:Object.fromEntries((data.results||[]).map(row=>[row.symbol,row]))});
   }catch(error){if(!controller.signal.aborted)pinCache.set(expiry,{at:Date.now(),rows:{},error:'Saved pin references unavailable'});}
   finally{pinPending.delete(expiry);const packet=cached[flowMode];if(visible&&packet)renderPacket(packet).catch(()=>{});}
 }
 function pinReferences(symbol,expiry,rows){
   const p=pinCache.get(expiry)?.rows?.[symbol],levels=[];
   if(!$('df-show-opening-pins').checked&&!$('df-show-activity-pins').checked)return {levels,note:''};
   if(!p||p.day!==todayET()||p.expiry!==expiry)return {levels,note:pinCache.get(expiry)?.error||'Opening / activity references: awaiting matching saved snapshots'};
   const fmt=v=>Number.isFinite(v)?Number(v).toFixed(2):'—',time=v=>v?new Date(v).toLocaleTimeString('en-US',{timeZone:'America/New_York',hour:'2-digit',minute:'2-digit'}):'—';
   function add(item,values,prefix,colors){
     if(!item||!values)return;
     const start=rows.find(r=>new Date(r.time)>=new Date(item.captured_at));
     // A reference only appears at/after the capture that established it.
     if(!start||!rows.length)return;
     for(const [i,key] of ['max_pain','pin'].entries())if(Number.isFinite(values[key])&&values[key]>0)levels.push({label:prefix+(i?' Pin':' MP'),price:values[key],reference:true,shift:(prefix==='Open OI'?0:28)+i*14,color:colors[i],start:start.time.slice(11,19),end:rows[rows.length-1].time.slice(11,19)});
   }
   const opening=p.opening,current=p.latest,notes=[];
   if($('df-show-opening-pins').checked){
     notes.push(opening?'Opening OI MP '+fmt(opening.oi?.max_pain)+' / Pin '+fmt(opening.oi?.pin)+' · inputs '+new Date(opening.captured_at).toLocaleString('en-US',{timeZone:'America/New_York'})+(opening.reference_kind==='overnight_oi'?' · pre-open model':''):'09:30 reference unavailable');
     add(opening,opening?.oi,'Open OI',['#fbbf24','#a78bfa']);
   }
   if($('df-show-activity-pins').checked){
     notes.push(current?'Volume proxies '+time(current.captured_at)+': MP '+fmt(current.activity?.max_pain)+' / Pin '+fmt(current.activity?.pin)+(p.stale?' · STALE':''):'Activity proxies unavailable');
     if(!p.stale)add(current,current?.activity,'Vol proxy',['#22d3ee','#34d399']);
     const f=current?.flow;notes.push(f?.focus!=null?'Classified flow focus '+fmt(f.focus)+' · '+f.bias+' · '+Math.round((f.coverage||0)*100)+'% coverage':'Classified flow unavailable');
   }
   if(current?.window_changed||opening&&current&&JSON.stringify(opening.strikes)!==JSON.stringify(current.strikes))notes.push('ATM window changed; level shifts also reflect changed coverage');
   if(notes.length)notes.push('Selected strike window; volume proxies are not live OI or guaranteed magnets');
   return {levels,note:notes.join(' · ')};
 }
 async function gammaRefresh(expiry){
   if($('df-show-opening-pins').checked||$('df-show-activity-pins').checked)pinRefresh(expiry);
   if(!$('df-show-gex').checked)return;
   const old=gammaCache.get(expiry);
   // Freshness belongs to each ETF, never to the response/bundle timestamp.
   if(old&&!old.pending&&['SPY','QQQ','IWM'].every(symbol=>{const row=old.rows[symbol],at=row?.overview_cached_at?row.overview_cached_at*1000:old.at;return row?.expiry===expiry&&Date.now()-at>=0&&Date.now()-at<60000;}))return;
   if(gammaInFlight.has(expiry))return gammaInFlight.get(expiry);
   const controller=new AbortController();gammaControllers.set(expiry,controller);
   const work=(async()=>{
    try{
     const r=await gexFetch('/gex/overlay-levels?expiry='+encodeURIComponent(expiry),{cache:'no-store',timeoutMs:8000,signal:controller.signal});if(!r.ok)throw Error(r.status);const d=await r.json();
     gammaErrors.delete(expiry);
     if(d.errors?.length)gammaErrors.set(expiry,d.errors.map(e=>e.symbol+': '+e.error).join(' | '));
     if(d.results?.length){if(gammaCache.size>=12&&!gammaCache.has(expiry))gammaCache.delete(gammaCache.keys().next().value);gammaCache.set(expiry,{at:d.snapshot_at?d.snapshot_at*1000:0,pending:!!d.pending,rows:{...(old?.rows||{}),...Object.fromEntries(d.results.map(r=>[r.symbol,r]))}});}
     if(d.pending){gammaErrors.set(expiry,'GEX refresh pending');if(allowOverlayPoll&&visible){clearTimeout(gammaRetry.get(expiry));gammaRetry.set(expiry,setTimeout(()=>{gammaRetry.delete(expiry);if(allowOverlayPoll&&visible)gammaRefresh(expiry);},Math.max(1,d.retry_after||2)*1000));}}
     const packet=cached[flowMode];if(visible&&packet)await renderPacket(packet);
    }catch(e){if(controller.signal.aborted)return;gammaErrors.set(expiry,'GEX unavailable: '+e.message);diagnostic('Gamma overlay: '+e.message);const packet=cached[flowMode];if(visible&&packet)renderPacket(packet).catch(()=>{});}
    finally{gammaInFlight.delete(expiry);gammaControllers.delete(expiry);}
   })();gammaInFlight.set(expiry,work);return work;
 }
 function clearOverlayPoll(){allowOverlayPoll=false;for(const timer of gammaRetry.values())clearTimeout(timer);gammaRetry.clear();for(const controller of gammaControllers.values())controller.abort();for(const controller of pinPending.values())controller.abort();}
 $('global-stop').addEventListener('click',clearOverlayPoll);window.addEventListener('pagehide',clearOverlayPoll);
 $('global-start').addEventListener('click',()=>{allowOverlayPoll=true;});
 const gammaNotes={};
 function gammaLevels(symbol,expiry){
 gammaNotes[symbol]='';
 if(!$('df-show-gex').checked)return [];
 const expected=expiry||(flowMode==='today'?todayET():null), cache=gammaCache.get(expected),r=cache?.rows?.[symbol];
 if(!r){gammaNotes[symbol]=gammaErrors.get(expected)||'GEX unavailable: no snapshot for '+symbol+' / '+(expected||'unknown expiry');return [];}
 const observed=r.overview_cached_at?r.overview_cached_at*1000:cache.at;
 if(Date.now()-observed>300000||Date.now()<observed){gammaNotes[symbol]='GEX unavailable: overlay snapshot expired';return [];}
 if(r.expiry!==expected){gammaNotes[symbol]='GEX unavailable: expiry mismatch';return [];}
 const full=Array.isArray(r.top_gex_levels)?r.top_gex_levels:null;
 const levels=['call','put'].flatMap(kind=>{
  const data=full?full.filter(v=>v.side===kind):((r.gamma_by_strike||[]).map(v=>({strike:v.strike,exposure:v[kind]})));
  const valid=data.map(v=>({...v,strike:Number(v.strike),exposure:Number(v.exposure)})).filter(v=>Number.isFinite(v.strike)&&v.strike>0&&Number.isFinite(v.exposure)&&v.exposure>0).sort((a,b)=>b.exposure-a.exposure||a.strike-b.strike);
  const seen=new Set();
  return valid.filter(v=>{if(seen.has(v.strike))return false;seen.add(v.strike);return true}).slice(0,2).map((v,i)=>({label:(kind==='call'?'C':'P')+(i+1)+' GEX',price:v.strike,gex:true,exposure:v.exposure,strength:full&&Number.isFinite(v.strength_pct)?v.strength_pct:null,color:kind==='call'?'#60a5fa':'#f87171'}));
 });
 if(!levels.length)gammaNotes[symbol]='GEX unavailable: no positive call/put exposure in computed snapshot';
 else gammaNotes[symbol]=(r.gex_quality&&r.gex_quality!=='OK'?'GEX provisional: '+r.gex_quality+' · ':'')+(full?'Strength = share of computed same-side GEX in selected strike window':'Legacy snapshot: full-chain strength unavailable');
 return levels;
 }
 function gammaLabel(l){return l.label+' '+l.price.toFixed(2)+(l.gex?' · $'+(l.exposure/1e6).toFixed(1)+'M'+(l.strength==null?'':' · '+l.strength.toFixed(1)+'% of '+(l.label[0]==='C'?'call':'put')+' GEX'):'');}
 async function refresh(packet){
 try{
 const selected=$('df-symbol').value,interval=$('df-interval').value,symbol=selected==='ALL'?'SPY':selected,d=packet.first;
 const g=gammaCache.get(packet.expiry);gammaRows=g?.rows||{};gammaFetched=g?.at||0;
 $('df-all').classList.toggle('hidden',selected!=='ALL');$('df-chart').classList.toggle('hidden',selected==='ALL');
 if(selected==='ALL'){$('df-pin-status').textContent='';await renderAll(packet.results);return;}
 $('df-gamma').classList.toggle('hidden',flowMode!=='next');
 $('df-opportunity').textContent=opportunityText(d);
 $('df-status').textContent=[d.status,d.coverage,d.contracts==null?'':d.contracts+' contracts',d.seen?Math.round(100*d.classified/d.seen)+'% classified':'No classified coverage yet',d.stale?'Stale / awaiting prints':'',d.corrections?'Corrections observed; totals provisional':'',d.ema_status||'',d.gap?'Collection gap; flow incomplete':'',d.error||''].filter(Boolean).join(' · ');
 $('df-analytics').textContent=[d.regime||'',...(d.momentum||[]).map(m=>m.minutes+'m net: '+(m.net==null?'—':Math.round(m.net).toLocaleString())),d.divergence?'Divergence: '+d.divergence.kind+' at '+d.divergence.detected:'',d.archive_error||''].filter(Boolean).join(' · ');
 $('df-diagnostics').textContent=JSON.stringify({status:d.status,contracts:d.contracts,seen:d.seen,classified:d.classified,missing:d.missing,corrections:d.corrections,diagnostics:d.diagnostics,flow_metrics:d.flow_metrics,error:d.error,last:d.last,started:d.started,ema:d.ema_status,archive:d.archive_error},null,2);const pos=d.positioning||{};$('df-positioning').textContent=flowMode==='next'?[d.forward_direction?.bias,pos.read,pos.note,...(d.matrix||[]).map(m=>m.expiry+' / window '+m.window+': '+m.read+' / net '+(m.net_delta==null?'—':Math.round(m.net_delta).toLocaleString())+' / coverage '+Math.round(m.coverage*100)+'%')].filter(Boolean).join(' · '):'';const table=$('df-strikes');table.replaceChildren();if(flowMode==='next'){const title=document.createElement('h3');title.textContent='Next expiry '+(d.expiry||'—')+' · observed strike activity (not OI change)';table.append(title);const t=document.createElement('table');t.style.width='100%';const fields=['strike','kind','volume','buy','sell','delta','gamma','coverage','aggressor_bias','positioning_inference'];if(d.oi_evidence){fields.push('oi','volume_oi','later_oi','oi_change');const note=document.createElement('p');note.textContent='Saved OI: '+(d.oi_evidence.baseline_fetch||'unavailable')+' → '+(d.oi_evidence.later_fetch||'unavailable')+'; '+d.oi_evidence.note;table.append(note);}const head=t.insertRow();fields.forEach(k=>{const c=document.createElement('th');c.textContent=k;head.append(c);});(d.strikes||[]).forEach(r=>{const tr=t.insertRow();fields.forEach(k=>{const c=tr.insertCell();c.textContent=r[k]==null?'—':k==='coverage'?Math.round(r[k]*100)+'%':typeof r[k]==='number'?r[k].toLocaleString(undefined,{maximumFractionDigits:2}):r[k];});});table.append(t);if(pos.ranking){const rank=document.createElement('p');rank.textContent=['Positive','Negative'].map(k=>k+': '+(pos.ranking[k.toLowerCase()]||[]).map(r=>r.strike+' '+r.kind+' '+Math.round(r.delta).toLocaleString()).join(', ')).join(' | ');table.append(rank);}}
 const rows=d.rows||[],x=rows.map(r=>r.time.slice(11,19));
 const traces=[['price','Price','#e5e7eb'],['ema13','EMA13','#eab308'],['ema50','EMA50','#a78bfa'],['call','Call delta','#3b82f6'],['put','Put delta','#ef4444'],['flow_ema5','Flow EMA5','#f59e0b'],['provider_net','Provider flow','#14b8a6'],['model_net','Model flow','#94a3b8'],['bar_net','Bar delta','#64748b']].map(([key,name,color])=>({x,y:rows.map(r=>key==='net'?(r.call==null||r.put==null?null:r.call+r.put):r[key]),name,visible:['flow_ema13','provider_net','model_net','bar_net'].includes(key)?'legendonly':true,type:key==='bar_net'?'bar':'scatter',mode:'lines',connectgaps:false,yaxis:['call','put','net','flow_ema5','flow_ema13','provider_net','model_net','bar_net'].includes(key)?'y2':'y',line:{color,width:2,dash:['call','put','net','flow_ema5','flow_ema13','provider_net','model_net','bar_net'].includes(key)?'dash':'solid'}}));
 if(flowMode==='next')Plotly.react('df-gamma',[{x,y:rows.map(r=>r.call_gamma),name:'Call gamma flow',type:'scatter',line:{color:'#22c55e'}},{x,y:rows.map(r=>r.put_gamma),name:'Put gamma flow',type:'scatter',line:{color:'#38bdf8'}}],{title:'Cumulative signed gamma flow ($ per 1% move)',paper_bgcolor:'transparent',plot_bgcolor:'transparent',font:{color:'#cbd5e1'},yaxis:{tickformat:'~s'},legend:{orientation:'h'}},{responsive:true});
 const assessment=d.assessment||{},showAssessment=$('df-show-assessment').checked,showLevels=$('df-show-levels').checked;
 const pins=pinReferences(symbol,d.expiry||packet.expiry,rows);$('df-pin-status').textContent=pins.note;
 const levels=[...(showLevels?(assessment.levels||[]):[]),...gammaLevels(symbol,d.expiry),...pins.levels];
 $('df-assessment').textContent=showAssessment?[assessment.status||'Waiting for flow',assessment.coverage==null?'':'Recent classified '+Math.round(assessment.coverage*100)+'%',assessment.note||'',...levels.map(l=>gammaLabel(l))].filter(Boolean).join(' · '):'';
 if(gammaNotes[symbol])$('df-status').textContent+=' · '+gammaNotes[symbol];
 const shapes=levels.map(l=>({type:'line',xref:l.reference?'x':'paper',x0:l.reference?l.start:0,x1:l.reference?l.end:1,yref:'y',y0:l.price,y1:l.price,line:{color:l.color||(l.label==='Invalidation'?'#ef4444':l.label.includes('target')?'#22c55e':'#60a5fa'),dash:l.gex?'dash':'dot',width:l.gex?1.5:1}}));
 const annotations=levels.map(l=>({xref:'paper',x:l.reference?0.5:l.gex?(l.label[0]==='C'?0.02:0.98):1,yref:'y',y:l.price,text:gammaLabel(l),showarrow:false,xanchor:l.reference?'center':l.gex?(l.label[0]==='C'?'left':'right'):'right',yanchor:'bottom',yshift:l.reference?l.shift:l.gex?(l.label[0]==='C'?10:-10):0,font:{size:10,color:l.color||(l.label==='Invalidation'?'#f87171':'#cbd5e1')},bgcolor:'#111827'}));
 if(showAssessment&&assessment.direction&&assessment.time){const t=assessment.time.slice(11,19),r=rows.find(r=>r.time.slice(11,19)===t);if(r)annotations.push({x:t,y:r.price,xref:'x',yref:'y',text:assessment.status,showarrow:true,arrowhead:2,ax:-65,ay:-40,font:{color:assessment.confirmed?'#e5e7eb':'#fbbf24',size:11},bgcolor:'#111827'});}
 await Plotly.react('df-chart',traces,{shapes,annotations,paper_bgcolor:'transparent',plot_bgcolor:'transparent',font:{color:'#cbd5e1'},margin:{l:65,r:75,t:25,b:60},xaxis:{title:'Time ET',type:'category',gridcolor:'rgba(148,163,184,0.16)',griddash:'dot',gridwidth:1,nticks:14},yaxis:{title:'Price',gridcolor:'rgba(148,163,184,0.16)',griddash:'dot',gridwidth:1,zeroline:false},yaxis2:{title:'Signed delta notional ($)',overlaying:'y',side:'right',tickformat:'~s',showgrid:false,zeroline:false,visible:rows.some(r=>r.call!=null||r.put!=null)},legend:{orientation:'h'},uirevision:symbol+interval},{responsive:true});
 }catch(e){$('df-status').textContent=e.message;throw e;}
 }
 function opportunityText(d){
 const o=d.opportunity||{},e=o.effectiveness||{};
 return [o.status||'No trade',o.setup,o.reason,o.entry==null?'':'Trigger '+o.entry.toFixed(2),o.stop==null?'':'Stop '+o.stop.toFixed(2),o.target==null?'':'Target '+o.target.toFixed(2),o.rr==null?'':o.rr.toFixed(2)+'R','Flow response: '+(e.status||'unknown'),o.forward?.status?'Overnight: '+o.forward.status:''].filter(Boolean).join(' · ');
 }
 $('df-forward-history').onclick=async()=>{const root=$('df-history');root.textContent='Loading';try{const res=await gexFetch('/gex-analysis/api/forward-positioning-history');if(!res.ok)throw Error(res.status);const d=await res.json();root.replaceChildren();const t=document.createElement('table');for(const values of [['Session','Symbol','Expiry','Bias','Grade'],...(d.rows||[]).map(r=>[r.day,r.symbol,r.expiry,r.direction?.bias,r.grade?.outcomes?.map(o=>o.day+' '+o.return_pct.toFixed(2)+'%').join(', ')||r.grade?.status])]){const tr=t.insertRow();values.forEach(v=>tr.insertCell().textContent=v??'—');}root.append(t);}catch(e){root.textContent='History unavailable: '+e.message;}};
 $('df-history-load').onclick=async()=>{const root=$('df-history');root.textContent='Loading';try{const res=await gexFetch('/gex-analysis/api/delta-opportunity-history');if(!res.ok)throw Error(res.status);const d=await res.json();root.replaceChildren();for(const [items,fields] of [[d.summary,['symbol','version','status','setup','samples','target','stop','other']],[d.rows,['symbol','day','status','outcome']]]){const t=document.createElement('table');const h=t.insertRow();fields.forEach(k=>{const c=document.createElement('th');c.textContent=k;h.append(c)});items.forEach(r=>{const tr=t.insertRow();fields.forEach(k=>{tr.insertCell().textContent=r[k]??'—'});if(r.decision)tr.insertCell().textContent=opportunityText({opportunity:r.decision});});root.append(t);}}catch(e){root.textContent='History unavailable: '+e.message;}};
 async function renderAll(results){
 const expectedMode=flowMode,expectedKey=configKey(configs[flowMode]);
 const root=$('df-all');if(!root.children.length){for(const sym of ['SPY','QQQ','IWM']){const card=document.createElement('div');card.className='card';card.style.cssText='min-width:0;padding:6px;overflow:hidden';const heading=document.createElement('h3');heading.id='df-all-title-'+sym;heading.style.cssText='font-size:12px;margin:4px 0;min-height:32px';const gexNote=document.createElement('p');gexNote.id='df-all-gex-'+sym;gexNote.className='note';const plot=document.createElement('div');plot.id='df-all-plot-'+sym;plot.style.cssText='height:clamp(220px,calc(100vh - 300px),620px);width:100%;min-width:0';const pinNote=document.createElement('p');pinNote.id='df-all-pins-'+sym;pinNote.className='note';card.append(heading,gexNote,pinNote,plot);root.append(card);}}
 if(!results)return;
 if($('df-symbol').value!=='ALL')return;
 $('df-status').textContent='All symbols · independent collectors · selected interval';$('df-analytics').textContent='';$('df-assessment').textContent='';$('df-diagnostics').textContent='Select an individual symbol for feed diagnostics.';$('df-positioning').textContent='';$('df-strikes').replaceChildren();$('df-gamma').classList.add('hidden');
 const ranked=results.map((r,i)=>({sym:['SPY','QQQ','IWM'][i],d:r.status==='fulfilled'?r.value:{}})).sort((a,b)=>{const rank=x=>x.d.opportunity?.status==='Ready'?2:x.d.opportunity?.status==='Watch'?1:0;return rank(b)-rank(a)||(b.d.opportunity?.rr||0)-(a.d.opportunity?.rr||0)});$('df-opportunity').textContent=ranked.map(x=>x.sym+': '+(flowMode==='next'?(x.d.forward_direction?.bias||'unknown')+' · ':'')+opportunityText(x.d)).join(' | ');
 for(const [i,sym] of ['SPY','QQQ','IWM'].entries()){if(!visible||flowMode!==expectedMode||configKey(configs[flowMode])!==expectedKey)return;const result=results[i],d=result.status==='fulfilled'?result.value:{status:result.status==='pending'?'Loading snapshot…':'Unavailable: '+(result.reason?.message||'request failed'),rows:[]},rows=d.rows||[],a=d.assessment||{},x=rows.map(r=>r.time.slice(11,19));
 $('df-all-title-'+sym).textContent=[sym,d.status,$('df-show-assessment').checked?a.status:'',d.seen?Math.round(100*d.classified/d.seen)+'% classified':'',...((d.momentum||[]).filter(m=>[2,5,15].includes(m.minutes)).map(m=>m.minutes+'m '+(m.net==null?'—':(m.net/1e6).toFixed(1)+'M')))].filter(Boolean).join(' · ');
 const traces=[['price','Price','#e5e7eb'],['ema13','EMA13','#eab308'],['ema50','EMA50','#a78bfa'],['call','Call delta','#3b82f6'],['put','Put delta','#ef4444'],['flow_ema5','Flow EMA5','#f59e0b'],['provider_net','Provider flow','#14b8a6'],['model_net','Model flow','#94a3b8'],['bar_net','Bar delta','#64748b']].map(([key,name,color])=>({x,y:rows.map(r=>key==='net'?(r.call==null||r.put==null?null:r.call+r.put):r[key]),name,visible:['flow_ema13','provider_net','model_net','bar_net'].includes(key)?'legendonly':true,type:key==='bar_net'?'bar':'scatter',mode:'lines',connectgaps:false,yaxis:['call','put','net','flow_ema5','flow_ema13','provider_net','model_net','bar_net'].includes(key)?'y2':'y',line:{color,width:2,dash:['call','put','net','flow_ema5','flow_ema13','provider_net','model_net','bar_net'].includes(key)?'dash':'solid'}}));
 const pins=pinReferences(sym,d.expiry||(flowMode==='today'?todayET():null),rows);$('df-all-pins-'+sym).textContent=pins.note;
 const levels=[...($('df-show-levels').checked?a.levels||[]:[]),...gammaLevels(sym,d.expiry),...pins.levels];
 $('df-all-gex-'+sym).textContent=levels.filter(l=>l.gex).map(gammaLabel).join(' | ')+(gammaNotes[sym]?' · '+gammaNotes[sym]:'');
 await Plotly.react('df-all-plot-'+sym,traces,{paper_bgcolor:'transparent',plot_bgcolor:'transparent',font:{color:'#cbd5e1',size:10},margin:{l:55,r:48,t:8,b:55},xaxis:{type:'category',nticks:7,gridcolor:'rgba(148,163,184,0.16)',griddash:'dot'},yaxis:{gridcolor:'rgba(148,163,184,0.16)',griddash:'dot'},yaxis2:{overlaying:'y',side:'right',tickformat:'~s',showgrid:false,visible:rows.some(r=>r.call!=null||r.put!=null)},legend:{orientation:'h'},shapes:levels.map(l=>({type:'line',xref:l.reference?'x':'paper',x0:l.reference?l.start:0,x1:l.reference?l.end:1,yref:'y',y0:l.price,y1:l.price,line:{color:l.color||(l.label==='Invalidation'?'#ef4444':'#60a5fa'),dash:l.gex?'dash':'dot',width:l.gex?1.5:1}})),annotations:levels.map(l=>({xref:'paper',x:l.reference?0.5:l.gex?(l.label[0]==='C'?0.02:0.98):1,yref:'y',y:l.price,text:gammaLabel(l),showarrow:false,xanchor:l.reference?'center':l.gex?(l.label[0]==='C'?'left':'right'):'right',yanchor:'bottom',yshift:l.reference?l.shift:l.gex?(l.label[0]==='C'?10:-10):0,font:{size:9,color:l.color||'#cbd5e1'},bgcolor:'#111827'})),uirevision:sym+$('df-interval').value},{responsive:true});}
 }
 function tab(flow,next=false){
   window.dispatchEvent(new Event('gex-tab-change'));
   saveConfig();visible=flow;flowMode=next?'next':'today';restoreConfig();$('df-refresh').value=scheduler.value(flowMode);
   scheduler.setActive(flow?flowMode:'overview');
   $('df-title').textContent=next?'Next Session Positioning & Flow':'Delta Flow & Estimated Hedging Pressure';
   $('df-window-field').classList.toggle('hidden',!next);['df-expiry-field','df-oi','df-gamma'].forEach(id=>$(id).classList.toggle('hidden',!next));
   $('df-custom').classList.toggle('hidden',$('df-expiry').value!=='custom');
   $('next-flow-tab').classList.toggle('active',flow&&next);$('gex-panel').classList.toggle('hidden',flow);$('flow-panel').classList.toggle('hidden',!flow);$('gex-tab').classList.toggle('active',!flow);$('flow-tab').classList.toggle('active',flow&&!next);
   if(flow){const p=cached[flowMode];if(p&&p.key===configKey(configs[flowMode]))renderPacket(p).catch(e=>$('df-status').textContent=e.message);else{$('df-status').textContent='Loading selected view…';$('df-chart').classList.add('hidden');$('df-all').classList.add('hidden');request();}}else if(!overviewRows.length)scheduler.request('overview');
 }
 window.addEventListener('gex-plan-open',()=>{saveConfig();visible=false;});
 $('gex-tab').onclick=()=>tab(false);$('flow-tab').onclick=()=>tab(true);$('next-flow-tab').onclick=()=>tab(true,true);
 for(const id of configIds)$(id).onchange=()=>{saveConfig();$('df-custom').classList.toggle('hidden',$('df-expiry').value!=='custom');if(flowMode==='next'&&!selection(configs[flowMode]))return;const p=cached[flowMode];if($(id).type==='checkbox'&&p&&p.key===configKey(configs[flowMode])){renderPacket(p).catch(e=>$('df-status').textContent=e.message);if(['df-show-gex','df-show-opening-pins','df-show-activity-pins'].includes(id)&&$(id).checked&&p.expiry)gammaRefresh(p.expiry);}else request();};
 $('df-refresh').onchange=()=>scheduler.setOverride(flowMode,$('df-refresh').value);
 $('df-oi').onclick=()=>request(flowMode,null,true);$('df-manual').onclick=()=>request();
 $('df-start').onclick=()=>request(flowMode,'start_all');$('df-stop').onclick=()=>request(flowMode,'stop_all');
 function globalCollectors(action){
   saveConfig();
   for(const mode of ['today','next']){
     const c={...configs[mode]};
     scheduler.request(mode,async signal=>{
       try{await fetchMode(mode,action,false,c,signal);$('global-collect-status').textContent+=(mode==='today'?'0DTE':'Forward')+' '+(action==='start_all'?'start requested':'stop requested')+'; ';}
       catch(e){$('global-collect-status').textContent+=mode+': '+e.message+'; ';throw e;}
     },{mutation:true});
   }
 }
 $('global-collect-start').onclick=()=>{$('global-collect-status').textContent='';globalCollectors('start_all');};
 $('global-collect-stop').onclick=()=>{$('global-collect-status').textContent='';globalCollectors('stop_all');};

})();
"""


