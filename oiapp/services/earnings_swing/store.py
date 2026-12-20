"""Additive v1 migration and short transactions; no existing tables modified."""
import hashlib
import json
import math
import sqlite3
from contextlib import contextmanager, closing
from datetime import datetime, timezone, timedelta
from uuid import uuid4
from .calendar import instant, iso

DDL = '''
CREATE TABLE IF NOT EXISTS es_migrations(version INTEGER PRIMARY KEY, installed_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS es_events(id TEXT PRIMARY KEY, symbol TEXT NOT NULL, event_time TEXT NOT NULL,
 available_at TEXT NOT NULL, received_at TEXT NOT NULL, source TEXT NOT NULL, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS es_events_symbol ON es_events(symbol, available_at);
CREATE TABLE IF NOT EXISTS es_runs(id TEXT PRIMARY KEY, source_id TEXT NOT NULL, started TEXT NOT NULL,
 finished TEXT, status TEXT NOT NULL, body TEXT);
CREATE TABLE IF NOT EXISTS es_leases(key TEXT PRIMARY KEY, owner TEXT NOT NULL, expires TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS es_evaluations(id TEXT PRIMARY KEY, run_id TEXT NOT NULL, lifecycle_id TEXT NOT NULL,
 symbol TEXT NOT NULL, captured TEXT NOT NULL, state TEXT NOT NULL, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS es_evaluations_life ON es_evaluations(lifecycle_id, captured);
CREATE TABLE IF NOT EXISTS es_lifecycle(id TEXT PRIMARY KEY, source_id TEXT NOT NULL, symbol TEXT NOT NULL,
 event_id TEXT NOT NULL, direction TEXT NOT NULL, state TEXT NOT NULL, updated TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS es_notifications(id INTEGER PRIMARY KEY, lifecycle_id TEXT NOT NULL,
 fingerprint TEXT NOT NULL, created TEXT NOT NULL, message TEXT NOT NULL, outbox_id INTEGER,
 UNIQUE(lifecycle_id, fingerprint));
CREATE TABLE IF NOT EXISTS es_positions(id TEXT PRIMARY KEY, lifecycle_id TEXT NOT NULL,
 kind TEXT NOT NULL CHECK(kind IN ('actual','hypothetical')), captured TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS es_outcomes(lifecycle_id TEXT PRIMARY KEY, captured TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS es_rejected_outcomes(lifecycle_id TEXT PRIMARY KEY, captured TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS es_learning_runs(id TEXT PRIMARY KEY, created TEXT NOT NULL, status TEXT NOT NULL,
 protocol TEXT NOT NULL, body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS es_models(id TEXT PRIMARY KEY, created TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 0,
 body TEXT NOT NULL);
'''


def dumps(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False, default=str)


def identity(*parts):
    return hashlib.sha256(dumps(parts).encode()).hexdigest()[:32]


@contextmanager
def connect(path=None):
    if path is None:
        from ...config import DB_PATH
        path = DB_PATH
    with closing(sqlite3.connect(path, timeout=5)) as c:
        c.row_factory = sqlite3.Row
        with c:
            yield c


def migrate(path=None):
    with connect(path) as c:
        c.executescript(DDL)
        c.execute('INSERT OR IGNORE INTO es_migrations VALUES(1,?)', (iso(datetime.now(timezone.utc)),))


def claim(key, now, path=None, seconds=300):
    owner = uuid4().hex
    with connect(path) as c:
        c.execute('''INSERT INTO es_leases VALUES(?,?,?) ON CONFLICT(key) DO UPDATE SET
        owner=excluded.owner, expires=excluded.expires WHERE es_leases.expires<=?''',
                  (key, owner, iso(instant(now)+timedelta(seconds=seconds)), iso(now)))
        row = c.execute('SELECT owner FROM es_leases WHERE key=?', (key,)).fetchone()
        return owner if row and row[0] == owner else None


def renew(key, owner, now, path=None, seconds=300):
    with connect(path) as c:
        changed = c.execute('UPDATE es_leases SET expires=? WHERE key=? AND owner=? AND expires>?',
                            (iso(instant(now)+timedelta(seconds=seconds)), key, owner, iso(now))).rowcount
    if not changed:
        raise RuntimeError('Scan lease lost; results discarded')


def release(key, owner, path=None):
    with connect(path) as c:
        c.execute('DELETE FROM es_leases WHERE key=? AND owner=?', (key, owner))


def ingest_event(body, now, path=None):
    data = dict(body)
    symbol = str(data['symbol']).upper().strip()
    import re
    if not re.fullmatch(r'[A-Z][A-Z0-9.\-]{0,14}', symbol):
        raise ValueError('Use normalized US-listed symbols')
    for key in ('event_time','available_at'):
        data[key] = iso(data[key])
    data['received_at'] = iso(now)  # caller cannot backdate engine knowledge
    if instant(data['available_at']) < instant(data['event_time']):
        raise ValueError('Release evidence cannot be available before the event')
    if instant(data['available_at']) > instant(now):
        raise ValueError('Event evidence is not available yet')
    if not data.get('source') or not data.get('source_url','').startswith('https://'):
        raise ValueError('Source name and original HTTPS source URL required')
    if data.get('information') not in ('improving','deteriorating','mixed','unavailable'):
        raise ValueError('Invalid information direction')
    if data['information'] in ('improving','deteriorating') and not data.get('changes') and not data.get('source_passage'):
        raise ValueError('Directional information requires original supporting source passage or sourced changes')
    data['symbol'] = symbol
    data['verified'] = data.get('verified') is True
    if not isinstance(data.get('changes', []), list):
        raise ValueError('changes must be a list of sourced observations')
    for item in data.get('changes', []):
        if not isinstance(item, dict) or not item.get('passage') or not item.get('source_url','').startswith('https://'):
            raise ValueError('Each change needs its original passage and source URL')
        item['published_at'] = iso(item['published_at'])
        if instant(item['published_at']) > instant(data['available_at']):
            raise ValueError('A change cannot be used before its publication')
    if data.get('next_earnings'):
        data['next_earnings'] = iso(data['next_earnings'])
    ident = identity(symbol, data['event_time'], data['available_at'], data)
    with connect(path) as c:
        c.execute('INSERT OR IGNORE INTO es_events VALUES(?,?,?,?,?,?,?)',
                  (ident, symbol, data['event_time'], data['available_at'], data['received_at'], data['source'], dumps(data)))
    return ident


def latest_event(c, symbol, now):
    row = c.execute('''SELECT id,body FROM es_events WHERE symbol=? AND event_time<=? AND
        available_at<=? AND received_at<=? ORDER BY event_time DESC,available_at DESC,received_at DESC LIMIT 1''',
                    (symbol, iso(now), iso(now), iso(now))).fetchone()
    return dict(json.loads(row['body']), id=row['id']) if row else None


def record(run_id, source_id, row, now, path=None, notify=False):
    ident = row['lifecycle_id']
    if notify:
        from ..alert_outbox import _ensure_table
        _ensure_table()
    with connect(path) as c:
        previous = c.execute('SELECT body FROM es_lifecycle WHERE id=?', (ident,)).fetchone()
        old = json.loads(previous[0]) if previous else None
        if old and old.get('first_snapshot'):
            row['first_snapshot'],row['first_seen_at'] = old['first_snapshot'],old['first_seen_at']
        elif row.get('entry') is not None and row.get('underlying_r',0)>0:
            row['first_seen_at'] = iso(now)
            row['first_snapshot'] = {k:row.get(k) for k in ('entry','target','invalidation','underlying_r','exit_at','direction')}
        # Terminal setup outcomes never silently reopen on a later scan.
        if old and old['state'] in ('INVALIDATED','EXPIRED','CLOSED'):
            row = dict(row, state=old['state'])
        if old and old.get('confirmed_at'):
            for key in ('confirmed_at','entry','invalidation','target','exit_at','underlying_r','underlying_rr','trigger','trigger_level','entry_snapshot'):
                if key in old:
                    row[key] = old[key]
            if row['state'] in ('WATCHING','PREPARING'):
                row['state'] = 'CONFIRMED'
        if row['state'] == 'CONFIRMED' and not row.get('confirmed_at'):
            row['confirmed_at'] = iso(now)
            row['entry_snapshot'] = {k:row.get(k) for k in ('entry','target','invalidation','underlying_r','rs','instruments','rules_version','model_version')}
        c.execute('INSERT OR IGNORE INTO es_evaluations VALUES(?,?,?,?,?,?,?)',
                  (identity(run_id, ident), run_id, ident, row['symbol'], iso(now), row['state'], dumps(row)))
        c.execute('''INSERT INTO es_lifecycle VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET
            state=excluded.state, updated=excluded.updated, body=excluded.body''',
                  (ident, str(source_id), row['symbol'], row['event_id'], row['direction'], row['state'], iso(now), dumps(row)))
        # State/risk eligibility changes notify once; every bar remains in evaluations.
        fingerprint = identity(row['state'], row.get('execution_status'), sorted(row.get('blockers', [])))
        row['message'] = message(row)
        cur = c.execute('INSERT OR IGNORE INTO es_notifications(lifecycle_id,fingerprint,created,message) VALUES(?,?,?,?)',
                        (ident, fingerprint, iso(now), row['message']))
        if cur.rowcount and notify:
            from ..alert_outbox import enqueue_in_transaction
            outbox = enqueue_in_transaction(c, row['message'], 'earnings_swing', {'lifecycle_id':ident,'source_id':str(source_id),'state':row['state'],
                'expires':(instant(now)+timedelta(seconds=900 if row['state']=='CONFIRMED' else 86400)).timestamp()})
            c.execute('UPDATE es_notifications SET outbox_id=? WHERE id=?', (outbox, cur.lastrowid))
            row['notification_queued'] = True
    return row


def message(row):
    fmt = lambda x: 'Unavailable' if x is None else f'{x:.2f}'
    return (f"{row['symbol']} | {row['direction']} | {row['state']}\n"
            f"Trigger: {row.get('trigger','Unavailable')} | Entry reference: {fmt(row.get('entry'))}\n"
            f"Invalidation: {fmt(row.get('invalidation'))} | Target: {fmt(row.get('target'))} | Horizon: {row.get('holding_sessions')} sessions\n"
            f"Instrument: {row.get('instrument_summary','No executable option quote')} | Planned-exit R/R: {fmt(row.get('planned_rr'))}\n"
            f"Underlying R/R: {fmt(row.get('underlying_rr'))} (advisory) | Evidence: {row.get('evidence','Unvalidated')} | Probability: Unvalidated\n"
            f"Risks/data limitations: {'; '.join(row.get('warnings',[])+row.get('blockers',[])) or 'Overnight gap and model risk'}")
