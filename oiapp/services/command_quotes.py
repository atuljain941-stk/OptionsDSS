"""On-demand Yahoo quotes for the Command Center. No DB writes or polling jobs."""
import logging
import threading
import time
from datetime import datetime

import pandas as pd

from .delta_flow import ET
from .yf_session import yf

MARKETS = ("SPY", "QQQ", "IWM", "^VIX", "^TNX", "DX-Y.NYB", "CL=F")
LOG = logging.getLogger(__name__)


def download(symbols, intraday):
    if yf is None:
        return {}
    frame = yf.download(
        list(symbols), group_by="ticker", auto_adjust=False, progress=False,
        period="5d" if intraday else "1mo", interval="1m" if intraday else "1d",
        threads=4, prepost=intraday, ignore_tz=not intraday, timeout=6,
    )
    result = {}
    for sym in symbols:
        try:
            series = frame[sym]["Close"]
            prices = pd.to_numeric(series, errors="coerce").dropna().sort_index()
            prices = prices[(prices > 0) & (prices < float("inf"))]
            if prices.empty:
                continue
            if intraday:
                # Never assume that a timezone-naive minute stamp is Eastern.
                prices.index = prices.index.tz_convert(ET)
                result[sym] = prices
            else:
                result[sym] = {stamp.date(): float(price) for stamp,price in prices.items()}
        except (KeyError, TypeError, ValueError, AttributeError):
            continue
    return result


def fetch(symbols, intraday):
    try:
        return download(symbols, intraday)
    except Exception:
        LOG.warning("Yahoo Command Center batch failed (intraday=%s)", intraday, exc_info=True)
        return {}


class QuoteCache:
    """One refresh per process. Other open tabs reuse the last complete result."""
    def __init__(self):
        self.lock = threading.Lock()
        self.next_refresh = self.next_daily = 0
        self.daily = {}
        self.quotes = {}
        self.date = None

    def read(self):
        now = datetime.now(ET)
        if time.monotonic() >= self.next_refresh and self.lock.acquire(blocking=False):
            try:
                if time.monotonic() >= self.next_refresh:
                    minute = fetch(MARKETS, True)
                    if self.date != now.date() or time.monotonic() >= self.next_daily:
                        self.daily.update(fetch(MARKETS, False))
                        self.next_daily = time.monotonic() + (900 if len(self.daily)==len(MARKETS) else 90)
                        self.date = now.date()
                    self.update(minute,datetime.now(ET))
                    self.next_refresh = time.monotonic()+25
            finally:
                self.lock.release()
        now = datetime.now(ET)
        rows = []
        for sym, item in self.quotes.items():
            age = int((now-item["stamp"]).total_seconds())
            rows.append(dict(item,stamp=item["stamp"].isoformat(),age=age,
                             recent=item["received"] and 0<=age<180))
        return dict(quotes=rows,loading=self.lock.locked())

    def update(self, minute, now):
        latest = {}
        for sym in MARKETS:
            old = self.quotes.get(sym)
            daily = self.daily.get(sym,{})
            bars = minute.get(sym)
            stamp = None
            if bars is not None:
                valid = bars[bars.index<=now]
                if not valid.empty:
                    stamp,price = valid.index[-1],float(valid.iloc[-1])
            if old and old["source"]=="minute" and (stamp is None or stamp<old["stamp"]):
                latest[sym] = dict(old,received=False)
                continue
            received = stamp is not None
            if not received:
                days = [d for d in daily if d<=now.date()]
                if not days:
                    continue
                day = max(days)
                price = daily[day]
                stamp = datetime.combine(day,datetime.min.time(),tzinfo=ET)
            prior = sorted((d for d in daily if d<stamp.date()),reverse=True)
            def change(n):
                if len(prior)<n or (stamp.date()-prior[n-1]).days>n+5:
                    return None
                return round(100*(price/daily[prior[n-1]]-1),2)
            latest[sym] = dict(symbol=sym,stamp=stamp,price=price,received=received,
                               source="minute" if received else "daily",d1=change(1),d5=change(5))
        self.quotes = latest


cache = QuoteCache()
