"""Premarket acceptance, pullbacks and runner rules using completed ET bars."""
from datetime import timedelta
from threading import Lock
from time import monotonic
import math

import pandas as pd
from .delta_flow import ET
from .execution_futures import benchmark as market_reference
from .radar_engine import OHLCV, bars as engine_bars
from .mrt_bars import schedule_for
from .yf_session import yf

_seed_lock = Lock()
_seed = {}
_quarters = {}


def prior_quarters(day,symbol):
    with _seed_lock:
        return _quarters.get((day,symbol))


_retry = 0


def regular(frame, calendar):
    f = frame[list(OHLCV)].dropna(subset=["Open","High","Low","Close"]).sort_index()
    f.index = f.index.tz_convert(ET)
    f = f.loc[~f.index.duplicated(keep=False)]
    dates = pd.DatetimeIndex(f.index.date)
    start = dates.map(calendar.market_open)
    end = dates.map(calendar.market_close)
    return f.loc[(f.index>=start)&(f.index<end)]


def seed(frame,day,previous,calendar):
    """Freeze pre-open levels and prior wick zones. Never use today's RTH here."""
    f=frame[list(OHLCV)].sort_index().dropna(subset=["High","Low","Open","Close"])
    f.index=f.index.tz_convert(ET)
    start=pd.Timestamp(day,tz=ET)
    pm=f.loc[(f.index>=start+pd.Timedelta(hours=4))&(f.index<start+pd.Timedelta(hours=9,minutes=30))]
    slots=pd.date_range(start+pd.Timedelta(hours=4),periods=22,freq="15min")
    if (not slots.isin(pm.index).all() or pm.index.has_duplicates
            or not (pm.Low>0).all() or pm.High.max()<=pm.Low.min()):
        raise ValueError("Premarket range unavailable")
    hist=regular(f.loc[f.index<start],calendar)
    prior=hist.loc[hist.index.strftime("%Y-%m-%d")==previous]
    session=calendar.loc[previous]
    expected=pd.date_range(session.market_open,session.market_close,freq="15min",inclusive="left")
    if not expected.isin(prior.index).all() or len(hist)<200 or not (prior.Low>0).all():
        raise ValueError("Missing prior 15m candles or EMA history")
    high=prior.loc[prior.High.idxmax()]
    low=prior.loc[prior.Low.idxmin()]
    zones=dict(pdh=[float(max(high.Open,high.Close)),float(high.High)],
               pdl=[float(low.Low),float(min(low.Open,low.Close))],
               pmh=float(pm.High.max()),pml=float(pm.Low.min()))
    return zones,hist.tail(520)


def seeds(symbols,day,previous):
    """One bounded historical batch per session, separate from the shared live feed."""
    global _retry
    with _seed_lock:
        if day not in _seed:
            _seed.clear()
            _quarters.clear()
            _seed[day]={}
            _retry=0
        cache=_seed[day]
        missing=[s for s in symbols if s not in cache]
        if missing and monotonic()>=_retry:
            _retry=monotonic()+300
            try:
                cal=schedule_for(int(day[:4])-1,day)
                batch=yf.download(missing,interval="15m",period="60d",group_by="ticker",threads=3,
                                  prepost=True,auto_adjust=False,progress=False,ignore_tz=False,timeout=7)
                for sym in missing:
                    try:
                        _quarters[day,sym]=batch[sym].dropna(subset=["Close"])
                        cache[sym]=seed(batch[sym],day,previous,cal)
                    except (KeyError,ValueError,TypeError,IndexError,AttributeError):
                        continue
            except Exception:
                return dict(cache)
        return dict(cache)


def features(two,quarter,base):
    from ..scanners.scanner_builder import _ema
    zones,history=base
    day=two.index[-1].date()
    today=quarter.loc[quarter.index.date==day]
    q=pd.concat([history,today]).copy()
    for n in (13,50,200):
        q[f"ema{n}"]=_ema(q.Close,n)
    b=two.copy()
    for n in (13,50):
        b[f"ema{n}"]=_ema(b.Close,n)
    b["rv"]=b.Volume/b.Volume.shift().rolling(20,min_periods=5).mean()
    b["floor"]=b.Low.shift().rolling(3).min()
    b["ceiling"]=b.High.shift().rolling(3).max()
    # Map by closing times. A 09:45 close first becomes visible at 09:46.
    b["slow"]=q.ema13.reindex(b.index-pd.Timedelta(minutes=13),method="ffill").to_numpy()
    return b,q,zones


def assess(item,frames,market,minimum):
    b,q,z=frames
    stamp=b.index[-1]
    today=b.loc[b.index.date==stamp.date()]
    last=today.iloc[-1]
    x=float(last.Close)
    a=item["atr"]
    # Watch at the first available close, then count only pullback bars
    # that started after acceptance.
    end=stamp+pd.Timedelta(minutes=2)
    closed=q.loc[q.index+pd.Timedelta(minutes=15)<=end]
    session=closed.loc[closed.index.date==stamp.date()]
    ema=closed.iloc[-1]
    levels=sorted(set([*item["levels"],*z["pdh"],*z["pdl"],z["pmh"],z["pml"]]))
    if len(session):
        levels=sorted(set(levels+[float(session.High.iloc[0]),float(session.Low.iloc[0])]))
    nearest=min((z["pmh"],z["pml"]),key=lambda k:abs(x-k))
    row=dict(symbol=item["symbol"],state="Wait",price=x,reason="Wait for 15m acceptance",
             anchor=nearest,zones=z,weekly=item["weekly"],daily=item["daily"],rsi=item.get("rsi"),
             support=max((k for k in levels if k<x),default=None),
             resistance=min((k for k in levels if k>x),default=None),
             emas=[round(float(ema[f"ema{n}"]),2) for n in (13,50,200)],
             fast=[round(float(last.ema13),2),round(float(last.ema50),2)])
    if len(b)<50:
        row["reason"]="Insufficient 2m EMA history"
        return row,None
    if len(session)==0:
        return row,None
    opening=pd.Timestamp(stamp.date(),tz=ET)+pd.Timedelta(hours=9,minutes=30)
    if (today.index[0]!=opening or len(today)!=1+(stamp-opening)//pd.Timedelta(minutes=2)
            or session.index[0]!=opening or len(session)!=(end-opening)//pd.Timedelta(minutes=15)):
        row["reason"]="Incomplete session candles"
        return row,None
    # Find the most recent transition outside the range, or a failed
    # breakout that closed back inside it on the 15m chart.
    event=None
    for t,c in session.iterrows():
        side=1 if c.Close>z["pmh"] else -1 if c.Close<z["pml"] else 0
        if side:
            if not event or event[1]!=side or event[2]:
                event=t,side,False
        elif event and not event[2]:
            event=t,-event[1],True
    if not event:
        return row,None
    t,s,failed=event
    level=z["pmh"] if (s>0)!=failed else z["pml"]
    accepted=t+pd.Timedelta(minutes=15)
    row.update(anchor=level,sign=s,accepted=accepted.isoformat(),setup="Failed break" if failed else "PM retest")
    if s*(x-level)<=0:
        row["reason"]="Lost accepted level"
        return row,None
    if s*(ema.ema13-closed.ema13.iloc[-2])<=0 or s*(ema.Close-ema.ema13)<=0:
        row["reason"]="15m EMA13 not aligned"
        return row,None
    if s*market<0:
        row["reason"]=f'Opposing {market_reference(item["symbol"])} regime'
        return row,None
    row.update(state="Watch",reason="15m accepted · wait for pullback")
    after=today.loc[today.index>=accepted]
    if len(after)<3:
        return row,None
    # Arm immediately after three pullback candles. A fourth candle must
    # break the range of those same three bars before entry is possible.
    prior=after.iloc[-4:-1]
    breaking=len(prior)==3 and (x>prior.High.max() if s>0 else x<prior.Low.min())
    pull=prior if breaking else after.tail(3)
    impulse=today.loc[today.index<pull.index[0]].tail(5)
    if len(impulse)<3 or (pull.Volume<=0).any() or pull.Volume.mean()>=impulse.Volume.mean():
        row["reason"]="Await volume contraction"
        return row,None
    edge=float(pull.Low.min() if s>0 else pull.High.max())
    trigger=float(pull.High.max() if s>0 else pull.Low.min())
    extreme=float(impulse.High.max() if s>0 else impulse.Low.min())
    origin=float(impulse.Low.min() if s>0 else impulse.High.max())
    run=s*(extreme-origin)
    retrace=s*(extreme-edge)
    opposing=pull.loc[s*(pull.Close-pull.Open)<0]
    if (opposing.empty or retrace<=0 or s*(edge-level)<-.03*a
            or (s*(pull.Close-level)<=0).any() or s*(edge-origin)<=0):
        row["reason"]="Await held retest and higher low / lower high"
        return row,None
    retest=abs(edge-level)<=.06*a
    flag=(run>=.1*a and retrace<=.55*run and abs(edge-pull.ema13.iloc[-1])<=.08*a
          and s*(impulse.Close.iloc[-1]-impulse.Open.iloc[0])>0)
    if not retest and not flag:
        row["reason"]="No clean flag or retest"
        return row,None
    setup="Failed PM break" if failed else "PM retest" if retest else "Bull flag" if s>0 else "Bear flag"
    stop=edge-s*.015*a
    if s*((last.Low if s>0 else last.High)-stop)<=0:
        row.update(state="Wait",reason="Pullback invalidated")
        return row,None
    row.update(state="Armed",setup=setup,trigger=trigger,invalid=stop,reason="Await confirmed 2m break")
    if not breaking:
        return row,None
    row["state"]="Wait"
    rv=float(last.rv)
    if (not math.isfinite(rv) or rv<1.25 or s*(x-last.Open)<=0 or s*(x-last.ema13)<=0
            or s*(x-opposing.Open.iloc[-1])<=0):
        row["reason"]="Break lacks volume or delivery confirmation"
        return row,None
    risk=s*(x-stop)
    ahead=sorted([k for k in levels if s*(k-x)>0],reverse=s<0)
    if not 0<risk<=.32*a or s*(x-trigger)>.12*a or s*(x-last.ema13)>.3*a:
        row["reason"]="Late entry or wide stop"
        return row,None
    if any(lo<=x<=hi for lo,hi in (z["pdh"],z["pdl"])) or not ahead or s*(ahead[0]-x)<minimum*risk:
        row["reason"]="Insufficient room to next zone"
        return row,None
    row["reason"]="Checking positioning and contract"
    return row,dict(symbol=item["symbol"],sign=s,setup=setup,bar=stamp.isoformat(),entry=x,stop=stop,
                    target=ahead[0],levels=ahead,level=trigger,cisd=float(opposing.Open.iloc[-1]),
                    rvol=round(rv,2),pop=None,score=60+10*sum(s*(x-k)>0 for k in row["emas"]))


def manage(tr,b):
    """One completed bar. Levels can tighten only for the following bar."""
    s=tr["sign"]
    high,low=(b.High,b.Low) if s>0 else (b.Low,b.High)
    stop=tr.get("trail",tr["stop"])
    hit=s*(low-stop)<=0
    first=s*(high-tr["first"])>=0
    final=s*(high-tr["target"])>=0
    close=float(b.Close)
    if hit:
        if (first and not tr.get("t1")) or (final and not tr.get("touch")):
            tr.update(status="Both levels touched · order unknown",done=True,ambiguous=True)
        else:
            tr.update(status="Exit · trailing stop" if "trail" in tr else "Exit · invalidation",done=True,exit=stop)
        return
    if first:
        tr["t1"]=True
    if final:
        tr["touch"]=True
    if s*(close-b.ema13)<0:
        failed=tr.get("caution") and s*(high-b.ema13)>=0 and s*(close-b.Open)<0
        tr["caution"]=True
        if failed:
            tr["failed"]=True
        broken=s*(close-(b.floor if s>0 else b.ceiling))<0
        if tr.get("failed") and broken and b.rv>=1.25 and s*(close-b.slow)<0:
            tr.update(status="Exit · failed EMA13 reclaim and structure break",done=True,exit=close)
        else:
            tr.update(status="Caution · 2m EMA13 lost")
        return
    if tr.get("caution"):
        tr.update(status="Hold · EMA13 reclaimed")
    tr.update(caution=False,failed=False)
    if s*(close-tr["target"])>0 and b.rv>=1.25 and s*(close-b.slow)>0:
        beyond=[k for k in tr["levels"] if s*(k-close)>0]
        if beyond:
            trail=max((stop,tr["spot"],float(b.floor if s>0 else b.ceiling)),key=lambda k:s*k)
            tr.update(status="Continuation · next level",trail=trail,target=beyond[0],touch=False)
        else:
            tr.update(status="Last mapped target reached",done=True,exit=close)
    elif tr.get("touch"):
        tr.update(status="Hold · testing target")
    elif tr.get("t1"):
        tr.update(status="Hold · T1 touched")


def follow(prior,bars):
    tr=dict(prior)
    for bar in bars.loc[bars.index>=pd.Timestamp(tr["published"])].itertuples():
        if bar.Index.isoformat()<=tr["checked"]:
            continue
        manage(tr,bar)
        tr["checked"]=bar.Index.isoformat()
        if tr.get("done"):
            break
    return tr


_replaying=Lock()


def replay(sym,day,now):
    """Manual, read-only comparison over Yahoo's recent one-minute window."""
    from . import etf_execution as execution
    with execution.radar.db() as c:
        if sym not in execution.selected(c):
            raise ValueError("Choose a saved execution symbol")
    if not _replaying.acquire(blocking=False):
        raise ValueError("A replay is already running")
    try:
        selected=pd.Timestamp(day,tz=ET)
        if not 0<=(now.date()-selected.date()).days<=6:
            raise ValueError("Choose a session in the last seven calendar days")
        cal=schedule_for(now.year-1,str(now.date()))
        if day not in cal.index or cal.loc[day].market_close>now:
            raise ValueError("Choose a completed NYSE session")
        previous=str(cal.loc[:day].index[-2].date())
        future=sym in execution.FUTURES
        if future:
            # Use the current active contract's own history and disclose it.
            snap=execution.futures.load([sym],now,replay=True).get(sym,{})
            if not all(k in snap for k in ("1d","15m","1m")):
                raise ValueError("Missing tastytrade futures history")
            item=execution.context(sym,previous,replay=True,daily=snap["1d"])
        else:
            item=execution.context(sym,previous,replay=True)
        with execution.radar.db() as c:
            minimum=max(2,execution.radar.settings(c)["minimum"])
        reference=market_reference(sym)
        names=sorted({sym,reference})
        def fetch(names,period,tf,extended):
            return yf.download(names,period=period,interval=tf,group_by="ticker",threads=2,
                               prepost=extended,auto_adjust=False,progress=False,ignore_tz=False,timeout=8)
        batch=fetch([reference] if future else names,"7d","1m",False)
        base=seed(snap["15m"] if future else fetch([sym],"1mo","15m",True)[sym],day,previous,cal)
        end=cal.loc[day].market_close
        data={}
        for name in names:
            minutes=regular(snap["1m"] if future and name==sym else batch[name],cal)
            data[name]=engine_bars(minutes,end.to_pydatetime().astimezone(ET))
        result=compare(item,data[sym],data[reference][0],base,minimum,day,cal.loc[day])
        if future:
            result["contract"]=snap["contract"]
        return result
    finally:
        _replaying.release()


def compare(item,data,market,base,minimum,day,session):
    from . import etf_execution as execution
    b,q,h,_=data
    expected=pd.date_range(session.market_open,session.market_close,freq="2min",inclusive="left")
    if not expected.isin(b.index).all() or not expected.isin(market.index).all():
        raise ValueError("Incomplete instrument or benchmark session")
    if len(b.loc[b.index<expected[0]])<50 or not len(h.loc[h.index<expected[0]]):
        raise ValueError("Insufficient minute history before session")
    b,quarters,zones=features(b,q,base)
    opening=float(b.loc[expected[0],"Open"])
    benchmark=float(market.loc[expected[0],"Open"])
    modes=("Classic","Pullback fixed","Pullback runner")
    active={}
    events=[]
    for stamp in expected:
        # First evaluate previously active plans. No entry can be stopped or
        # credited with a target on its own trigger candle.
        bar=b.loc[stamp]
        close_time=stamp.tz_convert(ET)+pd.Timedelta(minutes=2)
        at=close_time.strftime("%H:%M")
        for mode,tr in list(active.items()):
            old=tr["status"],tr["target"]
            if mode=="Pullback runner":
                manage(tr,bar)
            else:
                s=tr["sign"]
                hi,lo=(bar.High,bar.Low) if s>0 else (bar.Low,bar.High)
                stop=s*(lo-tr["stop"])<=0
                target=s*(hi-tr["target"])>=0
                if stop and target:
                    tr.update(status="Order unknown",done=True,ambiguous=True)
                elif stop or target:
                    tr.update(status="Stop" if stop else "Target",done=True,exit=tr["stop"] if stop else tr["target"])
            if not tr.get("done") and stamp==expected[-1]:
                tr.update(status="Session close",done=True,exit=float(bar.Close))
            if old!=(tr["status"],tr["target"]):
                event=dict(time=at,mode=mode,status=tr["status"],stop=tr.get("trail",tr["stop"]),target=tr["target"])
                if tr.get("done"):
                    event["closed"]=True
                    if not tr.get("ambiguous"):
                        event["r"]=round((tr["exit"]-tr["spot"])/(tr["spot"]-tr["stop"]),2)
                    del active[mode]
                events.append(event)
        if stamp==expected[-1]:
            continue
        market_move=float(market.loc[stamp,"Close"])/benchmark-1
        bars=b.loc[:stamp]
        classic=(bars,q.loc[q.index+pd.Timedelta(minutes=15)<=close_time],
                 h.loc[h.index+pd.Timedelta(hours=1)<=close_time],float(bar.Close)/opening-1)
        plans={}
        if "Classic" not in active:
            plans["Classic"]=execution.assess(item,classic,market_move,minimum)[1]
        if any(m not in active for m in modes[1:]):
            plan=assess(item,(bars,quarters,zones),market_move,minimum)[1]
            plans.update({m:plan for m in modes[1:] if m not in active})
        for mode,p in plans.items():
            if not p:
                continue
            active[mode]=dict(spot=p["entry"],stop=p["stop"],sign=p["sign"],target=p["target"],
                              first=2*p["entry"]-p["stop"],levels=p.get("levels",[]),status="Entry")
            events.append(dict(time=at,mode=mode,status=p["setup"],entry=p["entry"],stop=p["stop"],target=p["target"]))
    summary=[]
    for mode in modes:
        results=[e for e in events if e["mode"]==mode and e.get("closed")]
        scores=[e["r"] for e in results if "r" in e]
        summary.append(dict(mode=mode,trades=len(results),wins=sum(x>0 for x in scores),
                            unknown=len(results)-len(scores),total=round(sum(scores),2) if scores else None))
    return dict(day=day,symbol=item["symbol"],summary=summary,events=events,zones=zones,minimum=minimum)
