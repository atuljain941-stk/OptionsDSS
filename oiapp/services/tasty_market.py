"""Tastytrade-first compatibility adapter, with price/candle-only fallback."""
from datetime import datetime,timedelta,timezone
from types import SimpleNamespace
import threading
import time
import pandas as pd

_CACHE={};_LOCK=threading.Lock()


def _feed():
    from .tastytrade_feed import feed
    return feed


def history(symbol,period='1y',interval='1d',start=None,end=None,prepost=False,**ignored):
    from .alert_source_policy import current
    from .price_fallback import enabled
    force = current().get('refresh_before_run',False)
    key=(symbol,period,interval,str(start),str(end),prepost)
    with _LOCK:
        old=_CACHE.get(key)
        if old and not force and time.monotonic()-old[0]<60 and (old[1].attrs.get('source')!='yfinance' or enabled()):
            return old[1].copy()
    if current() and not current().get('refresh_before_run',True):
        from ..scanners.scanner_builder import _history
        frame = _history(symbol,{'60m':'1h','1wk':'1w','1mo':'1m'}.get(interval,interval))
        if frame is None or frame.empty:
            raise ValueError('Live refresh disabled; stored candle history unavailable')
        frame = frame.copy()
        frame.attrs.update(source='local_cache',fallback=False)
        return frame
    now=datetime.now(timezone.utc)
    if start is None:
        import re
        match=re.fullmatch(r'(\d+)(d|mo|y|wk)',str(period))
        if not match:
            raise ValueError('Provide an explicit bounded history period or start date')
        days=int(match[1])*{'d':1,'mo':31,'y':366,'wk':7}[match[2]]
        start=now-timedelta(days=min(days,3660))
    begin=pd.Timestamp(start)
    begin=begin.tz_localize('America/New_York') if begin.tzinfo is None else begin
    from .price_refresh import remaining
    left = remaining()
    if left is not None and left<=0:
        raise TimeoutError('Price refresh deadline reached before provider fetch')
    from .price_fallback import candle_events
    events, source, primary_error=candle_events(_feed(),symbol,{'60m':'1h','1wk':'1w','1mo':'1mo'}.get(interval,interval),begin.to_pydatetime(),extended_hours=prepost,fallback_refresh=force,
                                               overall_timeout=max(.05,min(15,left)) if left is not None else 15)
    rows=[]
    for e in events:
        value=getattr(e,'time',None)
        if value is None:
            continue
        stamp=pd.Timestamp(value,unit='ms',tz='UTC') if isinstance(value,(int,float)) else pd.Timestamp(value)
        if stamp.tzinfo is None:
            raise ValueError('Provider candle timestamp lacks timezone')
        row=dict(time=stamp,Open=e.open,High=e.high,Low=e.low,Close=e.close,Volume=e.volume)
        rows.append(row)
    out=pd.DataFrame(rows).set_index('time').sort_index() if rows else pd.DataFrame(columns=['Open','High','Low','Close','Volume'])
    if not out.empty:
        out=out[~out.index.duplicated(keep='last')].apply(pd.to_numeric,errors='coerce').dropna(subset=['Open','High','Low','Close'])
        out.index=out.index.tz_convert('America/New_York')
        out=out.loc[out.index>=begin]
        if end is not None:
            finish=pd.Timestamp(end);finish=finish.tz_localize('America/New_York') if finish.tzinfo is None else finish
            out=out.loc[out.index<finish]
    if not out.empty and interval in ('1d','1wk','1w','1mo'):
        out.index=out.index.tz_convert('UTC').normalize().tz_localize(None)
    out.attrs.update(source=source, fallback=source=='yfinance', primary_error=primary_error)
    out.attrs['daily_label_policy']='Provider candle UTC date as session label'
    with _LOCK:
        if len(_CACHE)>512:
            _CACHE.clear()
        _CACHE[key]=(time.monotonic(),out.copy())
    return out


class Ticker:
    def __init__(self,symbol,*args,**kwargs):
        self.ticker=str(symbol).upper()

    def history(self,*args,**kwargs):
        return history(self.ticker,*args,**kwargs)

    @property
    def fast_info(self):
        from .market import get_spot_snapshot
        snap=get_spot_snapshot(self.ticker)
        if not snap:
            raise RuntimeError('No usable price from Tastytrade or Yahoo fallback')
        price=snap['price']
        return dict(last_price=price,lastPrice=price,regular_market_price=price,
                    source=snap['source'], timestamp=snap.get('timestamp'), stale=snap.get('stale'))

    @property
    def info(self):
        info=self.fast_info
        price=info['last_price']
        return dict(symbol=self.ticker,regularMarketPrice=price,currentPrice=price,dataSource=info['source'])

    @property
    def options(self):
        response=_feed().discover_expiries(self.ticker,max_dte=365,weekly_expiry_limit=52)
        values=response.get('expiries') or response.get('expirations') or []
        if not response.get('ok',bool(values)):
            raise RuntimeError('Tastytrade expiry discovery unavailable')
        return tuple(values)

    def option_chain(self,date=None,**kwargs):
        expiration=date or next(iter(self.options),None)
        if not expiration:
            raise RuntimeError('Tastytrade option expiry unavailable')
        from .gex_strike_window import current
        limit = current(self.ticker)
        scope = dict(strikes_each_side=limit, include_atm=True, request_source='GEX') if limit is not None else {}
        result=_feed().get_multi_expiry_chain_snapshot(self.ticker,expiries=[expiration],max_dte=365,include_liquidity=True,**scope)
        if not result.get('ok'):
            raise RuntimeError('Tastytrade options unavailable; no alternate feed was contacted')
        frame=pd.DataFrame(result.get('by_expiry',{}).get(expiration,[]))
        def side(kind):
            part=frame.loc[frame['type']==kind].copy() if not frame.empty else pd.DataFrame()
            return part.rename(columns={'oi':'openInterest','iv':'impliedVolatility','price':'lastPrice'})
        return SimpleNamespace(calls=side('call'),puts=side('put'))

    @property
    def calendar(self):
        return {}  # This provider supplies no verified issuer event calendar here.

    @property
    def earnings_dates(self):
        return None

    def get_earnings_dates(self,*args,**kwargs):
        return None

    def __getattr__(self,name):
        raise AttributeError(f'{name} unavailable through configured Tastytrade data adapter')


def download(tickers,*args,group_by='column',**kwargs):
    names=tickers.replace(',',' ').split() if isinstance(tickers,str) else list(tickers)
    allowed={k:v for k,v in kwargs.items() if k in ('period','interval','start','end','prepost')}
    from .price_refresh import histories
    frames,errors=histories(names,lambda name:history(name,*args,**allowed))
    frames={name:frames[name] for name in names if name in frames}
    result=pd.concat(frames,axis=1) if frames else pd.DataFrame()
    if group_by!='ticker' and not result.empty:
        result=result.swaplevel(axis=1).sort_index(axis=1)
    result.attrs.update(providers={name:frame.attrs.get('source','tastytrade') for name,frame in frames.items()},
                        provider_errors=errors)
    return result


def install():
    import yfinance as yf
    # Preserve yfinance.ticker.Ticker intact for the scoped price fallback.
    yf.Ticker=Ticker
    class Tickers:
        def __init__(self,symbols,*args,**kwargs):
            self.symbols=symbols.split() if isinstance(symbols,str) else list(symbols)
            self.tickers={name:Ticker(name) for name in self.symbols}
        def history(self,*args,**kwargs):
            return download(self.symbols,*args,**kwargs)
        download=history
    yf.Tickers=Tickers
    yf.download=download
    # broker_policy keeps unscoped Yahoo transports blocked, including options.
