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
    if result.get('partial') and result.get('scanned') is not None:parts.append(f"Coverage: {result['scanned']}/{result.get('total','?')}")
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


def record(key,label,ok,reason='',now=None):
    from .alert_outbox import _ensure_table,enqueue_in_transaction
    _ensure_table()
    at=now or datetime.now(timezone.utc);stamp=at.timestamp();label=redact(label,240);reason=redact(reason) or 'Job failed without further provider details'
    fingerprint=hashlib.sha256(reason.encode()).hexdigest()
    with closing(sqlite3.connect(DB_PATH,timeout=5)) as con:
        con.execute('PRAGMA busy_timeout=5000')
        con.execute('''CREATE TABLE IF NOT EXISTS job_failure_incidents (
            job_key TEXT PRIMARY KEY,label TEXT NOT NULL,active INTEGER NOT NULL,
            first_failed REAL,last_checked REAL,occurrences INTEGER NOT NULL DEFAULT 0,
            reason TEXT,fingerprint TEXT,last_notified REAL,outbox_id INTEGER)''')
        con.commit();con.execute('BEGIN IMMEDIATE')
        previous=con.execute('SELECT active,fingerprint,last_notified FROM job_failure_incidents WHERE job_key=?',(key,)).fetchone()
        if ok:
            con.execute('UPDATE job_failure_incidents SET active=0,last_checked=? WHERE job_key=?',(stamp,key));con.commit();return None
        notify=not previous or not previous[0] or (previous[1]!=fingerprint and stamp-(previous[2] or 0)>=900)
        con.execute('''INSERT INTO job_failure_incidents(job_key,label,active,first_failed,last_checked,occurrences,reason)
            VALUES(?,?,1,?,?,1,?) ON CONFLICT(job_key) DO UPDATE SET label=excluded.label,active=1,
            first_failed=CASE WHEN active=0 THEN excluded.first_failed ELSE first_failed END,
            last_checked=excluded.last_checked,occurrences=CASE WHEN active=0 THEN 1 ELSE occurrences+1 END,reason=excluded.reason''',
            (key,label,stamp,stamp,reason))
        if not notify:con.commit();return None
        when=at.astimezone(ZoneInfo('America/New_York')).strftime('%Y-%m-%d %H:%M:%S ET')
        message=f'⚠ OptionsDSS job failure\n{label}\n{when}\nReason: {reason}'
        outbox=enqueue_in_transaction(con,message,'job_failure',dict(job_key=key,label=label))
        con.execute('UPDATE job_failure_incidents SET fingerprint=?,last_notified=?,outbox_id=? WHERE job_key=?',(fingerprint,stamp,outbox,key))
        # Reuse the existing bell/history if initialized; outbox is always durable.
        if con.execute("SELECT 1 FROM sqlite_master WHERE name='alert_notifications' AND type='table'").fetchone():
            try:con.execute("INSERT INTO alert_notifications(alert_type,title,detail,source,severity) VALUES('JOB_FAILURE',?,?, 'Job monitor','error')",(label,reason))
            except sqlite3.OperationalError:log.debug('Bell history schema unavailable')
        con.commit();return outbox


def report_result(key,label,result):
    """Notification errors must not turn a completed data job into a failure."""
    try:
        if is_skipped(result):return None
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
