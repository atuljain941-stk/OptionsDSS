"""Run explicitly from repository root: python -m scripts.optimize_options_history
Stop application first; back up database and check free disk space.
"""
import sqlite3
from oiapp.config import DB_PATH

def main():
    con = sqlite3.connect(DB_PATH, timeout=60)
    try:
        sql = "SELECT symbol,date,SUM(oi) FROM options WHERE symbol=? AND date>=? AND expiration>=date GROUP BY symbol,date"
        args = ("SPY", "2026-01-01")
        print("Database:", DB_PATH)
        print("Before:", con.execute("EXPLAIN QUERY PLAN "+sql,args).fetchall())
        con.execute("CREATE INDEX IF NOT EXISTS idx_options_symbol_date_exp ON options(symbol,date,expiration)")
        con.commit()
        con.execute("ANALYZE idx_options_symbol_date_exp")
        con.commit()
        print("After:", con.execute("EXPLAIN QUERY PLAN "+sql,args).fetchall())
    finally:
        con.close()

if __name__ == "__main__":
    main()
