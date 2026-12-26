"""Synthetic SPY/ES session for the 0DTE plan. Monday 2026-12-28 after a holiday."""
from datetime import datetime, timedelta
import math
from zoneinfo import ZoneInfo

import pandas as pd

ET = ZoneInfo('America/New_York')
RATIO = 10.05
BASIS = 35.
DAY = datetime(2026, 12, 28, tzinfo=ET)
OPEN, CLOSE = DAY.replace(hour=9, minute=30), DAY.replace(hour=16)
SESSIONS = [(datetime(2026, 12, d, 9, 30, tzinfo=ET), datetime(2026, 12, d, 13 if d == 24 else 16, tzinfo=ET)) for d in (17, 18, 21, 22, 23, 24)]


def at(hour, minute=0):
    return DAY.replace(hour=hour, minute=minute)


def bars(points, *, spread=.15, volume=1000., delta=None):
    """points: ordered (time, close); one five-minute candle per point."""
    rows, previous = {}, points[0][1]
    for i, (stamp, close) in enumerate(points):
        v = volume(stamp) if callable(volume) else volume
        rows[stamp] = [previous, max(previous, close)+spread, min(previous, close)-spread, close, v, math.nan if delta is None else delta(i, previous, close, v)]
        previous = close
    out = pd.DataFrame.from_dict(rows, orient='index', columns=['Open', 'High', 'Low', 'Close', 'Volume', 'Delta'])
    out.index = pd.DatetimeIndex(out.index)
    return out


def times(start, end):
    while start < end:
        yield start
        start += timedelta(minutes=5)


def options(center=690, *, call_wall=693, put_wall=687, call_oi=20000, put_oi=20000, iv=.12, volume=None, day='2026-12-28'):
    rows = []
    for strike in range(center-10, center+11):
        rows.append(dict(type='call', strike=float(strike), oi=call_oi if strike == call_wall else 2000, iv=iv, expiration=day))
        rows.append(dict(type='put', strike=float(strike), oi=put_oi if strike == put_wall else 2000, iv=iv, expiration=day))
    return rows


def inputs(now, path, *, night=690., call_oi=30000, put_oi=15000, push=.2, volume=None, pace=1., **extra):
    """path(minutes since open) gives the ETF close; futures track it by RATIO."""
    etf, fut = [], []
    for start, end in SESSIONS:
        left = datetime.combine(start.date()-timedelta(days=1), start.time(), tzinfo=ET).replace(hour=18, minute=0)
        fut += [(t, 689*RATIO) for t in times(left, end)]
    etf += [(t, 689.) for t in times(*SESSIONS[-1])]
    evening = datetime(2026, 12, 27, 18, tzinfo=ET)
    span = (OPEN-evening).total_seconds()
    for t in times(evening, min(now, OPEN)):
        price = 689+(night-689)*(t-evening).total_seconds()/span
        fut.append((t, price*RATIO))
        if t >= at(4):
            etf.append((t, price))
    for t in times(OPEN, min(now, CLOSE)):
        price = path((t-OPEN).total_seconds()/60)
        etf.append((t, price))
        fut.append((t, price*RATIO))
    traded = lambda t: 1000.*(pace if t >= OPEN else 1)
    signed = lambda i, a, b, v: v*(push if b > a else -push if b < a else 0)
    futures = bars(fut, spread=1.5, volume=traded, delta=signed)
    frame = bars(etf)
    rows = options(call_oi=call_oi, put_oi=put_oi)
    spot = float(frame.Close.iloc[-1])
    data = dict(symbol='SPY', root='/ES', contract='/ESH7', now=now, opened=OPEN, closed=CLOSE, sessions=SESSIONS, expiry='2026-12-28', spot=spot,
                bars=frame, futures_bars=futures, settlement=689*RATIO-2, rows=rows, live_rows=rows, iv_atm=12., quality='OK', warnings=[],
                volume=volume or [], oi=dict(change=12000, total=2100000, date='2026-12-24', previous_date='2026-12-23', contracts=2, note=''),
                baseline=dict(rows=rows, spot=690., at=at(9, 31)) if now >= OPEN else None, option_delta=None, oi_asof='2026-12-24T16:20:00-05:00',
                index=dict(symbol='SPX', spot=(spot*RATIO-BASIS), bars=bars([(t, 689*RATIO-BASIS) for t in times(*SESSIONS[-1])]),
                           rows=[dict(r, strike=r['strike']*10) for r in options()]))
    data.update(extra)
    return data


def strike_volume(call_at=693, put_at=687, high=60000, low=3000):
    return [dict(strike=float(k), call=high if k == call_at else low, put=high if k == put_at else low) for k in range(680, 701)]
