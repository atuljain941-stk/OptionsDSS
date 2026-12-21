"""Observed near-ATM option-IV rank, separate from realized volatility."""
from collections import defaultdict
from datetime import date,timedelta
import math
import sqlite3
from .market_data_access import connection
from .market_clock import market_today


def from_observations(rows):
    """Comparable 15-60 DTE tenor nearest 30 days, then nearest ATM strike.
    One source-preferred observation per contract/date; at most 252 dates.
    """
    groups=defaultdict(list)
    for row in rows:
        try:
            day=date.fromisoformat(row['date'])
            expiry=date.fromisoformat(row['expiration'])
            iv=float(row['iv']);spot=float(row['underlying']);strike=float(row['strike'])
            if not all(map(math.isfinite,(iv,spot,strike))) or min(iv,spot,strike)<=0 or not 15<=(expiry-day).days<=60:
                continue
            groups[day.isoformat()].append(dict(row))
        except (ValueError,TypeError,KeyError):
            continue
    history=[]
    for day,values in sorted(groups.items()):
        expiry=min({r['expiration'] for r in values},key=lambda e:(abs((date.fromisoformat(e)-date.fromisoformat(day)).days-30),e))
        values=[r for r in values if r['expiration']==expiry]
        spot=sorted(float(r['underlying']) for r in values)[len(values)//2]
        strike=min({float(r['strike']) for r in values},key=lambda k:abs(k-spot))
        selected=[r for r in values if float(r['strike'])==strike]
        weights=[max(1.,float(r.get('oi') or 0)) for r in selected]
        value=sum(float(r['iv'])*w for r,w in zip(selected,weights))/sum(weights)*100
        history.append((day,value))
    history=history[-252:]
    out={'iv_rank':None,'iv_percentile':None,'iv_rank_source':'unavailable',
         'iv_history_points':len(history),'iv_observation_date':history[-1][0] if history else None,
         'iv_history_policy':'Nearest 30-day tenor within 15-60 DTE; nearest ATM listed strike, OI-weighted call/put IV; at least 60 observed dates'}
    if not history:
        return out
    current=history[-1][1];values=[v for _,v in history]
    out['observed_atm_iv_pct']=current
    if len(history)<60 or max(values)==min(values):
        return out
    out.update(iv_rank=round((current-min(values))/(max(values)-min(values))*100,2),
               iv_percentile=round(sum(v<=current for v in values)/len(values)*100,2),
               iv_rank_source='observed_atm_iv_30d_window',
               iv_history_start=history[0][0],iv_history_end=history[-1][0])
    return out


def option_iv_context(symbol):
    con=None
    try:
        con=connection();con.row_factory=sqlite3.Row
        today=market_today();cutoff=(today-timedelta(days=420)).isoformat()
        from . import analytics_cache as ac
        cache_key=cutoff+'|'+today.isoformat()
        hit=ac.read('iv_canonical_v3',[symbol.upper()],cache_key,con)
        if symbol.upper() in hit:
            return hit[symbol.upper()]
        revision=ac.source_version(con,symbol.upper())
        rows=con.execute('''SELECT date,expiration,type,strike,iv,oi,underlying
          FROM options_daily_latest WHERE symbol=? AND date>=? AND date<=?
          AND iv>0 AND underlying>0 ORDER BY date''',(symbol.upper(),cutoff,today.isoformat())).fetchall()
        result=from_observations([dict(r) for r in rows])
        stamp=result.get('iv_observation_date')
        if stamp and date.fromisoformat(stamp)<today-timedelta(days=7):
            result.update(iv_rank=None,iv_percentile=None,iv_rank_source='stale_option_iv_history')
        if revision is not None:
            ac.write('iv_canonical_v3',{symbol.upper():result},cache_key,{symbol.upper():revision},con)
        return result
    except (sqlite3.Error,ValueError,TypeError):
        return {'iv_rank':None,'iv_rank_source':'unavailable','iv_history_points':0}
    finally:
        if con is not None:
            con.close()
