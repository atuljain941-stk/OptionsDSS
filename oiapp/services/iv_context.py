"""Shared local option IV context; never confuse historical volatility with IV."""
from datetime import date, timedelta
from .market_data_access import connection

def option_iv_context(symbol):
    from . import analytics_cache as ac
    from ..scanners.oi_buildup_scanner import _load_option_iv_rank_contexts
    import sqlite3
    con = None
    try:
        con = connection()
        con.row_factory = sqlite3.Row
        symbol = symbol.upper()
        cutoff = (date.today() - timedelta(days=420)).isoformat()
        hit = ac.read("iv", [symbol], cutoff, con)
        return hit.get(symbol) or _load_option_iv_rank_contexts(con, [symbol], cutoff).get(symbol) or {}
    except Exception:
        return {}
    finally:
        if con is not None:
            con.close()
