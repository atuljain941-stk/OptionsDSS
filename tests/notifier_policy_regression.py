"""Isolated policy/SQLite/candle tests; no provider or Telegram connections."""
import ast
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import importlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import typing
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
PKG = '_notifier_policy_tests'
pkg = types.ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg
delta = types.ModuleType(PKG+'.services.delta_flow');delta.ET=ZoneInfo('America/New_York');sys.modules[delta.__name__]=delta
yf = types.ModuleType(PKG+'.services.yf_session');yf.yf=Mock();sys.modules[yf.__name__]=yf
policy = importlib.import_module(PKG+'.services.alert_source_policy')
prices = importlib.import_module(PKG+'.services.scan_prices')


def load_notifier():
    tree = ast.parse((ROOT/'oiapp/scanners/signal_notifier.py').read_text())
    names = {'_conn','_table_columns','_ensure_table','_source_row_to_dict','get_source',
             'list_sources','create_source','update_source','_validate_schedule_times',
             '_validate_schedule_kind','_normalize_direction_tags','_source_due'}
    namespace = dict(vars(typing), sqlite3=sqlite3,json=json,datetime=datetime,
                     alert_source_policy=policy,SOURCE_KINDS=('scanner_query','trade_scanner'),
                     VALID_DIRECTION_TAGS=('BULLISH','BEARISH','MRT','SIDEWAYS'))
    nodes = [n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
    exec(compile(ast.Module(body=nodes,type_ignores=[]),'signal_notifier.py','exec'),namespace)
    return namespace


class PolicyTests(unittest.TestCase):
    def test_window_boundary_holiday_early_close_and_dst(self):
        # Real NYSE calendar is exercised in CI; no host timezone assumption.
        for stamp,mode,want in [('2026-12-22T09:29:00-05:00','regular',False),
                                ('2026-12-22T09:30:00-05:00','regular',True),
                                ('2026-12-22T16:00:00-05:00','regular',False),
                                ('2026-12-22T04:00:00-05:00','extended',True),
                                ('2026-12-22T20:00:00-05:00','extended',False),
                                ('2026-12-25T12:00:00-05:00','extended',False),
                                ('2026-11-27T13:01:00-05:00','regular',False),
                                ('2026-07-06T13:30:00+00:00','regular',True),
                                ('2026-12-26T12:00:00-05:00','always',True)]:
            with self.subTest(stamp=stamp,mode=mode):
                self.assertEqual(policy.session_open({'run_session':mode},datetime.fromisoformat(stamp)),want)

    def test_live_equity_always_sources_are_session_aware(self):
        source = dict(kind='scanner_query',run_session='always',candle_session='regular',refresh_before_run=1)
        for stamp in ('2027-01-01T12:00:00-05:00','2027-01-04T00:29:00-05:00','2027-01-04T19:47:00-05:00'):
            self.assertFalse(policy.session_open(source,datetime.fromisoformat(stamp)))
        self.assertTrue(policy.session_open(source,datetime.fromisoformat('2027-01-04T10:30:00-05:00')))
        self.assertTrue(policy.session_open(dict(source,candle_session='extended'),datetime.fromisoformat('2027-01-04T19:47:00-05:00')))
        self.assertTrue(policy.session_open(dict(source,refresh_before_run=0),datetime.fromisoformat('2027-01-01T12:00:00-05:00')))
        self.assertTrue(policy.session_open(dict(source,kind='mrt_scanner'),datetime.fromisoformat('2027-01-04T00:29:00-05:00')))

    def test_common_gate_all_sources_and_preview_bypass(self):
        called=[]
        @policy.scoped
        def run(source,dry_run=False,scheduled=False):
            called.append(policy.current());return {'ok':True}
        with patch.object(policy,'session_open',return_value=False):
            for kind in ['scanner_query','dashboard_tile','trade_scanner','swing_positioning','mrt_scanner','price_patterns','impulse_cisd','earnings_swing']:
                result=run({'kind':kind,'run_session':'regular'},scheduled=True)
                self.assertTrue(result['skipped'])
            self.assertEqual(called,[])
            self.assertTrue(run({'run_session':'regular'},dry_run=True)['ok'])
        self.assertEqual(policy.current(),{})

    def test_saved_policy_migration_and_partial_update(self):
        with tempfile.TemporaryDirectory() as temp:
            ns=load_notifier();ns['DB_PATH']=str(Path(temp)/'test.db')
            src=ns['create_source'](dict(kind='scanner_query',label='Hourly',run_session='extended',candle_session='extended',refresh_before_run=True))
            ns['update_source'](src['id'],{'enabled':False})
            saved=ns['get_source'](src['id'])
            self.assertEqual((saved['run_session'],saved['candle_session'],saved['refresh_before_run']),('extended','extended',1))
            ns['update_source'](src['id'],{'refresh_before_run':False})
            self.assertEqual(ns['get_source'](src['id'])['refresh_before_run'],0)
            with self.assertRaises(ValueError):ns['update_source'](src['id'],{'run_session':'made-up'})
            self.assertEqual(ns['get_source'](src['id'])['run_session'],'extended')

    def test_utc_last_run_compared_with_eastern_clock(self):
        ns=load_notifier()
        source=dict(kind='scanner_query',run_session='always',last_run_at='2026-12-22 15:00:00',interval_sec=3600)
        self.assertFalse(ns['_source_due'](source,datetime.fromisoformat('2026-12-22T10:30:00-05:00')))
        self.assertTrue(ns['_source_due'](source,datetime.fromisoformat('2026-12-22T11:00:00-05:00')))
        source.update(schedule_kind='time',schedule_times=['11:00'])
        self.assertFalse(ns['_source_due'](source,datetime.fromisoformat('2026-12-22T15:59:00+00:00')))
        self.assertTrue(ns['_source_due'](source,datetime.fromisoformat('2026-12-22T16:00:00+00:00')))


class CandleTests(unittest.TestCase):
    def setUp(self):
        prices._cache.clear()
        self.now=pd.Timestamp('2026-12-22 12:45',tz=policy.ET)
        opens=pd.DatetimeIndex([pd.Timestamp('2026-12-21 09:30',tz=policy.ET),pd.Timestamp('2026-12-22 09:30',tz=policy.ET)]).tz_convert('UTC')
        self.cal=pd.DataFrame(dict(market_open=opens,market_close=opens+pd.Timedelta(minutes=390)),index=pd.date_range('2026-12-21',periods=2))
        self.ext=self.cal.copy();self.ext['market_open']=opens-pd.Timedelta(minutes=330);self.ext['market_close']=opens+pd.Timedelta(minutes=630)

    def regular(self):
        idx=pd.date_range(self.cal.market_open.iloc[0],periods=7,freq='h').append(pd.date_range(self.cal.market_open.iloc[1],periods=4,freq='h'))
        return pd.DataFrame([[100,102,99,101,500]]*len(idx),index=idx,columns=prices.COLS)

    def extended(self):
        idx=pd.date_range(self.ext.market_open.iloc[0],periods=32,freq='30min').append(pd.date_range(self.ext.market_open.iloc[1],periods=18,freq='30min'))
        return pd.DataFrame([[100,102,99,101,500]]*len(idx),index=idx,columns=prices.COLS)

    def test_force_refresh_bypasses_two_hour_cache_and_preserves_worker_context(self):
        @policy.scoped
        @prices.scoped
        def run(source):
            prices.prepare(['SPY'],self.now)
            prices.prepare(['SPY'],self.now)
            with ThreadPoolExecutor(1) as pool:
                result=[f.result() for f,s in prices.workers(pool,['SPY'],lambda s:policy.current()['refresh_before_run'])]
                self.assertEqual(result,[True])
        with patch.object(prices,'_sessions',return_value=self.cal),patch.object(prices,'_download',return_value=self.regular()) as download:
            run({'refresh_before_run':True})
            self.assertEqual(download.call_count,2)

    def test_extended_completed_bars_and_regular_daily_separate(self):
        with patch.object(prices,'_extended_calendar',return_value=self.ext):
            item=prices._parse_extended(self.extended(),self.cal,self.now)
        self.assertEqual(item['hourly'].index[-1].tz_convert(policy.ET).hour,11)
        self.assertEqual(item['daily'].index[-1],pd.Timestamp('2026-12-21'))
        self.assertEqual(item['daily'].iloc[-1].Volume,6500)
        self.assertEqual(len(item['hourly']),24)  # 16 prior extended hours + 8 completed today

    def test_missing_latest_extended_bar_rejected(self):
        frame=self.extended().drop(self.extended().index[-4])
        with patch.object(prices,'_extended_calendar',return_value=self.ext),self.assertRaisesRegex(ValueError,'completed extended'):
            prices._parse_extended(frame,self.cal,self.now)

    def test_provider_error_names_symbol_and_benchmark(self):
        @prices.scoped
        def run():
            self.assertEqual(prices.prepare(['SPY','QQQ'],self.now),[])
            message=prices.failure_message('SPY')
            self.assertIn('benchmark SPY',message)
            self.assertIn('QQQ: Provider request failed: TimeoutError',message)
        with patch.object(prices,'_sessions',return_value=self.cal),patch.object(prices,'_download',side_effect=TimeoutError):
            run()

    def test_scheduled_validation_fallback_recovers_only_invalid_primary(self):
        fallback = importlib.import_module(PKG+'.services.price_fallback')
        good = self.regular()
        bad = good.copy()
        bad.index = bad.index + pd.Timedelta(minutes=30)
        raw = pd.concat({'SPY':bad,'QQQ':good},axis=1)
        raw.attrs['providers'] = {'SPY':'tastytrade','QQQ':'tastytrade'}
        @policy.scoped
        @prices.scoped
        def run(source,scheduled=False):
            self.assertEqual(prices.prepare(['SPY','QQQ'],self.now),['SPY','QQQ'])
            self.assertEqual(prices.recovery_summary()['recovered'],1)
            self.assertEqual(prices.quote('SPY')['source'],'yfinance')
            self.assertEqual(prices.quote('QQQ')['source'],'tastytrade')
        with patch.object(policy,'session_open',return_value=True),patch.object(prices,'_sessions',return_value=self.cal),patch.object(prices,'_download',return_value=raw),patch.object(fallback,'enabled',return_value=True),patch.object(fallback,'history',return_value=good) as recover:
            run({'kind':'scanner_query','refresh_before_run':True},scheduled=True)
            self.assertEqual(recover.call_count,1)
            self.assertEqual(recover.call_args.args,('SPY',))

    def test_snapshot_recalculated_instead_of_reusing_prior_ema(self):
        tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text())
        fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_prepare_snapshot_cached')
        profiler=types.ModuleType(PKG+'.services.profiling');profiler.increment=lambda *a:None;sys.modules[profiler.__name__]=profiler
        ns=dict(vars(typing),pd=pd,__package__=PKG+'.scanners',_snapshot_memory_get=Mock(side_effect=AssertionError('stale cache used')))
        ns['_prepare_snapshot']=lambda df,bench,tf,symbol=None:df.Close.ewm(span=13,adjust=False).mean().iloc[-1]
        exec(compile(ast.Module(body=[fn],type_ignores=[]),'scanner_builder.py','exec'),ns)
        frame=self.regular()
        @policy.scoped
        def run(source):return ns['_prepare_snapshot_cached'](frame,None,'1h',symbol='SPY')
        before=run({'refresh_before_run':True});frame.iloc[-1,3]=110
        self.assertGreater(run({'refresh_before_run':True}),before)


if __name__=='__main__':unittest.main(verbosity=2)
