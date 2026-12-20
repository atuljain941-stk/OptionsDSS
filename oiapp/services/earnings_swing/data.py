"""Adapter over existing watchlists, bars and option snapshots, plus verified imports."""
import json
from datetime import datetime, timezone
import pandas as pd
from . import calendar, store


def migrate(path=None):
    store.migrate(path)
    with store.connect(path) as c:
        c.execute('''CREATE TABLE IF NOT EXISTS es_market_snapshots(id TEXT PRIMARY KEY, symbol TEXT NOT NULL,
        kind TEXT NOT NULL, event_time TEXT NOT NULL, available_at TEXT NOT NULL, received_at TEXT NOT NULL,
        source TEXT NOT NULL, body TEXT NOT NULL)''')
        c.execute('CREATE TABLE IF NOT EXISTS es_provider_attempts(symbol TEXT,kind TEXT,attempted TEXT NOT NULL,PRIMARY KEY(symbol,kind))')
        c.execute('CREATE TABLE IF NOT EXISTS es_position_events(id TEXT PRIMARY KEY,position_id TEXT NOT NULL,captured TEXT NOT NULL,body TEXT NOT NULL)')
        c.execute('CREATE INDEX IF NOT EXISTS es_snapshots_symbol ON es_market_snapshots(symbol,kind,received_at)')


def ingest_snapshot(body, now, path=None):
    data = dict(body)
    if data['kind'] not in ('chain','flow'):
        raise ValueError('kind must be chain or flow')
    if data.get('verified') is not True or not data.get('source') or not data.get('source_url','').startswith('https://'):
        raise ValueError('Verified provider and source URL required')
    import re
    symbol = str(data['symbol']).upper().strip()
    if not re.fullmatch(r'[A-Z][A-Z0-9.\-]{0,14}',symbol):
        raise ValueError('Invalid normalized symbol')
    for key in ('event_time','available_at'):
        data[key] = calendar.iso(data[key])
    data['received_at'] = calendar.iso(now)
    if not calendar.instant(data['event_time']) <= calendar.instant(data['available_at']) <= calendar.instant(now):
        raise ValueError('Invalid snapshot knowledge times')
    if data['kind']=='chain':
        import math
        spot = float(data['underlying_price'])
        if not math.isfinite(spot) or spot<=0:
            raise ValueError('Valid observed underlying price required')
        if calendar.instant(data['underlying_quote_time'])>calendar.instant(data['available_at']):
            raise ValueError('Underlying quote from future')
        if not isinstance(data.get('contracts'),list) or len(data['contracts'])>10000:
            raise ValueError('contracts must be a bounded list')
        observations = data.get('daily_oi_observations',[])
        if not isinstance(observations,list):
            raise ValueError('daily_oi_observations must be a list')
        for observation in observations:
            datetime.fromisoformat(observation['session'])
            if calendar.instant(observation['available_at'])>calendar.instant(data['available_at']):
                raise ValueError('OI observation was not available at snapshot time')
            for key in ('call_oi','put_oi'):
                count = float(observation[key])
                if not math.isfinite(count) or count<0 or count!=int(count):
                    raise ValueError('OI observations require nonnegative contract counts')
        for c in data['contracts']:
            for key in ('type','expiration','strike','bid','ask','iv','delta','oi','quote_time','standard','multiplier'):
                if key not in c:
                    raise ValueError('Contract requires '+key)
            if calendar.instant(c['quote_time']) > calendar.instant(data['available_at']):
                raise ValueError('Contract quote is from the future')
    else:
        if data.get('status')!='OBSERVED FLOW' or not data.get('coverage') or not data.get('methodology'):
            raise ValueError('Observed flow requires coverage and opening/closing methodology')
        # We record raw provider facts, never classify ordinary OI as observed flow.
        if not isinstance(data.get('observations'),list) or not data['observations']:
            raise ValueError('Observed opening/closing records required')
        for observation in data['observations']:
            if not all(k in observation for k in ('contract','buy_open','sell_open','buy_close','sell_close')):
                raise ValueError('Opening/closing observation incomplete')
            import math
            if any(not isinstance(observation[k],(int,float)) or not math.isfinite(observation[k]) or observation[k]<0
                   for k in ('buy_open','sell_open','buy_close','sell_close')):
                raise ValueError('Opening/closing volumes must be finite nonnegative numbers')
    ident = store.identity(data)
    with store.connect(path) as c:
        c.execute('INSERT OR IGNORE INTO es_market_snapshots VALUES(?,?,?,?,?,?,?,?,?)',
                  (ident,symbol,data['kind'],data['event_time'],data['available_at'],data['received_at'],data['source'],store.dumps(data)))
    return ident


def snapshot(c,symbol,kind,now):
    row = c.execute('''SELECT body FROM es_market_snapshots WHERE symbol=? AND kind=?
        AND event_time<=? AND available_at<=? AND received_at<=? ORDER BY event_time DESC,received_at DESC LIMIT 1''',
                    (symbol,kind,calendar.iso(now),calendar.iso(now),calendar.iso(now))).fetchone()
    return json.loads(row[0]) if row else None


def symbols(watchlist_id,path=None):
    with store.connect(path) as c:
        return [x[0] for x in c.execute('SELECT DISTINCT upper(symbol) FROM watchlist_symbols WHERE watchlist_id=? ORDER BY 1',(int(watchlist_id),))]


def history(symbol, tf, now):
    from .. import market_data_access
    # Reuse the canonical completed-bar adapter. Its daily index is a session
    # label and intraday index is a session-aligned bar open in New York.
    raw = market_data_access.history(symbol, tf)
    if raw is not None and tf=='4h':
        # Canonical history already aggregates H4. Reconstruct only its END
        # timestamp, never aggregate these H4 bars as if they were hourly.
        frame = raw.copy()
        idx = pd.DatetimeIndex(frame.index)
        if idx.tz is None:
            raise ValueError('Canonical H4 history lacks timezone')
        s = calendar.around(now, 1500, 7)
        ends = []
        for t in idx:
            day = str(t.tz_convert('America/New_York').date())
            session = s.loc[day:day]
            if session.empty:
                raise ValueError('Intraday bar outside session calendar')
            ends.append(min(t.tz_convert('UTC')+pd.Timedelta(hours=4),session.iloc[0].market_close))
        frame.index = pd.DatetimeIndex(ends)
        return frame.loc[frame.index <= pd.Timestamp(calendar.instant(now))]
    return calendar.complete(raw,'1d',now)


def sector_for(symbol,cfg):
    override = cfg['sector_overrides'].get(symbol)
    if override:
        return str(override).upper(), 'Configured current mapping; historical mapping unverified'
    from ...scanners import scanner_builder as sb
    sector = sb._symbol_sector(symbol)
    value = sb._SECTOR_ETF_BY_NAME.get(sector)
    return value, 'Existing current sector mapping; historical mapping unverified'


def option_context(symbol,cfg,now,path=None):
    with store.connect(path) as c:
        chain = snapshot(c,symbol,'chain',now)
        flow = snapshot(c,symbol,'flow',now)
    details = dict(status='UNAVAILABLE',daily_oi_available=False, daily_oi={},
                   note='OI is daily context, not evidence of buying/writing/covering; legacy publication times unavailable')
    # Ambiguous legacy receipt timestamps cannot justify an OI history scan.
    if chain and chain.get('daily_oi_observations'):
        observed = chain['daily_oi_observations']
        valid = [x for x in observed if calendar.instant(x['available_at']) <= calendar.instant(now)]
        details['daily_oi'] = valid
        details['daily_oi_available'] = len({x['session'] for x in valid})>=2
    if flow:
        details.update(flow)
        details['fresh'] = 0 <= (calendar.instant(now)-calendar.instant(flow['event_time'])).total_seconds() <= cfg['max_flow_age_sec']
    return (chain or {}).get('contracts',[]), details, dict(
        imported_chain_source=(chain or {}).get('source'),
        underlying_price=(chain or {}).get('underlying_price'),
        underlying_quote_time=(chain or {}).get('underlying_quote_time'),
        limitation='Legacy options.fetch_ts is receipt time without timezone/provider quote time; never accepted as executable pricing')


CAPABILITIES = [
 dict(field='Earnings release and revisions',existing='earnings_calendar date-only/yfinance cache',status='Verified timestamp/evidence import required',
      docs='https://www.sec.gov/search-filings/edgar-application-programming-interfaces',
      coverage='Existing cache is mutable, no pre-release consensus archive',latency='Unknown; no SLA',entitlement='Licensed consensus provider or issuer releases',
      fallback='Manual sourced verified release; SEC facts are reported financials, not analyst consensus'),
 dict(field='Daily / hourly prices',existing='market_data_access / Scanner Builder / scan_prices',status='Observed saved bars; freshness checked by exchange session',
      docs='https://developer.schwab.com/products/trader-api--individual',coverage='Local coverage varies per symbol; regular sessions',latency='Measured by latest completed bar',
      entitlement='Existing provider authorization',fallback='Missing bars block confirmation; current sector mapping is not point-in-time'),
 dict(field='Options executable quotes / IV / delta',existing='options latest fetch_ts only',status='Existing Schwab OAuth collector or verified import; missing provider timestamps fail closed',
      docs='https://developer.schwab.com/products/trader-api--individual/details/specifications/Market%20Data%20Production',
      coverage='Saved snapshots only; standard US equity contracts only',latency='Provider quote timestamp required; default <=180s',entitlement='Broker entitlements must be verified in account',
      fallback='Legacy timestamps remain ineligible; keep price signal and shares benchmark visible'),
 dict(field='Observed opening / closing flow',existing='No inspected entitled adapter with opening/closing provenance',status='Unavailable until verified licensed import',
      docs='https://datashop.cboe.com/cboe-options-open-close-volume-summary',coverage='Cboe venues; EOD, 1-minute, 10-minute products',
      latency='Product-specific; import carries event/availability/receipt timestamps',entitlement='Paid product/redistribution rights; not purchased',
      fallback='Baseline variant only; observed-flow-required variant stays ineligible'),
 dict(field='NYSE opening / closing flow',existing='No inspected entitled integration',status='Unavailable',
      docs='https://www.nyse.com/data-products/catalog/open-close-volume-summary',coverage='NYSE American / Arca; product-specific historical coverage',
      latency='Product-specific; verify contract',entitlement='Paid subscription',fallback='No inferred substitution'),
 dict(field='Daily OI',existing='options dated snapshots',status='Daily context; availability-provenance import needed for gated research variant',
      docs='https://www.theocc.com/market-data/market-data-reports/volume-and-open-interest/open-interest',
      coverage='Local collected dates; OCC page offers past 24 months',latency='Daily, not intraday',entitlement='Check selected feed terms',fallback='Never label OI change as observed flow'),
 dict(field='Exchange calendar',existing='pandas_market_calendars NYSE',status='Session anchoring / DST / holidays / early closes',
      docs='https://pandas-market-calendars.readthedocs.io/en/stable/usage.html',coverage='Installed package calendar range',latency='Calendar, not live exchange-status feed',
      entitlement='Existing dependency',fallback='No calendar => scan fails closed'),
 dict(field='Historical options profitability / analyst consensus',existing='Incomplete local coverage',status='Unvalidated; forward recorder active on enabled scans',
      docs='https://datashop.cboe.com/option-quote-intervals',coverage='Product-specific; no assumed entitlement',latency='Contract dependent',entitlement='Licensed historical quotes / point-in-time consensus',
      fallback='Underlying outcomes only; no historical options profitability claim')]


def collect_chain(symbol,cfg,path=None,save=True):
    """Reuse existing OAuth/20s-timeout adapter; preserve provider timestamps.

    Unsupported/missing metadata fails closed, rather than substituting receipt
    times for quotes. Only called for price-confirmed candidates, with a scan cap.
    """
    from ..futures_oi_schwab import _schwab_get
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    if save:
        with store.connect(path) as c:
            c.execute('INSERT INTO es_provider_attempts VALUES(?,?,?) ON CONFLICT(symbol,kind) DO UPDATE SET attempted=excluded.attempted',
                      (symbol,'chain',calendar.iso(now)))
    raw,error = _schwab_get('https://api.schwabapi.com/marketdata/v1/chains',params=dict(
        symbol=symbol,contractType='ALL',strikeCount=30,includeUnderlyingQuote='true',
        fromDate=str((now+timedelta(days=cfg['min_dte'])).date()),
        toDate=str((now+timedelta(days=cfg['max_dte'])).date())))
    received = datetime.now(timezone.utc)
    if error or not isinstance(raw,dict) or raw.get('isDelayed') is not False:
        return None
    underlying = raw.get('underlying') or {}
    quote = underlying.get('quoteTime')
    if not quote:
        return None
    def stamp(value):
        return calendar.iso(datetime.fromtimestamp(float(value)/1000,timezone.utc))
    contracts = []
    for field,kind in [('callExpDateMap','CALL'),('putExpDateMap','PUT')]:
        for expiration,strikes in (raw.get(field) or {}).items():
            for strike,items in strikes.items():
                for item in items:
                    try:
                        if item.get('nonStandard') is not False or float(item.get('multiplier',0))!=100 or not item.get('quoteTimeInLong'):
                            continue
                        contracts.append(dict(type=kind,expiration=expiration.split(':')[0],strike=float(strike),
                            bid=float(item['bid']),ask=float(item['ask']),iv=float(item['volatility'])/100,
                            delta=float(item['delta']),oi=int(item['openInterest']),
                            quote_time=stamp(item['quoteTimeInLong']),standard=True,multiplier=100,
                            contract_symbol=item.get('symbol'),source='Schwab',session='regular'))
                    except (ValueError,TypeError,KeyError,OverflowError):
                        continue
    if not contracts:
        return None
    payload=dict(symbol=symbol,kind='chain',source='Schwab existing OAuth market data',
        source_url='https://developer.schwab.com/products/trader-api--individual/details/specifications/Market%20Data%20Production',
        verified=True,event_time=stamp(quote),available_at=calendar.iso(received),received_at=calendar.iso(received),
        underlying_price=raw.get('underlyingPrice'),underlying_quote_time=stamp(quote),contracts=contracts)
    if save:
        ingest_snapshot(payload,received,path)
    return payload


def quote_refresh_order(names,path=None):
    if not names:
        return []
    with store.connect(path) as c:
        attempts = dict(c.execute("SELECT symbol,attempted FROM es_provider_attempts WHERE kind='chain'"))
    return sorted(names,key=lambda symbol:(attempts.get(symbol,''),symbol))
