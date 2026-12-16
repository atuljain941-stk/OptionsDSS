"""Bounded, query-scoped adaptive Boolean execution. No market-data I/O."""
import json
import sqlite3
import threading
import time
from collections import defaultdict

VERSION = 1
MAX_STATS = 512


class AdaptivePlan:
    def __init__(self, group, label, requirements, cost, prior=None):
        self.group, self.label = group, label
        self.requirements, self.cost = requirements, cost
        self.prior = prior or {}
        self.stats = {}
        self.metrics = defaultdict(lambda: [0, 0, 0, 0.0])
        self.lock = threading.Lock()

    def _keys(self, node, op, prefix, loaded):
        missing = sorted(set(self.requirements(node)) - set(loaded))
        base = json.dumps([op, self.label(node), missing], separators=(',', ':'))
        return base, json.dumps([base, sorted(prefix)], separators=(',', ':'))

    def _sample(self, key):
        old = self.prior.get(key, [0, 0, 0.0])
        new = self.stats.get(key, [0, 0, 0.0])
        return [old[i] + new[i] for i in range(3)]

    def _priority(self, node, op, prefix, loaded):
        base, conditional = self._keys(node, op, prefix, loaded)
        with self.lock:
            n, decisive, ms = self._sample(conditional)
            if n < 8:
                n, decisive, ms = self._sample(base)
        # Shrink small samples toward neutral selectivity and estimated cost.
        prior_cost = max(.05, float(self.cost(node, loaded)))
        return ((decisive + 2) / (n + 4)) / max(.05, (ms + 4 * prior_cost) / (n + 4))

    def evaluate(self, node, ctx, evaluate_atom, ensure):
        op, children = self.group(node)
        if not op:
            ensure(ctx, self.requirements(node))
            return bool(evaluate_atom(node, ctx))
        remaining = list(children)
        prefix = []
        while remaining:
            loaded = tuple(ctx.get('timeframes', {}))
            child = max(remaining, key=lambda c: self._priority(c, op, prefix, loaded))
            remaining.remove(child)
            keys = self._keys(child, op, prefix, loaded)
            started = time.perf_counter()
            try:
                hit = self.evaluate(child, ctx, evaluate_atom, ensure)
            except Exception:
                with self.lock:
                    self.metrics[self.label(child)][2] += 1
                raise
            elapsed = (time.perf_counter() - started) * 1000
            decisive = not hit if op == 'AND' else hit
            with self.lock:
                for key in set(keys):
                    if key not in self.stats and len(self.stats) >= MAX_STATS:
                        continue
                    a = self.stats.setdefault(key, [0, 0, 0.0])
                    a[0] += 1; a[1] += int(decisive); a[2] += elapsed
                m = self.metrics[self.label(child)]
                m[0] += 1; m[1] += int(hit); m[3] += elapsed
            if decisive:
                return hit
            prefix.append(self.label(child))
        return op == 'AND'

    def profile(self):
        with self.lock:
            return [dict(condition=k, evaluated=v[0], passed=v[1], errors=v[2], worker_ms=round(v[3], 2)) for k, v in self.metrics.items()]

    def merged(self):
        with self.lock:
            keys = set(self.prior) | set(self.stats)
            out = {}
            for key in keys:
                n, decisive, ms = self._sample(key)
                if n > 500:
                    factor = 500 / n
                    n, decisive, ms = 500, decisive * factor, ms * factor
                out[key] = [n, decisive, ms]
            return dict(sorted(out.items(), key=lambda kv: (-kv[1][0], kv[0]))[:MAX_STATS])


def load_stats(db, scope):
    try:
        with sqlite3.connect(db, timeout=.2) as c:
            row = c.execute('SELECT payload FROM scanner_optimizer_stats WHERE scope=?', (scope,)).fetchone()
            return json.loads(row[0]) if row else {}
    except (sqlite3.Error, ValueError):
        return {}


def save_stats(db, scope, plan):
    # One best-effort write per completed scan, never per symbol/filter.
    try:
        with sqlite3.connect(db, timeout=.2) as c:
            c.execute('CREATE TABLE IF NOT EXISTS scanner_optimizer_stats (scope TEXT PRIMARY KEY, payload TEXT NOT NULL, updated REAL NOT NULL)')
            c.execute('INSERT OR REPLACE INTO scanner_optimizer_stats VALUES(?,?,?)', (scope, json.dumps(plan.merged()), time.time()))
            c.execute('DELETE FROM scanner_optimizer_stats WHERE scope IN (SELECT scope FROM scanner_optimizer_stats ORDER BY updated DESC LIMIT -1 OFFSET 256)')
        return True
    except (sqlite3.Error, ValueError):
        return False
