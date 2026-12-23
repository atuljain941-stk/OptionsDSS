"""Overlay refresh fairness/freshness using real production cache and loader."""
import ast
from concurrent.futures import Future
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
PKG = '_overlay_refresh_tests'
pkg = types.ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg
cache_module=importlib.import_module(PKG+'.services.gex_overlay_cache')


class OverlayRefreshTests(unittest.TestCase):
    def setUp(self):
        self.now=1000
        self.tasks=[]
        def submit(fn,*args):
            future=Future();self.tasks.append((future,fn,args));return future
        self.cache=cache_module.OverlayCache(clock=lambda:self.now,submit=submit)

    def read(self):
        return self.cache.read('today',lambda symbol:dict(symbol=symbol,expiry='2026-12-23'))

    def finish(self,index):
        future,fn,args=self.tasks.pop(index)
        future.set_running_or_notify_cancel();future.set_result(fn(*args))

    def test_stalled_spy_cannot_block_qqq_or_iwm(self):
        self.read()
        self.assertEqual(len(self.tasks),3)
        self.finish(1);self.finish(1)  # QQQ and IWM finish; SPY stays queued.
        result=self.read()
        self.assertEqual([r['symbol'] for r in result['results']],['QQQ','IWM'])
        self.assertEqual(result['pending_symbols'],['SPY'])
        for _ in range(100):self.read()
        self.assertEqual(len(self.tasks),1)  # no duplicate work while pending

    def test_fresh_spy_does_not_relabel_stale_qqq_or_iwm(self):
        self.read()
        while self.tasks:self.finish(0)
        self.now+=301;self.read();self.finish(0)
        result=self.read();rows={r['symbol']:r for r in result['results']}
        self.assertEqual(rows['SPY']['overview_cached_at'],1301)
        self.assertEqual(rows['QQQ']['overview_cached_at'],1000)
        self.assertEqual(rows['IWM']['overview_cached_at'],1000)
        self.assertEqual(result['snapshot_at'],1000)
        self.assertEqual(result['pending_symbols'],['QQQ','IWM'])
        while self.tasks:self.finish(0)
        self.assertFalse(self.read()['pending'])
        self.assertEqual(self.read()['snapshot_at'],1301)

    def test_independent_expiry_cache_does_not_grow_a_worker_queue(self):
        self.read()
        for i in range(100):
            self.cache.read(str(i),lambda symbol:dict(symbol=symbol))
        self.assertEqual(len(self.tasks),3)
        self.assertTrue(all(len(c.entries)<=12 for c in self.cache.symbols.values()))

    def test_lightweight_loader_uses_canonical_model_without_ta_or_overview(self):
        tree=ast.parse((ROOT/'oiapp/scanners/gex_pine_export.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_market_overlay_row')
        spy=types.ModuleType(PKG+'.scanners.spy_strategies')
        spy._canonical_gex_input=Mock(return_value=dict(spot=100,rows=[{'strike':100}],iv_atm=20,signature={'gex_quality':'OK'}))
        spy._compute_gex=Mock(return_value=dict(model_quality='OK',gamma_by_strike=[{'strike':100,'call':10,'put':20}]))
        spy._compute_ta=Mock(side_effect=AssertionError('TA must not be loaded for overlays'))
        market=types.ModuleType(PKG+'.services.market');market.get_spot_snapshot=lambda symbol:{'price':100}
        namespace=dict(__package__=PKG+'.scanners',_number=lambda value,fallback=None:float(value) if value is not None else fallback,
                       equity_days_remaining=lambda expiry:1)
        with patch.dict(sys.modules,{spy.__name__:spy,market.__name__:market}):
            exec(compile(ast.Module(body=[node],type_ignores=[]),'gex_pine_export.py','exec'),namespace)
            result=namespace['_market_overlay_row']('QQQ','2026-12-23')
        self.assertEqual(result['symbol'],'QQQ')
        self.assertEqual(len(result['top_gex_levels']),2)
        spy._compute_gex.assert_called_once()
        spy._compute_ta.assert_not_called()


if __name__=='__main__':unittest.main(verbosity=2)
