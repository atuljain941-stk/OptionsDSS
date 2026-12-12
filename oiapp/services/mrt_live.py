"""Explicit, bounded multi-symbol DXLink burst; isolated from existing consumers."""
import asyncio
import time
from .delta_flow import number, classify, signed_delta
from .tastytrade_feed import feed

async def collect(session, requests, seconds=12):
    from tastytrade import DXLinkStreamer
    from tastytrade.dxfeed import Quote, Greeks, TimeAndSale
    from tastytrade.instruments import get_option_chain
    meta={}; results={}; underlying={}
    for symbol,expiry,strikes in requests[:5]:
        results[symbol]={"quotes":{},"tape":0,"classified":0,"delta":0,"greeks":0,"underlying":0}
        chain=await get_option_chain(session,symbol)
        for day,options in chain.items():
            if str(day)[:10]!=expiry: continue
            for o in options:
                k=float(o.strike_price)
                kind=str(getattr(o.option_type,"value",o.option_type)).upper()
                if k not in strikes or kind not in ("C","P","CALL","PUT"): continue
                if number(getattr(o,"shares_per_contract",None))!=100: continue
                meta[o.streamer_symbol]=(symbol,k,"call" if kind in ("C","CALL") else "put")
    if not meta or len(meta)>200: return results
    gs={}; seen=set()
    def stamp(e):
        t=number(getattr(e,"time",None))
        return t/1000 if t and t>1e12 else t
    async with DXLinkStreamer(session) as stream:
        await stream.subscribe(Quote,list(meta))
        await stream.subscribe(Greeks,list(meta))
        await stream.subscribe(TimeAndSale,list(meta)+list(results))
        async def quotes():
            while True:
                e=await stream.get_event(Quote)
                if e.event_symbol not in meta: continue
                s,k,kind=meta[e.event_symbol]
                b,a=number(e.bid_price),number(e.ask_price)
                bt,at=number(getattr(e,"bid_time",None)),number(getattr(e,"ask_time",None))
                if bt and bt>1e12: bt/=1000
                if at and at>1e12: at/=1000
                if None not in (b,a,bt,at) and 0<b<=a and 0<=time.time()-min(bt,at)<=15:
                    results[s]["quotes"][f"{kind}:{k}"]={"bid":b,"ask":a,"timestamp":min(bt,at)}
        async def greeks():
            while True:
                e=await stream.get_event(Greeks)
                if e.event_symbol in meta:
                    s,_,_=meta[e.event_symbol];results[s]["greeks"]+=1
                    gs[e.event_symbol]=(stamp(e),number(e.delta),number(getattr(e,"volatility",None)))
        async def tape():
            while True:
                e=await stream.get_event(TimeAndSale);t=stamp(e);name=e.event_symbol
                if not t or not 0<=time.time()-t<=15: continue
                if name in results:
                    p=number(e.price)
                    if p and p>0: underlying[name]=(t,p);results[name]["underlying"]+=1
                    continue
                if name not in meta: continue
                s,k,kind=meta[name];r=results[s];r["tape"]+=1
                idx=getattr(e,"index",None)
                if idx is None or (name,idx) in seen: continue
                seen.add((name,idx))
                typ=str(getattr(getattr(e,"type",None),"value",getattr(e,"type",None))).upper()
                if typ not in ("NEW","0") or getattr(e,"valid_tick",None) is not True or getattr(e,"spread_leg",None) is not False: continue
                g=gs.get(name);u=underlying.get(s)
                if not g or not u or not g[0] or not 0<=t-g[0]<=10 or not 0<=t-u[0]<=10: continue
                sign,_=classify(getattr(e,"aggressor_side",None),e.price,getattr(e,"bid_price",None),getattr(e,"ask_price",None))
                v=signed_delta(sign,e.size,100,g[1],u[1],kind)
                if v is not None: r["classified"]+=1;r["delta"]+=v
        tasks=[asyncio.create_task(f()) for f in (quotes,greeks,tape)]
        try:
            done,_=await asyncio.wait(tasks,timeout=seconds,return_when=asyncio.FIRST_EXCEPTION)
            for task in done: task.result()
        finally:
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
    for s,r in results.items():
        r["spot"]=underlying.get(s,(None,None))[1]
        r["coverage"]=r["classified"]/max(1,r["tape"])
        r["qualified"]=r["classified"]>=10 and r["coverage"]>=.7 and bool(r["underlying"])
    return results

def validate(requests):
    session=feed.get_session()
    return feed.run_coro(collect(session,requests),timeout=45)
