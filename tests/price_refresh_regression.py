"""Deadline/concurrency regressions using blocked fake providers, never live I/O."""
import ast
from concurrent.futures import ThreadPoolExecutor
from contextvars import ContextVar
from datetime import datetime
import importlib
from pathlib import Path
import sys
from threading import Event, Lock
from time import monotonic
import types
import typing
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
PKG='_price_refresh_tests'
pkg=types.ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg
delta=types.ModuleType(PKG+'.services.delta_flow');delta.ET=ZoneInfo('America/New_York');sys.modules[delta.__name__]=delta
yf=types.ModuleType(PKG+'.services.yf_session');yf.yf=Mock();sys.modules[yf.__name__]=yf
refresh=importlib.import_module(PKG+'.services.price_refresh')
prices=importlib.import_module(PKG+'.services.scan_prices')
adapter=importlib.import_module(PKG+'.services.tasty_market')
fallback=importlib.import_module(PKG+'.services.price_fallback')
policy=importlib.import_module(PKG+'.services.alert_source_policy')


def frame():
    return pd.DataFrame(dict(Open=[100.],High=[102.],Low=[99.],Close=[101.],Volume=[500.]),
                        index=pd.DatetimeIndex(['2026-12-23T10:30:00-05:00']))


class Deadlines(unittest.TestCase):
    def test_two_workers_preserve_context_and_do_not_fetch_serially(self):
        both=Event();lock=Lock();seen=[];context=ContextVar('test_context',default='missing')
        def fetch(symbol):
            with lock:
                seen.append((symbol,context.get(),refresh.remaining()))
                if len(seen)==2:both.set()
            if not both.wait(1):raise AssertionError('Provider calls ran serially')
            return frame()
        token=context.set('preserved')
        try:
            with refresh.budget(monotonic()+2):rows,errors=refresh.histories(['SPY','QQQ'],fetch)
        finally:context.reset(token)
        self.assertEqual(set(rows),{'SPY','QQQ'});self.assertFalse(errors)
        self.assertTrue(all(value=='preserved' and left>0 for _,value,left in seen))
        self.assertIsNone(refresh.remaining())

    def test_slow_symbol_does_not_discard_completed_symbols_or_delay_return(self):
        release=Event();finished=Event()
        def fetch(symbol):
            if symbol=='SLOW':
                try:release.wait(2)
                finally:finished.set()
            return frame()
        try:
            start=monotonic()
            with refresh.budget(start+.2):rows,errors=refresh.histories(['SPY','SLOW','QQQ'],fetch)
            self.assertLess(monotonic()-start,1)
            self.assertEqual(set(rows),{'SPY','QQQ'})
            self.assertIn('deadline',errors['SLOW'])
        finally:release.set();finished.wait(2)

    def test_overlapping_expired_requests_cannot_create_a_worker_backlog(self):
        release=Event();finished=Event();lock=Lock();calls=[];active=0;peak=0
        def fetch(symbol):
            nonlocal active,peak
            with lock:
                active+=1;peak=max(peak,active);calls.append(symbol)
            try:release.wait(2);return frame()
            finally:
                with lock:
                    active-=1
                    if active==0:finished.set()
        try:
            with refresh.budget(monotonic()+.15):rows,errors=refresh.histories(['SPY','QQQ','IWM','AAPL'],fetch)
            self.assertFalse(rows);self.assertEqual(len(calls),2);self.assertEqual(len(errors),4)
            with refresh.budget(monotonic()+.08):again,errors=refresh.histories(['MSFT','META'],fetch)
            self.assertFalse(again);self.assertEqual(len(calls),2);self.assertEqual(len(errors),2)
            self.assertEqual(peak,2)
        finally:release.set();finished.wait(2)

    def test_nested_budget_cannot_extend_outer_deadline(self):
        with refresh.budget(monotonic()+1):
            before=refresh.remaining()
            with refresh.budget(monotonic()+10):self.assertLessEqual(refresh.remaining(),before)
        self.assertIsNone(refresh.remaining())

    def test_expired_budget_skips_provider_entirely(self):
        fetch=Mock()
        with refresh.budget(monotonic()-1):rows,errors=refresh.histories(['SPY'],fetch)
        self.assertFalse(rows);self.assertIn('SPY',errors);fetch.assert_not_called()

    def test_expired_primary_request_never_starts_yahoo(self):
        feed=Mock();feed.get_candles.side_effect=TimeoutError()
        with refresh.budget(monotonic()-1),patch.object(fallback,'history') as yahoo:
            with self.assertRaises(TimeoutError):fallback.candle_events(feed,'SPY','1h',None)
        yahoo.assert_not_called()


class ScannerIntegration(unittest.TestCase):
    def setUp(self):
        prices._cache.clear();self.addCleanup(prices._cache.clear)
        self.now=pd.Timestamp('2026-12-23 12:45',tz=delta.ET)
        opened=pd.DatetimeIndex(['2026-12-22 09:30','2026-12-23 09:30'],tz=delta.ET).tz_convert('UTC')
        self.cal=pd.DataFrame(dict(market_open=opened,market_close=opened+pd.Timedelta(minutes=390)),
                              index=pd.date_range('2026-12-22',periods=2))
        idx=pd.date_range(opened[0],periods=7,freq='h').append(pd.date_range(opened[1],periods=4,freq='h'))
        self.bars=pd.DataFrame([[100,102,99,101,500]]*len(idx),index=idx,columns=prices.COLS)
        self.bars.attrs['source']='yfinance'

    def test_large_watchlist_prioritizes_spy_and_keeps_it_when_budget_expires(self):
        release=Event();finished=Event();calls=[];lock=Lock();active=0
        def fetch(symbol,**kwargs):
            nonlocal active
            with lock:calls.append(symbol)
            if symbol!='SPY':
                with lock:active+=1
                try:release.wait(2)
                finally:
                    with lock:
                        active-=1
                        if active==0:finished.set()
            return self.bars
        @prices.scoped
        def run():
            names=['S'+str(i) for i in range(40)]+['SPY']
            with patch.object(prices,'_sessions',return_value=self.cal), \
                 patch.object(prices,'_download',side_effect=lambda names:adapter.download(names,group_by='ticker')), \
                 patch.object(adapter,'history',side_effect=fetch):
                result=prices.prepare(names,self.now,budget=.2)
            self.assertEqual(result,['SPY'])
            self.assertIn('SPY',calls[:2])
            self.assertEqual(prices.quote('SPY')['source'],'yfinance')
            self.assertEqual(prices.summary()['unavailable'],40)
            self.assertIn('1/41',prices.partial_warning(prices.summary()))
        try:run()
        finally:release.set();finished.wait(2)

    def test_error_message_identifies_benchmark_reason_before_skipped_watchlist(self):
        @prices.scoped
        def run():
            state=prices._active.get()
            state.update(errors={**{'S'+str(i):'Refresh time budget exceeded' for i in range(10)},
                                  'SPY':'No completed benchmark candles'},items={})
            message=prices.failure_message('SPY')
            self.assertIn('SPY: No completed benchmark candles',message)
            self.assertLess(message.index('SPY: No completed'),message.index('S0:'))
            self.assertLess(len(message),350)
        run()

    def test_source_persists_partial_coverage_instead_of_claiming_full_success(self):
        tree=ast.parse((ROOT/'oiapp/scanners/signal_notifier.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='run_source')
        node.decorator_list=[]
        notices=types.ModuleType(PKG+'.services.job_failures')
        notices.report_source=Mock();notices.has_failure=lambda r:bool(r.get('partial'));notices.describe=lambda r:r.get('warning') or 'Partial coverage'
        self.addCleanup(lambda:sys.modules.pop(notices.__name__,None));sys.modules[notices.__name__]=notices
        mark=Mock()
        result=dict(ok=True,sent=0,prices=dict(cached=0,refreshed=3,unavailable=7))
        ns=dict(vars(typing),__package__=PKG+'.scanners',scan_prices=prices,_run_scanner_query=Mock(return_value=result),
                _normalize_direction_tags=lambda value:[],_mark_source_run=mark)
        exec(compile(ast.Module(body=[node],type_ignores=[]),'signal_notifier.py','exec'),ns)
        response=ns['run_source'](dict(id=1,kind='scanner_query',query_text='close > 0'),scheduled=True)
        self.assertTrue(response['partial']);self.assertIn('3/10',response['warning'])
        self.assertEqual(mark.call_args.args[2],response['warning'])
        notices.report_source.assert_called_once()


if __name__=='__main__':unittest.main()
