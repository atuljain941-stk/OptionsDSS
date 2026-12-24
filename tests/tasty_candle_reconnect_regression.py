"""Actual shared candle routing with synthetic closing WebSockets."""
import ast
import asyncio
from concurrent.futures import TimeoutError as FutureTimeout
from contextlib import AsyncExitStack, asynccontextmanager
import logging
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

ROOT=Path(__file__).resolve().parents[1]
PKG='_candle_reconnect_tests'
pkg=types.ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg


def feed_class():
    tree=ast.parse((ROOT/'oiapp/services/tastytrade_feed.py').read_text())
    wanted={'_candle_interval','_route_candles','candle_reader','_ensure_streamer_creation_lock',
            '_get_symbol_lock','_ensure_streamer_async','_closed_stream_error',
            '_retire_streamer_async','_fetch_candles_async','_run_coro','get_candles'}
    methods=[n for cls in tree.body if isinstance(cls,ast.ClassDef) for n in cls.body
             if isinstance(n,(ast.FunctionDef,ast.AsyncFunctionDef)) and n.name in wanted]
    cls=ast.ClassDef(name='Feed',bases=[],keywords=[],decorator_list=[],body=methods)
    namespace=dict(__package__=PKG+'.services',asyncio=asyncio,logging=logging,asynccontextmanager=asynccontextmanager,AsyncExitStack=AsyncExitStack)
    exec(compile(ast.fix_missing_locations(ast.Module(body=[cls],type_ignores=[])),'tastytrade_feed.py','exec'),namespace)
    return namespace['Feed']


class Stream:
    def __init__(self,broken=False):
        self.broken=broken;self.close_count=0;self.subscriptions=[];self.events=asyncio.Queue()
    async def __aenter__(self):return self
    async def __aexit__(self,*args):self.close_count+=1
    async def subscribe_candle(self,symbols,interval,start,**kwargs):
        self.subscriptions.append((symbols,interval))
        if self.broken:raise RuntimeError('cannot be sent in state ConnectionState.LOCAL_CLOSING')
        for symbol in symbols:
            await self.events.put(types.SimpleNamespace(event_symbol=symbol+'{='+interval+',tho=true}',time=1000,snapshot_end=True))
    async def unsubscribe_candle(self,*args,**kwargs):
        if self.broken:raise RuntimeError('connection is closed')
    async def get_event(self,event):return await self.events.get()


class CandleReconnectTests(unittest.TestCase):
    def make(self,old):
        obj=feed_class()();obj._streamer=old;obj._streamer_creation_lock=None;obj._symbol_locks={}
        async def resolve(session,symbol):return symbol
        obj._resolve_streamer_symbol=resolve
        return obj

    def sdk(self,factory):
        sdk=types.ModuleType('tastytrade');sdk.DXLinkStreamer=factory
        dx=types.ModuleType('tastytrade.dxfeed');dx.Candle=object()
        return patch.dict(sys.modules,{'tastytrade':sdk,'tastytrade.dxfeed':dx})

    def test_closing_stream_reconnects_once_and_returns_real_events(self):
        async def scenario():
            old,new=Stream(True),Stream();obj=self.make(old);factory=Mock(return_value=new)
            with self.sdk(factory):
                rows=await obj._fetch_candles_async(object(),'SPY','1d',None,False,.1)
            self.assertEqual(len(rows),1);self.assertEqual(rows[0].time,1000)
            self.assertIs(obj._streamer,new);self.assertEqual(old.close_count,1)
            factory.assert_called_once();self.assertEqual(obj._candle_routes,{})
        asyncio.run(scenario())

    def test_second_closing_error_stops_and_does_not_keep_broken_socket(self):
        async def scenario():
            old,new=Stream(True),Stream(True);obj=self.make(old);factory=Mock(return_value=new)
            with self.sdk(factory),self.assertRaisesRegex(RuntimeError,'LOCAL_CLOSING'):
                await obj._fetch_candles_async(object(),'SPY','1d',None,False,.1)
            factory.assert_called_once();self.assertIsNone(obj._streamer)
            self.assertEqual(old.close_count,1);self.assertEqual(new.close_count,1)
        asyncio.run(scenario())

    def test_old_request_cannot_discard_new_shared_connection(self):
        async def scenario():
            old,new=Stream(True),Stream();obj=self.make(new)
            await obj._retire_streamer_async(old,RuntimeError('connection closed'))
            self.assertIs(obj._streamer,new);self.assertEqual(new.close_count,0)
        asyncio.run(scenario())

    def test_concurrent_symbols_share_one_replacement_and_keep_routing_separate(self):
        async def scenario():
            obj=self.make(Stream(True));new=Stream();factory=Mock(return_value=new)
            with self.sdk(factory):
                spy,qqq=await asyncio.gather(*(obj._fetch_candles_async(object(),s,'1d',None,False,.1) for s in ('SPY','QQQ')))
            factory.assert_called_once()
            self.assertTrue(spy[0].event_symbol.startswith('SPY{'))
            self.assertTrue(qqq[0].event_symbol.startswith('QQQ{'))
            self.assertEqual(obj._candle_routes,{})
        asyncio.run(scenario())

    def test_non_connection_error_is_not_retried(self):
        async def scenario():
            stream=Stream();obj=self.make(stream);factory=Mock()
            async def invalid(*args,**kwargs):raise ValueError('Unsupported interval')
            stream.subscribe_candle=invalid
            with self.sdk(factory),self.assertRaises(ValueError):
                await obj._fetch_candles_async(object(),'SPY','bad',None,False,.1)
            factory.assert_not_called();self.assertIs(obj._streamer,stream)
        asyncio.run(scenario())

    def test_caller_deadline_cancels_pending_loop_work(self):
        obj=feed_class()();obj._loop=object();obj._ensure_loop=Mock()
        future=Mock();future.result.side_effect=FutureTimeout()
        with patch.object(asyncio,'run_coroutine_threadsafe',return_value=future),self.assertRaises(FutureTimeout):
            obj._run_coro(object(),timeout=.1,cancel_on_timeout=True)
        future.cancel.assert_called_once()

    def test_other_coroutine_callers_keep_their_timeout_behavior(self):
        obj=feed_class()();obj._loop=object();obj._ensure_loop=Mock()
        future=Mock();future.result.side_effect=FutureTimeout()
        with patch.object(asyncio,'run_coroutine_threadsafe',return_value=future),self.assertRaises(FutureTimeout):
            obj._run_coro(object(),timeout=.1)
        future.cancel.assert_not_called()

    def test_candle_entry_point_opts_into_deadline_cancellation(self):
        obj=feed_class()();obj._ensure_session=Mock(return_value=object())
        obj._fetch_candles_async=Mock(return_value=object());obj._run_coro=Mock(return_value=[])
        obj.get_candles('SPY','1d',None)
        self.assertTrue(obj._run_coro.call_args.kwargs['cancel_on_timeout'])


if __name__=='__main__':unittest.main(verbosity=2)
