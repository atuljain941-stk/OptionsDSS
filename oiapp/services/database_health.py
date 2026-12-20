"""Bounded readiness probe checks the actual SQLite write path without data edits."""
import sqlite3
from contextlib import closing


def check(path=None):
    from ..config import DB_PATH,_SQLITE_CONNECT,_SQLITE_WRITER_LOCK
    target=path or DB_PATH
    available=_SQLITE_WRITER_LOCK.acquire(blocking=False)
    if available:
        _SQLITE_WRITER_LOCK.release()
    if not available:
        return dict(ok=False,status='writer_busy',reason='Application writer lock is held')
    try:
        with closing(_SQLITE_CONNECT(target,timeout=.05)) as c:
            c.execute('SELECT 1').fetchone()
            try:
                c.execute('BEGIN IMMEDIATE')
            finally:
                c.rollback()
        return dict(ok=True,status='ready')
    except sqlite3.Error:
        return dict(ok=False,status='database_unavailable',reason='Read/write readiness probe failed')
