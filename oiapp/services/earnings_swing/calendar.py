"""NYSE sessions in UTC; 4h buckets anchor at 09:30 New York."""
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from zoneinfo import ZoneInfo
import pandas as pd

ET = ZoneInfo('America/New_York')
UTC = timezone.utc


def instant(value):
    stamp = pd.Timestamp(value)
    if stamp.tzinfo is None:
        raise ValueError('Timestamp must include a timezone offset')
    return stamp.tz_convert('UTC').to_pydatetime()


def iso(value):
    return instant(value).isoformat(timespec='microseconds')


@lru_cache(maxsize=24)
def sessions(start, end):
    import pandas_market_calendars as mcal
    return mcal.get_calendar('NYSE').schedule(start_date=start, end_date=end)


def around(now, back=400, forward=100):
    day = instant(now).astimezone(ET).date()
    return sessions(str(day-timedelta(days=back)), str(day+timedelta(days=forward)))


def reaction(event_time):
    t = pd.Timestamp(instant(event_time))
    schedule = around(t, 7, 14)
    day = str(t.tz_convert('America/New_York').date())
    today = schedule.loc[day:day]
    if not today.empty:
        row = today.iloc[0]
        if t < row.market_open:
            return day, 'before-open'
        if t < row.market_close:
            return day, 'in-session'
    following = schedule.loc[schedule.market_open > t]
    if following.empty:
        raise ValueError('No reaction session available')
    return str(following.index[0].date()), 'after-close' if not today.empty else 'non-session'


def is_open(now):
    t = pd.Timestamp(instant(now))
    s = around(t, 2, 2)
    return bool(((s.market_open <= t) & (t < s.market_close)).any())


def expected_end(now, tf):
    t = pd.Timestamp(instant(now))
    s = around(t, 14, 2)
    ends = []
    for _, row in s.iterrows():
        if tf == '1d':
            ends.append(row.market_close)
        else:
            left = row.market_open
            while left < row.market_close:
                right = min(left+pd.Timedelta(hours=4), row.market_close)
                ends.append(right)
                left = right
    done = [x for x in ends if x <= t]
    return max(done).to_pydatetime() if done else None


def horizon_end(entry_time, holding_sessions):
    t = pd.Timestamp(instant(entry_time))
    s = around(t, 2, max(100, holding_sessions*3))
    future = s.loc[s.market_close > t]
    return future.iloc[holding_sessions-1].market_close.to_pydatetime()


def complete(frame, tf, now):
    """Daily index is a session label. Intraday index is hourly bar OPEN.

    Short final buckets are retained, including 13:30–16:00 and early closes,
    only when every expected hourly component exists. Output index is bar END.
    """
    columns = ['Open', 'High', 'Low', 'Close', 'Volume']
    if frame is None or frame.empty:
        return pd.DataFrame(columns=columns)
    df = frame[columns].copy().sort_index()
    if df.index.has_duplicates:
        raise ValueError('Duplicate price bars')
    numeric = df.apply(pd.to_numeric, errors='coerce')
    if numeric.isna().any().any() or not (numeric[['Open','High','Low','Close']] > 0).all().all():
        raise ValueError('Invalid price bars')
    if ((numeric.High < numeric[['Open','Close','Low']].max(axis=1)) |
        (numeric.Low > numeric[['Open','Close','High']].min(axis=1)) | (numeric.Volume < 0)).any():
        raise ValueError('Invalid OHLC or volume')
    df = numeric
    now = pd.Timestamp(instant(now))
    dates = pd.DatetimeIndex(df.index)
    start = str(dates.min().date()-timedelta(days=7))
    schedule = sessions(start, str(now.date()+timedelta(days=7)))
    records = []
    if tf == '1d':
        labels = dates.strftime('%Y-%m-%d')
        for label, (_, row) in zip(labels, df.iterrows()):
            session = schedule.loc[label:label]
            if not session.empty and session.iloc[0].market_close <= now:
                records.append(dict(row, end=session.iloc[0].market_close))
    elif tf == '4h':
        if dates.tz is None:
            raise ValueError('Hourly bar timestamps require timezone offsets')
        df.index = dates.tz_convert('UTC')
        for _, session in schedule.iterrows():
            left = session.market_open
            while left < session.market_close:
                right = min(left+pd.Timedelta(hours=4), session.market_close)
                required = pd.date_range(left, right, freq='1h', inclusive='left')
                part = df.reindex(required)
                if right <= now and not part.isna().any().any():
                    records.append(dict(Open=part.Open.iloc[0], High=part.High.max(),
                                        Low=part.Low.min(), Close=part.Close.iloc[-1],
                                        Volume=part.Volume.sum(), end=right))
                left = right
    else:
        raise ValueError('Confirmation timeframe must be 1d or 4h')
    if not records:
        return pd.DataFrame(columns=columns)
    return pd.DataFrame(records).set_index('end').sort_index()
