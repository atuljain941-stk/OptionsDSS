"""Run from repository root. Audit by default; --apply adds one targeted index."""
import argparse
import sqlite3
import time
from pathlib import Path

def audit(path, apply=False):
    uri = Path(path).resolve().as_uri() + ("?mode=rw" if apply else "?mode=ro")
    con = sqlite3.connect(uri, uri=True, timeout=5)
    try:
        print("journal_mode:", con.execute("PRAGMA journal_mode").fetchone()[0])
        indexes = {}
        for row in con.execute("PRAGMA index_list(options)"):
            name = row[1]
            cols = [r[2] for r in con.execute("PRAGMA index_info(" + "'" + name.replace("'","''") + "'" + ")")]
            indexes[name] = (cols, bool(row[4]))
        print("indexes:", indexes)
        queries = [
            ("daily dates", "SELECT DISTINCT date FROM options WHERE symbol=? AND date>=? AND expiration>=date", ("SPY","2025-01-01")),
            ("daily IV", "SELECT date,strike,iv,oi FROM options WHERE symbol=? AND date>=? AND iv>0 ORDER BY date,strike", ("SPY","2025-01-01")),
            ("expiry", "SELECT DISTINCT date FROM options WHERE symbol=? AND expiration=? ORDER BY date DESC LIMIT 15", ("SPY","2026-12-18")),
        ]
        def plans():
            for label,sql,args in queries:
                print(label, list(con.execute("EXPLAIN QUERY PLAN "+sql,args)))
        plans()
        if apply:
            if not any(cols[:2]==["symbol","date"] and not partial for cols,partial in indexes.values()):
                start = time.perf_counter()
                con.execute("CREATE INDEX IF NOT EXISTS idx_options_analytics_symbol_date ON options(symbol,date)")
                con.commit()
                print("Index creation seconds:", round(time.perf_counter()-start,3))
            con.execute("PRAGMA optimize")
            plans()
    finally:
        con.close()

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    audit(args.db,args.apply)
