"""Read only the requested closed OHLC(V) and optional qualified gamma input."""
from datetime import timedelta
import pandas as pd
from .. import mrt_monitor_data as candles
from . import engine


def item(symbol,c):
    if symbol.startswith('/') and symbol.lstrip('/') not in candles.ROOTS:raise ValueError('Unsupported futures root/calendar')
    return dict(symbol=symbol,calendar=candles.ROOTS.get(symbol.lstrip('/'),'NYSE'),session=c['session'],refresh=60)


def expected(symbol,c,now,tf=None):
    tf=tf or c['timeframe'];i=item(symbol,c);cal=candles.schedule(i,now,tf=tf)
    return candles.expected_close(cal,tf,candles.MINUTES[candles.base_interval(tf)],pd.Timestamp(now)-pd.Timedelta(seconds=5))


def load(symbol,c,now,tf=None,volume=False,cache_only=False):
    tf=tf or c['timeframe'];i=item(symbol,c)
    swing=11 in c['setups'] and tf==c['timeframe']
    options=dict(history_bars=500,history_days=c['level_lookback_days']+14,output_bars=16000) if swing else dict(history_bars=140)
    bars=candles.load(i,tf,now,warmup=False,include_volume=volume,cache_only=cache_only,**options)
    days=max(180,(pd.Timestamp(now)-bars.index[0]).days+10)
    cal=candles.schedule(i,now,days=days,tf=tf);cut=pd.Timestamp(now)-pd.Timedelta(seconds=5)
    if tf=='1d':grid=list(cal.market_close[cal.market_close<=cut])
    elif tf=='1w':
        closed=cal.groupby(cal.index.to_period('W-FRI')).market_close.max();grid=list(closed[closed<=cut])
    else:grid=[right for _,right,_ in candles.buckets(cal,candles.MINUTES[tf],candles.MINUTES[candles.base_interval(tf)]) if right<=cut]
    count=max(min(500,len(bars)),sum(t>=cut-pd.Timedelta(days=c['level_lookback_days']+2) for t in grid)) if swing else 100
    needed=pd.DatetimeIndex(grid[-count:])
    base=pd.DatetimeIndex(grid[-100:])
    if len(base)<60 or not base.isin(bars.index).all():raise ValueError('Missing completed candles in the latest 100-bar context')
    if swing and not needed.isin(bars.index).all():
        result=bars.loc[base].copy();result.attrs['strong_history_status']='StrongCandle unavailable: incomplete swing-day history; reduce X or refresh history'
        return result
    return bars.loc[needed]


def gamma(symbol,spot,c,now):
    if c['gex_mode']=='off':return engine.gamma_read(None,now,c)
    if symbol.startswith('/'):return engine.gamma_read(None,now,c)
    from ...scanners import spy_strategies as source
    today=str(pd.Timestamp(now).tz_convert('America/New_York').date())
    candidates=[v for key,v in list(source._GEX_INPUT_CACHE.items()) if key[0]==symbol and key[1]>=today and source.equity_days_remaining(key[1],now)>0]
    raw=min(candidates,key=lambda x:x['signature']['expiry']) if candidates else None
    if c['refresh_gex']:
        expiries=sorted(e for e in source._future_exps(symbol) if e>=today and source.equity_days_remaining(e,now)>0)
        expiry=expiries[0] if expiries else (raw or {}).get('signature',{}).get('expiry')
        if expiry:raw=source._canonical_gex_input(symbol,expiry,spot)
    if not raw:return engine.gamma_read(None,now,c)
    sig=raw.get('signature') or {};expiry=sig.get('expiry')
    if not expiry:return engine.gamma_read(None,now,c)
    if sig.get('gex_quality')!='OK' or raw.get('fetched_epoch',0)<pd.Timestamp(now).timestamp()-120:
        return dict(engine.gamma_read(None,now,c),note='GEX cached inputs stale or unverified; refresh/qualified OI required')
    model=source._compute_gex(raw.get('rows') or [],float(raw.get('spot') or spot),source.equity_days_remaining(expiry),raw.get('iv_atm'))
    quality='OK' if sig.get('gex_quality')=='OK' and model.get('model_quality')=='OK' else 'UNQUALIFIED'
    rows=raw.get('rows') or [];walls={}
    for side in ('call','put'):
        choices=[r for r in rows if str(r.get('type','')).lower().startswith(side[0]) and r.get('oi') is not None]
        if choices:walls[side+'_wall']=float(max(choices,key=lambda r:float(r.get('oi') or 0))['strike'])
    return engine.gamma_read(dict(asof=raw.get('fetched_at'),expiry=expiry,quality=quality,net=model.get('total_gex'),gross=model.get('gross_gex'),flip=model.get('gamma_flip'),**walls),now,c)


def external(symbol,c,now,frames):
    """Prior-day and optional 5m/60m EMA20 magnets, with no future daily bar."""
    out={}
    daily=frames('1d');date=frames(c['timeframe']).index[-1].tz_convert('America/New_York').date()
    prior=daily.loc[daily.index.tz_convert('America/New_York').date<date]
    if len(prior):out.update(prior_high=float(prior.High.iloc[-1]),prior_low=float(prior.Low.iloc[-1]))
    # Reuse selected/HTF reads. Additional magnet frames are explicit opt-ins
    # through the HTF selector; daily scans never fetch unrelated intraday data.
    for tf,key in [('5m','ema5'),('1h','ema60')]:
        if c['ema_magnets'] or tf in (c['timeframe'],c['htf']):
            f=frames(tf);out[key]=float(f.Close.ewm(span=20,adjust=False).mean().iloc[-1])
    return out

