"""Bounded, shared-connection candle reads for MRT Live. No browser workers."""
from datetime import datetime, timedelta
from functools import lru_cache
import math
from time import monotonic
from zoneinfo import ZoneInfo

import pandas as pd

from .mrt_monitor_engine import MINUTES

ET = ZoneInfo("America/New_York")
ROOTS = {r: "CME Globex Equity" for r in
         ("ES", "MES", "NQ", "MNQ", "RTY", "M2K", "YM", "MYM")}
ROOTS.update(MGC="CMEGlobex_Gold", GC="CMEGlobex_Gold", MBT="CME Globex Crypto",
             BTC="CME Globex Crypto")
_cache = {}
_contracts = {}
POLICY_VERSION = 2


def session_mode(item, tf=None):
    if item["symbol"].startswith("/"):
        return "futures"
    # Standard daily/weekly stock candles use the regular-session close.
    return "regular" if tf in ("1d", "1w") else item.get("session", "regular")


def base_interval(tf):
    # Native hourly candles need not start at the exchange's session open.
    # Half-hour candles align with both US equity and Globex session opens.
    return "1d" if tf in ("1d", "1w") else "30m" if MINUTES[tf] >= 30 else tf


def policy(item, tf):
    from .price_fallback import enabled
    return f'{POLICY_VERSION}:{item["calendar"]}:{session_mode(item, tf)}:{base_interval(tf)}:yf{int(enabled())}'


@lru_cache(maxsize=48)
def calendar(name, start, end, extended=False):
    import pandas_market_calendars as mcal
    market = mcal.get_calendar(name)
    if extended:
        cal = market.schedule(start_date=start, end_date=end,
                              market_times=["pre", "market_open", "market_close", "post"])
        if "pre" not in cal or "post" not in cal:
            raise ValueError("Extended hours unavailable for this exchange calendar")
        cal = cal.copy()
        cal["regular_open"], cal["regular_close"] = cal.market_open, cal.market_close
        cal["market_open"], cal["market_close"] = cal.pre, cal.post
        return cal
    return market.schedule(start_date=start, end_date=end)


def schedule(item, now, days=10, tf=None):
    return calendar(item["calendar"], str((now-timedelta(days=days)).date()),
                    str((now+timedelta(days=10)).date()), session_mode(item, tf) == "extended")


def in_session(item, now):
    cal = schedule(item, now)
    live = cal.loc[(cal.market_open <= now) & (cal.market_close > now)]
    if live.empty:
        return False
    row = live.iloc[-1]
    return not (pd.notna(row.get("break_start")) and
                row.break_start <= now < row.break_end)


def buckets(cal, width, unit):
    """Yield session-anchored boundaries, excluding exchange break intervals."""
    span = pd.Timedelta(minutes=width)
    step = pd.Timedelta(minutes=unit)
    for _, row in cal.iterrows():
        left = row.market_open
        while left < row.market_close:
            right = min(left+span, row.market_close)
            expected = pd.date_range(left, right, freq=step, inclusive="left")
            if pd.notna(row.get("break_start")):
                expected = expected[(expected < row.break_start) | (expected >= row.break_end)]
            if len(expected):
                yield left, right, expected
            left += span


def complete(raw, cal, tf, unit, now, *, forming=False):
    """Reject forming, invalid and incomplete candles. Output index is close time."""
    cols = ["Open", "High", "Low", "Close"]
    if raw is None or raw.empty:
        raise ValueError("No provider candles")
    f = raw[cols].astype(float).sort_index()
    if f.index.tz is None:
        raise ValueError("Candle timestamps lack timezone")
    # pandas 3 uses microseconds for some constructors and nanoseconds for
    # others. Integer timestamp comparisons must explicitly share a unit.
    f.index = f.index.as_unit("ns")
    good = ((f > 0) & (f < float("inf"))).all(axis=1)
    good &= f.High >= f[["Open", "Close"]].max(axis=1)
    good &= f.Low <= f[["Open", "Close"]].min(axis=1)
    good &= f.High >= f.Low
    f = f.loc[good & ~f.index.duplicated(keep=False)]
    result = []
    ends = []
    if tf in ("1d", "1w"):
        if forming:
            return f.iloc[:0]
        # Provider daily labels use the UTC trading date; futures midnight
        # candles also fall inside their corresponding overnight session.
        daily = f.copy()
        daily.index = daily.index.tz_convert("UTC").normalize().tz_localize(None)
        daily = daily[~daily.index.duplicated(keep=False)]
        eligible = cal.loc[cal.market_close <= now]
        for day, row in eligible.iterrows():
            if day in daily.index:
                result.append(daily.loc[day].tolist())
                ends.append(row.market_close)
        out = pd.DataFrame(result, columns=cols, index=pd.DatetimeIndex(ends, tz="UTC"))
        if tf == "1w" and not out.empty:
            labels = out.index.tz_convert(ET).tz_localize(None).to_period("W-FRI")
            parts = []
            for label, group in out.groupby(labels):
                sessions = cal.loc[(cal.index >= label.start_time) & (cal.index <= label.end_time)]
                if not sessions.empty and sessions.market_close.max() <= now and len(group) == len(sessions):
                    parts.append((sessions.market_close.max(), group.Open.iloc[0], group.High.max(),
                                  group.Low.min(), group.Close.iloc[-1]))
            out = pd.DataFrame([p[1:] for p in parts], columns=cols,
                               index=pd.DatetimeIndex([p[0] for p in parts], tz="UTC"))
        return out
    if f.empty:
        return f
    # Vectorized assignment avoids scanning thousands of historical buckets on
    # each symbol's live tick. Valid alignment + exact counts rejects holes.
    import numpy as np
    session_opens = pd.DatetimeIndex(cal.market_open).as_unit("ns")
    positions = np.searchsorted(session_opens.asi8, f.index.asi8, side="right")-1
    valid = positions >= 0
    positions = np.maximum(positions, 0)
    opens = pd.DatetimeIndex(cal.market_open.iloc[positions]).as_unit("ns")
    closes = pd.DatetimeIndex(cal.market_close.iloc[positions]).as_unit("ns")
    span = pd.Timedelta(minutes=MINUTES[tf])
    step = pd.Timedelta(minutes=unit)
    elapsed = f.index-opens
    left = opens+(elapsed//span)*span
    right = pd.DatetimeIndex(np.minimum((left+span).asi8, closes.asi8), tz="UTC")
    valid &= (f.index < closes) & (elapsed % step == pd.Timedelta(0))
    if forming:
        valid &= (left <= now) & (right > now) & (f.index <= now)
        count_end = pd.DatetimeIndex(np.minimum(right.asi8, (pd.Timestamp(now)+pd.Timedelta(1, "ns")).value), tz="UTC")
    else:
        valid &= right <= now
        count_end = right
    expected = np.ceil((count_end-left)/step).astype(int)
    if "break_start" in cal:
        bs = pd.DatetimeIndex(cal.break_start.iloc[positions]).as_unit("ns")
        be = pd.DatetimeIndex(cal.break_end.iloc[positions]).as_unit("ns")
        valid &= bs.isna() | (f.index < bs) | (f.index >= be)
        # Count aligned base-candle starts that fall inside a break.
        begin = np.maximum(np.ceil((bs-left)/step), 0)
        end = np.minimum(np.ceil((be-left)/step), expected)
        removed = np.where(bs.isna(), 0, np.maximum(end-begin, 0))
        expected = expected-removed
    work = f.loc[valid].copy()
    work["end"] = right[valid]
    work["expected"] = expected[valid]
    groups = work.groupby("end")
    out = groups.agg(Open=("Open", "first"), High=("High", "max"),
                     Low=("Low", "min"), Close=("Close", "last"))
    return out.loc[groups.size() == groups.expected.first()]


def expected_close(cal, tf, unit, now):
    if tf in ("1d", "1w"):
        eligible = cal.loc[cal.market_close <= now]
        if tf == "1w":
            periods = cal.index.to_period("W-FRI")
            eligible = cal.groupby(periods).market_close.max()
            eligible = eligible.loc[eligible <= now]
            return eligible.iloc[-1] if len(eligible) else None
        return eligible.market_close.iloc[-1] if len(eligible) else None
    return max((right for _, right, _ in buckets(cal.tail(10), MINUTES[tf], unit) if right <= now), default=None)


def bar_start(cal, tf, end):
    end = pd.Timestamp(end)
    eligible = cal.loc[(cal.market_open < end) & (cal.market_close >= end)]
    if eligible.empty:
        return None
    opened = eligible.market_open.iloc[-1]
    if tf in ("1d", "1w"):
        return opened.isoformat()
    span = pd.Timedelta(minutes=MINUTES[tf])
    return (opened+((end-opened-pd.Timedelta(1, "ns"))//span)*span).isoformat()


def resolve(item, now):
    """Resolve a root at least hourly. Never fall back to an unverified root."""
    symbol = item["symbol"]
    if not symbol.startswith("/"):
        return symbol
    root = symbol[1:]
    cached = _contracts.get(symbol)
    if cached and cached[0] > monotonic() and cached[2] > now:
        return cached[1]
    from tastytrade.instruments import Future
    from .tastytrade_feed import feed

    async def lookup():
        session = feed.get_session()
        if root in ROOTS:
            found = await Future.get(session, product_codes=[root])
        else:
            found = await Future.get(session, symbols=[symbol])
        found = found if isinstance(found, list) else [found]
        valid = [f for f in found if f and getattr(f, "active", False)
                 and getattr(f, "is_tradeable", True) is not False
                 and not getattr(f, "is_closing_only", False)
                 and f.stops_trading_at > now and getattr(f, "streamer_symbol", None)]
        if not valid:
            raise ValueError("Active futures contract unavailable")
        valid.sort(key=lambda f: (not getattr(f, "active_month", False), f.stops_trading_at))
        f = valid[0]
        return f.symbol, f.stops_trading_at

    import asyncio
    contract, expiry = feed.run_coro(asyncio.wait_for(lookup(), timeout=4), timeout=5)
    _contracts[symbol] = (monotonic()+3600, contract, expiry)
    return contract


def load(item, tf, now, *, warmup=True, history_bars=None, include_volume=False, history_days=None, output_bars=1200, cache_only=False):
    """Refresh before source evaluation; reuse a base stream only within that run."""
    from . import alert_source_policy
    source_policy = alert_source_policy.current()
    cache_only = cache_only or bool(source_policy and not source_policy.get("refresh_before_run", True))
    reads = alert_source_policy.fresh_reads()
    force = bool(source_policy.get("refresh_before_run") and not cache_only)
    from .tastytrade_feed import feed
    contract = resolve(item, now)
    width = MINUTES[tf]
    base = base_interval(tf)
    unit = MINUTES[base]
    count = 650 if warmup else 120
    if history_bars is not None:
        if type(history_bars) is not int or not 20 <= history_bars <= 650:
            raise ValueError('history_bars must be an integer from 20 to 650')
        count = history_bars
    mode = session_mode(item, tf)
    daily_minutes = 1380 if mode == "futures" else 960 if mode == "extended" else 390
    days = max(10, math.ceil(count*width/daily_minutes*1.8))
    if tf == "1d":
        days = 1200 if history_bars is None else max(45, math.ceil(count*1.8))
    if tf == "1w":
        days = 4600
    if history_days is not None:
        if type(history_days) is not int or not 1 <= history_days <= 5000:
            raise ValueError('history_days must be an integer from 1 to 5000')
        days = max(days, history_days)
    if type(output_bars) is not int or not 60 <= output_bars <= 16000:
        raise ValueError('output_bars must be an integer from 60 to 16000')
    key = (contract, base, item["calendar"], mode)
    old = _cache.get(key)
    run_due = force and (reads is None or reads.get(key) is not old or old is None)
    need_volume = include_volume and old is not None and ('Volume' not in old['raw'] or old['raw']['Volume'].tail(30).isna().any())
    ttl = max(15, min(60, int(item.get("refresh", 60))))
    # A larger setup timeframe may require more history than an earlier read.
    if not run_due and old and now.timestamp()-old["fetched"] < 60 and old.get("error"):
        raise ValueError(old["error"])
    cal = schedule(item, now, days+10, tf=tf)
    cut = pd.Timestamp(now)-pd.Timedelta(seconds=5)
    expected = expected_close(cal, tf, unit, cut)
    # A forming candle cached just BEFORE its close must never become a final
    # signal merely because time passed. Read again after the close/grace.
    close_due = bool(old and expected is not None and old['fetched'] < expected.timestamp()+5)
    refresh_needed = run_due or need_volume or not old or old['days'] < days or close_due or (not cache_only and now.timestamp()-old['fetched'] >= ttl)
    if cache_only and refresh_needed:
        raise ValueError('Fresh completed candles are not cached; enable live refresh or update the shared candle feed')
    if refresh_needed:
        full_start = start = now-timedelta(days=days)
        if old and not need_volume and old.get('source','tastytrade') == 'tastytrade' and old["days"] >= days and not old["raw"].empty:
            start = old["raw"].index[-1].to_pydatetime()-timedelta(minutes=unit*2)
        try:
            from .price_fallback import candle_events
            events, source, primary_error = candle_events(feed, contract, base, start,
                                      fallback_start=full_start, extended_hours=mode != "regular",
                                      idle_timeout=.6, overall_timeout=5)
            rows = {}
            for event in events:
                if event.time:
                    rows[int(event.time)] = [getattr(event, c.lower(), None) for c in ("Open", "High", "Low", "Close", "Volume")]
            raw = pd.DataFrame.from_dict(rows, orient="index", columns=["Open", "High", "Low", "Close", "Volume"])
            raw.index = pd.to_datetime(raw.index, unit="ms", utc=True)
            if raw.empty:
                raise ValueError("Provider returned no candles")
            if old and old.get('source','tastytrade') == source and old["days"] >= days:
                raw = pd.concat([old["raw"], raw])
                raw = raw[~raw.index.duplicated(keep="last")]
            old = dict(raw=raw.sort_index().tail(16000), days=days, fetched=now.timestamp(),
                       source=source, primary_error=primary_error)
            _cache[key] = old
            if force and reads is not None:
                reads[key] = old
        except Exception as exc:
            _cache[key] = dict(raw=old["raw"] if old else pd.DataFrame(), days=0,
                               fetched=now.timestamp(), error="Provider unavailable: "+type(exc).__name__)
            raise ValueError("Provider unavailable: "+type(exc).__name__) from exc
    if old.get("error"):
        raise ValueError(old["error"])
    # Bound memory when the saved universe changes or contracts roll.
    for stale in list(_cache):
        if now.timestamp()-_cache[stale]["fetched"] > 86400:
            del _cache[stale]
    bars = complete(old["raw"], cal, tf, unit, cut)
    if bars.empty or expected is None or bars.index[-1] != expected:
        last = bars.index[-1].isoformat() if len(bars) else "none"
        want = expected.isoformat() if expected is not None else "none"
        raise ValueError(f"Incomplete {tf}: last close {last}; expected {want}")
    bars = bars.tail(output_bars)
    if include_volume:
        bars['Volume'] = aligned_volume(old['raw'], bars, cal, tf, unit)
    developing = None
    if item.get("show_developing") and tf not in ("1d", "1w") and bars.index[-1] == expected_close(cal, tf, unit, now):
        provisional = complete(old["raw"], cal, tf, unit, now, forming=True)
        if len(provisional):
            row = provisional.iloc[-1]
            developing = dict(bar=provisional.index[-1].isoformat(),
                              **{k: float(row[k]) for k in ("Open", "High", "Low", "Close")})
    bars.attrs.update(contract=contract, received=old["fetched"], source=old.get('source','tastytrade'),
                      primary_error=old.get('primary_error'),
                      session=mode, base=base, developing=developing)
    return bars


def aligned_volume(raw, bars, cal, tf, unit):
    """Unknown source volume remains NaN; aggregate the exact OHLC session grid."""
    if 'Volume' not in raw:
        return pd.Series(float('nan'), index=bars.index)
    volumes = pd.to_numeric(raw['Volume'], errors='coerce')
    volumes = volumes.where((volumes >= 0) & (volumes < float('inf')))
    values = {}
    if tf in ('1d', '1w'):
        daily = volumes.copy()
        daily.index = daily.index.tz_convert('UTC').normalize().tz_localize(None)
        for end in bars.index:
            days = cal.index[cal.market_close == end] if tf == '1d' else cal.index[cal.index.to_period('W-FRI') == end.tz_convert('America/New_York').tz_localize(None).to_period('W-FRI')]
            selected = daily.reindex(days)
            values[end] = selected.sum(min_count=len(days)) if len(days) else float('nan')
    else:
        wanted = set(bars.index)
        for _, end, slots in buckets(cal, MINUTES[tf], unit):
            if end in wanted:
                values[end] = volumes.reindex(slots).sum(min_count=len(slots))
    return pd.Series(values, index=bars.index, dtype=float)

