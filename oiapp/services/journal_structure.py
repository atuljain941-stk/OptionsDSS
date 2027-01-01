"""Built-in, bounded journal LH/HL warnings. No orders or configurable sources."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import date, datetime, timedelta
import hashlib
import json
import re
import sqlite3
import threading
import time
import uuid
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ET = ZoneInfo('America/New_York')
VERSION = 'journal-structure-v1'
_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix='journal-structure')
_lock = threading.Lock()
_future = None
_last_tick = 0.0
_observed = {}


def connection():
    from ..config import DB_PATH
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute('PRAGMA busy_timeout=10000')
    return con


def install():
    from .alert_outbox import _ensure_table
    _ensure_table()
    with closing(connection()) as con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS journal_structure_state (
            trade_id INTEGER PRIMARY KEY,signature TEXT NOT NULL,timeframe TEXT NOT NULL,
            last_close TEXT,checked_at TEXT NOT NULL,status TEXT NOT NULL,error TEXT);
        CREATE TABLE IF NOT EXISTS journal_structure_events (
            event_id TEXT PRIMARY KEY,trade_id INTEGER NOT NULL,symbol TEXT NOT NULL,
            timeframe TEXT NOT NULL,confirmed_at TEXT NOT NULL,body TEXT NOT NULL,
            outbox_id INTEGER,created_at TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS journal_structure_events_trade ON journal_structure_events(trade_id,confirmed_at);
        CREATE TABLE IF NOT EXISTS journal_structure_runtime (
            id INTEGER PRIMARY KEY CHECK(id=1),cursor INTEGER NOT NULL DEFAULT 0,
            lease_until REAL NOT NULL DEFAULT 0,owner TEXT,result TEXT);
        INSERT OR IGNORE INTO journal_structure_runtime(id) VALUES(1);
        ''')
        con.commit()


def enabled():
    from ..scanners.watchlist_manager import _get_setting
    return _get_setting('signal_notifier_enabled', '0') == '1'


def trade_plan(trade, now):
    """Explicit option direction only; never infer a neutral strategy's side."""
    if str(trade.get('status', '')).upper() != 'OPEN':
        return None
    tt = str(trade.get('trade_type') or '').upper().strip()
    side = ('bull' if tt in {'PS','CB','CALL','LONG_CALL','SHORT_PUT'} else
            'bear' if tt in {'CS','PB','PUT','LONG_PUT','SHORT_CALL'} else None)
    if side is None:
        return None
    try:
        expiry = date.fromisoformat(str(trade.get('expiry') or '')[:10])
    except ValueError:
        raise ValueError('Missing/invalid expiry; cannot choose DTE timeframe') from None
    today = now.astimezone(ET).date()
    dte = (expiry-today).days
    if dte < 0:
        return None
    entry_date = str(trade.get('entry_date') or '')[:10]
    if entry_date and date.fromisoformat(entry_date) > today:
        return None
    symbol = str(trade.get('symbol') or '').upper().strip()
    if not re.fullmatch(r'/?[A-Z][A-Z0-9.\-]{0,19}', symbol):
        raise ValueError('Unsupported underlying symbol')
    tf = '1d' if dte > 15 else '4h' if dte >= 8 else '1h'
    # Reasons/notes/quantity do not change direction or restart the monitor.
    identity = [VERSION, trade['id'], symbol, tt, str(expiry), entry_date]
    signature = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return dict(trade_id=int(trade['id']), symbol=symbol, trade_type=tt,
                side=side, dte=dte, timeframe=tf, signature=signature, expiry=str(expiry))


def swing_event(bars, side):
    """Only a pivot newly confirmed by the final TWO completed bars can fire.

    Both sides of each pivot have two strict lower highs / higher lows.
    Compare the new pivot with the most recent prior confirmed same-side pivot.
    No neckline break, EMA condition, or future candle is required.
    """
    if side not in ('bull', 'bear'):
        raise ValueError('Expected bull or bear trade side')
    if bars is None or len(bars) < 8:
        return None
    f = bars.tail(80)
    if not isinstance(f.index, pd.DatetimeIndex) or f.index.tz is None or f.index.has_duplicates or not f.index.is_monotonic_increasing:
        raise ValueError('Invalid completed candle timestamps')
    o, h, l, c = f[['Open','High','Low','Close']].to_numpy(dtype=float).T
    if (not np.isfinite([o,h,l,c]).all() or not (np.array([o,h,l,c]) > 0).all()
            or not (h >= np.maximum(o,c)).all() or not (l <= np.minimum(o,c)).all() or not (h >= l).all()):
        raise ValueError('Invalid completed OHLC')
    values = h if side == 'bull' else l
    def pivot(i):
        window = values[i-2:i+3]
        extreme = window.max() if side == 'bull' else window.min()
        return values[i] == extreme and np.count_nonzero(window == extreme) == 1
    i = len(f)-3
    if not pivot(i):
        return None
    previous = next((j for j in range(i-1,1,-1) if pivot(j)), None)
    if previous is None or not (values[i] < values[previous] if side == 'bull' else values[i] > values[previous]):
        return None
    return dict(pattern='LH' if side == 'bull' else 'HL', swing=float(values[i]),
                previous_swing=float(values[previous]), swing_at=f.index[i].isoformat(),
                confirmed_at=f.index[-1].isoformat(), close=float(c[-1]), confirmation_bars=2)


def item_for(plan):
    from .mrt_monitor_data import ROOTS
    symbol = plan['symbol']
    if symbol.startswith('/') and symbol.lstrip('/') not in ROOTS:
        raise ValueError('Unsupported futures calendar for '+symbol)
    return dict(symbol=symbol, calendar=ROOTS.get(symbol.lstrip('/'), 'NYSE'),
                session='regular', refresh=60, show_developing=False)


def expected(item, tf, now):
    from . import mrt_monitor_data as data
    cal = data.schedule(item, now, days=10, tf=tf)
    return data.expected_close(cal, tf, data.MINUTES[data.base_interval(tf)], pd.Timestamp(now)-pd.Timedelta(seconds=5))


def load_bars(item, tf, now):
    from . import mrt_monitor_data as data
    bars = data.load(item, tf, now, warmup=False, history_bars=80)
    cal = data.schedule(item, now, days=180, tf=tf)
    cut = pd.Timestamp(now)-pd.Timedelta(seconds=5)
    grid = (list(cal.market_close.loc[cal.market_close <= cut]) if tf == '1d' else
            [right for _,right,_ in data.buckets(cal, data.MINUTES[tf], data.MINUTES[data.base_interval(tf)]) if right <= cut])
    required = pd.DatetimeIndex(grid[-60:])
    if len(required) < 8 or not required.isin(bars.index).all():
        raise ValueError('Missing completed history in the last 60 candles')
    return bars.loc[required]


def message(plan, event):
    at = pd.Timestamp(event['confirmed_at']).tz_convert(ET).strftime('%Y-%m-%d %I:%M %p ET')
    name = 'Lower high' if event['pattern'] == 'LH' else 'Higher low'
    return (f"Journal structure warning · {plan['symbol']} · {plan['trade_type']} · trade #{plan['trade_id']}\n"
            f"{plan['dte']} DTE · {plan['timeframe']} · {at}\n"
            f"{name} confirmed by 2 completed candles: {event['previous_swing']:.2f} → {event['swing']:.2f}. "
            f"Underlying close {event['close']:.2f}.\n"
            f"Structure is moving against this {plan['side']} trade; review the position.")


def persist(plan, last_close, event, now):
    """Recheck position and atomically record event + outbox + watermark."""
    from .alert_outbox import enqueue_in_transaction
    permitted = enabled()
    with closing(connection()) as con:
        con.execute('BEGIN IMMEDIATE')
        row = con.execute('SELECT * FROM trades WHERE id=?', (plan['trade_id'],)).fetchone()
        current = trade_plan(dict(row), now) if row else None
        if current != plan:
            con.rollback()
            return 'Position changed'
        old = con.execute('SELECT * FROM journal_structure_state WHERE trade_id=?', (plan['trade_id'],)).fetchone()
        baseline = not old or old['signature'] != plan['signature'] or old['timeframe'] != plan['timeframe']
        status = 'Baseline recorded; watching future closes' if baseline else 'Watching completed closes'
        if not baseline and old['last_close'] and pd.Timestamp(last_close) <= pd.Timestamp(old['last_close']):
            con.rollback()
            return 'Already checked'
        fresh = event and 0 <= (pd.Timestamp(now)-pd.Timestamp(event['confirmed_at'])).total_seconds() <= 600
        if fresh and not baseline and permitted:
            identity = [plan['signature'], plan['timeframe'], event['swing_at'], event['confirmed_at']]
            eid = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
            payload = dict(plan, **event, event_id=eid, expires=pd.Timestamp(event['confirmed_at']).timestamp()+600)
            inserted = con.execute('INSERT OR IGNORE INTO journal_structure_events VALUES(?,?,?,?,?,?,?,?)',
                (eid,plan['trade_id'],plan['symbol'],plan['timeframe'],event['confirmed_at'],json.dumps(payload),None,now.isoformat())).rowcount
            if inserted:
                oid = enqueue_in_transaction(con, message(plan,event), 'journal_structure', payload)
                con.execute('UPDATE journal_structure_events SET outbox_id=? WHERE event_id=?', (oid,eid))
                status = 'Warning queued: '+event['pattern']
        con.execute('INSERT OR REPLACE INTO journal_structure_state VALUES(?,?,?,?,?,?,?)',
                    (plan['trade_id'],plan['signature'],plan['timeframe'],last_close,now.isoformat(),status,None))
        con.commit()
        return status


def run_once(now=None):
    from .market_clock import market_now
    now = now or market_now()
    if now.tzinfo is None:
        raise ValueError('Monitor clock requires timezone')
    if not enabled():
        return dict(ok=True, enabled=False)
    install()
    owner = uuid.uuid4().hex
    with closing(connection()) as con:
        claimed = con.execute('UPDATE journal_structure_runtime SET lease_until=?,owner=? WHERE id=1 AND lease_until<=?',
                              (now.timestamp()+180,owner,now.timestamp())).rowcount
        con.commit()
        if not claimed:
            return dict(ok=True, skipped='Another worker is checking journal structure')
        cursor = con.execute('SELECT cursor FROM journal_structure_runtime WHERE id=1').fetchone()[0]
    result = dict(ok=True, checked=0, queued=0, skipped=0, errors=[], time=now.isoformat())
    consumed = 0
    try:
        with closing(connection()) as con:
            rows = [dict(r) for r in con.execute("SELECT * FROM trades WHERE UPPER(status)='OPEN' ORDER BY id")]
        groups = {}
        for trade in rows:
            try:
                plan = trade_plan(trade, now)
                if plan:
                    groups.setdefault((plan['symbol'],plan['timeframe']), []).append(plan)
                else:
                    result['skipped'] += 1
            except Exception as exc:
                result['errors'].append(f"Trade #{trade['id']}: {exc}")
        pairs = list(groups)
        if pairs:
            start = cursor % len(pairs)
            chosen = (pairs[start:]+pairs[:start])[:8]
            started = time.monotonic()
            for key in chosen:
                if not enabled() or time.monotonic()-started > 45:
                    break
                consumed += 1
                plans = groups[key]
                try:
                    item = item_for(plans[0]);tf = key[1]
                    close = expected(item,tf,now)
                    if close is None:
                        raise ValueError('No completed session candle available')
                    stamp = pd.Timestamp(close).isoformat()
                    cached = _observed.get(key)
                    if cached and cached['close'] == stamp:
                        events = cached['events']
                    else:
                        bars = load_bars(item,tf,now)
                        if bars.empty or pd.Timestamp(bars.index[-1]) != pd.Timestamp(close):
                            raise ValueError('Latest completed candle is stale')
                        events = {side:swing_event(bars,side) for side in ('bull','bear')}
                        _observed[key] = dict(close=stamp,events=events)
                    for plan in plans:
                        state = persist(plan,stamp,events[plan['side']],now)
                        result['checked'] += 1
                        result['queued'] += state.startswith('Warning queued')
                except Exception as exc:
                    error = str(exc)[:300]
                    result['errors'].append(f'{key[0]} {key[1]}: {error}')
                    with closing(connection()) as con:
                        for plan in plans:
                            con.execute('UPDATE journal_structure_state SET checked_at=?,error=?,status=? WHERE trade_id=?',
                                        (now.isoformat(),error,'Data unavailable; no signal',plan['trade_id']))
                        con.commit()
            for stale in set(_observed)-set(pairs):
                _observed.pop(stale,None)
        result['ok'] = not result['errors']
        return result
    except Exception as exc:
        result.update(ok=False, error=str(exc)[:300])
        raise
    finally:
        with closing(connection()) as con:
            con.execute('UPDATE journal_structure_runtime SET cursor=?,lease_until=0,result=? WHERE id=1 AND owner=?',
                        (cursor+consumed,json.dumps(result),owner))
            con.commit()


def delivery_allowed(payload, now=None):
    from .market_clock import market_now
    now = now or market_now()
    if not enabled() or now.timestamp() >= payload['expires']:
        return False
    with closing(connection()) as con:
        trade = con.execute('SELECT * FROM trades WHERE id=?', (payload['trade_id'],)).fetchone()
        plan = trade_plan(dict(trade),now) if trade else None
        state = con.execute('SELECT last_close FROM journal_structure_state WHERE trade_id=?', (payload['trade_id'],)).fetchone()
    return bool(plan and plan['signature'] == payload['signature'] and plan['timeframe'] == payload['timeframe']
                and state and pd.Timestamp(state['last_close']) == pd.Timestamp(payload['confirmed_at']))


def maybe_run(app):
    """One in-flight bounded batch; never queue a worker backlog."""
    global _future, _last_tick
    with _lock:
        if _future is not None and not _future.done() or time.monotonic()-_last_tick < 30:
            return
        _last_tick = time.monotonic()
        def work():
            with app.app_context():
                from .job_failures import report_result
                try:
                    result = run_once()
                except Exception as exc:
                    result = dict(ok=False,error=str(exc)[:300])
                    app.logger.exception('Journal structure monitor failed')
                report_result('journal_structure','Journal structure alerts',result)
        _future = _executor.submit(work)


def status():
    install()
    with closing(connection()) as con:
        runtime = con.execute('SELECT result FROM journal_structure_runtime WHERE id=1').fetchone()
        states = [dict(r) for r in con.execute('SELECT s.* FROM journal_structure_state s JOIN trades t ON t.id=s.trade_id WHERE UPPER(t.status)=\'OPEN\' ORDER BY s.trade_id')]
        events = [dict(r) for r in con.execute('SELECT e.trade_id,e.symbol,e.timeframe,e.confirmed_at,o.status AS delivery,o.error FROM journal_structure_events e LEFT JOIN alert_outbox o ON o.id=e.outbox_id ORDER BY e.created_at DESC LIMIT 10')]
    return dict(enabled=enabled(),last_result=json.loads(runtime[0]) if runtime and runtime[0] else None,states=states,events=events)
