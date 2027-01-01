"""Causal, explicit approximations of ten discretionary price-action concepts.

All input bars are CLOSED and indexed by actual exchange close timestamp.
A detected signal arms a next-bar trigger, never an entry at its own close.
"""
from copy import deepcopy
import hashlib
import json
import math
import numpy as np
import pandas as pd

VERSION='pa10-v1'
TFS=('2m','5m','15m','1h','2h','4h','1d','1w')
NAMES={1:'Major Trend Reversal',2:'Final Flag',3:'Breakout',4:'High 2 / Low 2 Flag',5:'Wedge',6:'Channel',7:'Measured Move',8:'Trading Range Reversal',9:'Opening Reversal',10:'Magnets',11:'Strong Candle · Swing Level Break'}
# These are declared defaults, not fitted profitability claims.
DEFAULTS=dict(timeframe='5m',session='regular',setups=list(NAMES),symbols=['SPY','QQQ','IWM'],
    htf='off',volume_ratio=0.,gex_mode='advisory',refresh_gex=False,gex_neutral_pct=5.,
    signal_body=.6,close_edge=.25,buffer_atr=.02,min_tick=.01,min_rr=1.5,
    account=0.,risk_pct=.5,portfolio_risk_pct=2.,daily_loss_r=3.,max_hold=20,
    telegram=True,setup_alerts=True,ema_magnets=False,level_lookback_days=20)


def config(body=None):
    body={} if body is None else body
    if not isinstance(body,dict):raise ValueError('Expected settings object')
    unknown=set(body)-set(DEFAULTS)
    if unknown:raise ValueError('Unknown settings: '+', '.join(sorted(unknown)))
    c=dict(DEFAULTS,**body)
    for k,choices in [('timeframe',TFS),('htf',('off',*TFS)),('session',('regular','extended')),('gex_mode',('off','advisory','strict'))]:
        if c[k] not in choices:raise ValueError('Invalid '+k)
    if c['htf']!='off' and TFS.index(c['htf'])<=TFS.index(c['timeframe']):raise ValueError('Higher timeframe must exceed the signal timeframe')
    for k,lo,hi in [('volume_ratio',0,5),('gex_neutral_pct',0,25),('signal_body',.5,.95),('close_edge',.05,.4),
        ('buffer_atr',0,.5),('min_tick',.000001,100),('min_rr',1.5,5),('account',0,1e10),('risk_pct',.05,1),
        ('portfolio_risk_pct',.1,5),('daily_loss_r',1,10),('max_hold',2,200),('level_lookback_days',1,365)]:
        try:v=float(c[k])
        except (TypeError,ValueError):raise ValueError('Invalid '+k) from None
        if isinstance(c[k],bool) or not math.isfinite(v) or not lo<=v<=hi:raise ValueError(f'{k} must be {lo}–{hi}')
        c[k]=v
    if c['max_hold']!=int(c['max_hold']):raise ValueError('max_hold must be an integer')
    c['max_hold']=int(c['max_hold'])
    if c['level_lookback_days']!=int(c['level_lookback_days']):raise ValueError('Swing lookback days must be an integer')
    c['level_lookback_days']=int(c['level_lookback_days'])
    if c['timeframe'] not in ('1d','1w') and c['level_lookback_days']>30:raise ValueError('Intraday swing-day window is bounded to 30 calendar days')
    if c['portfolio_risk_pct']<c['risk_pct']:raise ValueError('Portfolio cap must cover one trade')
    for k in ('telegram','setup_alerts','refresh_gex','ema_magnets'):
        if type(c[k]) is not bool:raise ValueError('Invalid '+k+' switch')
    if not isinstance(c['setups'],list) or not c['setups'] or any(type(x) is not int or x not in NAMES for x in c['setups']):raise ValueError('Select setups 1–11')
    c['setups']=sorted(set(c['setups']))
    symbols=c['symbols'].split(',') if isinstance(c['symbols'],str) else c['symbols']
    if not isinstance(symbols,list) or len(symbols)>300:raise ValueError('Use up to 300 symbols or a watchlist')
    import re
    c['symbols']=list(dict.fromkeys(str(s).upper().strip() for s in symbols if str(s).strip()))
    if any(not re.fullmatch(r'/?[A-Z][A-Z0-9.\-]{0,19}',s) for s in c['symbols']):raise ValueError('Invalid symbol')
    return c


def validate(bars):
    if bars is None or len(bars)<60:raise ValueError('At least 60 contiguous completed candles required')
    if not isinstance(bars.index,pd.DatetimeIndex) or bars.index.tz is None or bars.index.has_duplicates or not bars.index.is_monotonic_increasing:raise ValueError('Invalid candle close timestamps')
    f=bars[['Open','High','Low','Close']].astype(float)
    if not np.isfinite(f.to_numpy()).all() or not (f>0).all().all() or not (f.High>=f[['Open','Close']].max(axis=1)).all() or not (f.Low<=f[['Open','Close']].min(axis=1)).all():raise ValueError('Invalid OHLC')
    return f


def pivots(f,kind):
    a=f.High.to_numpy() if kind=='high' else f.Low.to_numpy()
    return [(i,float(a[i])) for i in range(2,len(a)-2) if a[i]==(max(a[i-2:i+3]) if kind=='high' else min(a[i-2:i+3])) and np.count_nonzero(a[i-2:i+3]==a[i])==1]


def stats(f):
    close=f.Close;ema=close.ewm(span=20,adjust=False).mean()
    atr=pd.concat([f.High-f.Low,(f.High-close.shift()).abs(),(f.Low-close.shift()).abs()],axis=1).max(axis=1).rolling(14).mean().iloc[-1]
    if not math.isfinite(atr) or atr<=0:raise ValueError('Insufficient true-range variation')
    recent=f.iloc[-20:];span=float(recent.High.max()-recent.Low.min())
    efficiency=abs(float(close.iloc[-1]-close.iloc[-20]))/max(float(close.diff().abs().iloc[-19:].sum()),1e-12)
    overlap=np.maximum(0,np.minimum(recent.High.to_numpy()[1:],recent.High.to_numpy()[:-1])-np.maximum(recent.Low.to_numpy()[1:],recent.Low.to_numpy()[:-1]))
    denom=np.maximum((recent.High-recent.Low).to_numpy()[1:],1e-12)
    overlapping=float(np.mean(overlap/denom))
    slope=float(ema.iloc[-1]-ema.iloc[-6])/atr
    bull=float((recent.Close>ema.iloc[-20:]).mean());bear=1-bull
    regime='uptrend' if slope>.25 and bull>=.65 and efficiency>.3 else 'downtrend' if slope<-.25 and bear>=.65 and efficiency>.3 else 'range' if efficiency<=.35 and overlapping>=.45 else 'mixed'
    last=f.iloc[-3:];body=(last.Close-last.Open).abs()/(last.High-last.Low).replace(0,np.nan)
    climax=bool((body>=.6).all() and ((last.Close>last.Open).all() or (last.Close<last.Open).all()) and abs(float(close.iloc[-1]-ema.iloc[-1]))>=2*atr)
    return dict(atr=float(atr),ema20=float(ema.iloc[-1]),slope=slope,regime=regime,efficiency=float(efficiency),overlap=overlapping,span=span,climax=climax)


def detect(bars,c,external=None):
    """Raw patterns at the LAST closed signal candle. No trigger assumed."""
    f=validate(bars).tail(120);external=external or {};pre=f.iloc[:-1];b=f.iloc[-1];s=stats(pre);a=s['atr']
    high=pivots(pre,'high');low=pivots(pre,'low');n=len(f)-1;found=[]
    def strong(sign):
        span=float(b.High-b.Low)
        return span>0 and sign*(b.Close-b.Open)>=c['signal_body']*span and ((b.High-b.Close) if sign>0 else (b.Close-b.Low))<=c['close_edge']*span
    def put(k,sign,stop,target,reason,**more):
        if k in c['setups'] and math.isfinite(float(target)):
            found.append(dict(setup=k,name=NAMES[k],side='bull' if sign>0 else 'bear',sign=sign,structural_stop=float(stop),structural_target=float(target),reason=reason,**more))
    # 1. Declining confirmed highs, countertrend line break, retest of first low.
    if strong(1):
        for li,level in reversed(low[-3:]):
            hs=[x for x in high if x[0]<li]
            if len(hs)<2 or hs[-1][1]>=hs[-2][1] or n-li<4:continue
            (i,h1),(j,h2)=hs[-2:];slope=(h2-h1)/(j-i)
            breaks=[t for t in range(li+1,n-1) if pre.Close.iloc[t]>h2+slope*(t-j) and pre.Close.iloc[t]-level>=a]
            if breaks and abs(float(b.Low)-level)<=.75*a:
                target=float(pre.High.iloc[breaks[0]:].max())
                put(1,1,min(float(b.Low),float(pre.Low.iloc[-2:].min())),target,'Downtrend line broken, then prior-low retest with strong bull close',retest=level)
                break
    # 2. Mature trend -> overlapping pause -> failed breakout -> bear signal.
    pause=pre.iloc[-8:-1];poke=pre.iloc[-1];older=pre.iloc[:-8]
    if strong(-1) and len(older)>=40:
        os=stats(older);width=float(pause.High.max()-pause.Low.min());top=float(pause.High.max())
        if os['regime']=='uptrend' and older.Close.iloc[-1]-older.Close.iloc[-20]>=2*a and width<=3*a and float((pause.Close<pause.Open).mean())>=.28 and poke.High>top and b.Close<top:
            put(2,-1,max(float(poke.High),float(b.High)),top-2*width,'Mature rising trend, compact two-sided pause and failed upside break')
    # 3. Strong range/prior-high breakout; follow-through is a future trigger.
    box=pre.iloc[-20:];top=float(box.High.max());bottom=float(box.Low.min())
    if strong(1) and b.Close>top and b.High-b.Low>=1.2*a:
        put(3,1,min(top-.1*a,float(b.Low)),top+(top-bottom),'Strong close beyond prior 20-bar high; range-height projection')
    # 4. First countertrend attempt fails, then second pullback signal. Mirrored.
    for sign in (1,-1):
        if not strong(sign):continue
        hh=pre.High.to_numpy()*sign if sign>0 else -pre.Low.to_numpy();ll=pre.Low.to_numpy()*sign if sign>0 else -pre.High.to_numpy();cc=pre.Close.to_numpy()*sign
        anchor=len(pre)-20+int(np.argmax(hh[-20:]));left=pre.iloc[:anchor+1]
        if len(left)<30 or not 4<=n-anchor<=15:continue
        st=stats(left)
        if (st['regime']!='uptrend' if sign>0 else st['regime']!='downtrend'):continue
        h1=next((i for i in range(anchor+2,len(pre)-1) if hh[i]>hh[i-1]),None)
        oriented_low=float(b.Low) if sign>0 else -float(b.High)
        if h1 is not None and min(ll[h1+1:])<min(ll[anchor+1:h1+1]) and oriented_low<=min(ll[h1+1:])+.35*a:
            stop=min(float(min(ll[anchor+1:])),oriented_low)
            put(4,sign,sign*stop,sign*(hh[anchor]+.5*(hh[anchor]-stop)),'First pullback rally attempt failed; second pullback signal',variant='High 2' if sign>0 else 'Low 2')
    # 5. Three ascending pushes, rising intervening lows, narrowing advances.
    if strong(-1) and len(high)>=2:
        (i,x),(j,y)=high[-2:];z=max(float(b.High),float(pre.High.iloc[-1]));between=pre.iloc[i:j+1]
        after=pre.iloc[j+1:]
        if n-j>=2 and n-i>=8 and y>x and z>y and z-y<=1.25*(y-x) and len(after) and after.Low.min()>between.Low.min():
            base=float(min(between.Low.min(),after.Low.min()))
            put(5,-1,z,z-2*(z-base),'Third rising push with smaller advance and strong bear rejection')
    # 6. Broad rising channel; buy its lower parallel edge, not its middle.
    if strong(1) and len(high)>=2 and len(low)>=2:
        (i,x),(j,y)=low[-2:];(u,v),(w,z)=high[-2:]
        if y>x and z>v and j>i and w>u:
            sl=(y-x)/(j-i);sh=(z-v)/(w-u);lower=y+sl*(n-j);upper=z+sh*(n-w)
            if upper-lower>=a and abs(sl-sh)<=.5*max(sl,sh) and lower-.5*a<=b.Low<=lower+.35*a and b.Close<upper:
                put(6,1,min(float(b.Low),lower-.2*a),upper,'Parallel rising swings; strong bull signal at lower channel edge',channel_low=lower,channel_high=upper)
    # 7. Bear leg >=2 ATR, rebound 25–75%, failure -> equal second leg.
    if strong(-1) and low and high:
        li,lp=low[-1];before=[x for x in high if x[0]<li];after=[x for x in high if x[0]>li]
        if before and after:
            hi,hp=before[-1];ri,rp=after[-1];leg=hp-lp
            if leg>=2*a and .25<=(rp-lp)/leg<=.75 and b.Close<pre.Close.iloc[-1]:
                put(7,-1,max(rp,float(b.High)),rp-leg,'Bear impulse, partial rebound and renewed selling; equal-leg projection',first_leg=leg)
    # 8. Overlapping range, failed support break, close in lower range half.
    if strong(1) and s['efficiency']<=.35 and s['overlap']>=.45 and top-bottom>=2*a and b.Low<bottom and bottom<b.Close<=(top+bottom)/2:
        put(8,1,float(b.Low),top-.1*a,'Range-edge sweep and bull close back inside; middle-of-range excluded')
    # 9. US equity regular opening window, explicitly supplied prior-day high.
    local=f.index.tz_convert('America/New_York');last=local[-1];minutes=last.hour*60+last.minute-570
    pdh=external.get('prior_high')
    if strong(-1) and c['timeframe'] in ('2m','5m','15m') and c['session']=='regular' and 0<minutes<=90 and pdh:
        today=f.loc[local.date==last.date()];morning_high=float(today.High.max());opening=float(today.Open.iloc[0])
        if b.High>=pdh and b.Close<pdh and morning_high-opening>=.5*a:
            put(9,-1,morning_high,opening-(morning_high-opening),'First-90-minute run to prior-day high rejected',window_end=last.normalize().replace(hour=11).isoformat())
    # 10. Previous confirmed high breaks, then retest bull signal.
    if strong(1):
        for i,level in reversed(high[-6:]):
            if not 4<=n-i<=35:continue
            breaks=[t for t in range(i+1,n-1) if pre.Close.iloc[t]>level and pre.Close.iloc[t-1]<=level]
            if breaks and level-.35*a<=b.Low<=level+.35*a and b.Close>level:
                impulse=float(pre.High.iloc[breaks[0]:].max()-pre.Low.iloc[max(i-2,0):breaks[0]+1].min())
                target=float(b.Low)+impulse
                put(10,1,float(b.Low),target,'Confirmed prior high broken, retested and reclaimed; project preceding impulse',magnet=level)
                break
    # 11. Reuse the application's actual StrongCandle test, not body size.
    if 11 in c['setups']:
        from ..strong_signal import current
        reading=dict(strong=False,state=bars.attrs['strong_history_status']) if bars.attrs.get('strong_history_status') else current(bars)
        s['strong_candle']=reading
        if reading['strong']:
            cutoff=f.index[-1]-pd.Timedelta(days=c['level_lookback_days'])
            sign=1 if reading['change_pct']>0 else -1
            full=bars.iloc[:-1]
            choices=pivots(full,'high' if sign>0 else 'low')
            recent=[(i,level) for i,level in choices if full.index[i]>=cutoff]
            if recent:
                i,level=recent[-1];old_close=float(pre.Close.iloc[-1])
                if sign*(old_close-level)<=0 and sign*(float(b.Close)-level)>0:
                    opposite=pivots(full,'low' if sign>0 else 'high')
                    origin=opposite[-1][1] if opposite else (float(box.Low.min()) if sign>0 else float(box.High.max()))
                    span=sign*(level-origin)
                    if span>0:
                        stop=min(float(b.Low),level-.1*a) if sign>0 else max(float(b.High),level+.1*a)
                        put(11,sign,stop,level+sign*span,
                            'App StrongCandle closes through the most recent confirmed swing '+('high' if sign>0 else 'low'),
                            broken_level=level,level_time=full.index[i].isoformat(),lookback_days=c['level_lookback_days'],strong_candle=reading)
    return found,dict(s,ema20_current=float(f.Close.ewm(span=20,adjust=False).mean().iloc[-1]))


def gamma_read(raw,now,c):
    out=dict(regime='unknown',qualified=False,note='GEX unavailable; not assumed neutral',levels=[])
    if not raw:return out
    try:
        from datetime import date
        at=pd.Timestamp(raw['asof']);age=(pd.Timestamp(now)-at).total_seconds();net=float(raw['net']);gross=float(raw['gross']);expiry=date.fromisoformat(raw['expiry'])
        if at.tzinfo is None or not 0<=age<=120 or gross<=0 or not np.isfinite([net,gross]).all() or abs(net)>gross*1.001 or raw.get('quality')!='OK' or expiry<pd.Timestamp(now).tz_convert('America/New_York').date():raise ValueError()
    except (ValueError,KeyError,TypeError):return dict(out,note='GEX stale, partial or unverified; filter cannot qualify')
    pct=net/gross*100
    out.update(regime='positive' if pct>c['gex_neutral_pct'] else 'negative' if pct<-c['gex_neutral_pct'] else 'neutral',qualified=True,net=net,pct=pct,asof=at.isoformat(),expiry=raw['expiry'],note='+calls/−puts exposure scenario; not observed dealer inventory')
    for name in ('call_wall','put_wall','flip'):
        try:
            x=float(raw.get(name))
            if math.isfinite(x) and x>0:out[name]=x;out['levels'].append(dict(name=name,price=x))
        except (TypeError,ValueError):pass
    return out


def gamma_fit(pattern,g,entry,atr):
    k=pattern['setup'];sign=pattern['sign'];regime=g['regime']
    near=lambda name: name in g and abs(entry-g[name])<=.75*atr
    flip_hold='flip' in g and sign*(entry-g['flip'])>=0
    if not g['qualified']:return 'unknown'
    call_rejection=near('call_wall') and entry<=g['call_wall']
    contained='put_wall' in g and 'call_wall' in g and g['put_wall']<=entry<=g['call_wall']
    good=(regime=='positive' and call_rejection if k in (2,5) else regime=='positive' if k==6 else regime=='positive' and contained if k==8 else regime=='negative' if k in (3,7,11) else
          near('flip') and flip_hold if k==4 else near('put_wall') and flip_hold if k==1 else call_rejection if k==9 else any(near(x) for x in ('call_wall','put_wall','flip')))
    if good:return 'supportive'
    return 'adverse' if regime in ('positive','negative') else 'neutral'


def plan(pattern,bars,c,context,gamma=None,htf=None,volume=None,extra_levels=None):
    p=deepcopy(pattern);sign=p['sign'];b=bars.iloc[-1];a=context['atr'];tick=c['min_tick'];buffer=max(tick,c['buffer_atr']*a)
    def rounded(value,up):return round((math.ceil(value/tick-1e-9) if up else math.floor(value/tick+1e-9))*tick,8)
    entry=rounded(float(b.High)+buffer if sign>0 else float(b.Low)-buffer,sign>0)
    stop=rounded(p['structural_stop']-sign*buffer,sign<0);risk=sign*(entry-stop);target=rounded(p['structural_target'],sign<0)
    reasons=[];g=gamma or dict(regime='unknown',qualified=False,levels=[])
    levels=list(extra_levels or [])+g.get('levels',[])
    ahead=sorted([v for v in levels if sign*(v['price']-entry)>0],key=lambda x:sign*(x['price']-entry))
    t1=entry+sign*risk
    if ahead and 0<sign*(ahead[0]['price']-entry)<risk:t1=ahead[0]['price']
    t1=rounded(t1,sign<0);rr=sign*(target-entry)/risk if risk>0 else 0
    blended=.5*(sign*(t1-entry)/risk+rr) if risk>0 else 0
    if risk<=0 or sign*(target-t1)<=0 or blended<c['min_rr']:reasons.append('Structural target/nearest magnet offers insufficient blended reward/risk')
    fit=gamma_fit(p,g,entry,a)
    if c['gex_mode']=='strict' and fit!='supportive':reasons.append('Strict GEX agreement unavailable or not supportive')
    if c['htf']!='off' and htf!=('uptrend' if sign>0 else 'downtrend'):reasons.append('Higher timeframe is not aligned')
    if c['volume_ratio'] and (volume is None or volume<c['volume_ratio']):reasons.append('Signal volume missing or below configured relative-volume threshold')
    units=math.floor(min(c['account']*c['risk_pct']/100/risk,c['account']/entry)) if c['account'] and risk>0 else None
    if units==0:reasons.append('Risk budget cannot cover one reference underlying share')
    p.update(status='Blocked' if reasons else 'Setup',blocked=reasons,entry=entry,stop=stop,target1=t1,target2=target,
        risk_per_unit=risk,rr=round(rr,3),blended_rr=round(blended,3),gamma_fit=fit,gamma=g,
        signal_time=bars.index[-1].isoformat(),timeframe=c['timeframe'],regime=context['regime'],
        signal_volume_ratio=volume,htf_regime=htf,remaining=1.,realized_r=0.,held=0,units=units)
    p['id']=hashlib.sha256(json.dumps([VERSION,p['setup'],p['side'],p['signal_time'],entry,stop,target],sort_keys=True).encode()).hexdigest()[:24]
    return p


def advance(active,bar,stamp,c):
    """Conservative OHLC paper lifecycle. Never infer favorable intrabar order."""
    p=deepcopy(active);events=[];sign=p['sign'];o,h,l,close=[float(bar[k]) for k in ('Open','High','Low','Close')]
    def emit(stage,**details):events.append(dict(p,stage=stage,event_time=stamp,**details))
    stop_hit=l<=p['stop'] if sign>0 else h>=p['stop']
    if p['status']=='Pending':
        trigger=h>=p['entry'] if sign>0 else l<=p['entry']
        if p['setup']==9 and pd.Timestamp(stamp)>pd.Timestamp(p['window_end']):
            p['status']='Cancelled';emit('Cancelled',exit_reason='Opening window expired');return p,events
        if sign*(o-p['stop'])<=0 or not trigger:
            p['status']='Cancelled';emit('Cancelled',exit_reason='Signal invalidated or next bar did not trigger');return p,events
        fill=max(o,p['entry']) if sign>0 else min(o,p['entry']);r=sign*(fill-p['stop'])
        blended=.5*sign*(p['target1']+p['target2']-2*fill)/r if r>0 else 0
        if blended<c['min_rr'] or sign*(p['target1']-fill)<=0:
            p['status']='Cancelled';emit('Cancelled',exit_reason='Gap entry destroys planned reward/risk');return p,events
        p.update(status='Active',fill=fill,risk_per_unit=r,entry_time=stamp)
        p['units']=math.floor(min(c['account']*c['risk_pct']/100/r,c['account']/fill)) if c['account'] else None
        if p['units']==0:
            p['status']='Cancelled';emit('Cancelled',exit_reason='Risk budget cannot cover gap entry');return p,events
        emit('Entry',note='Trigger observed within completed candle; fill is an OHLC estimate')
    if p['status']!='Active':return p,events
    p['held']+=1;r=p['risk_per_unit'];fill=p['fill']
    hit1=h>=p['target1'] if sign>0 else l<=p['target1'];hit2=h>=p['target2'] if sign>0 else l<=p['target2']
    if stop_hit:
        price=min(o,p['stop']) if sign>0 else max(o,p['stop'])
        p['realized_r']+=p['remaining']*sign*(price-fill)/r;p['remaining']=0;p['status']='Exited'
        emit('Exit',exit_price=price,exit_reason='Structural stop',ambiguous=bool(hit1 or any(e['stage']=='Entry' for e in events)),note='Stop-first assumption when order within the candle is unknown')
    else:
        if hit1 and p['remaining']==1:
            p['realized_r']+=.5*sign*(p['target1']-fill)/r;p['remaining']=.5
            emit('Scale out',exit_price=p['target1'],exit_reason='Target 1; 50% paper scale-out; original stop retained')
        if hit2:
            p['realized_r']+=p['remaining']*sign*(p['target2']-fill)/r;p['remaining']=0;p['status']='Exited'
            emit('Exit',exit_price=p['target2'],exit_reason='Target 2')
        elif p['held']>=c['max_hold']:
            p['realized_r']+=p['remaining']*sign*(close-fill)/r;p['remaining']=0;p['status']='Exited'
            emit('Exit',exit_price=close,exit_reason='Maximum holding bars')
    return p,events


def analyze(bars,c,previous=None,gamma=None,htf=None,external=None,volume=None,can_arm=True):
    f=validate(bars);previous=previous or {};last=f.index[-1].isoformat();events=[];active=deepcopy(previous.get('plan'))
    prior=previous.get('bar_close')
    if prior and pd.Timestamp(prior)>f.index[-1]:raise ValueError('History moved backwards')
    if prior and len(f.loc[f.index>pd.Timestamp(prior)]) and pd.Timestamp(prior) not in f.index:raise ValueError('Cannot reconcile active plan: previous candle missing from fetched history')
    if active and active['status'] in ('Pending','Active') and prior:
        for at,bar in f.loc[f.index>pd.Timestamp(prior)].iterrows():
            active,new=advance(active,bar,at.isoformat(),c);events.extend(new)
            if active['status'] in ('Cancelled','Exited'):break
    patterns,context=detect(f,c,external)
    levels=[dict(name=k,price=float(v)) for k,v in (external or {}).items() if k in ('prior_high','prior_low','ema5','ema60') and v is not None]
    matches=[plan(p,f,c,context,gamma,htf,volume,levels) for p in patterns]
    if can_arm and (not active or active['status'] in ('Cancelled','Exited')):
        ready=[p for p in matches if p['status']=='Setup']
        if ready:
            active=deepcopy(ready[0]);active['status']='Pending';events.append(dict(active,stage='Setup',event_time=last))
    return dict(bar_close=last,context=context,matches=matches,plan=active,events=events,
        chart=[dict(time=t.isoformat(),open=float(r.Open),high=float(r.High),low=float(r.Low),close=float(r.Close)) for t,r in f.tail(40).iterrows()],engine_version=VERSION)
