"""
oiapp/services/technical_snapshot.py
-------------------------------------
Precomputes the common technical primitives (RSI14, RSI3, EMA(RSI14,13),
EMA(RSI14,90)/rsidiff90, EMA9/20/50/60/200, MACD, ADX/DI+/DI-, bar strength
vs EMA60, support/resistance) for every watchlist symbol, daily AND
weekly, and stores them in a dedicated table.

Why this exists: scanner_builder.py, conviction_scorer.py, regime_scanner.py,
and trade_opportunity_scanner.py each independently recompute overlapping
technical indicators from raw price history on every single query/scan --
the same RSI14 for the same symbol on the same day gets computed from
scratch potentially dozens of times across different features in a single
day. Precomputing once and reading from a table is what this module builds;
wiring each of those consumers to read from it instead of recomputing is a
deliberately separate, incremental follow-up (see the module docstring
note at the bottom) rather than a single risky sweep touching every
consumer at once.

Reuses the ALREADY-VALIDATED _rsi/_ema/_macd from scanner_builder.py
(same formulas already cross-checked against Pine Script's documented RMA
convention and a textbook Wilder's RSI reference) rather than a third
independent implementation.
"""
from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

import pandas as pd

from ..scanners.scanner_builder import _rsi as get_rsi, _ema as get_ema, _macd as get_macd
from ..config import DB_PATH as _OIAPP_DB_PATH

DB_PATH = Path(_OIAPP_DB_PATH)

# Table creation/migration is startup work. Guard it so the background writer
# does not execute DDL before every snapshot write.
_schema_init_lock = threading.Lock()
_schema_initialized = False


def _conn():
    con = sqlite3.connect(DB_PATH, timeout=30)
    try:
        # journal_mode is set once at app startup; this connection only needs
        # a bounded wait for a briefly active writer.
        con.execute("PRAGMA busy_timeout=10000")
    except Exception:
        pass
    return con


def _ensure_table_once():
    con = _conn()
    try:
        con.execute("""
            CREATE TABLE IF NOT EXISTS technical_snapshot (
                symbol          TEXT NOT NULL,
                timeframe       TEXT NOT NULL,
                date            TEXT NOT NULL,
                close           REAL,
                rsi3            REAL,
                rsi14           REAL,
                ema_rsi14_13    REAL,
                ema_rsi14_90    REAL,
                rsidiff90       REAL,
                rsidiff90_trusted INTEGER,
                ema9            REAL,
                ema13           REAL,
                ema20           REAL,
                ema50           REAL,
                ema60           REAL,
                ema200          REAL,
                bar_strength_vs_ema60 REAL,
                macd            REAL,
                macd_signal     REAL,
                macd_hist       REAL,
                adx             REAL,
                di_plus         REAL,
                di_minus        REAL,
                sr_support      REAL,
                sr_resistance   REAL,
                candle_ctx_score REAL,
                candle_ctx_confluence INTEGER,
                candle_ctx_confluence_total INTEGER,
                computed_at     TEXT NOT NULL,
                PRIMARY KEY (symbol, timeframe, date)
            )
        """)
        try:
            con.execute("ALTER TABLE technical_snapshot ADD COLUMN candle_ctx_score REAL")
            con.execute("ALTER TABLE technical_snapshot ADD COLUMN candle_ctx_confluence INTEGER")
            con.execute("ALTER TABLE technical_snapshot ADD COLUMN candle_ctx_confluence_total INTEGER")
        except Exception:
            pass  # already exist on tables created before this addition
        try:
            con.execute("ALTER TABLE technical_snapshot ADD COLUMN rs_vs_spy REAL")
            con.execute("ALTER TABLE technical_snapshot ADD COLUMN sector_rs REAL")
            con.execute("ALTER TABLE technical_snapshot ADD COLUMN sector_strength REAL")
        except Exception:
            pass  # already exist on tables created before this addition
        try:
            con.execute("ALTER TABLE technical_snapshot ADD COLUMN ema13 REAL")
        except Exception:
            pass  # already exists on tables created before this addition
        # SPY, SPX, and the 11 SPDR sector ETFs need to be genuinely
        # scanned/watched, not just fetched as a side-effect of being a
        # benchmark -- both so RS/SectorRS/SectorStrength reads for
        # OTHER symbols can be backed by a warm cache instead of a live
        # fetch every time, and so these benchmarks get their OWN
        # indicators (RSI, EMA, etc) refreshed on the same cadence as
        # everything else, useful directly (e.g. "is SPY itself
        # overbought right now").
        try:
            benchmark_symbols = ["SPY", "SPX", "XLK", "XLV", "XLF", "XLE", "XLY", "XLP", "XLI", "XLB", "XLU", "XLRE", "XLC"]
            con.executemany("INSERT OR IGNORE INTO symbols (symbol) VALUES (?)", [(s,) for s in benchmark_symbols])
        except Exception:
            pass  # symbols table may not exist yet in some deployments -- non-fatal, watcher just won't include these until it does
        con.execute("CREATE INDEX IF NOT EXISTS idx_techsnap_symbol_tf ON technical_snapshot(symbol, timeframe)")
        con.commit()
    finally:
        con.close()


def _ensure_table():
    """Create/migrate the snapshot table once per process, not per write."""
    global _schema_initialized
    if _schema_initialized:
        return
    with _schema_init_lock:
        if _schema_initialized:
            return
        _ensure_table_once()
        _schema_initialized = True


def _dmi_adx(high: pd.Series, low: pd.Series, close: pd.Series, period: int = 14):
    """Wilder's DMI/ADX -- same RMA smoothing convention (alpha=1/period,
    matching Pine's ta.rma()) already validated elsewhere in this project
    for RSI. Returns (adx, di_plus, di_minus) as pandas Series."""
    up_move = high.diff()
    down_move = -low.diff()
    plus_dm = ((up_move > down_move) & (up_move > 0)) * up_move.clip(lower=0)
    minus_dm = ((down_move > up_move) & (down_move > 0)) * down_move.clip(lower=0)

    tr1 = (high - low)
    tr2 = (high - close.shift()).abs()
    tr3 = (low - close.shift()).abs()
    tr = pd.concat([tr1, tr2, tr3], axis=1).max(axis=1)

    atr = tr.ewm(alpha=1/period, adjust=False).mean()
    plus_di = 100 * plus_dm.ewm(alpha=1/period, adjust=False).mean() / atr.replace(0, 1e-9)
    minus_di = 100 * minus_dm.ewm(alpha=1/period, adjust=False).mean() / atr.replace(0, 1e-9)
    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, 1e-9)
    adx = dx.ewm(alpha=1/period, adjust=False).mean()
    return adx, plus_di, minus_di


def compute_technical_snapshot(df: pd.DataFrame) -> Optional[Dict[str, Any]]:
    """Pure computation: given an OHLCV DataFrame (Open/High/Low/Close or
    open/high/low/close, newest last), returns the full primitive set for
    the LATEST bar. Returns None if there isn't enough data to compute
    anything meaningful."""
    if df is None or df.empty or len(df) < 25:
        return None

    cols = {c.lower(): c for c in df.columns}
    close = df[cols.get("close", "Close")].astype(float)
    high = df[cols.get("high", "High")].astype(float) if "high" in cols or "High" in df.columns else close
    low = df[cols.get("low", "Low")].astype(float) if "low" in cols or "Low" in df.columns else close

    rsi3 = get_rsi(close, 3)
    rsi14 = get_rsi(close, 14)
    ema_rsi13 = get_ema(rsi14, 13)

    valid_rsi_bars = int(rsi14.notna().sum())
    rsidiff90_trusted = valid_rsi_bars >= 540  # same threshold measured/validated in scanner_builder.py
    if rsidiff90_trusted:
        ema_rsi90 = get_ema(rsi14, 90)
        rsidiff90 = float((rsi14 - ema_rsi90).iloc[-1])
        ema_rsi90_val = float(ema_rsi90.iloc[-1])
    else:
        rsidiff90 = None
        ema_rsi90_val = None

    ema9 = get_ema(close, 9)
    ema13 = get_ema(close, 13)
    ema20 = get_ema(close, 20)
    ema50 = get_ema(close, 50)
    ema60 = get_ema(close, 60)
    ema200 = get_ema(close, 200) if len(close) >= 200 else None

    bar_strength_vs_ema60 = None
    if ema60 is not None and not ema60.empty and ema60.iloc[-1]:
        bar_strength_vs_ema60 = round(float((close.iloc[-1] - ema60.iloc[-1]) / ema60.iloc[-1] * 100), 4)

    macd_line, macd_signal, macd_hist = get_macd(close)

    adx_val = di_p = di_m = None
    if len(df) >= 20:
        try:
            adx_s, dip_s, dim_s = _dmi_adx(high, low, close, 14)
            adx_val = round(float(adx_s.iloc[-1]), 2)
            di_p = round(float(dip_s.iloc[-1]), 2)
            di_m = round(float(dim_s.iloc[-1]), 2)
        except Exception:
            pass

    sr_support = sr_resistance = None
    try:
        from ..charts.chart_primitives import tv_sr_channels
        sr_df = df.rename(columns={cols.get("open","Open"): "Open", cols.get("high","High"): "High",
                                    cols.get("low","Low"): "Low", cols.get("close","Close"): "Close"})
        channels = tv_sr_channels(sr_df)
        spot = float(close.iloc[-1])
        below = [c for c in channels if c.get("low", 0) <= spot]
        above = [c for c in channels if c.get("high", 0) >= spot]
        if below:
            sr_support = round(max(c["high"] for c in below), 4)
        if above:
            sr_resistance = round(min(c["low"] for c in above), 4)
    except Exception:
        pass

    return {
        "close": round(float(close.iloc[-1]), 4),
        "rsi3": round(float(rsi3.iloc[-1]), 4) if pd.notna(rsi3.iloc[-1]) else None,
        "rsi14": round(float(rsi14.iloc[-1]), 4) if pd.notna(rsi14.iloc[-1]) else None,
        "ema_rsi14_13": round(float(ema_rsi13.iloc[-1]), 4) if pd.notna(ema_rsi13.iloc[-1]) else None,
        "ema_rsi14_90": round(ema_rsi90_val, 4) if ema_rsi90_val is not None else None,
        "rsidiff90": round(rsidiff90, 4) if rsidiff90 is not None else None,
        "rsidiff90_trusted": rsidiff90_trusted,
        "ema9": round(float(ema9.iloc[-1]), 4),
        "ema13": round(float(ema13.iloc[-1]), 4),
        "ema20": round(float(ema20.iloc[-1]), 4),
        "ema50": round(float(ema50.iloc[-1]), 4),
        "ema60": round(float(ema60.iloc[-1]), 4),
        "ema200": round(float(ema200.iloc[-1]), 4) if ema200 is not None else None,
        "bar_strength_vs_ema60": bar_strength_vs_ema60,
        "macd": round(float(macd_line.iloc[-1]), 4),
        "macd_signal": round(float(macd_signal.iloc[-1]), 4),
        "macd_hist": round(float(macd_hist.iloc[-1]), 4),
        "adx": adx_val, "di_plus": di_p, "di_minus": di_m,
        "sr_support": sr_support, "sr_resistance": sr_resistance,
    }


import threading as _threading_mod
import queue as _queue_mod

# Snapshot writes are cache work. Bound the backlog so a stalled writer does
# not retain an unlimited amount of timed-out scanner work in memory.
_write_queue: "_queue_mod.Queue" = _queue_mod.Queue(maxsize=512)
_write_worker_started = False
_write_worker_lock = _threading_mod.Lock()


def _ensure_write_worker():
    """Starts the single background thread that actually performs
    technical_snapshot writes, draining _write_queue sequentially. Because
    SQLite only allows one writer at a time (even in WAL mode), having
    write-through call sites (regime_scanner.py, scanner_builder.py) write
    directly from inside a ThreadPoolExecutor(max_workers=8) scan loop
    means up to 8 threads can contend for that single write lock
    simultaneously -- with a 5s busy_timeout per attempt, this can add up
    to real, multi-minute delays across a large watchlist scan. Routing
    all writes through one queue + one writer thread eliminates that
    contention entirely: scanning threads enqueue (a fast, in-memory,
    non-blocking operation) and move on immediately."""
    global _write_worker_started
    with _write_worker_lock:
        if _write_worker_started:
            return
        _write_worker_started = True

    def _worker():
        while True:
            item = _write_queue.get()
            try:
                symbol, timeframe, date_str, snap = item
                store_technical_snapshot(symbol, timeframe, date_str, snap)
            except Exception as e:  # noqa: BLE001
                print(f"[technical_snapshot] background write failed: {type(e).__name__}: {e}")
            finally:
                _write_queue.task_done()

    t = _threading_mod.Thread(target=_worker, name="technical-snapshot-writer", daemon=True)
    t.start()


def queue_technical_snapshot_write(symbol: str, timeframe: str, date_str: str, snap: Dict[str, Any]) -> None:
    """What write-through call sites (regime_scanner.py, scanner_builder.py)
    should use instead of calling store_technical_snapshot() directly --
    enqueues the write and returns immediately without touching the
    database on the calling (scanning) thread at all. See
    _ensure_write_worker for why this matters under concurrent scans."""
    _ensure_write_worker()
    try:
        _write_queue.put_nowait((symbol, timeframe, date_str, snap))
    except _queue_mod.Full:
        # A later scan can refresh the cache; never block or fail a scanner.
        pass


def store_technical_snapshot(symbol: str, timeframe: str, date_str: str, snap: Dict[str, Any]) -> None:
    """Merges with any existing row for this (symbol, timeframe, date) key
    rather than blindly overwriting -- different callers populate
    different subsets of fields (regime_scanner.py computes ADX/DI+/DI-
    but not RSI3/S-R; this module's own compute_technical_snapshot()
    computes RSI3/S-R but not ADX/DI). A blind INSERT OR REPLACE would
    make whichever call happened most recently silently wipe out fields
    the other had already filled in. Merge rule: a new non-None value
    overwrites (fresher data wins for anything both sides compute); a new
    None value does NOT clobber an existing non-None value."""
    _ensure_table()
    con = _conn()
    con.row_factory = sqlite3.Row
    try:
        existing = con.execute(
            "SELECT * FROM technical_snapshot WHERE symbol=? AND timeframe=? AND date=?",
            (symbol, timeframe, date_str),
        ).fetchone()
        merged = dict(snap)
        if existing:
            existing_d = dict(existing)
            for key, new_val in snap.items():
                if new_val is None and existing_d.get(key) is not None:
                    merged[key] = existing_d[key]

        cols = ["symbol", "timeframe", "date"] + list(merged.keys()) + ["computed_at"]
        placeholders = ",".join("?" * len(cols))
        values = [symbol, timeframe, date_str] + list(merged.values()) + [datetime.now().isoformat(timespec="seconds")]
        con.execute(f"INSERT OR REPLACE INTO technical_snapshot ({','.join(cols)}) VALUES ({placeholders})", values)
        con.commit()
    finally:
        con.close()


def get_technical_snapshot(symbol: str, timeframe: str = "1d") -> Optional[Dict[str, Any]]:
    """Read the most recent stored snapshot for a symbol+timeframe --
    what consumers (scanners, scoring, regime) would read from instead of
    recomputing live, once wired up (see module docstring)."""
    _ensure_table()
    con = _conn()
    con.row_factory = sqlite3.Row
    try:
        row = con.execute(
            "SELECT * FROM technical_snapshot WHERE symbol=? AND timeframe=? ORDER BY date DESC LIMIT 1",
            (symbol.upper(), timeframe),
        ).fetchone()
        return dict(row) if row else None
    finally:
        con.close()


def is_snapshot_complete_today(symbol: str, timeframe: str = "1d") -> bool:
    """Cheap check (one indexed SELECT, no merge logic) for whether a
    write-through can be skipped entirely -- write-through callers
    (regime_scanner.py, scanner_builder.py's query engine) should call
    this FIRST and skip their own store_technical_snapshot() call if it
    returns True, rather than unconditionally doing a SELECT+INSERT merge
    on every single symbol on every single scan. This is what actually
    keeps repeated scanner passes over the same watchlist cheap -- most
    calls after the first pass of the day should hit this fast path and
    do zero extra database writes."""
    symbol = symbol.upper().strip()
    today = datetime.now().strftime("%Y-%m-%d")
    _ensure_table()
    con = _conn()
    try:
        row = con.execute(
            "SELECT rsi3, computed_at FROM technical_snapshot WHERE symbol=? AND timeframe=? ORDER BY date DESC LIMIT 1",
            (symbol, timeframe),
        ).fetchone()
    finally:
        con.close()
    if not row:
        return False
    rsi3, computed_at = row
    return rsi3 is not None and computed_at is not None and str(computed_at)[:10] == today


def get_or_compute_technical_snapshot(symbol: str, timeframe: str = "1d") -> Optional[Dict[str, Any]]:
    """The actual read-through cache consumers should call: if today's
    record already exists for this symbol+timeframe, return it as-is --
    do NOT recompute (this is the whole point: once built for the day,
    every subsequent scan/score/query for that symbol+timeframe reuses
    it rather than redoing the same work). If no record exists for today,
    compute it now (synchronously -- this is a local computation over
    already-cached price data, not a network fetch, so blocking briefly
    here is fine and different from the price-backfill blocking issue
    fixed earlier), store it, and return the freshly-built result.

    Symbol is normalized/upper-cased consistently with the rest of this
    module. Returns None only if computation was attempted and genuinely
    failed (e.g. no price history available at all for this symbol)."""
    symbol = symbol.upper().strip()
    today = datetime.now().strftime("%Y-%m-%d")

    _ensure_table()
    con = _conn()
    try:
        row = con.execute(
            "SELECT date, rsi3, computed_at FROM technical_snapshot WHERE symbol=? AND timeframe=? ORDER BY date DESC LIMIT 1",
            (symbol, timeframe),
        ).fetchone()
    finally:
        con.close()

    # Use computed_at's date (when this record was last built/refreshed),
    # not the `date` column (which trading day the data represents) --
    # market data legitimately has no bar dated "today" on weekends or
    # holidays, so comparing against calendar-today on the `date` column
    # would cause needless recomputation attempts every single check over
    # a weekend even though nothing has changed since Friday's close.
    computed_today = row is not None and row[2] is not None and str(row[2])[:10] == today

    # rsi3 is only ever populated by this module's own full computation
    # (compute_technical_snapshot) -- regime_scanner.py's write-through
    # deliberately leaves it None, since it doesn't compute RSI3 itself.
    # Using it here as the "is this a complete record" signal: a record
    # from regime_scanner's write-through alone (rsi14/macd/adx/emas
    # present, but rsi3/sr/ema_rsi14_13 still None) should NOT permanently
    # block the fuller computation from running later the same day.
    is_complete = row is not None and row[1] is not None

    if computed_today and is_complete:
        # Already fully built for today -- skip recomputation, just return it.
        return get_technical_snapshot(symbol, timeframe)

    # No record for today (either never computed, or stale from a prior
    # day) -- build it now and store it before returning.
    try:
        ok = compute_and_store_for_symbol(symbol, timeframe)
    except Exception as e:  # noqa: BLE001
        print(f"[technical_snapshot] get_or_compute failed for {symbol} ({timeframe}): {type(e).__name__}: {e}")
        ok = False

    if not ok:
        # Computation failed (e.g. no price history yet) -- fall back to
        # whatever's on record, even if stale, rather than nothing at all.
        return get_technical_snapshot(symbol, timeframe)

    return get_technical_snapshot(symbol, timeframe)


def compute_and_store_for_symbol(symbol: str, timeframe: str = "1d", failure_details=None) -> bool:
    """Compute from completed local bars only; no ingestion side effects."""
    from .market_data_access import history as _history
    df = _history(symbol, timeframe)
    if df is None or df.empty:
        if failure_details is not None:failure_details.append('No local completed price history for '+timeframe)
        return False
    snap = compute_technical_snapshot(df)
    if snap is None:
        if failure_details is not None:failure_details.append('Insufficient or unusable price history for indicator warm-up on '+timeframe)
        return False

    if timeframe == "1d":
        # Candle-context scoring is a separate scanner operation.
        # RS vs SPY / SectorRS / SectorStrength -- same formulas
        # RelativeStrength()/SectorRS()/SectorStrength() use at query
        # time, computed once here per symbol per cycle instead of on
        # every single scan/query evaluation. Skipped for the
        # benchmark symbols themselves (SPY/SPX/sector ETFs) -- RS of
        # a thing against itself is meaningless, and SPX has no
        # sector.
        if symbol not in ("SPY", "SPX"):
            try:
                from ..scanners.scanner_builder import _period_return_pct
                from ..services.sector_service import get_symbol_sector, SECTOR_ETFS as _SECTOR_ETFS_MAP
                rs_period = 20

                def _close_col(frame):
                    cols = {c.lower(): c for c in frame.columns}
                    return frame[cols.get("close", "Close")].astype(float)

                stock_ret = _period_return_pct(_close_col(df), rs_period, shift=0)

                spy_df = _history("SPY", "1d")
                spy_ret = _period_return_pct(_close_col(spy_df), rs_period, shift=0) if (spy_df is not None and not spy_df.empty) else None
                if stock_ret is not None and spy_ret is not None:
                    snap["rs_vs_spy"] = round(stock_ret - spy_ret, 2)

                sector = get_symbol_sector(symbol)
                sector_etf = _SECTOR_ETFS_MAP.get(sector) if sector else None
                if sector_etf:
                    sector_df = _history(sector_etf, "1d")
                    if sector_df is not None and not sector_df.empty:
                        sector_ret = _period_return_pct(_close_col(sector_df), rs_period, shift=0)
                        if stock_ret is not None and sector_ret is not None:
                            snap["sector_rs"] = round(stock_ret - sector_ret, 2)
                        if spy_ret is not None and sector_ret is not None:
                            snap["sector_strength"] = round(sector_ret - spy_ret, 2)
            except Exception as e:  # noqa: BLE001
                print(f"[technical_snapshot] RS computation failed for {symbol}: {type(e).__name__}: {e}")

    date_str = pd.Timestamp(df.index[-1]).strftime("%Y-%m-%d")
    store_technical_snapshot(symbol, timeframe, date_str, snap)
    return True


def run_technical_snapshot_batch(symbols: List[str], timeframes: Optional[List[str]] = None,
                                  delay_seconds: float = 0.3) -> Dict[str, int]:
    """Computes and stores snapshots for every symbol x timeframe given.
    Meant to be called from either the background watcher (small batches,
    rate-limited) or the manual bulk-trigger endpoint (a full watchlist at
    once) -- same underlying function, different callers/batch sizes,
    matching the price-backfill pattern already established."""
    timeframes = timeframes or ["1d", "1w", "1h", "2h", "4h"]
    result = {"processed": 0, "succeeded": 0, "failed": 0,"sample_errors":[]}
    for symbol in symbols:
        for tf in timeframes:
            result["processed"] += 1
            reasons=[]
            try:
                ok = compute_and_store_for_symbol(symbol, tf,failure_details=reasons)
            except Exception as e:  # noqa: BLE001
                reasons.append(f'{type(e).__name__}: {e}')
                ok = False
            if not ok and len(result['sample_errors'])<10:
                from .job_failures import redact
                result['sample_errors'].append(dict(symbol=symbol,timeframe=tf,error=redact('; '.join(reasons) or 'Indicator computation returned no snapshot')))
            result["succeeded" if ok else "failed"] += 1
            time.sleep(delay_seconds)
    return result


# ---------------------------------------------------------------------
# Automatic background watcher -- small batches, continuous, matches the
# price-backfill watcher pattern exactly.
# ---------------------------------------------------------------------
_watcher_started = False
_watcher_lock = None


def start_technical_snapshot_watcher(interval_seconds: int = 180, batch_symbols: int = 10):
    """This work now happens as step 5 of the 7:30 AM morning_data_pipeline
    job (see scheduled_jobs.py) -- computing all 5 timeframes (1d, 1w,
    1h, 2h, 4h) for every symbol once, for the current date only, rather
    than continuously cycling small batches through the day. Still
    registered here (job_registry only, no unified_scheduler dispatch)
    for Scheduler Hub visibility and a manual "Run Now" for an ad-hoc
    recompute (a full batch across all 5 timeframes) outside the 7:30
    window.
    """
    global _watcher_started, _watcher_lock
    if _watcher_lock is None:
        _watcher_lock = threading.Lock()
    with _watcher_lock:
        if _watcher_started:
            return False
        _watcher_started = True

    from .job_registry import register_job

    def _run_full_batch_now():
        from ..scanners.scanner_builder import get_all_cached_daily_symbols
        symbols = get_all_cached_daily_symbols()
        return run_technical_snapshot_batch(symbols, timeframes=["1d", "1w", "1h", "2h", "4h"])

    register_job(
        "technical_snapshot_cache", "Technical indicator precompute cache (runs at 7:30 AM)",
        "Precomputes RSI14/RSI3/EMA-RSI-90/rsidiff90/EMA9-20-50-60-200/MACD/ADX/DI+-/S-R "
        "for every watchlist symbol, across daily/weekly/1h/2h/4h (5 rows per symbol per "
        "day), so scanners and scoring read a cached value instead of recomputing from raw "
        "price history every time. Runs automatically as part of the 7:30 AM morning data "
        "pipeline; Run Now here triggers a full ad-hoc recompute across all 5 timeframes.",
        kind="interval", default_schedule={"interval_min": max(1, int(interval_seconds / 60))},
        group="Manual / One-Time",
        run_now_fn=_run_full_batch_now,
    )
    return True


def _next_batch_symbols(n: int) -> List[str]:
    """Cycles through the union of all watchlist symbols, oldest-computed
    first, so every symbol eventually gets refreshed rather than the
    watcher only ever touching the first N alphabetically."""
    try:
        from ..scanners.trade_opportunity_scanner import _watchlist_symbols as _tos_symbols
        all_symbols = _tos_symbols(None)
    except Exception:
        all_symbols = []
    if not all_symbols:
        return []
    _ensure_table()
    con = _conn()
    try:
        rows = con.execute(
            "SELECT symbol, MAX(computed_at) as last FROM technical_snapshot "
            "WHERE symbol IN ({}) GROUP BY symbol".format(",".join("?" * len(all_symbols))),
            all_symbols,
        ).fetchall()
        last_computed = {r[0]: r[1] for r in rows}
    finally:
        con.close()
    # Symbols never computed sort first (None sorts before any timestamp string)
    ranked = sorted(all_symbols, key=lambda s: last_computed.get(s) or "")
    return ranked[:n]


# ---------------------------------------------------------------------
# Manual bulk trigger -- full watchlist at once, on demand.
# ---------------------------------------------------------------------
from flask import Blueprint, jsonify, request  # noqa: E402

technical_snapshot_bp = Blueprint("technical_snapshot", __name__, url_prefix="/technical-snapshot")

_bulk_status: Dict[str, Any] = {"running": False, "processed": 0, "total": 0, "succeeded": 0, "failed": 0}
_bulk_lock = None


@technical_snapshot_bp.route("/api/bulk-compute", methods=["POST"])
def api_bulk_compute():
    global _bulk_lock
    if _bulk_lock is None:
        _bulk_lock = threading.Lock()
    payload = request.get_json(force=True) or {}
    timeframes = payload.get("timeframes") or ["1d", "1w", "1h", "2h", "4h"]
    if not isinstance(timeframes, list) or any(tf not in ("1d","1w","1h","2h","4h") for tf in timeframes):
        return jsonify({"error":"Unsupported technical timeframe"}), 400
    timeframes = list(dict.fromkeys(timeframes))
    symbols = payload.get("symbols")
    force = bool(payload.get("force"))
    if not symbols:
        try:
            from ..scanners.trade_opportunity_scanner import _watchlist_symbols as _tos_symbols
            symbols = _tos_symbols(payload.get("watchlist_id"))
        except Exception:
            symbols = []
    symbols = list(dict.fromkeys(str(s).upper().strip() for s in (symbols or []) if s))
    if not symbols:
        return jsonify({"error": "No symbols found -- pass watchlist_id or symbols"}), 400
    if _bulk_status["running"]:
        return jsonify({"error": "A bulk compute is already running", "status": _bulk_status}), 409

    # Incremental by default: skip symbol+timeframe pairs already
    # computed today -- clicking "Compute Indicators" repeatedly (or
    # this running as part of a routine refresh) shouldn't redo work
    # the background watcher or a prior run already did. force=true
    # bypasses this for a genuine full recompute.
    today = datetime.now().date().isoformat()
    work_items = [(s, tf) for s in symbols for tf in timeframes]
    already_done: set = set()
    if not force:
        try:
            con = _conn()
            placeholders = ",".join("?" * len(symbols))
            rows = con.execute(
                f"SELECT symbol, timeframe FROM technical_snapshot WHERE date=? AND symbol IN ({placeholders})",
                [today] + symbols,
            ).fetchall()
            con.close()
            already_done = {(r[0], r[1]) for r in rows}
        except Exception:
            already_done = set()
    todo = [(s, tf) for (s, tf) in work_items if (s, tf) not in already_done]

    def _run():
        global _bulk_status
        from .job_registry import log_run_start,log_run_finish
        from .job_failures import describe,report_job,redact
        key='wl_indicators_'+str(payload['watchlist_id']) if payload.get('watchlist_id') else 'bulk_compute_indicators'
        run_id=None
        try:
            try:run_id=log_run_start(key)
            except Exception:pass
            with _bulk_lock:
                _bulk_status = {"running": True,"processed":len(already_done & set(work_items)),"total":len(work_items),
                               "succeeded":len(already_done & set(work_items)),"failed":0,"sample_errors":[],
                               "skipped_already_current":len(already_done & set(work_items))}
            for symbol,tf in todo:
                reasons=[]
                try:ok=compute_and_store_for_symbol(symbol,tf,failure_details=reasons)
                except Exception as exc:ok=False;reasons.append(f'{type(exc).__name__}: {exc}')
                with _bulk_lock:
                    _bulk_status['processed']+=1
                    _bulk_status['succeeded' if ok else 'failed']+=1
                    if not ok and len(_bulk_status['sample_errors'])<10:
                        _bulk_status['sample_errors'].append(dict(symbol=symbol,timeframe=tf,error=redact('; '.join(reasons) or 'Indicator computation returned no snapshot')))
                time.sleep(.3)
        except Exception as exc:
            _bulk_status.update(error=redact(f'{type(exc).__name__}: {exc}'),failed=max(1,_bulk_status.get('failed',0)))
        finally:
            _bulk_status['running']=False
            ok=not _bulk_status.get('failed')
            note=f"{_bulk_status.get('succeeded',0)}/{len(work_items)} indicators prepared"+('; '+describe(_bulk_status) if not ok else '')
            if run_id is not None:log_run_finish(run_id,ok,note)
            else:report_job(key,ok,note)

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"ok": True, "started": True, "symbol_count": len(symbols), "timeframes": timeframes,
                     "already_current": len(already_done), "to_compute": len(todo), "force": force})


@technical_snapshot_bp.route("/api/bulk-compute/status")
def api_bulk_compute_status():
    return jsonify(_bulk_status)


@technical_snapshot_bp.route("/api/snapshot/<symbol>")
def api_get_snapshot(symbol):
    tf = request.args.get("timeframe", "1d")
    snap = get_technical_snapshot(symbol, tf)
    if snap is None:
        return jsonify({"symbol": symbol, "timeframe": tf, "error": "no snapshot computed yet"})
    return jsonify(snap)

