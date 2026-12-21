"""Derived analytics only. Raw data is never modified here."""
import sqlite3
import json
import os
from pathlib import Path
from ..config import DB_PATH, _SQLITE_CONNECT

VERSION = 3  # Canonical source-preferred OI/IV observations; old summaries cannot be reused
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
    """Independent derived-cache connection; never take the raw DB writer lock."""
    con = _SQLITE_CONNECT(str(CACHE_PATH), timeout=2)
    try:
        mode = con.execute("PRAGMA journal_mode").fetchone()[0]
        if mode.lower() != "wal":
            con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("PRAGMA busy_timeout=2000")
        con.execute("CREATE TABLE IF NOT EXISTS summaries(kind TEXT, symbol TEXT, cutoff TEXT, version INTEGER, source TEXT, payload TEXT, PRIMARY KEY(kind,symbol,cutoff,version))")
        return con
    except Exception:
        con.close()
        raise


def read(kind, symbols, cutoff, raw):
    if not CACHE_PATH.exists():
        return {}
    try:
        con = _SQLITE_CONNECT(str(CACHE_PATH), timeout=2)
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
    if not values:
        return
    con = connect()
    try:
        con.executemany("INSERT OR REPLACE INTO summaries VALUES(?,?,?,?,?,?)", [(kind,sym,cutoff,VERSION,sources[sym],json.dumps(value,allow_nan=False)) for sym,value in values.items()])
        con.commit()
    finally:
        con.close()


def _daily_batch(raw, symbols, cutoff, kind, calculate=None, compute=False):
    """Bulk revision/cache reads and bounded batches of missing raw dates."""
    from itertools import groupby
    cache = None
    try:
        identity = raw.execute("SELECT id FROM analytics_source_identity LIMIT 1").fetchone()
        raw.execute("SELECT revision FROM analytics_oi_date_revision LIMIT 1")
        if not identity:
            return None
        try:
            cache = connect() if compute else (_SQLITE_CONNECT(str(CACHE_PATH), timeout=2) if CACHE_PATH.exists() else None)
        except sqlite3.Error:
            cache = None
        iv = kind == "iv_date"
        cols = {r[1] for r in raw.execute("PRAGMA table_info(options)")}
        underlying = "underlying" if "underlying" in cols else "NULL AS underlying"
        condition = "o.iv>0" if iv else "o.expiration>=o.date"
        values = {}
        symbols = sorted(set(symbols))
        for offset in range(0,len(symbols),32):
            batch = symbols[offset:offset+32]
            ph = ",".join("?" for _ in batch)
            dates = raw.execute(f"""SELECT DISTINCT o.symbol,o.date,COALESCE(r.revision,0)
                FROM options_daily_latest o LEFT JOIN analytics_oi_date_revision r
                ON r.symbol=o.symbol AND r.date=o.date
                WHERE o.symbol IN ({ph}) AND o.date>=? AND {condition}""", (*batch,cutoff)).fetchall()
            if iv and any(len(row[1]) != 10 for row in dates):
                return None
            revisions = {(sym,dt): identity[0]+":"+str(rev) for sym,dt,rev in dates}
            if cache:
                for sym,dt,source,payload in cache.execute(f"""SELECT symbol,cutoff,source,payload
                    FROM summaries WHERE kind=? AND version=? AND symbol IN ({ph}) AND cutoff>=?""",
                    (kind,VERSION,*batch,cutoff)):
                    if revisions.get((sym,dt)) == source:
                        try:
                            values[sym,dt] = json.loads(payload)
                        except (ValueError,TypeError):
                            pass
            missing = [key for key in revisions if key not in values]
            for start in range(0,len(missing),200):
                keys = missing[start:start+200]
                placeholders = ",".join("(?,?)" for _ in keys)
                args = [v for key in keys for v in key]
                if iv:
                    query = f"""SELECT o.symbol,o.date,LOWER(o.type) AS type,o.strike,o.iv,o.oi,{underlying}
                        FROM options_daily_latest o JOIN wanted w ON w.symbol=o.symbol AND w.dt=o.date
                        WHERE o.iv>0 ORDER BY o.symbol,o.date,o.strike"""
                else:
                    query = """SELECT o.symbol,o.date,
                        SUM(CASE WHEN LOWER(o.type) LIKE 'c%' THEN COALESCE(o.oi,0) ELSE 0 END) call_oi,
                        SUM(CASE WHEN LOWER(o.type) LIKE 'p%' THEN COALESCE(o.oi,0) ELSE 0 END) put_oi,
                        SUM(CASE WHEN LOWER(o.type) LIKE 'c%' THEN COALESCE(o.volume,0) ELSE 0 END) call_vol,
                        SUM(CASE WHEN LOWER(o.type) LIKE 'p%' THEN COALESCE(o.volume,0) ELSE 0 END) put_vol
                        FROM options_daily_latest o JOIN wanted w ON w.symbol=o.symbol AND w.dt=o.date
                        WHERE o.expiration>=o.date GROUP BY o.symbol,o.date"""
                rows = raw.execute(f"WITH wanted(symbol,dt) AS (VALUES {placeholders}) "+query,args)
                fresh = {}
                if iv:
                    for key,group in groupby(rows,key=lambda row:(row[0],row[1])):
                        fresh[key] = calculate(list(group))
                else:
                    fresh = {(row[0],row[1]):dict(row) for row in rows}
                values.update(fresh)
                if compute and cache is not None and fresh:
                    current = {(sym,dt):identity[0]+":"+str(rev) for sym,dt,rev in raw.execute(
                        f"""WITH wanted(symbol,dt) AS (VALUES {placeholders})
                        SELECT w.symbol,w.dt,COALESCE(r.revision,0) FROM wanted w
                        LEFT JOIN analytics_oi_date_revision r ON r.symbol=w.symbol AND r.date=w.dt""",args)}
                    try:
                        cache.executemany("INSERT OR REPLACE INTO summaries VALUES(?,?,?,?,?,?)",
                            [(kind,sym,dt,VERSION,revisions[sym,dt],json.dumps(value,allow_nan=False))
                             for (sym,dt),value in fresh.items() if current.get((sym,dt))==revisions.get((sym,dt))])
                        cache.commit()
                    except sqlite3.Error:
                        cache.rollback()

        return values
    except (sqlite3.Error,ValueError,TypeError):
        return None
    finally:
        if cache is not None:
            cache.close()


def daily_oi_rows(raw, symbols, cutoff, compute=True):
    values = _daily_batch(raw,symbols,cutoff,"oi_date",compute=compute)
    if values is None:
        return None
    return [values[key] for key in sorted(values,reverse=True) if values[key] is not None]


def daily_iv_observations(raw, symbols, cutoff, calculate, compute=True):
    values = _daily_batch(raw,symbols,cutoff,"iv_date",calculate,compute)
    if values is None:
        return None
    out = {}
    for (sym,dt),value in sorted(values.items()):
        if value is not None:
            out.setdefault(sym,[]).append((dt,value))
    return out


def prune_derived_history(today=None):
    """Explicit maintenance only; remove expired derived daily observations."""
    from datetime import date, timedelta
    today = today or date.today()
    cutoff = (today-timedelta(days=450)).isoformat()
    if not CACHE_PATH.exists():
        return 0
    con = connect()
    try:
        cur = con.execute("DELETE FROM summaries WHERE kind IN ('oi_date','iv_date') AND cutoff<?", (cutoff,))
        con.commit()
        return cur.rowcount
    finally:
        con.close()

