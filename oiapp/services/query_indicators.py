"""Query-local, demand-driven series. Partial snapshots never enter shared caches."""
from contextlib import contextmanager
from contextvars import ContextVar

import pandas as pd

_active = ContextVar('query_indicators', default=False)
RAW = ('close','open','high','low','volume')
INDICATORS = frozenset(('rsi3','rsi14','ema_rsi14_13','ema_rsi14_90','rsi_diff_90',
    'ema5','ema9','ema13','ema20','ema50','ema200','macd','macd_signal','macd_hist','relative_strength'))


def active():
    return _active.get()


@contextmanager
def scope(enabled=True):
    token = _active.set(bool(enabled))
    try:
        yield
    finally:
        _active.reset(token)


class Series(dict):
    def __init__(self, values, factories):
        super().__init__(values)
        self.factories = factories

    def __contains__(self, key):
        return dict.__contains__(self,key) or key in self.factories

    def __missing__(self, key):
        if key not in self.factories:
            raise KeyError(key)
        value = self.factories[key]()
        self[key] = value
        return value

    def get(self, key, default=None):
        return self[key] if key in self else default


class Context(dict):
    def __init__(self, values, base, latest):
        super().__init__(values)
        self.base, self.latest = base, latest

    def __missing__(self, key):
        if not isinstance(key,str):
            raise KeyError(key)
        name = key[:-5] if key.endswith('_prev') else key
        if name not in INDICATORS:
            raise KeyError(key)
        prev, now = self.latest(self.base.get(name))
        self[name], self[name+'_prev'] = now, prev
        return self[key]

    def get(self, key, default=None):
        try:
            return self[key]
        except KeyError:
            return default


def snapshot(df, bench_df, tf, *, ema, rsi, macd, relative_strength):
    series = Series({name:df[col].astype(float) for name,col in
                     zip(RAW,('Close','Open','High','Low','Volume'))}, {})
    close = series['close']
    factories = {}
    for period in (5,9,13,20,50,200):
        factories['ema'+str(period)] = lambda period=period:ema(close,period)
    for period in (3,14):
        factories['rsi'+str(period)] = lambda period=period:rsi(close,period)
    factories['ema_rsi14_13'] = lambda:ema(series['rsi14'],13)

    def rsi90():
        value = series['rsi14']
        return ema(value,90) if int(value.notna().sum())>=500 else pd.Series(float('nan'),index=value.index)
    factories['ema_rsi14_90'] = rsi90
    factories['rsi_diff_90'] = lambda:series['rsi14']-series['ema_rsi14_90']

    factories['macd'] = lambda:ema(close,12)-ema(close,26)
    factories['macd_signal'] = lambda:ema(series['macd'],9)
    factories['macd_hist'] = lambda:series['macd']-series['macd_signal']

    def strength():
        if bench_df is not None and not bench_df.empty:
            aligned = pd.concat([close,bench_df['Close'].astype(float)],axis=1,join='inner').dropna()
            if len(aligned)>=25:
                return relative_strength(aligned.iloc[:,0],aligned.iloc[:,1]).reindex(close.index,method='ffill')
        # Preserve the existing engine's neutral value for an absent benchmark.
        return pd.Series([50.]*len(close),index=close.index)
    factories['relative_strength'] = strength
    series.factories = factories
    return dict(tf=tf,index=close.index,series=series)
