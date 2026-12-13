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



def macd(closes, fast=12, slow=26, signal=9):
    """Conventional MACD; UAE volatility-adjusted oscillator is distinct."""
    ef, es = ema(closes, fast), ema(closes, slow)
    line = [a-b for a,b in zip(ef,es)]
    sig = ema(line, signal)
    return line, sig, [a-b for a,b in zip(line,sig)]


def atr_ema(highs, lows, closes, period=14, include_first=True):
    """Legacy EMA-smoothed true range, with explicit first-bar convention."""
    if not (len(highs) == len(lows) == len(closes)):
        raise ValueError("OHLC lengths differ")
    tr = [highs[0]-lows[0]] if include_first and len(closes) else []
    tr.extend(max(highs[i]-lows[i], abs(highs[i]-closes[i-1]),
                  abs(lows[i]-closes[i-1])) for i in range(1,len(closes)))
    return ema(tr, period)


def atr_rma_series(high, low, close, period=14):
    """Preserve UAE pandas RMA approximation and first-bar true range."""
    import pandas as pd
    prev = close.shift(1)
    tr = pd.concat([(high-low).abs(), (high-prev).abs(),
                    (low-prev).abs()], axis=1).max(axis=1)
    return tr, tr.ewm(alpha=1.0/max(1,int(period)), adjust=False).mean()
