"""Align cached hourly bar starts to NYSE sessions; reject ambiguous timestamps."""
import pandas as pd
from datetime import datetime
from .delta_flow import ET

def completed(frame,tf,now=None):
    if frame is None or frame.empty:return None
    import pandas_market_calendars as mcal
    now=pd.Timestamp(now or datetime.now(ET))
    df=frame.copy().sort_index()
    idx=pd.DatetimeIndex(df.index)
    if tf in ("1h","2h","4h"):
        if idx.tz is None:
            # scanner_builder stores yfinance exchange-local wall time via strftime.
            idx=idx.tz_localize("America/New_York",ambiguous="NaT",nonexistent="NaT")
            if idx.isna().any():return None
        df.index=idx.tz_convert("America/New_York")
    schedule=mcal.get_calendar("NYSE").schedule(start_date=idx[0].date(),end_date=now.date())
    rows=[]; stamps=[]
    for day,s in schedule.iterrows():
        start=s.market_open; end=s.market_close
        if tf in ("1d","1w"):
            if end>now:continue
            part=df[[x.date()==day.date() for x in idx]]
            if len(part)==1:rows.append(part.iloc[0]);stamps.append(day)
            continue
        step=pd.Timedelta(hours=int(tf[0]))
        for left in pd.date_range(start,end,freq=step,inclusive="left"):
            right=min(left+step,end)
            if right>now:continue
            part=df[(df.index>=left)&(df.index<right)]
            expected=pd.date_range(left,right,freq="1h",inclusive="left")
            if list(part.index)!=list(expected):continue
            rows.append(dict(Open=part.Open.iloc[0],High=part.High.max(),Low=part.Low.min(),Close=part.Close.iloc[-1],Volume=part.Volume.sum()));stamps.append(left)
    if not rows:return None
    out=pd.DataFrame(rows,index=stamps)
    if tf=="1w":
        out=out.resample("W-FRI").agg(dict(Open="first",High="max",Low="min",Close="last",Volume="sum")).dropna()
        if len(out) and out.index[-1].date()>=now.date():out=out.iloc[:-1]
    return out
