"""Manual daily fetch: committed prices invalidate scanner caches, without I/O."""
import ast
from functools import lru_cache
import importlib
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
import time
import types
import typing
import unittest
from unittest.mock import Mock, patch

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
PKG = '_daily_refresh_tests'
pkg = types.ModuleType(PKG); pkg.__path__ = [str(ROOT/'oiapp')]; sys.modules[PKG] = pkg
refresh = importlib.import_module(PKG+'.services.daily_price_refresh')


class DailyRefreshTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name)/'prices.db')
        with sqlite3.connect(self.db) as con:
            con.execute('CREATE TABLE price_cache (symbol TEXT,date TEXT,open REAL,high REAL,low REAL,close REAL,volume INTEGER,PRIMARY KEY(symbol,date))')
        # Load the production cache reader, real LRU and invalidator together;
        # avoid starting the application's Flask/scheduler infrastructure.
        self.sb = types.ModuleType(PKG+'.scanners.scanner_builder')
        self.sb.__dict__.update(pd=pd, time=time, Optional=typing.Optional, lru_cache=lru_cache,
            _bulk_daily_history_lock=threading.Lock(), _bulk_daily_history_cache={},
            _market_bars_daily_history=lambda s: None, _price_cache_daily_history=self.read,
            _apply_split_adjustment=lambda f,s:f,
            _resampled_history_cached=lru_cache()(lambda s,t: self.sb._local_daily_history_cached(s)),
            _fetch_history_cached=lru_cache()(lambda s,t: None))
        source = ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text())
        names = {'_local_daily_history_cached', '_local_daily_history_cached_bucketed', '_clear_daily_history_caches'}
        code = ast.Module(body=[n for n in source.body if isinstance(n,ast.FunctionDef) and n.name in names],type_ignores=[])
        exec(compile(code,'scanner_builder.py','exec'),self.sb.__dict__)
        scanners = types.ModuleType(PKG+'.scanners'); scanners.scanner_builder = self.sb
        self.modules = patch.dict(sys.modules,{PKG+'.scanners':scanners, self.sb.__name__:self.sb})
        self.modules.start(); self.addCleanup(self.modules.stop)
        self.provider = types.ModuleType('yfinance'); self.provider.download = Mock(side_effect=self.download)
        self.provider_patch = patch.dict(sys.modules,{'yfinance':self.provider})
        self.provider_patch.start(); self.addCleanup(self.provider_patch.stop)

    def read(self,symbol):
        with sqlite3.connect(self.db) as con:
            frame = pd.read_sql_query('SELECT date,close FROM price_cache WHERE symbol=? ORDER BY date',con,params=[symbol])
        if frame.empty: return None
        return frame.set_index(pd.to_datetime(frame.pop('date')))

    def download(self,symbols,**kwargs):
        frames = {s:pd.DataFrame(dict(Open=[100.],High=[102.],Low=[99.],Close=[101.],Volume=[1000]),index=pd.to_datetime(['2026-12-24'])) for s in symbols}
        return pd.concat(frames,axis=1)

    def run_fetch(self,symbols):
        with patch.object(refresh,'expected_session',return_value='2026-12-24'):
            return refresh.refresh_prices(symbols,self.db)

    def test_new_watchlist_24_symbols_completes_and_preserves_old_history(self):
        symbols = [f'NEW{i:02}' for i in range(24)]
        with sqlite3.connect(self.db) as con:
            con.execute('INSERT INTO price_cache VALUES (?,?,?,?,?,?,?)',(symbols[0],'2026-12-01',90,92,89,91,500))
        result = self.run_fetch(symbols)
        self.assertEqual(result['current'],24); self.assertEqual(result['processed'],24)
        self.assertEqual(result['rows'],24); self.assertEqual(result['stale_symbols'],[])
        with sqlite3.connect(self.db) as con:
            self.assertEqual(con.execute('SELECT COUNT(*) FROM price_cache').fetchone()[0],25)

    def test_cached_missing_symbol_and_derived_results_refresh_immediately(self):
        sb = self.sb
        self.assertIsNone(sb._local_daily_history_cached('NEW'))
        self.assertIsNone(sb._resampled_history_cached('NEW','1w'))
        sb._fetch_history_cached('NEW','1d'); sb._bulk_daily_history_cache['NEW'] = None
        self.assertFalse(hasattr(sb._local_daily_history_cached,'cache_clear'))
        self.run_fetch(['NEW'])
        self.assertEqual(sb._bulk_daily_history_cache,{})
        self.assertEqual(sb._fetch_history_cached.cache_info().currsize,0)
        self.assertEqual(sb._local_daily_history_cached('NEW').iloc[-1]['close'],101)
        self.assertEqual(sb._resampled_history_cached('NEW','1w').iloc[-1]['close'],101)

    def test_existing_cached_price_is_replaced_without_waiting_for_hour_bucket(self):
        with sqlite3.connect(self.db) as con:
            con.execute('INSERT INTO price_cache VALUES (?,?,?,?,?,?,?)',('OLD','2026-12-24',90,92,89,91,500))
        self.assertEqual(self.sb._local_daily_history_cached('OLD').iloc[-1]['close'],91)
        result = self.run_fetch(['OLD'])
        self.assertEqual(result['current'],1)
        self.assertEqual(self.sb._local_daily_history_cached('OLD').iloc[-1]['close'],101)

    def test_unavailable_symbol_stays_stale_instead_of_becoming_success(self):
        self.provider.download.side_effect = lambda symbols,**kw: self.download([s for s in symbols if s!='BAD']) if any(s!='BAD' for s in symbols) else pd.DataFrame()
        result = self.run_fetch(['GOOD','BAD'])
        self.assertEqual(result['current'],1); self.assertEqual(result['stale_symbols'],['BAD'])
        self.assertIn('BAD',result['sample_errors'])


if __name__ == '__main__': unittest.main()
