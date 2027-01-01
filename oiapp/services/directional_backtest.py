"""Manual point-in-time replay; optional explicit history fills, no automatic jobs."""
from collections import OrderedDict
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
import re
import sqlite3
import threading
from time import monotonic
import uuid

import numpy as np
import pandas as pd
from .market_clock import market_now
from .mrt_bars import schedule_for
from .historical_sessions import session_name, calendar_for

ET='America/New_York'
WIDTHS={'2m':2,'5m':5,'15m':15,'1h':60,'2h':120,'4h':240}
PERIODS={'1d':'D','1w':'W-SUN','1m':'M','3m':'Q-DEC'}
TFS=tuple(WIDTHS)+tuple(PERIODS)
COLS=['Open','High','Low','Close','Volume']


@dataclass(frozen=True)
class Config:
    start:date
    end:date
    entry_tf:str='1h'
    direction:str='bullish'
    holding_days:int=5
    day_mode:str='calendar'
    path_mode:str='close'
    touches_allowed:bool=True
    overlap:bool=True
    fetch_missing:bool=False
    max_symbols:int=250
    max_evaluations:int=200000
    timeout:int=600
    session:str='regular'


def boolean(value,name):
    if type(value) is not bool:raise ValueError(name+' must be true or false')
    return value


def integer(value,name,lo,hi):
    if isinstance(value,bool):raise ValueError(name+' must be an integer')
    try:n=float(value)
    except (TypeError,ValueError):raise ValueError(name+' must be an integer') from None
    if not np.isfinite(n) or n!=int(n) or not lo<=n<=hi:raise ValueError(f'{name} must be {lo}–{hi}')
    return int(n)


def config(payload):
    try:start=date.fromisoformat(str(payload.get('start_date','')));end=date.fromisoformat(str(payload.get('end_date','')))
    except ValueError:raise ValueError('Start and end must be YYYY-MM-DD dates') from None
    if start>end:raise ValueError('Start must not be after end')
    tf=str(payload.get('entry_timeframe','1h')).strip().lower()
    direction=str(payload.get('direction','bullish')).lower()
    daymode=str(payload.get('day_mode','calendar')).lower();pathmode=str(payload.get('path_mode','close')).lower()
    if tf not in TFS:raise ValueError('Unsupported entry timeframe')
    if direction not in ('bullish','bearish'):raise ValueError('Direction must be bullish or bearish')
    if daymode not in ('calendar','trading'):raise ValueError('Holding unit must be calendar or trading')
    if pathmode not in ('close','wick'):raise ValueError('Path checks must be close or wick')
    if (end-start).days>3653:raise ValueError('Use a date range of at most ten years')
    return Config(start,end,tf,direction,integer(payload.get('holding_days',5),'Holding days',1,365),daymode,pathmode,
                  boolean(payload.get('touches_allowed',True),'Touches allowed'),
                  boolean(payload.get('allow_overlap',True),'Overlap'),boolean(payload.get('fetch_missing',True),'Fetch missing'),
                  integer(payload.get('max_symbols',250),'Max symbols',1,500),
                  integer(payload.get('max_evaluations',200000),'Max evaluations',1,500000),
                  integer(payload.get('timeout_sec',600),'Time limit',10,900),session_name(payload.get('session','regular')))


def frame(raw,intraday=False,naive_zone=ET):
    if raw is None or raw.empty:return pd.DataFrame(columns=COLS)
    f=raw.copy();f.columns=[str(c).title() for c in f.columns]
    if not set(COLS)<=set(f.columns):raise ValueError('OHLCV fields missing')
    idx=pd.DatetimeIndex(pd.to_datetime(f.index,errors='coerce'))
    if idx.hasnans or idx.has_duplicates:raise ValueError('Invalid/duplicate candle timestamps')
    if intraday:
        idx=idx.tz_localize(naive_zone,ambiguous='raise',nonexistent='raise') if idx.tz is None else idx
        idx=idx.tz_convert('UTC')
    else:
        if idx.tz is not None:idx=idx.tz_convert(ET).tz_localize(None)
        idx=idx.normalize()
        if idx.has_duplicates:raise ValueError('Duplicate daily observations')
    f=f[COLS].apply(pd.to_numeric,errors='coerce');f.index=idx
    valid=np.isfinite(f.to_numpy()).all(axis=1)&(f[['Open','High','Low','Close']]>0).all(axis=1)&(f.Volume>=0)
    valid &= (f.High>=f[['Open','Low','Close']].max(axis=1))&(f.Low<=f[['Open','High','Close']].min(axis=1))
    # Invalid rows remain gaps; they are never forward-filled into winners.
    return f.loc[valid].sort_index()


def prepare(raw,tf,calendar,unit=None):
    """Actual complete buckets + an independent expected calendar grid."""
    if tf in WIDTHS:
        unit=unit or WIDTHS[tf]
        f=frame(raw,True)
        step=pd.Timedelta(minutes=unit);span=pd.Timedelta(minutes=WIDTHS[tf])
        if WIDTHS[tf]%unit:raise ValueError('Cannot synthesize '+tf+' from '+str(unit)+' minute bars')
        records=[]
        for row in calendar.itertuples():
            records.extend((t,min(t+span,row.market_close)) for t in pd.date_range(row.market_open,row.market_close,freq=span,inclusive='left'))
        grid=pd.DataFrame(records,columns=['open','end']).set_index('open',drop=False)
        if f.empty:return f,grid
        days=pd.DatetimeIndex(f.index.tz_convert(ET).date)
        opened=pd.DatetimeIndex(days.map(calendar.market_open));closed=pd.DatetimeIndex(days.map(calendar.market_close))
        left=opened+((f.index-opened)//span)*span
        right=(left+span).where(left+span<=closed,closed)
        valid=opened.notna()&(f.index>=opened)&(f.index<closed)&((f.index-opened)%step==pd.Timedelta(0))
        w=f.loc[valid].copy();w['_left']=left[valid];w['_right']=right[valid]
        groups=w.groupby('_left');out=groups.agg(dict(zip(COLS,['first','max','min','last','sum'])))
        ends=groups._right.first();expected=((ends-out.index)/step).apply(np.ceil)
        out=out.loc[groups.size().eq(expected)];out['_closed_at']=ends.reindex(out.index)
    else:
        f=frame(raw)
        period=calendar.index.to_period(PERIODS[tf])
        grid=calendar.groupby(period).agg(open=('market_open','first'),end=('market_close','last'),count=('market_close','size'))
        grid.index=grid.index.start_time
        if f.empty:return f,grid
        f=f.loc[f.index.isin(calendar.index)].copy()
        groups=f.groupby(f.index.to_period(PERIODS[tf]).start_time)
        out=groups.agg(dict(zip(COLS,['first','max','min','last','sum'])))
        out=out.loc[groups.size().eq(grid['count'].reindex(out.index))]
        out['_closed_at']=pd.to_datetime(out.index.map(grid.end),utc=True)
    out['_closed_at']=pd.to_datetime(out['_closed_at'],utc=True)
    out['_opened_at']=pd.to_datetime(out.index.map(grid.open),utc=True)
    out['_sequence']=pd.Series(range(len(grid)),index=grid.index).reindex(out.index).to_numpy()
    return out,grid


def read_sql(path,table,symbol,start,end,interval=None):
    """Known table/column layouts only. Existing cache is opened read-only."""
    if not path or not Path(path).is_file():return pd.DataFrame(columns=COLS)
    layouts={
        'price_cache':('date','symbol'),
        'market_bars':('bar_time','symbol'),
        'intraday_price_cache':('ts','symbol'),
        'intraday_2m_price_cache':('ts_et','symbol')}
    stamp,key=layouts[table]
    with sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=3) as con:
        if not con.execute('SELECT 1 FROM sqlite_master WHERE type=? AND name=?',('table',table)).fetchone():return pd.DataFrame(columns=COLS)
        cols={r[1] for r in con.execute('PRAGMA table_info('+table+')')}
        if not {'open','high','low','close','volume',stamp,key}<=cols:return pd.DataFrame(columns=COLS)
        where='';args=[symbol,str(start),str(end+timedelta(days=1))]
        if interval is not None:
            col='timeframe' if table=='intraday_2m_price_cache' else 'interval'
            where=' AND '+col+'=?';args.append(interval)
        rows=con.execute(f'SELECT {stamp},open,high,low,close,volume FROM {table} WHERE {key}=? AND {stamp}>=? AND {stamp}<?'+where+f' ORDER BY {stamp}',args).fetchall()
    if not rows:return pd.DataFrame(columns=COLS)
    return pd.DataFrame([r[1:] for r in rows],index=pd.to_datetime([r[0] for r in rows],utc=True) if table=='intraday_2m_price_cache' else pd.to_datetime([r[0] for r in rows]),columns=COLS)


def load_history(symbol,interval,start,end,fetch_missing=False,session='regular'):
    from ..config import DB_PATH
    from ..scanners.sqlite_store import DEFAULT_SQLITE_MARKET_DB
    from . import historical_sessions as hs
    session=session_name(session)
    candidates=[]
    if interval=='1d':
        candidates=[read_sql(DEFAULT_SQLITE_MARKET_DB,'market_bars',symbol,start,end,'1d'),read_sql(DB_PATH,'price_cache',symbol,start,end)]
    else:
        candidates=[hs.read(DB_PATH,symbol,interval,start,end,session)]
        if session=='regular':
            candidates.insert(0,read_sql(DB_PATH,'intraday_price_cache',symbol,start,end) if interval=='1h'
                              else read_sql(DB_PATH,'intraday_2m_price_cache',symbol,start,end,interval))
    normalized=[frame(f,interval!='1d') for f in candidates if f is not None and not f.empty]
    source='Local SQLite ('+session+')';error=None;details={}
    if fetch_missing and interval!='1d':
        try:
            native,details=hs.download(symbol,interval,start,end,session)
            hs.store(DB_PATH,symbol,interval,native,session)
            normalized.append(native);source+=' + historical provider'
        except Exception as exc:error='Historical fetch failed: '+str(exc)[:200]
    elif fetch_missing:
        from .yf_session import yf
        if yf is None:error='Historical provider unavailable'
        else:
            now=market_now().date()
            lower=max(start,now-timedelta(days=59 if interval in ('2m','5m','15m') else 729)) if interval!='1d' else start
            upper=min(end+timedelta(days=1),now+timedelta(days=1))
            if lower<upper:
                try:
                    data=yf.download([symbol],start=str(lower),end=str(upper),interval=interval,group_by='ticker',
                                     auto_adjust=False,prepost=False,threads=False,progress=False,ignore_tz=False,timeout=8)
                    if isinstance(data.columns,pd.MultiIndex):data=data[symbol]
                    native=frame(data,interval!='1d')
                    if not native.empty:normalized.append(native);source='Local SQLite + historical provider'
                    else:error='Provider returned no historical '+interval+' bars'
                except Exception as exc:error='Historical fetch failed: '+type(exc).__name__
            else:error='Requested dates are outside provider retention; local history required'
    if not normalized:return pd.DataFrame(columns=COLS),dict(source=source,error=error or 'No local '+interval+' history')
    merged=pd.concat(normalized).sort_index(kind='stable');merged=merged.loc[~merged.index.duplicated(keep='last')]
    return merged,dict(source=source,error=error,fetch_attempted=fetch_missing,**details)


class PrefixSeries(Mapping):
    """Causal precomputed series, sliced at this timeframe's completion cutoff."""
    def __init__(self,source,end):self.source,self.end=source,end
    def __getitem__(self,key):
        s=self.source[key].iloc[:self.end]
        if key in ('ema_rsi14_90','rsi_diff_90'):
            maturity=self.source['rsi14'].notna().cumsum().iloc[:self.end]>=500
            s=s.where(maturity)
        return s
    def __iter__(self):return iter(set(self.source)|set(getattr(self.source,'factories',{})))
    def __len__(self):return len(set(self.source)|set(getattr(self.source,'factories',{})))


def warmup_requirements(root,sb,entry_tf):
    """Per-timeframe requirements, without imposing EMA warmup on raw OHLC."""
    needs={tf:2 for tf in sb._required_timeframes(root,default_tf=entry_tf)}
    def walk(node,default):
        if isinstance(node,sb.IdentifierNode):
            tf=sb._normalize_tf(node.tf or default);name=node.name.lower()
            match=re.fullmatch('ema(\\d+)',name)
            count=6*int(match[1])+2 if match else 86 if name in ('rsi3','rsi14') else 212 if name.startswith('macd') else 2
            if name in ('rsi_diff_90','ema_rsi14_90'):count=515
            needs[tf]=max(needs.get(tf,2),count)
        elif isinstance(node,sb.FuncCallNode):
            explicit=[sb._normalize_tf(a.value) for a in node.args if isinstance(a,sb.StringNode) and sb._normalize_tf(a.value) in TFS]
            tf=explicit[-1] if explicit else default;name=node.name.lower()
            if re.fullmatch(r'ema\d+',name):needs[tf]=max(needs.get(tf,2),6*int(name[3:])+2)
            elif name in ('trendpullback','trendpullbackinfo'):
                args=node.args[1:] if name.endswith('info') else node.args
                def number_at(i,default):return int(args[i].value) if len(args)>i and isinstance(args[i],sb.NumberNode) else default
                needs[tf]=max(needs.get(tf,2),number_at(2,60)+number_at(3,2)+number_at(4,1)+2*number_at(5,1)+15)
            elif name in ('earlywmreversal','earlywmreversalinfo'):
                args=node.args[1:] if name.endswith('info') else node.args
                def number_at(i,default):return int(args[i].value) if len(args)>i and isinstance(args[i],sb.NumberNode) else default
                needs[tf]=max(needs.get(tf,2),number_at(2,60)+number_at(3,1)+2*number_at(4,1)+15)
            elif name=='threecandlereversal':
                recent=int(node.args[2].value) if len(node.args)>2 and isinstance(node.args[2],sb.NumberNode) else 1
                needs[tf]=max(needs.get(tf,2),max(1,min(500,recent))+2)
            elif name in ('rsi3','rsi14'):needs[tf]=max(needs.get(tf,2),86)
            elif name.startswith('macd'):needs[tf]=max(needs.get(tf,2),212)
            elif name=='rsidiff90':needs[tf]=max(needs.get(tf,2),515)
            elif name in ('ema','sma','average','highest','lowest','lookback','shift'):
                periods=[int(a.value) for a in node.args if isinstance(a,sb.NumberNode) and a.value>0]
                if periods:needs[tf]=max(needs.get(tf,2),max(periods)*(6 if name=='ema' else 1)+2)
            elif name not in ('crossabove','crossbelow','crossover','crossunder','abs','min','max'):
                needs[tf]=max(needs.get(tf,2),25)
            for a in node.args:walk(a,tf)
        elif isinstance(node,sb.IndexNode):
            walk(node.expr,default)
            for tf in sb._required_timeframes(node.expr,default_tf=default):needs[tf]=needs.get(tf,2)+int(node.bars)
        elif isinstance(node,sb.UnaryNode):walk(node.expr,default)
        elif isinstance(node,(sb.BinaryNode,sb.CompareNode)):walk(node.left,default);walk(node.right,default)
    walk(root,entry_tf)
    return needs


def context_at(symbol,prepared,grids,snapshots,at,entry_tf,sb,min_bars=25,issues=None):
    from .query_indicators import Context
    timeframes={}
    for tf,full in prepared.items():
        expected_count=int(grids[tf].end.searchsorted(at,side='right'))
        n=int(full._closed_at.searchsorted(at,side='right'))
        needed=min_bars.get(tf,2) if isinstance(min_bars,dict) else min_bars
        reason=None
        if n<needed:reason='insufficient_warmup'
        elif not expected_count or full._closed_at.iloc[n-1]!=grids[tf].end.iloc[expected_count-1]:reason='missing_latest_completed_bar'
        elif n>=needed and full._sequence.iloc[n-1]-full._sequence.iloc[n-needed]!=needed-1:reason='gap_in_warmup'
        if reason:
            if issues is not None:issues.append(dict(timeframe=tf,reason=reason,required_bars=needed,available_bars=n,at=at.isoformat()))
            return None
        series=PrefixSeries(snapshots[tf]['series'],n)
        timeframes[tf]=dict(tf=tf,series=series,index=full.index[:n])
    values=dict(symbol=symbol,benchmark='SPY',timeframes=timeframes,benchmark_history={},
                options_history=[],_price_action_asof=at,_mtf_sweep_asof=at,
                _historical_candles=prepared,_historical_grids=grids)
    base=timeframes[entry_tf]['series']
    for key in ('close','open','high','low','volume'):
        v=base[key];values[key]=float(v.iloc[-1]);values[key+'_prev']=float(v.iloc[-2])
    values['price']=values['close']
    return Context(values,base,sb._series_latest)


def maturity(entry,c,calendar):
    local=entry.tz_convert(ET);day=local.date()
    if c.day_mode=='trading':
        future=calendar.loc[calendar.index.date>day]
        if len(future)<c.holding_days:return None
        day=future.index[c.holding_days-1].date()
    else:day=day+timedelta(days=c.holding_days)
    target=pd.Timestamp.combine(day,local.time()).tz_localize(ET)
    if pd.Timestamp(day) in calendar.index:
        target=min(target,calendar.loc[str(day),'market_close'].tz_convert(ET))
    return target.tz_convert('UTC')


def score_trade(symbol,index,prices,grid,c,calendar):
    row=prices.iloc[index];at=row._closed_at;price=float(row.Close)
    target=maturity(at,c,calendar)
    exit_pos=int(grid.end.searchsorted(target,side='left')) if target is not None else len(grid)
    expected_exit=grid.end.iloc[exit_pos] if exit_pos<len(grid) else None
    out=dict(symbol=symbol,entry_time=at.tz_convert(ET).isoformat(),entry_price=price,direction=c.direction,
             target_time=target.tz_convert(ET).isoformat() if target is not None else None,
             expected_exit_time=expected_exit.tz_convert(ET).isoformat() if expected_exit is not None else None,
             exit_time=None,exit_price=None,ending_success=None,ending_state='incomplete',stayed_close=None,stayed_wick=None,
             stayed_favorable=None,first_breach_start=None,first_breach_end=None,return_pct=None,directional_return_pct=None,
             mfe_pct=None,mae_pct=None,missing_path_bars=None,status='incomplete_horizon')
    if expected_exit is None:return out
    end=int(prices._closed_at.searchsorted(expected_exit,side='left'))
    if end>=len(prices) or prices._closed_at.iloc[end]!=expected_exit:return out
    path=prices.iloc[index+1:end+1]
    if path.empty:return out
    direction=1 if c.direction=='bullish' else -1
    difference=direction*(float(prices.Close.iloc[end])-price)
    out.update(exit_time=expected_exit.tz_convert(ET).isoformat(),exit_price=float(prices.Close.iloc[end]),
               ending_success=difference>0,ending_state='win' if difference>0 else 'loss' if difference<0 else 'flat',
               return_pct=(float(prices.Close.iloc[end])/price-1)*100,
               directional_return_pct=difference/price*100)
    required=grid.iloc[int(grid.end.searchsorted(at,side='right')):exit_pos+1]
    missing=len(required)-len(path)
    out['missing_path_bars']=int(missing)
    if missing or not pd.DatetimeIndex(path._closed_at).equals(pd.DatetimeIndex(required.end)):
        out['status']='incomplete_path';return out
    close=direction*(path.Close-price)
    adverse=(path.Low-price) if direction>0 else (price-path.High)
    favorable=(path.High-price) if direction>0 else (price-path.Low)
    breach_close=close<0 if c.touches_allowed else close<=0
    breach_wick=adverse<0 if c.touches_allowed else adverse<=0
    breach=breach_close if c.path_mode=='close' else breach_wick
    out.update(status='complete',stayed_close=not bool(breach_close.any()),stayed_wick=not bool(breach_wick.any()),
               stayed_favorable=not bool(breach.any()),mfe_pct=max(0,float(favorable.max()))/price*100,
               mae_pct=min(0,float(adverse.min()))/price*100)
    if breach.any():
        first=path.loc[breach].iloc[0]
        out.update(first_breach_start=first._opened_at.tz_convert(ET).isoformat(),first_breach_end=first._closed_at.tz_convert(ET).isoformat())
    return out


def summary(trades):
    ending=[t for t in trades if t['ending_success'] is not None]
    path=[t for t in trades if t['stayed_favorable'] is not None]
    return dict(signals=len(trades),ending_known=len(ending),ending_wins=sum(t['ending_success'] for t in ending),
                ending_win_pct=100*sum(t['ending_success'] for t in ending)/len(ending) if ending else None,
                stayed_known=len(path),stayed_wins=sum(t['stayed_favorable'] for t in path),
                stayed_win_pct=100*sum(t['stayed_favorable'] for t in path)/len(path) if path else None,
                incomplete=sum(t['status']!='complete' for t in trades),flat=sum(t['ending_state']=='flat' for t in ending),
                average_directional_return_pct=float(np.mean([t['directional_return_pct'] for t in ending])) if ending else None)


def resolve(payload):
    from ..scanners import scanner_builder as sb
    c=config(payload)
    query=str(payload.get('query_text') or '').strip()
    scanner=str(payload.get('scanner_name') or '').strip()
    if not query and scanner:query=sb._scanner_query_text(scanner) or ''
    if not query or len(query)>20000:raise ValueError('Select a scanner or enter a query (up to 20,000 characters)')
    root=sb._expand_scan_nodes(sb._parse_query(query),())
    if not sb._price_only_filter(root):raise ValueError('This mode supports historical price-only queries. OI, fundamentals, earnings and other current-data predicates require point-in-time history and are not substituted.')
    text=str(payload.get('symbol') or '').strip()
    if text:symbols=list(dict.fromkeys(s.strip().upper() for s in text.split(',') if s.strip()))
    else:
        watchlist=payload.get('watchlist_id') or sb._preferred_watchlist_id()
        symbols=list(dict.fromkeys(str(s).strip().upper() for s in sb._watchlist_symbols(watchlist)))
    if not symbols:raise ValueError('Select a populated watchlist or enter symbols')
    if any(not re.fullmatch(r'[A-Z0-9.^=/\-]{1,32}',s) for s in symbols):raise ValueError('Invalid symbol in list')
    if len(symbols)>c.max_symbols:raise ValueError(f'{len(symbols)} symbols selected; raise Max symbols (up to 500) or reduce the list')
    tfs=set(sb._required_timeframes(root,default_tf=c.entry_tf))|{c.entry_tf}
    if not tfs<=set(TFS):raise ValueError('Query has an unsupported timeframe')
    return c,query,root,symbols,tuple(tf for tf in TFS if tf in tfs)


def run(payload,progress=lambda **kw:None,cancel=lambda:False,loader=load_history,resolved=None):
    from ..scanners import scanner_builder as sb
    from .query_indicators import scope
    c,query,root,symbols,tfs=resolved or resolve(payload)
    start_clock=monotonic();evaluated=0;trades=[];coverage=[];skips=0;errors=[];skip_reasons={};skip_samples=[]
    asof=pd.Timestamp(market_now()).tz_convert('UTC')
    finish=c.end+timedelta(days=c.holding_days*2+20)
    minimum_bars=warmup_requirements(root,sb,c.entry_tf)
    warm_days=35*366 if '3m' in tfs else 12*366 if any(tf in tfs for tf in ('1w','1m')) else max(1100,max(minimum_bars.values())*2)
    warm=c.start-timedelta(days=warm_days)
    calendar=schedule_for(warm.year,str(finish+timedelta(days=370)))
    calendar=calendar.loc[str(warm):str(finish+timedelta(days=370))]
    entry_calendar=calendar_for(calendar,c.session) if c.entry_tf in WIDTHS else calendar
    exit_calendar=entry_calendar.loc[str(c.start-timedelta(days=14)):str(finish)] if c.entry_tf in WIDTHS else entry_calendar
    _,exit_grid=prepare(pd.DataFrame(columns=COLS),c.entry_tf,exit_calendar,
                        (30 if c.session=='extended' else 60) if c.entry_tf in ('1h','2h','4h') else WIDTHS.get(c.entry_tf))
    entry_ends=exit_grid.end.loc[(exit_grid.end.dt.tz_convert(ET).dt.date>=c.start)&(exit_grid.end.dt.tz_convert(ET).dt.date<=c.end)&(exit_grid.end<=asof)]
    query_through=entry_ends.iloc[-1] if len(entry_ends) else pd.Timestamp(c.end,tz=ET)
    requested=maturity(query_through,c,entry_calendar)
    after=exit_grid.end.loc[exit_grid.end>=requested]
    path_through=min(asof,after.iloc[0] if len(after) else requested)
    load_end=path_through.tz_convert(ET).date()
    def check():
        if cancel():raise InterruptedError('Backtest cancelled')
        if monotonic()-start_clock>c.timeout:raise TimeoutError('Backtest time limit reached; reduce symbols/date range')
    for number,symbol in enumerate(symbols):
        check();progress(symbol=symbol,symbols_done=number,evaluated=evaluated,signals=len(trades))
        frames={};grids={};snapshots={};raws={};meta=[];symbol_skips={}
        try:
            def base_interval(which):
                return ('30m' if c.session=='extended' else '1h') if which in ('1h','2h','4h') else which if which in WIDTHS else '1d'
            def build(raw,which):
                unit=(30 if c.session=='extended' else 60) if which in ('1h','2h','4h') else WIDTHS.get(which)
                cal=calendar_for(calendar,c.session) if which in WIDTHS else calendar
                if which in WIDTHS:
                    first=frame(raw,True).index[0].tz_convert(ET).date() if raw is not None and not raw.empty else c.start
                    minutes=960 if c.session=='extended' else 390
                    warm_span=int(np.ceil(minimum_bars.get(which,2)*WIDTHS[which]/minutes*7/5))+21
                    cal=cal.loc[str(min(first,c.start-timedelta(days=warm_span))):str(finish)]
                return prepare(raw,which,cal,unit)
            for interval in dict.fromkeys(base_interval(tf) for tf in tfs):
                check()
                raw,info=loader(symbol,interval,warm,load_end,False,session=c.session)
                affected=[tf for tf in tfs if base_interval(tf)==interval]
                gaps={};fill_starts=[]
                for tf in affected:
                    f,g=build(raw,tf)
                    known=g.loc[g.end<=asof]
                    before=known.loc[known.end.dt.tz_convert(ET).dt.date<c.start].tail(minimum_bars.get(tf,2))
                    through=path_through if tf==c.entry_tf else query_through
                    during=known.loc[(known.end.dt.tz_convert(ET).dt.date>=c.start)&(known.end<=through)]
                    required=pd.concat([before,during])
                    if len(required):fill_starts.append(required.open.min().tz_convert(ET).date())
                    gaps[tf]=len(required.index.difference(f.index))+max(0,minimum_bars.get(tf,2)-len(before))
                if c.fetch_missing and any(gaps.values()):
                    check();raw,info=loader(symbol,interval,min(fill_starts) if fill_starts else warm,load_end,True,session=c.session)
                    info={**info,'fetch_attempted':True}
                raws[interval]=(raw,info)
                for tf in affected:
                    frames[tf],grids[tf]=build(raw,tf)
                    meta.append(dict(timeframe=tf,session=c.session if tf in WIDTHS else 'regular',missing_before_fill=gaps[tf],required_warmup=minimum_bars.get(tf,2),**info))
            for tf in tfs:
                check()
                if not frames[tf].empty:
                    frames[tf]=frames[tf].loc[frames[tf]._closed_at<=asof]
                    discontinuity=frames[tf].Open/frames[tf].Close.shift(1)
                    if ((discontinuity>1.45)|(discontinuity<.69)).any():
                        raise ValueError('Large price discontinuity; verify split-adjusted history before replay')
                if frames[tf].empty:raise ValueError('No complete '+tf+' history')
                with scope():snapshots[tf]=sb._prepare_snapshot(frames[tf][COLS],None,tf)
            bars=frames[c.entry_tf]
            candidates=np.flatnonzero(((bars._closed_at.dt.tz_convert(ET).dt.date>=c.start)&
                                       (bars._closed_at.dt.tz_convert(ET).dt.date<=c.end)&(bars._closed_at<=asof)).to_numpy())
            expected=grids[c.entry_tf]
            expected=expected.loc[(expected.end.dt.tz_convert(ET).dt.date>=c.start)&(expected.end.dt.tz_convert(ET).dt.date<=c.end)&(expected.end<=asof)]
            coverage.append(dict(symbol=symbol,available_entry_bars=len(candidates),expected_entry_bars=len(expected),
                                 missing_entry_bars=len(expected)-len(candidates),sources=meta,skipped_by_reason=symbol_skips))
            occupied=None
            for i in candidates:
                check();at=bars._closed_at.iloc[i]
                if occupied is not None and at<=occupied:continue
                evaluated+=1
                if evaluated>c.max_evaluations:raise TimeoutError('Evaluation limit reached; reduce symbols/date range or raise limit')
                issues=[]
                ctx=context_at(symbol,frames,grids,snapshots,at,c.entry_tf,sb,minimum_bars,issues)
                if ctx is None:
                    skips+=1
                    for issue in issues:
                        key=issue['timeframe']+': '+issue['reason']
                        skip_reasons[key]=skip_reasons.get(key,0)+1;symbol_skips[key]=symbol_skips.get(key,0)+1
                        if len(skip_samples)<50:skip_samples.append(dict(symbol=symbol,**issue))
                    continue
                with scope():match=bool(sb._eval(root,ctx,shift=0,tf_default=c.entry_tf))
                if match:
                    trade=score_trade(symbol,int(i),bars,grids[c.entry_tf],c,calendar_for(calendar,c.session) if c.entry_tf in WIDTHS else calendar)
                    trade['session']=c.session;trade['entry_candle_start']=bars._opened_at.iloc[i].tz_convert(ET).isoformat()
                    source=snapshots[c.entry_tf]['series']
                    trade['ema13']=float(ctx['ema13']) if dict.__contains__(source,'ema13') else None
                    trade['ema50']=float(ctx['ema50']) if dict.__contains__(source,'ema50') else None
                    trades.append(trade)
                    if len(trades)>20000:raise TimeoutError('Trade limit reached (20,000); narrow the test')
                    if not c.overlap:
                        occupied=pd.Timestamp(trade['expected_exit_time']) if trade['expected_exit_time'] else pd.Timestamp.max.tz_localize('UTC')
                if evaluated%25==0:progress(evaluated=evaluated,signals=len(trades))
        except (InterruptedError,TimeoutError):raise
        except Exception as exc:
            if len(errors)<50:errors.append(dict(symbol=symbol,error=str(exc)[:250]))
            if not any(r['symbol']==symbol for r in coverage):coverage.append(dict(symbol=symbol,available_entry_bars=0,error=str(exc)[:250],sources=meta))
    progress(symbols_done=len(symbols),evaluated=evaluated,signals=len(trades))
    trades.sort(key=lambda t:(t['entry_time'],t['symbol']))
    return dict(ok=True,mode='directional_candle_close',config=dict(start_date=str(c.start),end_date=str(c.end),
                entry_timeframe=c.entry_tf,session=c.session,direction=c.direction,holding_days=c.holding_days,day_mode=c.day_mode,
                path_mode=c.path_mode,touches_allowed=c.touches_allowed,allow_overlap=c.overlap,fetch_missing=c.fetch_missing,warmup_bars=minimum_bars,query_text=query,symbols=symbols),
                summary=summary(trades),trades=trades,coverage=coverage,errors=errors,evaluated=evaluated,
                complete_universe=not errors and skips==0 and all(not row.get('missing_entry_bars',0) for row in coverage),
                skipped_contexts=skips,skipped_by_reason=skip_reasons,skipped_samples=skip_samples,elapsed_seconds=round(monotonic()-start_clock,2),
                notes=['US-equity '+c.session+' intraday sessions; timestamps Eastern. Daily/higher candles use official regular sessions.',
                       'Entry at the completed signal candle close; its earlier high/low is excluded.',
                       'Maturity preserves Eastern clock time; early-close target days clamp to session close. Exit is the first expected candle close at/after maturity.',
                       'Missing future bars are incomplete, not winners. Ending and path percentages use their own known-result denominators.',
                       'Wick breach time is a candle interval, not a known intrabar tick time. Price outcomes are not option P&L.',
                       'Current watchlist membership is used; this is not a survivorship-free historical universe. Unadjusted price history may contain splits.'])


_jobs=OrderedDict();_job_lock=threading.Lock();_executor=None


def start_job(payload):
    global _executor
    resolved=resolve(payload)
    with _job_lock:
        if any(j['status'] in ('queued','running','cancelling') for j in _jobs.values()):raise RuntimeError('A directional backtest is already running; finish or cancel it first')
        while len(_jobs)>=3:_jobs.popitem(last=False)
        key=uuid.uuid4().hex
        job=dict(id=key,status='queued',symbols_total=len(resolved[3]),symbols_done=0,evaluated=0,signals=0,
                 result=None,error=None,cancel=threading.Event())
        _jobs[key]=job
        if _executor is None:_executor=ThreadPoolExecutor(max_workers=1,thread_name_prefix='directional-backtest')
        def worker():
            with _job_lock:job['status']='running'
            def progress(**data):
                with _job_lock:job.update(data)
            try:
                result=run(payload,progress,job['cancel'].is_set,resolved=resolved)
                with _job_lock:job.update(status='completed',result=result)
            except Exception as exc:
                with _job_lock:job.update(status='cancelled' if isinstance(exc,InterruptedError) else 'failed',error=str(exc)[:300])
        _executor.submit(worker)
        return key


def job_status(key,cancel=False):
    with _job_lock:
        job=_jobs.get(key)
        if job is None:return None
        if cancel and job['status'] in ('queued','running','cancelling'):
            job['cancel'].set();job['status']='cancelling'
        return {k:v for k,v in job.items() if k!='cancel'}
