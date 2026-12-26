"""Configurable mother/inside context and completed-bar breaks; no provider IO."""
import hashlib
import math
import numpy as np
import pandas as pd
from .market_clock import market_now
from .mrt_bars import schedule_for
from .price_action_patterns import integer

ET = 'America/New_York'
MINUTES = {'2m':2, '5m':5, '15m':15, '1h':60, '2h':120, '4h':240}
PERIODS = {'1d':'D', '1w':'W-SUN', '1m':'M', '3m':'Q-DEC'}
TIMEFRAMES = tuple(MINUTES)+tuple(PERIODS)
ALIASES = {'2min':'2m','2minute':'2m','2minutes':'2m','5min':'5m','15min':'15m','60m':'1h','1hour':'1h','daily':'1d','weekly':'1w','1wk':'1w','monthly':'1m','1mo':'1m','quarterly':'3m'}
FIELDS = {
    'active': ('boolean', 'A strong mother with at least minInside completed inside candles.'),
    'mother_high': ('price', 'High of the original strong mother candle.'),
    'mother_low': ('price', 'Low of the original strong mother candle.'),
    'inside_high': ('price', 'High of the MOST RECENT completed inside setup candle; bullish trigger.'),
    'inside_low': ('price', 'Low of the MOST RECENT completed inside setup candle; bearish trigger.'),
    'inside_count': ('integer', 'Consecutive completed setup candles strictly contained by the mother.'),
    'mother_time': ('text', 'Mother setup candle label.'),
    'inside_time': ('text', 'Latest inside setup candle label.'),
    'mother_range': ('price', 'Mother high minus low.'),
    'mother_avg_range': ('price', 'Mean high-low range of avgBars candles BEFORE the mother.'),
    'mother_range_multiple': ('number', 'Mother range divided by its preceding average range.'),
    'setup_tf': ('text', 'Configured mother/inside timeframe.'),
    'trigger_tf': ('text', 'Configured breakout-confirmation timeframe.'),
    'bull_break': ('boolean', 'Latest completed trigger close crosses above the latest inside high.'),
    'bear_break': ('boolean', 'Latest completed trigger close crosses below the latest inside low.'),
    'signal_close': ('price', 'Latest completed trigger close.'),
    'signal_time': ('text', 'Timezone-qualified trigger completion time.'),
    'event_id': ('text', 'Stable symbol/timeframes/settings/setup/direction/trigger identifier.'),
    'data_status': ('text', 'Completion, history or session diagnostic.'),
}


def timeframe(value):
    value = str(value).strip().lower()
    value = ALIASES.get(value, value)
    if value not in TIMEFRAMES:
        raise ValueError('MotherRange timeframe must be one of '+', '.join(TIMEFRAMES))
    return value


def settings(values=()):
    """Explicit TFs first; retain legacy (maxWeeks, minInside) calls."""
    if values and not isinstance(values[0], str):
        if len(values)>2:
            raise ValueError('Legacy MotherRange accepts only maxWeeks, minInside; put timeframes first for new settings')
        args=['1w','1h',52,1,1.5,60]
        args[2:2+len(values)]=values
    else:
        if len(values)>6:
            raise ValueError('MotherRange accepts field[, setupTF, triggerTF, maxBars, minInside, strength, avgBars]')
        args=['1w','1h',52,1,1.5,60]
        args[:len(values)]=values
    setup, trigger = map(timeframe, args[:2])
    if TIMEFRAMES.index(trigger)>=TIMEFRAMES.index(setup):
        raise ValueError('MotherRange triggerTF must be lower than setupTF')
    max_bars=integer(args[2], 'maxBars', 1, 520)
    minimum=integer(args[3], 'minInside', 1, max_bars)
    try: strength=float(args[4])
    except (ValueError,TypeError): raise ValueError('MotherRange strength must be positive') from None
    if not math.isfinite(strength) or strength<=0:
        raise ValueError('MotherRange strength must be positive')
    average=integer(args[5], 'avgBars', 1, 520)
    return setup,trigger,max_bars,minimum,strength,average


def retained_range(frame, max_bars=52, min_inside=1, strength=1.5, avg_bars=60):
    """Only strong candles can start a mother; preserve an active outer mother."""
    out=dict(active=False,mother_high=None,mother_low=None,inside_high=None,
             inside_low=None,inside_count=0,mother_time=None,inside_time=None,
             mother_range=None,mother_avg_range=None,mother_range_multiple=None)
    if frame is None or len(frame)<avg_bars+2:
        return out
    ranges=frame.High-frame.Low
    baseline=ranges.shift(1).rolling(avg_bars,min_periods=avg_bars).mean()
    mother=None
    count=0
    for i in range(avg_bars,len(frame)):
        bar=frame.iloc[i]
        if mother is not None and bar.High<frame.High.iloc[mother] and bar.Low>frame.Low.iloc[mother]:
            count+=1
            continue
        mother,count=None,0
        avg=baseline.iloc[i]
        if pd.notna(avg) and avg>0 and ranges.iloc[i]>=strength*avg:
            mother=i
    if mother is None or not count or len(frame)-1-mother>max_bars:
        return out
    parent,inside=frame.iloc[mother],frame.iloc[-1]
    avg=float(baseline.iloc[mother]);size=float(ranges.iloc[mother])
    out.update(active=count>=min_inside,mother_high=float(parent.High),mother_low=float(parent.Low),
               inside_high=float(inside.High),inside_low=float(inside.Low),inside_count=count,
               mother_time=str(frame.index[mother]),inside_time=str(frame.index[-1]),
               mother_range=size,mother_avg_range=avg,mother_range_multiple=size/avg)
    return out


def session_schedule(ctx, tf, start, now):
    from .alert_source_policy import current, windows
    session=current().get('candle_session','regular') if tf in MINUTES else 'regular'
    cache=ctx.setdefault('_mother_calendars',{})
    key=(session,str(start.date()),str(now.date()))
    if key not in cache:
        end=f'{now.year+1}-01-07'
        regular=schedule_for(start.year,end)
        if session=='extended':
            records=[(d,pair[0],pair[1]) for d in regular.loc[str(start.date()):str(now.date())].index for pair in windows(str(d.date()),True)]
            regular=pd.DataFrame(records,columns=['day','market_open','market_close']).set_index('day')
        cache[key]=regular
    return cache[key]


def completed_bars(ctx, tf, now):
    """Normalize native labels to a causal session/period grid, cached per query."""
    if tf in ctx.get('_historical_candles',{}):
        bars=ctx['_historical_candles'][tf]
        return bars.loc[bars._closed_at<=now],ctx['_historical_grids'][tf],'OK'
    cache=ctx.setdefault('_mother_frames',{})
    if tf in cache:return cache[tf]
    series=(ctx.get('timeframes',{}).get(tf) or {}).get('series') or {}
    if not all(isinstance(series.get(k),pd.Series) for k in ('open','high','low','close')):
        return None,None,'Missing '+tf+' OHLC'
    f=pd.DataFrame({k.title():series[k] for k in ('open','high','low','close')})
    if not isinstance(f.index,pd.DatetimeIndex) or f.empty or f.index.hasnans or f.index.has_duplicates or not f.index.is_monotonic_increasing:
        return None,None,'Invalid '+tf+' timestamps'
    local=f.index.tz_localize(ET) if f.index.tz is None else f.index.tz_convert(ET)
    schedule=session_schedule(ctx,tf,local[0],now)
    if schedule.empty:return None,None,'No trading sessions'
    if tf in MINUTES:
        span=pd.Timedelta(minutes=MINUTES[tf])
        rows=[]
        for row in schedule.loc[str(local[0].date()):str(now.date())].itertuples():
            starts=pd.date_range(row.market_open,row.market_close,freq=span,inclusive='left')
            rows.extend((t,t,min(t+span,row.market_close)) for t in starts)
        grid=pd.DataFrame(rows,columns=['key','open','end']).set_index('key')
        if not grid.empty:grid.index=pd.DatetimeIndex(grid.index).tz_convert('UTC')
        keys=local.tz_convert('UTC')
    else:
        freq=PERIODS[tf]
        periods=schedule.index.to_period(freq)
        grid=schedule.groupby(periods).agg(open=('market_open','first'),end=('market_close','last'))
        grid.index=grid.index.start_time
        keys=local.tz_localize(None).to_period(freq).start_time
    if grid.empty:return None,None,'No '+tf+' trading buckets'
    ends=pd.DatetimeIndex(pd.to_datetime(keys.map(grid.end),utc=True))
    mask=ends.notna() & (ends<=now)
    f=f.loc[mask].copy();f.index=keys[mask]
    if f.index.has_duplicates:return None,None,'Duplicate '+tf+' completed buckets'
    f['_closed_at']=ends[mask]
    f['_opened_at']=pd.DatetimeIndex(pd.to_datetime(f.index.map(grid.open),utc=True))
    f['_sequence']=pd.Series(range(len(grid)),index=grid.index).reindex(f.index).to_numpy()
    values=f[['Open','High','Low','Close']].apply(pd.to_numeric,errors='coerce')
    if (not len(f) or not np.isfinite(values.to_numpy()).all() or not (values>0).all().all()
            or not (values.High>=values.max(axis=1)).all() or not (values.Low<=values.min(axis=1)).all()):
        return None,None,'Missing/invalid completed '+tf+' OHLC'
    f[['Open','High','Low','Close']]=values
    cache[tf]=(f,grid,'OK')
    return cache[tf]


def evaluate(ctx,max_weeks=52,min_inside=1,shift=0,setup_tf='1w',trigger_tf='1h',strength=1.5,avg_bars=60):
    now=pd.Timestamp(ctx.setdefault('_price_action_asof',market_now()))
    if now.tzinfo is None:raise ValueError('MotherRange as-of must include a timezone')
    out=dict(retained_range(None),bull_break=False,bear_break=False,signal_close=None,
             signal_time=None,event_id='',setup_tf=setup_tf,trigger_tf=trigger_tf,data_status='Missing data')
    setup,grid,status=completed_bars(ctx,setup_tf,now)
    trigger,tgrid,tstatus=completed_bars(ctx,trigger_tf,now)
    if setup is None or trigger is None:
        out['data_status']=status if setup is None else tstatus
        return out
    expected=tgrid.loc[tgrid.end<=now]
    if len(trigger)<2 or len(expected)<2 or not trigger.index[-2:].equals(expected.index[-2:]):
        out['data_status']='Missing/stale or misaligned completed '+trigger_tf+' candles'
        return out
    if shift:trigger=trigger.iloc[:-shift] if shift<len(trigger) else trigger.iloc[:0]
    if len(trigger)<2:
        out['data_status']='Insufficient completed '+trigger_tf+' history'
        return out
    latest,previous=trigger.iloc[-1],trigger.iloc[-2]
    if latest['_sequence']-previous['_sequence']!=1:
        out['data_status']='Missing previous completed '+trigger_tf+' candle'
        return out
    opened=latest['_opened_at'].tz_convert(ET)
    # Reference the setup bucket containing the trigger's OPEN, so the final
    # trigger close cannot roll the setup into its just-completed parent bar.
    if setup_tf in PERIODS:
        bucket=opened.tz_localize(None).to_period(PERIODS[setup_tf]).start_time
    else:
        eligible=grid.loc[grid.open<=opened]
        if eligible.empty:return out
        bucket=eligible.index[-1]
    if bucket not in grid.index:return out
    prior_grid=grid.loc[grid.end<=grid.loc[bucket,'open']]
    prior=setup.loc[setup._closed_at<=grid.loc[bucket,'open']]
    out.update(signal_close=float(latest.Close),signal_time=latest._closed_at.tz_convert(ET).isoformat())
    if prior.empty or prior_grid.empty or prior.index[-1]!=prior_grid.index[-1]:
        out['data_status']='Missing most recent completed '+setup_tf+' setup candle'
        return out
    gaps=np.flatnonzero(np.diff(prior['_sequence'].to_numpy())!=1)
    if len(gaps):prior=prior.iloc[int(gaps[-1])+1:]
    out.update(retained_range(prior,max_weeks,min_inside,strength,avg_bars),data_status='OK')
    if len(prior)<avg_bars+2:out['data_status']='Insufficient setup history for mother and '+str(avg_bars)+' preceding candles'
    if out['active']:
        out['bull_break']=bool(previous.Close<=out['inside_high']<latest.Close)
        out['bear_break']=bool(previous.Close>=out['inside_low']>latest.Close)
        if out['bull_break'] or out['bear_break']:
            side='bull' if out['bull_break'] else 'bear'
            identity='|'.join(map(str,[ctx.get('symbol',''),setup_tf,trigger_tf,max_weeks,min_inside,strength,avg_bars,
                                      out['mother_time'],out['inside_time'],side,out['signal_time']]))
            out['event_id']=hashlib.sha256(identity.encode()).hexdigest()[:24]
    return out


def query_value(ctx,field,values=(),shift=0):
    field=str(field).strip().lower()
    if field not in FIELDS:raise ValueError('Unknown MotherRange field: '+field)
    setup,trigger,maximum,minimum,strength,average=settings(values)
    shift=integer(shift,'shift',0,10000)
    key=(setup,trigger,maximum,minimum,strength,average,shift)
    cache=ctx.setdefault('_mother_range',{})
    if key not in cache:cache[key]=evaluate(ctx,maximum,minimum,shift,setup,trigger,strength,average)
    return cache[key][field]


def columns(setup='1w',trigger='1h'):
    return [{'label':'Symbol','expr':'symbol','format':'text','locked':True}]+[
        {'label':label,'expr':f'MotherRange("{field}", "{setup}", "{trigger}", 52, 1, 1.5, 60)','format':fmt}
        for label,field,fmt in [
            ('Mother high','mother_high','price'),('Mother low','mother_low','price'),
            ('Inside candles','inside_count','integer'),('Inside high','inside_high','price'),('Inside low','inside_low','price'),
            ('Mother range / average','mother_range_multiple','number'),('Prior average range','mother_avg_range','price'),
            ('Trigger close','signal_close','price'),('Confirmed at','signal_time','text'),('Mother candle','mother_time','text'),
            ('Inside candle','inside_time','text'),('Event ID','event_id','text'),('Data status','data_status','text')]]


PRESETS=[dict(name=f'Weekly Mother Range - {side} 1H Inside Break',category='Price action / Mother and inside bars',
              description=f'{side} completed trigger cross of the latest inside candle; strong mother >=1.5x previous 60 ranges.',
              query_text=f'MotherRange("{field}", "1w", "1h", 52, 1, 1.5, 60)',columns=columns())
         for side,field in [('Bullish','bull_break'),('Bearish','bear_break')]]
