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
    from ..scanners.scanner_builder import _prepare_snapshot, _atr_series
    if df is None or len(df)<(515 if 'rsi' in filters else 250):
        return None
    s=_prepare_snapshot(df,None,tf)["series"]
    p,e,f,r=[number(s[k].iloc[-1]) for k in ("close","ema13","ema50","rsi_diff_90")]
    a=number(_atr_series(s["high"],s["low"],s["close"],14).iloc[-1])
    if None in (p,e,f,a) or a<=0:
        return None
    x,y=(p-e)/a,(e-f)/a
    bias,evidence=match_stretch(r,x,y,threshold,stretch,gap,filters,logic)
    return dict(stretch_evidence=evidence,active_filters=list(filters),filter_logic=logic,bias=bias,spot=p,ema13=e,ema50=f,rsidiff90=r,atr=a,stretch=x,ema_gap=y,bar=str(df.index[-1]))


def positioning(con,symbol,expiry,spot,lookback=5):
    stamps=[r[0] for r in con.execute("SELECT DISTINCT fetch_ts FROM options WHERE symbol=? AND expiration=? AND fetch_ts IS NOT NULL ORDER BY fetch_ts DESC LIMIT 100",(symbol,expiry))]
    days={}
    for stamp in stamps:
        days.setdefault(stamp[:10],stamp)
    stamps=list(days.values())[:lookback+1]
    if not stamps:
        return None
    columns={r[1] for r in con.execute("PRAGMA table_info(options)")}
    greek_sql=",".join(k if k in columns else "NULL" for k in ("gamma","delta"))
    def read(stamp):
        rows={}
        for kind,k,oi,g,d in con.execute("SELECT type,strike,oi,"+greek_sql+" FROM options WHERE symbol=? AND expiration=? AND fetch_ts=?",(symbol,expiry,stamp)):
            key=(str(kind).lower()[:1],float(k))
            if key in rows:
                raise ValueError("Duplicate strike/type in snapshot; contract identity ambiguous")
            rows[key]=(number(oi),number(g),number(d))
        return rows
    current=read(stamps[0]); prior=read(stamps[-1]) if len(stamps)>1 else {}
    out=[]
    for (kind,k),(oi,g,d) in current.items():
        if kind not in ("c","p") or oi is None or oi<0: continue
        old=prior.get((kind,k),(None,None,None))[0]
        out.append(dict(kind=kind,strike=k,oi=oi,oi_change=oi-old if old is not None else None,
            gamma=g*oi*100*spot**2*.01 if g is not None and g>=0 else None,
            dex=abs(d)*oi*100*spot if d is not None and abs(d)<=1 else None))
    def wall(kind,field):
        valid=[r for r in out if r["kind"]==kind and r[field] is not None and r[field]>0]
        return max(valid,key=lambda r:r[field])["strike"] if valid else None
    return dict(fetch_ts=stamps[0],prior_fetch=stamps[-1] if prior else None,rows=out,
        put_wall=wall("p","oi"),call_wall=wall("c","oi"),
        put_gamma_wall=wall("p","gamma"),call_gamma_wall=wall("c","gamma"),
        put_delta_wall=wall("p","dex"),call_delta_wall=wall("c","dex"),
        note="Standard 100 multiplier assumption; gross exposures, not verified dealer inventory")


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
