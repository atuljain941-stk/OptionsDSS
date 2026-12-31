"""Causal early W/M turns from confirmed price pivots and completed closes.

No provider, database, alert or indicator-builder IO. Levels freeze when the
second HL/LH pivot becomes knowable; no event is backdated to the pivot bar.
"""
import hashlib
import math
import numpy as np
import pandas as pd
from .price_action_patterns import completed_frame, integer, side_sign, TIMEFRAMES

VERSION='early-wm-v1'
FIELDS=frozenset(('match','status','direction','timeframe','signal_age','signal_time',
    'first_pivot','second_pivot','second_pivot_time','neckline','trigger_level','entry',
    'before_neckline','atr_at_pivot','event_id','data_status','engine_version'))


def settings(side='bull',tf='1d',lookback=60,recent_bars=1,pivot_bars=1,min_swing_atr=.5,max_wait=5):
    sign=side_sign(side)
    if tf not in TIMEFRAMES:raise ValueError('Unsupported early W/M timeframe')
    lookback=integer(lookback,'lookback',10,500)
    recent_bars=integer(recent_bars,'recentBars',1,100)
    pivot_bars=integer(pivot_bars,'pivotBars',1,5)
    max_wait=integer(max_wait,'maxWait',1,20)
    try:minimum=float(min_swing_atr)
    except (TypeError,ValueError):raise ValueError('minSwingATR must be a number from 0 to 5') from None
    if not math.isfinite(minimum) or not 0<=minimum<=5:raise ValueError('minSwingATR must be a number from 0 to 5')
    return sign,tf,lookback,recent_bars,pivot_bars,minimum,max_wait


def scan(frame,sign,tf,lookback,recent_bars,pivot_bars,minimum,max_wait):
    out=dict(match=False,status='No early W/M turn',direction='bull' if sign>0 else 'bear',
             timeframe=tf,signal_age=None,data_status='OK',engine_version=VERSION)
    if frame is None or len(frame)<2*pivot_bars+3:return dict(out,status='Insufficient completed candles',data_status='INSUFFICIENT')
    f=frame.tail(lookback+recent_bars+2*pivot_bars+15)
    values=f[['Open','High','Low','Close']].to_numpy(dtype=float)
    o,h,l,c=values.T
    if (not np.isfinite(values).all() or not (values>0).all() or
        not (h>=np.maximum(o,c)).all() or not (l<=np.minimum(o,c)).all() or not (h>=l).all()):
        return dict(out,status='Invalid completed OHLC',data_status='INVALID')
    tr=None
    if minimum:
        previous=np.r_[c[0],c[:-1]]
        tr=np.maximum(h-l,np.maximum(np.abs(h-previous),np.abs(l-previous)))
    pivots=[];seen=set();active=None;events=[];p=pivot_bars
    def stamp(i):
        return pd.Timestamp(f['_closed_at'].iloc[i] if '_closed_at' in f else f.index[i]).isoformat()
    for t in range(len(f)):
        lower=max(0,t-lookback+1)
        pivots=[point for point in pivots if point[0]>=lower]
        i=t-p
        if i>=p:
            highs=h[i-p:i+p+1];lows=l[i-p:i+p+1]
            is_high=h[i]==highs.max() and np.count_nonzero(highs==h[i])==1
            is_low=l[i]==lows.min() and np.count_nonzero(lows==l[i])==1
            # An outside bar cannot establish intrabar high/low ordering.
            if is_high!=is_low:
                kind=1 if is_high else -1;price=float(h[i] if is_high else l[i]);point=(i,kind,price)
                if pivots and pivots[-1][1]==kind:
                    if kind*(price-pivots[-1][2])>0:pivots[-1]=point
                else:pivots.append(point)
                if len(pivots)>=5:
                    prior,a,b,mid,second=pivots[-5:]
                    second_id=second[0]
                    if ([v[1] for v in (prior,a,b,mid,second)]==[-sign,sign,-sign,sign,-sign]
                        and second_id not in seen and prior[0]>=lower
                        and sign*(prior[2]-b[2])>0
                        and sign*(a[2]-b[2])>0 and sign*(second[2]-b[2])>0
                        and sign*(mid[2]-second[2])>0):
                        atr=float(tr[second_id-13:second_id+1].mean()) if minimum and second_id>=14 else None
                        legs=[abs(a[2]-b[2]),abs(mid[2]-b[2]),abs(mid[2]-second[2])]
                        if not minimum or atr is not None and atr>0 and min(legs)>=minimum*atr:
                            seen.add(second_id)
                            active=dict(first_pivot=b[2],second_pivot=second[2],neckline=mid[2],
                                trigger_level=float(h[second_id] if sign>0 else l[second_id]),
                                second_pivot_time=stamp(second_id),atr_at_pivot=atr,
                                start=prior[0],pivot=second_id,known_at=t,expires=t+max_wait-1)
        if active is None:continue
        # A break of the second pivot, an expired wait or an old initial leg
        # cancels this setup. No rolling trigger can move the entry later.
        if (t>active['expires'] or active['start']<lower or
            sign*((l[t] if sign>0 else h[t])-active['second_pivot'])<0):
            active=None;continue
        if sign*(c[t]-active['trigger_level'])>0:
            event={k:v for k,v in active.items() if k not in ('start','pivot','known_at','expires')}
            event.update(entry=float(c[t]),signal_time=stamp(t),at=t,
                         before_neckline=bool(sign*(c[t]-active['neckline'])<0))
            identity=[VERSION,sign,tf,event['second_pivot_time'],event['signal_time'],event['trigger_level']]
            event['event_id']=hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
            events.append(event);active=None
    if events:
        event=dict(events[-1]);at=event.pop('at');age=len(f)-1-at
        out.update(event,signal_age=age,match=age<recent_bars,
                   status='Early W/M close confirmed' if age<recent_bars else 'Signal outside recent window')
    elif active:
        out.update({k:v for k,v in active.items() if k not in ('start','pivot','known_at','expires')},status='Waiting for close through second-pivot candle')
    return out


def query_value(ctx,field='match',side='bull',tf='1d',lookback=60,recent_bars=1,pivot_bars=1,min_swing_atr=.5,max_wait=5,shift=0):
    field=str(field).strip().lower()
    if field not in FIELDS:raise ValueError('Unknown EarlyWMReversalInfo field: '+field)
    args=settings(side,tf,lookback,recent_bars,pivot_bars,min_swing_atr,max_wait)
    shift=integer(shift,'shift',0,10000)
    cache=ctx.setdefault('_early_wm',{})
    key=repr((*args,shift,str(ctx.get('_price_action_asof',''))))
    if key not in cache:
        view={k:ctx[k] for k in ('timeframes','_historical_candles','_price_action_asof') if k in ctx}
        frame,status=completed_frame(view,tf,shift)
        cache[key]=scan(frame,*args) if frame is not None else dict(match=False,status='Unavailable',data_status=status,engine_version=VERSION)
    return cache[key].get(field)
