"""Near-price, strike-level OI buildup scanner.

Read-only on-demand page: finds positive call/put OI buildup near saved spot.
It intentionally does not use Scanner Builder's multi-timeframe price logic.
"""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from typing import Any

from flask import Blueprint, jsonify, render_template_string, request

from ..config import DB_PATH

near_price_oi_bp = Blueprint("near_price_oi", __name__, url_prefix="/near-price-oi")


def _connect():
    con = sqlite3.connect(DB_PATH, timeout=20)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=10000")
    return con


def _number(value, default=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _watchlists():
    with _connect() as con:
        try:
            rows = con.execute(
                """SELECT w.id, w.name, COUNT(ws.id) AS symbols, COALESCE(w.is_default,0) AS is_default
                   FROM watchlists w LEFT JOIN watchlist_symbols ws ON ws.watchlist_id=w.id
                   GROUP BY w.id, w.name, w.is_default
                   ORDER BY is_default DESC, LOWER(w.name)"""
            ).fetchall()
        except sqlite3.OperationalError:
            return []
    return [{"id": row["id"], "name": row["name"], "symbols": row["symbols"],
             "is_default": bool(row["is_default"])} for row in rows]


def _symbols(con, watchlist_id):
    if watchlist_id:
        rows = con.execute(
            "SELECT DISTINCT UPPER(symbol) AS symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol",
            (watchlist_id,),
        ).fetchall()
    else:
        rows = con.execute("SELECT DISTINCT UPPER(symbol) AS symbol FROM watchlist_symbols ORDER BY symbol").fetchall()
    return [str(row["symbol"]) for row in rows if row["symbol"]]


def _near_buildup_batch(con, symbols, min_pct, min_oi, max_distance_pct, lookback_days):
    """One batched read for a whole watchlist; no per-symbol database loop."""
    if not symbols:
        return []
    placeholders = ",".join("?" for _ in symbols)
    # Gather each symbol's dated snapshot stamps once, then choose the latest
    # and the closest saved snapshot at or before the requested lookback.
    stamps = con.execute(
        f"""SELECT UPPER(symbol) AS symbol, date, MAX(fetch_ts) AS stamp
            FROM options_daily_latest WHERE UPPER(symbol) IN ({placeholders})
            GROUP BY UPPER(symbol), date""",
        symbols,
    ).fetchall()
    by_symbol = {}
    for row in stamps:
        if row["date"] and row["stamp"]:
            by_symbol.setdefault(str(row["symbol"]), []).append((str(row["date"])[:10], row["stamp"]))
    selected = {}
    for symbol, rows in by_symbol.items():
        rows.sort()
        latest_date, latest_stamp = rows[-1]
        try:
            target = (date.fromisoformat(latest_date) - timedelta(days=lookback_days)).isoformat()
        except ValueError:
            continue
        older = [item for item in rows if item[0] <= target]
        if older:
            selected[symbol] = (latest_date, latest_stamp, older[-1][0], older[-1][1])
    if not selected:
        return []

    all_stamps = list({item[1] for item in selected.values()} | {item[3] for item in selected.values()})
    stamp_placeholders = ",".join("?" for _ in all_stamps)
    # This is the only chain-row read: retrieve both chosen snapshots for all
    # selected symbols and discard rows that do not match that symbol's stamp.
    rows = con.execute(
        f"""SELECT UPPER(symbol) AS symbol, expiration, LOWER(type) AS side, strike,
                   COALESCE(oi,0) AS oi, COALESCE(underlying,0) AS underlying, fetch_ts
            FROM options_daily_latest
            WHERE UPPER(symbol) IN ({placeholders}) AND fetch_ts IN ({stamp_placeholders})""",
        [*symbols, *all_stamps],
    ).fetchall()

    current, previous = {}, {}
    for row in rows:
        symbol = str(row["symbol"])
        choice = selected.get(symbol)
        if not choice:
            continue
        latest_date, latest_stamp, prior_date, prior_stamp = choice
        stamp = row["fetch_ts"]
        if stamp not in (latest_stamp, prior_stamp):
            continue
        expiry = str(row["expiration"] or "")[:10]
        if not expiry:
            continue
        target_map = current if stamp == latest_stamp else previous
        bucket = target_map.setdefault(symbol, {}).setdefault(expiry, {"spot": [], "oi": {}})
        if stamp == latest_stamp and _number(row["underlying"]) > 0:
            bucket["spot"].append(_number(row["underlying"]))
        side = str(row["side"] or "")
        strike = _number(row["strike"])
        if side in ("call", "put") and strike > 0:
            # Round strikes before matching snapshots so the same listed strike
            # cannot fail validation because of insignificant float representation.
            key = (side, round(strike, 4))
            bucket["oi"][key] = bucket["oi"].get(key, 0.0) + _number(row["oi"])

    results = []
    for symbol, (latest_date, _latest_stamp, prior_date, _prior_stamp) in selected.items():
        chains = current.get(symbol, {})
        # Same near-term-expiry focus as the OI/GEX views; avoid mixing
        # incompatible expiries at a strike.
        valid_expiries = sorted(expiry for expiry in chains if expiry >= latest_date)
        if not valid_expiries:
            continue
        expiry = valid_expiries[0]
        chain = chains[expiry]
        spot_values = chain["spot"]
        spot = sum(spot_values) / len(spot_values) if spot_values else 0.0
        if spot <= 0:
            continue
        old_oi = previous.get(symbol, {}).get(expiry, {}).get("oi", {})
        for (side, strike), now in chain["oi"].items():
            # A buildup percentage is valid only when the prior snapshot contains
            # the exact same expiry/side/strike.  Do not treat a missing contract
            # as prior OI=0; that would manufacture +100% buildup for new rows.
            key = (side, round(strike, 4))
            if key not in old_oi:
                continue
            before = _number(old_oi[key])
            if before <= 0:
                continue
            change = now - before
            # Only positive OI change qualifies as buildup.
            if change <= 0:
                continue
            distance_pct = abs(strike - spot) / spot * 100.0
            if distance_pct > max_distance_pct:
                continue
            change_pct = change / before * 100.0
            if change_pct < min_pct or now < min_oi:
                continue
            results.append({
                "symbol": symbol, "side": side, "expiry": expiry, "spot": round(spot, 2),
                "strike": strike, "distance_pct": round(distance_pct, 2),
                "oi": int(now), "prior_oi": int(before), "change": int(change),
                "change_pct": round(change_pct, 2), "latest_date": latest_date,
                "prior_date": prior_date,
            })
    return results

@near_price_oi_bp.route("/")
def page():
    return render_template_string(PAGE)


@near_price_oi_bp.route("/api/watchlists")
def api_watchlists():
    return jsonify({"watchlists": _watchlists()})


@near_price_oi_bp.route("/api/run")
def api_run():
    try:
        watchlist_id = int(request.args.get("watchlist_id") or 0) or None
        min_pct = max(0.0, min(10000.0, float(request.args.get("min_pct") or 20)))
        min_oi = max(0.0, min(1000000000.0, float(request.args.get("min_oi") or 0)))
        distance_pct = max(0.05, min(25.0, float(request.args.get("distance_pct") or 2)))
        lookback_days = max(1, min(30, int(request.args.get("lookback_days") or 5)))
    except ValueError:
        return jsonify({"ok": False, "error": "Invalid scanner controls."}), 400
    with _connect() as con:
        symbols = _symbols(con, watchlist_id)
        rows = _near_buildup_batch(con, symbols, min_pct, min_oi, distance_pct, lookback_days)
    rows.sort(key=lambda row: (row["distance_pct"], -row["change_pct"], -row["change"]))
    return jsonify({"ok": True, "count": len(rows), "symbols_scanned": len(symbols),
                    "results": rows, "settings": {"min_pct": min_pct, "min_oi": min_oi,
                    "distance_pct": distance_pct, "lookback_days": lookback_days}})


PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8"><title>Near-Price OI Buildup</title>
<link rel="stylesheet" href="/static/style.css">
<style>
body{max-width:1500px;margin:0 auto;padding:18px}.toolbar{display:flex;gap:10px;align-items:end;flex-wrap:wrap;margin:14px 0}.toolbar label{display:grid;gap:5px;font-size:12px}.toolbar input,.toolbar select{min-width:105px}.muted{color:var(--muted)}table{width:100%;border-collapse:collapse;font-size:13px}th,td{padding:8px;border-bottom:1px solid var(--border);text-align:right}th{text-align:right;color:var(--muted)}th:first-child,td:first-child{text-align:left}.call{color:#60a5fa;font-weight:700}.put{color:#fb7185;font-weight:700}.positive{color:#86efac}
</style></head><body>
<div style="display:flex;justify-content:space-between;align-items:center;gap:12px"><div><h1 style="margin:0">Near-Price OI Buildup</h1><p class="muted">Saved strike-level OI only — no multi-timeframe price logic. Finds positive buildup near current saved spot only when prior OI exists for the exact expiry, side, and strike.</p></div><a class="btn btn-ghost" href="/">← OI Viewer</a></div>
<div class="card" style="padding:14px"><div class="toolbar">
<label>Watchlist<select id="watchlist"></select></label>
<label>Minimum OI buildup %<input id="minPct" type="number" value="20" min="0" step="5"></label>
<label>Minimum current OI<input id="minOi" type="number" value="0" min="0" step="1000"></label>
<label>Within spot %<input id="distancePct" type="number" value="2" min="0.05" step="0.25"></label>
<label>Lookback days<input id="lookbackDays" type="number" value="5" min="1" max="30"></label>
<button class="btn btn-primary" id="run">Run scanner</button></div>
<div id="status" class="muted">Load a watchlist and run the scanner.</div></div>
<div class="card" style="padding:14px;margin-top:14px;overflow:auto"><div class="toolbar" style="margin-top:0"><label>Show side<select id="sideFilter"><option value="both">Both calls and puts</option><option value="call">Calls only</option><option value="put">Puts only</option></select></label></div><table><thead><tr><th data-sort="symbol">Symbol ↕</th><th data-sort="side">Side ↕</th><th data-sort="expiry">Expiry ↕</th><th>Spot</th><th>Strike</th><th>Distance</th><th>OI Δ</th><th>OI Δ%</th><th>Prior OI</th><th>Current OI</th><th>Window</th></tr></thead><tbody id="rows"><tr><td colspan="11" class="muted">No scan run yet.</td></tr></tbody></table></div>
<script>
const $=id=>document.getElementById(id), n=v=>Number(v||0).toLocaleString();
let scanRows=[],sortKey='symbol',sortAsc=true;
function renderRows(){const side=$('sideFilter').value;const rows=scanRows.filter(r=>side==='both'||r.side===side).sort((a,b)=>{let av=a[sortKey],bv=b[sortKey];if(sortKey==='symbol'||sortKey==='side'||sortKey==='expiry'){av=String(av);bv=String(bv);return (sortAsc?1:-1)*av.localeCompare(bv)}return (sortAsc?1:-1)*(Number(av)-Number(bv))});$('rows').innerHTML=rows.length?rows.map(r=>'<tr><td>'+r.symbol+'</td><td class="'+r.side+'">'+r.side.toUpperCase()+'</td><td>'+r.expiry+'</td><td>'+r.spot.toFixed(2)+'</td><td>'+r.strike.toFixed(2)+'</td><td>'+r.distance_pct.toFixed(2)+'%</td><td class="positive">+'+n(r.change)+'</td><td class="positive">+'+r.change_pct.toFixed(1)+'%</td><td>'+n(r.prior_oi)+'</td><td>'+n(r.oi)+'</td><td>'+r.prior_date+' → '+r.latest_date+'</td></tr>').join(''):'<tr><td colspan="11" class="muted">No matching '+(side==='both'?'call or put':side)+' buildup to display.</td></tr>'}
async function loadWatchlists(){const d=await fetch('/near-price-oi/api/watchlists').then(r=>r.json());$('watchlist').innerHTML=(d.watchlists||[]).map(x=>'<option value="'+x.id+'" '+(x.is_default?'selected':'')+'>'+x.name+' ('+x.symbols+')</option>').join('')||'<option value="">All available symbols</option>'}
$('run').onclick=async()=>{const q=new URLSearchParams({watchlist_id:$('watchlist').value,min_pct:$('minPct').value,min_oi:$('minOi').value,distance_pct:$('distancePct').value,lookback_days:$('lookbackDays').value});$('status').textContent='Scanning saved OI…';const d=await fetch('/near-price-oi/api/run?'+q).then(r=>r.json());if(!d.ok){$('status').textContent=d.error||'Scanner failed.';return}scanRows=d.results||[];$('status').textContent=d.count+' candidates from '+d.symbols_scanned+' symbols. Minimum +'+d.settings.min_pct+'% OI build, current OI ≥ '+n(d.settings.min_oi)+', within '+d.settings.distance_pct+'% of saved spot.';renderRows()};
$('sideFilter').onchange=renderRows;document.querySelectorAll('th[data-sort]').forEach(th=>th.onclick=()=>{const key=th.dataset.sort;sortAsc=key===sortKey?!sortAsc:true;sortKey=key;renderRows()});loadWatchlists();
</script></body></html>"""

