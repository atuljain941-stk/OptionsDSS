"""Observed inputs for the 0DTE plan. Reads providers and saved rows; no writes.

Runs only in the shared background pool when the tab is open. Missing feeds
stay missing: futures are never replaced by a proxy and no value is invented.
"""
from contextlib import closing
from datetime import datetime, timedelta
import json
import re
import sqlite3
from threading import Lock
import time

import pandas as pd

from .gex_engine import number
from .gex_overlay_cache import OverlayCache
from .market_clock import ET, market_now

FUTURES = {'SPY': '/ES', 'QQQ': '/NQ', 'IWM': '/RTY'}
INDEX = {'SPY': 'SPX'}
INDEX_STRIKES = 30
HISTORY_SESSIONS = 6

plan_cache = OverlayCache()
_candles, _index_chain = {}, {}
_lock = Lock()


def calendar(now):
    """(completed cash sessions, current and upcoming sessions), oldest first."""
    from .mrt_monitor_data import calendar as exchange
    today = now.astimezone(ET).date()
    frame = exchange('NYSE', str(today-timedelta(days=20)), str(today+timedelta(days=12)))
    return [(row.market_open.to_pydatetime(), row.market_close.to_pydatetime()) for _, row in frame.iterrows()]


def choices(now=None):
    """Sessions the page can plan for: today until its close, then the next ones."""
    now = now or market_now()
    today = now.astimezone(ET).date()
    days = [(o.astimezone(ET).date(), c) for o, c in calendar(now) if o.astimezone(ET).date() >= today]
    default = next((day for day, end in days if now < end), None)
    return [day.isoformat() for day, _ in days[:5]], default.isoformat() if default else None


def frame(events):
    """Candles with aggressor delta when the feed reports bid/ask volume."""
    rows = {}
    for e in events:
        stamp = getattr(e, 'time', None)
        values = [number(getattr(e, name, None)) for name in ('open', 'high', 'low', 'close')]
        if not stamp or any(v is None or v <= 0 for v in values):
            continue
        volume = number(getattr(e, 'volume', None), 0)
        sold, bought = number(getattr(e, 'bid_volume', None)), number(getattr(e, 'ask_volume', None))
        # Zero on both sides of a traded candle means "not supplied".
        delta = bought-sold if sold is not None and bought is not None and (sold+bought > 0 or volume == 0) else None
        rows[int(stamp)] = [*values, volume, delta]
    out = pd.DataFrame.from_dict(rows, orient='index', columns=['Open', 'High', 'Low', 'Close', 'Volume', 'Delta'], dtype=float)
    out.index = pd.to_datetime(out.index, unit='ms', utc=True).tz_convert(ET)
    return out.sort_index()


def candles(symbol, start, *, extended=True):
    """Five-minute candles; later reads request only the newest part."""
    from .price_fallback import candle_events
    from .tastytrade_feed import feed
    key = (symbol, extended)
    with _lock:
        old = _candles.get(key)
    warm = old and old['start'] <= start and not old['bars'].empty and old['source'] == 'tastytrade'
    begin = old['bars'].index[-1].to_pydatetime()-timedelta(minutes=10) if warm else start
    if symbol.startswith('/'):
        events, source = feed.get_candles(symbol, '5m', begin, extended_hours=True, overall_timeout=20), 'tastytrade'
        if not events:
            raise ValueError('No futures candles returned')
    else:
        events, source, _ = candle_events(feed, symbol, '5m', begin, fallback_start=start, extended_hours=extended)
    bars = frame(events)
    if warm and source == old['source']:
        bars = pd.concat([old['bars'], bars])
        bars = bars[~bars.index.duplicated(keep='last')].sort_index()
    with _lock:
        for stale in [k for k, v in _candles.items() if time.time()-v['at'] > 86400]:
            del _candles[stale]
        _candles[key] = dict(start=old['start'] if warm else start, bars=bars, source=source, at=time.time())
    return bars


def contract_key(contract):
    """ESH7, /ESH7 and /ESH27 are the same contract."""
    match = re.fullmatch(r'/?([A-Z0-9]*?[A-Z])([FGHJKMNQUVXZ])(\d{1,2})', str(contract or '').upper().split(':')[0])
    return match and (match[1], match[2], match[3][-1])


def futures_oi(path, root, now, limit_days=5):
    """Latest saved OI change over contracts present on both report dates."""
    try:
        with closing(sqlite3.connect(path, timeout=2)) as con:
            rows = con.execute('SELECT contract,trade_date,oi FROM futures_oi_daily WHERE trade_date>=? AND oi>0 AND '
                               '(UPPER(contract) LIKE ? OR UPPER(contract) LIKE ?)',
                               (str(now.date()-timedelta(days=21)), root+'%', root[1:]+'%')).fetchall()
    except sqlite3.Error:
        return dict(change=None, note='No saved futures OI table.')
    table = {}
    for contract, day, oi in rows:
        key = contract_key(contract)
        if key and key[0] == root[1:]:
            days = table.setdefault(str(day)[:10], {})
            days[key] = max(days.get(key, 0), int(oi))
    dates = sorted(table)
    if len(dates) < 2:
        return dict(change=None, note='Fewer than two saved futures OI reports.')
    old, new = dates[-2:]
    shared = table[old].keys() & table[new].keys()
    if not shared:
        return dict(change=None, note='The saved OI reports cover different contracts (roll).')
    if (now.date()-datetime.strptime(new, '%Y-%m-%d').date()).days > limit_days:
        return dict(change=None, note=f'Saved futures OI is out of date (last {new}).')
    total = sum(table[new][k] for k in shared)
    note = '' if len(shared) > 1 else 'One contract only; near the quarterly roll this mostly shows rolling.'
    return dict(change=total-sum(table[old][k] for k in shared), total=total, date=new, previous_date=old, contracts=len(shared), note=note)


def baseline(path, symbol, expiry, opened):
    """First saved strike snapshot of the session: the reference for IV and skew."""
    try:
        with closing(sqlite3.connect(path, timeout=2)) as con:
            records = con.execute('SELECT payload FROM strike_snapshots WHERE symbol=? AND day=? AND payload IS NOT NULL ORDER BY slot LIMIT 3',
                                  (symbol, opened.astimezone(ET).date().isoformat())).fetchall()
        for (body,) in records:
            saved = json.loads(body)
            if saved.get('expiry') == expiry and saved.get('rows') and number(saved.get('spot')):
                return dict(rows=saved['rows'], spot=float(saved['spot']), at=datetime.fromisoformat(saved['captured_at']))
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        pass
    return None


def index_chain(symbol, expiry):
    """SPX rows for one expiry; PM-settled SPXW only, never AM-settled SPX."""
    from .tastytrade_feed import feed
    key = (symbol, expiry)
    with _lock:
        old = _index_chain.get(key)
    if old and time.time()-old[0] < 180:
        return old[1]
    result = feed.get_multi_expiry_chain_snapshot(symbol, expiries=[expiry], max_dte=30, strikes_each_side=INDEX_STRIKES,
                                                 include_liquidity=True, include_atm=True, request_source='0DTE plan')
    rows = [dict(r, expiration=expiry) for r in (result.get('by_expiry') or {}).get(expiry, [])
            if str(r.get('root_symbol') or 'SPXW').strip() == 'SPXW' and r.get('oi') is not None]
    if not rows:
        raise ValueError('No SPXW option rows for '+expiry)
    with _lock:
        _index_chain.clear()
        _index_chain[key] = (time.time(), rows)
    return rows


def load(symbol, session, now=None):
    from ..config import DB_PATH
    from ..scanners.spy_strategies import _canonical_gex_input
    from .market import get_spot_snapshot
    from .strike_volume import by_strike
    now = now or market_now()
    days = calendar(now)
    chosen = next(((o, c) for o, c in days if o.astimezone(ET).date().isoformat() == session), None)
    if not chosen:
        raise ValueError('Not a regular US equity session')
    opened, closed = chosen
    sessions = [(o, c) for o, c in days if c <= now and o < opened][-HISTORY_SESSIONS:]
    if not sessions:
        raise ValueError('No earlier cash session in the calendar')
    warnings = []

    def attempt(label, fn):
        try:
            return fn()
        except Exception as exc:
            # Provider messages can contain credentials; report the type only.
            text = str(exc) if isinstance(exc, ValueError) and len(str(exc)) < 120 else type(exc).__name__
            warnings.append(f'{label} unavailable ({text}).')
            return None

    quote = attempt('Spot', lambda: get_spot_snapshot(symbol)) or {}
    bars = attempt(symbol+' candles', lambda: candles(symbol, sessions[-1][0]))
    spot = number(quote.get('price')) or (float(bars.Close.iloc[-1]) if bars is not None and len(bars) else None)
    if not spot:
        raise ValueError('No price available for '+symbol)
    chain = _canonical_gex_input(symbol, session, spot)
    rows, signature = chain.get('rows') or [], chain.get('signature') or {}
    spot = number(chain.get('spot'), spot)
    # Never plan an expected move from the shared engine's volatility proxy.
    iv_atm = chain.get('iv_atm') if signature.get('iv_source') == 'observed_contract_iv' else None
    if not rows:
        warnings.append(f'No {symbol} options expire on {session}, or the chain is unavailable.')
    warnings.extend(signature.get('warnings') or [])

    root = FUTURES[symbol]
    from .mrt_monitor_data import resolve
    contract = attempt(root+' contract', lambda: resolve(dict(symbol=root), now))
    history = sessions[0][0]-timedelta(days=1)
    futures_bars = attempt(root+' candles', lambda: candles(contract, history)) if contract else None

    def settle():
        from ..scanners.realtime_dashboard import get_futures_open_interest
        found = get_futures_open_interest(root[1:])
        same = contract_key(found.get('symbol')) == contract_key(contract)
        return number(found.get('prev_day_close')) if same else None
    settlement = attempt(root+' settlement', settle) if contract and now < closed else None

    index = None
    if symbol in INDEX:
        name = INDEX[symbol]
        index = dict(symbol=name)
        try:
            index.update(rows=index_chain(name, session), bars=candles(name, sessions[-1][0], extended=False))
            index['spot'] = number((get_spot_snapshot(name) or {}).get('price'))
        except Exception as exc:
            index['error'] = str(exc) if isinstance(exc, ValueError) and len(str(exc)) < 120 else 'Unavailable ('+type(exc).__name__+')'

    from .delta_flow_live import recent_net
    return dict(symbol=symbol, root=root, contract=contract, now=now, opened=opened, closed=closed, sessions=sessions,
        expiry=session, spot=spot, bars=bars, futures_bars=futures_bars, settlement=settlement, rows=rows,
        live_rows=[dict(r, iv=r.get('live_iv', r.get('iv'))) for r in rows] if chain.get('live_available') else [],
        volume=by_strike(chain.get('volume_rows') or [])['rows'] if opened <= now else [], iv_atm=iv_atm, oi_asof=signature.get('fetch_ts'),
        quality=signature.get('gex_quality'), warnings=warnings, index=index, oi=futures_oi(DB_PATH, root, now),
        baseline=baseline(DB_PATH, symbol, session, opened),
        option_delta=recent_net(symbol, now, 15) if opened <= now < closed else None)


def read(session, loader):
    return plan_cache.read(session, loader)
