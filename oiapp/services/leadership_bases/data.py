"""Bounded shared OHLC(V), local research metadata, candidate-only option IO."""
from contextlib import closing
from datetime import timedelta
import json
import math
import sqlite3
import pandas as pd
from .. import mrt_monitor_data as candles,alert_source_policy
from ..market_clock import market_now
from . import engine


def item(symbol,c):return dict(symbol=symbol,calendar='NYSE',session=c['session'],refresh=60)


def expected(symbol,c,now,tf=None):
    tf=tf or c['timeframe'];cal=candles.schedule(item(symbol,c),now,tf=tf)
    return candles.expected_close(cal,tf,candles.MINUTES[candles.base_interval(tf)],pd.Timestamp(now)-pd.Timedelta(seconds=5))


def load(symbol,c,now,tf=None):
    tf=tf or c['timeframe'];i=item(symbol,c)
    f=candles.load(i,tf,now,history_bars=400,include_volume=True,cache_only=not alert_source_policy.current().get('refresh_before_run',True))
    cal=candles.schedule(i,now,days=max(900,(pd.Timestamp(now)-f.index[0]).days+20),tf=tf)
    cut=pd.Timestamp(now)-pd.Timedelta(seconds=5)
    if tf=='1d':grid=list(cal.market_close[cal.market_close<=cut])
    elif tf=='1w':
        ends=cal.groupby(cal.index.to_period('W-FRI')).market_close.max();grid=list(ends[ends<=cut])
    else:grid=[end for _,end,_ in candles.buckets(cal,candles.MINUTES[tf],candles.MINUTES[candles.base_interval(tf)]) if end<=cut]
    wanted=pd.DatetimeIndex(grid[-320:])
    if len(wanted)<320 or not wanted.isin(f.index).all():raise ValueError(f'{symbol} {tf}: missing completed history in 320-bar context')
    return f.loc[wanted]


def market_open(now):
    cal=candles.schedule(dict(symbol='SPY',calendar='NYSE',session='regular'),now,days=5,tf='1d')
    return any(r.market_open<=pd.Timestamp(now)<r.market_close for r in cal.itertuples())


def metadata(symbol,c,now,path):
    from ..ema_market_context import sector
    sec=sector(symbol)
    if sec.get('etf')==symbol:sec=dict(sec,etf=None,applicable=False)
    out=dict(sector=sec,sector_applicable=sec['applicable'],growth=dict(status='Unavailable'),earnings={})
    with closing(sqlite3.connect(path,timeout=2)) as con:
        con.row_factory=sqlite3.Row
        try:
            r=con.execute('SELECT * FROM fundamentals_snapshot WHERE symbol=? AND fetch_error IS NULL',(symbol,)).fetchone()
            if r:
                row=dict(r);stamp=next((row[k] for k in ('last_pull_date','updated','fetch_date','updated_at') if row.get(k)),None)
                age=(pd.Timestamp(now).tz_convert('America/New_York').date()-pd.Timestamp(stamp).date()).days if stamp else 10000
                revenue=row.get('revenue_growth');earnings=row.get('earnings_growth')
                if revenue is not None and earnings is not None and math.isfinite(float(revenue)) and math.isfinite(float(earnings)):
                    out['growth']=dict(status='Current' if 0<=age<=c['growth_age_days'] else 'Stale',revenue=float(revenue),earnings=float(earnings),asof=stamp,
                        note='Stored growth percentages; verify accounting periods and small/negative earnings-base effects')
        except (sqlite3.OperationalError,ValueError,TypeError):pass
        try:
            r=con.execute('SELECT next_earn_date,next_earn_confirmed,fetch_date FROM earnings_calendar WHERE symbol=?',(symbol,)).fetchone()
            if r and r[0]:
                checked=pd.Timestamp(r[2]);checked=checked.tz_localize('America/New_York') if checked.tzinfo is None else checked
                out['earnings']=dict(date=str(r[0])[:10],confirmed=bool(r[1]),checked_at=checked.isoformat())
        except (sqlite3.OperationalError,ValueError,TypeError):pass
        try:
            r=con.execute('SELECT thesis,source_url,reviewed_at FROM lb_notes WHERE symbol=?',(symbol,)).fetchone()
            if r:out['story']=dict(note=r[0],source_url=r[1],reviewed_at=r[2])
        except sqlite3.OperationalError:pass
    if not sec['applicable']:out['earnings']=dict(not_applicable=True)
    return out


def option_snapshot(symbol,c,now,path,refresh=False):
    with closing(sqlite3.connect(path,timeout=2)) as con:
        row=con.execute('SELECT body FROM lb_chains WHERE symbol=?',(symbol,)).fetchone()
        saved=json.loads(row[0]) if row else None
        if not refresh:return saved
        today=pd.Timestamp(now).tz_convert('America/New_York').date()
        try:
            names=[r[0] for r in con.execute('SELECT DISTINCT expiration FROM options WHERE symbol=? AND expiration BETWEEN ? AND ? ORDER BY expiration',
                (symbol,str(today+timedelta(days=c['min_dte'])),str(today+timedelta(days=c['max_dte']))))]
        except sqlite3.OperationalError:names=[]
    if not names:raise ValueError('No stored expiry metadata in the DTE window; fetch the symbol option chain first')
    from ..tastytrade_feed import feed
    expiries=sorted(names,key=lambda e:abs((pd.Timestamp(e).date()-today).days-(c['min_dte']+c['max_dte'])/2))[:2]
    raw=feed.get_multi_expiry_chain_snapshot(symbol,expiries=expiries,max_dte=c['max_dte'],weekly_expiry_limit=2,
        strikes_each_side=10,collect_timeout=4,include_liquidity=True,request_source='leadership_bases')
    spot=feed.get_snapshot(symbol)
    if not raw.get('ok') or spot.get('status')!='live':raise ValueError('Fresh option/underlying quotes unavailable')
    def stamp(value):
        t=pd.Timestamp(value,unit='ms',tz='UTC') if isinstance(value,(int,float)) else pd.Timestamp(value)
        if t.tzinfo is None:raise ValueError('Missing quote timezone')
        return t.tz_convert('UTC').isoformat()
    contracts=[]
    for expiration,rows in raw.get('by_expiry',{}).items():
        for q in rows:
            try:
                if q.get('contract_multiplier')!=100 or not q.get('root_symbol') or q['root_symbol']!=q.get('underlying_symbol') or q['underlying_symbol']!=symbol:continue
                contracts.append(dict(type=str(q['type']).upper(),expiration=expiration,strike=float(q['strike']),bid=float(q['bid']),ask=float(q['ask']),
                    delta=float(q['delta']),oi=int(q['oi']),quote_time=min(stamp(q['bid_time']),stamp(q['ask_time'])),standard=True,multiplier=100))
            except (ValueError,TypeError,KeyError,OverflowError):continue
    value=dict(symbol=symbol,contracts=contracts,source='tastytrade',underlying_price=next((spot.get(k) for k in ('last','mid','mark') if spot.get(k) is not None),None),
               underlying_quote_time=stamp(spot.get('updated_at')),received_at=pd.Timestamp(market_now()).isoformat())
    # Only one aggregated option snapshot per symbol; no trade-stream storage.
    with closing(sqlite3.connect(path,timeout=3)) as con:
        with con:con.execute('INSERT OR REPLACE INTO lb_chains VALUES(?,?)',(symbol,json.dumps(value,allow_nan=False)))
    return value
