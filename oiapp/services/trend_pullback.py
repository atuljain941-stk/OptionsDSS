"""Price-only trend continuation after a recent confirmed HL/LH swing.

Swing age is measured from the actual pivot candle, not its later confirmation.
Signals use completed closes through a frozen pivot-candle high/low.
"""
import hashlib
import math
import numpy as np
import pandas as pd
from .price_action_patterns import completed_frame, integer, side_sign, TIMEFRAMES

VERSION='trend-pullback-v1'
FIELDS=frozenset(('match','status','direction','timeframe','swing_price','previous_swing',
    'older_swing','swing_time','confirmed_at','swing_age','confirmation_age','trigger_level',
    'trend_extreme','previous_trend_extreme','entry','signal_time','signal_age','event_id',
    'atr_at_swing','data_status','engine_version'))


def settings(side='bull',tf='1d',lookback=60,max_swing_age=2,recent_bars=1,pivot_bars=1,min_swing_atr=.5):
    sign=side_sign(side)
    if tf not in TIMEFRAMES:raise ValueError('Unsupported trend-pullback timeframe')
    lookback=integer(lookback,'lookback',10,500)
    maximum=integer(max_swing_age,'maxSwingAge',1,100)
    recent=integer(recent_bars,'recentBars',1,100)
    pivots=integer(pivot_bars,'pivotBars',1,5)
    if maximum<pivots:raise ValueError('maxSwingAge must be at least pivotBars; an unconfirmed swing cannot qualify')
    try:minimum=float(min_swing_atr)
    except (TypeError,ValueError):raise ValueError('minSwingATR must be a number from 0 to 5') from None
    if not math.isfinite(minimum) or not 0<=minimum<=5:raise ValueError('minSwingATR must be a number from 0 to 5')
    return sign,tf,lookback,maximum,recent,pivots,minimum


def scan(frame,sign,tf,lookback,maximum,recent,p,minimum):
    out=dict(match=False,status='No recent trend pullback',direction='bull' if sign>0 else 'bear',
             timeframe=tf,signal_age=None,swing_age=None,data_status='OK',engine_version=VERSION)
    if frame is None or len(frame)<2*p+3:return dict(out,status='Insufficient completed candles',data_status='INSUFFICIENT')
    f=frame.tail(lookback+maximum+recent+2*p+15)
    values=f[['Open','High','Low','Close']].to_numpy(dtype=float);o,h,l,c=values.T
    if (not np.isfinite(values).all() or not (values>0).all() or
        not (h>=np.maximum(o,c)).all() or not (l<=np.minimum(o,c)).all() or not (h>=l).all()):
        return dict(out,status='Invalid completed OHLC',data_status='INVALID')
    tr=None
    if minimum:
        previous=np.r_[c[0],c[:-1]]
        tr=np.maximum(h-l,np.maximum(np.abs(h-previous),np.abs(l-previous)))
    def stamp(i):return pd.Timestamp(f['_closed_at'].iloc[i] if '_closed_at' in f else f.index[i]).isoformat()
    pivots=[];seen=set();active=None;events=[]
    for t in range(len(f)):
        lower=max(0,t-lookback+1);pivots=[v for v in pivots if v[0]>=lower]
        i=t-p
        if i>=p:
            highs=h[i-p:i+p+1];lows=l[i-p:i+p+1]
            is_high=h[i]==highs.max() and np.count_nonzero(highs==h[i])==1
            is_low=l[i]==lows.min() and np.count_nonzero(lows==l[i])==1
            if is_high!=is_low:
                kind=1 if is_high else -1;price=float(h[i] if is_high else l[i]);point=(i,kind,price)
                if pivots and pivots[-1][1]==kind:
                    if kind*(price-pivots[-1][2])>0:pivots[-1]=point
                else:pivots.append(point)
                if len(pivots)>=5:
                    old,old_extreme,previous,extreme,swing=pivots[-5:];sid=swing[0]
                    if ([v[1] for v in (old,old_extreme,previous,extreme,swing)]==[-sign,sign,-sign,sign,-sign]
                        and sid not in seen and old[0]>=lower and t-sid<=maximum
                        and sign*(previous[2]-old[2])>0 and sign*(swing[2]-previous[2])>0
                        and sign*(extreme[2]-old_extreme[2])>0 and sign*(extreme[2]-swing[2])>0):
                        atr=float(tr[sid-13:sid+1].mean()) if minimum and sid>=14 else None
                        legs=[abs(b[2]-a[2]) for a,b in zip(pivots[-5:-1],pivots[-4:])]
                        if not minimum or atr is not None and atr>0 and min(legs)>=minimum*atr:
                            seen.add(sid)
                            active=dict(older_swing=old[2],previous_swing=previous[2],swing_price=swing[2],
                                previous_trend_extreme=old_extreme[2],trend_extreme=extreme[2],
                                trigger_level=float(h[sid] if sign>0 else l[sid]),swing_time=stamp(sid),
                                confirmed_at=stamp(t),atr_at_swing=atr,start=old[0],pivot=sid,known_at=t)
        if active is None:continue
        if (t-active['pivot']>maximum or active['start']<lower or
            sign*((l[t] if sign>0 else h[t])-active['swing_price'])<0):
            active=None;continue
        if sign*(c[t]-active['trigger_level'])>0:
            event=dict(active,entry=float(c[t]),signal_time=stamp(t),at=t)
            identity=[VERSION,sign,tf,event['swing_time'],event['signal_time'],event['trigger_level']]
            event['event_id']=hashlib.sha256(repr(identity).encode()).hexdigest()[:24]
            events.append(event);active=None
    # Prefer a newer waiting swing to historical entry metadata.
    if active is not None and (not events or active['pivot']>events[-1]['pivot']):
        out.update({k:v for k,v in active.items() if k not in ('start','pivot','known_at')},
                   swing_age=len(f)-1-active['pivot'],confirmation_age=len(f)-1-active['known_at'],
                   status='Waiting for close through recent swing candle')
    elif events:
        event=dict(events[-1]);at=event.pop('at');pivot=event.pop('pivot');known=event.pop('known_at');event.pop('start')
        age=len(f)-1-at;swing_age=len(f)-1-pivot
        intact=bool(sign*((l[pivot+1:].min() if sign>0 else h[pivot+1:].max())-event['swing_price'])>=0)
        qualifies=age<recent and swing_age<=maximum and intact
        status='Trend pullback close confirmed' if qualifies else 'Swing broken' if not intact else 'Swing outside age limit' if swing_age>maximum else 'Signal outside recent window'
        out.update(event,signal_age=age,swing_age=swing_age,confirmation_age=len(f)-1-known,match=qualifies,status=status)
    return out


def query_value(ctx,field='match',side='bull',tf='1d',lookback=60,max_swing_age=2,recent_bars=1,pivot_bars=1,min_swing_atr=.5,shift=0):
    field=str(field).strip().lower()
    if field not in FIELDS:raise ValueError('Unknown TrendPullbackInfo field: '+field)
    args=settings(side,tf,lookback,max_swing_age,recent_bars,pivot_bars,min_swing_atr)
    shift=integer(shift,'shift',0,10000);cache=ctx.setdefault('_trend_pullback',{})
    key=repr((*args,shift,str(ctx.get('_price_action_asof',''))))
    if key not in cache:
        view={k:ctx[k] for k in ('timeframes','_historical_candles','_price_action_asof') if k in ctx}
        frame,status=completed_frame(view,tf,shift)
        cache[key]=scan(frame,*args) if frame is not None else dict(match=False,status='Unavailable',data_status=status,engine_version=VERSION)
    return cache[key].get(field)
