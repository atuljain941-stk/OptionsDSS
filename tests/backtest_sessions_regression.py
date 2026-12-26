"""Session isolation, exact bars, warmup repair and skipped-context diagnostics."""
import importlib
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import sys
import types
import unittest
from unittest.mock import Mock,patch
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('_session_backtest_fixture',ROOT/'tests/directional_backtest_regression.py')
fx=importlib.util.module_from_spec(spec);spec.loader.exec_module(fx)
engine=fx.engine
hs=importlib.import_module(fx.fx.PKG+'.services.historical_sessions')
ET=fx.ET


def extended(start='2025-09-01',end='2026-01-20'):
    cal=hs.calendar_for(fx.calendar().loc[start:end],'extended')
    idx=[]
    for row in cal.itertuples():idx.extend(pd.date_range(row.market_open,row.market_close,freq='30min',inclusive='left'))
    close=100+2*np.sin(np.arange(len(idx))/17)
    opened=np.r_[close[0],close[:-1]]
    return pd.DataFrame(dict(Open=opened,High=np.maximum(opened,close)+.2,Low=np.minimum(opened,close)-.2,Close=close,Volume=1000),index=pd.DatetimeIndex(idx))


class SessionTests(unittest.TestCase):
    def test_extended_grid_includes_premarket_and_is_anchored_at_four(self):
        cal=hs.calendar_for(fx.calendar().loc['2026-01-05':'2026-01-05'],'extended')
        raw=extended('2026-01-05','2026-01-05')
        for tf,expected in [('1h',16),('2h',8),('4h',4)]:
            f,g=engine.prepare(raw,tf,cal,30)
            self.assertEqual(len(f),expected);self.assertEqual(len(g),expected)
            self.assertEqual(f.index[0].tz_convert(ET).strftime('%H:%M'),'04:00')
            self.assertEqual(f._closed_at.iloc[-1].tz_convert(ET).strftime('%H:%M'),'20:00')
            first=raw.iloc[:int(tf[0])*2]
            self.assertEqual(f.Close.iloc[0],first.Close.iloc[-1])
            self.assertEqual(f.High.iloc[0],first.High.max())

    def test_half_days_holidays_and_dst_use_exchange_dates(self):
        original=fx.calendar();cal=hs.calendar_for(original,'extended')
        self.assertNotIn(pd.Timestamp('2026-12-25'),cal.index)
        self.assertEqual(cal.loc['2026-11-27'].market_close.tz_convert(ET).hour,17)
        self.assertEqual(cal.loc['2026-03-06'].market_open.hour,9)
        self.assertEqual(cal.loc['2026-03-09'].market_open.hour,8)
        self.assertEqual(original.loc['2026-03-09'].market_open.tz_convert(ET).hour,9)

    def test_missing_half_hour_does_not_create_a_complete_four_hour_bar(self):
        raw=extended('2026-01-05','2026-01-05').drop(pd.Timestamp('2026-01-05 06:30',tz=ET))
        cal=hs.calendar_for(fx.calendar().loc['2026-01-05':'2026-01-05'],'extended')
        f,g=engine.prepare(raw,'4h',cal,30)
        self.assertEqual(len(g),4);self.assertEqual(len(f),3)
        self.assertNotIn(pd.Timestamp('2026-01-05 04:00',tz=ET),f.index)

    def test_session_namespaces_cannot_overwrite_or_fall_back_to_each_other(self):
        with tempfile.TemporaryDirectory() as tmp:
            db=str(Path(tmp)/'prices.db');raw=extended('2026-01-05','2026-01-05')
            day=pd.Timestamp('2026-01-05').date()
            hs.store(db,'AMZN','30m',raw,'extended')
            regular=raw.copy();regular[['Open','High','Low','Close']]+=10
            hs.store(db,'AMZN','30m',regular,'regular')
            a=hs.read(db,'AMZN','30m',day,day,'extended');b=hs.read(db,'AMZN','30m',day,day,'regular')
            self.assertEqual(len(a),32);self.assertEqual(b.Close.iloc[0]-a.Close.iloc[0],10)
            before=Path(db).read_bytes();hs.read(db,'AMZN','30m',day,day,'extended')
            self.assertEqual(before,Path(db).read_bytes())
            self.assertTrue(hs.read(db,'AMZN','1h',day,day,'extended').empty)

    def test_context_diagnostics_distinguish_warmup_and_missing_latest(self):
        raw=fx.hourly('2026-01-05','2026-01-06');f,g=engine.prepare(raw,'1h',fx.calendar().loc['2026-01-05':'2026-01-06'],60)
        fake=Mock();at=f._closed_at.iloc[0];issues=[]
        self.assertIsNone(engine.context_at('T',{'1h':f},{'1h':g},{},at,'1h',fake,{'1h':302},issues))
        self.assertEqual(issues[0]['reason'],'insufficient_warmup')
        issues=[];at=f._closed_at.iloc[-1]
        self.assertIsNone(engine.context_at('T',{'1h':f.iloc[:-1]},{'1h':g},{},at,'1h',fake,{'1h':2},issues))
        self.assertEqual(issues[0]['reason'],'missing_latest_completed_bar')

    def test_invalid_session_rejected_and_fetch_defaults_on(self):
        p=dict(start_date='2026-01-05',end_date='2026-01-06')
        self.assertTrue(engine.config(p).fetch_missing)
        self.assertEqual(engine.config({**p,'session':'extended'}).session,'extended')
        with self.assertRaises(ValueError):engine.config({**p,'session':'other'})

    def test_provider_receives_extended_flag_and_forming_base_bars_are_excluded(self):
        raw=extended('2026-01-05','2026-01-05');provider=types.ModuleType(fx.fx.PKG+'.services.yf_session')
        provider.yf=Mock();provider.yf.download.return_value=raw
        with patch.dict(sys.modules,{provider.__name__:provider}),patch.object(hs,'market_now',return_value=pd.Timestamp('2026-01-05 10:15',tz=ET)),patch.object(importlib.import_module(fx.fx.PKG+'.services.mrt_bars'),'schedule_for',fx.calendar):
            got,info=hs.download('T','30m',pd.Timestamp('2026-01-05').date(),pd.Timestamp('2026-01-05').date(),'extended')
        self.assertTrue(provider.yf.download.call_args.kwargs['prepost'])
        self.assertEqual(provider.yf.download.call_args.kwargs['interval'],'30m')
        self.assertEqual(got.index[-1].tz_convert(ET).strftime('%H:%M'),'09:30')

    def test_shortened_regular_last_hour_is_completed_at_four_not_four_thirty(self):
        raw=extended('2026-01-05','2026-01-05').loc[[pd.Timestamp('2026-01-05 15:30',tz=ET)]]
        provider=types.ModuleType(fx.fx.PKG+'.services.yf_session');provider.yf=Mock();provider.yf.download.return_value=raw
        with patch.dict(sys.modules,{provider.__name__:provider}),patch.object(hs,'market_now',return_value=pd.Timestamp('2026-01-05 16:05',tz=ET)),patch.object(importlib.import_module(fx.fx.PKG+'.services.mrt_bars'),'schedule_for',fx.calendar):
            got,_=hs.download('T','1h',pd.Timestamp('2026-01-05').date(),pd.Timestamp('2026-01-05').date(),'regular')
        self.assertEqual(len(got),1);self.assertFalse(provider.yf.download.call_args.kwargs['prepost'])

    def test_real_loader_uses_extended_namespace_and_persists_only_explicit_fill(self):
        config=types.ModuleType(fx.fx.PKG+'.config');store=types.ModuleType(fx.fx.PKG+'.scanners.sqlite_store')
        day=pd.Timestamp('2026-01-05').date();raw=extended('2026-01-05','2026-01-05')
        with tempfile.TemporaryDirectory() as tmp:
            config.DB_PATH=str(Path(tmp)/'app.db');store.DEFAULT_SQLITE_MARKET_DB=str(Path(tmp)/'missing.db')
            with sqlite3.connect(config.DB_PATH) as con:
                con.execute('CREATE TABLE intraday_price_cache(symbol TEXT,ts TEXT,open REAL,high REAL,low REAL,close REAL,volume REAL)')
                con.execute("INSERT INTO intraday_price_cache VALUES('T','2026-01-05 09:30:00',200,202,199,201,1000)")
            with patch.dict(sys.modules,{config.__name__:config,store.__name__:store}),patch.object(hs,'download',return_value=(raw,{'provider':'fixture'})) as fetch:
                f,_=engine.load_history('T','30m',day,day,False,session='extended')
                self.assertTrue(f.empty);fetch.assert_not_called()
                f,_=engine.load_history('T','30m',day,day,True,session='extended');self.assertEqual(len(f),32)
                cached,_=engine.load_history('T','30m',day,day,False,session='extended');self.assertEqual(len(cached),32)
                regular,_=engine.load_history('T','1h',day,day,False,session='regular');self.assertEqual(regular.Close.iloc[0],201)
                self.assertEqual(fetch.call_count,1)


@unittest.skipUnless(importlib.util.find_spec('flask'),'Scanner integration runs in CI')
class IntegrationTests(fx.IntegrationTests):
    # Parent regressions also run with the new loader/session interface.
    def test_hourly_query_has_no_daily_dependency_or_daily_warmup(self):
        c,q,root,syms,tfs=self.engine.resolve(self.payload)
        self.assertEqual(tfs,('1h',))
        def load(symbol,interval,start,end,fetch,session='regular'):
            self.assertEqual(interval,'1h')
            return self.h,{'source':'hourly only'}
        r=self.engine.run(self.payload,loader=load)
        self.assertFalse(r['errors']);self.assertEqual(r['skipped_contexts'],0);self.assertTrue(r['trades'])
        _,_,root,_,tfs=self.engine.resolve({**self.payload,'query_text':'CrossAbove(ema13,ema50) AND close[1d]>0'})
        req=self.engine.warmup_requirements(root,self.sb,'1h')
        self.assertEqual(req['1d'],2);self.assertEqual(req['1h'],302)

    def test_extended_ema_uses_full_extended_warmup_and_actual_candle_close(self):
        h=extended();calls=[]
        def load(symbol,interval,start,end,fetch,session='regular'):
            calls.append((interval,fetch,session));return h,{'source':'ETH fixture'}
        payload={**self.payload,'session':'extended'}
        r=self.engine.run(payload,loader=load)
        cal=hs.calendar_for(fx.calendar(),'extended');bars,_=engine.prepare(h,'1h',cal,30)
        fast=bars.Close.ewm(span=13,adjust=False).mean();slow=bars.Close.ewm(span=50,adjust=False).mean()
        matches=bars.loc[(fast>slow)&(fast.shift()<=slow.shift())]
        matches=matches.loc[(matches._closed_at.dt.tz_convert(ET).dt.date>=pd.Timestamp('2026-01-05').date())&(matches._closed_at.dt.tz_convert(ET).dt.date<=pd.Timestamp('2026-01-09').date())]
        self.assertFalse(r['errors']);self.assertEqual(len(r['trades']),len(matches));self.assertGreater(len(matches),0)
        self.assertEqual(calls,[('30m',False,'extended')])
        for trade,(at,bar) in zip(r['trades'],matches.iterrows()):
            self.assertEqual(trade['entry_time'],bar._closed_at.tz_convert(ET).isoformat())
            self.assertAlmostEqual(trade['entry_price'],bar.Close)
            self.assertAlmostEqual(trade['ema13'],fast.loc[at]);self.assertAlmostEqual(trade['ema50'],slow.loc[at])

    def test_history_fill_repairs_warmup_once_per_interval_before_replay(self):
        calls=[]
        def load(symbol,interval,start,end,fetch,session='regular'):
            calls.append(fetch);return (self.h if fetch else self.h.loc['2026-01-05':]),{'source':'fixture'}
        r=self.engine.run({**self.payload,'fetch_missing':True},loader=load)
        self.assertEqual(calls,[False,True]);self.assertFalse(r['errors']);self.assertEqual(r['skipped_contexts'],0)
        self.assertTrue(r['coverage'][0]['sources'][0]['fetch_attempted'])

    def test_complete_cache_does_not_fetch_unneeded_holding_buffer(self):
        calls=[]
        def load(symbol,interval,start,end,fetch,session='regular'):
            calls.append((fetch,start,end));return self.h,{'source':'complete cache'}
        r=self.engine.run({**self.payload,'fetch_missing':True},loader=load)
        self.assertFalse(r['errors']);self.assertTrue(r['trades'])
        self.assertEqual(len(calls),1);self.assertFalse(calls[0][0])
        self.assertLess(calls[0][2],pd.Timestamp('2026-01-15').date())

    def test_unrepaired_warmup_is_explained_and_never_becomes_a_delayed_signal(self):
        h=self.h.loc['2026-01-05':'2026-01-09']
        def load(*args,**kw):return h,{'source':'short cache','error':'Provider unavailable'}
        r=self.engine.run({**self.payload,'fetch_missing':True},loader=load)
        self.assertFalse(r['trades']);self.assertGreater(r['skipped_contexts'],0)
        self.assertIn('1h: insufficient_warmup',r['skipped_by_reason'])
        self.assertEqual(r['skipped_samples'][0]['required_bars'],302)

    def test_session_indicator_cache_is_prepared_without_touching_regular_values(self):
        service=self.fixture.module('services.historical_sessions');h=extended()
        with tempfile.TemporaryDirectory() as tmp:
            db=str(Path(tmp)/'data.db');service.store(db,'T','30m',h,'extended')
            with patch.object(self.fixture.module('services.mrt_bars'),'schedule_for',fx.calendar):
                values=service.prepare_indicators(db,'T','extended',pd.Timestamp('2025-09-01').date(),pd.Timestamp('2026-01-20').date())
            self.assertEqual(set(values),{'1h','2h','4h'});self.assertIsNotNone(values['4h']['ema50'])
            with sqlite3.connect(db) as con:
                self.assertEqual(con.execute('SELECT DISTINCT session FROM historical_session_indicators').fetchall(),[('extended',)])

    def test_multitimeframe_fill_is_once_and_rebuilds_every_affected_timeframe(self):
        h=extended();calls=[]
        def load(symbol,interval,start,end,fetch,session='regular'):
            calls.append((interval,fetch))
            return h if fetch else h.loc['2025-12-01':],{'source':'fixture'}
        r=self.engine.run({**self.payload,'session':'extended','fetch_missing':True,'query_text':'ema13>ema50 AND ema50("4h")>0'},loader=load)
        self.assertEqual(calls,[('30m',False),('30m',True)])
        self.assertFalse(r['errors']);self.assertEqual(r['skipped_contexts'],0)
        self.assertEqual({s['timeframe'] for s in r['coverage'][0]['sources']},{'1h','4h'})

    def test_price_action_helpers_reuse_the_exact_historical_session_grid(self):
        h=extended('2026-01-05','2026-01-05');cal=hs.calendar_for(fx.calendar().loc['2026-01-05':'2026-01-05'],'extended')
        f,g=engine.prepare(h,'1h',cal,30);at=pd.Timestamp('2026-01-05 08:00',tz=ET)
        ctx=dict(_historical_candles={'1h':f},_historical_grids={'1h':g},_price_action_asof=at)
        bars,grid,status=self.fixture.module('services.mother_range').completed_bars(ctx,'1h',at)
        self.assertEqual(len(bars),4);self.assertEqual(status,'OK');self.assertTrue(grid.index.equals(g.index))
        bars,status=self.fixture.module('services.price_action_patterns').completed_frame(ctx,'1h')
        self.assertEqual(len(bars),4);self.assertEqual(bars._closed_at.iloc[-1],at)


if __name__=='__main__':unittest.main()
