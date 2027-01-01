from concurrent.futures import ThreadPoolExecutor
from unittest import TestCase
from unittest.mock import patch

import pandas as pd

from oiapp.services import scan_prices as prices


def at(t):
    return pd.Timestamp("2026-12-18 "+t,tz=prices.ET)


def bars(start,count):
    return pd.DataFrame([[100,102,99,101,500]]*count,
                        index=pd.date_range(start,periods=count,freq="h"),columns=prices.COLS)


class TestScanPrices(TestCase):
    def setUp(self):
        prices._cache.clear()
        self.addCleanup(prices._cache.clear)
        opens = pd.DatetimeIndex([at("09:30")-pd.Timedelta(days=1),at("09:30")]).tz_convert("UTC")
        self.cal = pd.DataFrame(dict(market_open=opens,market_close=opens+pd.Timedelta(minutes=390)),
                               index=pd.date_range("2026-12-17",periods=2))
        p=patch.object(prices,"schedule_for",return_value=self.cal)
        p.start()
        self.addCleanup(p.stop)
        self.prior=bars(opens[0],7)
        self.frame=pd.concat([self.prior,bars(opens[1],7)])
        p=patch.object(prices,"_download",side_effect=lambda names:pd.concat({s:self.frame for s in names},axis=1))
        self.download=p.start()
        self.addCleanup(p.stop)

    @prices.scoped
    def test_two_hour_cutoff_and_mixed_batch(self):
        self.assertEqual(prices.prepare(["A","A","B"],at("10:30")),["A","B"])
        prices.prepare(["A","C"],at("12:30"))
        self.download.assert_called_with(["C"])
        self.assertEqual(prices.summary(),dict(cached=1,refreshed=1,unavailable=0))
        prices.prepare(["A","C"],at("12:31"))
        self.download.assert_called_with(["A"])
        self.assertEqual(prices.summary()["cached"],1)

    @prices.scoped
    def test_first_completed_bar_and_overlay(self):
        prices.prepare(["A"],at("10:29"))
        self.assertEqual(len(prices.merge("A",None,True)),7)
        prices.prepare(["A"],at("10:30"))
        self.assertEqual(self.download.call_count,2)
        self.assertEqual(prices.merge("A",None,True).index[-1],pd.Timestamp("2026-12-18 09:30"))
        daily=prices.merge("A",None,False)
        self.assertEqual(daily.index[-1],pd.Timestamp("2026-12-17"))
        self.assertEqual(daily.iloc[-1].Volume,3500)
        self.assertEqual(prices.query_daily("A",daily).iloc[-1].Volume,1000)
        self.assertTrue(prices.quote("A")["partial"])

    @prices.scoped
    def test_stale_missing_and_failed_provider(self):
        self.download.side_effect=None
        self.download.return_value=pd.concat({"A":self.prior,"B":self.frame},axis=1)
        self.assertEqual(prices.prepare(["A","B","C"],at("11:30")),["B"])
        self.assertEqual(prices.summary()["unavailable"],2)
        self.download.side_effect=TimeoutError()
        with self.assertLogs(prices.__name__):
            self.assertEqual(prices.prepare(["B"],at("14:00")),[])
        with self.assertRaises(ValueError):prices.quote("B")

    def test_scope_and_workers(self):
        @prices.scoped
        def scan():
            names=prices.prepare(["A","B"],at("10:45"))
            with ThreadPoolExecutor(2) as ex:
                self.assertEqual([f.result()["price"] for f,s in prices.workers(ex,names,prices.quote)],[101,101])
            return {}
        self.assertEqual(scan()["prices"]["refreshed"],2)
        self.assertFalse(prices.active())

    @prices.scoped
    def test_short_session(self):
        self.cal.iloc[-1,1]=at("13:00").tz_convert("UTC")
        self.assertEqual(prices.prepare(["A"],at("13:01")),["A"])
        self.assertEqual(prices.merge("A",None,False).iloc[-1].Volume,2000)

    def test_builder_refresh_before_evaluation(self):
        from contextlib import ExitStack
        from oiapp.scanners import scanner_builder as sb
        from oiapp.services import mrt_bars
        from unittest.mock import MagicMock
        req=MagicMock()
        payload=dict(symbol="A,B",query_text="close[1d] > 100 and ema13[1d] > 90",
                     columns=[{"label":"Last","expr":"close[1d]"}],
                     timeout_sec=30,optimizer="legacy",refresh_prices_and_indicators=True)
        req.get_json.return_value=payload
        raw=pd.DataFrame([[98,100,97,99,1000]]*600,index=pd.bdate_range(end="2026-12-16",periods=600),columns=prices.COLS)
        self.download.side_effect=None
        self.download.return_value=pd.concat({"A":self.frame,"SPY":self.frame},axis=1)
        with ExitStack() as stack:
            for name in ("_ensure_tables","_bulk_preload_daily_history","_enrich_scan_metadata","_enrich_scan_flow","_options_history"):
                stack.enter_context(patch.object(sb,name))
            stack.enter_context(patch.object(sb,"request",req))
            stack.enter_context(patch.object(sb,"jsonify",side_effect=lambda *args,**kw:args[0] if args else kw))
            stack.enter_context(patch.object(sb,"_price_cache_daily_history",return_value=raw))
            stack.enter_context(patch.object(sb,"_prepare_snapshot_cached",side_effect=lambda df,bench,tf,symbol:sb._prepare_snapshot(df,bench,tf)))
            stack.enter_context(patch.object(prices,"datetime")).now.return_value=at("10:30")
            stack.enter_context(patch.object(mrt_bars,"completed",side_effect=lambda df,tf:df))
            result=sb.api_run()
            self.assertEqual(result["refresh"],dict(cached=0,refreshed=2,unavailable=1,ready=1),str(result)[:400])
            self.assertEqual(result["results"][0]["close"],101)
            self.assertEqual(result["errors"][0]["symbol"],"B")
            self.assertFalse(prices.active())
            # A second checked run must fetch again even inside the cache TTL.
            self.assertEqual(sb.api_run()["refresh"]["refreshed"],2)
            self.assertEqual(self.download.call_count,2)
            payload["refresh_prices_and_indicators"]=False
            stack.enter_context(patch.object(sb,"_history",return_value=raw))
            self.assertEqual(sb.api_run()["count"],0)
            self.assertEqual(self.download.call_count,2)


class TestNativeIntraday(TestCase):
    def setUp(self):
        prices._native_cache.clear()
        self.addCleanup(prices._native_cache.clear)
        self.now=at('10:31')
        self.cal=pd.DataFrame({'market_open':[at('09:30')],'market_close':[at('16:00')]},
                              index=pd.to_datetime(['2026-12-18']))
        self.raw=pd.DataFrame([[100,102,99,101,500]]*13,
                              index=pd.date_range(at('09:30'),periods=13,freq='5min'),columns=prices.COLS)
        self.item={'quote':{'observed':self.now.isoformat()}}
        token=prices._active.set({'items':{'SPY':self.item}})
        self.addCleanup(prices._active.reset,token)
        p=patch.object(prices,'schedule_for',return_value=self.cal);p.start();self.addCleanup(p.stop)
        p=patch.object(prices.alert_source_policy,'current',return_value={'refresh_before_run':True});p.start();self.addCleanup(p.stop)

    def test_native_five_minute_fetch_filters_forming_bar_and_reuses_query_item(self):
        with patch.object(prices.yf,'download',return_value=self.raw) as fetch:
            a=prices.native_intraday('SPY','5m');b=prices.native_intraday('SPY','5m')
            self.assertEqual(len(a),12);self.assertEqual(a.index[-1],at('10:25'))
            self.assertEqual(fetch.call_count,1);self.assertEqual(fetch.call_args.kwargs['interval'],'5m')
            a.iloc[-1,0]=1;self.assertNotEqual(a.iloc[-1,0],b.iloc[-1,0])

    def test_native_two_minute_fetch_is_not_derived_from_five_minute_bars(self):
        raw=pd.DataFrame([[100,102,99,101,500]]*31,
                         index=pd.date_range(at('09:30'),periods=31,freq='2min'),columns=prices.COLS)
        with patch.object(prices.yf,'download',return_value=raw) as fetch:
            a=prices.native_intraday('SPY','2m')
            self.assertEqual(len(a),30);self.assertEqual(a.index[-1],at('10:28'))
            self.assertEqual(fetch.call_args.kwargs['interval'],'2m')

    def test_concurrent_benchmark_requests_share_one_native_fetch(self):
        import time
        state=prices._active.get()
        def download(*args,**kwargs):
            time.sleep(.03)
            return self.raw
        def read():
            token=prices._active.set(state)
            try:return prices.native_intraday('SPY','5m')
            finally:prices._active.reset(token)
        with patch.object(prices.yf,'download',side_effect=download) as fetch,ThreadPoolExecutor(max_workers=4) as pool:
            result=list(pool.map(lambda _:read(),range(4)))
            self.assertTrue(all(len(f)==12 for f in result))
            self.assertEqual(fetch.call_count,1)

    def test_another_source_refreshes_even_with_same_completed_native_candle(self):
        with patch.object(prices.yf,'download',return_value=self.raw) as fetch:
            prices.native_intraday('SPY','5m')
            prices._active.get()['items']['SPY']={'quote':{'observed':self.now.isoformat()}}
            a=prices.native_intraday('SPY','5m')
            self.assertEqual(len(a),12);self.assertEqual(fetch.call_count,2)

    def test_failed_forced_native_refresh_cannot_reuse_prior_run(self):
        with patch.object(prices.yf,'download',return_value=self.raw):
            prices.native_intraday('SPY','5m')
        prices._active.get()['items']['SPY']={'quote':{'observed':self.now.isoformat()}}
        with patch.object(prices.yf,'download',side_effect=TimeoutError),self.assertRaises(TimeoutError):
            prices.native_intraday('SPY','5m')
        self.assertNotIn('5m',prices._active.get()['items']['SPY']['native_intraday'])

    def test_next_closed_bucket_refreshes_only_tail_and_merges_prior_history(self):
        with patch.object(prices.yf,'download',return_value=self.raw):
            prices.native_intraday('SPY','5m')
        self.item['quote']['observed']=at('10:36').isoformat()
        tail=self.raw.iloc[:2].copy();tail.index=pd.date_range(at('10:30'),periods=2,freq='5min')
        with patch.object(prices.yf,'download',return_value=tail) as fetch:
            a=prices.native_intraday('SPY','5m')
            self.assertEqual(fetch.call_args.kwargs['period'],'1d')
            self.assertEqual(len(a),13);self.assertEqual(a.index[-1],at('10:30'))

    def test_missing_native_latest_bucket_cannot_fall_back_to_hourly_or_stale_data(self):
        with patch.object(prices.yf,'download',return_value=self.raw.iloc[:-2]),self.assertRaises(ValueError):
            prices.native_intraday('SPY','5m')
        self.assertNotIn('5m',self.item['native_intraday'])

    def test_extended_native_request_uses_explicit_session(self):
        extended=pd.DataFrame({'market_open':[at('04:00')],'market_close':[at('20:00')]},index=self.cal.index)
        self.item['quote']['observed']=at('05:01').isoformat()
        raw=self.raw.iloc[:5].copy();raw.index=pd.date_range(at('04:00'),periods=5,freq='15min')
        with patch.object(prices.alert_source_policy,'current',return_value={'candle_session':'extended'}),patch.object(prices,'_extended_calendar',return_value=extended),patch.object(prices.yf,'download',return_value=raw) as fetch:
            a=prices.native_intraday('SPY','15m')
            self.assertEqual(a.index[-1],at('04:45'));self.assertTrue(fetch.call_args.kwargs['prepost'])

