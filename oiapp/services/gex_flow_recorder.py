"""Keeps the 0DTE trade collectors running for SPY, QQQ and IWM during the session.

On by default and independent of the page and the scheduler pause, like the strike
snapshots. The Market Read switch turns it off. A collector stopped by hand on the
flow tab stays off for that day. Market data only: nothing here can place an order.
"""
from contextlib import closing
from datetime import datetime
import logging
import sqlite3
import threading
import time

from .delta_flow import ET
from .gex_flow_read import SYMBOLS, session

WIDTH = 10            # strikes per side, as on the flow tab
RETRY_SECONDS = 600   # each start already retries with backoff; do not hammer the provider
_lock = threading.Lock()
_threads, _tried = {}, {}


def install(path, start_worker=True):
    with closing(sqlite3.connect(path, timeout=5)) as con, con:
        con.execute('CREATE TABLE IF NOT EXISTS gex_flow_settings (id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL)')
        con.execute('INSERT OR IGNORE INTO gex_flow_settings VALUES(1,1)')
    if start_worker:
        with _lock:
            if path not in _threads or not _threads[path].is_alive():
                _threads[path] = threading.Thread(target=_loop, args=(path,), name='gex-flow-recorder', daemon=True)
                _threads[path].start()


def enabled(path):
    with closing(sqlite3.connect(path, timeout=5)) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='gex_flow_settings'").fetchone():
            return True
        row = con.execute('SELECT enabled FROM gex_flow_settings WHERE id=1').fetchone()
    return bool(row is None or row[0])


def switch(path, value):
    """Save the choice, then start or stop today's collectors to match."""
    from . import delta_flow_live as flow
    install(path, start_worker=False)
    with closing(sqlite3.connect(path, timeout=5)) as con, con:
        con.execute('UPDATE gex_flow_settings SET enabled=? WHERE id=1', (int(value),))
    today = datetime.now(ET).date().isoformat()
    for symbol in SYMBOLS:
        if value:
            with flow.LOCK:
                flow.HELD.discard(((symbol, 'today', 'today'), today))
            _tried.pop(symbol, None)
        else:
            flow.stop(symbol)
    if value:
        tick(path)


def tick(path, now=None):
    """Start whichever collectors should be running and are not."""
    from . import delta_flow_live as flow
    now = now or datetime.now(ET)
    bounds = session(now.date())
    if not bounds or not bounds[0] <= now < bounds[1] or not enabled(path):
        return
    for symbol in SYMBOLS:
        key = symbol, 'today', 'today'
        with flow.LOCK:
            task = flow.ACTIVE.get(key)
            skip = task is not None and not task.done() or (key, now.date().isoformat()) in flow.HELD
        if skip or time.monotonic()-_tried.get(symbol, -RETRY_SECONDS) < RETRY_SECONDS:
            continue
        _tried[symbol] = time.monotonic()
        try:
            flow.start(symbol, WIDTH)
        except Exception as exc:
            # Provider text can contain credentials; log the type only.
            logging.getLogger(__name__).warning('0DTE recording for %s did not start: %s', symbol, type(exc).__name__)


def _loop(path):
    event = threading.Event()
    while True:
        try:
            tick(path)
        except Exception as exc:
            logging.getLogger(__name__).warning('0DTE recorder tick failed: %s', type(exc).__name__)
        event.wait(5)
