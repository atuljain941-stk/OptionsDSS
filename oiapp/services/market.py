# oiapp/services/market.py  — with in-memory caching for spot + expirations
import math
import time
from datetime import datetime, time as dt_time, timezone
try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover - Python <3.9 fallback
    ZoneInfo = None
try:
    import yfinance as yf
except Exception:
    yf = None
from ..db import (
    get_oi_fromdb, store_option_chain, has_option_chain_for_date,
    record_fetch_attempt,
)

# ── In-memory cache ────────────────────────────────────────────────────────
_cache = {}          # key → (value, expires_at)
_SPOT_TTL  = 60      # seconds — spot price cache
_SPOT_FAIL_TTL = 900 # seconds (15 min) — "this symbol just failed, don't retry yet" cache.
                     # Without this, a genuinely delisted/invalid symbol (e.g. one that's
                     # been renamed or delisted since it was added to a watchlist) pays
                     # the FULL cost of get_spot_snapshot()'s fallback chain -- up to 5
                     # sequential yfinance network round-trips, each of which fails
                     # identically -- on every single call, forever. In a watchlist with
                     # a few hundred symbols, even 3-4 stale tickers turn a page load
                     # into a multi-minute hang. This makes the 2nd+ request for a known-
                     # bad symbol return in microseconds instead of ~20+ seconds.
_EXP_TTL   = 300     # seconds — expirations cache (5 min)
_HIST_TTL  = 3600    # seconds — history cache (1 hr)

def _get(key):
    entry = _cache.get(key)
    if entry and time.time() < entry[1]:
        return entry[0]
    return None

def _set(key, val, ttl):
    _cache[key] = (val, time.time() + ttl)
    return val


def sanitize_symbol(s):
    return s.strip().upper() if s else None


def get_history_cached(symbol: str, period: str = "1y", interval: str = "1d", ttl: int = None, refresh: bool = False):
    """Shared, cached OHLCV fetch -- the helper Phase 3 of the
    architecture audit called for. Returns a DataFrame (or None), backed
    by a short failure cache for this exact symbol/period/interval,
    plus a positive cache keyed by (symbol, period, interval) so repeat
    requests for the same symbol/timeframe within the TTL window don't
    hit yfinance again at all.

    This is the "just needs full OHLCV for a specific reason" half of the
    Market Data Service the audit described -- get_spot_snapshot() covers
    "just needs a spot price". Existing local-cache-first paths
    (_price_cache_daily_history in scanner_builder.py, which reads from
    the price_cache TABLE before ever considering yfinance) are a
    different, already-good pattern and don't need this; this helper is
    for the ~95 remaining call sites that call yf.Ticker().history()
    directly with no caching of any kind.
    """
    symbol = sanitize_symbol(symbol)
    if not symbol or yf is None:
        return None
    if ttl is None:
        # Intraday data goes stale within minutes; daily/weekly bars are
        # good for much longer within the same trading session.
        ttl = 300 if interval in ("1m", "2m", "5m", "15m", "30m", "60m", "90m", "1h") else 3600
    key = f"hist:{symbol}:{period}:{interval}"
    cached = _get(key)
    if cached is not None and not refresh:
        return cached.copy()
    # Quote/other-timeframe failures do not poison this exact history request.
    fail_key = f"hist_fail:{symbol}:{period}:{interval}"
    if _get(fail_key) is not None:
        return None
    try:
        tk = yf.Ticker(symbol)
        df = tk.history(period=period, interval=interval, auto_adjust=False)
    except Exception:
        _set(fail_key, True, 60)
        return None
    if df is None or df.empty:
        _set(fail_key, True, 60)
        return None
    _cache.pop(fail_key, None)
    _set(key, df, ttl)
    return df.copy()


def is_recently_failed(symbol: str) -> bool:
    """True if this symbol failed a live price/history fetch recently
    (within _SPOT_FAIL_TTL), from ANY caller -- not just get_spot_snapshot()
    below. Several other places in the app (watchlist_manager's "Fetch
    Price" action, scheduler.py's watchlist sweep, market.py's own
    options-chain underlying-price lookup) each make their own direct
    yfinance calls to get OHLCV data get_spot_snapshot() doesn't return
    (it's price-only), so they can't just call get_spot_snapshot()
    instead -- but they CAN share the same "don't retry a symbol that
    just failed" memory, which is what actually matters for avoiding the
    repeated-cost problem. Call this before attempting a fetch; call
    mark_fetch_failed() below if it comes back empty."""
    symbol = sanitize_symbol(symbol)
    return bool(symbol and _get(f"spot_fail:{symbol}") is not None)


def mark_fetch_failed(symbol: str) -> None:
    """Record that `symbol` just failed a fetch, so is_recently_failed()
    (from any caller) skips retrying it for _SPOT_FAIL_TTL seconds."""
    symbol = sanitize_symbol(symbol)
    if symbol:
        _set(f"spot_fail:{symbol}", True, _SPOT_FAIL_TTL)


def clear_recently_failed(symbol: str = None) -> int:
    """Clears the negative-fetch cache -- for one symbol, or every symbol
    if none is given. This is an in-memory cache with no connection to
    the database, so deleting rows from a table does NOT clear it -- if
    a batch of symbols failed once (e.g. a rate-limit burst) and got
    cached as failed, they stay skipped for up to 15 minutes regardless
    of what you do to the DB in the meantime. Returns the number of
    entries cleared."""
    global _cache
    if symbol:
        key = f"spot_fail:{sanitize_symbol(symbol)}"
        return 1 if _cache.pop(key, None) is not None else 0
    keys = [k for k in _cache.keys() if k.startswith("spot_fail:")]
    for k in keys:
        _cache.pop(k, None)
    return len(keys)


def _finite_float(value, default=None):
    try:
        f = float(value)
        return f if math.isfinite(f) else default
    except Exception:
        return default


def _timestamp_to_iso(ts):
    try:
        if hasattr(ts, "to_pydatetime"):
            ts = ts.to_pydatetime()
        if getattr(ts, "tzinfo", None) is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return ts.isoformat()
    except Exception:
        return None


def _timestamp_to_et(ts):
    try:
        if hasattr(ts, "to_pydatetime"):
            ts = ts.to_pydatetime()
        if getattr(ts, "tzinfo", None) is None:
            ts = ts.replace(tzinfo=timezone.utc)
        if ZoneInfo is not None:
            return ts.astimezone(ZoneInfo("America/New_York"))
        return ts
    except Exception:
        return None


def _spot_source_from_timestamp(ts):
    """Classify the latest yfinance bar so the UI can show pre/post-market usage."""
    et = _timestamp_to_et(ts)
    if et is None:
        return "intraday"
    t = et.time()
    if t < dt_time(9, 30):
        return "premarket"
    if t >= dt_time(16, 0):
        return "after-hours"
    return "regular"


def _last_valid_close_with_ts(df):
    if df is None or getattr(df, "empty", True) or "Close" not in df:
        return None, None
    try:
        closes = df["Close"]
        for idx in range(len(closes) - 1, -1, -1):
            v = _finite_float(closes.iloc[idx])
            if v is not None and v > 0:
                return v, closes.index[idx]
    except Exception:
        pass
    return None, None


def get_spot_snapshot(symbol: str):
    from .price_fallback import spot as fallback_spot, error_note
    from .tastytrade_feed import feed
    symbol = sanitize_symbol(symbol)
    from .alert_source_policy import current
    if current() and not current().get('refresh_before_run',True):
        try:
            from ..scanners.scanner_builder import _history
            frame = _history(symbol,'1d')
            if frame is None or frame.empty:
                return None
            price = _finite_float(frame.Close.iloc[-1])
            if price is None or price<=0:
                return None
            return dict(symbol=symbol,price=price,source='local_cache',price_field='stored_close',
                        timestamp=str(frame.index[-1]),stale=True,freshness='stored',fallback=False,
                        prev_close=None,change_pct=None)
        except Exception:
            return None
    try:
        snap=feed.get_snapshot(symbol)
    except Exception as exc:
        snap=dict(status='error', error=error_note(exc))
    if snap.get('status')!='live':
        try:
            return fallback_spot(symbol, error_note(RuntimeError(snap.get('error','Quote unavailable'))))
        except Exception:
            return None
    bid,ask=_finite_float(snap.get('bid')),_finite_float(snap.get('ask'))
    price_field='mid' if bid is not None and ask is not None and 0<bid<=ask else 'mark' if _finite_float(snap.get('mark')) else 'last'
    price=(bid+ask)/2 if price_field=='mid' else _finite_float(snap.get(price_field))
    if price is None or price<=0:
        try:
            return fallback_spot(symbol, 'Tastytrade returned no positive finite price')
        except Exception:
            return None
    from .market_clock import market_now, parse_market_stamp
    stamp = snap.get('updated_at')
    try:
        age = (market_now()-parse_market_stamp(stamp)).total_seconds() if stamp else None
    except (ValueError,TypeError):
        age = None
    if age is None or age < -5 or age > 120:
        try:
            return fallback_spot(symbol, 'Tastytrade quote is stale or has no usable timestamp')
        except Exception:
            pass
    return dict(symbol=symbol,price=float(price),source='tastytrade',price_field=price_field,timestamp=stamp,
                age_seconds=age,stale=age is None or age < -5 or age > 120,
                freshness='verified' if age is not None and -5 <= age <= 120 else 'stale_or_unverified',
                prev_close=None,change_pct=None)


def get_spot(symbol: str):
    snap = get_spot_snapshot(symbol)
    if isinstance(snap, dict):
        return snap.get("price")
    return None


def get_expirations(symbol: str, *, strict=False):
    """Live yfinance expirations — cached 5 min."""
    key = f"expirations:{symbol}"
    cached = _get(key)
    if cached is not None:
        return cached
    if yf is None:
        if strict:raise RuntimeError('Options expiry lookup unavailable: yfinance is not installed')
        return []
    try:
        exps = list(yf.Ticker(symbol).options or [])
        return _set(key, exps, _EXP_TTL)
    except Exception as e:
        if strict:raise RuntimeError(f'Options expiry lookup failed for {symbol}: {type(e).__name__}: {e}') from e
        print("[expirations] error:", e)
        return []


def get_history(symbol: str, period="90d"):
    """OHLCV history — cached 1 hr."""
    key = f"history:{symbol}:{period}"
    cached = _get(key)
    if cached is not None:
        return cached
    _period_map = {"90d": "3mo", "60d": "3mo", "30d": "1mo",
                   "180d": "6mo", "1y": "1y"}
    yf_period = _period_map.get(period, period)
    if yf is None:
        return []
    try:
        df = yf.Ticker(symbol).history(period=yf_period)
        if df.empty:
            return _set(key, [], _HIST_TTL)
        rows = [
            {"date":  dt.strftime("%Y-%m-%d"),
             "open":  float(row["Open"]),
             "high":  float(row["High"]),
             "low":   float(row["Low"]),
             "close": float(row["Close"])}
            for dt, row in df.iterrows()
        ]
        return _set(key, rows, _HIST_TTL)
    except Exception as e:
        print("[history] error:", e)
        return []


def get_live_strikes_and_volume(symbol: str, expiration: str):
    key = f"strikes:{symbol}:{expiration}"
    cached = _get(key)
    if cached is not None:
        return cached
    if yf is None:
        return [], {}

    def _safe_int(value, default=0):
        f = _finite_float(value, None)
        if f is None:
            return int(default)
        try:
            return int(f)
        except Exception:
            return int(default)

    try:
        oc = yf.Ticker(symbol).option_chain(expiration)
        vol_map = {}
        strikes = []
        for side, df in (("call", getattr(oc, "calls", None)), ("put", getattr(oc, "puts", None))):
            if df is None or getattr(df, "empty", False):
                continue
            try:
                df = df[["strike", "volume"]].where(df[["strike", "volume"]].notna(), None)
            except Exception:
                pass
            for _, r in df.iterrows():
                strike = _finite_float(r.get("strike"), None)
                if strike is None:
                    continue
                strike = float(strike)
                strikes.append(strike)
                vol_map[(side, strike)] = _safe_int(r.get("volume"), 0)
        result = (sorted(set(strikes)), vol_map)
        return _set(key, result, _SPOT_TTL)
    except Exception as e:
        print("[live volume] error:", e)
        return [], {}


def fetch_store_for(symbol: str, expirations=None, per_side: int = 12):
    from .tastytrade_options_backfill import fetch_and_store_symbol
    # Preserve the original once-per-day ingest gate; live quote collection is separate.
    symbol=sanitize_symbol(symbol)
    selected=list(expirations or get_expirations(symbol))[:5]
    if selected and all(has_option_chain_for_date(symbol,exp) for exp in selected):
        return {"ok":True,"skipped":"daily chains already collected"}
    return fetch_and_store_symbol(symbol,max_dte=90)


def get_oi_map_fromDB(symbol: str, expiration: str):
    """Returns ({(type,strike): oi}, snapshot_date) as expected by api_options."""
    rows = get_oi_fromdb(symbol, expiration)  # list of {type,strike,oi,volume,date}
    if not rows:
        return {}, None
    snap_date = rows[0].get("date") if rows else None
    oi_map = {}
    for r in rows:
        try:
            key = (r["type"], float(r["strike"]))
            oi_map[key] = int(r.get("oi") or 0)
        except Exception:
            pass
    return oi_map, snap_date


def select_strikes_around_atm(strikes: list, spot: float, per_side: int = 12):
    """Return up to per_side strikes above and below spot."""
    if not strikes or spot is None:
        return strikes or []
    below = [s for s in strikes if s <= spot]
    above = [s for s in strikes if s > spot]
    return below[-per_side:] + above[:per_side]
