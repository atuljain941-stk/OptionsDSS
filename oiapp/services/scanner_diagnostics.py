"""User-facing scanner failures, without tracebacks or credential values."""
import re


def clean(value, limit=2400):
    text=str(value or '')
    text=re.sub(r'(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+',r'\1[redacted]',text)
    text=re.sub(r'''(?ix)((?:client_secret|refresh_token|access_token|api_key|password)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;&}]+)''',r'\1[redacted]',text)
    return text[:limit]


def hints(message, status=None):
    text=str(message).lower();out=[]
    if status==429 or 'already running' in text or 'busy' in text:
        out.append('Wait for the current scan to finish, then run once more.')
    if any(x in text for x in ('unknown primitive','unknown scanner','missing required','unexpected token','unclosed','could not parse','expected ','invalid bracket','too many arguments','duplicate parameter')):
        out.append('Check the named function and its parameter help, quoted timeframes, commas and matching parentheses.')
    if 'timeframe' in text and any(x in text for x in ('invalid','unsupported','must be')):
        out.append('Use a supported quoted timeframe such as "15m", "4h" or "1w" in the function arguments.')
    if any(x in text for x in ('history','candle','warmup','not enough','insufficient','stale','fresh benchmark','fresh market','price refresh')):
        out.append('Refresh or backfill the affected symbol and each requested timeframe; verify enough completed history exists for EMA50 and ATR14.')
    if any(x in text for x in ('timeout','timed out','time budget','deadline')):
        out.append('Try a smaller watchlist or fewer result columns; check the provider connection before increasing the scan timeout.')
    if any(x in text for x in ('invalid_grant','unauthorized','authentication','grant deactivated','invalid jwt')):
        out.append('Test the broker connection on the Connections page and renew its authorization if required.')
    if any(x in text for x in ('charmap','codec','decode byte')):
        out.append('Update and restart the app; source files must be read as UTF-8 on Windows.')
    if 'database is locked' in text:
        out.append('Let the active database write finish and retry; use the reference ID to check repeated lock errors in the app log.')
    if not out:
        out.append('Check the app log for this reference ID and the failing stage before changing the query.')
    return out


def failure(exc, stage, request_id=None):
    message=clean(exc) or type(exc).__name__
    return dict(error=message,error_type=type(exc).__name__,stage=stage,
                request_id=request_id,suggestions=hints(message))


def evaluation_error(exc, ctx):
    details=dict(ctx.get('_scan_diagnostic') or {})
    return dict(symbol=ctx.get('symbol'),error=clean(exc),stage='evaluation',
                error_type=type(exc).__name__,**details)
