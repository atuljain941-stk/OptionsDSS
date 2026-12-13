"""Session-aligned completed candles, vectorized and read-only."""
import pandas as pd
from datetime import datetime,timedelta
from functools import lru_cache
from .delta_flow import ET

@lru_cache(maxsize=8)
def schedule_for(year,end):
    import pandas_market_calendars as mcal
    return mcal.get_calendar("NYSE").schedule(start_date=f"{year}-01-01",end_date=end)

def completed(frame,tf,now=None):
    if frame is None or frame.empty:return None
    now=pd.Timestamp(now or datetime.now(ET))
    df=frame.copy().sort_index()
    idx=pd.DatetimeIndex(df.index)
    intraday=tf in ("1h","2h","4h")
    if intraday:
        if idx.tz is None:idx=idx.tz_localize("America/New_York",ambiguous="NaT",nonexistent="NaT")
        if idx.isna().any():return None
        idx=idx.tz_convert("America/New_York")
    days=pd.DatetimeIndex(idx.date)
    schedule=schedule_for(int(days.min().year),(now.date()+timedelta(days=7)).isoformat())
    df.index=idx
    opens=pd.Series(days.map(schedule.market_open),index=df.index)
    ends=pd.Series(days.map(schedule.market_close),index=df.index)
    if not intraday:
        mask=(ends<=now).to_numpy() & ~days.duplicated(keep=False)
        out=df.loc[mask].copy()
        out.index=days[mask]
        if tf=="1w":
            agg=dict(Open="first",High="max",Low="min",Close="last",Volume="sum")
            out=out.resample("W-FRI").agg(agg).dropna()
            if len(out):
                week=out.index[-1]
                sessions=schedule.loc[week-timedelta(days=4):week]
                if sessions.empty or sessions.market_close.max()>now:out=out.iloc[:-1]
        return out
    utc=idx.tz_convert("UTC")
    elapsed=(pd.Series(utc,index=idx)-opens).dt.total_seconds()
    step=int(tf[0])*3600
    left=opens+pd.to_timedelta((elapsed//step)*step,unit="s")
    right=left+pd.Timedelta(seconds=step)
    right=right.where(right<=ends,ends)
    valid=(elapsed>=0)&(elapsed%3600==0)&(pd.Series(utc,index=idx)<ends)&(right<=now)
    work=df.loc[valid].copy()
    work["_left"]=left.loc[valid].array
    work["_right"]=right.loc[valid].array
    work["_stamp"]=work.index
    grouped=work.groupby("_left")
    out=grouped.agg(Open=("Open","first"),High=("High","max"),Low=("Low","min"),Close=("Close","last"),Volume=("Volume","sum"),count=("_stamp","size"),unique=("_stamp","nunique"),end=("_right","first"))
    expected=((out.end-out.index).dt.total_seconds()/3600).apply(__import__("math").ceil)
    return out.loc[(out["count"]==expected)&(out["unique"]==expected),["Open","High","Low","Close","Volume"]]
