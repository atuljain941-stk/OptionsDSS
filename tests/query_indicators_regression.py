"""Real indicator math with demand/call-count and source-switch regressions."""
import ast
from contextlib import ExitStack
from datetime import datetime
import importlib
from pathlib import Path
import sys
import types
import typing
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
PKG='_query_indicator_tests'
pkg=types.ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg
delta=types.ModuleType(PKG+'.services.delta_flow');delta.ET=ZoneInfo('America/New_York');sys.modules[delta.__name__]=delta
yf=types.ModuleType(PKG+'.services.yf_session');yf.yf=Mock();sys.modules[yf.__name__]=yf
lazy=importlib.import_module(PKG+'.services.query_indicators')
policy=importlib.import_module(PKG+'.services.alert_source_policy')
prices=importlib.import_module(PKG+'.services.scan_prices')
feed=importlib.import_module(PKG+'.services.tastytrade_feed')
fallback=importlib.import_module(PKG+'.services.price_fallback')


def engine():
    tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text())
    names={'_ema','_rsi','_macd','_relative_strength','_prepare_snapshot','_prepare_snapshot_cached',
           '_series_latest','_symbol_ctx','_scan_symbol','_history'}
    nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
    ns=dict(vars(typing),__package__=PKG+'.scanners',pd=pd,np=np,Node=object)
    exec(compile(ast.Module(body=nodes,type_ignores=[]),'scanner_builder.py','exec'),ns)
    return ns


def bars(count=620):
    values=100+np.arange(count)*.02+np.sin(np.arange(count)/5)
    return pd.DataFrame(dict(Open=values-.1,High=values+1,Low=values-1,Close=values,Volume=500.),
                        index=pd.date_range('2024-01-01',periods=count,freq='D'))


class Demand(unittest.TestCase):
    def setUp(self):
        self.ns=engine();self.frame=bars()

    def snapshot(self):
        ns=self.ns
        self.ema=Mock(wraps=ns['_ema']);self.rsi=Mock(wraps=ns['_rsi']);self.macd=Mock(wraps=ns['_macd'])
        return lazy.snapshot(self.frame,self.frame,'1h',ema=self.ema,rsi=self.rsi,macd=self.macd,
                             relative_strength=ns['_relative_strength'])['series']

    def test_ema_cross_only_computes_two_requested_emas_once(self):
        series=self.snapshot()
        self.ema.assert_not_called();self.rsi.assert_not_called();self.macd.assert_not_called()
        for name in ('ema13','ema50','ema13','ema50'):series.get(name)
        self.assertEqual([call.args[1] for call in self.ema.call_args_list],[13,50])
        self.rsi.assert_not_called();self.macd.assert_not_called()

    def test_rsidiff_computes_only_rsi14_and_its_ema90_dependency(self):
        series=self.snapshot();actual=series['rsi_diff_90'];series.get('rsi_diff_90')
        self.assertEqual([call.args[1] for call in self.rsi.call_args_list],[14])
        self.assertEqual([call.args[1] for call in self.ema.call_args_list],[90])
        expected=self.ns['_rsi'](self.frame.Close,14)
        pd.testing.assert_series_equal(actual,expected-self.ns['_ema'](expected,90))
        self.macd.assert_not_called()

    def test_short_rsi90_warmup_remains_unavailable(self):
        self.frame=bars(180);series=self.snapshot()
        self.assertTrue(series['rsi_diff_90'].isna().all());self.ema.assert_not_called()

    def test_macd_components_share_one_computation(self):
        series=self.snapshot()
        for key in ('macd_signal','macd','macd_hist'):series.get(key)
        self.assertEqual([call.args[1] for call in self.ema.call_args_list],[12,26,9])
        self.macd.assert_not_called();self.rsi.assert_not_called()

    def test_macd_line_does_not_compute_unused_signal_or_histogram(self):
        series=self.snapshot();series.get('macd')
        self.assertEqual([call.args[1] for call in self.ema.call_args_list],[12,26])
        self.assertNotIn('macd_signal',dict.keys(series));self.assertNotIn('macd_hist',dict.keys(series))

    def test_demand_values_match_full_legacy_snapshot(self):
        full=self.ns['_prepare_snapshot'](self.frame,self.frame,'1h')
        series=self.snapshot()
        for name,value in full['series'].items():pd.testing.assert_series_equal(series[name],value)

    def test_partial_snapshots_bypass_shared_cache_and_writes(self):
        with lazy.scope():
            snap=self.ns['_prepare_snapshot_cached'](self.frame,self.frame,'1h',symbol='SPY')
        self.assertIsInstance(snap['series'],lazy.Series)
        self.assertEqual(set(dict.keys(snap['series'])),set(lazy.RAW))
        self.assertFalse(lazy.active())

    def test_price_query_context_does_not_eagerly_access_indicators_or_options(self):
        ns=self.ns
        ema=Mock(wraps=ns['_ema']);rsi=Mock(wraps=ns['_rsi']);macd=Mock(wraps=ns['_macd'])
        def snapshot(symbol,benchmark,tf,*args,**kwargs):
            return lazy.snapshot(self.frame,self.frame,tf,ema=ema,rsi=rsi,macd=macd,
                                 relative_strength=ns['_relative_strength']),None
        ns.update(_normalize_tf=lambda tf:tf,_scan_timeframe_snapshot=snapshot,_price_only_filter=lambda node:True,
                  _options_history=Mock(),_enrich_scan_metadata=Mock(),_enrich_scan_flow=Mock())
        ctx,error=ns['_scan_symbol']('SPY',object(),'SPY',['1h'])
        self.assertIsNone(error);ema.assert_not_called();rsi.assert_not_called();macd.assert_not_called()
        series=ctx['timeframes']['1h']['series'];series.get('ema13');series.get('ema50')
        self.assertEqual(ema.call_count,2);rsi.assert_not_called();macd.assert_not_called()
        ns['_options_history'].assert_not_called();ns['_enrich_scan_metadata'].assert_not_called();ns['_enrich_scan_flow'].assert_not_called()

    def test_scalar_context_materializes_only_requested_scalar(self):
        series=self.snapshot();ctx=lazy.Context(dict(price=100),series,self.ns['_series_latest'])
        self.assertEqual(ctx.get('price'),100);self.ema.assert_not_called()
        self.assertAlmostEqual(ctx.get('ema13'),self.ns['_ema'](self.frame.Close,13).iloc[-1])
        self.assertEqual(self.ema.call_count,1);ctx.get('ema13_prev');self.assertEqual(self.ema.call_count,1)
        self.assertEqual(ctx.get('unknown','default'),'default');self.rsi.assert_not_called()


class SourceSwitch(unittest.TestCase):
    def test_query_only_alert_does_not_run_unrequested_conviction_scan(self):
        tree=ast.parse((ROOT/'oiapp/scanners/signal_notifier.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_query_signal_opp')
        score=Mock(return_value=dict(score=80,grade='A',signals=['Selected score']))
        ns=dict(_score_via_conviction=score)
        exec(compile(ast.Module(body=[node],type_ignores=[]),'signal_notifier.py','exec'),ns)
        row=dict(pros=['EMA cross'],price=100)
        opp=ns['_query_signal_opp']('SPY',row,0)
        self.assertEqual(opp['pros'],['EMA cross']);self.assertNotIn('score',opp);score.assert_not_called()
        self.assertEqual(ns['_query_signal_opp']('SPY',row,70)['score'],80)
        self.assertIsNone(ns['_query_signal_opp']('SPY',row,90))

    def test_off_has_no_refresh_overlay_or_provider_fetch(self):
        @policy.scoped
        @prices.scoped
        def run(source):
            self.assertFalse(prices.active())
            self.assertEqual(prices.prepare(['SPY','QQQ']),['SPY','QQQ'])
            self.assertIsNone(prices.quote('SPY'))
            return dict(ok=True)
        with patch.object(prices,'_download') as download:run(dict(refresh_before_run=False,run_session='always'))
        download.assert_not_called()

    def test_per_source_on_off_state_is_isolated_and_restored(self):
        @policy.scoped
        @prices.scoped
        def run(source):return dict(ok=True,active=prices.active())
        self.assertTrue(run(dict(refresh_before_run=True,run_session='always'))['active'])
        self.assertFalse(run(dict(refresh_before_run=False,run_session='always'))['active'])
        self.assertTrue(run(dict(refresh_before_run=True,run_session='always'))['active'])
        self.assertEqual(policy.current(),{})

    def test_off_blocks_direct_tastytrade_and_yahoo_price_calls(self):
        @policy.scoped
        def run(source):
            obj=feed.TastytradeFeed()
            with patch.object(obj,'_ensure_session') as session:
                self.assertEqual(obj.get_snapshot('SPY')['status'],'disabled')
                with self.assertRaisesRegex(ValueError,'disabled'):obj.get_candles('SPY','1h',None)
            session.assert_not_called()
            with patch.object(fallback,'_native_ticker') as ticker:
                with self.assertRaisesRegex(ValueError,'disabled'):fallback.history('SPY')
            ticker.assert_not_called()
            return dict(ok=True)
        run(dict(refresh_before_run=False,run_session='always'))

    def test_off_reads_local_history_and_never_enqueues_backfills(self):
        ns=engine();local=bars()
        ns.update(_normalize_tf=lambda tf:tf,_history_from_local_intraday=Mock(return_value=local),
                  _history_from_local_daily=Mock(return_value=None),_is_history_fresh_enough=lambda df,tf:True,
                  _fetch_history_cached=Mock(side_effect=AssertionError('No provider calls allowed')),
                  _enqueue_intraday_backfill=Mock(),_enqueue_price_backfill=Mock())
        @policy.scoped
        def run(source):
            self.assertEqual(len(ns['_history']('SPY','1h')),len(local))
            self.assertIsNone(ns['_history']('SPY','1d'))
            return dict(ok=True)
        run(dict(refresh_before_run=False,run_session='always'))
        for key in ('_fetch_history_cached','_enqueue_intraday_backfill','_enqueue_price_backfill'):ns[key].assert_not_called()


if __name__=='__main__':unittest.main()
