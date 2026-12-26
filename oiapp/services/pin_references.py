"""Frozen opening OI references and separately labelled activity proxies.

Read-only chart requests never fetch a chain or start a flow collector. Volume
is not added to OI, and signed flow is not treated as outstanding inventory.
"""
from contextlib import closing
from datetime import datetime
import json
import sqlite3

from .gex_engine import number, prepare, atm_iv
from .option_models import gex_gamma
from .market_clock import ET, market_now, sqlite_epoch, parse_market_stamp
from .gex_strike_window import select_strikes


def measure(payload, field):
    rows = payload.get('rows') or []
    empty = dict(max_pain=None, pin=None, contracts=len(rows), quality='UNAVAILABLE')
    if not rows:
        return empty
    normalized = []
    for raw in rows:
        k, weight = number(raw.get('strike')), number(raw.get(field))
        side = str(raw.get('type', '')).lower()
        if k is None or k <= 0 or weight is None or weight < 0 or side not in ('call','put'):
            return dict(empty, quality='INCOMPLETE_WEIGHTS')
        multiplier=number(raw.get('contract_multiplier'),100)
        if multiplier<=0:
            return dict(empty,quality='INVALID_MULTIPLIER')
        normalized.append(dict(raw, oi=weight, expiration=payload.get('expiry'), multiplier=multiplier))
    if not sum(r['oi'] for r in normalized):
        return dict(empty, quality='ZERO_WEIGHT')
    strikes = sorted({float(r['strike']) for r in normalized})
    pain = min(strikes, key=lambda settle: sum(
        r['oi']*r['multiplier']*max(0,settle-float(r['strike']) if r['type']=='call' else float(r['strike'])-settle)
        for r in normalized))
    pin, quality = None, 'PARTIAL'
    try:
        asof = datetime.fromisoformat(payload['captured_at'])
        spot = number(payload.get('spot'))
        prepared, skipped, filled = prepare(normalized, asof=asof, fallback_iv=atm_iv(normalized,spot))
        # Same +calls/-puts and marked-to-market gamma convention as GEX.
        # Missing Greek inputs do not silently select a pin from fewer rows.
        if len(prepared) == len(normalized):
            values = {}
            for row in prepared:
                exposure = gex_gamma(spot,row['strike'],row['days'],row['iv'])*row['oi']*row['multiplier']*spot*spot*.01
                values[row['strike']] = values.get(row['strike'],0)+(exposure if row['side']=='c' else -exposure)
            if any(values.values()):
                pin = max(sorted(values),key=lambda k:abs(values[k]))
            quality = 'PARTIAL' if skipped or filled or len(rows)!=42 else 'OBSERVED_WINDOW'
    except (ValueError, TypeError, KeyError, ImportError):
        pass
    return dict(max_pain=pain, pin=pin, contracts=len(rows), quality=quality)


def calculate(payload):
    return dict(oi=measure(payload,'oi'), activity=measure(payload,'day_volume'),
                method='OI payout minimum / strongest absolute net GEX; volume substituted only in activity proxies',
                scope='Selected ATM +/-10 strike window, not the full chain',
                assumption='Calls positive / puts negative gamma; not observed dealer inventory',
                activity_note='Volume includes opening, closing and repeated trading; activity proxies are not live OI max pain.')


def overnight_rows(path, symbol, expiry, opened):
    """(rows, fetch stamp, source) of the last option capture before the open."""
    with closing(sqlite3.connect(path,timeout=2)) as con:
        tables={r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type IN ('table','view')")}
        table='options_capture_latest' if 'options_capture_latest' in tables else 'options'
        if table not in tables:
            return None
        columns={r[1] for r in con.execute('PRAGMA table_info('+table+')')}
        if not {'symbol','expiration','fetch_ts','strike','type','oi'}<=columns:
            return None
        epoch=sqlite_epoch()
        found=con.execute('SELECT fetch_ts FROM '+table+' WHERE symbol=? AND expiration=? AND '+epoch+'<=julianday(?) AND '+epoch+'>=julianday(?)-7 ORDER BY '+epoch+' DESC LIMIT 1',
                          (symbol,expiry,opened.isoformat(),opened.isoformat())).fetchone()
        if not found:
            return None
        cursor=con.execute('SELECT * FROM '+table+' WHERE symbol=? AND expiration=? AND fetch_ts=? LIMIT 4000',
                           (symbol,expiry,found[0]))
        names=[r[0] for r in cursor.description]
        raw=[dict(zip(names,r)) for r in cursor]
    preferred=sorted(raw,key=lambda r:(0 if str(r.get('data_source','')).lower().startswith('tastytrade') else 1))
    rows={}
    for r in preferred:
        r=dict(r,type='call' if str(r['type']).lower().startswith('c') else 'put' if str(r['type']).lower().startswith('p') else '')
        rows.setdefault((number(r['strike']),r['type']),r)
    return list(rows.values()),found[0],preferred[0].get('data_source') if preferred else None


def overnight(path, symbol, expiry, now):
    """One exact pre-open OI capture; never mix later intraday snapshots.

    The fixed pin uses the saved spot/IV at that capture's valuation time. It
    is labelled a pre-open model, not a reconstruction of an observed 09:30 pin.
    """
    opened=now.astimezone(ET).replace(hour=9,minute=30,second=0,microsecond=0)
    if now<opened:
        return None
    try:
        saved=overnight_rows(path,symbol,expiry,opened)
        if not saved:
            return None
        rows,fetched,source=saved
        spots=[number(r.get('underlying'),number(r.get('underlying_price'),number(r.get('spot')))) for r in rows]
        spot=next((v for v in spots if v is not None and v>0),None)
        if spot:
            selected=select_strikes([r['strike'] for r in rows],spot)
            rows=[r for r in rows if number(r['strike']) in selected]
        stamp=parse_market_stamp(fetched).isoformat()
        p=dict(rows=rows,spot=spot,expiry=expiry,captured_at=stamp)
        metrics=measure(p,'oi')
        if metrics['max_pain'] is None:
            return None
        return dict(slot=opened.isoformat(),captured_at=stamp,source_asof=stamp,expiry=expiry,
                    reference_kind='overnight_oi',oi=metrics,activity={},
                    source=source,
                    strikes=sorted({number(r['strike']) for r in rows}),
                    window_anchor=spot,oi_asof_verified=False,
                    model_note='Fixed pre-open OI map; pin uses saved spot/IV at source timestamp, not observed 09:30 price/IV.')
    except (sqlite3.Error,ValueError,TypeError,KeyError):
        return None


def checkpoint_flow(path, symbol, payload):
    """Capture already-collected flow evidence; no feed or streamer imports."""
    empty = dict(status='UNAVAILABLE', focus=None, bias=None)
    now = datetime.fromisoformat(payload['captured_at'])
    try:
        with closing(sqlite3.connect(path,timeout=2)) as con:
            if not con.execute("SELECT 1 FROM sqlite_master WHERE name='delta_flow_checkpoint'").fetchone():
                return empty
            records = con.execute('SELECT payload FROM delta_flow_checkpoint WHERE symbol=? AND day=?',
                                  (symbol, now.astimezone(ET).date().isoformat())).fetchall()
        candidates=[]
        for (body,) in records:
            state=json.loads(body)
            last=number(state.get('last'))
            if (state.get('expiry')!=payload.get('expiry') or last is None or
                not 0 <= now.timestamp()-last <= 120 or state.get('gap') or state.get('corrections') or
                state.get('status')!='collecting'):
                continue
            candidates.append(state)
        if not candidates:
            return empty
        state=max(candidates,key=lambda s:s['last'])
        by_strike, total, classified = {}, 0., 0.
        selected=set(payload.get('strikes') or [])
        for row in state.get('strike_rows',{}).values():
            k, value = number(row.get('strike')), number(row.get('delta'))
            if k not in selected:
                continue
            total += number(row.get('volume'),0)
            classified += number(row.get('classified_volume'),0)
            if value is not None and number(row.get('classified_volume'),0)>0:
                by_strike[k] = by_strike.get(k,0)+value
        coverage=classified/total if total else 0
        if coverage<.7 or not any(by_strike.values()):
            return dict(empty, status='INSUFFICIENT_CLASSIFIED_FLOW', coverage=coverage)
        net=sum(by_strike.values())
        return dict(status='OBSERVED_PARTIAL_SESSION', focus=max(sorted(by_strike),key=lambda k:abs(by_strike[k])),
                    bias='positive' if net>0 else 'negative' if net<0 else 'balanced',
                    net_delta=net, coverage=coverage, asof=datetime.fromtimestamp(state['last'],ET).isoformat(),
                    started=state.get('started'), note='Observed classified net dollar-delta focus since collector activation; not a pin or institutional ownership.')
    except (sqlite3.Error, ValueError, KeyError, TypeError):
        return empty


def read(path, symbol, expiry, now=None):
    now=now or market_now()
    day=now.astimezone(ET).date().isoformat()
    out=dict(symbol=symbol, expiry=expiry, day=day, opening=None, latest=None,
             history=[], note='Opening reference unavailable: no matching pre-open OI or 09:30 capture. Activity proxies update only from saved 30-minute snapshots.')
    try:
        with closing(sqlite3.connect(path,timeout=2)) as con:
            records=con.execute('SELECT payload FROM strike_snapshots WHERE symbol=? AND day=? AND payload IS NOT NULL ORDER BY slot LIMIT 20',
                                (symbol,day)).fetchall()
        for (body,) in records:
            p=json.loads(body)
            if p.get('expiry')!=expiry or not p.get('rows') or datetime.fromisoformat(p['captured_at'])>now:
                continue
            metrics=p.get('pin_metrics') or calculate(p)
            item=dict(slot=p['slot'], captured_at=p['captured_at'], oi=metrics['oi'], activity=metrics['activity'],
                      flow=p.get('flow_focus') or dict(status='UNAVAILABLE',focus=None,bias=None),
                      strikes=p.get('strikes'), window_changed=p.get('window_changed',False))
            out['history'].append(item)
            if datetime.fromisoformat(p['slot']).astimezone(ET).strftime('%H:%M')=='09:30':
                out['opening']=item
            out['latest']=item
        frozen=next((json.loads(body).get('opening_oi_reference') for (body,) in records
                     if json.loads(body).get('expiry')==expiry and json.loads(body).get('opening_oi_reference')),None)
        out['opening']=frozen or overnight(path,symbol,expiry,now) or out['opening']
        if out['opening']:
            out['note']='09:30 OI references frozen at their actual capture time. Activity proxies use cumulative volume, not live OI.'
        if out['latest']:
            age=(now-datetime.fromisoformat(out['latest']['captured_at'])).total_seconds()
            out['age_seconds']=age
            out['stale']=age>35*60
    except (sqlite3.Error,ValueError,KeyError,TypeError):
        out['note']='Saved pin references unavailable.'
    return out
