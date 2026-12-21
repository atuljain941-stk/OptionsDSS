"""US market timestamps, independent of the host's timezone."""
from datetime import datetime
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')


def market_now():
    return datetime.now(ET)


def market_today(asof=None):
    stamp = asof or market_now()
    if stamp.tzinfo is None:
        raise ValueError('As-of timestamp requires an explicit timezone')
    return stamp.astimezone(ET).date()


def parse_market_stamp(value):
    """Legacy naive captures were ET; new captures carry their UTC offset."""
    stamp = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    return stamp.replace(tzinfo=ET) if stamp.tzinfo is None else stamp.astimezone(ET)


def session_bounds(day):
    from .option_models import _equity_close
    import pandas_market_calendars as mcal
    schedule = mcal.get_calendar('NYSE').schedule(start_date=str(day), end_date=str(day))
    if schedule.empty:
        return None
    return schedule.iloc[0].market_open.to_pydatetime(), _equity_close(str(day))


def sqlite_epoch(column='fetch_ts'):
    """SQLite expression matching parse_market_stamp for legacy ET captures.

    US DST rules since 2007. Legacy timestamps in the DST fall-back hour are
    ambiguous; no regular-session trade decisions are reconstructed there.
    """
    if column not in ('fetch_ts','o.fetch_ts'):
        raise ValueError('Unapproved timestamp column')
    c=column
    suffix=f"CASE WHEN substr({c},6,5)>='03-01' AND date({c})>=date(substr({c},1,4)||'-03-01','weekday 0','+7 days') AND date({c})<date(substr({c},1,4)||'-11-01','weekday 0') THEN '-04:00' ELSE '-05:00' END"
    return f"julianday(CASE WHEN substr({c},-6,1) IN ('+','-') OR lower(substr({c},-1))='z' THEN {c} ELSE {c}||({suffix}) END)"
