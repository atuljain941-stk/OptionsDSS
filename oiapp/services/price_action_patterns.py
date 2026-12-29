"""Read-only, completed-candle flag and ordered CISD -> MSS primitives.

Input is the scanner's native OHLC snapshot, not a new provider request.
Completion uses the app's US-equity/NYSE calendar and native bar labels.
"""
import hashlib
import math
import numpy as np
import pandas as pd
from .market_clock import market_now
from .mrt_bars import schedule_for

VERSION = 'price-action-sequence-v1'
TIMEFRAMES = ('2m', '5m', '15m', '1h', '2h', '4h', '1d', '1w', '1m', '3m')
FIELDS = frozenset(('match', 'status', 'direction', 'cisd_level', 'structure_level',
    'invalidation', 'cisd_time', 'mss_time', 'entry', 'signal_age', 'event_id',
    'last_completed_at', 'data_status', 'engine_version'))


def integer(value, name, lo, hi):
    try:
        number = float(value)
    except (TypeError, ValueError):
        raise ValueError(name + ' must be an integer') from None
    if not math.isfinite(number) or number != int(number) or not lo <= number <= hi:
        raise ValueError(f'{name} must be an integer from {lo} to {hi}')
    return int(number)


def side_sign(side):
    value = str(side).lower().strip()
    if value in ('bull', 'bullish', 'long'): return 1
    if value in ('bear', 'bearish', 'short'): return -1
    raise ValueError('Side must be bull or bear')


def completed_frame(ctx, tf, shift=0):
    """Cache completion once per symbol/timeframe; shift counts CLOSED bars.

    Intraday labels mark bucket starts (including midnight-anchored 2H/4H
    resampling). Weekly/monthly/quarterly labels fall inside their period.
    Never infer that the newest bar is closed simply because it exists.
    """
    if tf not in TIMEFRAMES: raise ValueError('Unsupported timeframe: ' + str(tf))
    shift = integer(shift, 'shift', 0, 10000)
    if tf in ctx.get('_historical_candles',{}):
        bars=ctx['_historical_candles'][tf]
        bars=bars.loc[bars._closed_at<=pd.Timestamp(ctx['_price_action_asof'])]
        return (bars.iloc[:-shift] if shift else bars),'OK'
    cache = ctx.setdefault('_price_action_frames', {})
    if tf not in cache:
        series = ((ctx.get('timeframes', {}).get(tf) or {}).get('series') or {})
        result, status = None, 'Missing/invalid OHLC timestamps'
        if all(isinstance(series.get(k), pd.Series) for k in ('open', 'high', 'low', 'close')):
            frame = pd.DataFrame({k.title(): series[k] for k in ('open', 'high', 'low', 'close')})
            idx = frame.index
            if (isinstance(idx, pd.DatetimeIndex) and not idx.hasnans and
                    not idx.has_duplicates and idx.is_monotonic_increasing and len(idx)):
                now = pd.Timestamp(ctx.setdefault('_price_action_asof', market_now()))
                if now.tzinfo is None: raise ValueError('Price-action as-of must include a timezone')
                local = idx.tz_localize('America/New_York') if idx.tz is None else idx.tz_convert('America/New_York')
                # Include the entire last labelled period for holiday-aware HTF completion.
                end_year = max(local[-1].year, now.year)
                schedule = schedule_for(local[0].year, f'{end_year + 1}-01-07')
                days = local.tz_localize(None).normalize()
                intraday = tf in ('2m', '5m', '15m', '1h', '2h', '4h')
                if intraday:
                    step = pd.Timedelta(minutes={'2m': 2, '5m': 5, '15m': 15, '1h': 60, '2h': 120, '4h': 240}[tf])
                    opens = pd.DatetimeIndex(days.map(schedule.market_open))
                    ends = pd.DatetimeIndex(days.map(schedule.market_close))
                    right = local + step
                    right = right.where(right <= ends, ends)
                    # Exclude buckets entirely outside the regular session.
                    valid = opens.notna() & (local < ends) & (right > opens)
                    closed_at = pd.to_datetime(right.where(valid, pd.NaT), utc=True)
                else:
                    freq = {'1d': 'D', '1w': 'W-SUN', '1m': 'M', '3m': 'Q-DEC'}[tf]
                    period_closes = schedule.market_close.groupby(schedule.index.to_period(freq)).max()
                    closed_at = pd.to_datetime(days.to_period(freq).map(period_closes), utc=True)
                mask = closed_at.notna() & (closed_at <= now)
                result = frame.loc[mask].copy()
                result['_closed_at'] = closed_at[mask]
                values = result[['Open', 'High', 'Low', 'Close']].apply(pd.to_numeric, errors='coerce')
                valid = (len(values) and np.isfinite(values.to_numpy()).all() and
                         (values > 0).all().all() and (values.High >= values.max(axis=1)).all() and
                         (values.Low <= values.min(axis=1)).all())
                if valid:
                    result[['Open', 'High', 'Low', 'Close']] = values
                    status = 'OK'
                else:
                    result, status = None, 'Missing/invalid completed OHLC'
        cache[tf] = result, status
    frame, status = cache[tf]
    if frame is not None and shift:
        frame = frame.iloc[:-shift] if shift < len(frame) else frame.iloc[:0]
    return frame, status


def flag_result(ctx, direction, pole_pct=15, pole_bars=10, flag_bars=8,
                max_retrace_pct=50, tf='1d', shift=0):
    sign = side_sign(direction)
    pole_bars = integer(pole_bars, 'poleBars', 2, 500)
    flag_bars = integer(flag_bars, 'flagBars', 2, 100)
    pole_pct, max_retrace_pct = float(pole_pct), float(max_retrace_pct)
    if not math.isfinite(pole_pct) or pole_pct <= 0: raise ValueError('polePct must be positive')
    if not math.isfinite(max_retrace_pct) or not 0 < max_retrace_pct <= 50:
        raise ValueError('flagMaxRetracePct must be greater than zero and at most 50')
    cache = ctx.setdefault('_price_action_flags', {})
    key = (sign, pole_pct, pole_bars, flag_bars, max_retrace_pct, tf, shift)
    if key in cache: return cache[key]
    frame, status = completed_frame(ctx, tf, shift)
    out = dict(detected=False, breakout=False, data_status=status)
    if frame is not None and len(frame) >= pole_bars + flag_bars + 1:
        work = frame.iloc[-(pole_bars + flag_bars + 1):]
        pole, flag, signal = work.iloc[:pole_bars], work.iloc[pole_bars:-1], work.iloc[-1]
        pole_hi, pole_lo = float(pole.High.max()), float(pole.Low.min())
        span = pole_hi - pole_lo
        pole_open = float(pole.Open.iloc[0])
        move = (float(pole.Close.iloc[-1]) - pole_open) / pole_open * 100
        flag_hi, flag_lo = float(flag.High.max()), float(flag.Low.min())
        retrace = (pole_hi - flag_lo if sign == 1 else flag_hi - pole_lo)
        limit = span * max_retrace_pct / 100
        signal_depth = pole_hi - signal.Low if sign == 1 else signal.High - pole_lo
        valid = bool(span > 0 and sign * move >= pole_pct and 0 < retrace <= limit and signal_depth <= limit)
        breakout = bool(signal.Close > flag_hi if sign == 1 else signal.Close < flag_lo)
        out.update(detected=valid, breakout=valid and breakout, pole_move_pct=move,
                   retrace_pct=retrace / span * 100 if span > 0 else None,
                   flag_high=flag_hi, flag_low=flag_lo)
    elif frame is not None:
        out['data_status'] = 'Insufficient completed pole/flag history'
    cache[key] = out
    return out


def scan_sequence(frame, sign, lookback, max_wait, signal_age, pivot_bars, require_mss=True):
    """Replay causally: opposing delivery -> CISD -> a LATER MSS close.

    Pivots become eligible only after pivot_bars right candles close. The
    pivot and invalidation are frozen at CISD. Stop breaches take precedence
    over confirmation on the same candle. No swing discovered later can
    retroactively supply a missing structure level.
    """
    out = dict(match=False, status='No sequence', direction='Bullish' if sign == 1 else 'Bearish',
               cisd_level=None, structure_level=None, invalidation=None, cisd_time=None,
               mss_time=None, entry=None, signal_age=None, event_id=None,
               data_status='OK', engine_version=VERSION,
               last_completed_at=str(frame._closed_at.iloc[-1]) if len(frame) else None)
    if len(frame) < (2 * pivot_bars + 3 if require_mss else 3):
        return {**out, 'data_status': 'Insufficient completed structure history'}
    o, h, l, c = (frame[k].to_numpy(dtype=float) for k in ('Open', 'High', 'Low', 'Close'))
    levels = h if sign == 1 else l
    latest_pivot = None
    anchor = active = None
    for i in range(len(frame)):
        # Confirm at i, without peeking beyond i.
        j = i - pivot_bars
        if j >= pivot_bars:
            others = np.r_[levels[j-pivot_bars:j], levels[j+1:i+1]]
            if np.all(sign * (levels[j] - others) > 0): latest_pivot = j
        if active is not None:
            breached = l[i] <= active['invalidation'] if sign == 1 else h[i] >= active['invalidation']
            if breached:
                out['status'], out['match'] = 'Invalidated', False
                active = None
            elif not require_mss or active.get('mss_index') is not None:
                age = i - (active['mss_index'] if require_mss else active['cisd_index'])
                out.update(signal_age=age, match=age <= signal_age,
                           status=('Confirmed' if require_mss else 'CISD confirmed') if age <= signal_age else 'Confirmed / expired age')
            elif i - active['cisd_index'] > max_wait:
                out['status'] = 'CISD / MSS timeout'
                active = None
            elif i > active['cisd_index'] and sign * (c[i] - active['structure_level']) > 0 and sign * (c[i-1] - active['structure_level']) <= 0:
                active['mss_index'] = i
                out.update(match=True, status='Confirmed', signal_age=0, entry=float(c[i]),
                           mss_time=str(frame._closed_at.iloc[i]))
                identity = [VERSION, sign, out['cisd_time'], out['mss_time'], out['structure_level']]
                out['event_id'] = hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
        opposing = sign * (c[i] - o[i]) < 0
        if opposing:
            # A run starting at the first loaded candle has no known first candle.
            if i == 0 or sign * (c[i-1] - o[i-1]) >= 0: anchor = i if i > 0 else None
        if anchor is None or i == 0: continue
        if i - anchor > lookback:
            anchor = None; continue
        crossed = sign * (c[i] - o[anchor]) > 0 and sign * (c[i-1] - o[anchor]) <= 0
        if not crossed: continue
        start, anchor = anchor, None
        # Finish a pending sequence first; a completed one may be superseded.
        if require_mss and active is not None and active.get('mss_index') is None: continue
        pivot_valid = latest_pivot is not None and i - latest_pivot <= lookback
        if require_mss and not pivot_valid: continue
        level = float(levels[latest_pivot]) if pivot_valid else None
        # An MSS already reached on/before CISD is NOT a subsequent MSS.
        if require_mss and sign * (level - c[i]) <= 0: continue
        if require_mss and np.any(sign * (c[latest_pivot+1:i] - level) > 0): continue
        stop = float(l[start:i+1].min() if sign == 1 else h[start:i+1].max())
        active = dict(cisd_index=i, structure_level=level, invalidation=stop)
        out.update(match=False, status='CISD / awaiting MSS', cisd_level=float(o[start]),
                   structure_level=level, invalidation=stop, cisd_time=str(frame._closed_at.iloc[i]),
                   mss_time=None, entry=None, signal_age=None, event_id=None)
        if not require_mss:
            out.update(match=True, status='CISD confirmed', entry=float(c[i]), signal_age=0)
            identity = [VERSION, 'cisd-only', sign, out['cisd_time'], out['cisd_level']]
            out['event_id'] = hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
    return out


def sequence_value(ctx, field='match', side='bull', tf='1h', lookback=20,
                   max_wait=5, signal_age=0, pivot_bars=2, require_mss=True, shift=0):
    field = str(field).lower().strip()
    if field not in FIELDS: raise ValueError('Unknown CISDThenMSSInfo field: ' + field)
    sign = side_sign(side)
    lookback = integer(lookback, 'lookback', 5, 500)
    max_wait = integer(max_wait, 'maxWait', 1, 100)
    signal_age = integer(signal_age, 'signalAge', 0, 100)
    pivot_bars = integer(pivot_bars, 'pivotBars', 1, 10)
    if isinstance(require_mss, str):
        if require_mss.lower().strip() not in ('true', 'false', '1', '0'):
            raise ValueError('requireMSS must be true/false or 1/0')
        require_mss = require_mss.lower().strip() in ('true', '1')
    require_mss = bool(integer(require_mss, 'requireMSS', 0, 1))
    key = (sign, tf, lookback, max_wait, signal_age, pivot_bars, require_mss, shift)
    cache = ctx.setdefault('_cisd_then_mss', {})
    if key not in cache:
        frame, status = completed_frame(ctx, tf, shift)
        if frame is None or frame.empty:
            cache[key] = dict(match=False, status='Unavailable', data_status=status,
                              engine_version=VERSION)
        else:
            # Bounded replay shared by all result-column fields.
            frame = frame.tail(max(500, 2 * lookback + max_wait + signal_age + 4 * pivot_bars + 10))
            cache[key] = scan_sequence(frame, sign, lookback, max_wait, signal_age, pivot_bars, require_mss)
    return cache[key].get(field)



def three_candle_reversal(ctx, side='bull', tf='1d', lookback=1, shift=0):
    """Mirror the three-candle query, searching N completed rejection bars.

    Pure OHLC: no provider calls, indicators, persistence or alert delivery.
    The completion helper sees a small view so its frame cache does not add
    historical OHLC payloads to a matched Scanner Builder API result.
    """
    sign=side_sign(side)
    lookback=integer(lookback,'lookback',1,500)
    shift=integer(shift,'shift',0,10000)
    if tf not in TIMEFRAMES:raise ValueError('Unsupported timeframe: '+str(tf))
    view={k:ctx[k] for k in ('timeframes','_historical_candles','_price_action_asof') if k in ctx}
    frame,status=completed_frame(view,tf,shift)
    if frame is None or len(frame)<3:return False
    rows=frame.tail(lookback+2)[['Open','High','Low','Close']].to_numpy(dtype=float)
    if not np.isfinite(rows).all():return False
    o,h,l,c=rows.T
    ranges=h-l
    # No compression across missing/zero-range bars and no division by zero.
    valid=(rows>0).all(axis=1)&(h>=np.maximum(o,c))&(l<=np.minimum(o,c))&(ranges>0)
    body=c-o
    first=sign*body[:-2]<=-0.60*ranges[:-2]
    indecision=(np.abs(body[1:-1])<=0.30*ranges[1:-1])&(ranges[1:-1]<=0.75*ranges[:-2])
    rejection=sign*body[2:]>=0.60*ranges[2:]
    midpoint=sign*(c[2:]-(o[:-2]+c[:-2])/2)>0
    matches=first&indecision&rejection&midpoint&valid[:-2]&valid[1:-1]&valid[2:]
    return bool(matches.any())
