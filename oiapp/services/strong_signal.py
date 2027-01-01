"""Shared series behind Scanner Builder StrongCandle; legacy math preserved."""
import math
import pandas as pd


def frames(close,high,low,volume):
    close_s=pd.to_numeric(close,errors='coerce');high_s=pd.to_numeric(high,errors='coerce')
    low_s=pd.to_numeric(low,errors='coerce');volume_s=pd.to_numeric(volume,errors='coerce')
    change_pct=close_s.pct_change()*100.0
    abs_change=change_pct.abs();abs_change_ema=abs_change.ewm(span=60,adjust=False).mean()
    vol_ema=volume_s.ewm(span=20,adjust=False).mean();vol_ema=vol_ema.mask(vol_ema==0)
    rel_volume=volume_s/vol_ema;score=abs_change*rel_volume
    return dict(close=close_s,high=high_s,low=low_s,volume=volume_s,change_pct=change_pct,
        abs_change=abs_change,abs_change_ema=abs_change_ema,rel_volume=rel_volume,
        strong_score=score,strong_score_ema=score.ewm(span=60,adjust=False).mean())


def current(bars):
    if 'Volume' not in bars or len(bars)<60:return dict(strong=False,state='StrongCandle unavailable: volume/history missing')
    f=frames(bars.Close,bars.High,bars.Low,bars.Volume)
    ac,base,rv,change=(f[k].iloc[-1] for k in ('abs_change','abs_change_ema','rel_volume','change_pct'))
    try:valid=all(math.isfinite(float(v)) for v in (ac,base,rv,change))
    except (TypeError,ValueError):valid=False
    if not valid:return dict(strong=False,state='StrongCandle unavailable: volume/baseline unknown')
    strong=bool(ac>=base*2 and rv>1)
    return dict(strong=strong,state='StrongCandle confirmed' if strong else 'StrongCandle threshold not met',
        change_pct=float(change),baseline_pct=float(base),move_multiple=float(ac/base) if base>0 else None,volume_ratio=float(rv))
