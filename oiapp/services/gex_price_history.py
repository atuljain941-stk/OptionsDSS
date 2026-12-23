"""Validated daily candles for GEX technicals; local history is a real fallback."""
import pandas as pd


def daily_history(symbol, now=None):
    from .market_clock import market_now
    from .mrt_bars import completed, schedule_for
    now = pd.Timestamp(now or market_now())
    cal = schedule_for(now.year-2, str(now.date()))
    sessions = cal.loc[cal.market_close<=now]
    if sessions.empty:
        return None
    expected = pd.DatetimeIndex(sessions.index).tz_localize(None).normalize()

    def valid(frame, source):
        if frame is None or frame.empty:
            return None
        try:
            frame = completed(frame, '1d', now=now)
            cols = ['Open','High','Low','Close']
            frame = frame.copy()
            frame[cols] = frame[cols].apply(pd.to_numeric, errors='coerce')
            good = ((frame[cols]>0)&(frame[cols]<float('inf'))).all(axis=1)
            good &= frame.High>=frame[['Open','Close']].max(axis=1)
            good &= frame.Low<=frame[['Open','Close']].min(axis=1)
            frame = frame.loc[good].sort_index()
            ratios = frame.Open/frame.Close.shift(1)
            if ((ratios>1.45)|(ratios<.69)).any():
                return None  # Preserve the existing unverified split-discontinuity guard.
            if len(frame)<31 or frame.index[-1]!=expected[-1] or not expected[-31:].isin(frame.index).all():
                return None
            frame.attrs.update(history_source=source, history_asof=str(expected[-1].date()))
            return frame
        except (KeyError, ValueError, TypeError, AttributeError):
            return None

    try:
        from .market_data_access import history
        local = valid(history(symbol, '1d'), 'local completed candles')
        if local is not None:
            return local
    except Exception:
        pass  # Missing local store is not a reason to suppress the live provider.
    from .market import get_history_cached
    raw = get_history_cached(symbol, period='1y', interval='1d')
    result = valid(raw, 'provider daily candles')
    if result is None and raw is not None and not raw.empty:
        # A pre-close positive cache may predate the newest completed session.
        result = valid(get_history_cached(symbol, period='1y', interval='1d', refresh=True),
                       'refreshed provider daily candles')
    return result
