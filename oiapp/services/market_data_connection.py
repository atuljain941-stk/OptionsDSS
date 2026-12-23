"""On-demand production authentication, quote and candle diagnostics."""
from datetime import datetime, timedelta, timezone
from importlib.metadata import version, PackageNotFoundError
import math
from threading import Lock

from .price_fallback import error_note

_test_lock = Lock()
_last_test = None
BASE_URL = 'https://api.tastyworks.com'


def credentials_status():
    from .tastytrade_feed import _runtime_credentials
    secret, token = _runtime_credentials()
    try:
        from ..scanners.watchlist_manager import _get_setting
        sources = {name: 'saved settings' if _get_setting('tastytrade_'+name, '') else 'environment'
                   for name in ('client_secret','refresh_token')}
    except Exception:
        sources = {name:'environment' for name in ('client_secret','refresh_token')}
    try:
        sdk = version('tastytrade')
    except PackageNotFoundError:
        sdk = 'not installed'
    from .price_fallback import enabled
    return dict(configured=bool(secret and token), credential_sources=sources,
                environment='production', base_url=BASE_URL, sdk_version=sdk,
                fallback_enabled=enabled(), last_test=_last_test,
                note='Credentials present is not proof of a working connection. Run the test.')


def validate_inputs(secret, token):
    for label, value in (('Client secret',secret), ('Refresh token',token)):
        if not isinstance(value, str) or not value or len(value)>16384:
            raise ValueError(label+' is missing or has invalid length')
        if any(c.isspace() for c in value) or any(c in value for c in ('"', "'", '*', '•', '…')):
            raise ValueError(label+' contains whitespace, quotes or masking characters; paste the actual value')


def _failure(stage, response):
    try:
        body = response.json()
        text = str(body.get('error_code', ''))+' '+str(body.get('error_description', ''))
    except Exception:
        text = ''
    note = error_note(RuntimeError(text)) if text else 'Provider returned HTTP '+str(response.status_code)
    if 'Invalid JWT' in note:
        hint = 'The production OAuth endpoint rejected the token. Verify production vs sandbox. If a fresh matching grant also fails here, contact Tastytrade API support with this error and test time.'
    elif 'Grant deactivated' in note:
        hint = 'Create a new grant under the matching application, then save both credentials here.'
    elif response.status_code in (401,403):
        hint = 'Authentication or market-data permission was rejected. Check the application grant and account market-data access.'
    else:
        hint = 'Check provider connectivity, account access and production credentials.'
    return dict(name=stage, status='fail', http_status=response.status_code, detail=note, hint=hint)


def oauth_probe(secret, token):
    """No SDK cache and no alternate provider can turn an auth failure green."""
    import httpx
    with httpx.Client(timeout=httpx.Timeout(8, connect=5), headers={'User-Agent':'OptionsDSS/1.0'}) as client:
        response = client.post(BASE_URL+'/oauth/token', json=dict(
            grant_type='refresh_token', client_secret=secret, refresh_token=token))
        if response.status_code != 200:
            return [_failure('Tastytrade OAuth', response)]
        access = response.json().get('access_token')
        if not access:
            return [dict(name='Tastytrade OAuth',status='fail',detail='No access token in response')]
        rows = [dict(name='Tastytrade OAuth',status='pass',detail='Production grant accepted')]
        response = client.get(BASE_URL+'/market-data/by-type', params={'equity':'SPY'},
                              headers={'Authorization':'Bearer '+access})
        if response.status_code != 200:
            rows.append(_failure('Tastytrade SPY quote', response))
        else:
            items = response.json().get('data',{}).get('items',[])
            quote = items[0] if items else {}
            price = None
            for field in ('last','mark','bid'):
                try:
                    value = float(quote.get(field))
                    if math.isfinite(value) and value>0:
                        price = value
                        break
                except (ValueError,TypeError):
                    pass
            rows.append(dict(name='Tastytrade SPY quote',status='pass' if price else 'fail',
                             price=price, timestamp=quote.get('updated-at'), source='tastytrade',
                             detail='Quote returned; inspect its timestamp' if price else 'No positive finite quote returned'))
        return rows


def run_test(body):
    global _last_test
    if not _test_lock.acquire(blocking=False):
        return dict(ok=False, error='A connection test is already running. Please wait.'), 409
    try:
        saved = body.get('use_saved', True) is True
        if saved:
            from .tastytrade_feed import _runtime_credentials
            secret, token = _runtime_credentials()
        else:
            secret, token = body.get('client_secret'), body.get('refresh_token')
            secret = secret.strip() if isinstance(secret,str) else secret
            token = token.strip() if isinstance(token,str) else token
        validate_inputs(secret, token)
        rows = oauth_probe(secret, token)
        if saved and rows[0]['status']=='pass':
            from .tastytrade_feed import feed
            feed.reset()
            try:
                events = feed.get_candles('SPY','15m',datetime.now(timezone.utc)-timedelta(days=5),
                                          extended_hours=True, overall_timeout=6)
                rows.append(dict(name='Tastytrade SPY 15m candles', status='pass' if events else 'fail',
                                 candles=len(events), source='tastytrade',
                                 detail='Native DXLink test; no fallback used'))
            except Exception as exc:
                rows.append(dict(name='Tastytrade SPY 15m candles',status='fail',detail=error_note(exc)))
        result = dict(ok=all(r['status']=='pass' for r in rows), results=rows,
                      tested_at=datetime.now(timezone.utc).isoformat(), environment='production',
                      credentials='saved' if saved else 'entered; not saved')
        # Never retain submitted secrets, access tokens or raw response payloads.
        _last_test = result if saved else _last_test
        return result, 200
    except ValueError as exc:
        return dict(ok=False, error=str(exc)), 400
    except Exception as exc:
        return dict(ok=False, results=[dict(name='Connection request',status='fail',detail=error_note(exc),
                    hint='Check TLS/certificates, proxy/VPN and network access from the app process.')]), 200
    finally:
        _test_lock.release()


def test_yahoo():
    from .price_fallback import history
    try:
        bars = history('SPY', period='5d', interval='15m', prepost=True)
        return dict(ok=True, source='yfinance', candles=len(bars), timestamp=bars.index[-1].isoformat(),
                    detail='Yahoo price history works; this does not verify Tastytrade. Prices may be delayed.')
    except Exception as exc:
        return dict(ok=False, source='yfinance', detail='Yahoo fallback unavailable. Check the saved switch, network and provider rate limits.')
