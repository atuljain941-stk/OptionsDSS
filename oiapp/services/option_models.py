"""Zero-rate scenario models with explicit time units and expiry boundaries.

Prices are estimates, not executable quotes. No fabricated full-day floor or
fallback premium. Callers with actual expiration timestamps should use
remaining_calendar_days; an integer zero alone implies expiration intrinsic.
"""
import math
from functools import lru_cache
from datetime import datetime,timezone


def remaining_calendar_days(expiry_at,asof=None):
    expiry=datetime.fromisoformat(expiry_at.replace('Z','+00:00')) if isinstance(expiry_at,str) else expiry_at
    now=asof or datetime.now(timezone.utc)
    now=datetime.fromisoformat(now.replace('Z','+00:00')) if isinstance(now,str) else now
    if expiry.tzinfo is None or now.tzinfo is None:
        raise ValueError('Expiration and valuation timestamps must include timezone offsets')
    return max(0.,(expiry-now).total_seconds()/86400.)


def _inputs(S,K,days,iv_pct):
    S,K,days,iv=map(float,(S,K,days,iv_pct))
    if not all(map(math.isfinite,(S,K,days,iv))) or min(S,K)<=0 or iv<0:
        raise ValueError('Invalid observed model inputs')
    return S,K,max(0.,days),iv/100.


def _price(S,K,days,iv_pct,call,basis):
    S,K,days,iv=_inputs(S,K,days,iv_pct)
    intrinsic=max(0.,S-K if call else K-S)
    if days==0 or iv==0:
        return intrinsic
    t=days/basis
    d1=(math.log(S/K)+.5*iv*iv*t)/(iv*math.sqrt(t))
    d2=d1-iv*math.sqrt(t)
    cdf=lambda x:.5*(1+math.erf(x/math.sqrt(2)))
    return max(0.,S*cdf(d1)-K*cdf(d2) if call else K*cdf(-d2)-S*cdf(-d1))


@lru_cache(maxsize=32768)
def calendar_price(S,K,T_days,iv_pct,is_call):
    return round(_price(S,K,T_days,iv_pct,is_call,365.),2)


@lru_cache(maxsize=32768)
def trading_price(S,K,T_days,iv_pct,is_call):
    return round(_price(S,K,T_days,iv_pct,is_call,252.),2)


@lru_cache(maxsize=32768)
def calendar_delta(S,K,T_days,iv_pct,is_call):
    S,K,days,iv=_inputs(S,K,T_days,iv_pct)
    if days==0 or iv==0:
        call_delta=1. if S>K else 0. if S<K else .5
    else:
        t=days/365.
        d1=(math.log(S/K)+.5*iv*iv*t)/(iv*math.sqrt(t))
        call_delta=.5*(1+math.erf(d1/math.sqrt(2)))
    return round(call_delta if is_call else call_delta-1,3)


@lru_cache(maxsize=32768)
def gex_gamma(S,K,T_days,iv,r=0.):
    S,K,days,v=_inputs(S,K,T_days,iv)
    if days==0 or v==0:
        return 0.
    t=days/365.  # Calendar days, consistent with expiry timestamps used by GEX callers
    d1=(math.log(S/K)+(float(r)+.5*v*v)*t)/(v*math.sqrt(t))
    return math.exp(-.5*d1*d1)/math.sqrt(2*math.pi)/(S*v*math.sqrt(t))


@lru_cache(maxsize=1024)
def _equity_close(expiration):
    import pandas_market_calendars as mcal
    schedule=mcal.get_calendar('NYSE').schedule(start_date=expiration,end_date=expiration)
    if schedule.empty:
        raise ValueError('No regular equity session on expiry date; use the actual contract timestamp')
    return schedule.iloc[0].market_close.to_pydatetime()


def equity_days_remaining(expiration,asof=None):
    """Standard US equity session close, including early closes. For other
    contract settlement conventions supply a provider timestamp to the helper
    remaining_calendar_days instead of assuming this policy applies.
    """
    return remaining_calendar_days(_equity_close(str(expiration)[:10]),asof)
