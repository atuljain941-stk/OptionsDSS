"""Causal price/volume leadership rules; heuristics, never calibrated POP."""
from copy import deepcopy
import hashlib
import json
import math
import re
import numpy as np
import pandas as pd

VERSION='leaders-v1'
DEFAULTS=dict(timeframe='1d',session='regular',direction='both',profile='leadership',symbols=[],
    base_bars=30,impulse_bars=40,impulse_pct=20.,max_depth_pct=30.,contraction=.7,volume_dryup=.85,
    rs_min=2.,rs_extreme_pct=3.,near_pct=3.,demand_ratio=1.1,breakout_volume=1.3,
    min_price=5.,min_dollar_volume=10000000.,buffer_atr=.05,retest_atr=.3,retest_bars=10,max_age=25,
    require_sector=True,require_growth=False,min_revenue=20.,min_earnings=25.,growth_age_days=120,
    telegram=True,alert_stages=['Ready','Triggered','Retest','Invalidated'],
    option_check=False,option_refresh=False,option_entry='retest',min_dte=30,max_dte=45,min_oi=100,max_delta=.35,
    min_delta=.1,max_quote_spread=.3,max_width=10.,min_credit_risk=.6,strike_buffer_atr=.25,
    risk_budget=0.,quote_age_sec=120,earnings_age_days=7,market_gate=True)


def config(body=None):
    if body is None:body={}
    if not isinstance(body,dict):raise ValueError('Expected settings object')
    if set(body)-set(DEFAULTS):raise ValueError('Unknown settings: '+', '.join(sorted(set(body)-set(DEFAULTS))))
    c=deepcopy(DEFAULTS);c.update(body)
    for key,choices in [('timeframe',('4h','1d','1w')),('session',('regular','extended')),
                        ('direction',('bull','bear','both')),('profile',('leadership','credit_vertical')),
                        ('option_entry',('retest','breakout_or_retest'))]:
        if c[key] not in choices:raise ValueError('Invalid '+key)
    for k in ('require_sector','require_growth','telegram','option_check','option_refresh','market_gate'):
        if type(c[k]) is not bool:raise ValueError(k+' must be true or false')
    integers={'base_bars':(10,120),'impulse_bars':(10,120),'retest_bars':(1,25),'max_age':(5,100),
        'growth_age_days':(1,365),'min_dte':(7,90),'max_dte':(7,90),'min_oi':(0,100000),
        'quote_age_sec':(15,300),'earnings_age_days':(1,14)}
    numbers={'impulse_pct':(1,200),'max_depth_pct':(2,80),'contraction':(.1,1.5),'volume_dryup':(.1,2),
        'rs_min':(0,30),'rs_extreme_pct':(.1,20),'near_pct':(.1,15),'demand_ratio':(.1,5),
        'breakout_volume':(1,5),'min_price':(1,1000),'min_dollar_volume':(0,1e10),'buffer_atr':(0,1),
        'retest_atr':(0,2),'min_revenue':(-100,500),'min_earnings':(-100,1000),'max_delta':(.05,.5),
        'min_delta':(0,.45),'max_quote_spread':(.01,1),'max_width':(.5,100),'min_credit_risk':(.05,3),
        'strike_buffer_atr':(0,3),'risk_budget':(0,100000),'quote_age_sec':(15,300)}
    for k,(lo,hi) in {**integers,**numbers}.items():
        if isinstance(c[k],bool):raise ValueError('Invalid '+k)
        try:v=float(c[k])
        except (ValueError,TypeError):raise ValueError('Invalid '+k)
        if not math.isfinite(v) or not lo<=v<=hi or k in integers and not v.is_integer():raise ValueError(f'{k} must be between {lo} and {hi}')
        c[k]=int(v) if k in integers else v
    if c['min_dte']>c['max_dte'] or c['min_delta']>c['max_delta']:raise ValueError('Minimum DTE/delta cannot exceed maximum')
    if not isinstance(c['symbols'],list):raise ValueError('Symbols must be a list')
    c['symbols']=list(dict.fromkeys(str(s).strip().upper() for s in c['symbols']))
    if len(c['symbols'])>500 or any(not re.fullmatch(r'[A-Z][A-Z0-9.\-]{0,14}',s) for s in c['symbols']):raise ValueError('Use up to 500 US stock/ETF symbols')
    if not isinstance(c['alert_stages'],list) or set(c['alert_stages'])-{'Ready','Triggered','Retest','Invalidated','Expired'}:raise ValueError('Invalid alert stages')
    return c


def clean(frame):
    if frame is None or len(frame)<320:raise ValueError('Need at least 320 completed candles for stable trend/base context')
    f=frame.copy();idx=pd.DatetimeIndex(f.index)
    if idx.tz is None or idx.hasnans or idx.has_duplicates or not idx.is_monotonic_increasing:raise ValueError('Invalid completed-candle timestamps')
    f.index=idx.tz_convert('UTC')
    for key in ('Open','High','Low','Close','Volume'):
        if key not in f:raise ValueError('Missing '+key+' history')
        f[key]=pd.to_numeric(f[key],errors='coerce')
    if not np.isfinite(f[['Open','High','Low','Close']].to_numpy()).all():raise ValueError('Missing/nonfinite OHLC history')
    if (f.Low<=0).any() or (f.High<f[['Open','Close','Low']].max(axis=1)).any() or (f.Low>f[['Open','Close']].min(axis=1)).any():raise ValueError('Invalid OHLC prices')
    if not np.isfinite(f.Volume.tail(120).to_numpy()).all() or (f.Volume.tail(120)<0).any() or f.Volume.tail(20).mean()<=0:raise ValueError('Missing or invalid recent volume')
    return f


def features(f):
    out=f.copy();out['ema13']=f.Close.ewm(span=13,adjust=False).mean();out['ema50']=f.Close.ewm(span=50,adjust=False).mean()
    tr=pd.concat([f.High-f.Low,(f.High-f.Close.shift()).abs(),(f.Low-f.Close.shift()).abs()],axis=1).max(axis=1)
    out['atr']=tr.ewm(alpha=1/14,adjust=False).mean()
    return out


def regime(frame):
    f=features(frame);b=f.iloc[-1];slope=b.ema50-f.ema50.iloc[-6]
    state='Bullish' if b.Close>b.ema13>b.ema50 and slope>0 else 'Bearish' if b.Close<b.ema13<b.ema50 and slope<0 else 'Mixed'
    return dict(state=state,bar_close=f.index[-1].isoformat(),close=float(b.Close),ema50=float(b.ema50),return20=float((b.Close/f.Close.iloc[-21]-1)*100))


def relative(stock, benchmark):
    wanted=stock.index[-61:]
    if not wanted.isin(benchmark.index).all():raise ValueError('Missing aligned SPY/sector candles for relative strength')
    ratio=stock.Close.reindex(wanted)/benchmark.Close.reindex(wanted)
    if not np.isfinite(ratio).all() or (ratio<=0).any():raise ValueError('Invalid relative-strength inputs')
    return dict(rs20=float((ratio.iloc[-1]/ratio.iloc[-21]-1)*100),rs60=float((ratio.iloc[-1]/ratio.iloc[0]-1)*100),
                high_distance=float((1-ratio.iloc[-1]/ratio.max())*100),low_distance=float((ratio.iloc[-1]/ratio.min()-1)*100))


def analyze(bars,market,sector,cfg,previous=None,extras=None):
    c=config(cfg);f=features(clean(bars));market=clean(market);sector=clean(sector) if sector is not None else None
    if market.index[-1]!=f.index[-1] or sector is not None and sector.index[-1]!=f.index[-1]:raise ValueError('Stock/market/sector completed bars are not aligned')
    ex=extras or {};base=f.iloc[-c['base_bars']-1:-1];pre=f.iloc[-c['base_bars']-c['impulse_bars']-1:-c['base_bars']-1];b=f.iloc[-1]
    if not np.isfinite(b.atr) or b.atr<=0:raise ValueError('ATR must be positive')
    rs=relative(f,market);sr=relative(f,sector) if sector is not None else None
    first=base.iloc[:5];last=base.iloc[-5:];high=float(base.High.max());low=float(base.Low.min())
    contraction=float((last.High.max()-last.Low.min())/max(float(first.High.max()-first.Low.min()),1e-9))
    dryup=float(last.Volume.mean()/max(float(base.Volume.iloc[:10].mean()),1e-9))
    gains=f.Close.diff().iloc[-21:-1];vol=f.Volume.iloc[-21:-1];up=float(vol[gains>0].sum());down=float(vol[gains<0].sum())
    market_context=ex.get('market_regime') or regime(market);sector_context=ex.get('sector_regime') or (regime(sector) if sector is not None else dict(state='Unavailable'))
    growth=ex.get('growth') or dict(status='Unavailable');dollar_volume=ex.get('dollar_volume',float((f.Close*f.Volume).tail(20).mean()))
    sides=[c['direction']] if c['direction']!='both' else ['bull','bear'];readings=[]
    for side in sides:
        sign=1 if side=='bull' else -1;impulse=sign*float((base.Close.iloc[0]/pre.Close.iloc[0]-1)*100)
        demand=(up/max(down,1)) if sign==1 else (down/max(up,1))
        near=abs(float(b.Close)/(high if sign==1 else low)-1)*100<=c['near_pct']
        trend=bool(b.Close>=b.ema50 and b.ema50>=f.ema50.iloc[-6]) if sign==1 else bool(b.Close<=b.ema50 and b.ema50<=f.ema50.iloc[-6])
        structure=bool(last.Low.min()>=first.Low.min()) if sign==1 else bool(last.High.max()<=first.High.max())
        market_rs=sign*rs['rs20']>=c['rs_min'] and sign*rs['rs60']>=c['rs_min']
        extreme=rs['high_distance' if sign==1 else 'low_distance']<=c['rs_extreme_pct']
        applicable=ex.get('sector_applicable',True)
        sector_rs=(sr is not None and sign*sr['rs20']>=c['rs_min'] and sign*sr['rs60']>=c['rs_min']) if applicable else True
        try:growth_ok=growth.get('status')=='Current' and sign*float(growth['revenue'])>=c['min_revenue'] and sign*float(growth['earnings'])>=c['min_earnings']
        except (ValueError,TypeError,KeyError):growth_ok=False
        checks=dict(prior_impulse=impulse>=c['impulse_pct'],market_relative_strength=bool(market_rs),relative_extreme=bool(extreme),
            sector_relative_strength=bool(sector_rs) if c['require_sector'] else True,trend=trend,
            base_depth=(high-low)/low*100<=c['max_depth_pct'],contraction=contraction<=c['contraction'],volume_dryup=dryup<=c['volume_dryup'],
            structure=structure,demand_proxy=demand>=c['demand_ratio'],liquid=bool(b.Close>=c['min_price'] and dollar_volume>=c['min_dollar_volume']),
            growth=bool(growth_ok) if c['require_growth'] else True)
        score=round(100*sum(bool(v) for v in checks.values())/len(checks),1)
        readings.append(dict(side=side,checks=checks,score=score,impulse=impulse,demand=demand,near=near))
    old=previous or {};live=old.get('state') in ('Ready','Triggered','Retest') and old.get('base')
    reading=next((r for r in readings if live and r['side']==old['side']),max(readings,key=lambda r:r['score']))
    side=reading['side'];sign=1 if side=='bull' else -1;state='Developing' if reading['checks']['prior_impulse'] and reading['checks']['base_depth'] else 'No setup'
    frozen=deepcopy(old['base']) if live else None;event=None
    consecutive=bool(old and len(f)>1 and old.get('bar_close')==f.index[-2].isoformat())
    baseline=not consecutive
    if live and not consecutive:
        # Frozen research levels survive downtime, but no invented transition
        # is sent as a fresh entry when its confirmation was not observed.
        baseline=True
    if live:
        anchor=frozen.get('triggered_at',frozen['formed_at']) if old['state'] in ('Triggered','Retest') else frozen['formed_at']
        age=int((f.index>pd.Timestamp(anchor)).sum())
        invalid=sign*(float(b.Close)-frozen['invalidation'])<0
        if invalid:state='Invalidated'
        elif age>c['max_age']:state='Expired'
        elif old['state'] in ('Triggered','Retest'):
            state=old['state'];since=int((f.index>pd.Timestamp(frozen['triggered_at'])).sum())
            touch=b.Low<=frozen['trigger']+c['retest_atr']*frozen['atr'] if sign==1 else b.High>=frozen['trigger']-c['retest_atr']*frozen['atr']
            hold=sign*(float(b.Close)-frozen['trigger'])>0 and sign*(float(b.Close)-float(b.Open))>0
            if state=='Triggered' and 0<since<=c['retest_bars'] and touch and hold:
                state='Retest';frozen['invalidation']=float(b.Low-c['buffer_atr']*frozen['atr']) if sign==1 else float(b.High+c['buffer_atr']*frozen['atr'])
        else:
            state='Ready';volume_ratio=float(b.Volume/f.Volume.iloc[-21:-1].mean())
            crossing=sign*(float(f.Close.iloc[-2])-frozen['trigger'])<=0<sign*(float(b.Close)-frozen['trigger'])
            if crossing and sign*(float(b.Close)-float(b.Open))>0 and volume_ratio>=c['breakout_volume'] and all(reading['checks'][k] for k in ('market_relative_strength','sector_relative_strength','liquid','growth')):
                state='Triggered';frozen['triggered_at']=f.index[-1].isoformat()
    elif all(reading['checks'].values()) and reading['near'] and low<=b.Close<=high:
        state='Ready';atr=float(b.atr)
        frozen=dict(high=high,low=low,trigger=high+c['buffer_atr']*atr if sign==1 else low-c['buffer_atr']*atr,
            invalidation=float(last.Low.min()-c['buffer_atr']*atr) if sign==1 else float(last.High.max()+c['buffer_atr']*atr),
            atr=atr,formed_at=f.index[-1].isoformat(),start=base.index[0].isoformat(),target=high+(high-low) if sign==1 else low-(high-low))
        frozen['id']=hashlib.sha256(json.dumps([VERSION,side,frozen],sort_keys=True).encode()).hexdigest()[:20]
    if frozen and state!=old.get('state'):event=state
    wanted='Bullish' if side=='bull' else 'Bearish'
    alignment=market_context['state']==wanted and (not ex.get('sector_applicable',True) or sector_context['state']==wanted)
    chart=[dict(time=t.isoformat(),open=float(r.Open),high=float(r.High),low=float(r.Low),close=float(r.Close)) for t,r in f.tail(80).iterrows()]
    row=dict(side=side,state=state,event=event,baseline=baseline,bar_close=f.index[-1].isoformat(),close=float(b.Close),base=frozen,
        score=reading['score'],checks=reading['checks'],disabled_checks=(["growth"] if not c['require_growth'] else [])+(["sector_relative_strength"] if not c['require_sector'] else []),market_regime=market_context,sector_regime=sector_context,sector=ex.get('sector') or {},
        alignment=bool(alignment),growth=growth,story=ex.get('story'),data_error=None,chart=chart,
        metrics=dict(impulse=reading['impulse'],rs=rs,sector_rs=sr,contraction=contraction,volume_dryup=dryup,demand_proxy=reading['demand'],
            dollar_volume=float(dollar_volume),extension_atr=float((b.Close-b.ema13)/b.atr),relative_volume=float(b.Volume/f.Volume.iloc[-21:-1].mean())))
    row['commentary']=f"{side.upper()} {state}: prior impulse {reading['impulse']:.1f}%; RS/SPY {rs['rs20']:+.1f}% / {rs['rs60']:+.1f}% (20/60 bars); contraction {contraction:.2f}; volume dry-up {dryup:.2f}."
    if baseline and old:row['commentary']+=' Monitoring gap: new observation is a baseline; no delayed entry alert.'
    return row
