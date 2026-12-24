"""Observed session option volume only; never substitute capture trade sizes."""
import math


def by_strike(rows):
    values={}
    def finite(value):
        try:
            n=float(value)
            return n if math.isfinite(n) and n>=0 else None
        except (ValueError,TypeError):return None
    for row in rows or []:
        strike=finite(row.get('strike'))
        side=str(row.get('type','')).lower()
        if strike is None or strike<=0 or side not in ('call','put'):
            continue
        key=(strike,side)
        volume=finite(row.get('session_volume'))
        # Exact repeats must not double count. Conflicting observations are
        # unknown, not summed into invented session volume.
        values[key]=volume if key not in values else values[key] if values[key]==volume else None
    result=[dict(strike=k,call=values.get((k,'call')),put=values.get((k,'put')))
            for k in sorted({k for k,_ in values})]
    known=sum(row[side] is not None for row in result for side in ('call','put'))
    expected=len(result)*2
    totals={side:sum(r[side] for r in result if r[side] is not None)
            if any(r[side] is not None for r in result) else None for side in ('call','put')}
    complete=bool(expected and known==expected)
    return dict(rows=result,quality='COMPLETE' if complete else 'PARTIAL' if known else 'UNAVAILABLE',
                observed_contracts=known,expected_contracts=expected,totals=totals,
                put_call_ratio=totals['put']/totals['call'] if complete and totals['call'] and totals['call']>0 else None,
                basis='Provider cumulative session contract volume; puts mirrored below zero for display')
