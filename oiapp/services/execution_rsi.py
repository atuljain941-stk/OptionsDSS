"""Read-only card metrics. Reuse execution candles after alert processing."""
from time import monotonic
import pandas as pd
from . import execution_futures as futures, etf_pullback as pullback, momentum_radar as radar
from .delta_flow import ET, number
from .mrt_bars import schedule_for
from .reversal_monitor import candles, fetch

WIDTHS={"2m":2,"15m":15,"1h":60,"2h":120,"4h":240}
_cache={}


def diff(close):
    from ..scanners.scanner_builder import _ema,_rsi
    if len(close)<501:
        return None
    rsi=_rsi(close.astype(float),14)
    if rsi.count()<500:
        return None
    value=number((rsi-_ema(rsi,90)).iloc[-1])
    return round(value,2) if value is not None else None


def previous_closes(raw,calendar,cut,step,width):
    if raw is None or raw.empty:
        return pd.Series(dtype=float)
    return candles(raw,calendar,width,step,cut,partial=True).Close.tail(850)


def readings(entry,frames,start,previous,now):
    """Index the display by the candle close, always anchored to the 09:30 open."""
    two,quarter,hour,_=frames
    result={}
    for label,width in WIDTHS.items():
        span=pd.Timedelta(minutes=width)
        count=int((now-start)//span)
        end=start+count*span if count else previous
        cached=entry.setdefault("values",{}).get(label)
        if cached and cached["bar"]==end.isoformat():
            result[label]=cached
            continue
        base=two if width==2 else quarter if width==15 else hour
        unit=min(width,60)
        step=pd.Timedelta(minutes=unit)
        today=base.Close.loc[(base.index>=start)&(base.index+step<=end)]
        if count:
            expected=pd.date_range(start,periods=count*(width//unit),freq=step)
            if not today.index.tz_convert(ET).equals(expected.tz_convert(ET)):
                continue
            today=today.iloc[width//unit-1::width//unit]
        prior=entry.get(label)
        if prior is None or prior.empty or prior.index[-1]!=previous:
            continue
        value=diff(pd.concat([prior,today]))
        if value is not None:
            result[label]=entry["values"][label]=dict(value=value,bar=end.isoformat())
    return result


def warm(inputs,day):
    return all(monotonic()<_cache.get((day,s,meta.get("contract")),{}).get("retry",0)
               for s,(_,meta) in inputs.items())


def build(inputs,day,previous,now):
    """One bounded prior-history cache for the selected slots and contracts."""
    if not inputs:
        return {}
    cal=schedule_for(now.year-2,day)
    start=cal.loc[day].market_open.tz_convert(ET)
    cut=cal.loc[previous].market_close.tz_convert(ET)
    ids={s:(day,s,meta.get("contract")) for s,(_,meta) in inputs.items()}
    for old in _cache.keys()-set(ids.values()):
        del _cache[old]
    entries={s:_cache.setdefault(key,{}) for s,key in ids.items()}
    cold=[s for s,e in entries.items() if monotonic()>=e.get("retry",0)]
    equities=[s for s in cold if s not in futures.ROOTS]
    if equities:
        pullback.seeds(equities,day,previous)
    hourly={}
    missing=[]
    for s in equities:
        try:
            from .market_data_access import history
            raw=history(s,"1h")
            if raw is not None:
                raw=raw.loc[raw.index<start]
            if raw is not None and len(raw)>=1800 and raw.index[-1].date()==cut.date():
                hourly[s]=raw
                continue
        except Exception:
            pass
        missing.append(s)
    if missing:
        hourly.update(fetch(missing,"1h","2y"))
    contracts={s:inputs[s][1]["stream"] for s in cold if s in futures.ROOTS}
    if contracts:
        hourly.update(futures.card_history(contracts,now))
    result={}
    for s,(frames,meta) in inputs.items():
        entry=entries[s]
        try:
            if s in cold:
                entry["retry"]=monotonic()+1800
                entry.pop("values",None)
                with radar._BAR_LOCK:
                    warmup=radar._ETF_WARMUP.get(now.date(),{}).get(s)
                prior=warmup.Close if warmup is not None else frames[0].Close
                prior=prior.loc[prior.index<start].copy()
                prior.index=prior.index+pd.Timedelta(minutes=2)
                entry["2m"]=prior.tail(850)
                q=meta.get("15m") if s in futures.ROOTS else pullback.prior_quarters(day,s)
                entry["15m"]=previous_closes(q,cal,cut,15,15)
                for label,width in list(WIDTHS.items())[2:]:
                    entry[label]=previous_closes(hourly.get(s),cal,cut,30 if s in futures.ROOTS else 60,width)
                if all(not entry[k].empty and entry[k].index[-1]==cut for k in WIDTHS):
                    entry["retry"]=float("inf")
            result[s]=readings(entry,frames,start,cut,now)
        except (KeyError,AttributeError,ValueError,IndexError,TypeError):
            continue
    return result
