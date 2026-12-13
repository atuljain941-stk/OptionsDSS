"""Derived analytics only. Raw data is never modified here."""
import sqlite3
import json
import os
from pathlib import Path
from ..config import DB_PATH

VERSION = 1
CACHE_PATH = Path(DB_PATH).with_name("analytics_cache.db")

def source_version():
    # Include WAL: a committed write need not touch the main file immediately.
    result = []
    for name in (str(DB_PATH), str(DB_PATH)+"-wal"):
        try:
            st = os.stat(name)
            result.append((st.st_size, st.st_mtime_ns))
        except FileNotFoundError:
            result.append(None)
    return json.dumps(result)

def connect():
    con = sqlite3.connect(str(CACHE_PATH), timeout=15)
    con.execute("CREATE TABLE IF NOT EXISTS summaries(kind TEXT, symbol TEXT, cutoff TEXT, version INTEGER, source TEXT, payload TEXT, PRIMARY KEY(kind,symbol,cutoff,version))")
    return con

def read(kind, symbols, cutoff, source):
    if not CACHE_PATH.exists():
        return {}
    con = connect()
    try:
        out = {}
        for sym in symbols:
            row = con.execute("SELECT payload FROM summaries WHERE kind=? AND symbol=? AND cutoff=? AND version=? AND source=?", (kind,sym,cutoff,VERSION,source)).fetchone()
            if row is not None:
                out[sym] = json.loads(row[0])
        return out
    finally:
        con.close()

def write(kind, values, cutoff, source):
    if source_version() != source:
        raise RuntimeError("Source database changed during analytics computation; rerun")
    con = connect()
    try:
        con.executemany("INSERT OR REPLACE INTO summaries VALUES(?,?,?,?,?,?)", [(kind,sym,cutoff,VERSION,source,json.dumps(value,allow_nan=False)) for sym,value in values.items()])
        con.commit()
    finally:
        con.close()
