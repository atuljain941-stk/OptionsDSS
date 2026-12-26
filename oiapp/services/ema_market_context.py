"""Stored daily SPY/sector regimes shared by EMA alerts and the morning note."""
from contextlib import closing
from datetime import datetime
import json
import sqlite3
from time import monotonic
import pandas as pd
from ..config import DB_PATH
from . import ema_context_engine as engine,mrt_monitor_data as data
from .market_clock import market_now

SECTORS={'XLK':'Technology','XLV':'Healthcare','XLF':'Financials','XLE':'Energy','XLY':'Consumer Discretionary',
         'XLP':'Consumer Staples','XLI':'Industrials','XLB':'Materials','XLU':'Utilities','XLRE':'Real Estate','XLC':'Communication Services'}
ALIASES={name.upper():etf for etf,name in SECTORS.items()}
ALIASES.update({'FINANCIAL SERVICES':'XLF','CONSUMER CYCLICAL':'XLY','CONSUMER DEFENSIVE':'XLP','BASIC MATERIALS':'XLB','HEALTH CARE':'XLV'})


def conn():
    c=sqlite3.connect(DB_PATH,timeout=5);c.row_factory=sqlite3.Row;return c


def install():
    with closing(conn()) as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS ema_market_regimes (
            symbol TEXT NOT NULL,timeframe TEXT NOT NULL,bar_close TEXT NOT NULL,body TEXT NOT NULL,
            PRIMARY KEY(symbol,timeframe,bar_close));
        CREATE TABLE IF NOT EXISTS ema_sector_briefs(day TEXT PRIMARY KEY,body TEXT NOT NULL);''');c.commit()


def sector(symbol):
    if symbol in SECTORS:return dict(name=SECTORS[symbol],etf=symbol,applicable=True)
    if symbol in ('SPY','QQQ','IWM') or symbol.startswith('/'):return dict(name='Broad-market / futures',etf=None,applicable=False)
    try:
        with closing(conn()) as c:r=c.execute('SELECT sector FROM sector_cache WHERE symbol=?',(symbol,)).fetchone()
        name=str(r[0]).strip() if r and r[0] else ''
    except sqlite3.OperationalError:name=''
    etf=name.upper() if name.upper() in SECTORS else ALIASES.get(name.upper())
    return dict(name=SECTORS.get(etf,name or 'Unavailable'),etf=etf,applicable=True)


def unavailable(symbol,reason):return dict(symbol=symbol,state='Unavailable',timeframe='1d',bar_close=None,reason=reason)


def snapshot(symbol,asof,load_frame=None,refresh=False):
    """Use the exact latest CLOSED daily bar at the signal time, never a future bar."""
    install();asof=pd.Timestamp(asof)
    try:
        item=dict(symbol=symbol,calendar='NYSE',session='regular',refresh=60)
        cal=data.schedule(item,asof,days=45,tf='1d');expected=data.expected_close(cal,'1d',1440,asof)
        if expected is None:return unavailable(symbol,'No completed exchange candle')
        key=expected.tz_convert('UTC').isoformat()
        with closing(conn()) as c:r=c.execute('SELECT body FROM ema_market_regimes WHERE symbol=? AND timeframe=? AND bar_close=?',(symbol,'1d',key)).fetchone()
        if r:return json.loads(r[0])
        if not refresh or load_frame is None:return unavailable(symbol,'Daily snapshot not yet stored')
        f=engine.clean(load_frame(symbol),asof)
        if f.index[-1]!=expected:return unavailable(symbol,'Latest completed daily candle missing')
        wanted=pd.DatetimeIndex(cal.market_close.loc[cal.market_close<=asof].tail(21))
        if len(wanted)<21 or not wanted.as_unit('ns').equals(f.index[-21:].as_unit('ns')):return unavailable(symbol,'Missing recent daily observations')
        if len(f)<302:return unavailable(symbol,'Insufficient daily EMA warm-up')
        x=engine.features(f);b=x.iloc[-1];slope=float(b.ema50-x.ema50.iloc[-4])
        state='Bullish' if b.Close>b.ema13>b.ema50 and slope>0 else 'Bearish' if b.Close<b.ema13<b.ema50 and slope<0 else 'Mixed'
        result=dict(symbol=symbol,timeframe='1d',state=state,bar_close=key,close=float(b.Close),ema13=float(b.ema13),ema50=float(b.ema50),
                    extension=float(b.extension) if pd.notna(b.extension) else None,
                    return5=float((b.Close/x.Close.iloc[-6]-1)*100),return20=float((b.Close/x.Close.iloc[-21]-1)*100),
                    prior_return5=float((x.Close.iloc[-6]/x.Close.iloc[-11]-1)*100),
                    rsi14=float(b.rsi14),momentum_improving=bool(b.rsi14>x.rsi14.iloc[-6] and b['hist']>x['hist'].iloc[-6]),
                    stored_at=pd.Timestamp(market_now()).isoformat())
        with closing(conn()) as c:
            with c:c.execute('INSERT OR REPLACE INTO ema_market_regimes VALUES (?,?,?,?)',(symbol,'1d',key,json.dumps(result,allow_nan=False)))
        return result
    except Exception as exc:return unavailable(symbol,str(exc)[:180])


def enrich(symbol,row,load_frame,refresh=True):
    at=pd.Timestamp(row['bar_close']);market=snapshot('SPY',at,load_frame,refresh);sec=sector(symbol)
    sec['regime']=snapshot(sec['etf'],at,load_frame,refresh) if sec['etf'] else unavailable('', 'No stored sector mapping') if sec['applicable'] else dict(state='Not applicable',bar_close=None)
    wanted='Bullish' if row['side']=='bull' else 'Bearish'
    states=[market['state']]+([sec['regime']['state']] if sec['applicable'] else [])
    alignment=('Aligned with SPY and sector' if sec['applicable'] else 'Aligned with SPY') if all(s==wanted for s in states) else 'Context incomplete' if 'Unavailable' in states else 'Mixed or opposing market context'
    if row['side'] not in ('bull','bear'):alignment='Context only; no directional signal'
    row.update(market_regime=market,sector=sec,market_alignment=alignment)
    return row


def line(row):
    m=row.get('market_regime') or {};s=row.get('sector') or {};r=s.get('regime') or {}
    def date(v):return pd.Timestamp(v).strftime('%b %d') if v else 'unavailable'
    sector_text=f"Sector {s.get('etf') or s.get('name','Unavailable')}: {r.get('state','Unavailable')} ({date(r.get('bar_close'))})" if s.get('applicable',True) else 'Sector: not applicable (broad-market / futures)'
    return f"SPY 1D: {m.get('state','Unavailable')} ({date(m.get('bar_close'))}) | {sector_text} | {row.get('market_alignment','Context incomplete')}"


def watch_universe():
    """Use saved EMA monitor universes; never silently launch a market-wide scan."""
    from .ema_context import config,symbols_for
    try:
        with closing(conn()) as c:rows=[dict(r) for r in c.execute("SELECT watchlist_id,query_text FROM signal_notifier_sources WHERE kind='ema_context' ORDER BY id")]
    except sqlite3.OperationalError:rows=[]
    result=[]
    for src in rows:
        try:result.extend(symbols_for(src,config(json.loads(src['query_text']))))
        except (TypeError,ValueError):continue
    return list(dict.fromkeys(result)) or ['SPY','QQQ','IWM']


def build_brief(day,refresh=False,loader=None,clock=None):
    """One persisted morning supplement, using only data before today's open."""
    install();cutoff=pd.Timestamp(str(day)+' 09:29:59',tz='America/New_York');now=pd.Timestamp((clock or market_now)())
    with closing(conn()) as c:r=c.execute('SELECT body FROM ema_sector_briefs WHERE day=?',(str(day),)).fetchone()
    if r:
        saved=json.loads(r[0])
        if not refresh or not saved.get('partial'):return saved
    if not refresh:return dict(day=str(day),partial=True,market=unavailable('SPY','Morning sector snapshots not yet prepared'),sectors=[],watch=[],notes=['Stored sector context unavailable; next scheduled pre-market update will fetch it.'])
    frames={};started=monotonic();notes=[]
    def load(symbol):
        if symbol not in frames:
            if monotonic()-started>45:raise TimeoutError('Morning context fetch budget reached')
            item=dict(symbol=symbol,calendar='NYSE',session='regular',refresh=60)
            try:frames[symbol]=(loader or data.load)(item,'1d',now)
            except Exception as exc:frames[symbol]=exc
        if isinstance(frames[symbol],Exception):raise frames[symbol]
        return frames[symbol]
    market=snapshot('SPY',cutoff,load,True);sectors=[]
    for etf,name in SECTORS.items():
        s=snapshot(etf,cutoff,load,True);s['name']=name
        if s['state']!='Unavailable' and market['state']!='Unavailable':
            s['relative5']=s['return5']-market['return5']
            previous=s['prior_return5']-market['prior_return5']
            s['rotation']='Improving' if s['relative5']>previous else 'Weakening' if s['relative5']<previous else 'Unchanged'
        sectors.append(s)
    names=watch_universe();watch=[];errors=[]
    if len(names)>60:notes.append(f'{len(names)} configured symbols; morning watch candidates capped at 60. Use smaller monitor universes for full coverage.')
    for symbol in names[:60]:
        try:
            bars=load(symbol);row=engine.analyze(bars,{'timeframe':'1d'},cutoff)
            enrich(symbol,row,load,True)
            if row['match'] or row['context']=='reversal':
                row['symbol']=symbol;watch.append(row)
        except Exception as exc:errors.append(dict(symbol=symbol,error=str(exc)[:120]))
    # Descriptive watch candidates, not options orders or opening confirmations.
    watch.sort(key=lambda x:(not x['match'],x.get('market_alignment')!='Aligned with SPY and sector',abs(x['setup']['extension'])))
    result=dict(day=str(day),asof='Previous completed daily close; no opening-bar inference',market=market,sectors=sectors,watch=watch[:6],
                errors=errors,notes=notes,partial=market['state']=='Unavailable' or any(s['state']=='Unavailable' for s in sectors) or bool(errors) or len(names)>60)
    with closing(conn()) as c:
        with c:c.execute('INSERT OR REPLACE INTO ema_sector_briefs VALUES (?,?)',(str(day),json.dumps(result,allow_nan=False)))
    return result


def brief_lines(brief):
    if not brief:return []
    m=brief.get('market') or {};sectors=[s for s in brief.get('sectors',[]) if 'relative5' in s]
    improving=sorted([s for s in sectors if s.get('rotation')=='Improving'],key=lambda s:-s['relative5'])[:3]
    weakening=sorted([s for s in sectors if s.get('rotation')=='Weakening'],key=lambda s:s['relative5'])[:3]
    def fmt(rows):return ', '.join(f"{s['symbol']} {s['relative5']:+.1f}pp vs SPY" for s in rows) or 'none verified'
    asof=pd.Timestamp(m['bar_close']).strftime('%Y-%m-%d') if m.get('bar_close') else 'unavailable'
    lines=[f"\nSector / market context · daily close {asof}",f"SPY: {m.get('state','Unavailable')} | Improving: {fmt(improving)}",'Weakening: '+fmt(weakening)]
    watch=brief.get('watch',[])
    lines.append('Watch: '+('; '.join(f"{r['symbol']} {'bullish' if r['side']=='bull' else 'bearish'} {r['setup']['subtype']}" for r in watch) or 'no qualifying daily setups in the configured EMA watchlists'))
    lines.append('Prior-close watch ideas; opening price confirmation still required.')
    if brief.get('partial'):lines.append('Sector/watch coverage partial; unavailable data is not treated as neutral.')
    return lines
