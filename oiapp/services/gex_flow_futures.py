"""Futures context for the Market Read, from the 0DTE Playbook's feed and rules.

Live futures buying and selling confirms or contradicts a read. Overnight levels
become price levels. Futures open interest is published once a day, so it is
background only and never affects a read.
"""
from datetime import timedelta

from .delta_flow import ET
from .zero_dte_plan import BAR, completed, converter, oi_read, overnight, tape

EDGE = .05            # net aggressive share of volume, as in the Playbook's delta check
BUSY = 1.5            # volume against the same time on earlier sessions
STALE = timedelta(minutes=15)


def missing(note, root):
    return dict(available=False, root=root, note=note)


def summarize(root, etf_bars, bars, sessions, opened, closed, now, oi=None):
    """One compact state from completed five-minute candles."""
    ready = completed(bars, now)
    if ready.empty or now-(ready.index[-1]+BAR) > STALE:
        return missing('no recent candles', root)
    night, live = overnight(bars, sessions, opened, now), tape(bars, opened, closed, now, sessions)
    convert = converter(etf_bars, bars, now, sessions[-1][0]) if etf_bars is not None else None
    ratio = convert['ratio'] if convert else None
    share = live['cvd_ratio'] if live['bars'] >= 3 else None
    lean = None if share is None else 'UP' if share >= EDGE and live['vwap_state'] != 'BELOW' else 'DOWN' if share <= -EDGE and live['vwap_state'] != 'ABOVE' else 'NONE'
    published = oi_read(oi, bars, sessions, now)
    return dict(available=True, root=root, last=live['last'] or night.get('last'), lean=lean, share=share and round(share, 4), pace=live['relative_volume'], vwap=live['vwap_state'],
                night={k: night.get(k) for k in ('high', 'low', 'change_pct', 'relative_volume', 'location')} if night['available'] else None,
                # The same overnight levels in ETF price.
                high=round(night['high']/ratio, 2) if ratio and night['available'] else None, low=round(night['low']/ratio, 2) if ratio and night['available'] else None,
                oi={k: published.get(k) for k in ('label', 'change', 'date')} if published['available'] else None)


def verdict(futures, direction):
    """AGREES, DISAGREES, NEUTRAL or UNKNOWN against a read; None when there is nothing to confirm."""
    if direction is None:
        return None
    if not futures or not futures['available'] or futures['lean'] is None:
        return 'UNKNOWN'
    if direction == 'RANGE':
        # One-sided futures only threaten a range when volume is behind them.
        return 'AGREES' if futures['lean'] == 'NONE' else 'DISAGREES' if (futures['pace'] or 0) >= BUSY else 'NEUTRAL'
    return 'AGREES' if futures['lean'] == direction else 'NEUTRAL' if futures['lean'] == 'NONE' else 'DISAGREES'


def sentence(futures, result):
    """What futures say about the read, in one line."""
    if not futures or not futures['available']:
        return f"Unavailable ({futures['note'] if futures else 'not loaded'}). This read uses options and price only."
    share, pace = futures['share'], futures['pace']
    facts = 'The feed is not splitting volume into buying and selling' if share is None else 'Buying and selling are balanced over 30 minutes' if abs(share) < EDGE else f"Net {'buying' if share > 0 else 'selling'} is {abs(share):.0%} of volume over 30 minutes"
    if futures['vwap']:
        facts += {'ABOVE': ', above VWAP', 'BELOW': ', below VWAP', 'ROTATING': ', around VWAP'}[futures['vwap']]
    if pace:
        facts += f', volume {pace:.1f}x normal'
    lead = {'AGREES': 'Agree. ', 'DISAGREES': 'Disagree. ', 'NEUTRAL': 'Neither confirm nor contradict. ', 'UNKNOWN': 'Cannot confirm. '}.get(result, '')
    return f'{lead}{facts}.'


def load(path, symbol, now):
    """Observed candles through the Playbook's shared cache; any failure leaves the read without futures."""
    from . import zero_dte_data as source
    from .mrt_monitor_data import resolve
    root = source.FUTURES[symbol]
    name = root.lstrip('/')
    try:
        days = source.calendar(now)
        opened, closed = next((o, c) for o, c in days if o.astimezone(ET).date() == now.astimezone(ET).date())
        sessions = [(o, c) for o, c in days if c <= now and o < opened][-source.HISTORY_SESSIONS:]
        bars = source.candles(resolve(dict(symbol=root), now), sessions[0][0]-timedelta(days=1))
    except Exception as exc:
        # Provider messages can contain credentials; report the type only.
        return missing(type(exc).__name__, name)
    try:
        etf = source.candles(symbol, sessions[-1][0])
    except Exception:
        etf = None
    return summarize(name, etf, bars, sessions, opened, closed, now, source.futures_oi(path, root, now))
