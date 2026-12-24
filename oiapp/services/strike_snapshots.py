"""Opt-out, half-hourly research observations; independent of scanners/alerts.

Only current observations are stored. No missed interval is reconstructed and
no provider OI observation is labelled as an intraday position change.
"""
from contextlib import closing
from datetime import datetime, timedelta
from functools import lru_cache
import json
import math
import sqlite3
import threading
from zoneinfo import ZoneInfo

from .gex_strike_window import select_strikes

ET = ZoneInfo('America/New_York')
SYMBOLS = ('SPY', 'QQQ', 'IWM')
GRACE_SECONDS = 180
_lock = threading.Lock()
_threads = {}


def connect(path):
    return sqlite3.connect(path, timeout=5)


def install(path, start_worker=True):
    with closing(connect(path)) as con, con:
        con.executescript('''
        CREATE TABLE IF NOT EXISTS strike_snapshot_settings (
          id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL);
        INSERT OR IGNORE INTO strike_snapshot_settings VALUES(1,1);
        CREATE TABLE IF NOT EXISTS strike_snapshots (
          symbol TEXT NOT NULL, slot TEXT NOT NULL, day TEXT NOT NULL,
          started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL,
          payload TEXT, error TEXT, PRIMARY KEY(symbol,slot));
        CREATE INDEX IF NOT EXISTS strike_snapshots_day ON strike_snapshots(day,symbol,slot);
        ''')
    if start_worker:
        with _lock:
            if path not in _threads or not _threads[path].is_alive():
                thread = threading.Thread(target=_loop, args=(path,),
                                          name='strike-snapshots', daemon=True)
                _threads[path] = thread
                thread.start()


@lru_cache(maxsize=32)
def bounds(day):
    from .market_clock import session_bounds
    return session_bounds(day)


def due_slot(now, session):
    """Open baseline, :00/:30 observations and close, with bounded lateness.

    Slots represent observation times, not completed interval candles. Actual
    collection start/finish remain separate. Restarts never backfill old slots.
    """
    if now.tzinfo is None:
        raise ValueError('Explicit timezone required')
    if not session:
        return None
    opened, closed = session
    if now < opened or now > closed + timedelta(seconds=GRACE_SECONDS):
        return None
    elapsed = (min(now, closed)-opened).total_seconds()
    slot = opened + timedelta(seconds=int(elapsed//1800)*1800)
    if now >= closed:
        slot = closed
    return slot.astimezone(ET) if 0 <= (now-slot).total_seconds() <= GRACE_SECONDS else None


def enabled(path):
    with closing(connect(path)) as con:
        row = con.execute('SELECT enabled FROM strike_snapshot_settings WHERE id=1').fetchone()
    return bool(row and row[0])


def set_enabled(path, value):
    if type(value) is not bool:
        raise ValueError('enabled must be true or false')
    with closing(connect(path)) as con, con:
        con.execute('UPDATE strike_snapshot_settings SET enabled=? WHERE id=1', (int(value),))


def finite(value):
    try:
        n = float(value)
        return n if math.isfinite(n) else None
    except (ValueError, TypeError, OverflowError):
        return None


def safe(value):
    if isinstance(value, dict):
        return {str(k): safe(v) for k,v in value.items()}
    if isinstance(value, (list, tuple)):
        return [safe(v) for v in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def price_summary(symbol, day):
    """Compact regular-session summary from native 30m bars, never stored raw.

    Prefer provider candle VWAPs. HLC3 weighting is explicitly approximate.
    Gapped sessions never produce a seemingly complete session VWAP.
    """
    from .tastytrade_feed import feed
    from .price_fallback import candle_events
    from .market import get_spot_snapshot
    session = bounds(datetime.strptime(day, '%Y-%m-%d').date())
    if not session:
        raise ValueError('No regular session')
    opened, closed = session
    try:
        quote = get_spot_snapshot(symbol) or {}
    except Exception:
        quote = {}
    try:
        events, source, _ = candle_events(feed, symbol, '30m', opened,
                                         extended_hours=False, overall_timeout=12,
                                         fallback_refresh=True)
    except Exception:
        events, source = [], 'unavailable'
    return summarize_prices(events, datetime.now(ET), session, quote, source)


def summarize_prices(events, now, session, quote, source):
    opened, closed = session
    bars, duplicates = {}, set()
    for event in events:
        stamp = getattr(event, 'time', None)
        try:
            start = datetime.fromtimestamp(float(stamp)/1000, ET) if isinstance(stamp, (int, float)) else datetime.fromisoformat(str(stamp))
            if start.tzinfo is None or start < opened or start >= closed or (start-opened).total_seconds() % 1800:
                continue
            end = min(start+timedelta(minutes=30), closed)
            if end > now:
                continue
            o,h,l,c,v = [finite(getattr(event, name, None)) for name in ('open','high','low','close','volume')]
            if None in (o,h,l,c,v) or min(o,h,l,c) <= 0 or v < 0 or not l <= min(o,c) <= max(o,c) <= h:
                continue
            if start in bars:
                duplicates.add(start)
            observed_vwap = finite(getattr(event, 'vwap', None))
            bars[start] = dict(start=start.isoformat(), end=end.isoformat(), open=o, high=h,
                               low=l, close=c, volume=v,
                               vwap=observed_vwap if observed_vwap is not None and l <= observed_vwap <= h else None)
        except (ValueError, TypeError, OverflowError, OSError):
            continue
    for stamp in duplicates:
        bars.pop(stamp, None)
    ordered = [bars[k] for k in sorted(bars)]
    expected = []
    stamp = opened
    while stamp < closed and min(stamp+timedelta(minutes=30), closed) <= now:
        expected.append(stamp)
        stamp += timedelta(minutes=30)
    complete = bool(expected and set(expected) == set(bars))
    volume = sum(b['volume'] for b in ordered)
    provider_vwap = bool(ordered and all(b['vwap'] is not None and b['vwap'] > 0 for b in ordered))
    vwap = sum((b['vwap'] if provider_vwap else (b['high']+b['low']+b['close'])/3)*b['volume'] for b in ordered)/volume if complete and volume > 0 else None
    price = finite(quote.get('price'))
    if quote.get('stale') is not False or price is None or price <= 0:
        price = None
    latest = ordered[-1] if ordered else None
    return dict(price=price, price_asof=quote.get('timestamp'), price_source=quote.get('source'),
                price_quality=quote.get('freshness'), change_pct_since_previous=None,
                session='regular', candle_interval='30m', candle_source=source,
                completed_bars=len(ordered), expected_bars=len(expected),
                coverage='COMPLETE' if complete else 'OPEN_BASELINE' if not expected else 'INCOMPLETE',
                session_vwap=vwap, vwap_asof=latest['end'] if latest else None,
                vwap_method='provider_30m_vwap_volume_weighted' if provider_vwap else '30m_HLC3_volume_weighted_approximation',
                distance_from_vwap_pct=(price/vwap-1)*100 if price is not None and vwap else None,
                session_high=max((b['high'] for b in ordered), default=None),
                session_low=min((b['low'] for b in ordered), default=None),
                session_volume=volume if complete else None,
                latest_interval=latest)


def load(symbol, day):
    """One bounded option capture plus compact prices; no indicator sweep."""
    from .tastytrade_feed import feed
    data = dict(rows=[], source='tastytrade')
    try:
        discovery = feed.discover_expiries(symbol, max_dte=7, weekly_expiry_limit=2)
        expiries = sorted(e for e in discovery.get('expiries', []) if e >= day)
        if not discovery.get('ok') or not expiries:
            raise ValueError('Expiry discovery unavailable')
        expiry = expiries[0]
        result = feed.get_multi_expiry_chain_snapshot(
            symbol, expiries=[expiry], strikes_each_side=10, include_atm=True,
            collect_timeout=15, include_liquidity=True, request_source='30-minute-strike-archive')
        if not result.get('ok'):
            raise ValueError('Option capture unavailable')
        data.update(expiry=expiry, spot=result.get('spot'),
                    rows=(result.get('by_expiry') or {}).get(expiry, []),
                    oi_sources_used=result.get('oi_sources_used'))
    except Exception:
        data['options_error'] = 'Options unavailable; check market-data connection'
    try:
        data['underlying'] = price_summary(symbol, day)
    except Exception:
        data['underlying'] = dict(coverage='UNAVAILABLE', price=None, session_vwap=None)
    return data


def make_payload(symbol, slot, started, finished, data, previous=None):
    spot = finite(data.get('spot'))
    underlying = safe(data.get('underlying') or dict(coverage='UNAVAILABLE', price=None, session_vwap=None))
    prior_price = finite(((previous or {}).get('underlying') or {}).get('price'))
    price = finite(underlying.get('price'))
    same_day = bool(previous and previous.get('slot', '')[:10] == slot.date().isoformat())
    if same_day and prior_price is not None and prior_price > 0 and price is not None:
        underlying['change_pct_since_previous'] = (price/prior_price-1)*100
        underlying['previous_price_asof'] = previous['underlying'].get('price_asof')
        underlying['previous_price_source'] = previous['underlying'].get('price_source')
    if spot is None or spot <= 0 or not data.get('rows'):
        return dict(version=1, symbol=symbol, slot=slot.isoformat(), started_at=started.isoformat(),
                    captured_at=finished.isoformat(), source=data.get('source'), expiry=data.get('expiry'),
                    spot=spot, atm=None, strikes=[], rows=[], underlying=underlying,
                    quality='PARTIAL' if underlying.get('price') is not None or underlying.get('latest_interval') else 'ERROR',
                    warnings=['Option strike data unavailable; price observations retained where available.'])
    expiry = data.get('expiry')
    if not expiry or datetime.strptime(expiry, '%Y-%m-%d').date() < slot.date():
        raise ValueError('Invalid or expired option expiry')
    raw = data.get('rows') or []
    keep = select_strikes([r.get('strike') for r in raw], spot)
    if not keep:
        raise ValueError('No listed strikes returned')
    atm = min(keep, key=lambda k: (abs(k-spot), k))
    old = {(r['strike'], r['type']): r for r in (previous or {}).get('rows', [])}
    comparable = bool(previous and previous.get('expiry') == expiry
                      and previous.get('slot', '')[:10] == slot.date().isoformat())
    warnings = ['OI as-of date is not provided; OI observation is not an intraday change.']
    if len(keep) != 21:
        warnings.append('Fewer than 21 strikes available in provider response.')
    rows, seen = [], set()
    for raw_row in raw:
        strike = finite(raw_row.get('strike'))
        side = str(raw_row.get('type', '')).lower()
        key = (strike, side)
        if strike not in keep or side not in ('call', 'put') or key in seen:
            continue
        seen.add(key)
        row = safe(dict(raw_row))
        row['capture_trade_size'] = row.pop('volume', None)
        row.pop('max_print_size', None)
        row.pop('large_print_count', None)
        row.update(strike=strike, type=side, is_atm=strike == atm,
                   oi_asof=None, oi_asof_verified=False)
        # 'volume' is observed prints during the short collection, not a
        # half-hour total. Only the provider's session-validated day_volume
        # is suitable for cumulative comparisons; missing never becomes zero.
        volume = finite(raw_row.get('day_volume'))
        row['day_volume'] = volume if volume is not None and volume >= 0 else None
        before = old.get(key) if comparable else None
        prior_volume = finite((before or {}).get('day_volume'))
        row['volume_since_previous'] = None
        if row['day_volume'] is None:
            row['volume_quality'] = 'UNAVAILABLE'
        elif prior_volume is not None and row['day_volume'] < prior_volume:
            row['volume_quality'] = 'RESET_OR_CORRECTION'
        elif prior_volume is not None:
            row['volume_since_previous'] = row['day_volume']-prior_volume
            row['volume_quality'] = 'COMPARABLE'
        else:
            row['volume_quality'] = 'NO_PRIOR_OBSERVATION'
        rows.append(row)
    if len(rows) < 42:
        warnings.append('Incomplete call/put contract coverage.')
    if any(r.get('oi') is None for r in rows):
        warnings.append('Some contracts have no OI observation.')
    if any(r['day_volume'] is None for r in rows):
        warnings.append('Some contracts have no verified session volume.')
    if (finished-slot).total_seconds() > GRACE_SECONDS:
        warnings.append('Capture finished more than three minutes after scheduled boundary.')
    if underlying.get('coverage') not in ('COMPLETE', 'OPEN_BASELINE'):
        warnings.append('Underlying candle coverage incomplete; session VWAP unavailable.')
    return dict(version=1, symbol=symbol, expiry=expiry, slot=slot.isoformat(),
                started_at=started.isoformat(), captured_at=finished.isoformat(),
                collection_seconds=(finished-started).total_seconds(),
                capture_lateness_seconds=(finished-slot).total_seconds(),
                source=data.get('source'), spot=spot, atm=atm, strikes=sorted(keep),
                each_side=10, expiry_selection='nearest_listed', rows=rows, underlying=underlying,
                oi_sources_used=data.get('oi_sources_used'), warnings=warnings,
                quality='PARTIAL' if len(rows) < 42 or any(r.get('oi') is None or r['day_volume'] is None for r in rows) or underlying.get('coverage') not in ('COMPLETE', 'OPEN_BASELINE') or underlying.get('price') is None else 'OBSERVED',
                previous_slot=previous.get('slot') if comparable else None,
                previous_captured_at=previous.get('captured_at') if comparable else None,
                window_changed=bool(comparable and previous.get('strikes') != sorted(keep)))


def capture(path, symbol, slot, loader=load, clock=None):
    clock = clock or (lambda: datetime.now(ET))
    started = clock()
    # Durable claim protects against multiple app processes and restarts.
    with closing(connect(path)) as con, con:
        con.execute('BEGIN IMMEDIATE')
        if not con.execute('SELECT enabled FROM strike_snapshot_settings WHERE id=1').fetchone()[0]:
            return False
        claimed = con.execute('INSERT OR IGNORE INTO strike_snapshots(symbol,slot,day,started_at,status) VALUES(?,?,?,?,?)',
                              (symbol, slot.isoformat(), slot.date().isoformat(), started.isoformat(), 'COLLECTING')).rowcount
        if not claimed:
            return False
        previous = con.execute('SELECT payload FROM strike_snapshots WHERE symbol=? AND day=? AND slot<? AND payload IS NOT NULL ORDER BY slot DESC LIMIT 1',
                               (symbol, slot.date().isoformat(), slot.isoformat())).fetchone()
    try:
        data = loader(symbol, slot.date().isoformat())
        finished = clock()
        payload = make_payload(symbol, slot, started, finished, data,
                               json.loads(previous[0]) if previous else None)
        from .pin_references import calculate, checkpoint_flow, overnight
        payload['pin_metrics'] = calculate(payload)
        payload['flow_focus'] = checkpoint_flow(path, symbol, payload)
        prior_payload=json.loads(previous[0]) if previous else {}
        saved_opening=prior_payload.get('opening_oi_reference') if prior_payload.get('expiry')==payload.get('expiry') else None
        payload['opening_oi_reference'] = saved_opening or overnight(path,symbol,payload.get('expiry'),finished)
        body, status, error = json.dumps(payload, allow_nan=False), payload['quality'], None
    except Exception as exc:
        # Never persist provider error text which could contain credentials.
        finished, body, status, error = clock(), None, 'ERROR', type(exc).__name__ + ': capture unavailable; check connection'
    with closing(connect(path)) as con, con:
        con.execute('UPDATE strike_snapshots SET finished_at=?,status=?,payload=?,error=? WHERE symbol=? AND slot=?',
                    (finished.isoformat(), status, body, error, symbol, slot.isoformat()))
    return True


def tick(path, clock=None, loader=load, session=None):
    clock = clock or (lambda: datetime.now(ET))
    now = clock()
    if not enabled(path):
        return
    session = bounds(now.astimezone(ET).date()) if session is None else session
    slot = due_slot(now, session)
    if slot is None:
        return
    for symbol in SYMBOLS:
        if not enabled(path) or due_slot(clock(), session) != slot:
            break
        capture(path, symbol, slot, loader, clock)


def _loop(path):
    event = threading.Event()
    while True:
        try:
            tick(path)
        except Exception:
            import logging
            logging.getLogger(__name__).warning('Strike snapshot recorder tick unavailable')
        event.wait(15)


def read(path, day=None, symbol=None, details=False):
    if day is not None:
        datetime.strptime(day, '%Y-%m-%d')
    if symbol is not None and symbol not in SYMBOLS:
        raise ValueError('Choose SPY, QQQ or IWM')
    day = day or datetime.now(ET).date().isoformat()
    sql = 'SELECT symbol,slot,started_at,finished_at,status,error,payload FROM strike_snapshots WHERE day=?'
    args = [day]
    if symbol:
        sql += ' AND symbol=?'
        args.append(symbol)
    with closing(connect(path)) as con:
        records = con.execute(sql+' ORDER BY slot DESC,symbol LIMIT 100', args).fetchall()
    result = []
    for sym, slot, started, finished, status, error, body in records:
        p = json.loads(body) if body else {}
        item = dict(symbol=sym, slot=slot, started_at=started, captured_at=finished,
                    status=status, error=error, expiry=p.get('expiry'), atm=p.get('atm'),
                    contracts=len(p.get('rows', [])), strikes=len(p.get('strikes', [])),
                    window_changed=p.get('window_changed'), warnings=p.get('warnings', []),
                    underlying=p.get('underlying'))
        if status == 'COLLECTING' and (datetime.now(ET)-datetime.fromisoformat(started)).total_seconds() > 300:
            item['status'] = 'INTERRUPTED'
        if details:
            item['data'] = p or None
        result.append(item)
    return dict(enabled=enabled(path), day=day, symbols=list(SYMBOLS), interval_minutes=30,
                expiry_selection='nearest_listed', rows=result)
