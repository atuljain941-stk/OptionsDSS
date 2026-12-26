"""Provider bid/ask aggregate CVD. No raw prints, no candle-direction estimates."""
from contextlib import closing
from datetime import datetime,timedelta,timezone
from decimal import Decimal,InvalidOperation
import asyncio,json,math,re,sqlite3,threading
from time import monotonic
import pandas as pd
from ..config import DB_PATH
from . import mrt_monitor_data as data
from .market_clock import market_now

_LOCK=threading.Lock()
_META={}


def config(body=None):
    if body is not None and not isinstance(body,dict):raise ValueError('Expected CVD settings')
    body=body or {};symbols=body.get('symbols',['/ES','/NQ','BTC/USD'])
    if isinstance(symbols,str):symbols=symbols.split(',')
    if not isinstance(symbols,list) or not 1<=len(symbols)<=6:raise ValueError('Use 1–6 symbols for lightweight capture')
    names=[]
    for symbol in symbols:
        s=str(symbol).strip().upper()
        if not re.fullmatch(r'/?[A-Z0-9.\-]{1,16}(?:/USD)?',s):raise ValueError('Unsupported symbol: '+s)
        names.append(s)
    interval=str(body.get('interval','15m')).lower()
    if interval not in ('5m','15m','30m'):raise ValueError('CVD interval must be 5m, 15m or 30m')
    session=body.get('session','extended')
    if session not in ('regular','extended'):raise ValueError('Choose regular or extended stock hours')
    return dict(symbols=list(dict.fromkeys(names)),interval=interval,session=session)


def connect():
    con=sqlite3.connect(DB_PATH,timeout=5);con.row_factory=sqlite3.Row;return con


def install():
    with closing(connect()) as con:
        con.executescript('''CREATE TABLE IF NOT EXISTS cvd_aggregates (
            symbol TEXT,contract TEXT,session TEXT,interval TEXT,bar TEXT,body TEXT NOT NULL,
            PRIMARY KEY(symbol,contract,session,interval,bar));
            CREATE TABLE IF NOT EXISTS cvd_checks(source_id INTEGER,symbol TEXT,body TEXT NOT NULL,PRIMARY KEY(source_id,symbol));''');con.commit()


def quantity(value):
    if value is None or isinstance(value,bool):raise ValueError('Missing volume fields')
    try:d=Decimal(str(value))
    except InvalidOperation:raise ValueError('Invalid volume fields') from None
    if not d.is_finite() or d<0:raise ValueError('Invalid volume fields')
    return d


def analyze(events,meta,interval,start,end,now,expected):
    """Verify completed native aggregates, replacing corrections by timestamp."""
    minutes=int(interval[:-1]);latest={};issues=[];cut=pd.Timestamp(now)-pd.Timedelta(seconds=5)
    for e in events:
        try:
            at=pd.Timestamp(int(e.time),unit='ms',tz='UTC');close=at+pd.Timedelta(minutes=minutes)
            if at<start or close>end or close>cut:continue
            name=str(getattr(e,'event_symbol',''))
            if name.partition('{')[0]!=meta['streamer']:raise ValueError('Wrong streamer symbol in response')
            flags=int(getattr(e,'event_flags',0))
            if flags&1 or flags&16:raise ValueError('Incomplete snapshot/transaction flags')
            if flags&2:latest.pop(at,None);continue
            volume=quantity(getattr(e,'volume',None));bid=quantity(getattr(e,'bid_volume',None));ask=quantity(getattr(e,'ask_volume',None))
            if not all(math.isfinite(float(v)) for v in (volume,bid,ask)):raise ValueError('Volume exceeds supported numeric range')
            tol=max(Decimal('0.000000000001'),volume*Decimal('0.00000001'))
            if abs(volume-bid-ask)>tol:raise ValueError('Bid/ask volume does not reconcile with total volume')
            price=float(e.close)
            if not math.isfinite(price) or price<=0:raise ValueError('Invalid aggregate close')
            latest[at]=dict(bar=at.isoformat(),closed_at=close.isoformat(),volume=float(volume),buy_volume=float(ask),sell_volume=float(bid),delta=float(ask-bid),close=price)
        except (ValueError,TypeError,AttributeError,OverflowError) as exc:issues.append(str(exc))
    wanted=pd.DatetimeIndex(expected)
    found=pd.DatetimeIndex(sorted(latest),tz='UTC')
    if len(wanted)!=len(found) or not wanted.as_unit('ns').equals(found.as_unit('ns')):issues.append(f'Missing completed aggregate bars: expected {len(wanted)}, received {len(found)}')
    bars=[latest[t] for t in sorted(latest)]
    if not bars or not any(b['volume']>0 for b in bars):issues.append('No nonzero completed volume observed; feed support not established')
    if meta['asset']=='crypto' and not any(b[k]!=int(b[k]) for b in bars for k in ('volume','buy_volume','sell_volume')):
        issues.append('Fractional crypto volume not observed; quantity precision not validated')
    good=not issues;running=Decimal(0)
    for b in bars:
        running+=Decimal(str(b['delta']))
        if not math.isfinite(float(running)):good=False;issues.append('Cumulative volume exceeds supported numeric range')
        b['cvd']=float(running) if good else None
    if not good:
        for b in bars:b['cvd']=None
    return dict(symbol=meta['symbol'],contract=meta['contract'],streamer=meta['streamer'],asset=meta['asset'],unit=meta['unit'],calendar=meta['calendar'],expiry=meta.get('expiry'),
        interval=interval,session=meta['session'],anchor=start.isoformat(),expected_end=end.isoformat(),checked_at=pd.Timestamp(now).isoformat(),
        status='Provider aggregates validated' if good else 'Unavailable / not validated',supported=good,cvd=bars[-1]['cvd'] if good else None,
        delta=bars[-1]['delta'] if good else None,bar_close=bars[-1]['closed_at'] if bars else None,bars=bars,errors=list(dict.fromkeys(issues))[:5],
        method='Provider bid/ask aggregate CVD; not an independently audited aggressor tape',scope='Resolved contract / provider venue only',
        note='No OHLC-direction fallback. Session CVD requires complete, reconciled provider aggregates. Direct-symbol context only; not a reversal trigger.')


def bounds(meta,interval,now):
    cut=pd.Timestamp(now)-pd.Timedelta(seconds=5);span=pd.Timedelta(minutes=int(interval[:-1]))
    if meta['asset']=='crypto':start=cut.tz_convert('UTC').normalize();finish=start+pd.Timedelta(days=1)
    else:
        item=dict(symbol=meta['contract'],calendar=meta['calendar'],session=meta['session'])
        cal=data.schedule(item,now,days=10,tf=interval);eligible=cal.loc[cal.market_open<=cut]
        if eligible.empty:raise ValueError('No exchange session available')
        row=eligible.iloc[-1];start=row.market_open;finish=row.market_close
        if pd.notna(row.get('break_start')):raise ValueError('Exchange break requires separate CVD segments; unsupported here')
    end=min(finish,start+((cut-start)//span)*span)
    grid=pd.date_range(start,end,freq=span,inclusive='left') if end>start else pd.DatetimeIndex([],tz='UTC')
    return pd.Timestamp(start),pd.Timestamp(end),grid


def resolve(symbol,session,now):
    from .tastytrade_feed import feed
    cached=_META.get((symbol,session))
    if cached and monotonic()<cached[0] and (not cached[1].get('expiry') or now<pd.Timestamp(cached[1]['expiry'])):return cached[1]
    async def lookup():
        from tastytrade.instruments import Future,Cryptocurrency,Equity
        auth=await asyncio.to_thread(feed.get_session)
        if symbol.startswith('/'):
            root=next((r for r in sorted(data.ROOTS,key=len,reverse=True) if symbol=='/'+r or re.fullmatch('/'+r+r'[FGHJKMNQUVXZ]\d{1,4}',symbol)),None)
            if not root:raise ValueError('Future root/calendar not supported')
            values=await Future.get(auth,product_codes=[root]) if symbol=='/'+root else await Future.get(auth,symbols=[symbol])
            values=values if isinstance(values,list) else [values]
            values=[v for v in values if v.active and getattr(v,'is_tradeable',True) is not False and v.stops_trading_at>now and v.streamer_symbol]
            if not values:raise ValueError('No verified active futures contract')
            values.sort(key=lambda v:(not v.active_month,v.stops_trading_at));inst=values[0]
            return dict(symbol=symbol,contract=inst.symbol,streamer=inst.streamer_symbol,asset='future',calendar=data.ROOTS[root],session='futures',unit='contracts',expiry=inst.stops_trading_at.isoformat())
        cls=Cryptocurrency if '/' in symbol else Equity
        inst=await cls.get(auth,symbol)
        if not inst.active or not inst.streamer_symbol or getattr(inst,'is_index',False):raise ValueError('No active traded instrument with volume')
        crypto='/' in symbol
        return dict(symbol=symbol,contract=inst.symbol,streamer=inst.streamer_symbol,asset='crypto' if crypto else 'equity',calendar='NYSE',session='utc_day' if crypto else session,unit='coin' if crypto else 'shares')
    meta=feed.run_coro(asyncio.wait_for(lookup(),5),timeout=6)
    if len(_META)>=128:_META.pop(next(iter(_META)))
    _META[(symbol,session)]=(monotonic()+3600,meta)
    return meta


def provider(meta,interval,start):
    from .tastytrade_feed import feed
    # The resolver's verified streamer is cached for this exact instrument.
    # get_candles' futures resolver uses that verified mapping; no guessed symbols.
    feed._resolved_symbols[meta['contract']]=meta['streamer']
    return feed.get_candles(meta['contract'],interval,start.to_pydatetime(),extended_hours=meta['session']!='regular',idle_timeout=.6,overall_timeout=5)


def run(src,dry_run=False,scheduled=False,loader=None,resolver=None,clock=None,manual=False):
    cfg=config(json.loads(src.get('query_text') or '{}'));now=pd.Timestamp((clock or market_now)());sid=int(src.get('id') or 0)
    if scheduled and not dry_run:
        from ..scanners import signal_notifier as sn
        if not src.get('enabled') or not sn.get_config().get('enabled'):return dict(ok=True,paused=True,sent=0)
    if not src.get('refresh_before_run',True):return dict(ok=True,paused=True,sent=0)
    if not _LOCK.acquire(False):return dict(ok=True,busy=True,sent=0)
    try:
        install();rows=[];errors=[];started=monotonic()
        with closing(connect()) as con:prior={r['symbol']:json.loads(r['body']) for r in con.execute('SELECT symbol,body FROM cvd_checks WHERE source_id=?',(sid,))}
        for symbol in cfg['symbols']:
            try:
                if monotonic()-started>40:raise TimeoutError('CVD validation time budget reached')
                meta=(resolver or resolve)(symbol,cfg['session'],now)
                start,end,grid=bounds(meta,cfg['interval'],now)
                if not len(grid):rows.append(dict(symbol=symbol,status='Waiting for first completed aggregate',supported=False,cvd=None,bars=[],errors=[]));continue
                old=prior.get(symbol,{})
                if scheduled and old.get('config')==cfg and old.get('expected_end')==end.isoformat() and old.get('contract')==meta['contract'] and old.get('interval')==cfg['interval'] and old.get('session')==meta['session']:
                    rows.append(old)
                    if not old.get('supported'):errors.append(dict(symbol=symbol,error='; '.join(old.get('errors') or ['CVD not validated'])))
                    continue
                events=(loader or provider)(meta,cfg['interval'],start)
                row=analyze(events,meta,cfg['interval'],start,end,now,grid);row['config']=cfg;rows.append(row)
                if not row['supported']:errors.append(dict(symbol=symbol,error='; '.join(row['errors'])))
                if not dry_run:
                    with closing(connect()) as con:
                        with con:
                            con.execute('INSERT OR REPLACE INTO cvd_checks VALUES(?,?,?)',(sid,symbol,json.dumps(row,allow_nan=False)))
                            if row['supported']:
                                con.executemany("INSERT INTO cvd_aggregates VALUES(?,?,?,?,?,?) ON CONFLICT(symbol,contract,session,interval,bar) DO UPDATE SET body=excluded.body WHERE cvd_aggregates.body<>excluded.body",
                                    ((symbol,row['contract'],row['session'],cfg['interval'],b['bar'],json.dumps(b,allow_nan=False)) for b in row['bars']))
            except Exception as exc:
                from .job_failures import redact
                error=dict(symbol=symbol,error=redact(f'{type(exc).__name__}: {exc}',250));errors.append(error)
                failed=dict(symbol=symbol,status='Unavailable / not validated',supported=False,cvd=None,bars=[],errors=[error['error']],checked_at=now.isoformat(),config=cfg)
                rows.append(failed)
                if not dry_run:
                    with closing(connect()) as con:
                        with con:con.execute('INSERT OR REPLACE INTO cvd_checks VALUES(?,?,?)',(sid,symbol,json.dumps(failed)))
        return dict(ok=True,sent=0,rows=rows,errors=errors,partial=bool(errors),candidates=0,preview=dry_run,
                    note='CVD is shown only for complete reconciled provider bid/ask aggregates. Checks reflect the latest saved-connection provider response, not an independent tape audit.')
    finally:_LOCK.release()


def view(sid=None):
    from ..scanners import signal_notifier as sn
    install();sources=[s for s in sn.list_sources() if s['kind']=='cvd_capture']
    src=next((s for s in sources if str(s['id'])==str(sid)),None) if sid else next(iter(sources),None)
    with closing(connect()) as con:rows=[json.loads(r[0]) for r in con.execute('SELECT body FROM cvd_checks WHERE source_id=?',((src or {}).get('id',0),))]
    cfg=config(json.loads(src['query_text'])) if src else config()
    rows=[r for r in rows if r.get('config')==cfg]
    for row in rows:
        if not row.get('supported'):continue
        try:
            now=pd.Timestamp(market_now());start,end,_=bounds(row,row['interval'],now)
            current=start.isoformat()==row['anchor'] and end.isoformat()==row['expected_end'] and (not row.get('expiry') or now<pd.Timestamp(row['expiry']))
        except (ValueError,KeyError,ImportError):current=False
        if not current:row.update(supported=False,cvd=None,delta=None,status='Stale aggregate; revalidation required',errors=['Saved aggregate does not cover the latest completed session interval'])
    return dict(source=src,config=cfg,sources=[dict(id=s['id'],label=s['label']) for s in sources],rows=rows,notifier_enabled=bool(sn.get_config().get('enabled')))


def context(symbol,asof,contract=None):
    """Read-only direct-symbol context; never fetch CVD during an entry scan."""
    unavailable='Direct-symbol CVD unavailable / not validated'
    try:
        with closing(connect()) as con:rows=[json.loads(r[0]) for r in con.execute('SELECT body FROM cvd_checks WHERE symbol=?',(symbol,))]
        rows.sort(key=lambda r:pd.Timestamp(r.get('checked_at') or '1970-01-01T00:00Z').timestamp(),reverse=True)
        if not rows or not rows[0].get('supported'):return unavailable
        r=rows[0];age=(pd.Timestamp(asof)-pd.Timestamp(r['bar_close'])).total_seconds()
        if contract is not None and contract!=r['contract']:return unavailable
        if r.get('expiry') and pd.Timestamp(asof)>=pd.Timestamp(r['expiry']):return unavailable
        if pd.Timestamp(asof)>=pd.Timestamp(r['anchor'])+pd.Timedelta(days=1):return unavailable
        if not 0<=age<=int(r['interval'][:-1])*120:return unavailable
        return f"Direct {symbol} provider CVD {r['cvd']:+.4g}; last {r['interval']} {r['session']} delta {r['delta']:+.4g} {r['unit']} (supporting context only)"
    except (sqlite3.Error,ValueError,KeyError):return unavailable


def save(body):
    from ..scanners import signal_notifier as sn
    if not isinstance(body,dict):raise ValueError('Expected CVD settings')
    cfg=config(body.get('config'));enabled=body.get('enabled',False)
    if type(enabled) is not bool:raise ValueError('Invalid capture switch')
    sid=body.get('source_id');old=sn.get_source(int(sid)) if sid else None
    if sid and (not old or old['kind']!='cvd_capture'):raise ValueError('CVD source not found')
    payload=dict(kind='cvd_capture',label=str(body.get('label') or 'CVD aggregates')[:100],query_text=json.dumps(cfg),enabled=enabled,
                 interval_sec=60,schedule_kind='interval',run_session='always',candle_session=cfg['session'],refresh_before_run=1)
    src=sn.update_source(int(sid),payload) if sid else sn.create_source(payload)
    return view(src['id'])
