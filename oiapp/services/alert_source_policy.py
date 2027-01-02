"""Persisted source policy, scoped to one explicit notifier run."""
from contextvars import ContextVar
from datetime import datetime, timezone, timedelta
from functools import lru_cache, wraps
from zoneinfo import ZoneInfo

ET = ZoneInfo('America/New_York')
_current = ContextVar('alert_source_policy', default=None)
_reads = ContextVar('alert_source_fresh_reads', default=None)


def validate(payload):
    out = {}
    for field, choices in [('run_session', ('regular', 'extended', 'always')),
                           ('candle_session', ('regular', 'extended'))]:
        if field in payload:
            value = str(payload[field]).lower()
            if value not in choices:
                raise ValueError(field+' must be one of '+', '.join(choices))
            out[field] = value
    if 'refresh_before_run' in payload:
        value = payload['refresh_before_run']
        if value not in (True, False, 0, 1, '0', '1'):
            raise ValueError('refresh_before_run must be a boolean')
        out['refresh_before_run'] = int(value in (True, 1, '1'))
    return out


def current():
    return _current.get() or {}


def fresh_reads():
    """Successful provider snapshots belonging to this run, never a prior run."""
    return _reads.get()


@lru_cache(maxsize=32)
def windows(day, extended):
    import pandas_market_calendars as mcal
    market = mcal.get_calendar('NYSE')
    if extended:
        cal = market.schedule(start_date=day, end_date=day,
                              market_times=['pre', 'market_open', 'market_close', 'post'])
        return [(r.pre, r.post) for _, r in cal.iterrows()]
    cal = market.schedule(start_date=day, end_date=day)
    return [(r.market_open, r.market_close) for _, r in cal.iterrows()]


# These paths use the NYSE-only scan_prices overlay. Native futures/crypto
# monitors and stored-history jobs retain their own configured schedules.
EQUITY_REFRESH_KINDS = frozenset(('scanner_query', 'dashboard_tile', 'trade_scanner',
                                  'swing_positioning', 'price_patterns', 'impulse_cisd'))


def effective_session(source):
    mode = source.get('run_session', 'always')
    if (mode == 'always' and source.get('kind') in EQUITY_REFRESH_KINDS
            and bool(validate({'refresh_before_run':source.get('refresh_before_run',1)})['refresh_before_run'])):
        return source.get('candle_session', 'regular')
    return mode


def session_open(source, now=None):
    mode = effective_session(source)
    if mode == 'always':
        return True
    if mode not in ('regular', 'extended'):
        return False
    now = (now or datetime.now(timezone.utc)).astimezone(ET)
    # Closed-candle scanners need a brief post-close check to evaluate the last
    # regular/extended candle, including daily bars and early session closes.
    grace = timedelta(minutes=5) if source.get('kind') == 'pa10' or (source.get('run_session') == 'always' and mode != 'always') else timedelta(0)
    return any(left <= now < right+grace for left, right in windows(str(now.date()), mode == 'extended'))


def scoped(fn):
    @wraps(fn)
    def run(source, *args, **kwargs):
        config = dict(run_session=source.get('run_session', 'always'),
                      candle_session=source.get('candle_session', 'regular'),
                      refresh_before_run=bool(validate({'refresh_before_run':source.get('refresh_before_run',1)})['refresh_before_run']))
        validate(config)
        token = _current.set(config)
        reads_token = _reads.set({})
        try:
            # Preview remains available outside the window and cannot send.
            dry_run = kwargs.get('dry_run', args[0] if args else False)
            scheduled = kwargs.get('scheduled', args[1] if len(args)>1 else False)
            config['scheduled'] = bool(scheduled and not dry_run)
            config['effective_session'] = effective_session(source)
            native_preview = source.get('kind') in ('mrt_scanner','impulse_cisd','earnings_swing','pa10') and not scheduled
            if not (dry_run or native_preview) and not session_open(source):
                return dict(ok=True, skipped=True, sent=0, candidates=0,
                            note='Outside configured '+config['effective_session']+' trading window (America/New_York)',
                            data_policy=config)
            result = fn(source, *args, **kwargs)
            if isinstance(result, dict):
                result['data_policy'] = config
            return result
        finally:
            _reads.reset(reads_token)
            _current.reset(token)
    return run

