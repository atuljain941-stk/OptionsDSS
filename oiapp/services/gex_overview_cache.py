"""On-demand overview snapshots; no provider I/O in an HTTP request thread.

At most one submitted refresh per process, using the existing background pool.
Old results remain explicitly timestamped while a refresh runs. No startup jobs.
"""
from collections import OrderedDict
from copy import deepcopy
import threading
import time


class OverviewCache:
    def __init__(self, *, clock=time.time, ttl=60, retry=20, limit=12, submit=None):
        self.clock, self.ttl, self.retry, self.limit = clock, ttl, retry, limit
        self.submit = submit
        self.lock = threading.RLock()
        self.entries = OrderedDict()
        self.flight = None

    def _release(self, key, token, error=None):
        with self.lock:
            if self.flight != (key, token):
                return
            entry = self.entries[key]
            if error:
                entry["errors"].append(dict(symbol="refresh", error=error))
            entry["refreshing"] = False
            entry["due"] = self.clock()+(self.retry if entry["errors"] else self.ttl)
            self.flight = None

    def _work(self, key, token, symbols, loader):
        try:
            for symbol in symbols:
                try:
                    row = dict(loader(symbol), overview_cached_at=self.clock())
                    with self.lock:
                        self.entries[key]["rows"][symbol] = row
                except Exception as exc:
                    with self.lock:
                        self.entries[key]["errors"].append(dict(symbol=symbol, error=str(exc)[:180]))
        finally:
            self._release(key, token)

    def read(self, key, symbols, loader):
        with self.lock:
            if key not in self.entries:
                while len(self.entries) >= self.limit:
                    victim = next((k for k in self.entries if not self.flight or k != self.flight[0]), None)
                    if victim is None:
                        return dict(results=[], errors=[], pending=True, refreshing=False, busy=True,
                                    snapshot_at=None, cache_age=None, retry_after=2)
                    del self.entries[victim]
                self.entries[key] = dict(rows={}, errors=[], due=0, refreshing=False)
            entry = self.entries[key]
            self.entries.move_to_end(key)
            start = self.flight is None and self.clock() >= entry["due"]
            if start:
                token = object()
                self.flight = (key, token)
                entry["refreshing"] = True
                entry["errors"] = []
        if start:
            try:
                submit = self.submit
                if submit is None:
                    from .task_executor import get_background_executor
                    submit = get_background_executor().submit
                future = submit(self._work, key, token, tuple(symbols), loader)
                def finished(f):
                    if f.cancelled():
                        self._release(key, token, "Queued refresh cancelled; retry available")
                    elif f.exception() is not None:
                        self._release(key, token, "Refresh failed; retry available")
                future.add_done_callback(finished)
            except Exception as exc:
                self._release(key, token, "Could not queue refresh: "+type(exc).__name__)
        with self.lock:
            rows = [deepcopy(entry["rows"][s]) for s in symbols if s in entry["rows"]]
            at = min((r["overview_cached_at"] for r in rows), default=None)
            pending = entry["refreshing"] or (self.flight is not None and self.clock() >= entry["due"])
            return dict(results=rows, errors=deepcopy(entry["errors"]), pending=pending,
                        refreshing=entry["refreshing"], busy=bool(self.flight and self.flight[0] != key),
                        snapshot_at=at, cache_age=max(0, self.clock()-at) if at is not None else None,
                        retry_after=2, stale=at is not None and self.clock()-at > self.ttl)


overview_cache = OverviewCache()
