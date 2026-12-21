"""Daily expiry OI summaries, distinct from intraday fetch timestamp positioning."""
from . import analytics_cache as ac
from .market_clock import market_today

def raw_daily_expiry_rows(con, symbol, expiry):
    """Latest canonical OI and observed contract IV, versus the prior saved date.

    Identical consecutive OI snapshots produce zero change. The prior date is
    disclosed; no older non-identical day is relabeled as a daily change.
    """
    if not expiry:
        return []
    dates = con.execute(
        "SELECT DISTINCT date FROM options_daily_latest WHERE symbol=? AND expiration=? AND date<=? ORDER BY date DESC LIMIT 2",
        (symbol, expiry, market_today().isoformat()),
    ).fetchall()
    if not dates:
        return []
    date_list = [r["date"] for r in dates]
    latest_date = date_list[0]

    def _fetch(dt):
        return con.execute("""
            SELECT * ,volume AS vol
            FROM options_daily_latest WHERE symbol=? AND expiration=? AND date=?

        """, (symbol, expiry, dt)).fetchall()

    latest_rows_raw = _fetch(latest_date)

    prev_date = None
    prev_map = {}
    for candidate_date in date_list[1:]:
        candidate_rows = _fetch(candidate_date)
        prev_date = candidate_date
        for r in candidate_rows:
            try:
                prev_map[(str(r["type"]).lower(), float(r["strike"]))] = int(r["oi"] or 0)
            except Exception:
                pass
        break


    latest_rows = [r for r in latest_rows_raw if r["oi"] is not None and r["oi"] >= 0]
    out = []
    for r in latest_rows:
        d = dict(r)
        try:
            typ = str(d.get("type") or "").lower()
            strike = float(d.get("strike") or 0)
            oi_now = int(d.get("oi") or 0)
            oi_prev = prev_map.get((typ,strike))
            oi_chg = oi_now-oi_prev if oi_prev is not None else None
            d['comparison_quality'] = 'matched_contract' if oi_prev is not None else 'no_comparable_contract'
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
    hit=ac.read("daily_expiry_v2", [symbol], expiry, con)
    if symbol in hit:return hit[symbol]
    revision=ac.source_version(con,symbol)
    rows=raw_daily_expiry_rows(con,symbol,expiry)
    if compute:
        ac.write("daily_expiry_v2",{symbol:rows},expiry,{symbol:revision},con)
    return rows

