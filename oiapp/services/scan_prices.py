"""Bounded, process-local Yahoo candle overlay for explicitly invoked scans."""
from collections import OrderedDict
from contextvars import ContextVar, copy_context
from datetime import datetime, timedelta
from functools import wraps
import logging
import math
from threading import Lock
from time import monotonic

import pandas as pd

from .delta_flow import ET
from .mrt_bars import schedule_for
from .yf_session import yf
from . import alert_source_policy

_active = ContextVar("scan_prices", default=None)
_cache = OrderedDict()
_native_cache = OrderedDict()
_native_guard = Lock()
_lock = Lock()
TTL = pd.Timedelta(hours=2)
COLS = ["Open","High","Low","Close","Volume"]
AGG = dict(zip(COLS, ["first","max","min","last","sum"]))


def scoped(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        cfg = alert_source_policy.current()
        token = _active.set(None if cfg and not cfg.get('refresh_before_run',True) else {})
        try:
            result = fn(*args, **kwargs)
            if isinstance(result,dict) and _active.get():
                result.setdefault("prices", summary())
                result.setdefault("price_recovery", recovery_summary())
                if alert_source_policy.current():
                    result.setdefault('price_errors', dict(list(_active.get().get('errors', {}).items())[:32]))
                result.setdefault('price_providers', {s:i.get('provider','unknown') for s,i in _active.get().get('items',{}).items()})
            return result
        finally:
            _active.reset(token)
    return run


def active():
    return _active.get() is not None


def summary():
    state = _active.get() or {}
    return {k:state.get(k,0) for k in ("cached","refreshed","unavailable")}


def error_summary():
    return dict(list((_active.get() or {}).get('errors', {}).items())[:10])


def recovery_summary():
    state = _active.get() or {}
    return dict(state.get('recovery', {}))


def failure_message(benchmark=None):
    state = _active.get() or {}
    errors = state.get('errors', {})
    ordered = list(errors.items())
    if benchmark in errors:
        ordered = [(benchmark,errors[benchmark])]+[(s,e) for s,e in ordered if s!=benchmark]
    detail = '; '.join(s+': '+reason for s, reason in ordered[:3])
    if len(ordered)>3:
        detail += '; '+str(len(ordered)-3)+' more unavailable'
    lead = 'Fresh market data unavailable'
    if benchmark and benchmark not in state.get('items', {}):
        lead += ' for benchmark '+benchmark
    return lead+('. '+detail if detail else '. Check provider connectivity and completed candle coverage.')


def partial_warning(stats):
    if not isinstance(stats,dict):
        return None
    ready = int(stats.get('cached',0))+int(stats.get('refreshed',0))
    skipped = int(stats.get('unavailable',0))
    if ready and skipped:
        return f'Partial price refresh: {ready}/{ready+skipped} symbols ready; {skipped} skipped. No stale prices used.'
    return None


def quote(symbol):
    if not active():
        return None
    item = _active.get().get("items",{}).get(symbol.upper())
    if item is None:
        raise ValueError("Fresh market prices unavailable for "+symbol)
    return item["quote"]


def _download(symbols):
    cfg = alert_source_policy.current()
    extended = cfg.get('candle_session') == 'extended'
    return yf.download(symbols, period='60d' if extended else '6mo' if cfg.get('refresh_before_run') else '1mo',
                       interval='30m' if extended else '1h', group_by="ticker",
                       auto_adjust=False, progress=False, threads=4, prepost=extended,
                       ignore_tz=False, timeout=7)


def _sessions(now):
    end = now.date()
    wide = bool(alert_source_policy.current())
    cal = schedule_for((end-timedelta(days=260 if wide else 45)).year,str(end))
    return cal.loc[cal.market_open<=now].tail(150 if wide else 24)


def _parse(frame, cal, now):
    frame = frame[COLS].apply(pd.to_numeric,errors="coerce").dropna().sort_index()
    idx = pd.DatetimeIndex(frame.index).tz_convert(ET)
    days = pd.DatetimeIndex(idx.date)
    opens = pd.DatetimeIndex(days.map(cal.market_open))
    ends = pd.DatetimeIndex(days.map(cal.market_close))
    hour = pd.Timedelta(hours=1)
    valid = (idx>=opens)&(idx<ends)&(idx<=now)&((idx-opens)%hour==pd.Timedelta(0))
    valid &= ((frame[COLS[:4]]>0)&(frame[COLS[:4]]<float("inf"))).all(axis=1).to_numpy()
    valid &= ((frame.Volume>=0)&(frame.Volume<float("inf"))).to_numpy()
    frame.index = idx
    frame = frame.loc[valid & ~idx.duplicated(keep="last")]
    if frame.empty:
        raise ValueError("No usable session bars")
    session = cal.iloc[-1]
    close = session.market_close
    last = frame.index[-1]
    asof = min(last+hour,close,now)
    if last<session.market_open or min(now,close)-asof>TTL:
        raise ValueError("Stale provider quote")
    # Never promote a partial candle to a closed candle when the cache ages.
    partial = last+hour>now and now<close
    closed = frame.iloc[:-1] if partial else frame
    expected = cal.loc[cal.market_close<=now]
    if expected.empty:
        raise ValueError("No previous session")
    last_end = min(now,close)
    elapsed = (last_end-session.market_open)//hour
    if now>=close:
        required = close-pd.Timedelta(minutes=30)
    elif elapsed:
        required = session.market_open+(elapsed-1)*hour
    else:
        required = expected.iloc[-1].market_close-pd.Timedelta(minutes=30)
    if required not in closed.index:
        raise ValueError("Missing most recent completed hourly candle")
    # Aggregate only full regular sessions, including shortened NYSE days.
    daily = closed.groupby(closed.index.tz_localize(None).normalize()).agg(AGG)
    counts = closed.groupby(closed.index.tz_localize(None).normalize()).size()
    sizes = ((expected.market_close-expected.market_open)/hour).apply(math.ceil)
    daily = daily.loc[counts.eq(sizes.reindex(counts.index))]
    if expected.index[-1] not in daily.index:
        raise ValueError("Incomplete prior session")
    # Scanner Builder's current daily price can include the ongoing session.
    # Completed-bar strategies never read the provisional row.
    current = None
    if now<close:
        today = frame.loc[frame.index>=session.market_open]
        if len(today)!=1+(last-session.market_open)//hour:
            raise ValueError("Incomplete current session")
        current = today.groupby(today.index.tz_localize(None).normalize()).agg(AGG)
    return dict(hourly=closed,daily=daily,current=current,asof=asof,session=close,
                quote={"price":float(frame.Close.iloc[-1]),"bar_start":last.isoformat(),
                       "observed":now.isoformat(),"partial":bool(partial)})


def _extended_calendar(now):
    from .mrt_monitor_data import calendar
    return calendar('NYSE', str((now-timedelta(days=100)).date()), str(now.date()), True)


def _aggregate(frame, cal, now, width=60, unit=30):
    """Aggregate exact session buckets; reject missing base candles."""
    idx = pd.DatetimeIndex(frame.index).tz_convert('UTC')
    days = pd.DatetimeIndex(idx.tz_convert(ET).date)
    opened = pd.DatetimeIndex(days.map(cal.market_open))
    closed = pd.DatetimeIndex(days.map(cal.market_close))
    span, step = pd.Timedelta(minutes=width), pd.Timedelta(minutes=unit)
    left = opened+((idx-opened)//span)*span
    right = (left+span).where(left+span <= closed, closed)
    valid = (idx>=opened)&(idx<closed)&(idx<=now)&((idx-opened)%step==pd.Timedelta(0))
    work = frame.loc[valid].copy()
    work['_left'], work['_right'] = left[valid], right[valid]
    grouped = work.groupby('_left')
    out = grouped.agg(AGG)
    ends = grouped._right.first()
    count = grouped.size()
    expected = ((ends-out.index)/step).apply(math.ceil)
    return out.loc[(ends<=now)&count.eq(expected)]


def _parse_extended(frame, cal, now):
    frame = frame[COLS].apply(pd.to_numeric, errors='coerce').dropna().sort_index()
    frame.index = pd.DatetimeIndex(frame.index).tz_convert(ET)
    valid = ((frame[COLS[:4]]>0)&(frame[COLS[:4]]<float('inf'))).all(axis=1)
    valid &= (frame.Volume>=0)&(frame.Volume<float('inf'))
    frame = frame.loc[valid & ~frame.index.duplicated(keep='last')]
    extended = _extended_calendar(now)
    eligible = extended.loc[extended.market_open<=now]
    if eligible.empty or frame.empty:
        raise ValueError('No extended-session candles')
    row = eligible.iloc[-1]
    days = pd.DatetimeIndex(frame.index.date)
    opened = pd.DatetimeIndex(days.map(extended.market_open))
    closed = pd.DatetimeIndex(days.map(extended.market_close))
    frame = frame.loc[(frame.index>=opened)&(frame.index<closed)&(frame.index<=now)]
    if frame.empty:
        raise ValueError('No candles in the selected extended session')
    last = frame.index[-1]
    asof = min(last+pd.Timedelta(minutes=30), row.market_close, now)
    if last<row.market_open or min(now,row.market_close)-asof>TTL:
        raise ValueError('Stale extended-session quote')
    hourly = _aggregate(frame, extended, now)
    expected = max((min(r.market_close, r.market_open+((min(now,r.market_close)-r.market_open)//pd.Timedelta(hours=1))*pd.Timedelta(hours=1))-pd.Timedelta(hours=1)
                    for _, r in eligible.iterrows() if min(now,r.market_close)-r.market_open>=pd.Timedelta(hours=1)), default=None)
    if hourly.empty or expected not in hourly.index:
        raise ValueError('Missing most recent completed extended hourly candle')
    # Daily/weekly stock candles retain regular-session semantics.
    days = pd.DatetimeIndex(frame.index.date)
    opens, closes = pd.DatetimeIndex(days.map(cal.market_open)), pd.DatetimeIndex(days.map(cal.market_close))
    regular = frame.loc[(frame.index>=opens)&(frame.index<closes)]
    closed = regular.loc[regular.index+pd.Timedelta(minutes=30)<=now]
    groups = closed.groupby(pd.DatetimeIndex(closed.index.date))
    daily = groups.agg(AGG)
    previous = cal.loc[cal.market_close<=now]
    counts = ((previous.market_close-previous.market_open)/pd.Timedelta(minutes=30)).apply(math.ceil)
    daily = daily.loc[groups.size().eq(counts.reindex(daily.index))]
    if previous.empty or previous.index[-1] not in daily.index:
        raise ValueError('Incomplete prior regular session for daily indicators')
    current = None
    live = cal.loc[(cal.market_open<=now)&(cal.market_close>now)]
    if not live.empty:
        today = regular.loc[regular.index>=live.iloc[-1].market_open]
        if not today.empty:
            current = today.groupby(pd.DatetimeIndex(today.index.date)).agg(AGG)
    return dict(hourly=hourly, daily=daily, current=current, asof=asof, session=row.market_close,
                calendar=extended, now=now,
                quote=dict(price=float(frame.Close.iloc[-1]),bar_start=last.isoformat(),
                           observed=now.isoformat(),partial=bool(last+pd.Timedelta(minutes=30)>now)))


def completed_intraday(symbol, tf):
    item = _active.get()['items'][symbol.upper()]
    hourly = item['hourly'].copy()
    return _aggregate(hourly, item['calendar'], item['now'], width=int(tf[0])*60, unit=60)


def native_intraday(symbol, tf):
    """Native closed 2m/5m/15m candles, shared by candle across source runs."""
    if tf not in ('2m','5m','15m'):
        raise ValueError('Native intraday timeframe must be 2m, 5m or 15m')
    item = (_active.get() or {}).get('items',{}).get(symbol.upper())
    if item is None:
        raise ValueError('Fresh market prices unavailable for '+symbol)
    cache = item.setdefault('native_intraday',{})
    extended = alert_source_policy.current().get('candle_session') == 'extended'
    key = (symbol.upper(),tf,extended)
    # Very short metadata lock; provider IO is single-flight per symbol/TF/session.
    with _native_guard:
        shared = _native_cache.setdefault(key,{'lock':Lock()})
        _native_cache.move_to_end(key)
        while len(_native_cache)>512:
            victim=next((k for k,v in _native_cache.items() if k!=key and not v['lock'].locked()),None)
            if victim is None:break
            del _native_cache[victim]
    with shared['lock']:
        now = pd.Timestamp(item['quote']['observed'])
        cal = _extended_calendar(now) if extended else _sessions(now)
        span = pd.Timedelta(minutes=int(tf[:-1]))
        expected = [t for row in cal.tail(2).itertuples()
                    for t in pd.date_range(row.market_open,row.market_close,freq=span,inclusive='left')
                    if min(t+span,row.market_close)<=now]
        if not expected:
            raise ValueError('No completed native '+tf+' bucket for '+symbol)
        required = expected[-1]
        # Per-run reuse is safe; a prior source run cannot satisfy refresh ON.
        if tf in cache and cache[tf].index[-1] == required:
            return cache[tf].copy()
        if not alert_source_policy.current().get('refresh_before_run', False) and shared.get('last') == required:
            cache[tf] = shared['frame']
            return cache[tf].copy()
        warm = ('frame' in shared and pd.Timedelta(0)<=now-shared['observed']<pd.Timedelta(days=3))
        raw = yf.download([symbol],period='1d' if warm else '59d',interval=tf,group_by='ticker',
                          auto_adjust=False,progress=False,threads=False,prepost=extended,
                          ignore_tz=False,timeout=7)
        if raw is None or raw.empty:
            raise ValueError('Missing native '+tf+' history for '+symbol)
        if raw.attrs.get('provider_errors',{}).get(symbol):
            raise ValueError('Native '+tf+' provider unavailable for '+symbol)
        f = raw[symbol] if isinstance(raw.columns,pd.MultiIndex) else raw
        f = f[COLS].apply(pd.to_numeric,errors='coerce').sort_index()
        idx = pd.DatetimeIndex(f.index)
        if idx.tz is None or idx.hasnans or idx.has_duplicates:
            raise ValueError('Invalid native '+tf+' timestamps for '+symbol)
        f.index = idx.tz_convert('UTC')
        if warm:
            f = pd.concat([shared['frame'],f]).sort_index(kind='stable')
            f = f.loc[~f.index.duplicated(keep='last')]
        result = _aggregate(f,cal,now,width=int(tf[:-1]),unit=int(tf[:-1]))
        if result.empty or result.index[-1]!=required:
            raise ValueError('Missing most recent completed native '+tf+' candle for '+symbol)
        result.index = pd.DatetimeIndex(result.index).tz_convert('UTC')
        result = result.loc[result.index>=now-pd.Timedelta(days=60)]
        shared.update(frame=result,last=required,observed=now)
        cache[tf] = result
        return result.copy()


def _recover_missing(symbols, items, errors, providers, cal, now, extended, deadline):
    """One bounded read-only recovery pass, never replay an alert-producing job.

    The adapter already falls back on transport errors. Here, recover primary
    candles that arrived but failed session/coverage validation. Never shift
    timestamps or mix providers to manufacture a completed bar.
    """
    from .price_refresh import budget as refresh_budget, histories
    from .price_fallback import history, enabled
    recovery = dict(attempted=0, recovered=0, remaining=len(errors))
    if not enabled() or monotonic() >= deadline:
        return recovery
    # Retry a bounded number; benchmark(s) are first in the original request.
    candidates = [s for s in symbols if s in errors and providers.get(s) == 'tastytrade'][:8]
    if not candidates:
        return recovery
    recovery['attempted'] = len(candidates)
    with refresh_budget(deadline):
        frames, failures = histories(candidates, lambda s: history(
            s, period='60d', interval='30m' if extended else '1h',
            prepost=extended, refresh=True))
    for sym, frame in frames.items():
        try:
            item = (_parse_extended if extended else _parse)(frame, cal, now)
            item['provider'] = 'yfinance'
            item['quote']['source'] = 'yfinance'
            key = (sym, 'extended') if extended else sym
            items[sym] = _cache[key] = item
            _cache.move_to_end(key)
            if len(_cache)>1800:
                _cache.popitem(last=False)
            errors.pop(sym, None)
            recovery['recovered'] += 1
        except (KeyError, ValueError, TypeError, IndexError, AttributeError) as exc:
            errors[sym] = (errors[sym]+'; Yahoo validation: '+str(exc))[:240]
    for sym, reason in failures.items():
        errors[sym] = (errors[sym]+'; Yahoo recovery: '+reason)[:240]
    recovery['remaining'] = len(errors)
    return recovery


def prepare(symbols, now=None, budget=90):
    """Share successful batches across sources. Never fall back to stale data."""
    state = _active.get()
    if state is None:
        cfg = alert_source_policy.current()
        if cfg and not cfg.get('refresh_before_run',True):
            return list(dict.fromkeys(s.upper() for s in symbols))
        raise RuntimeError("Missing scan scope")
    now = pd.Timestamp(now or datetime.now(ET)).tz_convert(ET)
    symbols = list(dict.fromkeys(s.upper() for s in symbols))
    items = {}
    errors = {}
    state.update(items=items,cached=0,refreshed=0,unavailable=len(symbols),errors=errors,recovery={})
    providers = {}
    policy = alert_source_policy.current()
    extended = policy.get('candle_session') == 'extended'
    force = policy.get('refresh_before_run', False)
    if not symbols:
        return []
    cal = _sessions(now)
    if cal.empty:
        errors.update({s:'No exchange session in history window' for s in symbols})
        return []
    close = cal.iloc[-1].market_close
    deadline = monotonic()+max(0,min(90,budget))
    # Reserve a small part of the existing budget for validation fallback.
    primary_deadline = deadline - min(12,max(0,min(90,budget))*.15) if policy.get('scheduled') else deadline
    if not _lock.acquire(timeout=max(0,min(5,deadline-monotonic()))):
        errors.update({s:'Price refresh busy; retry next run' for s in symbols})
        return []
    try:
        missing = []
        for sym in symbols:
            cache_key = (sym, 'extended') if extended else sym
            item = _cache.get(cache_key)
            if (not force and item and not extended and item["session"]==close and
                    pd.Timedelta(0)<=min(now,close)-item["asof"]<=TTL and
                    not (item["asof"]<close<=now) and
                    not (item["asof"]<cal.iloc[-1].market_open+pd.Timedelta(hours=1)<=now)):
                items[sym] = item
                _cache.move_to_end(cache_key)
            else:
                missing.append(sym)
        state["cached"] = len(items)
        # SPY must not wait behind an entire watchlist. Custom benchmarks are
        # placed immediately after it by notifier/builder callers.
        missing.sort(key=lambda symbol:symbol!='SPY')
        for start in range(0,len(missing),32):
            if monotonic()>primary_deadline:
                errors.update({s:'Refresh time budget exceeded' for s in missing[start:]})
                break
            batch = missing[start:start+32]
            try:
                from .price_refresh import budget as refresh_budget
                with refresh_budget(primary_deadline):
                    data = _download(batch)
            except Exception as exc:
                logging.getLogger(__name__).warning("Scanner price batch unavailable",exc_info=True)
                errors.update({s:'Provider request failed: '+type(exc).__name__ for s in batch})
                continue
            if data is None:
                errors.update({s:'Provider returned no candles' for s in batch})
                continue
            providers.update(data.attrs.get('providers', {}))
            for sym in batch:
                try:
                    provider_error = data.attrs.get('provider_errors',{}).get(sym)
                    if provider_error:
                        raise ValueError(provider_error)
                    df = data[sym] if isinstance(data.columns,pd.MultiIndex) else data
                    if df is data and len(batch)!=1:
                        raise ValueError("Provider returned no per-symbol candles")
                    cache_key = (sym, 'extended') if extended else sym
                    items[sym] = _cache[cache_key] = (_parse_extended if extended else _parse)(df,cal,now)
                    items[sym]['provider'] = data.attrs.get('providers',{}).get(sym,df.attrs.get('source','unknown'))
                    items[sym]['quote']['source'] = items[sym]['provider']
                    _cache.move_to_end(cache_key)
                    if len(_cache)>1800:
                        _cache.popitem(last=False)
                except (KeyError,ValueError,TypeError,IndexError,AttributeError) as exc:
                    errors[sym] = str(exc)[:180] or type(exc).__name__
                    continue
        if policy.get('scheduled'):
            try:
                state['recovery'] = _recover_missing(missing, items, errors, providers, cal, now, extended, deadline)
            except Exception as exc:
                # Recovery is optional enrichment: retain already validated data.
                logging.getLogger(__name__).warning('Scanner recovery unavailable: %s',type(exc).__name__)
                state['recovery'] = dict(attempted=0,recovered=0,remaining=len(errors),error=type(exc).__name__)
        state.update(refreshed=len(items)-state["cached"],unavailable=len(symbols)-len(items))
        return [s for s in symbols if s in items]
    finally:
        _lock.release()


def merge(symbol,raw,intraday):
    if not active():
        return raw
    quote(symbol)
    item = _active.get()["items"][symbol.upper()]
    tail = item["hourly" if intraday else "daily"].copy()
    if item.get('provider') == 'yfinance' or intraday and alert_source_policy.current().get('candle_session') == 'extended':
        return tail  # Never seed an extended EMA with regular-only history.
    if intraday:
        tail.index = tail.index.tz_convert(ET).tz_localize(None)
    if raw is None or raw.empty:
        return tail
    old = raw.copy()
    idx = pd.DatetimeIndex(old.index)
    if idx.tz is not None:
        idx = idx.tz_convert(ET).tz_localize(None) if intraday else idx.tz_localize(None)
    old.index = idx
    old = old.loc[old.index<=tail.index[-1]]
    merged = pd.concat([old,tail]).sort_index(kind="stable")
    return merged.loc[~merged.index.duplicated(keep="last")]


def workers(ex,symbols,fn):
    from concurrent.futures import as_completed
    for i in range(0,len(symbols),8):
        batch = {ex.submit(copy_context().run,fn,s):s for s in symbols[i:i+8]}
        for future in as_completed(batch):
            yield future,batch[future]


def query_daily(symbol, daily):
    quote(symbol)
    current = _active.get()["items"][symbol.upper()]["current"]
    if current is None:
        return daily
    return pd.concat([daily,current])


def provisional(symbol):
    state = _active.get() or {}
    return state.get("items",{}).get(symbol.upper(),{}).get("current") is not None

