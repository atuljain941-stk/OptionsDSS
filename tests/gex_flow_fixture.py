"""Synthetic 0DTE collector sessions for the Market Read. Monday 2026-12-28."""
from datetime import datetime
import math
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
OPEN = int(datetime(2026, 12, 28, 9, 30, tzinfo=ET).timestamp())
CLOSE = int(datetime(2026, 12, 28, 16, tzinfo=ET).timestamp())


def chain(call_oi=30000, put_oi=15000, *, call_wall=693, put_wall=687, other=2000, iv=.12):
    return [dict(type=kind, strike=float(k), oi=oi if k == wall else other, iv=iv, expiration='2026-12-28')
            for k in range(680, 701) for kind, wall, oi in (('call', call_wall, call_oi), ('put', put_wall, put_oi))]


def collector(minutes, path, trades, *, share=.9, start=0):
    """State after `minutes` of the session. trades(m, price) yields (strike, kind, bought, sold)."""
    state = dict(day='2026-12-28', expiry='2026-12-28', mode='today', status='collecting', started=OPEN+60*start, session_close_epoch=CLOSE,
                 bars={}, strike_rows={}, minute_quality={}, minute_notional={}, last=OPEN+60*minutes, seen=0, classified=0, corrections=0)
    for m in range(start, minutes):
        t, price = OPEN+60*m, path(m)
        bar, gross = state['bars'].setdefault(t, [round(price, 2), 0., 0.]), 0
        for strike, kind, bought, sold in trades(m, price):
            row = state['strike_rows'].setdefault(f'{strike}{kind}', dict(strike=float(strike), kind=kind, buy=0, sell=0, volume=0))
            row['buy'] += bought
            row['sell'] += sold
            row['volume'] += round((bought+sold)/share)
            delta = 1/(1+math.exp((strike-price)*1.2))-(kind == 'put')
            bar[1 if kind == 'call' else 2] += (bought-sold)*delta*100*price
            gross += abs((bought+sold)*delta*100*price)
        state['minute_quality'][str(t)] = [100, round(100*share)]
        state['minute_notional'][str(t)] = dict(absolute=gross)
    return state


def quiet(m, price):
    k = round(price)
    return [(k, 'call', 100, 100), (k, 'put', 100, 100)]


def buying(kind, size=900):
    return lambda m, price: [*quiet(m, price), (round(price)+(1 if kind == 'call' else -1), kind, size, size//6)]


def selling(m, price):
    return [*quiet(m, price), (693, 'call', 60, 700), (687, 'put', 60, 700)]
