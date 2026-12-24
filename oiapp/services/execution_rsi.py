"""Read-only card metrics. Reuse execution candles after alert processing."""
from time import monotonic
import pandas as pd
from . import execution_futures as futures, etf_pullback as pullback, momentum_radar as radar
from .delta_flow import ET, number
from .mrt_bars import schedule_for
from .reversal_monitor import candles, fetch

WIDTHS={"2m":2,"5m":5,"15m":15,"1h":60,"2h":120,"4h":240}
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


def price_distance(bars):
    """Signed (close-EMA13)/Wilder ATR14, using the same cached OHLC bars."""
    if bars is None or len(bars)<501:
        return None
    from ..scanners.scanner_builder import _ema
    close=bars.Close.astype(float)
    previous=close.shift()
    tr=pd.concat([bars.High-bars.Low,(bars.High-previous).abs(),(bars.Low-previous).abs()],axis=1).max(axis=1)
    atr=number(tr.ewm(alpha=1/14,adjust=False).mean().iloc[-1])
    value=number((float(close.iloc[-1])-float(_ema(close,13).iloc[-1]))/atr) if atr and atr>0 else None
    return round(value,2) if value is not None else None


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
        if width==5:
            five=previous_closes(entry.get('5m_raw'),entry['calendar'],end,5,5)
            if five.empty or five.index[-1]!=end:
                continue
            value=diff(five)
            if value is not None:
                result[label]=entry['values'][label]=dict(value=value,bar=end.isoformat())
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
            point=dict(value=value,bar=end.isoformat())
            if width>=15:
                try:
                    prior_bars=entry.get('distance_history',{}).get(label)
                    if prior_bars is not None and not prior_bars.empty:
                        current=candles(base,entry['calendar'],width,unit,end,partial=True)
                        current=current.loc[current.index>previous]
                        joined=pd.concat([prior_bars,current]).sort_index()
                        joined=joined.loc[~joined.index.duplicated(keep='last')]
                        if not joined.empty and joined.index[-1]==end:
                            point['price_atr']=price_distance(joined)
                except (ValueError,KeyError,TypeError,AttributeError):
                    point['price_atr']=None
            result[label]=entry["values"][label]=point
    return result


def warm(inputs,day):
    # The pre-alert path must be guaranteed not to fetch display history.
    # If a 5m request could be admitted, defer build() until after delivery.
    return all(monotonic()<_cache.get((day,s,meta.get("contract")),{}).get("retry",0)
               and monotonic()<_cache.get((day,s,meta.get("contract")),{}).get("five_retry",0)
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
    five_count=int((now-start)//pd.Timedelta(minutes=5))
    five_end=start+five_count*pd.Timedelta(minutes=5) if five_count else cut
    five_due=[s for s,e in entries.items() if e.get('five_end')!=five_end.isoformat()
              and monotonic()>=e.get('five_retry',0)]
    if five_due:
        # Only the newly requested 5m display field needs native 5m history.
        # Existing five readings retain their execution inputs/cache. This is
        # the same post-alert display pipeline, never a page-triggered worker.
        five=fetch(five_due,'5m','30d')
        for s in five_due:
            entries[s]['five_retry']=monotonic()+30
            if s in five and five[s] is not None and not five[s].empty:
                entries[s]['5m_raw']=five[s]
                observed=previous_closes(five[s],cal,five_end,5,5)
                if not observed.empty and observed.index[-1]==five_end:
                    entries[s]['five_end']=five_end.isoformat()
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
        entry['calendar']=cal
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
                entry['distance_history']={}
                try:
                    if q is not None and not q.empty:
                        entry['distance_history']['15m']=candles(q,cal,15,15,cut,partial=True).tail(850)
                except (ValueError,KeyError,TypeError,AttributeError):
                    pass
                for label,width in WIDTHS.items():
                    if width<60:
                        continue
                    entry[label]=previous_closes(hourly.get(s),cal,cut,30 if s in futures.ROOTS else 60,width)
                    try:
                        raw=hourly.get(s)
                        if raw is not None and not raw.empty:
                            entry['distance_history'][label]=candles(raw,cal,width,30 if s in futures.ROOTS else 60,cut,partial=True).tail(850)
                    except (ValueError,KeyError,TypeError,AttributeError):
                        pass
                if all(not entry[k].empty and entry[k].index[-1]==cut for k in WIDTHS if k!='5m'):
                    entry["retry"]=float("inf")
            result[s]=readings(entry,frames,start,cut,now)
        except (KeyError,AttributeError,ValueError,IndexError,TypeError):
            continue
    return result

