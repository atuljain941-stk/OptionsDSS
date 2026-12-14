"""Opt-in daily forward collection using existing bounded collectors."""
from datetime import datetime
from .delta_flow import ET
from .next_session_flow import resolve_expiry

def start_daily():
    import pandas_market_calendars as mcal
    from . import delta_flow_live as flow
    now=datetime.now(ET)
    schedule=mcal.get_calendar("NYSE").schedule(start_date=now.date(),end_date=now.date())
    if schedule.empty or not schedule.iloc[0]["market_open"].timestamp()<=now.timestamp()<schedule.iloc[0]["market_close"].timestamp():
        return
    errors=[]
    for mode,selection in (("today","today"),("next","next")):
        for symbol in ("SPY","QQQ","IWM"):
            try:
                flow.start(symbol,10,mode,570,selection)
            except Exception as exc:
                errors.append(f"{symbol}/{selection}: {exc}")
    if errors:
        raise RuntimeError("; ".join(errors))
