"""Price/candle-only Yahoo fallback. No options, orders or contract proxies."""
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from threading import BoundedSemaphore, Lock
from time import monotonic
from types import SimpleNamespace
import re

import pandas as pd

_scope = ContextVar('yahoo_price_fallback', default=False)
_cache = OrderedDict()
_lock = Lock()
_slots = BoundedSemaphore(2)


def enabled():
    try:
        from ..scanners.watchlist_manager import _get_setting
        return str(_get_setting('yahoo_price_fallback', '1')).lower() in ('1', 'true')
    except Exception:
        return True


@contextmanager
def yahoo_scope():
    token = _scope.set(True)
    try:
        yield
    finally:
        _scope.reset(token)


def transport_allowed(method, host, path):
    # Keep all other legacy Yahoo callers blocked. Only chart and cookie setup.
    return bool(_scope.get() and str(method).upper() in ('GET', 'HEAD') and (
        host in ('query1.finance.yahoo.com', 'query2.finance.yahoo.com') and
        (path.startswith('/v8/finance/chart/') or path == '/v1/test/getcrumb') or
        host == 'fc.yahoo.com' and path in ('','/')))


def error_note(error):
    """Never echo provider exception payloads, which can contain credentials."""
    text = str(error).lower()
    for marker, message in (
        ('invalid jwt', 'Tastytrade OAuth: invalid_grant / Invalid JWT'),
        ('grant deactivated', 'Tastytrade OAuth: invalid_grant / Grant deactivated'),
        ('invalid_grant', 'Tastytrade OAuth: invalid_grant'),
        ('credentials', 'Tastytrade credentials missing or unavailable'),
        ('429', 'Provider rate limited'),
        ('timeout', 'Provider request timed out'),
        ('timed out', 'Provider request timed out'),
    ):
        if marker in text:
            return message
    return 'Provider unavailable ('+type(error).__name__+')'


def _native_ticker(symbol):
    # The public yf.Ticker is our Tastytrade adapter. Use the preserved native
    # class, otherwise the fallback recursively calls Tastytrade again.
    from yfinance.ticker import Ticker
    return Ticker(symbol)


def history(symbol, *, period='1y', interval='1d', start=None, end=None, prepost=False, refresh=False):
    from .alert_source_policy import current
    if current() and not current().get('refresh_before_run',True):
        raise ValueError('Live price refresh disabled for this alert source')
    if not enabled():
        raise ValueError('Yahoo price fallback is disabled')
    symbol = str(symbol).strip().upper()
    if not re.fullmatch(r'[A-Z^][A-Z0-9.^=-]{0,23}', symbol) or '/' in symbol or symbol.endswith('=F'):
        raise ValueError('Yahoo fallback requires an equity/index symbol; exact futures contracts are not substituted')
    interval = {'1w':'1wk', '60m':'1h'}.get(interval, interval)
    if interval not in ('1m','2m','5m','15m','30m','1h','90m','1d','1wk','1mo'):
        raise ValueError('Unsupported Yahoo fallback candle interval')
    symbol = symbol.replace('.', '-') if not symbol.startswith('^') else symbol
    key = (symbol, period, interval, str(start), str(end), bool(prepost))
    with _lock:
        cached = _cache.get(key)
        if cached and monotonic() < cached[0]:
            if isinstance(cached[1], str):
                raise ValueError(cached[1])
            if not refresh:
                return cached[1].copy()
    if not _slots.acquire(timeout=.1):
        raise ValueError('Yahoo fallback busy; retry on next refresh')
    try:
        kwargs = dict(interval=interval, prepost=bool(prepost), auto_adjust=False,
                      actions=False, timeout=6, raise_errors=True)
        intraday = interval not in ('1d','1wk','1mo')
        if intraday:
            # Yahoo has bounded intraday retention. Never invent missing warmup.
            earliest = pd.Timestamp.now(tz='UTC')-pd.Timedelta(days=6 if interval=='1m' else 59)
            begin = pd.Timestamp(start) if start is not None else earliest
            begin = begin.tz_localize('America/New_York') if begin.tzinfo is None else begin
            kwargs['start'] = max(begin, earliest).to_pydatetime()
        elif start is not None:
            kwargs['start'] = start
        else:
            kwargs['period'] = period
        if end is not None:
            kwargs['end'] = end
        with yahoo_scope():
            frame = _native_ticker(symbol).history(**kwargs)
        if frame is None or frame.empty:
            raise ValueError('Yahoo returned no candle history')
        frame = frame[['Open','High','Low','Close','Volume']].copy()
        frame = frame.apply(pd.to_numeric, errors='coerce').dropna()
        good = ((frame[['Open','High','Low','Close']]>0) &
                (frame[['Open','High','Low','Close']]<float('inf'))).all(axis=1)
        good &= (frame.High>=frame[['Open','Low','Close']].max(axis=1))
        good &= (frame.Low<=frame[['Open','High','Close']].min(axis=1))
        good &= (frame.Volume>=0) & (frame.Volume<float('inf'))
        frame = frame.loc[good & ~frame.index.duplicated(keep='last')].sort_index()
        frame.index = pd.DatetimeIndex(frame.index)
        if frame.index.tz is None:
            raise ValueError('Yahoo candle timestamps have no timezone')
        frame = frame.loc[frame.index <= pd.Timestamp.now(tz='UTC')]
        if end is not None:
            finish = pd.Timestamp(end)
            finish = finish.tz_localize('America/New_York') if finish.tzinfo is None else finish
            frame = frame.loc[frame.index < finish]
        if frame.empty:
            raise ValueError('Yahoo returned no valid candles')
        frame.attrs.update(source='yfinance', fallback=True, prepost=bool(prepost),
                           warning='Yahoo fallback; may be delayed. Verify timestamps and warmup coverage.')
        value, ttl = frame, 30
    except Exception as exc:
        value, ttl = 'Yahoo price fallback unavailable ('+type(exc).__name__+')', 10
    finally:
        _slots.release()
    with _lock:
        _cache[key] = (monotonic()+ttl, value)
        _cache.move_to_end(key)
        while len(_cache)>256:
            _cache.popitem(last=False)
    if isinstance(value, str):
        raise ValueError(value)
    return value.copy()


def spot(symbol, reason):
    frame = history(symbol, period='1d', interval='1m', prepost=True)
    now = pd.Timestamp.now(tz='UTC')
    frame = frame.loc[frame.index<=now]
    if frame.empty:
        raise ValueError('Yahoo returned only future-dated quotes')
    stamp = frame.index[-1]
    age = (now-stamp).total_seconds()
    return dict(symbol=symbol, price=float(frame.Close.iloc[-1]), source='yfinance',
                price_field='1m_close', timestamp=stamp.isoformat(), age_seconds=age,
                stale=age>120, freshness='delayed_or_unverified', fallback=True,
                primary_error=reason, warning=frame.attrs.get('warning'),
                prev_close=None, change_pct=None)


def candle_events(feed, symbol, interval, start, **kwargs):
    """Return a whole history from one provider; never splice providers here."""
    fallback_start = kwargs.pop('fallback_start', start)
    fallback_refresh = kwargs.pop('fallback_refresh', False)
    try:
        events = feed.get_candles(symbol, interval, start, **kwargs)
        if not events:
            raise ValueError('Tastytrade returned no candles')
        return events, 'tastytrade', None
    except Exception as exc:
        reason = error_note(exc)
    from .price_refresh import remaining
    left = remaining()
    if left is not None and left<=0:
        raise TimeoutError('Price refresh deadline reached before Yahoo fallback')
    frame = history(symbol, interval=interval, start=fallback_start,
                    prepost=kwargs.get('extended_hours', False), refresh=fallback_refresh)
    events = [SimpleNamespace(time=int(stamp.timestamp()*1000),
              **{c.lower():float(row[c]) for c in ('Open','High','Low','Close','Volume')})
              for stamp, row in frame.iterrows()]
    return events, 'yfinance', reason
