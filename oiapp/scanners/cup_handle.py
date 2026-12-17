"""Price-only cup/handle geometry, mirrored for bearish patterns."""
import math

def detect(close, high, low, lookback=60, handle_bars=10, handle_max_pct=35, rim_tolerance_pct=3, bearish=False):
    sign=-1 if bearish else 1
    c=[sign*float(x) for x in close][-lookback:]
    h=[sign*float(x) for x in (low if bearish else high)][-lookback:]
    l=[sign*float(x) for x in (high if bearish else low)][-lookback:]
    n=len(c)
    if n<20 or not all(math.isfinite(x) for x in c+h+l): return None
    tr=[max(h[i]-l[i],abs(h[i]-c[i-1]),abs(l[i]-c[i-1])) for i in range(1,n)]
    atr=sum(tr[-14:])/min(14,len(tr))
    if atr<=0: return None
    best=None
    for right in range(max(12,n-handle_bars-2),n-2):
        if h[right]<max(h[right-2:right+1]) or h[right]<h[right+1]: continue
        for left in range(max(0,right-lookback+1),right-10):
            if left and h[left]<h[left-1]: continue
            if h[left]<h[left+1]: continue
            bottom=min(range(left+2,right-1),key=lambda i:l[i])
            span=right-left
            if not .23<=(bottom-left)/span<=.77: continue
            depth=min(h[left],h[right])-l[bottom]
            if depth<3*atr: continue
            tolerance=min(abs(h[left])*rim_tolerance_pct/100,max(1.5*atr,.18*depth))
            if abs(h[left]-h[right])>tolerance: continue
            # Require time spent near the bottom, not a one-bar V.
            if sum(x<=l[bottom]+.35*depth for x in c[left:right+1])<max(3,span*.2): continue
            handle=min(l[right+1:n-1])
            pull=h[right]-handle
            if not .08*depth<=pull<=handle_max_pct/100*depth: continue
            if handle<l[bottom]+.55*depth: continue
            rim=max(h[left],h[right])
            if max(c[right+1:n-1])>rim+.1*atr: continue
            breakout=c[-1]>rim+.05*atr and c[-2]<=rim+.05*atr
            ready=not breakout and rim-.4*depth<=c[-1]<=rim+.05*atr and c[-1]>handle+.25*pull
            if not (breakout or ready): continue
            quality=round(100*(.4*(1-abs(h[left]-h[right])/max(tolerance,1e-12))+.3*(1-abs((bottom-left)/span-.5)*2)+.3*(1-pull/depth)))
            item=dict(detected=True,breakout=breakout,stage="breakout" if breakout else "developing",left_rim=sign*h[left],right_rim=sign*h[right],cup_bottom=sign*l[bottom],handle_level=sign*handle,trigger=sign*rim,target=sign*(rim+depth),cup_depth_pct=100*depth/abs(h[left]) if h[left] else None,handle_depth_pct=100*pull/depth,quality=quality)
            if best is None or (breakout,quality)>(best["breakout"],best["quality"]): best=item
    return best or {"detected":False}
