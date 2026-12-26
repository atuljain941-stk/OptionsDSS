"""Causal EMA13/EMA50 context and same-timeframe candle-close entries. Pure OHLC, no I/O."""
from dataclasses import asdict,dataclass
import math
import numpy as np
import pandas as pd
from .technical_primitives import ema,rsi,atr_rma_series

MINUTES={'2m':2,'5m':5,'15m':15,'30m':30,'1h':60,'2h':120,'4h':240,'8h':480,'1d':1440,'1w':10080}
CONTEXTS=('consolidation','continuation','reversal')
VERSION=1


@dataclass(frozen=True)
class Settings:
    mode:str='ema_context'
    confirmation_tf:str='1h'
    require_mss:bool=False
    stretch_diff:float=20.
    stretch_atr:float=1.5
    stretch_bars:int=5
    timeframe:str='1d'
    side:str='both'
    session:str='extended'
    lookback:int=20
    max_stretch:float=2.
    min_ema_gap_pct:float=0.
    range_atr:float=4.
    efficiency:float=.35
    reversal_move:float=3.
    chop_crosses:int=4
    retest_atr:float=.2
    first_touch_only:bool=True
    contexts:tuple=CONTEXTS


def settings(body=None):
    if not isinstance(body or {},dict):raise ValueError('Expected strategy settings')
    defaults=asdict(Settings());values={k:(body or {}).get(k,v) for k,v in defaults.items()}
    if values['mode'] not in ('ema_context','stretch_cisd'):raise ValueError('Select EMA context or Overstretch → CISD')
    values['confirmation_tf']=str(values['confirmation_tf']).lower()
    if values['confirmation_tf'] not in ('1h','4h'):raise ValueError('CISD confirmation timeframe must be 1h or 4h')
    if type(values['require_mss']) is not bool:raise ValueError('Invalid MSS switch')
    for key in ('timeframe',):
        values[key]=str(values[key]).lower()
        if values[key] not in MINUTES:raise ValueError('Unsupported signal timeframe')
    if type(values['first_touch_only']) is not bool:raise ValueError('Invalid first-touch switch')
    if values['side'] not in ('both','bull','bear'):raise ValueError('Direction must be both, bull or bear')
    if values['session'] not in ('regular','extended'):raise ValueError('Select regular or extended session')
    if values['mode']=='stretch_cisd' and (values['timeframe'] not in ('1d','1w')):raise ValueError('Stretch setup timeframe must be 1d or 1w')
    for key,lo,hi in [('lookback',10,120),('chop_crosses',2,20),('stretch_bars',1,20)]:
        raw=values[key]
        try:n=float(raw)
        except (ValueError,TypeError):raise ValueError('Invalid '+key) from None
        if isinstance(raw,bool) or not math.isfinite(n) or n!=int(n) or not lo<=n<=hi:raise ValueError('Invalid '+key)
        values[key]=int(n)
    for key,lo,hi in [('max_stretch',.25,6),('min_ema_gap_pct',0,100),('stretch_diff',1,60),('stretch_atr',0,10),('range_atr',1,10),('efficiency',.05,.8),('reversal_move',1,10),('retest_atr',0,1)]:
        if key in ('min_ema_gap_pct','stretch_diff','stretch_atr') and isinstance(values[key],bool):raise ValueError('Invalid '+key)
        try:n=float(values[key])
        except (TypeError,ValueError):raise ValueError('Invalid '+key) from None
        if not math.isfinite(n) or not lo<=n<=hi:raise ValueError('Invalid '+key)
        values[key]=n
    if not isinstance(values['contexts'],(list,tuple)) or not values['contexts'] or any(v not in CONTEXTS for v in values['contexts']):
        raise ValueError('Choose one or more supported contexts')
    values['contexts']=tuple(dict.fromkeys(values['contexts']))
    return Settings(**values)


def clean(raw,now):
    if raw is None or raw.empty:raise ValueError('Missing completed candles')
    f=raw[['Open','High','Low','Close']].copy().astype(float)
    idx=pd.DatetimeIndex(f.index)
    if idx.tz is None or idx.has_duplicates or not idx.is_monotonic_increasing:raise ValueError('Expected unique timezone-aware candle CLOSE timestamps')
    f.index=idx.tz_convert('UTC');f=f.loc[f.index<=pd.Timestamp(now)]
    if f.empty or not np.isfinite(f.to_numpy()).all() or (f<=0).any().any():raise ValueError('Invalid completed OHLC')
    if (f.High<f.max(axis=1)).any() or (f.Low>f.min(axis=1)).any():raise ValueError('Invalid candle range')
    return f


def features(f):
    x=f.copy();x['ema13']=ema(f.Close.tolist(),13);x['ema50']=ema(f.Close.tolist(),50)
    x['rsi14']=rsi(f.Close.tolist(),14)
    x['macd']=np.array(ema(f.Close.tolist(),12))-np.array(ema(f.Close.tolist(),26))
    x['hist']=x.macd-np.array(ema(x.macd.tolist(),9))
    _,x['atr']=atr_rma_series(f.High,f.Low,f.Close,14)
    x['extension']=(x.Close-x.ema13)/x.atr.replace(0,np.nan)
    x['aligned']=np.sign(x.ema13-x.ema50)
    x['cross']=x.aligned.ne(x.aligned.shift()) & x.aligned.ne(0) & x.aligned.shift().ne(0)
    return x


def first_touches(x,j,side):
    """Independent first EMA13/EMA50 contacts after a known crossover.

    The crossover candle itself is excluded. A touch is an actual OHLC/EMA
    intersection, not a near miss. Confirmation needs a close back on the
    trend side in the favorable half of that candle's range.
    """
    crosses=np.flatnonzero((x.cross.iloc[:j+1]&x.aligned.iloc[:j+1].eq(side)).to_numpy())
    result=dict(crossover_time=None,ema13=False,ema50=False,confirmed=[],history_verified=False)
    if not len(crosses):return result
    k=int(crosses[-1]);result['crossover_time']=x.index[k].isoformat()
    if k==j:return result
    grid=x.attrs.get('expected_closes')
    if grid is None:
        result['reason']='First-touch history not verified';return result
    expected=pd.DatetimeIndex(pd.to_datetime(grid,utc=True));expected=expected[(expected>=x.index[k])&(expected<=x.index[j])]
    if not expected.as_unit('ns').equals(x.index[k:j+1].as_unit('ns')):
        result['reason']='Missing candles since crossover; first touch not verified';return result
    result['history_verified']=True
    post=x.iloc[k+1:j+1];b=x.iloc[j]
    for name in ('ema13','ema50'):
        touches=(post.Low<=post[name]) & (post.High>=post[name])
        positions=np.flatnonzero(touches.to_numpy())
        first=bool(len(positions) and int(positions[0])==len(post)-1)
        result[name]=first
        previous=x.iloc[j-1]
        favorable=side*float(b.Close-b[name])>0 and side*float(b.Close-(b.High+b.Low)/2)>=0
        approached=side*float(previous.Close-previous[name])>=0
        if first and favorable and approached:result['confirmed'].append(name.upper())
    return result


def classify(x,j,side,c):
    """Classify only the history known at this closed setup bar; freeze level."""
    b=x.iloc[j];pre=x.iloc[j-c.lookback:j];atr=float(b.atr)
    if len(pre)<c.lookback or not math.isfinite(atr) or atr<=0:return None
    movement=float(pre.Close.diff().abs().sum())
    efficiency=abs(float(pre.Close.iloc[-1]-pre.Close.iloc[0]))/movement if movement else 0.
    span=float(pre.High.max()-pre.Low.min())/atr
    base=span<=c.range_atr and efficiency<=c.efficiency
    crosses=int(x.cross.iloc[max(1,j-c.lookback):j+1].sum())
    choppy=crosses>=c.chop_crosses and efficiency<=c.efficiency
    aligned=side*float(b.ema13-b.ema50)>0
    gap_pct=abs(float(b.ema13-b.ema50))/float(b.ema50)*100
    crossed=bool(b['cross']) and aligned
    level=float(pre.High.max() if side>0 else pre.Low.min())
    breakout=side*(float(b.Close)-level)>0 and side*(float(x.Close.iloc[j-1])-level)<=0
    prior_move=side*float(pre.Close.iloc[-1]-pre.Close.iloc[0])/atr
    adverse=float((side*pre.extension).min())
    # Prior exhaustion and today's chase limit answer different questions.
    # Changing the entry-extension cap must not rewrite historical context.
    recovery=prior_move<=-c.reversal_move or adverse<=-2.
    recent=x.iloc[max(0,j-4):j]
    reclaimed=side*float(x.Close.iloc[j-1]-x.ema13.iloc[j-1])<=0<side*float(b.Close-b.ema13)
    touched=bool(((recent.Low<=recent.ema13+c.retest_atr*recent.atr)&(recent.High>=recent.ema13-c.retest_atr*recent.atr)).any())
    slope=side*float(b.ema50-x.ema50.iloc[j-3])
    rsi_improving=side*float(b.rsi14-x.rsi14.iloc[j-3])>0
    macd_improving=side*float(b['hist']-x['hist'].iloc[j-3])>0
    touch=first_touches(x,j,side)
    context='continuation';event=False;subtype='Aligned trend' if aligned else 'Opposed EMA state'
    if aligned and touch['confirmed']:
        event=True;subtype='First '+' + '.join(touch['confirmed'])+' touch after crossover'
        level=float(b['ema13'] if 'EMA13' in touch['confirmed'] else b['ema50'])
    elif base and breakout:
        context='consolidation';event=aligned;subtype='Range breakout' if side>0 else 'Range breakdown'
    elif recovery and (crossed or reclaimed):
        context='reversal';event=aligned;subtype='Recovery after prior weakness' if side>0 else 'Rollover after prior strength'
        level=float(x.High.iloc[j-1] if side>0 else x.Low.iloc[j-1])
    elif aligned and touched and reclaimed and slope>=0 and not c.first_touch_only:
        event=True;subtype='EMA13 pullback recovery';level=float(b.ema13)
    elif crossed:
        subtype='New EMA alignment; await first touch';level=float(b.ema13)
    elif base:
        context='consolidation';subtype='Inside prior range'
    return dict(context=context,subtype=subtype,event=bool(event and context in c.contexts and not choppy),
                aligned=bool(aligned),choppy=bool(choppy),side='bull' if side>0 else 'bear',
                ema_gap_pct=gap_pct,min_ema_gap_pct=c.min_ema_gap_pct,
                setup_time=b.name.isoformat(),level=level,atr=atr,ema13=float(b.ema13),ema50=float(b.ema50),
                close=float(b.Close),extension=float(b.extension),prior_extension=adverse,prior_move_atr=prior_move,
                prior_range_atr=span,efficiency=efficiency,crosses=crosses,
                rsi14=float(b.rsi14),rsi_improving=bool(rsi_improving),macd_hist=float(b['hist']),macd_improving=bool(macd_improving),first_touch=touch)


def commentary(row,c):
    s=row['setup'];direction='Bullish' if row['side']=='bull' else 'Bearish'
    labels={'consolidation':'consolidation','continuation':'continuation','reversal':'reversal candidate'}
    text=f"{direction} {labels[s['context']]} · {s['subtype']}. "
    text+=f"Prior {c.lookback} bars: range {s['prior_range_atr']:.1f} ATR, directional efficiency {s['efficiency']:.0%}. "
    text+=f"EMA13 {'above' if s['ema13']>s['ema50'] else 'below'} EMA50; RSI {s['rsi14']:.1f} {'improving' if s['rsi_improving'] else 'not improving'} for this direction; MACD histogram {'improving' if s['macd_improving'] else 'not improving'}. "
    text+=f"EMA gap {s['ema_gap_pct']:.3f}% (minimum {c.min_ema_gap_pct:g}%). "
    text+=f"Current setup extension {s['extension']:+.2f} ATR. {row['status']}."
    return text


def analyze(bars,c=None,now=None):
    c=settings(c) if not isinstance(c,Settings) else c
    now=pd.Timestamp(now or pd.Timestamp.now(tz='UTC'))
    a=clean(bars,now)
    if len(a)<302:raise ValueError(f'EMA warm-up requires 302 completed {c.timeframe} bars; received {len(a)}')
    a=features(a)
    side=1 if float(a.ema13.iloc[-1]-a.ema50.iloc[-1])>=0 else -1
    if c.side!='both':side=1 if c.side=='bull' else -1
    else:
        # An opposing recovery is a watch condition until EMA alignment changes.
        other=classify(a,len(a)-1,-side,c)
        first=first_touches(a,len(a)-1,side)
        if not first['confirmed'] and other and other['context']=='reversal' and other['rsi_improving'] and other['macd_improving']:
            side=-side
    current=classify(a,len(a)-1,side,c)
    if current is None:raise ValueError('No valid setup ATR/history')
    row=dict(side='bull' if side>0 else 'bear',context=current['context'],setup=current,timeframe=c.timeframe,
             bar_close=a.index[-1].isoformat(),status='Watching EMA context',match=False,
             signal_time=None,entry=None,level=current['level'],session=c.session)
    if current['choppy']:row.update(status='Choppy: repeated EMA crosses; wait',context='choppy')
    elif side*current['extension']>c.max_stretch:row.update(status='Overstretched: wait for a pullback',context='overstretched')
    elif not current['aligned']:
        row['status']='Reversal watch: EMA13/EMA50 not yet aligned' if current['context']=='reversal' else 'Awaiting EMA13/EMA50 alignment'
    elif current['ema_gap_pct']<c.min_ema_gap_pct and not math.isclose(current['ema_gap_pct'],c.min_ema_gap_pct,rel_tol=1e-12,abs_tol=1e-12):
        row['status']=f"EMA gap {current['ema_gap_pct']:.3f}% below minimum {c.min_ema_gap_pct:g}%; wait"
    elif current['event']:
        row.update(match=True,status='Candle-close signal',signal_time=a.index[-1].isoformat(),entry=float(a.Close.iloc[-1]))
    elif current['context'] not in c.contexts:row['status']='Context not selected for alerts'
    elif current['context']=='consolidation':row['status']='Awaiting a completed range break'
    elif c.first_touch_only:row['status']='Awaiting first EMA13 / EMA50 retest' if current['first_touch']['crossover_time'] else 'Trend context only: crossover outside retained history'
    # Observed historical levels only, known at this signal's close.
    known=a.iloc[:-1].tail(c.lookback)
    price=float(a.Close.iloc[-1]);levels=known.High if side>0 else known.Low
    ahead=levels.loc[side*(levels-price)>0]
    row['next_level']=float(ahead.min() if side>0 else ahead.max()) if len(ahead) else None
    row['commentary']=commentary(row,c)
    row['idea']=('Confirmed '+('bullish' if side>0 else 'bearish')+' underlying signal on '+c.timeframe+' close' if row['match'] else row['status'])
    return row
