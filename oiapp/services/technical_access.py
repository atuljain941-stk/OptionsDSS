"""Shared technical series for positional scanners; no network or background jobs."""
from collections import OrderedDict
from threading import RLock
import hashlib
import pandas as pd

_lock = RLock()
_cache = OrderedDict()
_MAX = 64

def technical_series(frame, timeframe):
    from ..scanners.scanner_builder import _prepare_snapshot, _atr_series
    # Include every OHLCV value and index, not merely the latest date.
    cols = frame[["Open","High","Low","Close","Volume"]]
    digest = hashlib.sha256(pd.util.hash_pandas_object(cols,index=True).values.tobytes()).hexdigest()
    key = (timeframe,digest)
    with _lock:
        hit = _cache.get(key)
        if hit is not None:
            _cache.move_to_end(key)
            return {k:v.copy(deep=True) for k,v in hit[0].items()}, hit[1].copy(deep=True)
    series = _prepare_snapshot(frame,None,timeframe)["series"]
    atr = _atr_series(series["high"],series["low"],series["close"],14)
    with _lock:
        _cache[key] = ({k:v.copy(deep=True) for k,v in series.items()},atr.copy(deep=True))
        _cache.move_to_end(key)
        while len(_cache)>_MAX:
            _cache.popitem(last=False)
    return series,atr
