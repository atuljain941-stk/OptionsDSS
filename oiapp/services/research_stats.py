"""Descriptive accuracy and session-clustered return evidence, not trade P/L."""
import math
from collections import defaultdict


def wilson(successes, n, z=1.96):
    if not n:
        return None
    p=successes/n
    center=(p+z*z/(2*n))/(1+z*z/n)
    half=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/(1+z*z/n)
    return [max(0.,center-half),min(1.,center+half)]


def daily_returns(rows):
    days=defaultdict(list)
    for r in rows:
        move=r.get('move')
        if isinstance(move,(float,int)) and math.isfinite(move) and r.get('bias') in ('bullish','bearish'):
            days[r['day']].append(move*(1 if r['bias']=='bullish' else -1))
    return {day:sum(values)/len(values) for day,values in days.items()}


def interval(values,z=2.64):
    """Normal approximation over independent sessions; 2.64 adjusts six
    prespecified comparisons approximately by Bonferroni. No live promotion.
    """
    n=len(values)
    if n<2:
        return None
    mean=sum(values)/n
    se=math.sqrt(sum((x-mean)**2 for x in values)/(n-1)/n)
    return [mean-z*se,mean+z*se]


def metrics(rows):
    n=len(rows)
    days=daily_returns(rows)
    r_values=[r['r'] for r in rows if isinstance(r.get('r'),(int,float)) and math.isfinite(r['r'])]
    return dict(n=n,days=len({r['day'] for r in rows}),
        accuracy=sum(bool(r['correct']) for r in rows)/n if n else None,
        accuracy_wilson_descriptive=wilson(sum(bool(r['correct']) for r in rows),n),
        independent_return_sessions=len(days),
        mean_session_signed_return_pct=sum(days.values())/len(days) if days else None,
        session_return_interval_pct=interval(list(days.values())),
        expectancy_r=sum(r_values)/len(r_values) if r_values else None,
        observed_option_net_expectancy=None,
        note='Wilson interval is descriptive across correlated symbol rows; return interval uses one equally weighted observation per session. Returns exclude costs and are not option P/L.')


def paired_edge(candidate, baseline):
    selected, control=daily_returns(candidate),daily_returns(baseline)
    differences=[v-control[day] for day,v in selected.items() if day in control]
    bounds=interval(differences)
    return dict(sessions=len(differences),interval_pct=bounds,
                eligible=len(differences)>=30 and bounds is not None and bounds[0]>.05)
