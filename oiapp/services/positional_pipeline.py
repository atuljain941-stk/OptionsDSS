"""Bounded read-only positional research; no market pulls."""
from contextlib import closing
from datetime import datetime,timedelta,date
from .delta_flow import ET,number
from .market_data_access import connection,history
from .positional_behavior import features,classify
from .sector_service import SECTOR_ETFS
from .positioning_access import positioning
from .mrt_quality import earnings_gate
from .advisor_spreads import verticals
from .advisor_corridor import condors
from .advisor_rank import expected_move

def cached_features(symbol):
    df=history(symbol,"1d")
    if df is None or df.empty:return None
    return features([(str(i)[:10],r.Close,r.High,r.Low,r.Volume) for i,r in df.tail(260).iterrows()])

def sector_for(con,symbol,day):
    if symbol in SECTOR_ETFS.values():return symbol
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='advisor_sector_map'").fetchone():
        r=con.execute("SELECT etf FROM advisor_sector_map WHERE symbol=? AND effective_date<=? ORDER BY effective_date DESC LIMIT 1",(symbol,day)).fetchone()
        if r:return r[0]
    if con.execute("SELECT 1 FROM sqlite_master WHERE name='sector_cache'").fetchone():
        r=con.execute("SELECT sector FROM sector_cache WHERE symbol=?",(symbol,)).fetchone()
        if r:return SECTOR_ETFS.get(r[0])
    return None

def analyze(symbol,cache=None):
    cache={} if cache is None else cache
    def get(s):
        if s not in cache:cache[s]=cached_features(s)
        return cache[s]
    f=get(symbol)
    if not f:return classify(None)
    today=datetime.now(ET).date()
    from .daily_price_refresh import expected_session
    with closing(connection()) as con:
        sector=sector_for(con,symbol,f["day"])
        result=classify(f,get("SPY"),get(sector) if sector else None)
        result.update(symbol=symbol,sector=sector,expiries=[],status="Watch")
        if f["day"]<expected_session():
            result.update(status="No trade",qualification="Stale completed prices");return result
        if not result["strategies"]:
            result["status"]="No trade";return result
        expiries=[r[0] for r in con.execute("SELECT DISTINCT expiration FROM options WHERE symbol=? AND expiration BETWEEN ? AND ? ORDER BY expiration LIMIT 6",(symbol,(today+timedelta(days=15)).isoformat(),(today+timedelta(days=45)).isoformat()))]
        for expiry in expiries:
            item=dict(expiry=expiry,trades=[],status="Watch")
            result["expiries"].append(item)
            p=positioning(con,symbol,expiry,f["spot"],5)
            if not p: item["reason"]="No saved OI";continue
            item["oi_changes"]=sorted([r for r in p["rows"] if r.get("oi_change") is not None],key=lambda r:abs(r["oi_change"]),reverse=True)[:8]
            item["earnings"]=earnings_gate(con,symbol,today,date.fromisoformat(expiry),30)
            if not item["earnings"]["pass"]:item["reason"]=item["earnings"]["status"];continue
            if str(p["fetch_ts"])[:10]<expected_session():item["reason"]="Stale chain";continue
            u=dict(date=p["fetch_ts"],calls={},puts={})
            for kind,k,oi,bid,ask,iv in con.execute("SELECT type,strike,oi,bid,ask,iv FROM options WHERE symbol=? AND expiration=? AND fetch_ts=?",(symbol,expiry,p["fetch_ts"])):
                u["calls" if str(kind).lower().startswith("c") else "puts"][float(k)]=dict(oi=oi,bid=bid,ask=ask,iv=iv)
            dte=(date.fromisoformat(expiry)-today).days
            item["expected_move"]=expected_move(u,f["spot"],dte)
            width=max(1,min(10,f["spot"]*.05))
            if "bull put spread" in result["strategies"]:
                item["trades"]=verticals(u,"bullish",f["spot"],f["lower"],dte/365,.65,.6,width)[:3]
            elif "bear call spread" in result["strategies"]:
                item["trades"]=verticals(u,"bearish",f["spot"],f["upper"],dte/365,.65,.6,width)[:3]
            elif "iron condor" in result["strategies"]:
                item["trades"]=condors(u,f["spot"],f["lower"],f["upper"],dte/365,.65,.6,width)
            elif result["state"] in ("bullish expansion","bearish expansion"):
                from .positional_expansion import expansion
                item["trades"]=expansion(u,result["state"]=="bullish expansion",f["spot"],f["atr"])
            from .positional_qualification import qualify
            qualify(con,symbol,expiry,p,u,f,result,item)
        if any(x["status"]=="Ready" for x in result["expiries"]):
            result["status"]="Ready"
            result["qualification"]="Model-qualified saved-data candidates; verify live quotes before use"
        return result
