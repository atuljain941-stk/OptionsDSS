"""Completed setup bars only; event baselines exclude the event candle."""
from .mrt_engine import technical

def detect(df, config):
    from .technical_access import technical_series
    tf = config.get("tf","1d")
    t=technical(df,tf,filters=("rsi",))
    if not t or t["rsidiff90"] is None:return None
    series,atr=technical_series(df,tf)
    c,h,l,o,v,e=[series[k] for k in ("close","high","low","open","volume","ema13")]
    look=int(config.get("event_lookback",5))
    if not 1<=look<=20:raise ValueError("Invalid event lookback")
    setups=config.get("setups",["breakout","retest","trend","gap","candle"])
    triggers=config.get("trend_indicators",["rsi","gap","pullback"])
    if any(k not in ("rsi","gap","pullback") for k in triggers): raise ValueError("Invalid trend indicators")
    events=[]
    if not setups or any(k not in ("breakout","retest","trend","gap","candle") for k in setups): raise ValueError("Select valid momentum setups")
    for i in range(len(df)-look,len(df)):
        a=float(atr.iloc[i-1]); avg=float(v.iloc[i-20:i].mean())
        if a<=0 or avg<=0:continue
        rv=float(v.iloc[i]/avg); span=float(h.iloc[i]-l.iloc[i])
        prev=float(c.iloc[i-1]); opening=float(o.iloc[i]); closing=float(c.iloc[i])
        for sign,bias in ((1,"bullish"),(-1,"bearish")):
            if sign*(c.iloc[-1]-opening)<=0:continue
            level=float(h.iloc[i-20:i].max() if sign==1 else l.iloc[i-20:i].min())
            from ..scanners.scanner_builder import _tv_sr_channels
            prior=df.iloc[:i]
            ctx={"timeframes":{tf:{"series":{k.lower():prior[k] for k in ("Open","High","Low","Close")}}}}
            zones=_tv_sr_channels(ctx,tf_default=tf) if rv>=float(config.get("rvol",1.5)) and ("breakout" in setups or "retest" in setups) else []
            if tf=="1d" and rv>=float(config.get("rvol",1.5)) and ("breakout" in setups or "retest" in setups):
                for higher_tf,rule in (("1w","W-FRI"),("1m","ME")):
                    higher=prior.resample(rule).agg({"Open":"first","High":"max","Low":"min","Close":"last"}).dropna().iloc[:-1]
                    if len(higher)<20:continue
                    ctx_h={"timeframes":{higher_tf:{"series":{k.lower():higher[k] for k in ("Open","High","Low","Close")}}}}
                    zones.extend(_tv_sr_channels(ctx_h,tf_default=higher_tf))
            crossed=[float(z["hi"] if sign==1 else z["lo"]) for z in zones if sign*(prev-float(z["hi"] if sign==1 else z["lo"]))<=0 and sign*(closing-float(z["hi"] if sign==1 else z["lo"]))>0]
            if crossed: level=min(crossed,key=lambda x:abs(x-closing))
            boundary=float(l.iloc[i] if sign==1 else h.iloc[i])
            held=sign*(c.iloc[-1]-level)>0
            if sign*(prev-level)<=0 and sign*(closing-level)>0 and held and rv>=float(config.get("rvol",1.5)):
                retest=i<len(df)-1 and any(abs(float(x)-level)<=.5*a for x in (l if sign==1 else h).iloc[i+1:]) and all(sign*(x-level)>=0 for x in c.iloc[i+1:])
                kind="retest" if retest and "retest" in setups else "breakout"
                if kind in setups:events.append((i,kind,bias,level,rv))
            gap=sign*(opening-prev)
            if "gap" in setups and gap>=max(prev*float(config.get("gap_pct",2))/100,a*float(config.get("gap_atr",.75))) and rv>=float(config.get("rvol",1.5)) and sign*(closing-opening)>=0:
                mid=(opening+prev)/2
                if all(sign*(x-mid)>=0 for x in (l if sign==1 else h).iloc[i:]):events.append((i,"gap",bias,mid,rv))
            if "candle" in setups and span>=a*float(config.get("candle_atr",1.5)) and sign*(closing-opening)>=span*float(config.get("body_pct",70))/100 and rv>=float(config.get("rvol",1.5)) and (h.iloc[i]-closing if sign==1 else closing-l.iloc[i])<=.2*span and sign*(c.iloc[-1]-boundary)>0:
                events.append((i,"candle",bias,boundary,rv))
    trend_hits=[]
    if "trend" in setups:
        for sign,bias in ((1,"bullish"),(-1,"bearish")):
            hits=[]
            if "rsi" in triggers and sign*t["rsidiff90"]>=float(config.get("rsi",10)):hits.append("RSIDiff90")
            if "gap" in triggers and sign*t["ema_gap"]>=float(config.get("gap",.75)):hits.append("EMA separation")
            if "pullback" in triggers and 0<sign*t["stretch"]<=float(config.get("stretch",1.5)) and sign*(e.iloc[-1]-e.iloc[-6])>0:hits.append("EMA pullback")
            if hits and sign*(c.iloc[-1]-e.iloc[-1])>0:trend_hits.append((bias,hits))
    directions={x[2] for x in events}|{x[0] for x in trend_hits}
    if len(directions)!=1:return None
    if events:
        i,kind,bias,level,rv=max(events,key=lambda x:x[0])
        t.update(bias=bias,setup=kind,event_date=str(df.index[i].tz_convert("America/New_York") if df.index.tz is not None else df.index[i])[:10],event_rvol=rv,level=level)
    elif trend_hits:
        t.update(bias=trend_hits[0][0],setup="trend",event_date=None,level=t["ema13"])
    else:return None
    t["matched_setups"]=sorted({x[1] for x in events}|({"trend"} if trend_hits else set()))
    t["trend_triggers"]=trend_hits[0][1] if trend_hits else []
    return t

def momentum_score(e, bias, atr, local, weekly, min_score=65, fresh=False):
    w=e.get("windows",{}).get("event" if fresh else "5",{})
    support=(w.get("support") or {}).get("state")
    opposite=(w.get("opposite") or {}).get("state")
    parts={"technical":30,"weekly":10 if weekly=="aligned" else 0,"support_oi":20 if support=="build" else 10 if support=="stable" else 0,"opposite_oi":15 if opposite=="unwind" else 5 if opposite=="stable" else 0,"local_alignment":10 if local["confirmation"] else 0}
    adverse=local["contradiction"]
    missing=[]
    for name,weight in (("oi",5),("gamma",5),("delta",5)):
        shift=e.get("migration",{}).get(name,{}).get("shift")
        good=shift is not None and (shift>=-.5*atr if bias=="bullish" else shift<=.5*atr)
        parts[name+"_migration"]=weight if good else 0
        if shift is None:missing.append(name)
        elif not good:adverse=True
    qualified=not adverse and local["confirmation"] and support in ("stable","build") and opposite in ("stable","unwind") and (not fresh or support=="build" or opposite=="unwind") and sum(parts.values())>=min_score
    return dict(score=sum(parts.values()),components=parts,qualified=qualified,adverse=adverse,missing_migrations=missing)


def discovery_tags(ctx, compressed):
    """Classify an evaluated daily Scanner Builder snapshot without re-running indicators."""
    d = ctx["timeframes"]["1d"]["series"]
    close, atr = d["close"], d["atr"]
    x, a = float(close.iloc[-1]), float(atr.iloc[-1])
    if not 0 < a < x or not atr.iloc[-2] > 0:
        raise ValueError("Invalid ATR")
    move = (x-close.iloc[-2])/atr.iloc[-2]
    trend = (x-close.iloc[-6])/a
    tags = []
    if abs(move) >= 1.2:
        tags.append("Impulse")
    if abs(trend) >= 2 and trend*(ctx["ema13"]-ctx["ema50"]) > 0:
        tags.append("Trend")
    if abs(x-ctx["ema13"]) >= 2*a:
        tags.append("Extended")
    if ctx["rsi14"] >= 70:
        tags.append("Overbought")
    if ctx["rsi14"] <= 30:
        tags.append("Oversold")
    if compressed:
        tags.append("Compression")
    return tags, float(len(tags)+abs(move)+abs(trend)/2)
