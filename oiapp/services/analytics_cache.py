"""Derived analytics only. Raw data is never modified here."""
import sqlite3
import json
import os
from pathlib import Path
from ..config import DB_PATH

VERSION = 2
CACHE_PATH = Path(DB_PATH).with_name("analytics_cache.db")

def install_revision_tracking(con):
    """Explicit maintenance/precompute only. Tracks all raw writes, not app_cache."""
    con.execute("CREATE TABLE IF NOT EXISTS analytics_source_revision(symbol TEXT PRIMARY KEY, revision INTEGER NOT NULL)")
    for table in ("options", "price_cache"):
        for event, refs in (("INSERT", ("NEW",)), ("DELETE", ("OLD",)), ("UPDATE", ("OLD","NEW"))):
            body = " ".join(f"INSERT INTO analytics_source_revision VALUES ({ref}.symbol,1) ON CONFLICT(symbol) DO UPDATE SET revision=revision+1;" for ref in refs)
            con.execute(f"CREATE TRIGGER IF NOT EXISTS analytics_rev_{table}_{event.lower()} AFTER {event} ON {table} BEGIN {body} END")
    con.execute("CREATE TABLE IF NOT EXISTS analytics_source_identity(id TEXT NOT NULL)")
    con.execute("INSERT INTO analytics_source_identity SELECT lower(hex(randomblob(16))) WHERE NOT EXISTS (SELECT 1 FROM analytics_source_identity)")
    con.execute("CREATE TABLE IF NOT EXISTS analytics_oi_date_revision(symbol TEXT NOT NULL, date TEXT NOT NULL, revision INTEGER NOT NULL, PRIMARY KEY(symbol,date))")
    for event, refs in (("INSERT", ("NEW",)), ("DELETE", ("OLD",)), ("UPDATE", ("OLD","NEW"))):
        body = " ".join(f"INSERT INTO analytics_oi_date_revision SELECT {ref}.symbol,{ref}.date,1 WHERE {ref}.symbol IS NOT NULL AND {ref}.date IS NOT NULL ON CONFLICT(symbol,date) DO UPDATE SET revision=revision+1;" for ref in refs)
        con.execute(f"CREATE TRIGGER IF NOT EXISTS analytics_oi_date_v2_{event.lower()} AFTER {event} ON options BEGIN {body} END")
    con.commit()

def source_version(con, symbol):
    try:
        row = con.execute("SELECT revision FROM analytics_source_revision WHERE symbol=?", (symbol,)).fetchone()
        identity = con.execute("SELECT id FROM analytics_source_identity LIMIT 1").fetchone()
        return identity[0] + ":" + str(row[0] if row else 0) if identity else None
    except sqlite3.OperationalError:
        return None

def connect():
    con = sqlite3.connect(str(CACHE_PATH), timeout=15)
    con.execute("CREATE TABLE IF NOT EXISTS summaries(kind TEXT, symbol TEXT, cutoff TEXT, version INTEGER, source TEXT, payload TEXT, PRIMARY KEY(kind,symbol,cutoff,version))")
    return con

def read(kind, symbols, cutoff, raw):
    if not CACHE_PATH.exists():
        return {}
    try:
        con = sqlite3.connect(str(CACHE_PATH), timeout=2)
    except sqlite3.Error:
        return {}
    try:
        out = {}
        for sym in symbols:
            source = source_version(raw, sym)
            if source is None: continue
            row = con.execute("SELECT payload FROM summaries WHERE kind=? AND symbol=? AND cutoff=? AND version=? AND source=?", (kind,sym,cutoff,VERSION,source)).fetchone()
            if row is not None:
                try:
                    out[sym] = json.loads(row[0])
                except (ValueError, TypeError):
                    continue
        return out
    except sqlite3.Error:
        return {}
    finally:
        con.close()

def write(kind, values, cutoff, sources, raw):
    values = {sym: value for sym,value in values.items() if sources.get(sym) is not None and source_version(raw,sym)==sources[sym]}
    con = connect()
    try:
        con.executemany("INSERT OR REPLACE INTO summaries VALUES(?,?,?,?,?,?)", [(kind,sym,cutoff,VERSION,sources[sym],json.dumps(value,allow_nan=False)) for sym,value in values.items()])
        con.commit()
    finally:
        con.close()


def daily_oi_rows(raw, symbols, cutoff, compute=False):
    """Return cached daily aggregates and compute only missing/changed dates.
    Returns None if revision tracking is unavailable, allowing legacy fallback.
    """
    if not symbols:
        return []
    try:
        identity = raw.execute("SELECT id FROM analytics_source_identity LIMIT 1").fetchone()
        raw.execute("SELECT revision FROM analytics_oi_date_revision LIMIT 1")
        if not identity:
            return None
    except sqlite3.Error:
        return None
    cache = connect() if compute else None
    if cache is None and CACHE_PATH.exists():
        cache = sqlite3.connect(str(CACHE_PATH), timeout=2)
    out = []
    try:
        for sym in symbols:
            dates = raw.execute("""SELECT DISTINCT o.date, COALESCE(r.revision,0)
                FROM options o LEFT JOIN analytics_oi_date_revision r
                ON r.symbol=o.symbol AND r.date=o.date
                WHERE o.symbol=? AND o.date>=? AND o.expiration>=o.date
                ORDER BY o.date DESC""", (sym, cutoff)).fetchall()
            for dt, revision in dates:
                source = identity[0] + ":" + str(revision)
                hit = cache.execute("SELECT payload FROM summaries WHERE kind='oi_date' AND symbol=? AND cutoff=? AND version=? AND source=?", (sym,dt,VERSION,source)).fetchone() if cache else None
                if hit:
                    out.append(json.loads(hit[0]))
                    continue
                row = raw.execute("""SELECT symbol,date,
                    SUM(CASE WHEN LOWER(type) LIKE 'c%' THEN COALESCE(oi,0) ELSE 0 END) call_oi,
                    SUM(CASE WHEN LOWER(type) LIKE 'p%' THEN COALESCE(oi,0) ELSE 0 END) put_oi,
                    SUM(CASE WHEN LOWER(type) LIKE 'c%' THEN COALESCE(volume,0) ELSE 0 END) call_vol,
                    SUM(CASE WHEN LOWER(type) LIKE 'p%' THEN COALESCE(volume,0) ELSE 0 END) put_vol
                    FROM options WHERE symbol=? AND date=? AND expiration>=date
                    GROUP BY symbol,date""", (sym,dt)).fetchone()
                if row is None:
                    continue
                value = dict(row)
                out.append(value)
                if compute:
                    current = raw.execute("SELECT revision FROM analytics_oi_date_revision WHERE symbol=? AND date=?", (sym,dt)).fetchone()
                    if (current[0] if current else 0) == revision:
                        cache.execute("INSERT OR REPLACE INTO summaries VALUES(?,?,?,?,?,?)", ("oi_date",sym,dt,VERSION,source,json.dumps(value,allow_nan=False)))
        if compute:
            cache.commit()
        return out
    except (sqlite3.Error, ValueError):
        return None
    finally:
        if cache:
            cache.close()


def daily_iv_observations(raw, symbols, cutoff, calculate, compute=False):
    """Cache independent IV observations; rank is derived from the requested window."""
    cache = None
    try:
        identity = raw.execute("SELECT id FROM analytics_source_identity LIMIT 1").fetchone()
        raw.execute("SELECT revision FROM analytics_oi_date_revision LIMIT 1")
        if not identity:
            return None
        cols = {r[1] for r in raw.execute("PRAGMA table_info(options)")}
        underlying = "underlying" if "underlying" in cols else "NULL AS underlying"
        cache = connect() if compute else (sqlite3.connect(str(CACHE_PATH), timeout=2) if CACHE_PATH.exists() else None)
        out = {}
        for sym in symbols:
            dates = raw.execute("""SELECT DISTINCT date FROM options
                WHERE symbol=? AND date>=? AND iv>0 ORDER BY date""", (sym,cutoff)).fetchall()
            # Legacy timestamp-shaped dates need the original grouped calculation.
            if any(len(r[0]) != 10 for r in dates):
                return None
            pairs = []
            for (dt,) in dates:
                row = raw.execute("SELECT revision FROM analytics_oi_date_revision WHERE symbol=? AND date=?", (sym,dt)).fetchone()
                revision = row[0] if row else 0
                source = identity[0] + ":" + str(revision)
                hit = cache.execute("SELECT payload FROM summaries WHERE kind='iv_date' AND symbol=? AND cutoff=? AND version=? AND source=?", (sym,dt,VERSION,source)).fetchone() if cache else None
                if hit:
                    value = json.loads(hit[0])
                else:
                    rows = raw.execute(f"""SELECT symbol,date,LOWER(type) AS type,strike,iv,oi,{underlying}
                        FROM options WHERE symbol=? AND date=? AND iv>0 ORDER BY strike""", (sym,dt)).fetchall()
                    value = calculate(rows)
                    if compute:
                        current = raw.execute("SELECT revision FROM analytics_oi_date_revision WHERE symbol=? AND date=?", (sym,dt)).fetchone()
                        if (current[0] if current else 0) == revision:
                            cache.execute("INSERT OR REPLACE INTO summaries VALUES(?,?,?,?,?,?)", ("iv_date",sym,dt,VERSION,source,json.dumps(value,allow_nan=False)))
                if value is not None:
                    pairs.append((dt,value))
            out[sym] = pairs
        if compute:
            cache.commit()
        return out
    except (sqlite3.Error, ValueError, TypeError):
        return None
    finally:
        if cache is not None:
            cache.close()
