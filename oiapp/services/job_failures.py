"""Durable operational failure notices, independent of trading-alert switches."""
from contextlib import closing
from datetime import datetime,timezone
import hashlib
import json
import logging
import re
import sqlite3
from zoneinfo import ZoneInfo
from ..config import DB_PATH

log=logging.getLogger(__name__)


def redact(value,limit=1400):
    text=json.dumps(value,default=str) if isinstance(value,(dict,list)) else str(value or '')
    text=re.sub(r'(?i)\b(authorization|client[_ -]?secret|refresh[_ -]?token|access[_ -]?token|id[_ -]?token|password|api[_ -]?key|token|secret)([\"\']?\s*[:=]\s*)(?:[\"\'][^\"\']*[\"\']|[^\s,;}]+)',r'\1\2[REDACTED]',text)
    text=re.sub(r'(?i)\bBearer\s+\S+','Bearer [REDACTED]',text)
    text=re.sub(r'\b(?:bot)?\d{5,}:[A-Za-z0-9_-]{20,}\b','[REDACTED]',text)
    text=re.sub(r'\b[A-Za-z0-9_-]{40,}(?:\.[A-Za-z0-9_-]+)*\b','[REDACTED]',text)
    text=re.sub(r'(https?://)[^/@\s]+:[^/@\s]+@',r'\1[REDACTED]@',text)
    return text[:limit]


def describe(result):
    """Keep provider reasons and affected symbols, not just failed counts."""
    if not isinstance(result,dict):return redact(result) or 'Job returned no result'
    parts=[]
    for field in ('error','warning','message','reason'):
        if result.get(field):parts.append(str(result[field]))
    for field in ('failed','errored','timed_out'):
        if result.get(field):parts.append(f'{field}: {result[field]}')
    for item in failed_deliveries(result)[:5]:
        parts.append(f"{item.get('symbol','')}: {item.get('telegram_error') or ('Telegram credentials not configured' if result.get('telegram_configured') is False else 'Telegram delivery failed; provider gave no further details')}")
    for field in ('errors','sample_errors'):
        value=result.get(field)
        if isinstance(value,dict):parts.extend(f'{k}: {v}' for k,v in list(value.items())[:5])
        elif isinstance(value,list):
            for item in value[:5]:
                if isinstance(item,dict):parts.append(f"{item.get('symbol','')} {item.get('timeframe','')}: {item.get('error') or item.get('reason') or item}")
                else:parts.append(str(item))
        elif value:parts.append(f'{field}: {value}')
    for item in (result.get('results') or [])[:20]:
        if isinstance(item,dict) and (item.get('error') or item.get('ok') is False):parts.append(f"{item.get('symbol','')}: {item.get('error') or 'Failed without provider details'}")
    if result.get('stale_symbols'):parts.append('Stale symbols: '+', '.join(result['stale_symbols'][:10]))
    if result.get('total') is not None and result.get('scanned') is not None:
        total, ready = result['total'], result.get('evaluated',result['scanned'])
        parts.append(f"Watchlist coverage: {ready}/{total}"+(f" ({ready/total:.1%})" if total else ''))
    for symbol, reason in list((result.get('price_errors') or {}).items())[:3]:
        parts.append(f'{symbol}: {reason}')
    recovery = result.get('price_recovery') or {}
    if recovery.get('attempted'):
        parts.append(f"Validation fallback recovered {recovery['recovered']}/{recovery['attempted']} symbols")
    return redact('; '.join(dict.fromkeys(parts))) or 'Job failed without further provider details'


def is_skipped(result):
    return isinstance(result,dict) and any(result.get(k) is True for k in ('skipped','paused','busy','cancelled'))


def failed_deliveries(result):
    if result.get('preview'):return []
    return [a for a in result.get('alerts',[]) if isinstance(a,dict) and a.get('telegram_ok') is False and not a.get('ai_blocked')]


def has_failure(result):
    if not isinstance(result,dict):return True
    if is_skipped(result):return False
    return result.get('ok') is False or bool(failed_deliveries(result)) or any(bool(result.get(k)) for k in ('error','warning','errors','sample_errors','failed','errored','timed_out','delivery_failed','stale_symbols','partial')) or any(isinstance(r,dict) and (r.get('error') or r.get('ok') is False) for r in result.get('results',[]))


def diagnosis(reason):
    """Stable cause classes and actionable runbooks; never execute arbitrary code."""
    value = str(reason).lower()
    for markers, cause, action in (
        (('invalid_grant','invalid jwt','grant deactivated','credentials','http 401','unauthorized'), 'authentication', 'Check provider credentials and reconnect in Market Data Connection; do not retry revoked credentials indefinitely.'),
        (('429','rate limit','rate limited'), 'rate_limit', 'Reduce refresh concurrency or watchlist size; retry on the next scheduled run.'),
        (('no usable session bars','missing most recent','incomplete prior session','stale provider','no extended-session','no candles in the selected'), 'candle_validation', 'Check exchange session and provider candle timestamps; use validated Yahoo price fallback if enabled. Never substitute stale candles.'),
        (('partial price refresh',), 'partial_price', 'Available symbols were processed. Check missing symbols and provider coverage on the next scheduled run.'),
        (('timeout','timed out','deadline','budget exceeded','did not finish'), 'timeout', 'Retry read-only fetch within its deadline; check provider latency and worker capacity.'),
        (('database is locked','sqlite','database connection'), 'database', 'Check database health and writer contention; retry only safe operations.'),
        (('calendar unavailable',), 'calendar', 'Check exchange calendar dependency and timezone; keep scheduled sends paused until valid.'),
        (('query parse error','dashboard tile not found','unknown source kind','no symbols found'), 'configuration', 'Correct the saved query, source configuration or watchlist before the next run.'),
        (('telegram',), 'delivery', 'Check Telegram connection and delivery status; reconcile uncertain sends before replay.'),
        (('fresh market data unavailable','fresh price data unavailable','fresh benchmark unavailable'), 'market_data', 'Check benchmark and provider connectivity; do not generate signals without validated data.'),
    ):
        if any(marker in value for marker in markers):
            return cause, action
    return 'unknown', 'Inspect the job logs and stack trace; fix the underlying cause and run regression tests before deployment.'


def price_degraded(result):
    """Only a successful price-only partial is degradable; never mask delivery,
    benchmark, indicator, or other errors."""
    if not isinstance(result,dict) or result.get('ok') is not True or not result.get('partial'):
        return False
    if result.get('benchmark_ready') is False or failed_deliveries(result):
        return False
    if any(result.get(k) for k in ('error','errors','sample_errors','failed','errored','timed_out','delivery_failed','stale_symbols')):
        return False
    if any(isinstance(r,dict) and (r.get('error') or r.get('ok') is False) for r in result.get('results',[])):
        return False
    prices = result.get('prices') or {}
    ready = int(prices.get('cached',0))+int(prices.get('refreshed',0))
    missing = int(prices.get('unavailable',0))
    return bool(ready and missing and str(result.get('warning','')).startswith('Partial price refresh:'))


def _ensure_incidents(con):
    con.execute('''CREATE TABLE IF NOT EXISTS job_failure_incidents (
        job_key TEXT PRIMARY KEY,label TEXT NOT NULL,active INTEGER NOT NULL,
        first_failed REAL,last_checked REAL,occurrences INTEGER NOT NULL DEFAULT 0,
        reason TEXT,fingerprint TEXT,last_notified REAL,outbox_id INTEGER)''')
    columns = {r[1] for r in con.execute('PRAGMA table_info(job_failure_incidents)')}
    for name, definition in (('severity',"TEXT NOT NULL DEFAULT 'error'"),('cause',"TEXT NOT NULL DEFAULT 'unknown'"),
                             ('action',"TEXT"),('resolved_at',"REAL"),('coverage',"REAL")):
        if name not in columns:
            con.execute(f'ALTER TABLE job_failure_incidents ADD COLUMN {name} {definition}')
    con.execute('''CREATE TABLE IF NOT EXISTS operations_recovery_events (
        id INTEGER PRIMARY KEY,job_key TEXT NOT NULL,label TEXT NOT NULL,observed REAL NOT NULL,
        attempted INTEGER NOT NULL,recovered INTEGER NOT NULL,remaining INTEGER NOT NULL)''')
    con.execute('CREATE INDEX IF NOT EXISTS idx_operations_recovery_time ON operations_recovery_events(observed)')


def list_incidents(limit=100):
    with closing(sqlite3.connect(DB_PATH,timeout=5)) as con:
        con.row_factory=sqlite3.Row
        con.execute('BEGIN IMMEDIATE')
        _ensure_incidents(con)
        con.commit()
        counts = dict(con.execute("SELECT CASE WHEN active=0 THEN 'resolved' ELSE severity END, COUNT(*) FROM job_failure_incidents GROUP BY 1"))
        rows = [dict(r) for r in con.execute('SELECT job_key,label,active,first_failed,last_checked,occurrences,reason,last_notified,severity,cause,action,resolved_at,coverage FROM job_failure_incidents ORDER BY active DESC,last_checked DESC LIMIT ?', (max(1,min(200,int(limit))),))]
        since=datetime.now(timezone.utc).timestamp()-7*86400
        attempted,recovered=con.execute('SELECT COALESCE(SUM(attempted),0),COALESCE(SUM(recovered),0) FROM operations_recovery_events WHERE observed>=?',(since,)).fetchone()
    return dict(counts=counts, incidents=rows,recovery=dict(attempted=attempted,recovered=recovered))


def record(key,label,ok,reason='',now=None,*,severity='error',coverage=None):
    from .alert_outbox import _ensure_table,enqueue_in_transaction
    _ensure_table()
    at=now or datetime.now(timezone.utc);stamp=at.timestamp();label=redact(label,240);reason=redact(reason) or 'Job failed without further provider details'
    cause,action=diagnosis(reason)
    if severity=='degraded':
        cause,action='partial_price','Available symbols were processed; check missing symbols and provider coverage on the next scheduled run.'
    # Changing symbol lists, counts and provider wording are not new incidents.
    identity = cause if cause != 'unknown' else re.sub(r'\b\d+\b','#',reason)
    fingerprint=hashlib.sha256((severity+':'+identity).encode()).hexdigest()
    with closing(sqlite3.connect(DB_PATH,timeout=5)) as con:
        con.execute('PRAGMA busy_timeout=5000')
        con.execute('BEGIN IMMEDIATE')
        _ensure_incidents(con)
        previous=con.execute('SELECT active,fingerprint,last_notified,occurrences,severity FROM job_failure_incidents WHERE job_key=?',(key,)).fetchone()
        if ok:
            con.execute('UPDATE job_failure_incidents SET active=0,last_checked=?,resolved_at=CASE WHEN active=1 THEN ? ELSE resolved_at END WHERE job_key=?',(stamp,stamp,key));con.commit();return None
        occurrences = previous[3]+1 if previous and previous[0] else 1
        # Healthy partial coverage is recorded, not sent to Telegram every hour.
        # Escalate low coverage immediately or a persistent partial on run three.
        actionable = severity != 'degraded' or coverage is None or coverage < .8 or occurrences >= 3
        notify=actionable and (not previous or not previous[0] or not previous[2] or
                               (previous[1]!=fingerprint and (previous[4]=='degraded' and severity=='error' or stamp-(previous[2] or 0)>=900)))
        con.execute('''INSERT INTO job_failure_incidents(job_key,label,active,first_failed,last_checked,occurrences,reason)
            VALUES(?,?,1,?,?,1,?) ON CONFLICT(job_key) DO UPDATE SET label=excluded.label,active=1,
            first_failed=CASE WHEN active=0 THEN excluded.first_failed ELSE first_failed END,
            last_checked=excluded.last_checked,occurrences=CASE WHEN active=0 THEN 1 ELSE occurrences+1 END,reason=excluded.reason,
            last_notified=CASE WHEN active=0 THEN NULL ELSE last_notified END,
            fingerprint=CASE WHEN active=0 THEN NULL ELSE fingerprint END''',
            (key,label,stamp,stamp,reason))
        con.execute('UPDATE job_failure_incidents SET severity=?,cause=?,action=?,coverage=?,resolved_at=NULL WHERE job_key=?',(severity,cause,action,coverage,key))
        if not notify:con.commit();return None
        when=at.astimezone(ZoneInfo('America/New_York')).strftime('%Y-%m-%d %H:%M:%S ET')
        heading='OptionsDSS degraded operation' if severity=='degraded' else 'OptionsDSS job failure'
        message=f'⚠ {heading}\n{label}\n{when}\nReason: {reason}\nOccurrences: {occurrences}\nNext action: {action}'
        outbox=enqueue_in_transaction(con,message,'job_failure',dict(job_key=key,label=label))
        con.execute('UPDATE job_failure_incidents SET fingerprint=?,last_notified=?,outbox_id=? WHERE job_key=?',(fingerprint,stamp,outbox,key))
        # Reuse the existing bell/history if initialized; outbox is always durable.
        if con.execute("SELECT 1 FROM sqlite_master WHERE name='alert_notifications' AND type='table'").fetchone():
            try:con.execute("INSERT INTO alert_notifications(alert_type,title,detail,source,severity) VALUES('JOB_FAILURE',?,?, 'Job monitor',?)",(label,reason,'warn' if severity=='degraded' else 'error'))
            except sqlite3.OperationalError:log.debug('Bell history schema unavailable')
        con.commit();return outbox


def record_recovery(key,label,recovery):
    if not recovery or not recovery.get('attempted'):
        return
    stamp=datetime.now(timezone.utc).timestamp()
    with closing(sqlite3.connect(DB_PATH,timeout=5)) as con:
        con.execute('BEGIN IMMEDIATE')
        _ensure_incidents(con)
        con.execute('INSERT INTO operations_recovery_events(job_key,label,observed,attempted,recovered,remaining) VALUES(?,?,?,?,?,?)',
                    (str(key),redact(label,240),stamp,int(recovery['attempted']),int(recovery.get('recovered',0)),int(recovery.get('remaining',0))))
        con.execute('DELETE FROM operations_recovery_events WHERE observed<?',(stamp-30*86400,))
        con.commit()


def report_result(key,label,result):
    """Notification errors must not turn a completed data job into a failure."""
    try:
        if is_skipped(result):return None
        if isinstance(result,dict):
            try:record_recovery(key,label,result.get('price_recovery'))
            except Exception as exc:log.warning('Could not persist recovery telemetry: %s',type(exc).__name__)
        if price_degraded(result):
            prices=result['prices']
            ready=int(prices.get('cached',0))+int(prices.get('refreshed',0))
            total=ready+int(prices.get('unavailable',0))
            if result.get('total') and result.get('scanned') is not None:
                ready,total=result.get('evaluated',result['scanned']),result['total']
            return record(str(key),label,False,describe(result),severity='degraded',coverage=ready/total)
        return record(str(key),label,not has_failure(result),describe(result))
    except Exception as exc:
        log.warning('Could not persist job failure notification: %s',type(exc).__name__)
        return None


def job_label(job_key):
    m=re.fullmatch(r'wl_(.+)_(\d+)',job_key)
    if m:
        action,wl_id=m.groups();name='Watchlist #'+wl_id
        try:
            with closing(sqlite3.connect(DB_PATH,timeout=3)) as con:
                r=con.execute('SELECT name FROM watchlists WHERE id=?',(int(wl_id),)).fetchone()
            if r:name=r[0]
        except sqlite3.Error:pass
        return f'{name} · {action.replace("_"," ")}'
    return job_key.replace('_',' ')


def report_job(job_key,ok,note=''):
    return report_result('job:'+job_key,job_label(job_key),dict(ok=bool(ok),error=note if not ok else None))


def report_source(source,result):
    sid=source.get('id');label=f"Signal Notifier · {source.get('label') or source.get('kind')} · source #{sid}"
    if source.get('watchlist_id'):label+=' · '+job_label('wl_source_'+str(source['watchlist_id']))
    return report_result('source:'+str(sid),label,result)


def report_delivery(row,ok,error):
    if row['source']=='job_failure':return
    try:payload=json.loads(row['payload_json'] or '{}')
    except (ValueError,TypeError):payload={}
    if not isinstance(payload,dict):payload={}
    key='delivery:'+str(row['source'])+':'+str(payload.get('source_id') or '')
    return report_result(key,f"Telegram delivery · {row['source']} · outbox #{row['id']}",dict(ok=ok,error=error if not ok else None))
