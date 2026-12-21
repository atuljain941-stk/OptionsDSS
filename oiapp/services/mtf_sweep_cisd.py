"""Completed-candle Weekly/Daily bias and causal 1H sweep -> CISD.

No network, database, scheduler or order calls. RR is advisory. +1 is a
bullish setup; -1 is bearish. Hourly bars use regular US equity session starts.
"""
from dataclasses import dataclass
import hashlib
import json
import math
import pandas as pd
from .market_clock import market_now
from .mrt_bars import completed, schedule_for

VERSION = 'mtf-sweep-cisd-v1'
BIAS_FIELDS = frozenset(('weekly_bias','daily_bias','weekly_pattern','daily_pattern',
    'alignment','aligned','new_alignment','alignment_event_id','weekly_high','weekly_low',
    'daily_high','daily_low','direction','warning'))


@dataclass(frozen=True)
class Settings:
    lookback: int = 20
    sweep_window: int = 5
    signal_age: int = 0
    require_bos: int = 0
    countertrend: int = 0
    buffer_pct: float = .05


def settings(values=()):
    if len(values)>6:
        raise ValueError('MTFSweepCISD accepts field plus six settings')
    defaults=[20,5,0,0,0,.05]
    defaults[:len(values)]=values
    try:
        numbers=[float(v) for v in defaults]
    except (TypeError,ValueError):
        raise ValueError('MTFSweepCISD settings must be numeric') from None
    if not all(map(math.isfinite,numbers)) or any(v!=int(v) for v in numbers[:5]):
        raise ValueError('Lookbacks, ages and flags must be finite integers')
    a,b,c,d,e,f=numbers
    if not (5<=a<=100 and 1<=b<=20 and 0<=c<=20 and d in (0,1) and e in (0,1) and 0<f<=2):
        raise ValueError('Use lookback 5–100, sweep window 1–20, signal age 0–20, flags 0/1, buffer (0,2]%')
    return Settings(int(a),int(b),int(c),int(d),int(e),f)


def candle_bias(frame):
    """Exactly the requested two-candle rules. Inside-range reversals qualify."""
    if frame is None or len(frame)<2:
        return 'Neutral','Insufficient candles'
    first,second=frame.iloc[-2],frame.iloc[-1]
    a,b=float(first.Close-first.Open),float(second.Close-second.Open)
    if a>0 and b>0 and second.Close>first.High:
        return 'Bullish','Bullish Continuation'
    if a<0 and b>0 and second.Close>first.Low:
        return 'Bullish','Bullish Reversal'
    if a<0 and b<0 and second.Close<first.Low:
        return 'Bearish','Bearish Continuation'
    if a>0 and b<0 and second.Close<first.High:
        return 'Bearish','Bearish Reversal'
    return 'Neutral','No specified pattern'


def _alignment(weekly,daily):
    if weekly==daily and daily!='Neutral':return 'Aligned '+daily
    if 'Neutral' not in (weekly,daily):return 'Counter-trend '+daily
    return 'Unaligned / Neutral'


def _context(daily,weekly,stamp):
    d=daily.loc[daily._closed_at<=stamp]
    w=weekly.loc[weekly._closed_at<=stamp]
    wb,wp=candle_bias(w);db,dp=candle_bias(d)
    return dict(weekly_bias=wb,weekly_pattern=wp,daily_bias=db,daily_pattern=dp,
                alignment=_alignment(wb,db))


def _allowed(context,c):
    return context['alignment'].startswith('Aligned ') or bool(c.countertrend and context['alignment'].startswith('Counter-trend '))


def _pivots(frame,end,kind,lookback):
    """Only pivots whose two right-hand candles closed BEFORE the sweep."""
    values=frame[kind].to_numpy()
    return [j for j in range(max(2,end-lookback),end-2)
            if (all(values[j]>values[k] for k in (j-2,j-1,j+1,j+2)) if kind=='High'
                else all(values[j]<values[k] for k in (j-2,j-1,j+1,j+2)))]


def _levels(daily,hourly,i,kind,c):
    day=hourly.index[i].tz_convert('America/New_York').date()
    prior=daily.loc[daily.index.date<day].tail(c.lookback)
    refs=[]
    if len(prior):
        refs.extend([(float(prior[kind].iloc[-1]),'Previous day '+kind.lower()),
                     (float(prior[kind].max() if kind=='High' else prior[kind].min()),'Daily range '+kind.lower())])
    h=hourly.iloc[max(0,i-c.lookback):i]
    if len(h):refs.append((float(h[kind].max() if kind=='High' else h[kind].min()),'1H range '+kind.lower()))
    pivots=_pivots(hourly,i,kind,c.lookback)
    if pivots:refs.append((float(hourly[kind].iloc[pivots[-1]]),'Confirmed 1H swing '+kind.lower()))
    return refs


def _anchor(hourly,i,sign):
    opposing=lambda j: sign*(hourly.Close.iloc[j]-hourly.Open.iloc[j])<0
    j=i if opposing(i) else i-1
    if j<0 or not opposing(j):return None
    while j>0 and opposing(j-1):j-=1
    # The first run candle is unknown when the run starts outside loaded data.
    return j if j>0 else None


def scan_completed(daily,weekly,hourly,c,asof):
    """Replay causal levels. Frames carry actual completion timestamps.
    Exposed separately for deterministic tests; analyze() validates inputs.
    """
    current=_context(daily,weekly,asof)
    out={**current,'match':False,'cisd_triggered':False,'cisd_direction':None,
         'pending_sweep':False,'status':'Bias watch','warning':'', 'data_status':'OK',
         'aligned':current['alignment'].startswith('Aligned '),'new_alignment':False,
         'direction':current['daily_bias'],'engine_version':VERSION,
         'entry':None,'invalidation':None,'target':None,'rr':None,'current_rr':None,
         'cisd_level':None,'sweep_level':None,'sweep_extreme':None,'sweep_kind':None,
         'trigger_time':None,'structure_break':False,'structure_level':None,
         'event_id':None,'alignment_event_id':None,'signal_age':None}
    for label,frame in (('weekly',weekly),('daily',daily)):
        out[label+'_high']=float(frame.High.iloc[-1]) if len(frame) else None
        out[label+'_low']=float(frame.Low.iloc[-1]) if len(frame) else None
    if len(daily):
        prior=_context(daily,weekly,daily._closed_at.iloc[-1]-pd.Timedelta(microseconds=1))
        out['new_alignment']=out['aligned'] and current['alignment']!=prior['alignment']
        if out['new_alignment']:
            out['alignment_event_id']='alignment:'+str(daily._closed_at.iloc[-1])+':'+current['alignment']
    if current['alignment'].startswith('Counter-trend '):out['warning']='Weekly and Daily disagree; counter-trend setup'
    if current['daily_bias']=='Neutral' or hourly is None or hourly.empty:return out
    sign=1 if current['daily_bias']=='Bullish' else -1
    raid_kind='Low' if sign==1 else 'High'
    target_kind='High' if sign==1 else 'Low'
    active=signal=None
    for i in range(1,len(hourly)):
        bar=hourly.iloc[i];price=float(bar.Close)
        if signal is not None and signal['status']=='Confirmed':
            stop_hit=bar.Low<=signal['invalidation'] if sign==1 else bar.High>=signal['invalidation']
            target_hit=signal['target'] is not None and (bar.High>=signal['target'] if sign==1 else bar.Low<=signal['target'])
            if stop_hit or target_hit:
                signal['status']='Resolved / ambiguous' if stop_hit and target_hit else 'Invalidated' if stop_hit else 'Target reached'
        if active and i-active['sweep_index']>c.sweep_window:active=None
        prev=hourly.iloc[i-1]
        raids=[(level,name) for level,name in _levels(daily,hourly,i,raid_kind,c)
               if (bar.Low<level<=prev.Low if sign==1 else bar.High>level>=prev.High)]
        start=_anchor(hourly,i,sign)
        if raids and start is not None:
            # Prefer an actual prior-day or confirmed swing reference over a
            # rolling range when they describe the same raid.
            level,name=min(raids,key=lambda r:(0 if r[1].startswith('Previous') else 1 if r[1].startswith('Confirmed') else 2,abs(r[0]-price)))
            opposite=_pivots(hourly,i,target_kind,c.lookback)
            active=dict(sweep_index=i,sweep_level=level,sweep_kind=name,
                        sweep_extreme=float(hourly[raid_kind].iloc[start:i+1].min() if sign==1 else hourly[raid_kind].iloc[start:i+1].max()),
                        cisd_level=float(hourly.Open.iloc[start]),delivery_start=str(hourly.index[start]),
                        structure_level=float(hourly[target_kind].iloc[opposite[-1]]) if opposite else None,bos_seen=False)
        if not active:continue
        active['sweep_extreme']=min(active['sweep_extreme'],float(bar.Low)) if sign==1 else max(active['sweep_extreme'],float(bar.High))
        structure=active['structure_level']
        if structure is not None and sign*(price-structure)>0 and sign*(float(prev.Close)-structure)<=0:
            active['bos_seen']=True
        level=active['cisd_level']
        crossed=sign*(price-level)>0 and sign*(float(prev.Close)-level)<=0
        if not crossed:continue
        context=_context(daily,weekly,bar._closed_at)
        if context['daily_bias']!=current['daily_bias'] or not _allowed(context,c):
            active=None
            continue
        invalidation=active['sweep_extreme']*(1-sign*c.buffer_pct/100)
        targets=[(v,name) for v,name in _levels(daily,hourly,i,target_kind,c) if sign*(v-price)>0]
        target,target_kind_name=min(targets,key=lambda r:abs(r[0]-price)) if targets else (None,None)
        signal={**active,'status':'Confirmed','cisd_triggered':True,'cisd_direction':current['daily_bias'],
                'entry':price,'invalidation':invalidation,'target':target,'target_kind':target_kind_name,
                'rr':sign*(target-price)/abs(price-invalidation) if target is not None else None,
                'trigger_time':str(bar._closed_at),'trigger_index':i,
                'structure_break':bool(active['bos_seen'] and structure is not None and sign*(price-structure)>0),
                'signal_weekly_bias':context['weekly_bias'],'signal_daily_bias':context['daily_bias']}
        active=None
    if signal and (not active or signal['trigger_index']>=active['sweep_index']):
        age=len(hourly)-1-signal['trigger_index']
        out.update({k:v for k,v in signal.items() if k not in ('trigger_index','bos_seen')})
        out['signal_age']=age
        out['last_completed_close']=float(hourly.Close.iloc[-1])
        out['last_completed_at']=str(hourly._closed_at.iloc[-1])
        out['current_rr']=sign*(signal['target']-out['last_completed_close'])/(sign*(out['last_completed_close']-signal['invalidation'])) if signal['target'] is not None and sign*(out['last_completed_close']-signal['invalidation'])>0 else None
        out['match']=bool(signal['status']=='Confirmed' and age<=c.signal_age and _allowed(current,c) and (signal['structure_break'] or not c.require_bos))
        if signal['status']=='Confirmed' and age>c.signal_age:out['status']='Confirmed / expired age'
        elif signal['status']=='Confirmed' and c.require_bos and not signal['structure_break']:out['status']='CISD confirmed / MSS absent at trigger'
        identity=[VERSION,out['direction'],signal['delivery_start'],signal['trigger_time'],signal['sweep_level']]
        out['event_id']=hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:24]
    elif active:
        out.update({k:v for k,v in active.items() if k not in ('bos_seen',)})
        out.update(pending_sweep=True,status='Sweep / awaiting CISD')
    if out['rr'] is None:out['rr_warning']='No known target ahead; RR unavailable'
    elif out['rr']<1:out['rr_warning']='Low RR; confirmation retained'
    else:out['rr_warning']='RR is context, not a probability'
    return out


def _shape(frame):
    return bool(frame is not None and not frame.empty and isinstance(frame.index,pd.DatetimeIndex)
                and not frame.index.hasnans and not frame.index.has_duplicates
                and frame.index.is_monotonic_increasing
                and all(k in frame for k in ('Open','High','Low','Close')))


def _valid(frame):
    if not _shape(frame):return False
    a=frame[['Open','High','Low','Close']].apply(pd.to_numeric,errors='coerce')
    return bool(a.notna().all().all() and a.apply(lambda col:col.map(math.isfinite)).all().all()
                and (a>0).all().all() and (a.High>=a.max(axis=1)).all() and (a.Low<=a.min(axis=1)).all())


def analyze(daily,hourly=None,c=None,asof=None,shift=0):
    c=c or Settings();now=pd.Timestamp(asof or market_now())
    if now.tzinfo is None:raise ValueError('Scanner as-of must include a timezone')
    empty=dict(match=False,aligned=False,new_alignment=False,cisd_triggered=False,pending_sweep=False,
               weekly_bias='Neutral',daily_bias='Neutral',alignment='Unaligned / Neutral',engine_version=VERSION)
    if not _shape(daily):return {**empty,'data_status':'Missing/invalid Daily candles'}
    daily=daily.tail(max(80,c.lookback+25)).copy().apply(pd.to_numeric,errors='coerce')
    if 'Volume' not in daily:daily['Volume']=0
    d=completed(daily,'1d',now)
    if not _valid(d):return {**empty,'data_status':'Missing/invalid completed Daily candles'}
    w=completed(d,'1w',now)
    if d is None or w is None or len(d)<2 or len(w)<2:return {**empty,'data_status':'Need two completed weeks and days'}
    schedule=schedule_for(int(d.index.min().year),(now.date()+pd.Timedelta(days=7)).isoformat())
    d['_closed_at']=[pd.Timestamp(schedule.loc[str(x.date()),'market_close']) for x in d.index]
    w['_closed_at']=[pd.Timestamp(schedule.loc[x-pd.Timedelta(days=4):x,'market_close'].max()) for x in w.index]
    expected_daily=schedule.loc[schedule.market_close<=now].tail(max(15,c.lookback))
    if len(expected_daily) and (not set(expected_daily.index.date).issubset(set(d.index.date))):
        return {**empty,'data_status':'Daily cache is stale or has missing sessions'}
    bias=scan_completed(d,w,None,c,now)
    if hourly is None:return bias
    if not _shape(hourly):return {**bias,'data_status':'Missing/invalid 1H candles'}
    h=hourly.tail(max(160,3*c.lookback+c.sweep_window+c.signal_age+20)).copy().apply(pd.to_numeric,errors='coerce')
    if 'Volume' not in h:h['Volume']=0
    h=completed(h,'1h',now)
    if not _valid(h):return {**bias,'data_status':'Missing/invalid completed regular-session 1H candles'}
    h['_closed_at']=[min(t+pd.Timedelta(hours=1),pd.Timestamp(schedule.loc[str(t.tz_convert('America/New_York').date()),'market_close'])) for t in h.index]
    if shift:
        if shift>=len(h):return {**bias,'data_status':'Insufficient shifted 1H history'}
        cutoff=h._closed_at.iloc[-1-shift]
        return analyze(daily,hourly,c,cutoff,0)
    expected=[]
    for _,row in schedule.loc[schedule.market_open<=now].tail(30).iterrows():
        t=row.market_open
        while t<row.market_close:
            if min(t+pd.Timedelta(hours=1),row.market_close)<=now:expected.append(pd.Timestamp(t))
            t+=pd.Timedelta(hours=1)
    needed=c.lookback+c.sweep_window+c.signal_age+2
    if len(h)<needed or not set(expected[-needed:]).issubset(set(h.index)):
        return {**bias,'data_status':'1H cache is stale, unaligned or has missing candles'}
    return scan_completed(d,w,h,c,now)


def query_value(ctx,field,values=(),shift=0):
    """One bounded computation shared by query and result columns per symbol."""
    field=str(field).lower().strip();c=settings(values)
    frames=ctx.get('timeframes') or {}
    cache=ctx.setdefault('_mtf_sweep_cache',{})
    key=(c,int(shift),id(frames.get('1h')))
    if key not in cache:
        def frame(tf):
            series=(frames.get(tf) or {}).get('series') or {}
            if not all(isinstance(series.get(k),pd.Series) for k in ('open','high','low','close')):return None
            return pd.DataFrame({k.title():series[k] for k in ('open','high','low','close')})
        ctx.setdefault('_mtf_sweep_asof',market_now())
        cache[key]=analyze(frame('1d'),frame('1h'),c,ctx['_mtf_sweep_asof'],shift)
    result=cache[key]
    fields=BIAS_FIELDS|frozenset(('data_status','match','cisd_triggered','cisd_direction','pending_sweep','status','entry',
        'invalidation','target','target_kind','rr','current_rr','rr_warning','cisd_level','sweep_level','sweep_kind',
        'sweep_extreme','delivery_start','trigger_time','structure_break','structure_level','event_id','signal_age',
        'last_completed_close','last_completed_at','engine_version'))
    if field not in fields:raise ValueError('Unknown MTFSweepCISD field: '+field)
    return result.get(field)
