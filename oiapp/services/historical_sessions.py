"""Session-separated historical candles. Writes happen only on explicit fetches."""
from datetime import timedelta
from pathlib import Path
import json
import sqlite3
import pandas as pd
from .market_clock import market_now

ET = 'America/New_York'


def session_name(value='regular'):
    value = str(value).strip().lower()
    if value not in ('regular', 'extended'):
        raise ValueError('Session must be regular or extended')
    return value


def calendar_for(calendar, session='regular'):
    """US equity ETH: continuous 04:00–20:00 ET; half days end at 17:00.

    Daily/weekly bars retain the official regular-session calendar. ETH is
    for intraday bars, with a new grid at 04:00 each exchange trading day.
    """
    if session_name(session) == 'regular': return calendar
    out = calendar.copy()
    days = pd.DatetimeIndex(out.index).tz_localize(ET)
    early = out.market_close.dt.tz_convert(ET).dt.hour < 16
    out['market_open'] = (days + pd.Timedelta(hours=4)).tz_convert('UTC')
    out['market_close'] = pd.DatetimeIndex([
        d + pd.Timedelta(hours=17 if short else 20) for d,short in zip(days,early)
    ]).tz_convert('UTC')
    return out


def read(db, symbol, interval, start, end, session):
    from .directional_backtest import COLS
    if not Path(db).is_file(): return pd.DataFrame(columns=COLS)
    with sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro',uri=True,timeout=3) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='historical_session_bars'").fetchone():
            return pd.DataFrame(columns=COLS)
        lo=pd.Timestamp(start).tz_localize(ET).tz_convert('UTC').isoformat()
        hi=pd.Timestamp(end+timedelta(days=1)).tz_localize(ET).tz_convert('UTC').isoformat()
        rows=con.execute('SELECT ts,open,high,low,close,volume FROM historical_session_bars WHERE symbol=? AND session=? AND interval=? AND ts>=? AND ts<? ORDER BY ts',
                         (symbol,session_name(session),interval,lo,hi)).fetchall()
    return pd.DataFrame([r[1:] for r in rows],index=pd.to_datetime([r[0] for r in rows],utc=True),columns=COLS)


def store(db,symbol,interval,data,session):
    """Upsert one explicit session namespace; never delete/relabel legacy data."""
    from .directional_backtest import frame
    f=frame(data,True);session=session_name(session)
    if f.empty:return 0
    with sqlite3.connect(db,timeout=30) as con:
        con.execute('''CREATE TABLE IF NOT EXISTS historical_session_bars (
            symbol TEXT NOT NULL, session TEXT NOT NULL, interval TEXT NOT NULL, ts TEXT NOT NULL,
            open REAL,high REAL,low REAL,close REAL,volume REAL,
            PRIMARY KEY(symbol,session,interval,ts))''')
        con.executemany('INSERT OR REPLACE INTO historical_session_bars VALUES (?,?,?,?,?,?,?,?,?)',
            [(symbol,session,interval,t.isoformat(),*map(float,r)) for t,r in zip(f.index,f.itertuples(index=False,name=None))])
    return len(f)


def download(symbol,interval,start,end,session):
    """Use the configured Tastytrade-first adapter and its price-only fallback."""
    from .yf_session import yf
    from .directional_backtest import frame
    if yf is None:raise ValueError('Historical price provider unavailable')
    now=market_now().date();upper=min(end+timedelta(days=1),now+timedelta(days=1))
    if start>=upper:raise ValueError('No historical dates available yet')
    data=yf.download([symbol],start=str(start),end=str(upper),interval=interval,group_by='ticker',
                     auto_adjust=False,prepost=session_name(session)=='extended',threads=False,
                     progress=False,ignore_tz=False,timeout=15)
    if isinstance(data.columns,pd.MultiIndex):data=data[symbol]
    source=data.attrs.get('source') or data.attrs.get('providers',{}).get(symbol,'configured historical provider')
    f=frame(data,True)
    # Never cache a currently forming source candle as completed history.
    minutes={'2m':2,'5m':5,'15m':15,'30m':30,'1h':60}[interval]
    if not f.empty:
        from .mrt_bars import schedule_for
        cal=calendar_for(schedule_for(start.year,str(upper)),session)
        days=pd.DatetimeIndex(f.index.tz_convert(ET).date)
        opens=pd.DatetimeIndex(days.map(cal.market_open));closes=pd.DatetimeIndex(days.map(cal.market_close))
        step=pd.Timedelta(minutes=minutes);ends=f.index+step
        ends=ends.where(ends<=closes,closes)
        valid=opens.notna() & (f.index>=opens) & (f.index<closes) & ((f.index-opens)%step==pd.Timedelta(0))
        f=f.loc[valid & (ends<=pd.Timestamp(market_now())) &
                (f.index>=pd.Timestamp(start,tz=ET)) & (f.index<pd.Timestamp(upper,tz=ET))]
    if f.empty:raise ValueError('Provider returned no completed '+session+' '+interval+' candles; historical retention/access may be limited')
    return f,dict(provider=source,first_bar=f.index[0].isoformat(),last_bar=f.index[-1].isoformat(),provider_rows=len(f))


def prepare_indicators(db,symbol,session,start,end):
    """Prepare isolated latest 1h/2h/4h indicators; replay still computes as-of."""
    from .directional_backtest import prepare
    from .mrt_bars import schedule_for
    from ..scanners import scanner_builder as sb
    from .query_indicators import scope
    interval='30m' if session=='extended' else '1h'
    raw=read(db,symbol,interval,start,end,session)
    cal=calendar_for(schedule_for(start.year,str(end)),session)
    values={}
    for tf in ('1h','2h','4h'):
        bars,_=prepare(raw,tf,cal,30 if session=='extended' else 60)
        if not bars.empty:bars=bars.loc[bars._closed_at<=pd.Timestamp(market_now())]
        if bars.empty:continue
        with scope():snap=sb._prepare_snapshot(bars[['Open','High','Low','Close','Volume']],None,tf)
        fields={}
        for key in ('ema13','ema50','rsi14','rsi_diff_90'):
            series=snap['series'][key];v=series.iloc[-1]
            fields[key]=None if pd.isna(v) else float(v)
        fields.update(close=float(bars.Close.iloc[-1]),bars=len(bars),bar_close=bars._closed_at.iloc[-1].isoformat())
        values[tf]=fields
    with sqlite3.connect(db,timeout=30) as con:
        con.execute('''CREATE TABLE IF NOT EXISTS historical_session_indicators (
            symbol TEXT NOT NULL,session TEXT NOT NULL,timeframe TEXT NOT NULL,values_json TEXT NOT NULL,
            PRIMARY KEY(symbol,session,timeframe))''')
        con.executemany('INSERT OR REPLACE INTO historical_session_indicators VALUES (?,?,?,?)',
                        [(symbol,session,tf,json.dumps(v,allow_nan=False)) for tf,v in values.items()])
    return values


def fetch_intraday(symbol,days,session,db):
    session=session_name(session)
    if not 1<=int(days)<=729:raise ValueError('Intraday days must be 1–729')
    end=market_now().date();start=end-timedelta(days=int(days))
    interval='30m' if session=='extended' else '1h'
    if session=='regular':
        # Preserve the established RTH cache for all existing scanner readers.
        from ..scanners import scanner_builder as sb
        from .directional_backtest import read_sql
        if not sb._is_intraday_data_fresh(symbol,days=days) and not sb._backfill_intraday_history_to_cache(symbol,days=days):
            raise ValueError('Regular-hours intraday provider fetch failed')
        data=read_sql(db,'intraday_price_cache',symbol,start,end)
        if data.empty:raise ValueError('No regular-hours history returned')
        info=dict(provider='regular intraday cache',first_bar=str(data.index[0]),last_bar=str(data.index[-1]),provider_rows=len(data))
    else:data,info=download(symbol,interval,start,end,session)
    rows=store(db,symbol,interval,data,session)
    indicators=prepare_indicators(db,symbol,session,start,end)
    if not indicators:raise ValueError('No complete session-aligned 1h/2h/4h candles; check provider alignment and coverage')
    limited=pd.Timestamp(info['first_bar']).date()>start+timedelta(days=7)
    return dict(session=session,rows=rows,indicators=indicators,coverage_limited=limited,**info)
