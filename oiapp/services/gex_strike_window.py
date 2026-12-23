"""GEX-only option subscription scope; other collectors keep their own limits."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import math

ETFS = frozenset(('SPY', 'QQQ', 'IWM'))
EACH_SIDE = 10
_scope = ContextVar('gex_strike_window', default=None)


def select_strikes(strikes, spot, each_side=EACH_SIDE):
    try:
        spot = float(spot)
    except (TypeError, ValueError):
        raise ValueError('A valid spot is required for the GEX strike window') from None
    if not math.isfinite(spot) or spot <= 0:
        raise ValueError('A valid spot is required for the GEX strike window')
    values = set()
    for strike in strikes:
        try:
            value = float(strike)
            if math.isfinite(value) and value>0:
                values.add(value)
        except (TypeError, ValueError):
            continue
    values = sorted(values)
    if not values:
        return set()
    atm = min(range(len(values)), key=lambda i: (abs(values[i]-spot), values[i]))
    return set(values[max(0, atm-each_side):atm+each_side+1])


def clip_rows(rows, spot):
    keep = select_strikes([r.get('strike') for r in rows], spot)
    result = []
    for row in rows:
        try:
            if float(row.get('strike')) in keep:
                result.append(row)
        except (TypeError, ValueError):
            continue
    return result


def current(symbol):
    return _scope.get() if str(symbol).upper() in ETFS else None


@contextmanager
def bounded(symbol):
    token = _scope.set(EACH_SIDE if str(symbol).upper() in ETFS else None)
    try:
        yield
    finally:
        _scope.reset(token)


def request_scope(fn):
    """Cover secondary option/IV reads within a GEX Plan request as well."""
    @wraps(fn)
    def run(*args, **kwargs):
        from flask import request
        with bounded(request.args.get('symbol') or 'SPY'):
            return fn(*args, **kwargs)
    return run
