"""Offline provider failover and credential-reload regressions; no real secrets."""
import importlib
import importlib.util
import ast
import json
import math
import os
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import Mock, patch

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
PKG = '_market_connection_tests'
pkg = types.ModuleType(PKG); pkg.__path__ = [str(ROOT/'oiapp')]; sys.modules[PKG] = pkg
fb = importlib.import_module(PKG+'.services.price_fallback')
feed_module = importlib.import_module(PKG+'.services.tastytrade_feed')
diagnostics = importlib.import_module(PKG+'.services.market_data_connection')
adapter = importlib.import_module(PKG+'.services.tasty_market')
policy = importlib.import_module(PKG+'.services.broker_policy')


def candles():
    now = pd.Timestamp.now(tz='UTC').floor('min')
    return pd.DataFrame(dict(Open=[100.,101.],High=[102.,103.],Low=[99.,100.],
                             Close=[101.,102.],Volume=[20.,30.]),
                        index=pd.date_range(end=now,periods=2,freq='min'))


class FeedCredentials(unittest.TestCase):
    def test_database_credentials_override_environment(self):
        settings=types.ModuleType(PKG+'.scanners.watchlist_manager')
        settings._get_setting=lambda key,default: {'tastytrade_client_secret':'db-secret','tastytrade_refresh_token':'db-token'}.get(key,default)
        with patch.dict(sys.modules,{settings.__name__:settings}),patch.dict(os.environ,{
                'TASTYTRADE_CLIENT_SECRET':'env-secret','TASTYTRADE_REFRESH_TOKEN':'env-token'}):
            self.assertEqual(feed_module._runtime_credentials(),('db-secret','db-token'))

    def test_save_reset_reloads_new_credentials_without_restart(self):
        feed = feed_module.TastytradeFeed()
        feed.client_secret, feed.refresh_token = 'old-secret','old-token'
        feed._session = object()
        feed._auth_retry_at = float('inf')
        feed.reset()
        with patch.object(feed_module, '_runtime_credentials', return_value=('new-secret','new-token')), \
             patch.object(feed_module, 'Session') as session:
            self.assertIs(feed._ensure_session(),session.return_value)
        session.assert_called_once_with('new-secret','new-token')
        self.assertEqual(feed._auth_retry_at,0)

    def test_explicit_constructor_credentials_are_preserved(self):
        feed = feed_module.TastytradeFeed('explicit-secret','explicit-token')
        feed.reset()
        self.assertEqual((feed.client_secret,feed.refresh_token),('explicit-secret','explicit-token'))

    def test_invalid_grant_does_not_reauthenticate_for_every_symbol(self):
        feed = feed_module.TastytradeFeed('secret','token')
        with patch.object(feed_module,'Session',side_effect=RuntimeError('invalid_grant: Invalid JWT')) as session:
            for _ in range(3):
                with self.assertRaises(RuntimeError):feed._ensure_session()
        self.assertEqual(session.call_count,1)


class PriceFallback(unittest.TestCase):
    def setUp(self):
        fb._cache.clear();adapter._CACHE.clear()
        self.enabled = patch.object(fb,'enabled',return_value=True);self.enabled.start();self.addCleanup(self.enabled.stop)

    def test_primary_success_never_calls_yahoo(self):
        feed=Mock();event=object();feed.get_candles.return_value=[event]
        with patch.object(fb,'history') as yahoo:
            rows,source,error=fb.candle_events(feed,'SPY','15m',None)
        self.assertEqual((rows,source,error),([event],'tastytrade',None));yahoo.assert_not_called()

    def test_failure_uses_full_one_provider_history_and_keeps_session(self):
        feed=Mock();feed.get_candles.side_effect=RuntimeError('invalid_grant Grant deactivated')
        with patch.object(fb,'history',return_value=candles()) as yahoo:
            rows,source,error=fb.candle_events(feed,'SPY','15m','delta',fallback_start='full',extended_hours=True)
        self.assertEqual(source,'yfinance');self.assertIn('Grant deactivated',error)
        self.assertEqual(rows[-1].close,102.)
        self.assertEqual(yahoo.call_args.kwargs['start'],'full');self.assertTrue(yahoo.call_args.kwargs['prepost'])
        self.assertNotIn('fallback_start',feed.get_candles.call_args.kwargs)

    def test_native_price_history_is_scoped_cached_and_unadjusted(self):
        ticker=Mock();ticker.history.return_value=candles()
        def native(symbol):
            self.assertTrue(fb.transport_allowed('GET','query2.finance.yahoo.com','/v8/finance/chart/SPY'))
            return ticker
        with patch.object(fb,'_native_ticker',side_effect=native):
            first=fb.history('SPY',interval='15m',prepost=True)
            second=fb.history('SPY',interval='15m',prepost=True)
        ticker.history.assert_called_once()
        self.assertTrue(first.attrs['fallback']);self.assertEqual(second.Close.iloc[-1],102.)
        self.assertFalse(ticker.history.call_args.kwargs['auto_adjust'])
        self.assertTrue(ticker.history.call_args.kwargs['prepost'])
        self.assertFalse(fb.transport_allowed('GET','query2.finance.yahoo.com','/v8/finance/chart/SPY'))

    def test_transports_allow_only_scoped_readonly_price_routes(self):
        url='https://query1.finance.yahoo.com/v8/finance/chart/SPY'
        with self.assertRaises(PermissionError):policy.check_transport('GET',url)
        with fb.yahoo_scope():
            policy.check_transport('GET',url)
            for method,url in [('POST',url),('GET','https://query1.finance.yahoo.com/v7/finance/options/SPY')]:
                with self.assertRaises(PermissionError):policy.check_transport(method,url)

    def test_disabled_fallback_and_futures_never_contact_yahoo(self):
        with patch.object(fb,'_native_ticker') as native:
            for symbol in ('/MNQH7','MNQ=F'):
                with self.assertRaises(ValueError):fb.history(symbol)
            with patch.object(fb,'enabled',return_value=False),self.assertRaises(ValueError):fb.history('SPY')
            native.assert_not_called()

    def test_bad_ohlc_and_naive_timestamps_are_rejected(self):
        for frame in (candles().assign(High=1),candles().set_axis(candles().index.tz_localize(None))):
            fb._cache.clear();ticker=Mock();ticker.history.return_value=frame
            with patch.object(fb,'_native_ticker',return_value=ticker),self.assertRaises(ValueError):fb.history('SPY')

    def test_fallback_quote_is_never_labelled_verified_live(self):
        with patch.object(fb,'history',return_value=candles()):result=fb.spot('SPY','OAuth failed')
        self.assertEqual(result['source'],'yfinance');self.assertTrue(result['fallback'])
        self.assertEqual(result['freshness'],'delayed_or_unverified');self.assertIn('timestamp',result)

    def test_adapter_uses_fallback_and_preserves_provider_date_labels(self):
        fake=Mock();fake.get_candles.side_effect=RuntimeError('invalid_grant')
        bars=candles();bars.index=pd.date_range('2026-12-18',periods=2,tz='America/New_York')
        with patch.object(adapter,'_feed',return_value=fake),patch.object(fb,'history',return_value=bars):
            result=adapter.history('SPY',start='2026-12-17',interval='1d')
        self.assertEqual(result.attrs['source'],'yfinance');self.assertEqual(str(result.index[0].date()),'2026-12-18')

    def test_batch_failure_does_not_discard_other_symbols(self):
        frame=candles();frame.attrs['source']='yfinance'
        def fetch(symbol,**kwargs):
            if symbol=='BAD':raise ValueError('unavailable')
            return frame
        with patch.object(adapter,'history',side_effect=fetch):
            result=adapter.download(['SPY','BAD'],group_by='ticker')
        self.assertIn('SPY',result.columns.get_level_values(0))
        self.assertEqual(result.attrs['providers'],{'SPY':'yfinance'})
        self.assertIn('BAD',result.attrs['provider_errors'])

    def test_positive_fallback_cache_is_bypassed_for_forced_refresh(self):
        ticker=Mock();ticker.history.return_value=candles()
        with patch.object(fb,'_native_ticker',return_value=ticker):
            fb.history('SPY');fb.history('SPY',refresh=True)
        self.assertEqual(ticker.history.call_count,2)

    def test_market_spot_uses_primary_first_and_preserves_fallback_timestamp(self):
        tree=ast.parse((ROOT/'oiapp/services/market.py').read_text())
        functions=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ('get_spot_snapshot','sanitize_symbol','_finite_float')]
        ns=dict(__package__=PKG+'.services',math=math)
        exec(compile(ast.Module(body=functions,type_ignores=[]),'market.py','exec'),ns)
        clock=importlib.import_module(PKG+'.services.market_clock')
        snapshot=dict(status='live',bid=100.,ask=102.,updated_at=clock.market_now().isoformat())
        with patch.object(feed_module.feed,'get_snapshot',return_value=snapshot),patch.object(fb,'spot') as yahoo:
            self.assertEqual(ns['get_spot_snapshot']('spy')['source'],'tastytrade');yahoo.assert_not_called()
        alternate=dict(source='yfinance',price=99.,timestamp='provider-time',fallback=True,freshness='delayed_or_unverified')
        with patch.object(feed_module.feed,'get_snapshot',return_value=dict(status='error',error='invalid_grant Invalid JWT')), \
             patch.object(fb,'spot',return_value=alternate):
            result=ns['get_spot_snapshot']('SPY')
        self.assertEqual(result['timestamp'],'provider-time');self.assertEqual(result['source'],'yfinance')

    @unittest.skipUnless(importlib.util.find_spec('yfinance'),'Native library checked in CI')
    def test_install_preserves_native_yahoo_history_class(self):
        import yfinance as yf
        from yfinance.ticker import Ticker
        original_history=Ticker.history
        originals={name:getattr(yf,name) for name in ('Ticker','Tickers','download')}
        try:
            adapter.install()
            self.assertIs(Ticker.history,original_history)
            self.assertIs(yf.Ticker,adapter.Ticker)
            self.assertIsInstance(fb._native_ticker('SPY'),Ticker)
        finally:
            for name,value in originals.items():setattr(yf,name,value)


class Diagnostics(unittest.TestCase):
    def test_actual_oauth_probe_request_and_quote_without_echoing_access_token(self):
        response=Mock(status_code=200);response.json.return_value={'access_token':'fixture-access'}
        quote=Mock(status_code=200);quote.json.return_value={'data':{'items':[{'last':'101','updated-at':'provider-time'}]}}
        client=Mock();client.post.return_value=response;client.get.return_value=quote
        module=types.ModuleType('httpx');module.Timeout=Mock();module.Client=Mock()
        module.Client.return_value.__enter__=Mock(return_value=client)
        module.Client.return_value.__exit__=Mock(return_value=False)
        with patch.dict(sys.modules,{'httpx':module}):rows=diagnostics.oauth_probe('fixture-secret','fixture-refresh')
        self.assertTrue(all(r['status']=='pass' for r in rows))
        self.assertEqual(client.post.call_args.args[0],'https://api.tastyworks.com/oauth/token')
        self.assertEqual(client.post.call_args.kwargs['json']['refresh_token'],'fixture-refresh')
        self.assertNotIn('redirect_uri',client.post.call_args.kwargs['json'])
        self.assertEqual(client.get.call_args.kwargs['params'],{'equity':'SPY'})
        self.assertNotIn('fixture-access',json.dumps(rows));self.assertEqual(rows[-1]['timestamp'],'provider-time')

    def test_entered_credentials_are_not_saved_or_echoed(self):
        secret='fixture-secret';token='fixture-token'
        with patch.object(diagnostics,'oauth_probe',return_value=[dict(name='OAuth',status='pass',detail='Accepted')]) as probe:
            result,status=diagnostics.run_test(dict(use_saved=False,client_secret=secret,refresh_token=token))
        self.assertEqual(status,200);self.assertTrue(result['ok']);probe.assert_called_once_with(secret,token)
        self.assertNotIn(secret,json.dumps(result));self.assertNotIn(token,json.dumps(result))

    def test_masked_quoted_and_whitespace_credentials_fail_before_network(self):
        for token in ('***','a b','"token"','x\ny'):
            with patch.object(diagnostics,'oauth_probe') as probe:
                result,status=diagnostics.run_test(dict(use_saved=False,client_secret='secret',refresh_token=token))
            self.assertEqual(status,400);probe.assert_not_called()

    def test_auth_failure_cannot_be_hidden_by_working_fallback(self):
        failure=dict(name='OAuth',status='fail',detail='Invalid JWT')
        with patch.object(diagnostics,'oauth_probe',return_value=[failure]),patch.object(fb,'history') as yahoo:
            result,status=diagnostics.run_test(dict(use_saved=False,client_secret='secret',refresh_token='token'))
        self.assertFalse(result['ok']);yahoo.assert_not_called()

    def test_error_payload_cannot_echo_credentials(self):
        response=Mock(status_code=400)
        response.json.return_value=dict(error_code='invalid_grant',error_description='Invalid JWT fixture-secret fixture-token')
        result=diagnostics._failure('OAuth',response)
        self.assertIn('Invalid JWT',result['detail'])
        self.assertNotIn('fixture-',json.dumps(result))


@unittest.skipUnless(importlib.util.find_spec('flask'),'Flask routes checked in CI')
class ConnectionRoutes(unittest.TestCase):
    def setUp(self):
        from flask import Flask
        routes=importlib.import_module(PKG+'.services.connections_status')
        self.app=Flask(__name__,template_folder=str(ROOT/'templates'));self.app.register_blueprint(routes.connections_bp)
        self.client=self.app.test_client()
        self.values={'tastytrade_client_secret':'fixture-secret','tastytrade_refresh_token':'fixture-token'}
        module=types.ModuleType(PKG+'.scanners.watchlist_manager')
        module._get_setting=lambda key,default='':self.values.get(key,default)
        module._set_setting=lambda key,value:self.values.update({key:value})
        self.stub=patch.dict(sys.modules,{module.__name__:module});self.stub.start();self.addCleanup(self.stub.stop)

    def test_page_and_local_status_never_authenticate(self):
        with patch.object(diagnostics,'oauth_probe') as probe:
            self.assertEqual(self.client.get('/connections/market-data').status_code,200)
            response=self.client.get('/connections/api/market-data')
        self.assertEqual(response.status_code,200);self.assertTrue(response.json['configured'])
        self.assertEqual(response.headers['Cache-Control'],'no-store');probe.assert_not_called()
        self.assertNotIn('fixture-secret',response.get_data(as_text=True))

    def test_fallback_setting_is_persistent_and_validated(self):
        response=self.client.post('/connections/api/market-data/fallback',json={'enabled':False})
        self.assertEqual(response.status_code,200)
        self.assertEqual(self.values['yahoo_price_fallback'],'0')
        self.assertFalse(self.client.get('/connections/api/market-data').json['fallback_enabled'])
        self.assertEqual(self.client.post('/connections/api/market-data/fallback',json={'enabled':'false'}).status_code,400)

    def test_test_endpoint_keeps_auth_failure_visible_and_rejects_bad_body(self):
        with patch.object(diagnostics,'oauth_probe',return_value=[dict(name='OAuth',status='fail',detail='Invalid JWT')]):
            response=self.client.post('/connections/api/market-data/test',json={'use_saved':True})
        self.assertFalse(response.json['ok']);self.assertIn('Invalid JWT',response.get_data(as_text=True))
        self.assertEqual(self.client.post('/connections/api/market-data/test',json=['bad']).status_code,400)


if __name__=='__main__':unittest.main()
