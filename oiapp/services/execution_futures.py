"""Session-scoped futures snapshots on the app's existing DXLink connection."""
import asyncio
from datetime import timedelta
from threading import Lock
from time import monotonic

import pandas as pd

from .delta_flow import ET
from .radar_engine import OHLCV
from .tastytrade_feed import feed

# ETF options proxy and minimum outright price increment.
ROOTS={"/ES":("SPY",.25),"/NQ":("QQQ",.25),"/RTY":("IWM",.1),"/YM":("DIA",1.)}
ROOTS.update({"/MES":ROOTS["/ES"],"/MNQ":ROOTS["/NQ"],"/M2K":ROOTS["/RTY"],"/MYM":ROOTS["/YM"]})
ALTERNATIVES={"/MGC":("GLD",.10),"/MBT":("IBIT",5.)}
ROOTS.update(ALTERNATIVES)


def benchmark(symbol):
    return ALTERNATIVES[symbol][0] if symbol in ALTERNATIVES else "SPY"


_cache={}
_lock=Lock()


def contracts(instruments,roots,now):
    result={}
    for f in instruments:
        root="/"+f.product_code.lstrip("/")
        if (root not in roots or not f.active or not f.active_month or f.is_closing_only
                or f.is_tradeable is False or f.stops_trading_at<=now or not f.streamer_symbol
                or float(f.tick_size)!=ROOTS[root][1]):
            continue
        result[root]=(f.symbol,f.streamer_symbol,f.stops_trading_at)
    return result


async def snapshot(streamer,names,interval,start):
    """Read one shared Candle queue, routing exact symbols to bounded snapshots."""
    reverse={v:k for k,v in names.items()}
    data={k:{} for k in names}
    done=set()
    async with feed.candle_reader(streamer,reverse,interval) as receive:
        try:
            await streamer.subscribe_candle(list(reverse),interval,start,extended_trading_hours=True)
            for _ in range(65000 if interval=="30m" else 40000):
                try:
                    event=await asyncio.wait_for(receive(),timeout=.85 if any(data.values()) else 2.5)
                except asyncio.TimeoutError:
                    break
                key=reverse[event.event_symbol.partition("{")[0]]
                if event.time and event.time>=start.timestamp()*1000:
                    data[key][int(event.time)]=[getattr(event,k.lower(),None) for k in OHLCV]
                if getattr(event,"snapshot_end",False):
                    done.add(key)
                    if len(done)==len(names):
                        break
        finally:
            for ticker in reverse:
                await streamer.unsubscribe_candle(ticker,interval,extended_trading_hours=True)
    frames={}
    for root,records in data.items():
        if records:
            df=pd.DataFrame.from_dict(records,orient="index",columns=list(OHLCV)).astype(float).dropna()
            df.index=pd.to_datetime(df.index,unit="ms",utc=True).tz_convert(ET)
            frames[root]=df.sort_index()
    return frames


async def collect(session,roots,now,cache,replay):
    from tastytrade.instruments import Future
    unresolved=[s for s in roots if s not in cache]
    if unresolved:
        matches=contracts(await Future.get(session,product_codes=[s[1:] for s in unresolved]),unresolved,now)
        for s,(symbol,stream,stop) in matches.items():
            cache[s]=dict(contract=symbol,stream=stream,stop=stop)
    names={s:cache[s]["stream"] for s in roots if s in cache and cache[s]["stop"]>now}
    if not names:
        return {}
    async with feed._ensure_streamer_creation_lock():
        streamer=await feed._ensure_streamer_async(session)
    for interval,days in (("1d",160),("15m",32),("1m",7 if replay else 6)):
        wanted={s:v for s,v in names.items() if interval=="1m" or interval not in cache[s]}
        if not wanted:
            continue
        warm=interval=="1m" and all("1m" in cache[s] for s in wanted)
        start=now-timedelta(days=days)
        if warm:
            start=min(cache[s]["1m"].index[-1] for s in wanted)-timedelta(minutes=2)
        batch=await snapshot(streamer,wanted,interval,start)
        for s,frame in batch.items():
            if frame.empty:
                continue
            if interval=="1m":
                if "1m" in cache[s]:
                    frame=pd.concat([cache[s]["1m"],frame])
                    frame=frame[~frame.index.duplicated(keep="last")].sort_index()
                frame=frame.between_time("09:30","16:00",inclusive="left").tail(3000)
                if frame.empty:
                    continue
            if interval=="1d":
                # A CME trading day can start on the prior evening.
                frame.index=(frame.index+pd.Timedelta(hours=8)).tz_localize(None).normalize()
                frame=frame[~frame.index.duplicated(keep="last")]
            cache[s][interval]=frame
    return {s:dict(cache[s]) for s in names}


def load(roots,now,replay=False):
    """No additional thread or subscription loop. Back off if access is unavailable."""
    roots=sorted(set(roots)&ROOTS.keys())
    if not roots:
        return {}
    with _lock:
        key=(now.date(),replay)
        for old in list(_cache):
            if old[0]!=now.date():
                del _cache[old]
        if key not in _cache:
            _cache[key]={}
        cache=_cache[key]
        if cache.get("retry",0)>monotonic():
            return {}
        try:
            session=feed.get_session()
            result=feed.run_coro(asyncio.wait_for(collect(session,roots,now,cache,replay),timeout=23),timeout=26)
        except Exception:
            cache["retry"]=monotonic()+120
            return {}
        if not result:
            cache["retry"]=monotonic()+120
        return result


def card_history(names,now):
    """A session warm-up only. Half-hour bars align with the NYSE open."""
    async def read(session):
        async with feed._ensure_streamer_creation_lock():
            streamer=await feed._ensure_streamer_async(session)
        return await snapshot(streamer,names,"30m",now-timedelta(days=405))
    try:
        return feed.run_coro(asyncio.wait_for(read(feed.get_session()),timeout=15),timeout=18)
    except Exception:
        return {}
