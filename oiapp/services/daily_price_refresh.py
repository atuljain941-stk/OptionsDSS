"""Explicit watchlist price refresh; never deletes historical rows."""
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
import sqlite3
import math
import logging

def expected_session():
    now = datetime.now(ZoneInfo("America/New_York"))
    try:
        import exchange_calendars as xc
        import pandas as pd
        cal = xc.get_calendar("XNYS")
        day = pd.Timestamp(now.date())
        session = cal.date_to_session(day, direction="previous")
        if cal.session_close(session).to_pydatetime() > now:
            session = cal.previous_session(session)
        return str(session.date())
    except ImportError:
        day = now.date() - timedelta(days=int(now.hour < 16))
        while day.weekday() >= 5:
            day -= timedelta(days=1)
        return day.isoformat()

def refresh_prices(symbols, db, progress=lambda **kw: None):
    import pandas as pd
    import yfinance as yf
    symbols = sorted(set(symbols))
    session = expected_session()
    end = (datetime.fromisoformat(session).date()+timedelta(days=1)).isoformat()
    latest = {}
    with sqlite3.connect(db, timeout=30) as con:
        for offset in range(0,len(symbols),400):
            batch=symbols[offset:offset+400]
            latest.update(con.execute("SELECT symbol,MAX(date) FROM price_cache WHERE symbol IN ("+",".join("?" for _ in batch)+") AND date<=? AND close>0 GROUP BY symbol",batch+[session]).fetchall())
    groups={}
    for sym in symbols:
        start=min(datetime.fromisoformat(latest.get(sym,session)).date()-timedelta(days=10),datetime.fromisoformat(session).date()-timedelta(days=14))
        groups.setdefault(start.isoformat(),[]).append(sym)
    rows_written=0
    failures={}
    processed=0
    def download(batch,start):
        return yf.download(batch,start=start,end=end,interval="1d",auto_adjust=False,group_by="ticker",threads=4,progress=False,timeout=20)
    def extract(data,sym):
        if data is None or data.empty:return []
        frame=data[sym] if isinstance(data.columns,pd.MultiIndex) and sym in data.columns.get_level_values(0) else data if not isinstance(data.columns,pd.MultiIndex) else None
        if frame is None:return []
        out=[]
        for idx,r in frame.iterrows():
            try:
                dt=pd.Timestamp(idx).date().isoformat()
                vals=[float(r[k]) for k in ("Open","High","Low","Close")]
                if dt>session or not all(math.isfinite(v) and v>0 for v in vals):continue
                o,h,l,c=vals
                if h<max(o,c) or l>min(o,c):continue
                vol=r.get("Volume",0)
                out.append((sym,dt,o,h,l,c,int(vol) if pd.notna(vol) else 0))
            except (ValueError,TypeError,KeyError):continue
        return out
    for start,group in groups.items():
        for offset in range(0,len(group),50):
            batch=group[offset:offset+50]
            try:data=download(batch,start)
            except Exception as exc:
                data=None
                logging.getLogger(__name__).warning("Price batch failed: %s",exc)
            rows=[]
            for sym in batch:
                try:
                    got=extract(data,sym)
                    if not got or max(r[1] for r in got)<session:
                        retry=extract(download([sym],start),sym)
                        if retry:got=retry
                    if not got:failures[sym]="No valid OHLC returned"
                    rows.extend(got)
                except Exception as exc:failures[sym]=str(exc)[:200]
            if rows:
                with sqlite3.connect(db,timeout=30) as con:
                    con.executemany("INSERT INTO price_cache(symbol,date,open,high,low,close,volume) VALUES(?,?,?,?,?,?,?) ON CONFLICT(symbol,date) DO UPDATE SET open=excluded.open,high=excluded.high,low=excluded.low,close=excluded.close,volume=excluded.volume",rows)
                rows_written+=len(rows)
            processed+=len(batch)
            progress(processed=processed,rows=rows_written,message=f"Processed {processed}/{len(symbols)}; {rows_written} candles written")
    current=set()
    with sqlite3.connect(db,timeout=30) as con:
        for offset in range(0,len(symbols),400):
            batch=symbols[offset:offset+400]
            current.update(r[0] for r in con.execute("SELECT symbol FROM price_cache WHERE date=? AND close>0 AND symbol IN ("+",".join("?" for _ in batch)+")",[session]+batch))
    from ..scanners import scanner_builder as sb
    with sb._bulk_daily_history_lock:
        sb._bulk_daily_history_cache.clear()
    sb._local_daily_history_cached.cache_clear()
    sb._resampled_history_cached.cache_clear()
    sb._fetch_history_cached.cache_clear()
    return dict(current=len(current),session=session,rows=rows_written,stale_symbols=sorted(set(symbols)-current),sample_errors=failures,processed=processed)
