"""Trend continuation evidence, not a calibrated probability."""
from .delta_flow import number

def respect(close,high,low,ema,atr,direction,lookback=20,tolerance=.3,bounce=.5,horizon=3):
    tests=wins=0
    i=max(1,len(close)-lookback)
    while i+horizon<len(close):
        a=number(atr.iloc[i]); e=number(ema.iloc[i])
        if a and e and low.iloc[i]<=e+tolerance*a and high.iloc[i]>=e-tolerance*a and direction*(close.iloc[i-1]-ema.iloc[i-1])>0:
            tests+=1
            future=close.iloc[i:i+horizon+1]
            if direction*(close.iloc[i]-e)>=0 and max(direction*(future-e))>=bounce*a and min(direction*(future-e))>=-tolerance*a:
                wins+=1
            i+=horizon+1
        else:i+=1
    return tests,wins,wins/tests if tests else 0

def technical(df,tf,cfg):
    from ..scanners.scanner_builder import _prepare_snapshot,_atr_series
    if df is None or len(df)<(515 if cfg["use_rsi"] else 250):return None
    s=_prepare_snapshot(df,None,tf)["series"]
    a=_atr_series(s["high"],s["low"],s["close"],14)
    p,e,f,r,v=[number(x.iloc[-1]) for x in (s["close"],s["ema13"],s["ema50"],s["rsi_diff_90"],a)]
    if None in (p,e,f,v) or v<=0 or e==f:return None
    d=1 if e>f else -1
    gap=d*(e-f)/v; stretch=d*(p-e)/v
    tests,wins,rate=respect(s["close"],s["high"],s["low"],s["ema13"],a,d,cfg["lookback"],cfg["tolerance"],cfg["bounce"])
    checks={"gap":cfg["gap_min"]<=gap<=cfg["gap_max"],"stretch":-cfg["tolerance"]<=stretch<=cfg["stretch_max"],
        "slope":d*(e-s["ema13"].iloc[-4])>0 and d*(f-s["ema50"].iloc[-4])>0,
        "rsi":not cfg["use_rsi"] or (r is not None and cfg["rsi_min"]<=d*r<=cfg["rsi_max"]),
        "respect":tests>=cfg["touches"] and rate>=cfg["respect"]}
    return dict(bias=("bullish" if d==1 else "bearish") if all(checks.values()) else None,spot=p,ema13=e,ema50=f,rsidiff90=r,atr=v,stretch=(p-e)/v,ema_gap=(e-f)/v,bar=str(df.index[-1]),tests=tests,wins=wins,respect=rate,checks=checks)

def targets(rows,spot,atr,bias,room=1.5):
    d=1 if bias=="bullish" else -1
    candidates={}
    for field in ("oi","gamma","dex"):
        valid=[r for r in rows if r.get(field) is not None and r[field]>0]
        if not valid:continue
        peak=max(r[field] for r in valid)
        for r in valid:
            if d*(r["strike"]-spot)>0 and r[field]>=.5*peak:
                candidates.setdefault(r["strike"],set()).add(field)
    levels=sorted(candidates,key=lambda k:d*(k-spot))
    if not levels:return None
    k=levels[0]
    return dict(wall=k,room_atr=abs(k-spot)/atr,passes=abs(k-spot)>=room*atr,evidence=sorted(candidates[k]),next_wall=levels[1] if len(levels)>1 else None)
