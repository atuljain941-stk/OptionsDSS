"""On-demand MRT foundation; saved evidence is not live dealer inventory."""
from datetime import datetime
from math import isfinite
from .delta_flow import ET, number


def match_stretch(r,x,y,threshold,stretch,gap,filters=("rsi","close","gap"),logic="all"):
    values={"rsi":(r,threshold),"close":(x,stretch),"gap":(y,gap)}
    if not filters or any(k not in values for k in filters) or logic not in ("all","any"):
        raise ValueError("Invalid stretch filters")
    evidence={k:("bullish" if v is not None and v<=-limit else "bearish" if v is not None and v>=limit else None) for k,(v,limit) in values.items()}
    if any(values[k][0] is None for k in filters):
        return None,evidence
    hits=[evidence[k] for k in filters]
    directions={v for v in hits if v}
    bias=next(iter(directions)) if len(directions)==1 and (logic=="any" or all(hits)) else None
    return bias,evidence


def technical(df, tf, threshold=20, stretch=2, gap=1.5, filters=("rsi","close","gap"),logic="all"):
    from ..scanners.scanner_builder import _ema, _rsi, _atr_series
    if df is None or len(df)<(515 if 'rsi' in filters else 250):
        return None
    close=df["Close"].astype(float)
    rsi=_rsi(close,14)
    diff=rsi-_ema(rsi,90) if rsi.notna().sum()>=500 else None
    p,e,f=map(number,(close.iloc[-1],_ema(close,13).iloc[-1],_ema(close,50).iloc[-1]))
    r=number(diff.iloc[-1]) if diff is not None else None
    a=number(_atr_series(df["High"].astype(float),df["Low"].astype(float),close,14).iloc[-1])
    if None in (p,e,f,a) or a<=0:
        return None
    x,y=(p-e)/a,(e-f)/a
    bias,evidence=match_stretch(r,x,y,threshold,stretch,gap,filters,logic)
    return dict(stretch_evidence=evidence,active_filters=list(filters),filter_logic=logic,bias=bias,spot=p,ema13=e,ema50=f,rsidiff90=r,atr=a,stretch=x,ema_gap=y,bar=str(df.index[-1]))


from .positioning_access import positioning

def verticals(universe, bias, spot, stop, years, min_pop=.65,min_rr=1,min_oi=50,max_width=10):
    from ..scanners.greeks_strategy_scanner import _pop_between_breakevens
    side=universe["puts" if bias=="bullish" else "calls"]
    def quote(k):
        r=side[k]; b,a,iv=map(number,(r.get("bid"),r.get("ask"),r.get("iv")))
        if None in (b,a,iv) or not 0<b<=a or not .03<=iv<=3 or (a-b)/((a+b)/2)>.15 or (r.get("oi") or 0)<min_oi:
            return None
        return b,a,iv
    results=[]
    from bisect import bisect_left,bisect_right
    strikes=sorted(side)
    quotes={k:quote(k) for k in strikes}
    for k in strikes:
        if (bias=="bullish" and k>stop) or (bias=="bearish" and k<stop): continue
        q=quotes[k]
        if not q: continue
        for wing in strikes[bisect_left(strikes,k-max_width):bisect_right(strikes,k+max_width)]:
            width=abs(k-wing)
            if not 0<width<=max_width or (bias=="bullish" and wing>=k) or (bias=="bearish" and wing<=k): continue
            w=quotes[wing]
            if not w: continue
            credit=q[0]-w[1]
            if not 0<credit<width: continue
            rr=credit/(width-credit)
            be=k-credit if bias=="bullish" else k+credit
            pop=_pop_between_breakevens(spot,be if bias=="bullish" else None,be if bias=="bearish" else None,years,q[2])
            if pop is None or pop<min_pop or rr<min_rr: continue
            results.append(dict(strategy="bull put" if bias=="bullish" else "bear call",short=k,long=wing,credit=credit,
                max_profit=credit*100,max_loss=(width-credit)*100,rr=rr,pop=pop,breakeven=be,quote_date=universe["date"],
                note="Saved bid/ask natural credit; model expiration POP, reprice before entry"))
    return sorted(results,key=lambda r:(r["rr"],r["pop"]),reverse=True)[:5]
