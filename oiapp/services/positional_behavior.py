"""Experimental positional behavior features; no network or trade execution."""
from statistics import mean,median
from math import log,sqrt
from .delta_flow import number

VERSION="spr-i-v1"

def features(rows):
    if len(rows)<65:return None
    values=[tuple(number(v) for v in r[1:]) for r in rows]
    if any(None in r or r[0]<=0 or r[1]<=0 or r[2]<=0 or r[1]<r[2] or r[3]<0 for r in values):return None
    c,h,l,v=map(list,zip(*values))
    def ema(n):
        a=c[0]
        for x in c[1:]:a+=(x-a)*2/(n+1)
        return a
    tr=[max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])) for i in range(1,len(c))]
    atr=mean(tr[-14:])
    if atr<=0:return None
    old=median(tr[-60:-10])
    compression=mean(tr[-10:])/old if old>0 else None
    upper=max(h[-21:-1]);lower=min(l[-21:-1])
    efficiency=abs(c[-1]-c[-21])/max(sum(abs(b-a) for a,b in zip(c[-21:-1],c[-20:])),1e-12)
    e13,e50=ema(13),ema(50)
    trend=(e13-e50)/atr
    volume_ratio=v[-1]/mean(v[-21:-1]) if mean(v[-21:-1])>0 else None
    returns=[log(b/a) for a,b in zip(c[-21:-1],c[-20:])]
    rv=sqrt(mean([x*x for x in returns])*252)
    return dict(day=rows[-1][0],spot=c[-1],atr=atr,compression=compression,trend_atr=trend,
        ema13=e13,ema50=e50,lower=lower,upper=upper,efficiency=efficiency,volume_ratio=volume_ratio,
        realized_vol=rv,ret5=c[-1]/c[-6]-1,ret20=c[-1]/c[-21]-1,prior_ret5=c[-6]/c[-11]-1)

def classify(f,market=None,sector=None):
    if not f:return {"state":"insufficient data","strategies":[]}
    spot,lo,hi=f["spot"],f["lower"],f["upper"]
    compressed=f["compression"] is not None and f["compression"]<.8
    expansion=f["volume_ratio"] is not None and f["volume_ratio"]>=1.3
    direction=1 if f["trend_atr"]>.5 else -1 if f["trend_atr"]<-.5 else 0
    if spot>hi and expansion:state,strategies="bullish expansion",["bull call debit spread","long call"]
    elif spot<lo and expansion:state,strategies="bearish expansion",["bear put debit spread","long put"]
    elif compressed and (spot-lo<.5*f["atr"] or hi-spot<.5*f["atr"]):state,strategies="compression near boundary",["expansion watch"]
    elif lo<spot<hi and f["efficiency"]<.3 and abs(f["trend_atr"])<1:
        state,strategies="range candidate",["iron condor","calendar","iron butterfly"]
    elif direction>0:state,strategies="controlled bullish candidate",["bull put spread","bullish diagonal"]
    elif direction<0:state,strategies="controlled bearish candidate",["bear call spread","bearish diagonal"]
    else:state,strategies="mixed",[]
    def relative(b):
        if not b or b["day"]!=f["day"]:return None
        return {"rs20":f["ret20"]-b["ret20"],"acceleration":(f["ret5"]-f["prior_ret5"])-(b["ret5"]-b["prior_ret5"])}
    return dict(state=state,strategies=strategies,market_relative=relative(market),sector_relative=relative(sector),
        status="Watch" if strategies else "No trade",qualification="OI, event risk, option pricing and liquidity not yet validated",features=f,version=VERSION)
