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

_active = ContextVar("scan_prices", default=None)
_cache = OrderedDict()
_lock = Lock()
TTL = pd.Timedelta(hours=2)
COLS = ["Open","High","Low","Close","Volume"]
AGG = dict(zip(COLS, ["first","max","min","last","sum"]))


def scoped(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        token = _active.set({})
        try:
            result = fn(*args, **kwargs)
            if isinstance(result,dict) and _active.get():
                result.setdefault("prices", summary())
            return result
        finally:
            _active.reset(token)
    return run


def active():
    return _active.get() is not None


def summary():
    state = _active.get() or {}
    return {k:state.get(k,0) for k in ("cached","refreshed","unavailable")}


def quote(symbol):
    if not active():
        return None
    item = _active.get().get("items",{}).get(symbol.upper())
    if item is None:
        raise ValueError("Fresh market prices unavailable for "+symbol)
    return item["quote"]


def _download(symbols):
    return yf.download(symbols, period="1mo", interval="1h", group_by="ticker",
                       auto_adjust=False, progress=False, threads=4, prepost=False,
                       ignore_tz=False, timeout=7)


def _sessions(now):
    end = now.date()
    cal = schedule_for((end-timedelta(days=45)).year,str(end))
    return cal.loc[cal.market_open<=now].tail(24)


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


def prepare(symbols, now=None, budget=90):
    """Share successful batches across sources. Never fall back to stale data."""
    state = _active.get()
    if state is None:
        raise RuntimeError("Missing scan scope")
    now = pd.Timestamp(now or datetime.now(ET)).tz_convert(ET)
    symbols = list(dict.fromkeys(s.upper() for s in symbols))
    items = {}
    state.update(items=items,cached=0,refreshed=0,unavailable=len(symbols))
    if not symbols:
        return []
    cal = _sessions(now)
    close = cal.iloc[-1].market_close
    deadline = monotonic()+min(90,budget)
    if not _lock.acquire(timeout=5):
        return []
    try:
        missing = []
        for sym in symbols:
            item = _cache.get(sym)
            if (item and item["session"]==close and
                    pd.Timedelta(0)<=min(now,close)-item["asof"]<=TTL and
                    not (item["asof"]<close<=now) and
                    not (item["asof"]<cal.iloc[-1].market_open+pd.Timedelta(hours=1)<=now)):
                items[sym] = item
                _cache.move_to_end(sym)
            else:
                missing.append(sym)
        state["cached"] = len(items)
        for start in range(0,len(missing),32):
            if monotonic()>deadline:
                break
            batch = missing[start:start+32]
            try:
                data = _download(batch)
            except Exception:
                logging.getLogger(__name__).warning("Scanner price batch unavailable",exc_info=True)
                continue
            for sym in batch:
                try:
                    df = data[sym] if isinstance(data.columns,pd.MultiIndex) else data
                    if df is data and len(batch)!=1:
                        continue
                    items[sym] = _cache[sym] = _parse(df,cal,now)
                    _cache.move_to_end(sym)
                    if len(_cache)>1800:
                        _cache.popitem(last=False)
                except (KeyError,ValueError,TypeError,IndexError,AttributeError):
                    continue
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
