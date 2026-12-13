"""Completed daily bars only; event baselines exclude the event candle."""
from .mrt_engine import technical

def detect(df, config):
    from ..scanners.scanner_builder import _ema,_rsi,_atr_series
    t=technical(df,"1d",filters=("rsi",))
    if not t or t["rsidiff90"] is None:return None
    c,h,l,o,v=[df[k].astype(float) for k in ("Close","High","Low","Open","Volume")]
    atr=_atr_series(h,l,c,14); e=_ema(c,13); f=_ema(c,50)
    r=_rsi(c,14); diff=r-_ema(r,90)
    look=int(config.get("event_lookback",5))
    if not 1<=look<=20:raise ValueError("Invalid event lookback")
    setups=config.get("setups",["breakout","retest","trend","gap","candle"])
    events=[]
    for i in range(len(df)-look,len(df)):
        a=float(atr.iloc[i-1]); avg=float(v.iloc[i-20:i].mean())
        if a<=0 or avg<=0:continue
        rv=float(v.iloc[i]/avg); span=float(h.iloc[i]-l.iloc[i])
        prev=float(c.iloc[i-1]); opening=float(o.iloc[i]); closing=float(c.iloc[i])
        for sign,bias in ((1,"bullish"),(-1,"bearish")):
            if sign*(diff.iloc[-1]-diff.iloc[i-1])<=0 or sign*(c.iloc[-1]-e.iloc[-1])<=0:continue
            level=float(h.iloc[i-20:i].max() if sign==1 else l.iloc[i-20:i].min())
            boundary=float(l.iloc[i] if sign==1 else h.iloc[i])
            held=sign*(c.iloc[-1]-level)>0
            if sign*(closing-level)>0 and held and rv>=float(config.get("rvol",1.5)):
                retest=i<len(df)-1 and any(abs(float(x)-level)<=.5*a for x in (l if sign==1 else h).iloc[i+1:]) and all(sign*(x-level)>=0 for x in c.iloc[i+1:])
                kind="retest" if retest and "retest" in setups else "breakout"
                if kind in setups:events.append((i,kind,bias,level,rv))
            gap=sign*(opening-prev)
            if "gap" in setups and gap>=max(prev*float(config.get("gap_pct",2))/100,a*float(config.get("gap_atr",.75))) and rv>=float(config.get("rvol",1.5)) and sign*(closing-opening)>=0:
                mid=(opening+prev)/2
                if all(sign*(x-mid)>=0 for x in (l if sign==1 else h).iloc[i:]):events.append((i,"gap",bias,mid,rv))
            if "candle" in setups and span>=a*float(config.get("candle_atr",1.5)) and sign*(closing-opening)>=span*float(config.get("body_pct",70))/100 and rv>=float(config.get("rvol",1.5)) and (h.iloc[i]-closing if sign==1 else closing-l.iloc[i])<=.2*span and sign*(c.iloc[-1]-boundary)>0:
                events.append((i,"candle",bias,boundary,rv))
    if events:
        i,kind,bias,level,rv=max(events,key=lambda x:x[0])
        t.update(bias=bias,setup=kind,event_date=str(df.index[i])[:10],event_rvol=rv,level=level)
    elif "trend" in setups:
        sign=1 if t["rsidiff90"]>0 else -1
        if sign*t["rsidiff90"]<float(config.get("rsi",10)) or sign*t["ema_gap"]<float(config.get("gap",.75)) or not 0<=sign*t["stretch"]<=float(config.get("stretch",1.5)) or sign*(e.iloc[-1]-e.iloc[-6])<=0 or sign*(f.iloc[-1]-f.iloc[-6])<=0:return None
        t.update(bias="bullish" if sign==1 else "bearish",setup="trend",event_date=None,level=t["ema13"])
    else:return None
    return t
