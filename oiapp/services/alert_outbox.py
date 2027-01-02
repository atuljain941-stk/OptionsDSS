# oiapp/services/alert_outbox.py
"""
Async publisher/subscriber pattern for alert delivery.

PRODUCER: any code that wants to send an alert calls queue_alert(...).
This writes one row to alert_outbox with status='pending' and returns
immediately -- it does NOT send anything, does NOT touch the network,
and can never block whatever is producing the alert (a price check, a
health-score check, a P&L check) on a slow Telegram API call.

SUBSCRIBER/CONSUMER: process_due_alerts() picks up every pending row
whose due_at has passed, sends it via the right channel, and marks it
sent (with sent_at) or failed (with the error) so it is NEVER resent --
exactly the "pick up what's due, send it, mark it sent" flow requested.
Call this on a schedule; it's wired into Signal Notifier's loop
alongside the other alert checks, on its own short interval, since
delivery should be prompt even though production and delivery are
decoupled.

Why this matters over the old pattern (call send_telegram_message()
inline wherever an alert condition is found): every producer used to
need its own retry/error handling, a slow/failed Telegram call blocked
whatever was checking for the alert condition in the first place, and
there was no single place to see "here's every alert this app has ever
tried to send and whether it went through." Now there's one.
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from ..config import DB_PATH as _OIAPP_DB_PATH
DB_PATH = _OIAPP_DB_PATH

_table_ready = False
_table_lock = threading.Lock()


def _conn():
    c = sqlite3.connect(DB_PATH, timeout=20)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA journal_mode=WAL")
    c.execute("PRAGMA busy_timeout=30000")
    return c


def _ensure_table():
    global _table_ready
    if _table_ready:
        return
    with _table_lock:
        if _table_ready:
            return
        con = _conn()
        try:
            con.execute("""
                CREATE TABLE IF NOT EXISTS alert_outbox (
                    id           INTEGER PRIMARY KEY AUTOINCREMENT,
                    created_at   TEXT NOT NULL,
                    due_at       TEXT NOT NULL,
                    channel      TEXT NOT NULL DEFAULT 'telegram',
                    source       TEXT,
                    message      TEXT NOT NULL,
                    payload_json TEXT,
                    status       TEXT NOT NULL DEFAULT 'pending',
                    attempts     INTEGER NOT NULL DEFAULT 0,
                    sent_at      TEXT,
                    error        TEXT
                )
            """)
            con.execute("CREATE INDEX IF NOT EXISTS idx_alert_outbox_status_due ON alert_outbox(status, due_at)")
            con.commit()
            _table_ready = True
        finally:
            con.close()


def enqueue_in_transaction(con, message, source, payload):
    """Atomically persist a Telegram notification alongside its producer state."""
    now = datetime.now().isoformat(timespec="seconds")
    return con.execute(
        "INSERT INTO alert_outbox(created_at,due_at,channel,source,message,payload_json) "
        "VALUES(?,?,'telegram',?,?,?)",
        (now, now, source, message, json.dumps(payload)),
    ).lastrowid


def queue_alert(
    message: str,
    channel: str = "telegram",
    source: Optional[str] = None,
    due_at: Optional[str] = None,
    payload: Optional[Dict[str, Any]] = None,
) -> int:
    """PRODUCER API. Writes the alert to the outbox and returns its row id
    immediately -- never blocks on network I/O. `source` should identify
    what produced it (e.g. 'telegram_price_alert', 'journal_health',
    'journal_pnl') so get_recent()/the UI can show where each alert came
    from. `due_at` defaults to now (send ASAP); set it in the future to
    schedule delivery for later.
    """
    _ensure_table()
    con = _conn()
    try:
        now = datetime.now().isoformat(timespec="seconds")
        cur = con.execute(
            "INSERT INTO alert_outbox (created_at, due_at, channel, source, message, payload_json) "
            "VALUES (?,?,?,?,?,?)",
            (now, due_at or now, channel, source, message, json.dumps(payload) if payload else None),
        )
        con.commit()
        return cur.lastrowid
    finally:
        con.close()


def _dispatch(row: sqlite3.Row) -> Tuple[bool, Optional[str]]:
    channel = row["channel"]
    try:
        if channel == "telegram":
            from .telegram_alerts import send_telegram_message
            result = send_telegram_message(row["message"])
            ok=bool(result.get('ok'));error=None if ok else result.get("description") or result.get("error") or str(result)
        else:ok,error=False,f"Unknown channel: {channel}"
    except Exception as e:  # noqa: BLE001
        ok,error=False,str(e)
    try:
        from .job_failures import report_delivery
        report_delivery(row,ok,error)
    except Exception as exc:
        logging.getLogger(__name__).warning('Could not record Telegram delivery outcome: %s',type(exc).__name__)
    return ok,error


def process_due_alerts(limit: int = 50, source=None) -> Dict[str, int]:
    """CONSUMER/SUBSCRIBER API. Sends every pending, due alert and marks
    each sent or failed so it is never resent. Call this on a schedule --
    Signal Notifier's loop calls it every tick alongside the other alert
    checks."""
    _ensure_table()
    con = _conn()
    try:
        now = datetime.now().isoformat(timespec="seconds")
        rows = con.execute(
            "SELECT * FROM alert_outbox WHERE status='pending' AND due_at<=? AND (? IS NULL OR source=?) ORDER BY due_at LIMIT ?",
            (now, source, source, limit),
        ).fetchall()
    finally:
        con.close()

    sent = 0
    failed = 0
    for row in rows:
        if row["source"] == "earnings_swing":
            # Atomic claim prevents duplicate delivery across web workers. A
            # crashed/uncertain send remains visible for manual reconciliation.
            con = _conn()
            try:
                claimed = con.execute("UPDATE alert_outbox SET status='sending' WHERE id=? AND status='pending'", (row["id"],)).rowcount
                con.commit()
            finally:
                con.close()
            if not claimed:
                continue
            try:
                payload = json.loads(row["payload_json"])
                from ..scanners.signal_notifier import get_config, get_source
                source_cfg = get_source(int(payload["source_id"]))
                strategy = json.loads((source_cfg or {}).get("query_text") or "{}")
                if not get_config().get("enabled") or not source_cfg or not source_cfg.get("enabled") or strategy.get("telegram") is not True:
                    ok, err = False, "Earnings delivery disabled before dispatch"
                elif datetime.now().timestamp() >= payload["expires"]:
                    ok, err = False, "Earnings notification expired before dispatch"
                else:
                    ok, err = _dispatch(row)
            except Exception as exc:
                ok, err = False, "Earnings delivery requires reconciliation: " + str(exc)
        elif row["source"] == "job_failure":
            con=_conn()
            try:
                claimed=con.execute("UPDATE alert_outbox SET status='sending' WHERE id=? AND status='pending'",(row['id'],)).rowcount
                con.commit()
            finally:con.close()
            if not claimed:continue
            ok,err=_dispatch(row)
        elif row["source"] in ("pa10", "leadership_bases"):
            con = _conn()
            try:
                claimed = con.execute("UPDATE alert_outbox SET status='sending' WHERE id=? AND status='pending'", (row['id'],)).rowcount
                con.commit()
            finally:
                con.close()
            if not claimed:
                continue
            try:
                if row['source'] == 'leadership_bases':
                    from .leadership_bases.service import delivery_allowed
                else:
                    from .price_action10.service import delivery_allowed
                if delivery_allowed(json.loads(row['payload_json'])):
                    ok, err = _dispatch(row)
                else:
                    ok, err = False, row['source']+' event expired, superseded, disabled or changed before delivery'
            except Exception as exc:
                ok, err = False, row['source']+' delivery requires reconciliation: '+type(exc).__name__
        elif row["source"] == "journal_structure":
            con = _conn()
            try:
                claimed = con.execute("UPDATE alert_outbox SET status='sending' WHERE id=? AND status='pending'", (row['id'],)).rowcount
                con.commit()
            finally:
                con.close()
            if not claimed:
                continue
            try:
                from .journal_structure import delivery_allowed
                if delivery_allowed(json.loads(row['payload_json'])):
                    ok, err = _dispatch(row)
                else:
                    ok, err = False, 'Journal trade closed, changed, expired, superseded, or global alerts disabled'
            except Exception as exc:
                ok, err = False, 'Journal structure delivery requires reconciliation: '+type(exc).__name__
        elif row["source"] == "ema_context":
            con=_conn()
            try:
                claimed=con.execute("UPDATE alert_outbox SET status='sending' WHERE id=? AND status='pending'",(row['id'],)).rowcount
                con.commit()
            finally:con.close()
            if not claimed:continue
            try:
                from .ema_context import delivery_allowed
                if delivery_allowed(json.loads(row['payload_json'])):ok,err=_dispatch(row)
                else:ok,err=False,'EMA Context disabled, changed, superseded or expired before delivery'
            except Exception as exc:
                ok,err=False,'EMA Context delivery requires reconciliation: '+type(exc).__name__
        elif row["source"] == "mrt_live":
            con = _conn()
            try:
                claimed = con.execute("UPDATE alert_outbox SET status='sending' WHERE id=? AND status='pending'",
                                      (row["id"],)).rowcount
                con.commit()
            finally:
                con.close()
            if not claimed:
                continue
            try:
                from .mrt_monitor import delivery_allowed
                if delivery_allowed(json.loads(row["payload_json"])):
                    ok, err = _dispatch(row)
                else:
                    ok, err = False, "MRT alert disabled, superseded or expired before delivery"
            except Exception as exc:
                ok, err = False, "MRT delivery requires reconciliation: "+type(exc).__name__
        elif row["source"] in ("momentum_radar","etf_execution","reversal_monitor"):
            # Multiple web workers may have selected the same pending row.
            con = _conn()
            try:
                claimed = con.execute(
                    "UPDATE alert_outbox SET status='sending' WHERE id=? AND status='pending'",
                    (row["id"],),
                ).rowcount
                con.commit()
            finally:
                con.close()
            if not claimed:
                continue
            payload = json.loads(row["payload_json"])
            if row["source"] in ("etf_execution","reversal_monitor") and payload.get("event") not in ("Entry","Exit"):
                ok, err = False, "Suppressed unclassified or non-trade alert"
            elif datetime.now().timestamp() >= payload["expires"]:
                ok, err = False, "Radar entry expired before delivery"
            else:
                ok, err = _dispatch(row)
        else:
            ok, err = _dispatch(row)
        con = _conn()
        try:
            if ok:
                con.execute(
                    "UPDATE alert_outbox SET status='sent', sent_at=?, attempts=attempts+1 WHERE id=?",
                    (datetime.now().isoformat(timespec="seconds"), row["id"]),
                )
                sent += 1
            else:
                con.execute(
                    "UPDATE alert_outbox SET status='failed', error=?, attempts=attempts+1 WHERE id=?",
                    (str(err)[:500], row["id"]),
                )
                failed += 1
            con.commit()
        finally:
            con.close()
    return {"checked": len(rows), "sent": sent, "failed": failed}


def get_recent(status: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
    """For a UI: recent alerts, optionally filtered by status
    ('pending'/'sent'/'failed')."""
    _ensure_table()
    con = _conn()
    try:
        if status:
            rows = con.execute(
                "SELECT * FROM alert_outbox WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit)
            ).fetchall()
        else:
            rows = con.execute("SELECT * FROM alert_outbox ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]
    finally:
        con.close()

