"""Pre-market context and journaling plan for SPY, QQQ and IWM.

V1 deliberately produces context and a blank decision journal. It does not
generate trade recommendations, POP, or a setup score.
"""
from __future__ import annotations

import csv
import io
import json
import math
import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional

from flask import Blueprint, jsonify, render_template_string, request

from ..config import DB_PATH
from ..db import _connect

premarket_plan_bp = Blueprint("premarket_plan", __name__, url_prefix="/premarket-plan")
TICKERS = ("SPY", "QQQ", "IWM")
PLAN_DIR = Path(DB_PATH).resolve().parent / "premarket_plans"
LOG_PATH = Path(DB_PATH).resolve().parent / "premarket_daily_log.csv"


def _new_york_today():
    try:
        from zoneinfo import ZoneInfo
        return datetime.now(ZoneInfo("America/New_York")).date()
    except Exception:
        return date.today()


def _is_us_trading_day(target):
    """Use the NYSE calendar when installed; otherwise fall back to weekdays."""
    if target.weekday() >= 5:
        return False
    try:
        import pandas_market_calendars as mcal
        calendar = mcal.get_calendar("XNYS")
        return not calendar.schedule(start_date=target, end_date=target).empty
    except Exception:
        return True


def _num(value, default=None):
    try:
        if value in (None, ""):
            return default
        f = float(value)
        return f if math.isfinite(f) else default
    except (TypeError, ValueError):
        return default


def _round(value, digits=2):
    x = _num(value)
    return None if x is None else round(x, digits)


def _date(value):
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except Exception:
        return date.today().isoformat()


def _fmt(value, digits=2):
    x = _num(value)
    return "not provided" if x is None else f"{x:.{digits}f}"


def _pct(value, base):
    x, b = _num(value), _num(base)
    if x is None or b in (None, 0):
        return None
    return (x - b) / abs(b) * 100.0


def _table_exists(con, name):
    row = con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return bool(row)


def _columns(con, table):
    if not _table_exists(con, table):
        return set()
    return {str(r[1]).lower() for r in con.execute(f"PRAGMA table_info({table})").fetchall()}


def _price_rows(con, symbol, end_date):
    """Read existing daily price data without estimating missing values."""
    if not _table_exists(con, "price_cache"):
        return []
    cols = _columns(con, "price_cache")
    needed = {"date", "close"}
    if not needed.issubset(cols):
        return []
    select = ["date", "close"]
    for col in ("open", "high", "low", "volume"):
        if col in cols:
            select.append(col)
    rows = con.execute(
        f"SELECT {','.join(select)} FROM price_cache "
        "WHERE symbol=? AND date<=? "
        "ORDER BY date DESC LIMIT 15",
        (symbol, end_date),
    ).fetchall()
    return [dict(r) for r in rows]


def _latest_price_snapshot(symbol, target_date, con):
    rows = _price_rows(con, symbol, target_date)
    completed = [r for r in rows if str(r.get("date") or "")[:10] < target_date]
    latest = dict(completed[0]) if completed else {}
    prior = dict(completed[0]) if completed else {}
    # For today's plan, use the existing live spot service when available.
    if target_date == _new_york_today().isoformat():
        try:
            from ..services.market import get_spot_snapshot
            live = get_spot_snapshot(symbol) or {}
            if _num(live.get("price")) is not None:
                latest["close"] = live.get("price")
                latest["spot_source"] = live.get("source") or "live snapshot"
                latest["spot_time"] = live.get("timestamp")
                if not prior and _num(live.get("prev_close")) is not None:
                    prior["close"] = live.get("prev_close")
        except Exception:
            pass
    return latest, prior, rows


def _price_levels(rows, target_date):
    if not rows:
        return {
            "prior_day_high": None, "prior_day_low": None, "prior_day_close": None,
            "overnight_high": None, "overnight_low": None,
            "prior_week_high": None, "prior_week_low": None,
        }
    completed = [r for r in rows if str(r.get("date") or "")[:10] < target_date]
    prior = max(completed,key=lambda r:str(r.get("date")),default={})
    prior_day = str(prior.get("date") or "")[:10]
    week_start = None
    try:
        week_start = date.fromisoformat(target_date) - timedelta(days=date.fromisoformat(target_date).weekday()+7)
    except Exception:
        pass
    week_rows = []
    if week_start:
        for row in rows:
            try:
                d = date.fromisoformat(str(row.get("date") or "")[:10])
                if week_start <= d < week_start + timedelta(days=7):
                    week_rows.append(row)
            except Exception:
                continue
    def value(row, key):
        return _num(row.get(key)) if key in row else None
    return {
        "prior_session_date": prior_day or None,
        "prior_day_high": value(prior, "high"),
        "prior_day_low": value(prior, "low"),
        "prior_day_close": _num(prior.get("close")),
        # price_cache is normally daily data; do not infer overnight levels.
        "overnight_high": None,
        "overnight_low": None,
        "prior_week_high": max([_num(r.get("high")) for r in week_rows if _num(r.get("high")) is not None], default=None),
        "prior_week_low": min([_num(r.get("low")) for r in week_rows if _num(r.get("low")) is not None], default=None),
    }


def _option_expiry(con, symbol, target_date):
    row = con.execute(
        "SELECT MIN(expiration) AS expiry FROM options "
        "WHERE symbol=? AND expiration>=?",
        (symbol, target_date),
    ).fetchone()
    return str(row["expiry"]) if row and row["expiry"] else None


def _option_snapshot(con, symbol, expiry, target_date):
    if not expiry:
        return []
    row = con.execute(
        "SELECT MAX(date) AS snapshot_date FROM options "
        "WHERE symbol=? AND expiration=? "
        "AND date<=?",
        (symbol, expiry, target_date),
    ).fetchone()
    snap_date = row["snapshot_date"] if row else None
    if not snap_date:
        return []
    cols = _columns(con, "options")
    fetch_clause = ""
    params = [symbol, expiry, snap_date]
    if "fetch_ts" in cols:
        stamp = con.execute(
            "SELECT MAX(fetch_ts) AS stamp FROM options WHERE symbol=? "
            "AND expiration=? AND date=?",
            params,
        ).fetchone()
        if stamp and stamp["stamp"]:
            fetch_clause = " AND fetch_ts=?"
            params.append(stamp["stamp"])
    select = ["type", "strike", "oi", "price", "volume", "date"]
    if "fetch_ts" in cols: select.append("fetch_ts")
    for col in ("bid", "ask", "iv", "delta", "gamma", "underlying"):
        if col in cols:
            select.append(col)
    rows = con.execute(
        f"SELECT {','.join(select)} FROM options "
        "WHERE symbol=? AND expiration=? "
        "AND date=?" + fetch_clause,
        params,
    ).fetchall()
    return [dict(r) for r in rows]


def _spot_from_snapshot(rows, fallback):
    vals = [_num(r.get("underlying")) for r in rows]
    vals = [x for x in vals if x is not None and x > 0]
    return _round(sum(vals) / len(vals), 2) if vals else _round(fallback, 2)


def _atm_straddle(rows, spot):
    if spot is None:
        return None
    strikes = sorted({_num(r.get("strike")) for r in rows if _num(r.get("strike")) is not None})
    if not strikes:
        return None
    strike = min(strikes, key=lambda x: abs(x - spot))
    mids = {}
    for side in ("call", "put"):
        matches = [r for r in rows if str(r.get("type") or "").lower().startswith(side[:1])
                   and abs((_num(r.get("strike")) or 0) - strike) < 0.0001]
        if not matches:
            return None
        r = matches[0]
        bid, ask = _num(r.get("bid")), _num(r.get("ask"))
        if bid is None or ask is None or bid < 0 or ask < 0:
            return None
        mids[side] = (bid + ask) / 2.0
    return _round(mids["call"] + mids["put"], 4)


def _largest_oi(rows, side):
    candidates = [r for r in rows if str(r.get("type") or "").lower().startswith(side[:1])]
    candidates = [(int(_num(r.get("oi"), 0) or 0), _num(r.get("strike"))) for r in candidates]
    candidates = [(oi, strike) for oi, strike in candidates if strike is not None and oi > 0]
    return max(candidates, default=(None, None), key=lambda x: x[0])[1]


def _gex_snapshot(rows, spot, expiry, asof_date):
    if not rows or spot is None:
        return {"flip": None, "net": None}
    try:
        from .spy_strategies import _compute_gex
        ivs = [_num(r.get("iv")) for r in rows if _num(r.get("iv")) is not None and _num(r.get("iv")) > 0]
        if not ivs:
            return {"flip": None, "net": None}
        iv = sum(ivs) / len(ivs)
        if iv <= 3:
            iv *= 100.0
        dte = max(1, (date.fromisoformat(expiry) - date.fromisoformat(asof_date)).days)
        g = _compute_gex(rows, spot, dte, iv)
        return {"flip": _round(g.get("gamma_flip")), "net": _round(g.get("total_gex"))}
    except Exception:
        return {"flip": None, "net": None}


def _skew_25d(rows):
    points = []
    for r in rows:
        delta, iv = _num(r.get("delta")), _num(r.get("iv"))
        if delta is None or iv is None or iv <= 0:
            continue
        if iv <= 3:
            iv *= 100.0
        side = str(r.get("type") or "").lower()
        if side.startswith("p"):
            points.append(("put", abs(delta), iv))
        elif side.startswith("c"):
            points.append(("call", abs(delta), iv))
    if not points:
        return None
    put = min([x for x in points if x[0] == "put"], key=lambda x: abs(x[1] - .25), default=None)
    call = min([x for x in points if x[0] == "call"], key=lambda x: abs(x[1] - .25), default=None)
    return _round(put[2] - call[2]) if put and call else None


def _vix_context(con, symbol, target_date):
    aliases = {
        "SPY": ("^VIX", "VIX"),
        "QQQ": ("^VXN", "VXN"),
        "IWM": ("^RVX", "RVX"),
    }[symbol]
    for alias in aliases:
        rows = _price_rows(con, alias, target_date)
        if rows:
            latest, prior = rows[0], rows[1] if len(rows) > 1 else {}
            return {
                "index": alias,
                "level": _num(latest.get("close")),
                "prior": _num(prior.get("close")),
            }
    return {"index": aliases[0], "level": None, "prior": None}


def _instrument_context(con, symbol, target_date):
    latest, prior, price_rows = _latest_price_snapshot(symbol, target_date, con)
    spot = _num(latest.get("close"))
    prev_close = _num(prior.get("close"))
    expiry = _option_expiry(con, symbol, target_date)
    rows = _option_snapshot(con, symbol, expiry, target_date)
    # Option underlying fields may be stale: never overwrite a usable price reference.
    if spot is None: spot = _spot_from_snapshot(rows, None)
    levels = _price_levels(price_rows, target_date)
    expected_prior=date.fromisoformat(target_date)-timedelta(days=1)
    while not _is_us_trading_day(expected_prior):expected_prior-=timedelta(days=1)
    levels["prior_session_stale"]=levels.get("prior_session_date")!=expected_prior.isoformat()

    if _table_exists(con,"technical_snapshot"):
        try:
            technical=con.execute("SELECT date,ema13,ema50 FROM technical_snapshot WHERE symbol=? AND timeframe='1d' AND date=?",(symbol,levels.get("prior_session_date"))).fetchone()
            if technical:
                levels["ema13"]=_num(technical["ema13"]);levels["ema50"]=_num(technical["ema50"])
        except sqlite3.Error:pass
    for side,key in (("put","put_support"),("call","call_resistance")):
        side_rows=[r for r in rows if str(r.get("type","")).lower().startswith(side[0]) and (_num(r.get("oi")) or 0)>0]
        maximum=max([_num(r.get("oi")) for r in side_rows],default=0)
        near=[r for r in side_rows if spot and _num(r.get("strike")) and abs(float(r["strike"])/spot-1)<=.05 and (float(r["strike"])<spot if side=="put" else float(r["strike"])>spot) and float(r["oi"])>=max(500,.1*maximum)]
        levels[key]=_largest_oi(near,side)
    straddle = _atm_straddle(rows, spot)
    move_pct = (straddle / spot * 100.0) if straddle is not None and spot else None
    gex_today = _gex_snapshot(rows, spot, expiry, target_date) if expiry else {"flip": None, "net": None}
    prior_rows = []
    if expiry:
        # Re-read the prior available date for the same expiry.
        prior_target = str((date.fromisoformat(target_date) - timedelta(days=1)))
        prior_rows = _option_snapshot(con, symbol, expiry, prior_target)
    prior_spot = _num(prior.get("close"))
    prior_gex = _gex_snapshot(prior_rows, prior_spot, expiry, prior_target) if prior_rows and prior_spot else {"flip": None, "net": None}
    vix = _vix_context(con, symbol, target_date)
    levels.update({
        "largest_call_oi_strike": _largest_oi(rows, "call"),
        "largest_put_oi_strike": _largest_oi(rows, "put"),
        "gex_flip": gex_today.get("flip"),
    })
    from ..services.forward_flow_archive import prior as prior_forward
    forward = prior_forward(con,symbol,target_date)
    from ..services.delta_flow_gex_archive import latest as prior_gamma
    gamma = prior_gamma(con,symbol,target_date,target_date,prior=True)
    if forward:
        from ..services.next_session_flow import enrich_oi
        try:
            forward["oi_evidence"] = enrich_oi(DB_PATH,symbol,target_date,forward["day"],forward.get("strikes",[]))
        except Exception:
            forward["oi_evidence"] = {"note":"OI comparison unavailable"}
    from ..services.premarket_positioning import combined
    from zoneinfo import ZoneInfo
    cutoff=datetime.fromisoformat(target_date+"T09:30:00").replace(tzinfo=ZoneInfo("America/New_York"))
    asof=min(cutoff,datetime.now(ZoneInfo("America/New_York"))).isoformat()
    try:
        positioning=combined(con,symbol,target_date,forward,spot,prev_close,asof)
    except Exception:
        positioning={"bias":"unknown","note":"Positioning evidence unavailable"}
    return {
        "positioning_assessment": positioning,
        "prior_forward_gamma": gamma,
        "forward_flow": forward,
        "ticker": symbol,
        "spot": _round(spot),
        "prior_close": _round(prev_close),
        "expiry": expiry,
        "atm_straddle": straddle,
        "implied_move_pct": _round(move_pct),
        "upper_band": _round(spot + straddle) if spot is not None and straddle is not None else None,
        "lower_band": _round(spot - straddle) if spot is not None and straddle is not None else None,
        "levels": levels,
        "gex_today": gex_today.get("net"),
        "gex_prior": prior_gex.get("net"),
        "skew_25d": _skew_25d(rows),
        "volatility": vix,
        "option_snapshot_time": (rows[0].get("fetch_ts") or rows[0].get("date")) if rows else None,
        "spot_source": latest.get("spot_source") or "prior completed close",
        "spot_time": latest.get("spot_time") or latest.get("date"),
        "source_note": "Reference and option quote timestamps may differ; straddle bands are indicative, not a forecast.",
    }


def _nearest_levels(item):
    spot = _num(item.get("spot"))
    if spot is None:
        return []
    levels = item.get("levels") or {}
    names = (
        ("Prior day high", "prior_day_high"),
        ("Prior day low", "prior_day_low"),
        ("Prior day close", "prior_day_close"),
        ("Overnight high", "overnight_high"),
        ("Overnight low", "overnight_low"),
        ("Prior week high", "prior_week_high"),
        ("Prior week low", "prior_week_low"),
        ("Largest call OI", "largest_call_oi_strike"),
        ("Largest put OI", "largest_put_oi_strike"),
        ("GEX flip", "gex_flip"),
    )
    out = []
    for label, key in names:
        price = _num(levels.get(key))
        if price is not None:
            out.append({
                "label": label, "price": _round(price),
                "distance_pct": _round(abs(price - spot) / spot * 100.0),
            })
    return sorted(out, key=lambda x: (x["distance_pct"], x["label"]))[:3]


def _trend(today, prior):
    a, b = _num(today), _num(prior)
    if a is None or b is None:
        return "not provided"
    if abs(a - b) < 1e-9:
        return "flat"
    return "rose" if a > b else "fell"


def _plan_markdown(payload):
    d = payload["date"]
    events = payload.get("events") or []
    items = payload.get("instruments") or []
    changes = []
    for x in items:
        changes.append((x.get("ticker"), _pct(x.get("spot"), x.get("prior_close"))))
    valid_changes = [(s, c) for s, c in changes if c is not None]
    signs = {1 if c > 0 else -1 if c < 0 else 0 for _, c in valid_changes}
    agreement = "yes" if len(valid_changes) == 3 and len(signs) == 1 else "divergence"
    leader = max(valid_changes, key=lambda x: x[1])[0] if valid_changes else "not provided"
    laggard = min(valid_changes, key=lambda x: x[1])[0] if valid_changes else "not provided"

    lines = [f"# Pre-Market Context Plan — {d}", "",
             "> Context and journaling document only. It does not generate trade recommendations or POP.",
             ""]
    if payload.get('sector_brief'):
        from ..services.ema_market_context import brief_lines
        lines += ['## Sector rotation and watchlist',*brief_lines(payload['sector_brief']),'']
    lines += ["## 1. Event calendar"]
    if events:
        for e in events:
            lines.append(f"- {e.get('time') or 'not provided'} — {e.get('name') or 'not provided'} — impact: {e.get('impact') or 'not provided'}")
    else:
        lines.append("- No events were entered. Check the economic/company calendar before the open.")
    lines.append("")
    lines.append("## 2. Expected range")
    for x in items:
        lines.append(f"- **{x.get('ticker')}**: implied move {_fmt(x.get('implied_move_pct'))}%; upper {_fmt(x.get('upper_band'))}; lower {_fmt(x.get('lower_band'))}.")
    lines.append("")
    lines.append("## 3. Nearest levels")
    for x in items:
        near = _nearest_levels(x)
        text = ", ".join(f"{n['label']} {_fmt(n['price'])} ({_fmt(n['distance_pct'])}%)" for n in near) or "not provided"
        lines.append(f"- **{x.get('ticker')}**: {text}")
    lines.append("")
    lines.append("## 4. Volatility backdrop")
    for x in items:
        v = x.get("volatility") or {}
        chg = _pct(v.get("level"), v.get("prior"))
        lines.append(f"- **{x.get('ticker')} / {v.get('index') or 'not provided'}**: level {_fmt(v.get('level'))}; change {_fmt(chg)}%.")
    lines.append("")
    lines.append("## 5. Cross-market agreement")
    for ticker, change in changes:
        lines.append(f"- **{ticker}**: {_fmt(change)}% versus prior close.")
    lines.append(f"- Agreement: **{agreement}**; leader: **{leader}**; laggard: **{laggard}**.")
    lines.append("")
    lines.append("## 6. Positioning context")
    for x in items:
        net, prior_net = _num(x.get("gex_today")), _num(x.get("gex_prior"))
        regime = "positive" if net is not None and net > 0 else "negative" if net is not None else "not provided"
        lines.append(f"- **{x.get('ticker')}**: net GEX {_fmt(net)} ({regime}); trend {_trend(net, prior_net)}; 25Δ put-call skew {_fmt(x.get('skew_25d'))}. Context only.")
    lines.append("")
    lines.append("## 6a. Prior forward flow (observed, not dealer inventory)")
    for x in items:
        f=x.get("forward_flow") or {}
        q=f.get("summary") or {}
        lines.append(f"- **{x.get('ticker')}**: {q.get('read','not collected')}; net delta {_fmt(q.get('net_delta'))}; classified volume coverage {_fmt(q.get('coverage'))} (fraction); source session {f.get('day','not provided')}.")
    lines.append("")
    lines.append("## 6b. Prior forward gamma and subsequent OI evidence")
    for x in items:
        g=x.get("prior_forward_gamma") or {}
        f=x.get("forward_flow") or {}
        evidence=f.get("oi_evidence") or {}
        lines.append(f"- **{x.get('ticker')}**: gamma snapshot {g.get('captured_at','not collected')}; net GEX {_fmt(g.get('net_gex'))}; flip {_fmt(g.get('gamma_flip'))}; quality {g.get('gex_quality','unknown')}.")
        for side, walls in (g.get("walls") or {}).items():
            for wall in walls:
                lines.append(f"  - {side} gamma strike {_fmt(wall.get('strike'))}: {_fmt(wall.get(side))} dollars per 1% move.")
        lines.append(f"  - OI comparison: {evidence.get('baseline_fetch','unavailable')} to {evidence.get('later_fetch','unavailable')}; {evidence.get('note','not available')}.")
        ranked=sorted((r for r in f.get("strikes",[]) if r.get("oi_change") is not None),key=lambda r:abs(r["oi_change"]),reverse=True)[:4]
        for r in ranked:
            lines.append(f"  - {r['kind']} {r['strike']}: OI change {r['oi_change']}; observed signed delta {_fmt(r.get('delta'))}.")
    lines.append("")
    lines.append("## 6c. Expected direction and conditional opening plan")
    for x in items:
        p=x.get("positioning_assessment") or {}
        lines.append(f"- **{x['ticker']}**: {p.get('bias','unknown')}; {p.get('confidence','insufficient evidence')}; prior flow {_fmt(p.get('net'))}; coverage {_fmt(p.get('coverage'))}.")
        lines.append(f"  - {p.get('note','No qualified evidence')}")
        for r in p.get("findings",[])[:5]:
            lines.append(f"  - {r['kind']} {r['strike']}: OI change {r['change']}; retention {_fmt(r['retention'])}; {r['hypothesis']} (publication interval unverified).")
        levels=x.get("levels") or {}
        lines.append(f"  - Bullish scenario: reclaim and hold prior high {_fmt(levels.get('prior_day_high'))} with positive live flow; bearish scenario: break prior low {_fmt(levels.get('prior_day_low'))} with negative live flow. Otherwise wait.")
        w=p.get("weekly") or {}
        lines.append(f"  - Weekly: {w.get('bias','unknown')}; {p.get('weekly_alignment','unavailable')}.")
        for horizon,assessment in (("Next session",p),("Weekly",w)):
            for r in assessment.get("findings",[])[:3]:
                stress=r.get("stress") or {}
                if stress:
                    lines.append(f"  - {horizon} {r['kind']} {r['strike']}: premium change {_fmt(stress.get('premium_change_pct'))}%; residual {_fmt(stress.get('residual'))}; {stress.get('read')}.")
            for roll in assessment.get("rolls",[])[:2]:
                lines.append(f"  - {horizon}: {roll['hypothesis']} {roll['kind']} {roll['from']} to {roll['to']}; unlinked trades, timing unverified.")
        lines.append("  - Likelihood: not calibrated; no numerical probability.")
    lines.append("")
    lines.append("## 6d. Competing positioning hypotheses")
    from ..services.positioning_autopilot import hypotheses
    for x in items:
        p=x.get("positioning_assessment") or {}
        lines.append(f"- {x['ticker']}: monitor whether prior positioning is supported or contradicted by opening price and live flow.")
        for h in hypotheses(p)[:4]:
            lines.append(f"  - {h['horizon']} put {h['strike']}: {h['hypothesis']}; retention {_fmt(h['retention'])}; unverified.")
    lines.append("")
    lines.append("## 7. Scenarios")
    for i in range(1, 4):
        lines += [f"### Scenario {i}", "- Setup condition: ", "- Trigger to act: ", "- Invalidation level: ", "- Target zone: ", ""]
    lines.append("## 8. Rules")
    lines += ["- Maximum risk per trade: ", "- Maximum daily loss: ", "- Instrument choice: ", ""]
    lines.append("## 9. Decision")
    lines += ["- [ ] Trade with the scenarios", "- [ ] Stand aside", ""]
    lines.append("## 10. Review")
    lines += ["- Scenario that played out: ", "- Did levels hold or break: ", "- Realized range versus implied move: ", "- What to change: ", ""]
    return "\n".join(lines)


def _ensure_plan_tables(con):
    con.execute("""
        CREATE TABLE IF NOT EXISTS premarket_plans (
            plan_date TEXT PRIMARY KEY,
            payload_json TEXT NOT NULL,
            markdown TEXT NOT NULL,
            telegram_status TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        )
    """)
    con.execute("""
        CREATE TABLE IF NOT EXISTS premarket_daily_log (
            plan_date TEXT NOT NULL,
            ticker TEXT NOT NULL,
            spot_price REAL,
            implied_move_percent REAL,
            net_gex_today REAL,
            net_gex_prior REAL,
            percent_change_prior_close REAL,
            outcome TEXT DEFAULT '',
            PRIMARY KEY(plan_date, ticker)
        )
    """)
    con.commit()


def _write_csv_log(payload):
    PLAN_DIR.mkdir(parents=True, exist_ok=True)
    rows = []
    if LOG_PATH.exists():
        with LOG_PATH.open("r", newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    by_key = {(r.get("date"), r.get("ticker")): r for r in rows}
    for x in payload.get("instruments") or []:
        key = (payload["date"], x.get("ticker"))
        prior = by_key.get(key, {})
        by_key[key] = {
            "date": payload["date"],
            "ticker": x.get("ticker") or "",
            "spot price": "" if _num(x.get("spot")) is None else _num(x.get("spot")),
            "implied move percent": "" if _num(x.get("implied_move_pct")) is None else _num(x.get("implied_move_pct")),
            "net GEX today": "" if _num(x.get("gex_today")) is None else _num(x.get("gex_today")),
            "net GEX prior": "" if _num(x.get("gex_prior")) is None else _num(x.get("gex_prior")),
            "percent change versus prior close": "" if _pct(x.get("spot"), x.get("prior_close")) is None else _pct(x.get("spot"), x.get("prior_close")),
            "outcome": prior.get("outcome", ""),
        }
    fieldnames = ["date", "ticker", "spot price", "implied move percent", "net GEX today", "net GEX prior", "percent change versus prior close", "outcome"]
    with LOG_PATH.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(sorted(by_key.values(), key=lambda r: (r.get("date", ""), r.get("ticker", ""))))


def _telegram_summary(payload):
    from ..services.premarket_action_plan import telegram
    return telegram(payload)


def _telegram(markdown):
    try:
        from ..services.telegram_alerts import send_telegram_message, telegram_configured
        if not telegram_configured():
            return {"ok": False, "status": "not configured"}
        chunks = [markdown[i:i+3800] for i in range(0, len(markdown), 3800)] or [""]
        sent = 0
        for chunk in chunks:
            result = send_telegram_message(chunk)
            if not result.get("ok"):
                return {"ok": False, "status": str(result.get("error") or "send failed")}
            sent += 1
        return {"ok": True, "status": f"sent {sent} Telegram message(s)"}
    except Exception as exc:
        return {"ok": False, "status": str(exc)[:160]}


def _normalise_payload(body):
    d = _date(body.get("date"))
    events = []
    for e in body.get("events") or []:
        if not isinstance(e, dict):
            continue
        events.append({"time": str(e.get("time") or ""), "name": str(e.get("name") or ""), "impact": str(e.get("impact") or "")})
    instruments = []
    auto = {} if body.get("context_loaded") and all(t in {str(x.get("ticker","")).upper() for x in body.get("instruments",[]) if isinstance(x,dict)} for t in TICKERS) else _context(d)
    supplied = {str(x.get("ticker") or "").upper(): x for x in body.get("instruments") or [] if isinstance(x, dict)}
    for ticker in TICKERS:
        item = dict(auto.get(ticker) or {"ticker": ticker})
        item.update(supplied.get(ticker) or {})
        item["ticker"] = ticker
        instruments.append(item)
    payload={"date": d, "events": events, "instruments": instruments}
    try:
        from ..services.ema_market_context import build_brief
        payload['sector_brief']=build_brief(d,refresh=False)
    except Exception as exc:payload['sector_brief']={'partial':True,'notes':[str(exc)[:150]]}
    return payload


def _save_payload(payload):
    from ..services.premarket_action_plan import build
    for item in payload.get("instruments") or []:item["action_plan"]=build(item)
    markdown = _plan_markdown(payload)
    now = datetime.now().isoformat(timespec="seconds")
    PLAN_DIR.mkdir(parents=True, exist_ok=True)
    path = PLAN_DIR / f"premarket-plan-{payload['date']}.md"
    path.write_text(markdown, encoding="utf-8")
    _write_csv_log(payload)
    telegram = _telegram(_telegram_summary(payload))
    con = _connect()
    try:
        _ensure_plan_tables(con)
        from ..services.premarket_positioning import save_and_grade
        save_and_grade(con,payload,now)
        con.execute(
            "INSERT INTO premarket_plans(plan_date,payload_json,markdown,telegram_status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?) ON CONFLICT(plan_date) DO UPDATE SET payload_json=excluded.payload_json, "
            "markdown=excluded.markdown, telegram_status=excluded.telegram_status, updated_at=excluded.updated_at",
            (payload["date"], json.dumps(payload, default=str), markdown, telegram.get("status"), now, now),
        )
        for x in payload["instruments"]:
            con.execute(
                "INSERT INTO premarket_daily_log(plan_date,ticker,spot_price,implied_move_percent,net_gex_today,net_gex_prior,percent_change_prior_close,outcome) "
                "VALUES(?,?,?,?,?,?,?,COALESCE((SELECT outcome FROM premarket_daily_log WHERE plan_date=? AND ticker=?),'')) "
                "ON CONFLICT(plan_date,ticker) DO UPDATE SET spot_price=excluded.spot_price, implied_move_percent=excluded.implied_move_percent, "
                "net_gex_today=excluded.net_gex_today, net_gex_prior=excluded.net_gex_prior, percent_change_prior_close=excluded.percent_change_prior_close",
                (payload["date"], x["ticker"], _num(x.get("spot")), _num(x.get("implied_move_pct")), _num(x.get("gex_today")), _num(x.get("gex_prior")), _pct(x.get("spot"), x.get("prior_close")), payload["date"], x["ticker"]),
            )
        con.commit()
    finally:
        con.close()
    return {"markdown": markdown, "path": str(path), "telegram": telegram}


def _context(target_date):
    import time
    con = sqlite3.connect(Path(DB_PATH).resolve().as_uri()+"?mode=ro",uri=True,timeout=3)
    con.row_factory=sqlite3.Row
    deadline=time.monotonic()+15
    con.set_progress_handler(lambda: int(time.monotonic()>deadline),10000)
    try:
        out = {}
        for ticker in TICKERS:
            out[ticker] = _instrument_context(con, ticker, target_date)
        return out
    finally:
        con.close()


def run_scheduled_premarket_plan():
    """Generate the daily 09:30 America/New_York context plan.

    Events are intentionally not invented. If a same-day plan was already
    saved manually, retain its event entries while refreshing market context.
    """
    target = _new_york_today()
    if not _is_us_trading_day(target):
        return {"ok": True, "skipped": True, "reason": "not an NYSE trading day", "date": target.isoformat()}
    plan_date = target.isoformat()
    body = {"date": plan_date, "events": []}
    con = _connect()
    try:
        if _table_exists(con, "premarket_plans"):
            row = con.execute("SELECT payload_json FROM premarket_plans WHERE plan_date=?", (plan_date,)).fetchone()
            if row and row[0]:
                try:
                    prior = json.loads(row[0])
                    body["events"] = prior.get("events") or []
                except Exception:
                    pass
    finally:
        con.close()
    payload=_normalise_payload(body)
    try:
        from ..services.ema_market_context import build_brief
        payload['sector_brief']=build_brief(plan_date,refresh=True)
    except Exception as exc:payload['sector_brief']={'partial':True,'notes':[str(exc)[:150]]}
    result = _save_payload(payload)
    return {"ok": True, "skipped": False, "date": plan_date, "path": result["path"], "telegram": result["telegram"]}


@premarket_plan_bp.route("/")
def page():
    return render_template_string(PAGE)


@premarket_plan_bp.route("/api/context")
def api_context():
    target = _date(request.args.get("date") or date.today().isoformat())
    try:
        return jsonify({"ok": True, "date": target, "instruments": list(_context(target).values())})
    except sqlite3.OperationalError as exc:
        return jsonify({"ok":False,"error":"Context database read failed: "+str(exc)}),503


@premarket_plan_bp.route("/api/save", methods=["POST"])
def api_save():
    body = request.get_json(silent=True) or {}
    try:
        result = _save_payload(_normalise_payload(body))
        return jsonify({"ok": True, **result})
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)[:400]}), 500


@premarket_plan_bp.route("/api/plans")
def api_plans():
    con = _connect()
    try:
        _ensure_plan_tables(con)
        rows = con.execute("SELECT plan_date,telegram_status,updated_at FROM premarket_plans ORDER BY plan_date DESC LIMIT 60").fetchall()
        return jsonify({"ok": True, "plans": [dict(r) for r in rows]})
    finally:
        con.close()


@premarket_plan_bp.route("/api/outcome", methods=["POST"])
def api_outcome():
    body = request.get_json(silent=True) or {}
    plan_date = _date(body.get("date"))
    ticker = str(body.get("ticker") or "").upper().strip()
    outcome = str(body.get("outcome") or "").strip()
    if ticker not in TICKERS:
        return jsonify({"ok": False, "error": "Ticker must be SPY, QQQ, or IWM."}), 400
    con = _connect()
    try:
        _ensure_plan_tables(con)
        con.execute(
            "UPDATE premarket_daily_log SET outcome=? WHERE plan_date=? AND ticker=?",
            (outcome, plan_date, ticker),
        )
        con.commit()
    finally:
        con.close()
    if LOG_PATH.exists():
        rows = []
        with LOG_PATH.open("r", newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        for row in rows:
            if row.get("date") == plan_date and row.get("ticker") == ticker:
                row["outcome"] = outcome
        fieldnames = ["date", "ticker", "spot price", "implied move percent", "net GEX today", "net GEX prior", "percent change versus prior close", "outcome"]
        with LOG_PATH.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)
    return jsonify({"ok": True, "date": plan_date, "ticker": ticker, "outcome": outcome})


@premarket_plan_bp.route("/api/plans/<plan_date>")
def api_plan(plan_date):
    con = _connect()
    try:
        _ensure_plan_tables(con)
        row = con.execute("SELECT * FROM premarket_plans WHERE plan_date=?", (_date(plan_date),)).fetchone()
        if not row:
            return jsonify({"ok": False, "error": "Plan not found"}), 404
        data = dict(row)
        data["payload"] = json.loads(data.pop("payload_json") or "{}")
        return jsonify({"ok": True, **data})
    finally:
        con.close()


PAGE = r"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Pre-Market Context Plan</title><link rel="stylesheet" href="/static/style.css">
<style>
body{max-width:1500px;margin:0 auto;padding:20px}.top{display:flex;justify-content:space-between;gap:15px;align-items:center}.muted{color:var(--muted,#94a3b8)}.grid{display:grid;grid-template-columns:repeat(3,minmax(280px,1fr));gap:14px}.card{background:var(--card,#111827);border:1px solid var(--border,#334155);border-radius:10px;padding:15px;margin:14px 0}.field-grid{display:grid;grid-template-columns:repeat(4,minmax(120px,1fr));gap:8px}.field-grid label{display:grid;gap:3px;color:var(--muted,#94a3b8);font-size:12px}.field-grid input{width:100%;box-sizing:border-box}.section-title{font-size:16px;font-weight:700;margin:4px 0 10px}.badge{display:inline-block;padding:3px 7px;border-radius:999px;background:#24324a;font-size:11px}.event{display:grid;grid-template-columns:100px 1fr 120px;gap:8px;margin:6px 0}.event input,.event select{width:100%;box-sizing:border-box}.btn{cursor:pointer}.danger{color:#fb7185}.output{white-space:pre-wrap;background:#0b1220;padding:14px;border-radius:8px;max-height:520px;overflow:auto;font:12px ui-monospace,monospace}.not-provided{color:#fbbf24}.row-actions{display:flex;gap:8px;flex-wrap:wrap}.small{font-size:11px}@media(max-width:900px){.grid{grid-template-columns:1fr}.field-grid{grid-template-columns:repeat(2,minmax(120px,1fr))}}
</style></head><body>
<div class="top"><div><h1>Pre-Market Context Plan</h1><p class="muted">SPY · QQQ · IWM — context and journaling only; no trade recommendations or POP.</p></div><a class="btn btn-ghost" href="/premarket-plan/autopilot">Autopilot Control Center</a><a class="btn btn-ghost" href="/">← OI Dashboard</a></div>
<div class="card"><div class="row-actions"><label>Date <input id="planDate" type="date"></label><button class="btn btn-primary" id="load">Load stored inputs</button><button class="btn btn-primary" id="save">Generate & save plan</button></div><p id="status" class="muted small"></p></div>
<div class="card"><div class="section-title">1. Event calendar</div><p class="muted small">Enter events manually; blank means check the calendar.</p><div id="events"></div><button class="btn btn-ghost" id="addEvent">+ Add event</button></div>
<div id="cards" class="grid"></div>
<div class="card"><div class="section-title">Plan preview</div><div id="preview" class="output">Load context to begin.</div></div>
<script>
const T=['SPY','QQQ','IWM'], $=id=>document.getElementById(id);
let instruments={}, events=[],loaded=false;
function esc(v){return String(v==null?'':v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function val(v){return v==null?'':v;}
function renderEvents(){ $('events').innerHTML=events.map((e,i)=>'<div class="event"><input data-e="'+i+'" data-k="time" value="'+esc(e.time)+'" placeholder="09:30"><input data-e="'+i+'" data-k="name" value="'+esc(e.name)+'" placeholder="Event name"><select data-e="'+i+'" data-k="impact"><option '+(e.impact==='high'?'selected':'')+'>high</option><option '+(e.impact==='medium'?'selected':'')+'>medium</option><option '+(e.impact==='low'?'selected':'')+'>low</option></select><button class="btn btn-ghost danger" data-remove="'+i+'">Remove</button></div>').join('')||'<span class="muted">No events entered.</span>'; document.querySelectorAll('[data-e]').forEach(x=>x.oninput=()=>events[+x.dataset.e][x.dataset.k]=x.value); document.querySelectorAll('[data-remove]').forEach(x=>x.onclick=()=>{events.splice(+x.dataset.remove,1);renderEvents();});}
function fields(x){return [['spot','Spot price'],['prior_close','Prior session close'],['atm_straddle','ATM straddle'],['levels.prior_day_high','Prior day high'],['levels.prior_day_low','Prior day low'],['levels.prior_day_close','Prior day close'],['levels.overnight_high','Overnight high'],['levels.overnight_low','Overnight low'],['levels.prior_week_high','Prior week high'],['levels.prior_week_low','Prior week low'],['levels.largest_call_oi_strike','Largest call OI strike'],['levels.largest_put_oi_strike','Largest put OI strike'],['levels.gex_flip','GEX flip'],['gex_today','Net GEX today'],['gex_prior','Net GEX prior'],['skew_25d','25Δ put-call skew'],['volatility.level','Volatility index level'],['volatility.prior','Volatility prior close']].map(p=>{let o=x,k=p[0].split('.');for(const z of k)o=o&&o[z];return '<label>'+p[1]+'<input type="number" step="0.0001" data-t="'+x.ticker+'" data-path="'+p[0]+'" value="'+val(o)+'"></label>';}).join('');}
function renderCards(){ $('cards').innerHTML=T.map(t=>{let x=instruments[t]||(instruments[t]={ticker:t,volatility:{}});return '<div class="card"><div class="section-title">'+t+' <span class="badge">'+esc(x.expiry||'expiry not provided')+'</span></div><div class="field-grid">'+fields(x)+'</div><p class="muted small">'+esc(x.source_note||'Stored tables only; missing fields are not provided.')+'</p></div>';}).join(''); document.querySelectorAll('[data-path]').forEach(el=>el.oninput=()=>{let x=instruments[el.dataset.t],o=x,parts=el.dataset.path.split('.');for(let i=0;i<parts.length-1;i++)o=o[parts[i]]||(o[parts[i]]={});o[parts.at(-1)]=el.value===''?null:Number(el.value);});}
function setStatus(s){$('status').textContent=s;}
async function loadContext(){ $('load').disabled=true;setStatus('Loading stored context…');try{let d=await fetch('/premarket-plan/api/context?date='+encodeURIComponent($('planDate').value)).then(r=>r.json());if(!d.ok){setStatus(d.error||'Could not load context');return;}instruments={};loaded=true;(d.instruments||[]).forEach(x=>instruments[x.ticker]=x);renderCards();setStatus('Loaded stored context. Review and complete missing fields; no values are estimated.');}catch(e){setStatus('Context load failed: '+e.message);}finally{$('load').disabled=false;}}
$('addEvent').onclick=()=>{events.push({time:'',name:'',impact:'medium'});renderEvents();};
$('load').onclick=loadContext;
$('save').onclick=async()=>{setStatus('Writing plan and CSV log…');let d=await fetch('/premarket-plan/api/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({date:$('planDate').value,events,instruments:Object.values(instruments),context_loaded:loaded})}).then(r=>r.json());if(!d.ok){setStatus(d.error||'Save failed');return;}$('preview').textContent=d.markdown||'';setStatus('Saved '+d.path+'; '+(d.telegram&&d.telegram.status||'Telegram not sent'));};
$('planDate').value=new Date().toISOString().slice(0,10);renderEvents();renderCards();setStatus('Click Load stored inputs to retrieve context.');
</script></body></html>"""


@premarket_plan_bp.route("/api/autopilot")
def api_autopilot():
    from ..services.positioning_autopilot import history, autopsy
    from ..services.job_registry import is_enabled
    day=_new_york_today().isoformat()
    return jsonify({**history(),"day":day,"enabled":is_enabled("positioning_autopilot"),"autopsy":autopsy(day)})


@premarket_plan_bp.route("/autopilot")
def autopilot_page():
    from ..services.autopilot_ui import PAGE
    return render_template_string(PAGE)


@premarket_plan_bp.route("/api/intelligence-lab")
def intelligence_lab_report():
    from ..services.intelligence_lab import report
    return jsonify(report())

@premarket_plan_bp.route("/api/intelligence-lab/export")
def intelligence_lab_export():
    from ..services.intelligence_lab import report
    from flask import Response
    return Response(json.dumps(report(include_rows=True),indent=2),mimetype="application/json",
                    headers={"Content-Disposition":"attachment; filename=optionsdss-research.json"})


@premarket_plan_bp.route("/positional")
def positional_page():
    from ..services.positional_ui import PAGE
    return render_template_string(PAGE)

@premarket_plan_bp.route("/api/positional",methods=["GET","POST"])
def positional_api():
    from ..services.positional_ui import select_watchlist,latest
    if request.method=="GET":return jsonify(latest())
    try:
        return jsonify(select_watchlist(int((request.get_json(silent=True) or {}).get("watchlist_id"))))
    except (ValueError,TypeError) as exc:
        return jsonify(error=str(exc)),400

@premarket_plan_bp.route("/api/positional/watchlists")
def positional_watchlists():
    from ..services.positional_ui import watchlists
    return jsonify(watchlists())

