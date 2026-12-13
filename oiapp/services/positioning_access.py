"""Shared saved-chain positioning. Not live dealer inventory."""
from .delta_flow import number
from . import analytics_cache as ac
import math

def _raw_positioning(con,symbol,expiry,spot,lookback=5):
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



def positioning(con,symbol,expiry,spot,lookback=5):
    if not math.isfinite(spot) or spot<=0:
        raise ValueError("Invalid underlying spot")
    key=f"{expiry}:{lookback}"
    cached=ac.read("positioning_basis", [symbol], key, con)
    basis=cached.get(symbol)
    if basis is None:
        basis=_raw_positioning(con,symbol,expiry,1.0,lookback)
    if basis is None:return None
    result=dict(basis)
    result["rows"]=[dict(r,gamma=r["gamma"]*spot**2 if r["gamma"] is not None else None,dex=r["dex"]*spot if r["dex"] is not None else None) for r in basis["rows"]]
    return result

def precompute(con,symbol,expiry,lookback=5):
    key=f"{expiry}:{lookback}"
    source=ac.source_version(con,symbol)
    if symbol in ac.read("positioning_basis",[symbol],key,con):return
    basis=_raw_positioning(con,symbol,expiry,1.0,lookback)
    if basis is not None:
        ac.write("positioning_basis",{symbol:basis},key,{symbol:source},con)
