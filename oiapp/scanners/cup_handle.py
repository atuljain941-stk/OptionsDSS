"""Strength candle, shallow rejection, then close breakout; mirrored bearish."""
import math

def detect(close, high, low, lookback=60, handle_bars=10, handle_max_pct=40, rim_tolerance_pct=3, bearish=False, open_=None):
    if open_ is None: return None
    sign=-1 if bearish else 1
    c=[sign*float(x) for x in close][-lookback:]
    o=[sign*float(x) for x in open_][-lookback:]
    h=[sign*float(x) for x in (low if bearish else high)][-lookback:]
    l=[sign*float(x) for x in (high if bearish else low)][-lookback:]
    n=len(c)
    if n<8 or not all(math.isfinite(x) for x in c+o+h+l): return None
    for i in range(n-3,max(4,n-handle_bars-2)-1,-1):
        body=c[i]-o[i]
        ranges=[h[j]-l[j] for j in range(max(0,i-14),i)]
        avg=sum(ranges)/len(ranges)
        if body<=0 or body<avg or body<.65*(h[i]-l[i]): continue
        floor=c[i]-body*handle_max_pct/100
        if min(l[i+1:])<floor: continue
        if any(x>c[i] for x in c[i+1:-1]): continue
        # Rejection candle closes within the top 20% of strength body.
        pins=[j for j in range(i+1,n-1) if c[i]-.2*body<=c[j]<=c[i] and min(o[j],c[j])-l[j]>=max(abs(c[j]-o[j]),h[j]-max(o[j],c[j])) and min(o[j],c[j])>l[j]]
        breakout=bool(pins and c[-1]>c[i] and c[-2]<=c[i])
        j=n-1
        current_pin=c[i]-.2*body<=c[j]<=c[i] and min(o[j],c[j])-l[j]>=max(abs(c[j]-o[j]),h[j]-max(o[j],c[j])) and min(o[j],c[j])>l[j]
        ready=not breakout and c[i]-.2*body<=c[-1]<=c[i] and (bool(pins) or current_pin)
        if breakout or ready:
            return dict(detected=True,breakout=breakout,stage="breakout" if breakout else "developing",trigger=sign*c[i],handle_level=sign*min(l[i+1:]),strength_open=sign*o[i],strength_close=sign*c[i],handle_depth_pct=100*(c[i]-min(l[i+1:]))/body)
    return {"detected":False}
