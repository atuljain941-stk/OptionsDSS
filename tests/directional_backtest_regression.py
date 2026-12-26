"""Candle-close replay and separate terminal/path scores, without market IO."""
import importlib
import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('_directional_fixture',ROOT/'tests/mother_range_regression.py')
fx=importlib.util.module_from_spec(spec);spec.loader.exec_module(fx)
engine=importlib.import_module(fx.PKG+'.services.directional_backtest')
ET='America/New_York'


def calendar(*args):
    days=pd.bdate_range('2025-01-01','2027-12-31').difference(pd.to_datetime(['2026-01-01','2026-01-19','2026-04-03','2026-11-26','2026-12-25']))
    return pd.DataFrame(dict(market_open=[(d+pd.Timedelta(hours=9,minutes=30)).tz_localize(ET).tz_convert('UTC') for d in days],
                             market_close=[(d+pd.Timedelta(hours=13 if str(d.date()) in ('2026-11-27','2026-12-24') else 16)).tz_localize(ET).tz_convert('UTC') for d in days]),index=days)


def daily(rows=None):
    return pd.DataFrame(rows or [(100,200,1,100,100),(100,102,99,101,100),(101,103,100.5,102,100)],
                        columns=engine.COLS,index=pd.to_datetime(['2026-01-05','2026-01-06','2026-01-07']),dtype=float)


def cfg(**kw):
    base=dict(start=pd.Timestamp('2026-01-05').date(),end=pd.Timestamp('2026-01-05').date(),entry_tf='1d',holding_days=2)
    base.update(kw);return engine.Config(**base)


def hourly(start='2025-09-01',end='2026-01-20'):
    index=[]
    for row in calendar().loc[start:end].itertuples():index.extend(pd.date_range(row.market_open,row.market_close,freq='h',inclusive='left'))
    close=100+np.sin(np.arange(len(index))/10)
    opened=np.r_[close[0],close[:-1]]
    return pd.DataFrame(dict(Open=opened,High=np.maximum(opened,close)+.2,Low=np.minimum(opened,close)-.2,Close=close,Volume=1000),index=pd.DatetimeIndex(index))


class OutcomeTests(unittest.TestCase):
    def score(self,f=None,c=None):
        cal=calendar();p,g=engine.prepare(f if f is not None else daily(),'1d',cal)
        return engine.score_trade('TEST',0,p,g,c or cfg(),cal)

    def test_terminal_win_can_fail_wick_survival_but_pass_close_survival(self):
        r=self.score();self.assertTrue(r['ending_success']);self.assertTrue(r['stayed_close']);self.assertFalse(r['stayed_wick'])
        self.assertEqual(r['status'],'complete');self.assertAlmostEqual(r['return_pct'],2)
        self.assertAlmostEqual(r['mfe_pct'],3);self.assertAlmostEqual(r['mae_pct'],-1)
        w=self.score(c=cfg(path_mode='wick'))
        self.assertFalse(w['stayed_favorable']);self.assertIn('2026-01-06',w['first_breach_start'])
        self.assertIn('16:00:00',w['first_breach_end'])

    def test_entry_candle_past_wicks_do_not_count(self):
        f=daily();f.loc['2026-01-06',['Open','Low']]=[100.2,100.1]
        r=self.score(f,cfg(path_mode='wick'));self.assertTrue(r['stayed_favorable'])
        self.assertGreater(r['mae_pct'],-1)

    def test_close_breach_then_recovery_is_ending_win_path_loss(self):
        f=daily();f.loc['2026-01-06',['Open','High','Low','Close']]=[100,101,98,99]
        r=self.score(f);self.assertTrue(r['ending_success']);self.assertFalse(r['stayed_favorable'])
        self.assertIn('2026-01-06',r['first_breach_end'])

    def test_bearish_is_exact_directional_mirror(self):
        f=daily();original=f.copy()
        f.Open=200-original.Open;f.Close=200-original.Close;f.High=200-original.Low;f.Low=200-original.High
        f.loc['2026-01-05','Low']=1
        r=self.score(f,cfg(direction='bearish'))
        self.assertTrue(r['ending_success']);self.assertTrue(r['stayed_close']);self.assertFalse(r['stayed_wick'])
        self.assertAlmostEqual(r['directional_return_pct'],2);self.assertAlmostEqual(r['return_pct'],-2)

    def test_flat_is_not_a_terminal_win_and_touch_policy_only_changes_path(self):
        f=daily();f.loc['2026-01-07',['Low','Close']]=[99.9,100]
        a=self.score(f);b=self.score(f,cfg(touches_allowed=False))
        self.assertFalse(a['ending_success']);self.assertEqual(a['ending_state'],'flat')
        self.assertTrue(a['stayed_close']);self.assertFalse(b['stayed_close'])

    def test_missing_exact_exit_cannot_roll_to_a_later_observed_price(self):
        f=daily().drop(pd.Timestamp('2026-01-07'))
        f.loc[pd.Timestamp('2026-01-08')]=[102,104,101,103,100]
        r=self.score(f);self.assertEqual(r['status'],'incomplete_horizon');self.assertIsNone(r['ending_success'])

    def test_missing_path_can_have_known_terminal_but_unknown_survival(self):
        f=daily().drop(pd.Timestamp('2026-01-06'))
        r=self.score(f);self.assertTrue(r['ending_success']);self.assertIsNone(r['stayed_favorable'])
        self.assertEqual(r['missing_path_bars'],1);self.assertEqual(r['status'],'incomplete_path')
        s=engine.summary([r]);self.assertEqual(s['ending_known'],1);self.assertEqual(s['stayed_known'],0)
        self.assertIsNone(s['stayed_win_pct'])

    def test_holding_units_preserve_eastern_clock_across_dst(self):
        at=pd.Timestamp('2026-03-06 10:30',tz=ET)
        a=engine.maturity(at,cfg(holding_days=5,day_mode='calendar'),calendar()).tz_convert(ET)
        b=engine.maturity(at,cfg(holding_days=5,day_mode='trading'),calendar()).tz_convert(ET)
        self.assertEqual(str(a),'2026-03-11 10:30:00-04:00');self.assertEqual(str(b),'2026-03-13 10:30:00-04:00')

    def test_holiday_target_rolls_to_first_expected_completed_bar(self):
        c=cfg(entry_tf='1h',holding_days=5)
        h=hourly('2026-01-13','2026-01-21');p,g=engine.prepare(h,'1h',calendar(),60)
        r=engine.score_trade('T',0,p,g,c,calendar())
        self.assertIn('2026-01-18',r['target_time']);self.assertIn('2026-01-20T10:30',r['expected_exit_time'])

    def test_early_close_maturity_clamps_to_actual_session_end(self):
        at=pd.Timestamp('2026-11-25 15:30',tz=ET)
        m=engine.maturity(at,cfg(holding_days=2),calendar()).tz_convert(ET)
        self.assertEqual(str(m),'2026-11-27 13:00:00-05:00')

    def test_session_anchored_two_and_four_hour_buckets_and_missing_constituents(self):
        raw=hourly('2026-01-05','2026-01-05')
        p,g=engine.prepare(raw,'2h',calendar(),60)
        self.assertEqual(list(p._closed_at.dt.tz_convert(ET).dt.strftime('%H:%M')),['11:30','13:30','15:30','16:00'])
        p,g=engine.prepare(raw,'4h',calendar(),60)
        self.assertEqual(list(p._closed_at.dt.tz_convert(ET).dt.strftime('%H:%M')),['13:30','16:00'])
        raw=raw.drop(raw.index[1]);p,g=engine.prepare(raw,'2h',calendar(),60)
        self.assertEqual(len(p),3);self.assertEqual(len(g.loc[g.end.dt.date==pd.Timestamp('2026-01-05').date()]),4)

    def test_current_incomplete_week_is_not_promoted_to_completed_history(self):
        raw=hourly('2025-12-29','2026-01-07');raw.index=raw.index.tz_convert(ET)
        d=raw.groupby(raw.index.tz_localize(None).normalize()).agg(dict(zip(engine.COLS,['first','max','min','last','sum'])))
        p,g=engine.prepare(d,'1w',calendar())
        self.assertEqual(len(p),1)

    def test_duplicate_bad_candles_and_invalid_parameters(self):
        with self.assertRaises(ValueError):engine.frame(pd.concat([daily(),daily().tail(1)]))
        f=daily();f.loc['2026-01-06','High']=1
        self.assertEqual(len(engine.frame(f)),2)
        for extra in [dict(direction='auto'),dict(holding_days=0),dict(day_mode='DTE'),dict(entry_timeframe='7m'),dict(fetch_missing='true')]:
            with self.subTest(extra=extra),self.assertRaises(ValueError):engine.config(dict(start_date='2026-01-01',end_date='2026-04-01',**extra))

    def test_read_only_local_cache_timestamp_preservation(self):
        with tempfile.TemporaryDirectory() as directory:
            db=Path(directory)/'cache.db'
            with sqlite3.connect(db) as con:
                con.execute('CREATE TABLE intraday_price_cache(symbol TEXT,ts TEXT,open REAL,high REAL,low REAL,close REAL,volume REAL)')
                con.execute('INSERT INTO intraday_price_cache VALUES(?,?,?,?,?,?,?)',('SPY','2026-01-05 09:30:00',100,102,99,101,100))
            before=db.read_bytes()
            raw=engine.read_sql(db,'intraday_price_cache','SPY',pd.Timestamp('2026-01-05').date(),pd.Timestamp('2026-01-06').date())
            f=engine.frame(raw,True)
            self.assertEqual(f.index[0],pd.Timestamp('2026-01-05 09:30',tz=ET))
            self.assertEqual(before,db.read_bytes())


@unittest.skipUnless(importlib.util.find_spec('flask'),'Production scanner dependencies run in CI')
class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec=importlib.util.spec_from_file_location('_dbt_scanner_fixture',ROOT/'tests/mtf_sweep_cisd_regression.py')
        fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
        cls.sb=fixture.builder();cls.engine=fixture.module('services.directional_backtest');cls.fixture=fixture

    def setUp(self):
        self.h=hourly();d=self.h.copy();d.index=d.index.tz_convert(ET).tz_localize(None).normalize()
        self.d=d.groupby(level=0).agg(dict(zip(engine.COLS,['first','max','min','last','sum'])))
        self.payload=dict(query_text='CrossAbove(ema13, ema50)',symbol='T',start_date='2026-01-05',end_date='2026-01-09',entry_timeframe='1h',direction='bullish',holding_days=2,fetch_missing=False)
        p=patch.object(self.engine,'schedule_for',calendar);p.start();self.addCleanup(p.stop)
        p=patch.object(self.engine,'market_now',return_value=pd.Timestamp('2026-01-21 16:01',tz=ET));p.start();self.addCleanup(p.stop)

    def loader(self,symbol,interval,start,end,fetch,session='regular'):
        self.assertFalse(fetch)
        return (self.d if interval=='1d' else self.h),{'source':'Synthetic historical fixture','error':None}

    def test_hourly_crosses_use_that_bar_close_not_daily_entry_and_compute_only_query_emas(self):
        with patch.object(self.sb,'_ema',wraps=self.sb._ema) as ema:
            r=self.engine.run(self.payload,loader=self.loader)
            self.assertEqual(ema.call_count,2)
        fast=self.h.Close.ewm(span=13,adjust=False).mean();slow=self.h.Close.ewm(span=50,adjust=False).mean()
        expected=self.h.loc[(fast>slow)&(fast.shift()<=slow.shift())]
        expected=expected.loc[(expected.index>=pd.Timestamp('2026-01-05',tz=ET))&(expected.index<pd.Timestamp('2026-01-10',tz=ET))]
        self.assertEqual(len(r['trades']),len(expected));self.assertGreater(len(expected),0)
        for t,(_,bar) in zip(r['trades'],expected.iterrows()):self.assertAlmostEqual(t['entry_price'],bar.Close)
        self.assertTrue(any('16:00:00' not in t['entry_time'] for t in r['trades']))

    def test_no_future_prices_in_daily_context_or_replayed_crosses(self):
        a=self.engine.run(self.payload,loader=self.loader)
        future=self.h.index>pd.Timestamp('2026-01-09 16:00',tz=ET)
        self.h.loc[future,['Open','High','Low','Close']]*=1.1
        b=self.engine.run(self.payload,loader=self.loader)
        self.assertEqual([(t['entry_time'],t['entry_price']) for t in a['trades']],[(t['entry_time'],t['entry_price']) for t in b['trades']])

    def test_scanner_selection_symbols_or_watchlist_and_no_direction_inference(self):
        with patch.object(self.sb,'_scanner_query_text',return_value='CrossBelow(ema13,ema50)'),patch.object(self.sb,'_watchlist_symbols',return_value=['T','T','Q']):
            p={**self.payload,'query_text':'','scanner_name':'Saved','symbol':''}
            p['watchlist_id']=1;c,q,root,symbols,tfs=self.engine.resolve(p)
            self.assertEqual(symbols,['T','Q']);self.assertEqual(c.direction,'bullish');self.assertIn('CrossBelow',q)
        _,_,_,symbols,_=self.engine.resolve({**self.payload,'symbol':' spy,QQQ,spy '})
        self.assertEqual(symbols,['SPY','QQQ'])
        for q in ['OI()>0','EarningsDays()>3']:
            with self.assertRaises(ValueError):self.engine.resolve({**self.payload,'query_text':q})

    def test_missing_future_is_incomplete_and_does_not_enter_win_denominator(self):
        self.payload['holding_days']=30
        r=self.engine.run(self.payload,loader=self.loader)
        self.assertGreater(r['summary']['signals'],0);self.assertEqual(r['summary']['ending_known'],0)
        self.assertEqual(r['summary']['stayed_known'],0)

    def test_http_start_status_cancel_and_validation(self):
        from flask import Flask
        module=self.fixture.module('scanners.backtest')
        app=Flask(__name__);app.register_blueprint(module.backtest_bp);client=app.test_client()
        with patch.object(self.engine,'start_job',return_value='fixture-job'):
            r=client.post('/backtest/api/directional/run',json=self.payload)
            self.assertEqual(r.status_code,202);self.assertEqual(r.get_json()['job_id'],'fixture-job')
        self.assertEqual(client.post('/backtest/api/directional/run',json=[]).status_code,400)
        with patch.object(self.engine,'start_job',side_effect=ValueError('Invalid query')):
            self.assertEqual(client.post('/backtest/api/directional/run',json=self.payload).status_code,400)
        with patch.object(self.engine,'start_job',side_effect=RuntimeError('Busy')):
            self.assertEqual(client.post('/backtest/api/directional/run',json=self.payload).status_code,409)
        with patch.object(self.engine,'job_status',return_value=None):
            self.assertEqual(client.get('/backtest/api/directional/jobs/missing').status_code,404)
        with patch.object(self.engine,'job_status',return_value={'id':'fixture-job','status':'cancelling'}) as status:
            self.assertEqual(client.post('/backtest/api/directional/jobs/fixture-job/cancel').status_code,200)
            status.assert_called_once_with('fixture-job',cancel=True)

    def test_single_manual_job_rejects_duplicate_and_can_cancel(self):
        entered=threading.Event()
        def work(payload,progress,cancel,**kw):
            entered.set()
            while not cancel():time.sleep(.005)
            raise InterruptedError('Backtest cancelled')
        with self.engine._job_lock:self.engine._jobs.clear()
        with patch.object(self.engine,'run',side_effect=work):
            key=self.engine.start_job(self.payload)
            self.assertTrue(entered.wait(3))
            with self.assertRaises(RuntimeError):self.engine.start_job(self.payload)
            self.engine.job_status(key,cancel=True)
            limit=time.monotonic()+3
            while self.engine.job_status(key)['status']!='cancelled' and time.monotonic()<limit:time.sleep(.01)
            self.assertEqual(self.engine.job_status(key)['status'],'cancelled')
            self.assertNotIn('cancel',self.engine.job_status(key))
        self.engine._executor.shutdown(wait=True);self.engine._executor=None
        with self.engine._job_lock:self.engine._jobs.clear()


if __name__=='__main__':unittest.main()
