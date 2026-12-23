"""Independent, bounded overlay refreshes: a stalled ETF cannot hold the others.

Uses the existing background pool, at most one queued/running job per ETF.
The full Overview has its own cache and cannot occupy these admission slots.
"""
from .gex_overview_cache import OverviewCache

SYMBOLS = ('SPY', 'QQQ', 'IWM')


class OverlayCache:
    def __init__(self, **options):
        self.symbols = {symbol: OverviewCache(**options) for symbol in SYMBOLS}

    def read(self, key, loader):
        parts = [cache.read(key, (symbol,), loader) for symbol, cache in self.symbols.items()]
        return dict(results=[row for part in parts for row in part['results']],
                    errors=[error for part in parts for error in part['errors']],
                    pending=any(part['pending'] for part in parts),
                    pending_symbols=[symbol for symbol, part in zip(SYMBOLS, parts) if part['pending']],
                    snapshot_at=min((part['snapshot_at'] for part in parts if part['snapshot_at'] is not None), default=None),
                    retry_after=2)


overlay_cache = OverlayCache()
