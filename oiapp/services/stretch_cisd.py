"""Closed HTF stretch -> lower-timeframe CISD, using the existing causal primitive."""
import math
import pandas as pd
from . import ema_context_engine as base
from .indicator_engines import TechnicalSeriesEngine


def setup(bars,c,now):
    f=base.clean(bars,now)
    if len(f)<501:raise ValueError('Stretch RSI/EMA90 warm-up requires 501 completed setup candles')
    expected=f.attrs.get('expected_closes')
    if expected is None:raise ValueError('Setup candle coverage not verified')
    expected=pd.DatetimeIndex(pd.to_datetime(expected,utc=True));expected=expected[(expected>=f.index[0])&(expected<=f.index[-1])]
    if not expected.as_unit('ns').equals(f.index.as_unit('ns')):raise ValueError('Missing setup candles; stretch alerts withheld')
    x=base.features(f);rsi=TechnicalSeriesEngine._rsi(f.Close,14)
    diff=rsi-TechnicalSeriesEngine._ema(rsi,90)
    # A bounded watch survives normalization for a few setup candles. No future bars.
    for j in range(len(f)-1,len(f)-c.stretch_bars-1,-1):
        b=x.iloc[j];d=float(diff.iloc[j]);ext=float(b.extension)
        if not all(math.isfinite(v) for v in (d,ext)):continue
        sign=-1 if d>=c.stretch_diff and ext>=c.stretch_atr else 1 if d<=-c.stretch_diff and ext<=-c.stretch_atr else 0
        if not sign or (c.side!='both' and (c.side=='bull')!=(sign==1)):continue
        gap=abs(float(b.ema13/b.ema50)-1)*100
        if gap+1e-12<c.min_ema_gap_pct:continue
        return dict(sign=sign,bar=f.index[j].isoformat(),diff=d,extension=ext,ema13=float(b.ema13),ema50=float(b.ema50),
                    ema_gap_pct=gap,min_ema_gap_pct=c.min_ema_gap_pct,close=float(b.Close))
    return None


def confirm(bars,seed,c,now):
    from .price_action_patterns import scan_sequence
    f=base.clean(bars,now)
    if len(f)<40:raise ValueError('CISD requires at least 40 completed confirmation candles')
    # Do not call a sequence causal across a missing exchange candle.
    grid=f.attrs.get('expected_closes')
    if grid is None:raise ValueError('Confirmation candle coverage not verified')
    wanted=pd.DatetimeIndex(pd.to_datetime(grid,utc=True))
    earliest=f.index[-min(len(f),100)];wanted=wanted[(wanted>=earliest)&(wanted<=f.index[-1])]
    if not wanted.as_unit('ns').equals(f.loc[f.index>=earliest].index.as_unit('ns')):raise ValueError('Missing confirmation candles; CISD alerts withheld')
    frame=f.tail(100).copy();frame['_closed_at']=frame.index
    early=scan_sequence(frame,seed['sign'],20,8,0,2,False)
    strict=scan_sequence(frame,seed['sign'],20,8,0,2,True)
    event=strict if c.require_mss else early
    at=event.get('mss_time') if c.require_mss else event.get('cisd_time')
    # Setup information must have existed before the signal candle opened.
    previous_close=f.index[-2]
    fresh=bool(event.get('match') and at and pd.Timestamp(at)==f.index[-1] and pd.Timestamp(seed['bar'])<=previous_close)
    if c.require_mss:fresh=fresh and bool(event.get('cisd_time') and pd.Timestamp(event['cisd_time'])>pd.Timestamp(seed['bar']))
    else:fresh=fresh and bool(at and pd.Timestamp(at)>pd.Timestamp(seed['bar']))
    return dict(match=fresh,event='CISD then MSS' if c.require_mss else 'CISD',sequence=event,
                mss_confirmed=bool(strict.get('mss_time') and early.get('cisd_time')==strict.get('cisd_time')))


def evaluate(symbol,c,previous,now,load,verify,item,policy):
    from . import mrt_monitor_data as data
    cal=data.schedule(item,now,tf=c.timeframe)
    expected=data.expected_close(cal,c.timeframe,base.MINUTES[data.base_interval(c.timeframe)],now-pd.Timedelta(seconds=5))
    if expected is None:raise ValueError('No completed setup candle')
    cached=previous.get('policy')==policy and previous.get('setup_close')==expected.isoformat()
    if cached:
        seed=previous.get('stretch_setup');contract=previous.get('contract',symbol);provider=previous.get('provider')
    else:
        higher=verify(load(symbol,c.timeframe),item,c.timeframe,now)
        if higher.empty or higher.index[-1]!=expected:raise ValueError('Latest completed setup candle missing')
        seed=setup(higher,c,now);contract=higher.attrs.get('contract',symbol);provider=higher.attrs.get('source','configured provider')
    row=dict(symbol=symbol,side='bull' if seed and seed['sign']==1 else 'bear' if seed else c.side,
             context='stretch_cisd',setup_timeframe=c.timeframe,timeframe=c.confirmation_tf,
             setup_close=expected.isoformat(),stretch_setup=seed,setup=seed or {},contract=contract,provider=provider,
             match=False,signal_time=None,entry=None,next_level=None,status='No qualifying higher-timeframe stretch',commentary='',level=None,
             session=data.session_mode(item,c.confirmation_tf))
    if seed:
        lower=verify(load(symbol,c.confirmation_tf),item,c.confirmation_tf,now)
        if lower.attrs.get('contract',symbol)!=contract:raise ValueError('Setup/confirmation futures contract mismatch')
        event=confirm(lower,seed,c,now);row['confirmation']=event;row['match']=event['match']
        row['bar_close']=lower.index[-1].isoformat();seq=event['sequence'];row['level']=seq.get('cisd_level')
        row['status']=(event['event']+' candle-close confirmation') if row['match'] else 'Stretched setup: waiting for '+('CISD then MSS' if c.require_mss else 'CISD')
        if row['match']:row.update(signal_time=row['bar_close'],entry=float(lower.Close.iloc[-1]))
        row['commentary']=f"{c.timeframe} stretch at {seed['bar']}: RSIDiff90 {seed['diff']:+.2f}, close/EMA13 {seed['extension']:+.2f} ATR. {c.confirmation_tf}: {row['status']}. CISD level {seq.get('cisd_level')}. MSS {'confirmed for this CISD' if event['mss_confirmed'] else 'not confirmed for this CISD'}. Countertrend candidate; higher-timeframe reversal not established. Resistance/support requires chart review."
    else:
        lower_cal=data.schedule(item,now,tf=c.confirmation_tf)
        at=data.expected_close(lower_cal,c.confirmation_tf,base.MINUTES[data.base_interval(c.confirmation_tf)],now-pd.Timedelta(seconds=5))
        if at is None:raise ValueError('No completed confirmation candle')
        row['bar_close']=at.isoformat();row['commentary']='No recent completed setup candle meets both RSIDiff90 and close/EMA13 stretch thresholds. Lower-timeframe history was not fetched.'
    from .cvd import context
    row['cvd_context']=context(symbol,row['bar_close'],row['contract']);row['commentary']+=' '+row['cvd_context']
    row['idea']=row['status'];return row
