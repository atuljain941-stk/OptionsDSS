"""Price-only impulse/pullback/CISD. All inputs are completed OHLCV bars."""
import math
import pandas as pd

VERSION = "impulse-cisd-v1"
DEFAULTS = dict(impulse_tfs=["1d","1w"], entry_tfs=["1h","4h"], direction="both",
                min_atr=2.0, efficiency=.65, min_retrace=.25, max_retrace=.65,
                min_rr=1.0, volume_required=False, volume_ratio=1.2,
                max_age=3, impulse_lookback=8)

def config(body):
    c={**DEFAULTS,**{k:v for k,v in body.items() if k in DEFAULTS}}
    for key,allowed in (("impulse_tfs",("1d","1w")),("entry_tfs",("1h","4h"))):
        if not isinstance(c[key],list) or not c[key] or any(v not in allowed for v in c[key]):
            raise ValueError("Invalid "+key)
        c[key]=list(dict.fromkeys(c[key]))
    if c["direction"] not in ("both","bullish","bearish"):raise ValueError("Invalid direction")
    for k in ("min_atr","efficiency","min_retrace","max_retrace","min_rr","volume_ratio"):
        c[k]=float(c[k])
        if not math.isfinite(c[k]):raise ValueError("Invalid "+k)
    for k in ("max_age","impulse_lookback"):c[k]=int(c[k])
    if not (0<c["min_atr"]<=10 and 0<c["efficiency"]<=1 and
            0<c["min_retrace"]<c["max_retrace"]<1 and 0<=c["min_rr"]<=10 and
            0<c["volume_ratio"]<=10 and 0<=c["max_age"]<=20 and 1<=c["impulse_lookback"]<=20):
        raise ValueError("Invalid impulse thresholds")
    c["volume_required"]=c["volume_required"] is True
    return c

def valid(frame):
    if frame is None or frame.empty:return False
    a=frame[["Open","High","Low","Close"]]
    return bool(a.notna().all().all() and (a>0).all().all() and
                (a.High>=a[["Open","Close","Low"]].max(axis=1)).all() and
                (a.Low<=a[["Open","Close","High"]].min(axis=1)).all() and
                not frame.index.has_duplicates and frame.index.is_monotonic_increasing)

def volume_ratio(frame, i, n=20):
    if "Volume" not in frame or i<5:return None
    prev=frame.Volume.iloc[max(0,i-n):i]
    if isinstance(frame.index,pd.DatetimeIndex) and frame.index.tz is not None:
        # Compare the same regular-session slot (including short final bars).
        idx=frame.index.tz_convert("America/New_York");stamp=idx[i]
        mask=(idx[:i].hour==stamp.hour)&(idx[:i].minute==stamp.minute)
        prev=frame.Volume.iloc[:i].loc[mask].tail(n)
    if len(prev)<5 or prev.isna().any() or (prev<=0).any():return None
    v=float(frame.Volume.iloc[i]);base=float(prev.mean())
    return v/base if math.isfinite(v) and v>0 and base>0 else None

def impulses(frame,tf,c):
    """Find latest qualifying impulse per direction, ATR measured before it.
    Require directional extreme at end; later HTF bars must not invalidate it.
    """
    if not valid(frame) or len(frame)<25:return []
    prev=frame.Close.shift()
    tr=pd.concat([frame.High-frame.Low,(frame.High-prev).abs(),(frame.Low-prev).abs()],axis=1).max(axis=1)
    atr=tr.rolling(14,min_periods=14).mean()
    out=[]
    for side in ("bullish","bearish"):
        if c["direction"] not in ("both",side):continue
        sign=1 if side=="bullish" else -1
        found=None
        for end in range(len(frame)-1,max(23,len(frame)-1-c["impulse_lookback"]),-1):
            choices=[]
            for length in range(3,11):
                start=end-length+1
                if start<15:continue
                w=frame.iloc[start:end+1]
                baseline=float(atr.iloc[start-1])
                move=sign*(float(w.Close.iloc[-1])-float(frame.Close.iloc[start-1]))
                path=float(frame.Close.iloc[start-1:end+1].diff().abs().sum())
                if not math.isfinite(baseline) or baseline<=0 or path<=0 or move/baseline<c["min_atr"] or move/path<c["efficiency"]:continue
                low,high=float(w.Low.min()),float(w.High.max())
                if high<=low:continue
                if side=="bullish" and (float(w.High.iloc[-1])!=high or float(w.Low.iloc[0])!=low):continue
                if side=="bearish" and (float(w.Low.iloc[-1])!=low or float(w.High.iloc[0])!=high):continue
                if sign*(float(w.Close.iloc[-1])-float(w.Open.iloc[-1]))<=0:continue
                later=frame.iloc[end+1:]
                if not later.empty:
                    depth=(high-float(later.Low.min()))/(high-low) if sign==1 else (float(later.High.max())-low)/(high-low)
                    if depth>c["max_retrace"] or (float(later.High.max())>=high if sign==1 else float(later.Low.min())<=low):continue
                prior=frame.iloc[max(0,start-5):start]
                broke=float(w.Close.iloc[-1])>float(prior.High.max()) if sign==1 else float(w.Close.iloc[-1])<float(prior.Low.min())
                choices.append(dict(direction=side,impulse_tf=tf,impulse_start=str(w.index[0].date()),
                    impulse_end=str(w.index[-1].date()),low=low,high=high,atr=baseline,
                    impulse_atr=move/baseline,efficiency=move/path,impulse_bars=length,
                    structure_break=bool(broke),impulse_volume=volume_ratio(frame,end)))
            if choices:
                found=max(choices,key=lambda x:(x["impulse_atr"]*x["efficiency"],-x["impulse_bars"]))
                break
        if found:out.append(found)
    return out

def entry_state(imp, bars, tf, c):
    """Replay from impulse completion. A CISD is a close through the FIRST
    open of a contiguous opposing delivery run. Dojis end the run, not the
    level. A new opposing run replaces the unconfirmed level.
    """
    result={**imp,"entry_tf":tf,"stage":"Awaiting pullback","retrace":0.0,
            "level":None,"entry":None,"stop":None,"target":None,"rr":None,
            "trigger_time":None,"volume_ratio":None,"reason":"No completed countertrend delivery"}
    if not valid(bars):
        return {**result,"stage":"Data unavailable","reason":"Missing or invalid completed entry candles"}
    bull=imp["direction"]=="bullish";sign=1 if bull else -1
    high,low=imp["high"],imp["low"];span=high-low
    target=high if bull else low
    # Index is session-aligned UTC bar START. No same-day intraday lookahead.
    dates=pd.DatetimeIndex(bars.index)
    if dates.tz is not None:dates=dates.tz_convert("America/New_York")
    positions=[i for i,d in enumerate(dates) if d.date().isoformat()>imp["impulse_end"]]
    if not positions:return result
    level=None;run=False;extreme=None;run_start=None;signal=None;depth=0
    for i in positions:
        r=bars.iloc[i];o,h,l,p=map(float,(r.Open,r.High,r.Low,r.Close))
        depth=max(depth,(high-l)/span if bull else (h-low)/span)
        result["retrace"]=depth
        if signal:
            hit_stop=l<=signal["stop"] if bull else h>=signal["stop"]
            hit_target=h>=target if bull else l<=target
            if hit_stop or hit_target:
                return {**result,**signal,"stage":"Resolved","outcome":"ambiguous" if hit_stop and hit_target else "stop" if hit_stop else "target","outcome_time":str(bars.index[i]),"reason":"Post-confirmation structural level reached"}
            continue
        if depth>c["max_retrace"]:
            return {**result,"stage":"Invalidated","reason":"Pullback exceeded maximum retracement"}
        if (h>=target if bull else l<=target):
            return {**result,"stage":"Invalidated","reason":"Impulse extreme revisited before entry"}
        if sign*(p-o)<0:
            if not run:level=o;run_start=str(bars.index[i])
            run=True
        else:run=False
        extreme=(l if bull else h) if extreme is None else (min(extreme,l) if bull else max(extreme,h))
        if depth<c["min_retrace"]:continue
        result.update(stage="CISD watch" if level is not None else "Pullback",level=level,reason="Waiting for close through opposing delivery open")
        if level is None or sign*(p-level)<=0 or sign*(p-o)<=0:continue
        # The trigger must cross, not merely remain beyond an old level.
        if i>0 and sign*(float(bars.Close.iloc[i-1])-level)>0:continue
        stop=extreme; risk=sign*(p-stop); reward=sign*(target-p)
        rr=reward/risk if risk>0 and reward>0 else 0.0
        vr=volume_ratio(bars,i)
        signal=dict(level=level,delivery_start=run_start,entry=p,stop=stop,target=target,rr=rr,
                    trigger_time=str(bars.index[i]),volume_ratio=vr,trigger_index=i,
                    retrace=depth)
    if signal:
        age=len(bars)-1-signal["trigger_index"]
        p=float(bars.Close.iloc[-1])
        risk=sign*(p-signal["stop"]);reward=sign*(target-p)
        live_rr=reward/risk if risk>0 and reward>0 else 0.0
        vol_ok=signal["volume_ratio"] is not None and signal["volume_ratio"]>=c["volume_ratio"]
        ready=age<=c["max_age"] and signal["rr"]>=c["min_rr"] and live_rr>=c["min_rr"] and (vol_ok or not c["volume_required"])
        return {**result,**signal,"stage":"Confirmed" if ready else "Confirmed — watch only",
                "age":age,"last_price":p,"current_rr":live_rr,"volume_confirmed":vol_ok,
                "reason":"Completed CISD; price-only qualification" if ready else "Age, reward:risk or optional volume requirement not met"}
    return result
