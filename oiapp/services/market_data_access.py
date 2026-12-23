"""Canonical local completed-bar access for positional scanners."""
import sqlite3
from ..config import DB_PATH

def connection():
    from pathlib import Path
    return sqlite3.connect(Path(DB_PATH).resolve().as_uri()+"?mode=ro",uri=True,timeout=2)

def history(symbol,tf):
    from ..scanners.scanner_builder import _price_cache_daily_history,_market_bars_daily_history,_history_from_local_intraday
    from ..services.mrt_bars import completed
    raw=_price_cache_daily_history(symbol) if tf in ("1d","1w") else _history_from_local_intraday(symbol,"1h")
    if tf in ("1d","1w") and (raw is None or len(raw)<515 or tf=="1w"):
        longer=_market_bars_daily_history(symbol)
        if longer is not None and not longer.empty:
            import pandas as pd
            raw=longer if raw is None or raw.empty else pd.concat([longer,raw]).sort_index(kind="stable")
            raw=raw.loc[~raw.index.duplicated(keep="last")]
    from . import scan_prices
    raw = scan_prices.merge(symbol,raw,tf not in ("1d","1w"))
    if raw is not None and not raw.empty:
        # Do not silently score likely split discontinuities without verified adjustment.
        ratios=raw["Open"]/raw["Close"].shift(1)
        if ((ratios>1.45)|(ratios<.69)).tail(1200).any():
            raise ValueError("Large price discontinuity; verify split-adjusted history")
    from .alert_source_policy import current
    if scan_prices.active() and current().get('candle_session') == 'extended' and tf in ('1h','2h','4h'):
        return scan_prices.completed_intraday(symbol, tf)
    return completed(raw,tf)
