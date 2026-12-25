"""Three causal setup -> lower-timeframe entry sequences. No provider or send IO."""
from dataclasses import dataclass
import hashlib
import math
import numpy as np
import pandas as pd
from .market_clock import market_now
from .mother_range import TIMEFRAMES, completed_bars, retained_range, timeframe
from .price_action_patterns import integer

PATTERNS=('reclaim','break_retest','impulse_inside')
FIELDS={
    'match':('boolean','True only on the latest completed entry candle that first confirms this setup.'),
    'pattern':('text','reclaim, break_retest or impulse_inside.'),
    'side':('text','bull or bear.'),
    'setup_tf':('text','Setup and reference-level timeframe.'),
    'entry_tf':('text','Lower confirmation timeframe.'),
    'status':('text','Setup, pending, expired, invalidated or confirmed sequence status.'),
    'level':('price','Frozen setup reference; latest inside level for impulse_inside.'),
    'entry':('price','Underlying confirmation close, not an option fill.'),
    'invalidation':('price','Lower-timeframe structural extreme used to assess risk; not an automatic order.'),
    'risk_distance':('price','Positive underlying entry-to-invalidation distance.'),
    'next_level':('price','Nearest observed setup high/low ahead of entry; can be absent, not a forecast target.'),
    'room_r':('number','Distance to next_level / risk_distance; advisory and absent when no observed level exists.'),
    'setup_time':('text','Setup candle completion time.'),
    'retest_time':('text','Retest or higher-low/lower-high completion time.'),
    'signal_time':('text','Entry candle completion time, America/New_York.'),
    'signal_age':('integer','Completed entry candles since confirmation; match requires zero.'),
    'mother_high':('price','Impulse mother high, where applicable.'),
    'mother_low':('price','Impulse mother low, where applicable.'),
    'range_multiple':('number','Impulse mother range / preceding avgBars mean range.'),
    'inside_count':('integer','Inside setup candles following the impulse mother.'),
    'event_id':('text','Stable symbol/settings/setup/direction/confirmation identity.'),
    'data_status':('text','Candle completion, coverage or history diagnostic.'),
}


@dataclass(frozen=True)
class Settings:
    pattern:str='reclaim'
    side:str='bull'
    setup_tf:str='15m'
    entry_tf:str='2m'
    level_bars:int=20
    max_wait:int=12
    retest_pct:float=.10
    strength:float=1.5
    avg_bars:int=60
    min_inside:int=1
    max_retrace:float=50.


def settings(values=()):
    defaults=['reclaim','bull','15m','2m',20,12,.10,1.5,60,1,50.]
    if len(values)>len(defaults):
        raise ValueError('PriceActionEntry accepts field[, pattern, side, setupTF, entryTF, levelBars, maxWait, retestPct, strength, avgBars, minInside, maxRetracePct]')
    defaults[:len(values)]=values
    p,side,setup,entry,lookback,wait,tolerance,strength,average,minimum,retrace=defaults
    p=str(p).strip().lower();side=str(side).strip().lower()
    if p not in PATTERNS:raise ValueError('Pattern must be reclaim, break_retest or impulse_inside')
    if side not in ('bull','bear'):raise ValueError('Side must be bull or bear')
    setup,entry=timeframe(setup),timeframe(entry)
    if TIMEFRAMES.index(entry)>=TIMEFRAMES.index(setup):
        raise ValueError('PriceActionEntry entryTF must be lower than setupTF')
    lookback=integer(lookback,'levelBars',2,520)
    wait=integer(wait,'maxWait',3,200)
    average=integer(average,'avgBars',1,520)
    minimum=integer(minimum,'minInside',1,lookback)
    try:tolerance,strength,retrace=map(float,(tolerance,strength,retrace))
    except (ValueError,TypeError):raise ValueError('Tolerance, strength and retracement must be numeric') from None
    if not math.isfinite(tolerance) or not 0<=tolerance<=5:raise ValueError('retestPct must be 0–5 percent')
    if not math.isfinite(strength) or strength<=0:raise ValueError('strength must be positive')
    if not math.isfinite(retrace) or not 0<retrace<=100:raise ValueError('maxRetracePct must be >0 and <=100')
    return Settings(p,side,setup,entry,lookback,wait,tolerance,strength,average,minimum,retrace)


def oriented(frame,sign):
    f=frame.copy()
    if sign<0:
        f['Open']=-frame.Open;f['Close']=-frame.Close
        f['High']=-frame.Low;f['Low']=-frame.High
    return f


def initial(c,status='No qualified setup',data='OK'):
    out={field:None for field in FIELDS}
    out.update(match=False,pattern=c.pattern,side=c.side,setup_tf=c.setup_tf,
               entry_tf=c.entry_tf,status=status,data_status=data,event_id='')
    return out


def stamp(value):return pd.Timestamp(value).tz_convert('America/New_York').isoformat()


def seed(setup,j,c):
    """Freeze a completed setup and its reference from information known then."""
    bar=setup.iloc[j]
    if c.pattern=='impulse_inside':
        r=retained_range(setup.iloc[:j+1],c.level_bars,c.min_inside,c.strength,c.avg_bars)
        if not r['active']:return None
        mother=setup.loc[pd.Timestamp(r['mother_time'])]
        span=mother.High-mother.Low
        if mother.Close<=mother.Open or mother.Close-mother.Open<.5*span or mother.Close<mother.High-.25*span:return None
        inside=setup.loc[(setup.index>mother.name)&(setup.index<=bar.name)]
        floor=mother.High-(mother.High-mother.Low)*c.max_retrace/100
        if inside.Low.min()<floor:return None
        return dict(level=float(r['inside_high']),floor=float(inside.Low.min()),
                    mother_high=r['mother_high'],mother_low=r['mother_low'],
                    range_multiple=r['mother_range_multiple'],inside_count=r['inside_count'])
    if j<c.level_bars:return None
    prior=setup.iloc[j-c.level_bars:j]
    if np.any(np.diff(setup._sequence.iloc[j-c.level_bars:j+1].to_numpy())!=1):return None
    if c.pattern=='reclaim':
        level=float(prior.Low.min())
        if not bar.Low<level<bar.Close:return None
        return dict(level=level,floor=float(bar.Low))
    level=float(prior.High.max())
    if not bar.Close>level:return None
    return dict(level=level,floor=float(bar.Low))


def sequence(bars,level,floor,c,next_setup=None,prior_close=None):
    """First confirmation only; every transition is known on its bar's close."""
    tol=abs(level)*c.retest_pct/100
    retest=None;structure=None;crossed=c.pattern!='impulse_inside'
    for i in range(len(bars)):
        b=bars.iloc[i]
        if c.pattern=='reclaim':
            if b.Low<=floor:return None,'Invalidated: setup extreme lost'
            if structure is not None and b.Low<structure['low']:
                structure=None
            if i>=2:
                left,pivot=bars.iloc[i-2],bars.iloc[i-1]
                if pivot.Low<left.Low and pivot.Low<b.Low and floor<pivot.Low and abs(pivot.Low-level)<=tol:
                    structure=dict(low=float(pivot.Low),high=float(left.High),time=pivot._closed_at)
            if structure is not None and b.Close>max(level,structure['high']):
                before=bars.Close.iloc[i-1] if i else float('inf')
                if before<=structure['high']:
                    return dict(index=i,entry=float(b.Close),invalidation=structure['low'],
                                retest_time=structure['time']),'Confirmed'
            continue
        if c.pattern=='impulse_inside' and not crossed:
            # A newer completed setup candle supersedes an unbroken inside
            # reference. Equality preserves final-child-close causality.
            if next_setup is not None and next_setup<b._closed_at:return None,'Superseded inside reference'
            if b.Low<=floor:return None,'Invalidated: inside consolidation lost'
            before=bars.Close.iloc[i-1] if i else prior_close
            if before is not None and before<=level<b.Close:
                crossed=True
            continue
        if retest is not None:
            if b.Close<level-tol or b.Low<retest['low']:
                return None,'Invalidated: first retest failed'
            if b.Close>max(level,retest['high']) and bars.Close.iloc[i-1]<=retest['high']:
                return dict(index=i,entry=float(b.Close),invalidation=retest['low'],
                            retest_time=retest['time']),'Confirmed'
        else:
            if b.Close<level-tol:return None,'Invalidated: breakout level lost'
            if b.Low<=level+tol and b.High>=level-tol and b.Close>=level:
                retest=dict(low=float(b.Low),high=float(b.High),time=b._closed_at)
    return None,('Awaiting higher low / lower high' if c.pattern=='reclaim'
                 else 'Awaiting break' if not crossed else 'Awaiting confirmation' if retest else 'Awaiting first retest')


def analyze(ctx,c,shift=0):
    now=pd.Timestamp(ctx.setdefault('_price_action_asof',market_now()))
    if now.tzinfo is None:raise ValueError('PriceActionEntry as-of must have a timezone')
    setup,sgrid,status=completed_bars(ctx,c.setup_tf,now)
    entry,egrid,estatus=completed_bars(ctx,c.entry_tf,now)
    out=initial(c)
    if setup is None or entry is None:
        return initial(c,'Unavailable',status if setup is None else estatus)
    expected=egrid.loc[egrid.end<=now]
    sexpected=sgrid.loc[sgrid.end<=now]
    if len(entry)<2 or len(expected)<2 or not entry.index[-2:].equals(expected.index[-2:]):
        return initial(c,'Unavailable','Missing/stale or misaligned completed '+c.entry_tf+' candles')
    if setup.empty or sexpected.empty or setup.index[-1]!=sexpected.index[-1]:
        return initial(c,'Unavailable','Missing most recent completed '+c.setup_tf+' candle')
    if shift:entry=entry.iloc[:-shift] if shift<len(entry) else entry.iloc[:0]
    if len(entry)<2:return initial(c,'Unavailable','Insufficient completed entry history')
    cutoff=entry._closed_at.iloc[-1]
    setup=setup.loc[setup._closed_at<=cutoff]
    if setup.empty:return initial(c,'Unavailable','No completed setup at this entry close')
    gaps=np.flatnonzero(np.diff(setup._sequence.to_numpy())!=1)
    if len(gaps):setup=setup.iloc[int(gaps[-1])+1:]
    needed=c.avg_bars+c.min_inside+1 if c.pattern=='impulse_inside' else c.level_bars+1
    if len(setup)<needed:return initial(c,'Unavailable','Insufficient contiguous setup history')
    sign=1 if c.side=='bull' else -1
    setup=oriented(setup,sign);entry=oriented(entry,sign)
    recent=entry._opened_at.iloc[max(0,len(entry)-c.max_wait-1)]
    candidates=np.flatnonzero((setup._closed_at>=recent).to_numpy())
    confirmed=[];pending=[]
    for j in candidates:
        reference=seed(setup,j,c)
        if reference is None:continue
        at=setup._closed_at.iloc[j]
        children=entry.loc[entry._opened_at>=at]
        if children.empty:continue
        if np.any(np.diff(children._sequence.to_numpy())!=1):
            pending.append(initial(c,'Unavailable','Missing entry candle within sequence'));continue
        window=children.iloc[:c.max_wait]
        next_setup=setup._closed_at.iloc[j+1] if j+1<len(setup) else None
        before=entry.loc[entry.index<children.index[0]].Close
        previous_close=float(before.iloc[-1]) if len(before) else None
        event,state=sequence(window,reference['level'],reference['floor'],c,next_setup,previous_close)
        r=initial(c,state)
        r.update(level=sign*reference['level'],setup_time=stamp(at))
        for field in ('mother_high','mother_low','range_multiple','inside_count'):
            if field in reference:r[field]=reference[field]
        if c.side=='bear' and r['mother_high'] is not None:
            r['mother_high'],r['mother_low']=-r['mother_low'],-r['mother_high']
        if event is None:
            if len(children)>c.max_wait:r['status']='Expired'
            pending.append(r);continue
        bar=window.iloc[event['index']]
        risk=event['entry']-event['invalidation']
        if risk<=0:continue
        signal_at=bar._closed_at
        r.update(match=signal_at==cutoff,entry=sign*event['entry'],invalidation=sign*event['invalidation'],
                 risk_distance=risk,signal_time=stamp(signal_at),retest_time=stamp(event['retest_time']),
                 signal_age=int((entry._closed_at>signal_at).sum()))
        known=setup.loc[setup._closed_at<=signal_at].High
        ahead=known[known>event['entry']]
        if not ahead.empty:
            obstacle=float(ahead.min());r.update(next_level=sign*obstacle,room_r=(obstacle-event['entry'])/risk)
        identity='|'.join(map(str,[ctx.get('symbol',''),c,at,signal_at]))
        r['event_id']=hashlib.sha256(identity.encode()).hexdigest()[:24]
        confirmed.append(r)
    if confirmed:return max(confirmed,key=lambda r:pd.Timestamp(r['signal_time']))
    return pending[-1] if pending else out


def query_value(ctx,field,values=(),shift=0):
    field=str(field).strip().lower()
    if field not in FIELDS:raise ValueError('Unknown PriceActionEntry field: '+field)
    c=settings(values);shift=integer(shift,'shift',0,10000)
    cache=ctx.setdefault('_price_action_entry',{})
    key=(c,shift)
    if key not in cache:cache[key]=analyze(ctx,c,shift)
    return cache[key][field]


def expression(field='match',pattern='reclaim',side='bull',setup='15m',entry='2m'):
    return f'PriceActionEntry("{field}", "{pattern}", "{side}", "{setup}", "{entry}")'


def columns(pattern='reclaim',side='bull',setup='15m',entry='2m'):
    return [{'label':'Symbol','expr':'symbol','format':'text','locked':True}]+[
        {'label':label,'expr':expression(field,pattern,side,setup,entry),'format':fmt}
        for label,field,fmt in [('Pattern','pattern','text'),('Direction','side','text'),('Status','status','text'),
             ('Setup TF','setup_tf','text'),('Entry TF','entry_tf','text'),('Setup level','level','price'),
             ('Entry close','entry','price'),('Structural invalidation','invalidation','price'),
             ('Next observed level','next_level','price'),('Room / risk','room_r','number'),
             ('Setup at','setup_time','text'),('Retest at','retest_time','text'),('Confirmed at','signal_time','text'),
             ('Mother high','mother_high','price'),('Mother low','mother_low','price'),
             ('Mother / average range','range_multiple','number'),('Inside candles','inside_count','integer'),
             ('Signal age','signal_age','integer'),('Event ID','event_id','text'),('Data status','data_status','text')]]


PRESETS=[dict(name=f'PA {label} - {direction} 15m to 2m',category='Price action / MTF Entries',
              description=f'{direction} {label.lower()}: completed setup then lower-timeframe confirmation. No automatic RR filter or exits.',
              query_text=expression(pattern=p,side=side),columns=columns(p,side))
         for p,label in [('reclaim','Failed Break Reclaim'),('break_retest','Breakout Retest'),('impulse_inside','Impulse Inside')]
         for side,direction in [('bull','Bullish'),('bear','Bearish')]]
