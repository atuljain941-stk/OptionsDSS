"""Shared list-based indicator primitives; preserve existing seed conventions."""
def ema(arr, n):
    k = 2/(n+1); out = list(arr)
    for i in range(1, len(out)):
        out[i] = arr[i]*k + out[i-1]*(1-k)
    return out

def rsi(C, p=14):
    if len(C) < p+1: return [50.0]*len(C)
    out = [50.0]*len(C); g=l=0.0
    for i in range(1, p+1):
        d = C[i]-C[i-1]
        if d>0: g+=d
        else: l-=d
    ag,al = g/p, l/p
    out[p] = 100 if al==0 else 100-100/(1+ag/al)
    for i in range(p+1, len(C)):
        d = C[i]-C[i-1]
        ag = (ag*(p-1)+max(d,0))/p
        al = (al*(p-1)+max(-d,0))/p
        out[i] = 100 if al==0 else 100-100/(1+ag/al)
    return out

