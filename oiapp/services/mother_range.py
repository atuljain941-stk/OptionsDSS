"""Weekly mother-range context and closed-hour breaks; no provider or database IO."""
import hashlib
import numpy as np
import pandas as pd
from .market_clock import market_now
from .mrt_bars import schedule_for
from .price_action_patterns import completed_frame, integer

ET = 'America/New_York'
FIELDS = {
    'active': ('boolean', 'A mother with at least minInside completed inside weeks.'),
    'mother_high': ('price', 'High of the original mother week, retained through nested inside weeks.'),
    'mother_low': ('price', 'Low of the original mother week.'),
    'inside_high': ('price', 'High of the MOST RECENT completed inside week; bullish trigger level.'),
    'inside_low': ('price', 'Low of the MOST RECENT completed inside week; bearish trigger level.'),
    'inside_count': ('integer', 'Consecutive completed weeks strictly contained by the same mother.'),
    'mother_time': ('text', 'Mother week label.'),
    'inside_time': ('text', 'Latest inside week label.'),
    'bull_break': ('boolean', 'Latest completed 1H close crosses above the latest inside high.'),
    'bear_break': ('boolean', 'Latest completed 1H close crosses below the latest inside low.'),
    'signal_close': ('price', 'Latest completed hourly close.'),
    'signal_time': ('text', 'Timezone-qualified hourly completion time.'),
    'event_id': ('text', 'Stable symbol/setup/direction/hour identifier; empty without a break.'),
    'data_status': ('text', 'Completion, history or session diagnostic.'),
}


def weekly_range(weekly, max_weeks=52, min_inside=1):
    """Preserve the outer mother; an outside/equal-boundary week resets it.

    Input must already contain only completed PRIOR weeks. Process the known
    history before applying the age bound so a long-lived mother is not
    silently replaced by an arbitrary nested week at the lookback boundary.
    """
    out = dict(active=False, mother_high=None, mother_low=None, inside_high=None,
               inside_low=None, inside_count=0, mother_time=None, inside_time=None)
    if weekly is None or len(weekly) < 2:
        return out
    mother = 0
    count = 0
    for i in range(1, len(weekly)):
        bar, parent = weekly.iloc[i], weekly.iloc[mother]
        if bar.High < parent.High and bar.Low > parent.Low:
            count += 1
        else:
            mother, count = i, 0
    if not count or len(weekly)-1-mother > max_weeks:
        return out
    parent, inside = weekly.iloc[mother], weekly.iloc[-1]
    out.update(active=count >= min_inside, mother_high=float(parent.High),
               mother_low=float(parent.Low), inside_high=float(inside.High),
               inside_low=float(inside.Low), inside_count=count,
               mother_time=str(weekly.index[mother]), inside_time=str(weekly.index[-1]))
    return out


def hourly_frame(ctx, now):
    """Close/session filter for regular or explicitly selected extended hours."""
    from .alert_source_policy import current
    session = current().get('candle_session', 'regular')
    cache = ctx.setdefault('_mother_hours', {})
    if session in cache:
        return cache[session]
    series = (ctx.get('timeframes', {}).get('1h') or {}).get('series') or {}
    if not all(isinstance(series.get(k), pd.Series) for k in ('open', 'high', 'low', 'close')):
        return None, 'Missing hourly OHLC'
    f = pd.DataFrame({k.title(): series[k] for k in ('open', 'high', 'low', 'close')})
    if not isinstance(f.index, pd.DatetimeIndex) or f.empty or f.index.hasnans or f.index.has_duplicates or not f.index.is_monotonic_increasing:
        return None, 'Invalid hourly timestamps'
    idx = f.index.tz_localize(ET) if f.index.tz is None else f.index.tz_convert(ET)
    days = idx.tz_localize(None).normalize()
    end = max(now.date(), days[-1].date()).isoformat()
    if session == 'extended':
        from .alert_source_policy import windows
        records = [(d, pair[0], pair[1]) for d in pd.date_range(days[0], end)
                   for pair in windows(str(d.date()), True)]
        schedule = pd.DataFrame(records, columns=['day', 'market_open', 'market_close']).set_index('day')
    else:
        schedule = schedule_for(days[0].year, end)
    if schedule.empty:
        return None, 'No trading sessions'
    opened = pd.DatetimeIndex(days.map(schedule.market_open))
    ended = pd.DatetimeIndex(days.map(schedule.market_close))
    left = idx.tz_convert('UTC')
    right = (left+pd.Timedelta(hours=1)).where(left+pd.Timedelta(hours=1) <= ended, ended)
    valid = opened.notna() & (left >= opened) & (left < ended) & (right <= now)
    f.index = idx
    f = f.loc[valid].copy()
    f['_closed_at'] = right[valid]
    if len(f):
        values = f[['Open', 'High', 'Low', 'Close']].apply(pd.to_numeric, errors='coerce')
        if (not np.isfinite(values.to_numpy()).all() or not (values > 0).all().all()
                or not (values.High >= values.max(axis=1)).all()
                or not (values.Low <= values.min(axis=1)).all()):
            return None, 'Invalid completed hourly OHLC'
        f[['Open', 'High', 'Low', 'Close']] = values
    # Native starts must be session-aligned. This also catches provider grids
    # incompatible with the selected session instead of guessing completion.
    expected = []
    for row in schedule.itertuples():
        starts = pd.date_range(row.market_open, row.market_close, freq='h', inclusive='left')
        expected.extend((t, min(t+pd.Timedelta(hours=1), row.market_close))
                        for t in starts if min(t+pd.Timedelta(hours=1), row.market_close) <= now)
    if len(expected) < 2 or len(f) < 2:
        return None, 'Insufficient completed hourly history'
    last_two = pd.DatetimeIndex([p[0] for p in expected[-2:]])
    if not f.index[-2:].tz_convert('UTC').equals(last_two.tz_convert('UTC')):
        return None, 'Missing/stale or misaligned completed hourly candles'
    f['_sequence'] = pd.Series(range(len(expected)), index=pd.DatetimeIndex([p[0] for p in expected])).reindex(f.index).to_numpy()
    cache[session] = (f, 'OK')
    return cache[session]


def evaluate(ctx, max_weeks=52, min_inside=1, shift=0):
    now = pd.Timestamp(ctx.setdefault('_price_action_asof', market_now()))
    if now.tzinfo is None:
        raise ValueError('MotherRange as-of must include a timezone')
    weekly, status = completed_frame(ctx, '1w')
    out = dict(weekly_range(None), bull_break=False, bear_break=False,
               signal_close=None, signal_time=None, event_id='', data_status=status)
    hourly, hstatus = hourly_frame(ctx, now)
    if weekly is None or hourly is None:
        out['data_status'] = status if weekly is None else hstatus
        return out
    if shift:
        hourly = hourly.iloc[:-shift] if shift < len(hourly) else hourly.iloc[:0]
    if len(hourly) < 2:
        out['data_status'] = 'Insufficient completed hourly history'
        return out
    latest, previous = hourly.iloc[-1], hourly.iloc[-2]
    if latest['_sequence']-previous['_sequence'] != 1:
        out['data_status'] = 'Missing previous completed hourly candle'
        return out
    # Freeze the weekly setup for the entire trigger week, including its
    # Friday closing candle. Shift/Lookback replay this same causal cutoff.
    week = hourly.index[-1].tz_convert(ET).tz_localize(None).to_period('W-SUN')
    periods = weekly.index.tz_localize(None).to_period('W-SUN')
    prior = weekly.loc[periods < week]
    out.update(signal_close=float(latest.Close), signal_time=latest._closed_at.tz_convert(ET).isoformat())
    if prior.empty or prior.index[-1].to_period('W-SUN') != week-1:
        out['data_status'] = 'Missing most recent completed week'
        return out
    # Gaps in weekly observations cannot count as consecutive inside weeks.
    periods = prior.index.to_period('W-SUN')
    if len(periods) > 1:
        gaps = np.flatnonzero(np.diff(periods.asi8) != 1)
        if len(gaps):
            prior = prior.iloc[int(gaps[-1])+1:]
    out.update(weekly_range(prior, max_weeks, min_inside), data_status='OK')
    if out['active']:
        out['bull_break'] = previous.Close <= out['inside_high'] < latest.Close
        out['bear_break'] = previous.Close >= out['inside_low'] > latest.Close
        if out['bull_break'] or out['bear_break']:
            side = 'bull' if out['bull_break'] else 'bear'
            identity = '|'.join(map(str, [ctx.get('symbol', ''), out['mother_time'],
                               out['inside_time'], side, out['signal_time']]))
            out['event_id'] = hashlib.sha256(identity.encode()).hexdigest()[:24]
    return out


def query_value(ctx, field, values=(), shift=0):
    field = str(field).strip().lower()
    if field not in FIELDS:
        raise ValueError('Unknown MotherRange field: '+field)
    if len(values) > 2:
        raise ValueError('MotherRange accepts field[, maxWeeks, minInside]')
    args = [52, 1]
    args[:len(values)] = values
    max_weeks = integer(args[0], 'maxWeeks', 1, 520)
    min_inside = integer(args[1], 'minInside', 1, max_weeks)
    shift = integer(shift, 'shift', 0, 10000)
    key = (max_weeks, min_inside, shift)
    cache = ctx.setdefault('_mother_range', {})
    if key not in cache:
        cache[key] = evaluate(ctx, max_weeks, min_inside, shift)
    return cache[key][field]


def columns():
    return [{'label': 'Symbol', 'expr': 'symbol', 'format': 'text', 'locked': True}]+[
        {'label': label, 'expr': f'MotherRange("{field}", 52, 1)', 'format': fmt}
        for label, field, fmt in [
            ('Mother high', 'mother_high', 'price'), ('Mother low', 'mother_low', 'price'),
            ('Inside weeks', 'inside_count', 'integer'), ('Inside high', 'inside_high', 'price'),
            ('Inside low', 'inside_low', 'price'), ('1H close', 'signal_close', 'price'),
            ('Confirmed at', 'signal_time', 'text'), ('Mother week', 'mother_time', 'text'),
            ('Inside week', 'inside_time', 'text'), ('Event ID', 'event_id', 'text'),
            ('Data status', 'data_status', 'text')]]


PRESETS = [dict(name=f'Weekly Mother Range - {side} 1H Inside Break',
                category='Price action / Weekly inside bars',
                description=f'{side} completed 1H cross of the latest inside week within a retained multiweek mother range.',
                query_text=f'MotherRange("{field}", 52, 1)', columns=columns())
           for side, field in [('Bullish', 'bull_break'), ('Bearish', 'bear_break')]]
