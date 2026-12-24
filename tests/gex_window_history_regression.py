"""Bounded GEX subscriptions and real-candle history recovery; no live services."""
import ast
import asyncio
from datetime import date, datetime, timedelta
import importlib
import math
import sqlite3
from pathlib import Path
import sys
import time
import types
import typing
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
PKG='_gex_window_history'
pkg=types.ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg
delta=types.ModuleType(PKG+'.services.delta_flow');delta.ET=ZoneInfo('America/New_York');delta.number=lambda v:v;delta.session_volume=lambda *args:0
sys.modules[delta.__name__]=delta
window=importlib.import_module(PKG+'.services.gex_strike_window')
bars=importlib.import_module(PKG+'.services.mrt_bars')
history=importlib.import_module(PKG+'.services.gex_price_history')
adapter=importlib.import_module(PKG+'.services.tasty_market')


def functions(path,names,namespace):
    tree=ast.parse((ROOT/path).read_text())
    selected=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
    exec(compile(ast.Module(body=selected,type_ignores=[]),path,'exec'),namespace)
    return namespace


class StrikeTests(unittest.TestCase):
    def test_canonical_gex_clips_saved_rows_and_avoids_unbounded_cache(self):
        rows=[dict(type=side,strike=k,oi=100,iv=.2) for k in range(50,151) for side in ('call','put')]
        market=types.ModuleType(PKG+'.services.market');market.get_spot_snapshot=lambda s:dict(price=100,stale=False)
        seen=[]
        def live(symbol,expiry):
            seen.append(window.current(symbol));return rows,None
        ns=dict(__package__=PKG+'.scanners',time=time,sqlite3=sqlite3,math=math,
                _GEX_INPUT_CACHE={('SPY','2026-12-23'):dict(fetched_epoch=time.time(),rows=['unbounded'])},
                _GEX_INPUT_CACHE_TTL_SECONDS=45,_live_chain_rows=live,
                _latest_expiry_snapshot_rows=lambda *a:(rows,'2026-12-23'),_oi_rows=lambda *a:[],
                _chain_atm_iv=lambda *a:20,_observed_iv_pct=lambda *a:20,
                market_now=lambda:datetime.now(ZoneInfo('America/New_York')))
        functions('oiapp/scanners/spy_strategies.py',{'_canonical_gex_input','_finite_number','_option_side'},ns)
        with patch.dict(sys.modules,{market.__name__:market}):
            result=ns['_canonical_gex_input']('SPY','2026-12-23',100)
            ns['_canonical_gex_input']('SPY','2026-12-23',100)
        self.assertEqual(seen,[10])
        self.assertEqual({r['strike'] for r in result['rows']},set(range(90,111)))
        self.assertEqual(result['signature']['strike_window'],10)
        self.assertEqual(len(result['rows']),42)
        self.assertEqual(len(result['volume_rows']),42)

    def test_atm_plus_ten_each_side_and_short_chain(self):
        self.assertEqual(window.select_strikes(range(50,151),100),set(range(90,111)))
        self.assertEqual(window.select_strikes([99,100,101,102],100.6),{99,100,101,102})
        with self.assertRaises(ValueError):window.select_strikes([100],None)

    def test_gex_adapter_passes_limit_but_unscoped_caller_keeps_full_chain(self):
        feed=types.SimpleNamespace(get_multi_expiry_chain_snapshot=Mock(return_value={'ok':True,'by_expiry':{}}))
        with patch.object(adapter,'_feed',return_value=feed):
            for symbol in ('SPY','QQQ','IWM'):
                with window.bounded(symbol):adapter.Ticker(symbol).option_chain('2026-12-23')
                self.assertEqual(feed.get_multi_expiry_chain_snapshot.call_args.kwargs['strikes_each_side'],10)
                self.assertTrue(feed.get_multi_expiry_chain_snapshot.call_args.kwargs['include_atm'])
            adapter.Ticker('SPY').option_chain('2026-12-23')
        self.assertNotIn('strikes_each_side',feed.get_multi_expiry_chain_snapshot.call_args.kwargs)
        self.assertIsNone(window.current('SPY'))

    def test_actual_feed_filters_before_subscribing_and_missing_spot_fails_closed(self):
        tree=ast.parse((ROOT/'oiapp/services/tastytrade_feed.py').read_text())
        node=next(n for cls in tree.body if isinstance(cls,ast.ClassDef) for n in cls.body
                  if isinstance(n,ast.FunctionDef) and n.name=='get_multi_expiry_chain_snapshot')
        ns=dict(vars(typing),__package__=PKG+'.services',math=math,asyncio=asyncio,
                DEFAULT_OPTION_MAX_DTE=50,DEFAULT_WEEKLY_EXPIRY_LIMIT=8,_expiry_date=lambda d:d)
        exec(compile(ast.Module(body=[node],type_ignores=[]),'tastytrade_feed.py','exec'),ns)
        subscribed=[]
        class StopAfterSubscription(Exception):pass
        class Stream:
            def __init__(self,*args):pass
            async def __aenter__(self):return self
            async def __aexit__(self,*args):pass
            async def subscribe(self,event,symbols):
                subscribed.extend(symbols);raise StopAfterSubscription()
        options=[types.SimpleNamespace(strike_price=k,streamer_symbol=f'{side}{k}') for k in range(50,151) for side in ('C','P')]
        expiry=date.today()+timedelta(days=1)
        async def chain(*args):return {expiry:options}
        sdk=types.ModuleType('tastytrade');sdk.DXLinkStreamer=Stream
        dx=types.ModuleType('tastytrade.dxfeed');dx.Greeks=object();dx.Trade=object()
        instruments=types.ModuleType('tastytrade.instruments');instruments.get_option_chain=chain
        async def invoke(coro):
            try:return await coro
            except StopAfterSubscription:return {'ok':True}
        target=types.SimpleNamespace(_ensure_session=lambda:object(),get_snapshot=lambda s:{'status':'live','last':100},
                                    _run_coro=Mock(side_effect=lambda coro,**kwargs:asyncio.run(invoke(coro))))
        with patch.dict(sys.modules,{'tastytrade':sdk,'tastytrade.dxfeed':dx,'tastytrade.instruments':instruments}):
            result=ns['get_multi_expiry_chain_snapshot'](target,'SPY',expiries=[str(expiry)],strikes_each_side=10,include_atm=True,request_source='GEX')
            self.assertTrue(result['ok']);self.assertEqual(len(subscribed),42)
            self.assertEqual({int(s[1:]) for s in subscribed},set(range(90,111)))
            target.get_snapshot=lambda s:{'status':'unavailable'}
            target._run_coro.reset_mock()
            result=ns['get_multi_expiry_chain_snapshot'](target,'SPY',expiries=[str(expiry)],strikes_each_side=10,include_atm=True)
            self.assertFalse(result['ok']);target._run_coro.assert_not_called()


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.now=pd.Timestamp('2026-12-23 11:00',tz=delta.ET)
        days=pd.bdate_range(end='2026-12-22',periods=150)
        opens=days.tz_localize(delta.ET)+pd.Timedelta(hours=9,minutes=30)
        self.cal=pd.DataFrame(dict(market_open=opens.tz_convert('UTC'),market_close=(opens+pd.Timedelta(minutes=390)).tz_convert('UTC')),index=days)
        self.frame=pd.DataFrame(dict(Open=[100+i*.1 for i in range(150)],High=[102+i*.1 for i in range(150)],Low=[99+i*.1 for i in range(150)],Close=[101+i*.1 for i in range(150)],Volume=1000),index=days)
        self.local=types.ModuleType(PKG+'.services.market_data_access');self.local.history=Mock(return_value=self.frame)
        self.market=types.ModuleType(PKG+'.services.market');self.market.get_history_cached=Mock(return_value=None)
        self.modules=patch.dict(sys.modules,{self.local.__name__:self.local,self.market.__name__:self.market});self.modules.start();self.addCleanup(self.modules.stop)
        self.calendar=patch.object(bars,'schedule_for',return_value=self.cal);self.calendar.start();self.addCleanup(self.calendar.stop)

    def test_recent_local_candles_restore_technicals_without_provider(self):
        result=history.daily_history('SPY',self.now)
        self.assertEqual(result.Close.iloc[-1],self.frame.Close.iloc[-1])
        self.assertEqual(result.attrs['history_source'],'local completed candles')
        self.market.get_history_cached.assert_not_called()

    def test_stale_local_history_uses_provider_and_missing_both_stays_unavailable(self):
        self.local.history.return_value=self.frame.iloc[:-1]
        self.market.get_history_cached.return_value=self.frame
        self.assertEqual(history.daily_history('SPY',self.now).attrs['history_source'],'provider daily candles')
        self.market.get_history_cached.return_value=None
        self.assertIsNone(history.daily_history('SPY',self.now))

    def test_missing_recent_bar_is_not_filled_with_a_quote(self):
        self.local.history.return_value=self.frame.drop(self.frame.index[-3])
        self.assertIsNone(history.daily_history('SPY',self.now))

    def test_optional_iv_failure_does_not_report_missing_price_history(self):
        primitives=importlib.import_module(PKG+'.services.technical_primitives')
        iv=types.ModuleType(PKG+'.services.iv_context');iv.option_iv_context=Mock(side_effect=RuntimeError('IV unavailable'))
        ns=dict(__package__=PKG+'.scanners',math=math,_ema=primitives.ema,_rsi=primitives.rsi,
                _finite_number=lambda v,default=None:float(v) if v is not None and math.isfinite(float(v)) else default)
        functions('oiapp/scanners/spy_strategies.py',{'_compute_ta','_last_finite'},ns)
        with patch.dict(sys.modules,{iv.__name__:iv}),patch.object(history,'daily_history',return_value=self.frame):
            result=ns['_compute_ta']('SPY')
        self.assertIsNotNone(result)
        self.assertIsNone(result['iv_rank'])
        self.assertEqual(result['price'],round(self.frame.Close.iloc[-1],2))

    def test_failure_cache_is_per_history_request_not_shared_with_quote(self):
        cache={};calls=[]
        def fetch(**kwargs):
            calls.append(kwargs['interval'])
            if kwargs['interval']=='1m':raise TimeoutError()
            return self.frame
        ns=dict(__package__=PKG+'.services',_cache=cache,_get=lambda k:cache.get(k),
                _set=lambda k,v,ttl:cache.setdefault(k,v),sanitize_symbol=lambda s:s.upper(),
                yf=types.SimpleNamespace(Ticker=lambda symbol:types.SimpleNamespace(history=fetch)),
                is_recently_failed=lambda s:True, _SPOT_FAIL_TTL=900)
        functions('oiapp/services/market.py',{'get_history_cached'},ns)
        fn=ns['get_history_cached']
        self.assertIsNone(fn('SPY',period='1d',interval='1m'))
        self.assertIsNotNone(fn('SPY',period='1y',interval='1d'))
        self.assertIsNone(fn('SPY',period='1d',interval='1m'))
        self.assertEqual(calls,['1m','1d'])


if __name__=='__main__':unittest.main(verbosity=2)
