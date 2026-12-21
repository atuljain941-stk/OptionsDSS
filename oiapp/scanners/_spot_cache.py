"""
Shared current-quote cache with explicit provider freshness checks.
All scanners and strategy import from here so there's one cache,
not N separate calls per symbol per request.
"""
import time
import threading

_cache: dict[str, tuple[float, float]] = {}   # symbol -> (price, fetched_at)
_lock  = threading.Lock()
TTL    = 15   # seconds before a refresh


def get_spot(symbol: str) -> float | None:
    """Return live spot price for symbol.  Uses cache; refreshes after TTL."""
    now = time.time()
    with _lock:
        if symbol in _cache:
            price, fetched_at = _cache[symbol]
            if now - fetched_at < TTL:
                return price

    # Refresh from the configured Tastytrade quote adapter outside the lock.
    price = _fetch(symbol)

    with _lock:
        if price is not None:
            _cache[symbol] = (price, now)
    return price


def get_spot_and_prev(symbol: str) -> tuple[float | None, float | None]:
    """Return (today_close, prev_close) for PCR divergence check."""
    try:
        import yfinance as yf
        df = yf.Ticker(symbol).history(period="5d")
        if len(df) >= 2:
            return float(df["Close"].iloc[-1]), float(df["Close"].iloc[-2])
        if not df.empty:
            return float(df["Close"].iloc[-1]), None
    except Exception:
        pass
    return None, None


def _fetch(symbol: str) -> float | None:
    from ..services.market import get_spot_snapshot
    try:
        snapshot = get_spot_snapshot(symbol) or {}
        return float(snapshot['price']) if snapshot.get('price') and not snapshot.get('stale',True) else None
    except (ValueError,TypeError,KeyError,RuntimeError):
        return None
