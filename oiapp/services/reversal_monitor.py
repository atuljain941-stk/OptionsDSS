"""Session-scoped RSI shortlist and closed-bar EMA reversal alerts."""
import json
import sqlite3
from contextlib import closing,contextmanager
from datetime import datetime,timedelta
import pandas as pd
from . import momentum_radar as radar,job_registry,alert_outbox
from .delta_flow import ET
from .mrt_bars import schedule_for
from .yf_session import yf
from .radar_engine import OHLCV

KEY="reversal_monitor"
ENTRIES=(1,2,5,15,60,240)
STRETCH={"15m":15,"1h":60,"2h":120,"4h":240,"1d":390,"1w":1950}
DEFAULT=dict(watchlist=0,stretch="4h",entry=15,interval=1,use_rsi=True,use_price=True,use_gap=False,diff=20.0,price_min=2.0,gap_min=1.5,price_unit="atr",gap_unit="atr",limit=25,rr=3.0,stop_pct=0.6,cap=2,
             enabled=False,telegram=False,cross_alert=False)


def install():
    with radar.db() as c:
        c.executescript("""
        CREATE TABLE IF NOT EXISTS reversal_config(id INTEGER PRIMARY KEY,body TEXT);
        CREATE TABLE IF NOT EXISTS reversal_sessions(day TEXT PRIMARY KEY,body TEXT);
        CREATE TABLE IF NOT EXISTS reversal_events(day TEXT,symbol TEXT,tf INTEGER,bar TEXT,
            body TEXT,outbox INTEGER,PRIMARY KEY(day,symbol,tf,bar));
        """)
    if job_registry._get_state_row(KEY) is None:
        job_registry.set_enabled(KEY,False)
    job_registry.register_job(KEY,"Reversal monitor","RSI shortlist and confirmed EMA crosses",
        "interval",{"interval_min":.25},group="Scanners",run_now_fn=tick,editable=False)
    from .unified_scheduler import register
    register(KEY,tick,15,ready=ready)


def settings(c):
    row=c.execute("SELECT body FROM reversal_config WHERE id=1").fetchone()
    return {**DEFAULT,**json.loads(row[0])} if row else DEFAULT.copy()


def config(body):
    if not isinstance(body,dict):
        raise ValueError("Missing settings")
    cfg={k:body.get(k,v) for k,v in DEFAULT.items()}
    for k in ("entry","interval","limit","watchlist"):
        cfg[k]=int(str(cfg[k]))
    for k in ("rr","stop_pct","diff","price_min","gap_min"):
        cfg[k]=float(cfg[k])
    cfg["cap"]=int(str(cfg["cap"]))
    if not (2<=cfg["rr"]<=10 and .05<=cfg["stop_pct"]<=3 and 1<=cfg["cap"]<=10):
        raise ValueError("Check reward/risk, stop width and daily cap")
    for k in ("enabled","telegram","cross_alert","use_rsi","use_price","use_gap"):
        if type(cfg[k]) is not bool:
            raise ValueError("Invalid switch")
    if not any(cfg[k] for k in ("use_rsi","use_price","use_gap")):
        raise ValueError("Select at least one overstretch condition")
    if any(cfg[k] not in ("atr","pct") for k in ("price_unit","gap_unit")) or not all(0<cfg[k]<=100 for k in ("diff","price_min","gap_min")):
        raise ValueError("Check units and thresholds")
    if cfg["stretch"] not in STRETCH or cfg["entry"] not in ENTRIES:
        raise ValueError("Choose valid overstretch and entry timeframes")
    if cfg["entry"]>=STRETCH[cfg["stretch"]]:
        raise ValueError("Entry and CHoCH must use a lower timeframe than overstretch")
    if not (1<=cfg["interval"]<=60 and 1<=cfg["limit"]<=25):
        raise ValueError("Check interval, shortlist size")
    if cfg["watchlist"]<=0:
        raise ValueError("Select a watchlist")
    return cfg


def symbols(c,cfg):
    names=[r[0] for r in c.execute("SELECT DISTINCT upper(symbol) FROM watchlist_symbols WHERE watchlist_id=? ORDER BY 1",(cfg["watchlist"],))]
    if not names:
        raise ValueError("Empty watchlist")
    if cfg["stretch"] not in ("1d","1w") and len(names)>250:
        raise ValueError("Use at most 250 stocks for intraday screening")
    return names


def save(body):
    cfg=config(body)
    with radar.db() as c:
        symbols(c,cfg)
        c.execute("INSERT OR REPLACE INTO reversal_config VALUES(1,?)",(json.dumps(cfg),))
        c.execute("UPDATE alert_outbox SET status='failed',error='Settings changed' WHERE source=? AND status='pending'",(KEY,))
    job_registry.set_enabled(KEY,cfg["enabled"])


def scope(cfg):
    return [cfg[k] for k in ("watchlist","stretch","use_rsi","use_price","use_gap","diff","price_min","gap_min","price_unit","gap_unit","limit","entry","interval")]


def status(now):
    with radar.db() as c:
        cfg=settings(c)
        row=c.execute("SELECT day,body FROM reversal_sessions ORDER BY day DESC LIMIT 1").fetchone()
        latest=json.loads(row[1]) if row else {}
        events=[dict(json.loads(b),delivery=s or "Recorded") for b,s in c.execute("""
            SELECT e.body,o.status FROM reversal_events e LEFT JOIN alert_outbox o ON o.id=e.outbox
            ORDER BY e.bar DESC LIMIT 40""")]
    return dict(config=cfg,running=bool(cfg["enabled"] and job_registry.is_enabled(KEY)),events=events,
                session=latest if latest.get("scope")==scope(cfg) else {},today=str(now.date()))


def calendar(now):
    return schedule_for(now.year-2,str(now.date()+timedelta(days=7)))


def fetch(names,tf,period):
    out={}
    for i in range(0,len(names),25):
        group=names[i:i+25]
        try:
            batch=yf.download(group,interval=tf,period=period,group_by="ticker",auto_adjust=False,
                              progress=False,prepost=False,threads=4,ignore_tz=False,timeout=7)
            for name in group:
                if name in batch:
                    out[name]=batch[name]
        except Exception:
            continue
    return out


def candles(raw,cal,width,step,cut,partial=False):
    """Aggregate only exact, completed NYSE buckets. Index is the close."""
    if raw is None or raw.empty:
        raise ValueError("Data unavailable")
    f=raw[list(OHLCV)].dropna().sort_index()
    idx=f.index.tz_convert(ET)
    dates=pd.DatetimeIndex(idx.date)
    opens=pd.DatetimeIndex(dates.map(cal.market_open))
    ends=pd.DatetimeIndex(dates.map(cal.market_close))
    unit=pd.Timedelta(minutes=step)
    span=pd.Timedelta(minutes=width)
    elapsed=idx-opens
    left=opens+(elapsed//span)*span
    right=left+span
    if partial:
        right=right.where(right<=ends,ends)
    ok=(idx>=opens)&(idx<ends)&(elapsed%unit==pd.Timedelta(0))&(right<=ends)&(right<=cut)&~idx.duplicated(keep=False)
    ok &= (f.Low.gt(0)&f.High.ge(f[["Open","Close"]].max(axis=1))&f.Low.le(f[["Open","Close"]].min(axis=1))).to_numpy()
    f=f.loc[ok].copy()
    f.index=right[ok].tz_convert(ET)
    f["expected"]=((right[ok]-left[ok]+unit-pd.Timedelta(seconds=1))//unit)
    grouped=f.groupby(level=0)
    return grouped.agg(OHLCV).loc[grouped.size()==grouped.expected.first()]


def indicators(bars,cfg,tail=1):
    from ..scanners.scanner_builder import _ema,_rsi,_atr_series
    if len(bars)<(501 if cfg["use_rsi"] else 100):
        return {}
    close=bars.Close.astype(float)
    ema=_ema(close,13)
    slow=_ema(close,50)
    atr=_atr_series(bars.High,bars.Low,close)
    rsi=_rsi(close,14)
    diff=rsi-_ema(rsi,90)
    price=(close-ema)/atr if cfg["price_unit"]=="atr" else 100*(close/ema-1)
    gap=(ema-slow)/atr if cfg["gap_unit"]=="atr" else 100*(ema/slow-1)
    out={}
    for i in range(max(500 if cfg["use_rsi"] else 99,len(bars)-tail),len(bars)):
        if atr.iloc[i]>0:
            out[bars.index[i]]=tuple(float(v.iloc[i]) for v in (close,diff,price,gap))
    return out


def daily(names,previous,weekly,cfg):
    """Read only history up to the selection date, in bounded batches."""
    result={}
    start=str((pd.Timestamp(previous)-pd.Timedelta(days=4050 if weekly else 950)).date())
    with radar.db() as c:
        for i in range(0,len(names),50):
            group=names[i:i+50]
            ph=",".join("?"*len(group))
            frames={}
            for s,d,h,l,x in c.execute(f"""SELECT symbol,date,high,low,close FROM price_cache WHERE symbol IN ({ph})
                AND date BETWEEN ? AND ? AND close>0 AND high>=close AND low<=close AND low>0 ORDER BY symbol,date""",(*group,start,previous)):
                frames.setdefault(s,{})[d]=(h,l,x)
            for s,values in frames.items():
                if previous not in values:
                    continue
                f=pd.DataFrame.from_dict(values,orient="index",columns=["High","Low","Close"])
                if weekly:
                    f.index=pd.to_datetime(f.index)
                    f=f.resample("W-FRI").agg(dict(High="max",Low="min",Close="last")).dropna()
                last=indicators(f,cfg)
                if last:
                    result[s]=next(iter(last.values()))
    return result


_base={}


def intraday(names,day,width,cal,cut,live):
    """Keep the completed base history for one active screen. Refresh only the session tail."""
    step=15 if width==15 else 60
    key=(day,width,tuple(names))
    if live and key not in _base:
        _base.clear()
        _base[key]={}
    cache=_base[key] if live else {}
    start=cal.loc[day].market_open
    for i in range(0,len(names),25):
        group=names[i:i+25]
        fresh=[s for s in group if s not in cache]
        warm=[s for s in group if s in cache]
        tf="15m" if step==15 else "1h"
        data=fetch(fresh,tf,"60d" if step==15 else "2y")
        data.update(fetch(warm,tf,"1d"))
        for s,raw in data.items():
            try:
                bars=candles(raw,cal,width,step,cut,True)
                if s in cache:
                    bars=pd.concat([cache[s],bars[bars.index>start]])
                elif live and len(bars)>=100:
                    cache[s]=bars[bars.index<start].tail(800)
                yield s,bars.tail(800)
            except (ValueError,KeyError,TypeError,AttributeError):
                continue


def screening(names,cfg,day,cal,cut,live=False):
    """RSI series at each permitted screen time, shared by live and replay."""
    before=cal.loc[:day].iloc[:-1]
    previous=before.index[-1]
    if cfg["stretch"] in ("1d","1w"):
        if cfg["stretch"]=="1w":
            monday=pd.Timestamp(day)-pd.Timedelta(days=pd.Timestamp(day).weekday())
            previous=before.loc[before.index<monday].index[-1]
        stats=daily(names,str(previous.date()),cfg["stretch"]=="1w",cfg)
        return {s:{cal.loc[previous].market_close:v} for s,v in stats.items()}
    return {s:indicators(bars,cfg,28) for s,bars in intraday(names,day,STRETCH[cfg["stretch"]],cal,cut,live)}


def times(cfg,cal,day,cut):
    session=cal.loc[day]
    start=session.market_open
    before=cal.loc[:day].iloc[:-1]
    if cfg["stretch"]=="1w":
        before=before.loc[before.index<pd.Timestamp(day)-pd.Timedelta(days=pd.Timestamp(day).weekday())]
    slots=[(start,before.market_close.iloc[-1])]
    if cfg["stretch"] not in ("1d","1w"):
        delta=pd.Timedelta(minutes=15) if cfg["stretch"]=="15m" else pd.Timedelta(hours=int(cfg["stretch"][0]))
        stamp=start+delta
        while stamp<session.market_close and stamp<=cut:
            slots.append((stamp,stamp))
            stamp+=delta
    return slots


def add(items,stats,cfg,at,asof):
    existing={i["symbol"] for i in items}
    pool=[]
    covered=0
    for sym,series in stats.items():
        if asof not in series:
            continue
        price,diff,dist,gap=series[asof]
        if not all(float("-inf")<v<float("inf") for v in (price,diff,dist,gap)):
            continue
        covered+=1
        ratios=[v/minimum for on,v,minimum in ((cfg["use_rsi"],diff,cfg["diff"]),
                (cfg["use_price"],dist,cfg["price_min"]),(cfg["use_gap"],gap,cfg["gap_min"])) if on]
        sign=1 if max(ratios)<-1 else -1 if min(ratios)>1 else 0
        if sign and sym not in existing:
            pool.append(dict(symbol=sym,sign=sign,diff=round(diff,2),distance=round(dist,2),gap=round(gap,2),
                             rank=sum(abs(v) for v in ratios),close=price,
                             added=at.tz_convert(ET).isoformat(),asof=asof.tz_convert(ET).isoformat()))
    pool.sort(key=lambda x:(-x["rank"],x["symbol"]))
    items.extend(pool[:max(0,cfg["limit"]-len(items))])
    return covered


def structure(b):
    """Confirm swings two bars later. Require LH/LL or HH/HL before a close through structure."""
    highs,lows,closes=(b[k].to_numpy() for k in ("High","Low","Close"))
    peaks,troughs=[],[]
    used=set()
    breaks,levels,extremes=[],[],[]
    for i,x in enumerate(closes):
        j=i-2
        if j>=2:
            if highs[j]>max(highs[j-2:j]) and highs[j]>=max(highs[j+1:i+1]):
                peaks.append((j,float(highs[j])))
            if lows[j]<min(lows[j-2:j]) and lows[j]<=min(lows[j+1:i+1]):
                troughs.append((j,float(lows[j])))
        sign,level,edge=0,None,None
        if min(len(peaks),len(troughs))>=2:
            h,H=peaks[-1]
            l,L=troughs[-1]
            if i-min(h,l)<=30:
                if H<peaks[-2][1] and L<troughs[-2][1] and h<l:
                    level,edge=H,L
                    if closes[i-1]<=H<x and (1,h) not in used:
                        sign=1
                        used.add((1,h))
                elif H>peaks[-2][1] and L>troughs[-2][1] and l<h:
                    level,edge=L,H
                    if closes[i-1]>=L>x and (-1,l) not in used:
                        sign=-1
                        used.add((-1,l))
        breaks.append(sign)
        levels.append(level)
        extremes.append(edge)
    b["choch"]=breaks
    b["structure"]=levels
    b["extreme"]=extremes


def crosses(bars):
    from ..scanners.scanner_builder import _ema
    if len(bars)<51:
        raise ValueError("Insufficient EMA history")
    b=bars.copy()
    b["fast"]=_ema(b.Close,13)
    b["slow"]=_ema(b.Close,50)
    gap=b.fast-b.slow
    b["cross"]=((gap>0)&(gap.shift()<=0)).astype(int)-((gap<0)&(gap.shift()>=0)).astype(int)
    b.iloc[:50,b.columns.get_loc("cross")]=0
    structure(b)
    return b


def signal(item,b,tf,expected,now,cfg,strict=True):
    if b.index[-1]!=expected:
        raise ValueError("Waiting for completed bar")
    last=b.iloc[-1]
    side=item["sign"]
    out=dict(price=float(last.Close),fast=round(float(last.fast),4),slow=round(float(last.slow),4),
             bar=expected.tz_convert(ET).isoformat(),state="Waiting for crossover")
    added=pd.Timestamp(item["added"])
    if pd.notna(last.structure):
        out["level"]=float(last.structure)
    if expected<=added or now-expected>timedelta(seconds=120):
        return out,None
    recent=b.tail(4)
    recent=recent[recent.index>added]
    recent=recent[recent.index.date==expected.date()]
    change=recent[recent.choch==side]
    cross=recent[recent.cross==side]
    x=float(last.Close)
    if last.cross==side:
        out.update(crossed=True,state="Bullish cross" if side>0 else "Bearish cross")
    if strict:
        if cross.empty or side*(last.fast-last.slow)<=0:
            if not change.empty:
                out["state"]="CHoCH · awaiting EMA cross"
            return out,None
        if change.empty:
            out["state"]="EMA cross · waiting for CHoCH"
            return out,None
        event=change.iloc[-1]
        out["level"]=float(event.structure)
        if (last.cross!=side and last.choch!=side) or side*(x-event.structure)<=0:
            return out,None
        if (side*(recent.loc[change.index[-1]:].Close-event.structure)<=0).any():
            out["state"]="Failed structure break"
            return out,None
        out.update(crossed=True,state="Bullish CHoCH + EMA" if side>0 else "Bearish CHoCH + EMA")
    elif last.cross!=side:
        return out,None
    edge=float(b.Low.tail(4).min() if side>0 else b.High.tail(4).max())
    if strict:
        edge=min(edge,float(event.extreme)) if side>0 else max(edge,float(event.extreme))
    stop=round(edge-side*.01,2)
    risk=side*(x-stop)
    levels=[float(b.High.iloc[-51:-1].max()),float(b.Low.iloc[-51:-1].min())]
    for window in (10,20):
        levels.extend([float(b.High.iloc[-window-1:-1].max()),float(b.Low.iloc[-window-1:-1].min())])
    ahead=sorted((v for v in levels if side*(v-x)>0),reverse=side<0)
    if risk<=0 or risk/x*100>cfg["stop_pct"]:
        out["state"]+=" · stop too wide"
        return out,None
    if not ahead or risk<=0 or side*(ahead[0]-x)<cfg["minimum"]*risk:
        out["state"]+=" · insufficient room"
        return out,None
    if last.Volume<1.5*b.Volume.iloc[-21:-1].mean() or last.Volume<=0 or side*(x-last.Open)<=0:
        out["state"]+=" · volume or candle unconfirmed"
        return out,None
    out.update(stop=stop,target=ahead[0],rr=round(side*(ahead[0]-x)/risk,2))
    return out,dict(symbol=item["symbol"],sign=side,entry=x,stop=stop,target=ahead[0],
                    setup=f"{tf}m EMA13/50 + CHoCH",level=float(event.structure if strict else last.slow))


def confirm(plans,rows,now,dates,policy,close):
    from .mrt_live import validate
    requests=[]
    with radar.db() as c:
        for sym,(item,p) in plans.items():
            try:
                if len(requests)>=5:
                    raise ValueError("Live validation capacity")
                matched,why=radar.liquidity.screen(c,[dict(item,rank=0,sector="")],dates[1],dates[0],policy)
                if not matched:
                    raise ValueError(next(iter(why),"Liquidity unavailable"))
                p["qualified_strikes"]=matched[0]["liquidity"]["qualified"]
                requests.append(radar.shortlist(c,p,now,dates,policy))
            except Exception as exc:
                rows[sym]["state"]+=" · "+str(exc)[:100]
    if not requests:
        return
    try:
        stream=validate(requests,seconds=12,liquidity=True)
    except Exception:
        stream={}
    stamp=datetime.now(ET)
    for sym,expiry,strikes in requests:
        try:
            if stamp>=close or (stamp-datetime.fromisoformat(rows[sym]["bar"])).total_seconds()>120:
                raise ValueError("Expired")
            trade=radar.engine.contract(plans[sym][1],stream.get(sym,{}),strikes,expiry,stamp,policy["minimum"],policy)
            if abs(trade["spot"]-trade["stop"])/trade["spot"]*100>policy["stop_pct"] or trade["option_rr"]<1.5:
                raise ValueError("Live stop or option R/R failed")
            rows[sym].update(trade=trade,published=stamp.isoformat(),state="Confirmed option",expires=min(stamp.timestamp()+30,close.timestamp()))
        except Exception as exc:
            rows[sym]["state"]+=" · "+str(exc)[:100]


@contextmanager
def guard(replay=False):
    with closing(radar._SQLITE_CONNECT(str(radar.DB_PATH)+(".reversal-replay-lock" if replay else ".reversal-lock"),timeout=0)) as lock:
        try:
            lock.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError:
            raise ValueError("A reversal check is already running")
        yield


_history={}


def histories(names,day,tf,cal,start,now):
    key=(day,tf)
    if key not in _history:
        _history.clear()
        _history[key]={}
    cached=_history[key]
    missing=[s for s in names if s not in cached]
    step=1 if tf<=5 else 60 if tf==240 else 15
    try:
        data=radar.minute_batch(missing,now,"5d") if step==1 else fetch(missing,"1h","6mo") if tf==240 else fetch(missing,"15m","1mo")
    except Exception:
        data={}
    for sym,raw in data.items():
        try:
            old=candles(raw,cal,tf,step,start)
            if len(old)>=50:
                cached[sym]=old.tail(250)
        except (ValueError,TypeError,KeyError,AttributeError):
            continue
    return cached


def decision(cfg,day,now,cal,session,items,policy,manual,already):
    start=session.market_open
    tf=cfg["entry"]
    expected=start+((now-start)//pd.Timedelta(minutes=tf))*pd.Timedelta(minutes=tf)
    names=[i["symbol"] for i in items if i["symbol"] not in already]
    rows,plans={},{}
    if not names or expected<=start:
        return rows
    previous=histories(names,day,tf,cal,start,now)
    try:
        quotes=radar.minute_batch(names,now,"1d")
    except Exception:
        quotes={}
    for item in items:
        sym=item["symbol"]
        if sym in already:
            continue
        try:
            if sym not in previous or sym not in quotes:
                raise ValueError("Missing live bars or EMA history")
            current=candles(quotes[sym],cal,tf,1,expected)
            current=current[current.index>start]
            if len(current)!=(expected-start)//pd.Timedelta(minutes=tf):
                raise ValueError("Incomplete session bars")
            rows[sym],plan=signal(item,crosses(pd.concat([previous[sym],current])),tf,expected,now,policy)
            if plan:
                plans[sym]=(item,plan)
        except (ValueError,KeyError,TypeError,AttributeError) as exc:
            rows[sym]=dict(state=str(exc)[:100])
    if len(already)>=cfg["cap"]:
        for sym in plans:
            rows[sym]["state"]="Daily cap reached"
    elif plans:
        dates=[str(d.date()) for d in cal.loc[:day].index[-3:][::-1]]
        confirm(plans,rows,now,dates,policy,session.market_close)
    if rows:
        count=len(already)
        for row in rows.values():
            if row.get("trade"):
                if count>=cfg["cap"]:
                    row.pop("trade")
                    row["state"]="Daily cap reached"
                else:
                    count+=1
    return rows


def record(c,cfg,day,state,now,close):
    for sym,row in state["rows"].items():
        trade=row.get("trade")
        if not row.pop("crossed",False):
            continue
        if not row.get("bar"):
            continue
        bar=datetime.fromisoformat(row["bar"])
        if trade:
            message="ENTRY · REVERSAL · "+radar.engine.message(trade)+" | fixed underlying stop · valid to "+datetime.fromtimestamp(row["expires"],ET).strftime("%H:%M:%S ET")
        else:
            message=f'{sym} {cfg["entry"]}m {row["state"]} at {row["price"]:.2f} · no entry'
        payload=dict(symbol=sym,tf=cfg["entry"],bar=row["bar"],message=message,confirmed=bool(trade))
        if trade:
            payload.update(trade=trade,published=row["published"])
        key=(day,sym,cfg["entry"],row["bar"])
        saved=c.execute("INSERT OR IGNORE INTO reversal_events VALUES(?,?,?,?,?,NULL)",(*key,json.dumps(payload)))
        expires=min(close.timestamp(),row.get("expires",bar.timestamp()+120))
        if saved.rowcount and cfg["telegram"] and trade and now.timestamp()<expires:
            oid=alert_outbox.enqueue_in_transaction(c,message,KEY,dict(expires=expires,event="Entry"))
            c.execute("UPDATE reversal_events SET outbox=? WHERE day=? AND symbol=? AND tf=? AND bar=?",(oid,*key))
    c.execute("INSERT OR REPLACE INTO reversal_sessions VALUES(?,?)",(day,json.dumps(state,allow_nan=False)))


def stops(active,cal,now):
    """Observe full minutes after publication. Never infer an order or fill."""
    if not active:
        return {}
    try:
        data=radar.minute_batch(list(active),now,"1d")
    except Exception:
        return {}
    hits={}
    for sym,event in active.items():
        p=event["trade"]
        try:
            b=candles(data.get(sym),cal,1,1,now)
        except (TypeError,AttributeError,ValueError,KeyError):
            continue
        start=pd.Timestamp(event["published"]).ceil("min")
        for bar in b.loc[b.index>start].itertuples():
            hit=bar.Low<=p["stop"] if p["sign"]>0 else bar.High>=p["stop"]
            goal=bar.High>=p["target"] if p["sign"]>0 else bar.Low<=p["target"]
            if hit or goal:
                action="Both touched · order unknown" if hit and goal else "Stop touched" if hit else "Target touched"
                hits[sym]=dict(event,resolved=action,hit=bar.Index.isoformat())
                break
    return hits


def record_stops(c,day,cfg,state,hits,now,close):
    for sym,event in hits.items():
        p=event["trade"]
        action=event["resolved"]
        if sym in state["rows"]:
            state["rows"][sym].update(state=action,resolved=True)
        c.execute("UPDATE reversal_events SET body=? WHERE day=? AND symbol=? AND tf=? AND bar=?",
                  (json.dumps(event),day,sym,event["tf"],event["bar"]))
        notice=f'EXIT · {sym} · {action} · fixed SL {p["stop"]:.2f} · target {p["target"]:.2f} · {event["hit"][11:16]} ET'
        oid=None
        if cfg["telegram"]:
            oid=alert_outbox.enqueue_in_transaction(c,notice,KEY,dict(expires=min(now.timestamp()+120,close.timestamp()),event="Exit"))
        payload=dict(symbol=sym,tf=0,bar=event["hit"],message=notice,confirmed=False)
        c.execute("INSERT OR IGNORE INTO reversal_events VALUES(?,?,?,?,?,?)",
                  (day,sym,0,event["hit"],json.dumps(payload),oid))


def run(now,manual=False):
    with radar.db() as c:
        cfg=settings(c)
        if not manual and (not cfg["enabled"] or not job_registry.is_enabled(KEY)):
            return
        if not cfg["watchlist"]:
            raise ValueError("Save reversal settings first")
        policy=radar.settings(c)
        policy.update(minimum=max(cfg["rr"],policy["minimum"]),stop_pct=cfg["stop_pct"])
    cal=calendar(now)
    valid=cal.loc[cal.market_close>now]
    if valid.empty:
        return
    session=valid.iloc[0]
    day=str(valid.index[0].date())
    live=session.market_open<=now<session.market_close
    if not manual and (not live or now.second<5):
        return
    with radar.db() as c:
        saved=c.execute("SELECT body FROM reversal_sessions WHERE day=?",(day,)).fetchone()
        state=json.loads(saved[0]) if saved else {}
        if state.get("scope")!=scope(cfg) or manual:
            state=dict(scope=scope(cfg),day=day,items=[],rows={})
        events=[json.loads(b) for b, in c.execute("SELECT body FROM reversal_events WHERE day=?",(day,))]
        already={e["symbol"] for e in events if e["confirmed"]}
        active={e["symbol"]:e for e in events if e.get("trade") and not e.get("resolved")}
    elapsed=max(0,int((now-session.market_open).total_seconds()//60))
    check=elapsed//cfg["interval"]
    due=manual or state.get("check")!=check or (state.get("retry") and elapsed>state.get("attempt",elapsed))
    if not due and (not active or state.get("risk_check")==elapsed):
        return
    hits={} if manual else stops(active,cal,now)
    state["risk_check"]=elapsed
    slots=times(cfg,cal,day,now)
    start,asof=slots[-1]
    items=state["items"]
    if due and len(items)<cfg["limit"] and (state.get("screen")!=str(asof) or
            (not state.get("covered") and elapsed-state.get("last_screen",0)>=15)):
        with radar.db() as c:
            names=symbols(c,cfg)
        stats=screening(names,cfg,day,cal,now,live=live and not manual)
        covered=add(items,stats,cfg,start,asof)
        state.update(universe=len(names),covered=covered,screen=str(asof),last_screen=elapsed)
    state.update(checked=now.isoformat(),check=check)
    bucket=elapsed//cfg["entry"]
    if due and live and bucket and (state.get("bucket")!=bucket or manual or state.get("retry")):
        pending=items
        if state.get("bucket")==bucket and not manual:
            pending=[i for i in items if state["rows"].get(i["symbol"],{}).get("state") in
                     ("Missing live bars or EMA history","Incomplete session bars")]
        rows=decision(cfg,day,now,cal,session,pending,policy,manual,already)
        state["rows"].update(rows)
        state["attempt"]=elapsed
        state["retry"]=any(x["state"] in ("Missing live bars or EMA history","Incomplete session bars") for x in rows.values()) and elapsed%cfg["entry"]<1
        state["bucket"]=bucket
    if manual:
        return state
    with radar.db() as c:
        if settings(c)!=cfg or not job_registry.is_enabled(KEY):
            return
        record_stops(c,day,cfg,state,hits,datetime.now(ET),session.market_close)
        record(c,cfg,day,state,datetime.now(ET),session.market_close)
    if cfg["telegram"]:
        alert_outbox.process_due_alerts(limit=25,source=KEY)


_last_minute = None


def ready(stamp):
    return stamp%60>=5 and int(stamp)//60!=_last_minute and radar.session_due(stamp,570)


def tick():
    global _last_minute
    if job_registry.is_enabled(KEY):
        with guard():
            now=datetime.now(ET)
            run(now)
            if now.second>=5:
                _last_minute=int(now.timestamp())//60


def outcome(plan,minutes,at,cfg):
    """Model next-minute entry, then fixed underlying stop or target, never same-bar entry."""
    future=minutes[minutes.index>at]
    if future.empty:
        return None
    s=plan["sign"]
    x=float(future.Open.iloc[0])
    stop,target=plan["stop"],plan["target"]
    risk=s*(x-stop)
    if risk<=0 or x<=0 or risk/x*100>cfg["stop_pct"] or s*(target-x)<risk*cfg["minimum"] or s*(x-plan["level"])<=0:
        return None
    event=dict(symbol=plan["symbol"],time=at.tz_convert(ET).strftime("%H:%M"),direction="Long" if s>0 else "Short",
               entry=x,stop=stop,target=target)
    for bar in future.itertuples():
        lo,hi=(bar.Low,bar.High) if s>0 else (bar.High,bar.Low)
        if s*(bar.Open-stop)<=0:
            price=bar.Open
            reason="Gap stop"
        elif s*(bar.Open-target)>=0:
            price=target
            reason="Target"
        elif s*(lo-stop)<=0 and s*(hi-target)>=0:
            return dict(event,result="Order unknown",r=None)
        elif s*(lo-stop)<=0:
            price=stop
            reason="Stop"
        elif s*(hi-target)>=0:
            price=target
            reason="Target"
        else:
            continue
        break
    else:
        price=future.Close.iloc[-1]
        reason="Close"
    return dict(event,result=reason,r=round(float(s*(price-x)/risk),2))


def compare(items,cal,day,policy,minute_data,quarter_data,hour_data):
    session=cal.loc[day]
    start,end=session.market_open,session.market_close
    results={(tf,strict):[] for tf in ENTRIES if tf<STRETCH[policy["stretch"]] for strict in (False,True)}
    coverage={tf:0 for tf in ENTRIES}
    for item in items:
        sym=item["symbol"]
        try:
            minutes=candles(minute_data.get(sym),cal,1,1,end)
            minutes=minutes.loc[minutes.index>start]
            if len(minutes)!=(end-start)//pd.Timedelta(minutes=1):
                continue
        except (ValueError,KeyError,TypeError,AttributeError):
            continue
        for tf in ENTRIES:
            if (tf,True) not in results:
                continue
            try:
                step=1 if tf<=5 else 60 if tf==240 else 15
                raw=(minute_data if step==1 else hour_data if step==60 else quarter_data).get(sym)
                old=candles(raw,cal,tf,step,start)
                if len(old)<50:
                    continue
                current=candles(minute_data[sym],cal,tf,1,end)
                b=crosses(pd.concat([old.tail(250),current[current.index>start]]))
                coverage[tf]+=1
                match=b.loc[(b.index>pd.Timestamp(item["added"]))&(b.index<end)&
                            ((b.cross==item["sign"])|(b.choch==item["sign"]))]
                for strict in (False,True):
                    for at in match.index:
                        _,plan=signal(item,b.loc[:at],tf,at,at,policy,strict)
                        if plan:
                            event=outcome(plan,minutes,at,policy)
                            if event:
                                results[tf,strict].append(dict(event,tf=tf,rule="EMA + CHoCH" if strict else "EMA"))
                                break
            except (ValueError,KeyError,TypeError,AttributeError):
                continue
    summary,events=[],[]
    for tf,strict in results:
        picks=sorted(results[tf,strict],key=lambda e:e["time"])[:policy["cap"]]
        scores=[x["r"] for x in picks if x["r"] is not None]
        events.extend(picks)
        summary.append(dict(tf=tf,rule="EMA + CHoCH" if strict else "EMA",coverage=coverage[tf],trades=len(picks),positive=sum(r>0 for r in scores),
                            unknown=len(picks)-len(scores),total=round(sum(scores),2) if scores else None))
    return dict(day=day,shortlisted=len(items),summary=summary,events=events)


def replay(day,now):
    day=datetime.strptime(day,"%Y-%m-%d").date().isoformat()
    cal=calendar(now)
    if (not 0<=(now.date()-datetime.fromisoformat(day).date()).days<=6 or day not in cal.index
            or now<cal.loc[day].market_close):
        raise ValueError("Choose a closed NYSE session from the last seven calendar days")
    with radar.db() as c:
        cfg=settings(c)
        names=symbols(c,cfg)
        cfg["minimum"]=max(cfg["rr"],radar.settings(c)["minimum"])
    end=cal.loc[day].market_close
    stats=screening(names,cfg,day,cal,end)
    items=[]
    for at,asof in times(cfg,cal,day,end):
        add(items,stats,cfg,at,asof)
    selected=[i["symbol"] for i in items]
    if not selected:
        raise ValueError("No qualifying stocks with available historical data")
    width=STRETCH[cfg["stretch"]]
    return compare(items,cal,day,cfg,fetch(selected,"1m","7d"),
                   fetch(selected,"15m","1mo") if width>15 else {},
                   fetch(selected,"1h","6mo") if width>240 else {})
