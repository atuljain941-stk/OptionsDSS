"""Daily expiry OI summaries, distinct from intraday fetch timestamp positioning."""
from . import analytics_cache as ac

def raw_daily_expiry_rows(con, symbol, expiry):
    """
    Latest OI snapshot for one expiration, enriched with day-over-day OI change.

    The GEX plan needs both total/current OI and fresh OI build.  The options
    table stores snapshots by date, so we compare the latest snapshot with the
    prior available snapshot for the same symbol/expiry/strike/type.  If the
    prior snapshot is missing, oi_change is 0 rather than raising.

    Walks back past any prior date whose full per-strike OI snapshot is
    IDENTICAL to the latest one (not just adjacent-by-date), instead of
    blindly diffing against whatever the second-most-recent date happens
    to be. This ports the exact fix /api/oi_change (OI Viewer) already
    had for the same underlying problem -- when a day's fetch doesn't
    actually pull fresh OI (a quote-only/failed fetch that re-stores
    yesterday's numbers under today's date), blindly comparing the two
    most recent dates produces an all-zero diff for every strike even
    though real data exists further back. Wall Term Structure was
    hitting exactly this: OI Viewer's own duplicate-skip logic already
    handled it there, this function just never had the same fix.
    """
    if not expiry:
        return []
    dates = con.execute(
        "SELECT DISTINCT date FROM options WHERE symbol=? AND expiration=? ORDER BY date DESC LIMIT 15",
        (symbol, expiry),
    ).fetchall()
    if not dates:
        return []
    date_list = [r["date"] for r in dates]
    latest_date = date_list[0]

    def _fetch(dt):
        return con.execute("""
            SELECT type, strike, SUM(oi) AS oi, SUM(volume) AS vol
            FROM options WHERE symbol=? AND expiration=? AND date=?
            GROUP BY type, strike
        """, (symbol, expiry, dt)).fetchall()

    def _signature(rows):
        pairs = []
        for r in rows:
            try:
                pairs.append((str(r["type"]).lower(), round(float(r["strike"]), 4), int(r["oi"] or 0)))
            except Exception:
                continue
        return tuple(sorted(pairs))

    latest_rows_raw = _fetch(latest_date)
    latest_sig = _signature(latest_rows_raw)

    prev_date = None
    prev_map = {}
    for candidate_date in date_list[1:]:
        candidate_rows = _fetch(candidate_date)
        if _signature(candidate_rows) == latest_sig:
            continue  # identical snapshot -- not a real second data point, keep walking back
        prev_date = candidate_date
        for r in candidate_rows:
            try:
                prev_map[(str(r["type"]).lower(), float(r["strike"]))] = int(r["oi"] or 0)
            except Exception:
                pass
        break


    latest_rows = [r for r in latest_rows_raw if (r["oi"] or 0) > 0]
    out = []
    for r in latest_rows:
        d = dict(r)
        try:
            typ = str(d.get("type") or "").lower()
            strike = float(d.get("strike") or 0)
            oi_now = int(d.get("oi") or 0)
            oi_prev = int(prev_map.get((typ, strike), 0)) if prev_map else 0
            oi_chg = oi_now - oi_prev if prev_map else 0
            d["type"] = typ
            d["strike"] = strike
            d["oi"] = oi_now
            d["vol"] = int(d.get("vol") or 0)
            d["oi_change"] = oi_chg
            d["oi_change_pct"] = round(oi_chg / max(1, oi_prev) * 100, 2) if oi_prev else None
            d["date"] = latest_date
            d["prev_date"] = prev_date
            d["prev_oi"] = oi_prev
        except Exception:
            d.setdefault("oi_change", 0)
            d.setdefault("oi_change_pct", None)
        out.append(d)
    out.sort(key=lambda d: (d.get("strike") or 0, d.get("type") or ""))
    return out


def daily_expiry_rows(con,symbol,expiry,compute=False):
    if not expiry:return []
    hit=ac.read("daily_expiry", [symbol], expiry, con)
    if symbol in hit:return hit[symbol]
    revision=ac.source_version(con,symbol)
    rows=raw_daily_expiry_rows(con,symbol,expiry)
    if compute:
        ac.write("daily_expiry",{symbol:rows},expiry,{symbol:revision},con)
    return rows
