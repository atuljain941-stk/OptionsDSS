"""Deterministic data correctness regressions; no real feed, OTP or order calls."""
import importlib
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
PKG='_data_quality_regression'
pkg=types.ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg
config=types.ModuleType(PKG+'.config');config.DB_PATH=':memory:';config._SQLITE_CONNECT=sqlite3.connect;sys.modules[config.__name__]=config
# Optional network adapters are not required to test their pure consumers.
if importlib.util.find_spec('yfinance') is None:
    sys.modules['yfinance']=types.ModuleType('yfinance')
ac=types.ModuleType(PKG+'.services.analytics_cache');ac.read=lambda *a:{};ac.source_version=lambda *a:0;ac.write=lambda *a:None
sys.modules[ac.__name__]=ac
def module(name):return importlib.import_module(PKG+'.'+name)
clock=module('services.market_clock');models=module('services.option_models')
gex=module('services.gex_engine');observations=module('services.option_observations')
daily=module('services.daily_expiry_access');stats=module('services.research_stats')
spy=module('scanners.spy_strategies');analysis=module('scanners.gex_analysis')
tracker=module('services.gex_trend_tracker');backtest=module('scanners.intraday_gex_backtest')
opportunity=module('services.delta_opportunity');confluence=module('services.delta_flow_confluence')
NOW=datetime(2026,12,18,20,0,tzinfo=timezone.utc)


class ModelTests(unittest.TestCase):
    def chain(self):
        return [dict(type='call',strike=100,oi=100,iv=.2),dict(type='put',strike=100,oi=40,iv=.2)]

    def test_known_atm_one_year_gamma_exposure_units(self):
        result=gex.compute(self.chain(),100,365)
        # Normal density at d1=.1, divided by S*sigma*sqrt(T).
        gamma=0.3969525474770118/20
        self.assertAlmostEqual(result['total_gex'],gamma*60*100*100**2*.01,places=2)
        self.assertAlmostEqual(result['gross_gex'],gamma*140*100*100**2*.01,places=2)
        self.assertAlmostEqual(result['gex_ratio'],60/140,places=4)

    def test_saved_gamma_cannot_override_current_model(self):
        baseline=gex.compute(self.chain(),100,1)
        changed=[dict(r,gamma=.99) for r in self.chain()]
        self.assertEqual(gex.compute(changed,100,1)['total_gex'],baseline['total_gex'])

    def test_decimal_iv_above_three_is_not_misread_as_percent(self):
        self.assertEqual(gex.iv_percent({'iv':3.5}),350)
        self.assertEqual(spy._row_iv_pct({'iv':3.5},20),350)
        self.assertEqual(gex.iv_percent({'iv_pct':3.5}),3.5)

    def test_atm_fallback_prefers_observed_strike_and_oi_weight(self):
        rows=[dict(type='call',strike=100,oi=3,iv=.2),dict(type='put',strike=100,oi=1,iv=.4),dict(type='call',strike=120,oi=100,iv=.8)]
        self.assertEqual(gex.atm_iv(rows,101),25)

    def test_missing_iv_does_not_silently_become_sixteen_percent(self):
        row=[dict(type='call',strike=100,oi=100)]
        result=gex.compute(row,100,1)
        self.assertEqual(result['model_quality'],'UNAVAILABLE')
        self.assertEqual(result['total_gex'],0)
        proxy=gex.compute(row,100,1,20)
        self.assertEqual(proxy['model_quality'],'IV_PROXY')

    def test_max_pain_uses_oi_even_when_strike_iv_is_unavailable(self):
        rows=[dict(type='call',strike=100,oi=100),dict(type='put',strike=110,oi=200,iv=.2)]
        result=gex.compute(rows,105,1)
        self.assertEqual(result['max_pain'],110)

    def test_fractional_expiry_has_no_one_day_floor(self):
        late=gex.compute(self.chain(),100,.01)
        full=gex.compute(self.chain(),100,1)
        self.assertGreater(late['gross_gex'],9.9*full['gross_gex'])

    def test_expired_contract_has_no_gamma_or_invented_flip(self):
        result=gex.compute(self.chain(),100,0)
        self.assertEqual(result['gross_gex'],0)
        self.assertIsNone(result['gamma_flip'])
        self.assertIsNone(result['pin_strike'])

    def test_balanced_curve_has_no_identifiable_flip(self):
        rows=[dict(type=t,strike=100,oi=100,iv=.2) for t in ('call','put')]
        result=gex.compute(rows,100,1)
        self.assertIsNone(result['gamma_flip'])
        self.assertEqual(result['regime'],'BALANCED_GAMMA')

    def test_flip_is_a_real_sign_change(self):
        rows=[dict(type='call',strike=98,oi=100,iv=.2),dict(type='put',strike=102,oi=120,iv=.2)]
        result=gex.compute(rows,100,5)
        root=result['gamma_flip'];self.assertIsNotNone(root)
        prepared,_,_=gex.prepare(rows,5)
        self.assertLess(gex.at_price(prepared,root-.02)*gex.at_price(prepared,root+.02),0)

    def test_wrapper_and_hypothetical_price_use_same_model(self):
        rows=self.chain()
        self.assertEqual(spy._compute_gex(rows,100,1,20),gex.compute(rows,100,1,20))
        self.assertAlmostEqual(spy._gex_at_price(rows,100,1,20),gex.compute(rows,100,1,20)['total_gex'],places=2)

    def test_negative_missing_and_nonfinite_oi_are_rejected(self):
        for value in (-1,None,float('nan')):
            result=gex.compute([dict(type='call',strike=100,oi=value,iv=.2)],100,1)
            self.assertEqual(result['total_gex'],0)
            self.assertEqual(result['skipped_contracts'],1)

    def test_input_hash_is_reproducible_and_changes_with_inputs(self):
        a=gex.compute(self.chain(),100,1)
        self.assertEqual(a['input_hash'],gex.compute(self.chain(),100,1)['input_hash'])
        self.assertNotEqual(a['input_hash'],gex.compute(self.chain(),101,1)['input_hash'])

    def test_each_expiry_uses_its_own_remaining_time(self):
        rows=[dict(type='call',strike=100,oi=100,iv=.2,expiration=e) for e in ('2026-12-18','2026-12-21')]
        combined=gex.compute(rows,100,asof=NOW)
        expected=sum(gex.compute([r],100,asof=NOW)['total_gex'] for r in rows)
        self.assertAlmostEqual(combined['total_gex'],expected,places=1)

    def test_et_date_is_independent_of_gulf_and_india_rollover(self):
        india=datetime.fromisoformat('2026-12-19T01:30:00+05:30')
        self.assertEqual(clock.market_today(india).isoformat(),'2026-12-18')
        self.assertEqual(clock.market_today(datetime.fromisoformat('2026-12-18T01:00:00+04:00')).isoformat(),'2026-12-17')
        with self.assertRaises(ValueError):clock.market_today(datetime(2026,12,18))

    def test_early_close_and_holiday(self):
        before=datetime.fromisoformat('2026-11-27T12:30:00-05:00')
        self.assertAlmostEqual(models.equity_days_remaining('2026-11-27',before),30/1440)
        self.assertIsNone(clock.session_bounds('2026-11-26'))

    def test_plan_never_fabricates_missing_gamma_flip(self):
        result=spy._build_trade_plan(100,{'gamma_flip':None,'pin_strike':100}, {'support':99,'resistance':101},{},1,1)
        self.assertIsNone(result['key']['gamma_flip'])
        self.assertEqual(result['primary'],{})
        self.assertNotIn('GAMMA FLIP',[r['label'] for r in result['levels']])


class ObservationFixture(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=str(Path(self.temp.name)/'test.db')
        with sqlite3.connect(self.path) as c:
            c.execute('CREATE TABLE options(symbol TEXT,expiration TEXT,type TEXT,strike REAL,oi INT,volume INT,iv REAL,gamma REAL,underlying REAL,date TEXT,fetch_ts TEXT,data_source TEXT)')
        observations.initialize(self.path)

    def add(self,expiry='2026-12-18',side='call',oi=100,day='2026-12-18',stamp='2026-12-18 10:00:00',source='tastytrade',iv=.2,strike=100):
        with sqlite3.connect(self.path) as c:c.execute('INSERT INTO options VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',('ABC',expiry,side,strike,oi,10,iv,.1,100,day,stamp,source))

    def rows(self):
        with sqlite3.connect(self.path) as c:
            c.row_factory=sqlite3.Row
            return daily.raw_daily_expiry_rows(c,'ABC','2026-12-18')


class ObservationTests(ObservationFixture):
    def test_tastytrade_source_preferred_over_later_legacy_without_sum(self):
        self.add(oi=100);self.add(oi=500,source='yf',stamp='2026-12-18T15:00:00')
        rows=self.rows();self.assertEqual(rows[0]['oi'],100)
        self.assertEqual(rows[0]['iv'],.2)

    def test_mixed_timestamp_formats_are_ordered_chronologically(self):
        self.add(oi=100,stamp='2026-12-18T09:00:00');self.add(oi=70,stamp='2026-12-18 15:00:00')
        self.assertEqual(self.rows()[0]['oi'],70)

    def test_offset_and_legacy_et_captures_share_a_time_basis(self):
        self.add(oi=100,stamp='2026-12-18T14:00:00-05:00')
        self.add(oi=70,stamp='2026-12-18 15:00:00')
        self.assertEqual(self.rows()[0]['oi'],70)
        for legacy,aware in [('2026-07-01 15:00:00','2026-07-01T15:00:00-04:00'),('2026-12-18 15:00:00','2026-12-18T15:00:00-05:00')]:
            with sqlite3.connect(self.path) as c:
                row=c.execute(f'SELECT {clock.sqlite_epoch()} FROM (SELECT ? AS fetch_ts)',(legacy,)).fetchone()
                expected=c.execute('SELECT julianday(?)',(aware,)).fetchone()[0]
                self.assertAlmostEqual(row[0],expected)

    def test_oi_decreases_and_zero_do_not_resurrect_old_oi(self):
        self.add(oi=100);self.add(oi=0,stamp='2026-12-18T11:00:00')
        self.assertEqual(self.rows()[0]['oi'],0)
        with sqlite3.connect(self.path) as c:self.assertEqual(c.execute('SELECT oi FROM options_daily_latest').fetchone()[0],0)

    def test_identical_adjacent_day_is_zero_not_older_nonzero_change(self):
        self.add(oi=70,day='2026-12-16',stamp='2026-12-16T11:00:00')
        self.add(oi=100,day='2026-12-17',stamp='2026-12-17T11:00:00');self.add(oi=100)
        row=self.rows()[0]
        self.assertEqual(row['oi_change'],0);self.assertEqual(row['prev_date'],'2026-12-17')

    def test_all_expirations_survive_different_capture_seconds(self):
        self.add(expiry='2026-12-18',stamp='2026-12-18T10:00:01')
        self.add(expiry='2026-12-21',stamp='2026-12-18 10:00:05')
        with patch.object(analysis,'DB_PATH',self.path):
            rows=analysis._saved_rows('ABC',analysis._latest_stamp('ABC'),'all')
        self.assertEqual({r['expiration'] for r in rows},{'2026-12-18','2026-12-21'})

    def test_asof_daily_read_cannot_see_a_later_day(self):
        self.add(day='2026-12-17',oi=70,stamp='2026-12-17T10:00:00');self.add()
        with sqlite3.connect(self.path) as c:rows=observations.latest_rows(c,'ABC',day='2026-12-17')
        self.assertEqual(rows[0]['oi'],70)

    def test_missing_prior_contract_does_not_claim_a_fresh_build(self):
        self.add()
        row=self.rows()[0]
        self.assertIsNone(row['oi_change'])
        self.assertEqual(row['comparison_quality'],'no_comparable_contract')

    def test_view_upgrade_is_idempotent_and_preserves_raw_rows(self):
        self.add();self.add(oi=70,stamp='2026-12-18T11:00:00')
        for _ in range(2):observations.initialize(self.path)
        with sqlite3.connect(self.path) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM options').fetchone()[0],2)
            self.assertEqual(c.execute('SELECT oi FROM options_daily_latest').fetchone()[0],70)

    def test_capture_view_still_keeps_distinct_intraday_captures(self):
        self.add();self.add(oi=70,stamp='2026-12-18T11:00:00')
        with sqlite3.connect(self.path) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM options_capture_latest').fetchone()[0],2)

    def test_analysis_endpoint_combines_expirations_without_repeating_oi_change(self):
        from flask import Flask
        for expiry in ('2026-12-18','2026-12-21'):
            self.add(expiry=expiry,oi=80,day='2026-12-17',stamp='2026-12-17T10:00:00')
            self.add(expiry=expiry,oi=100,stamp='2026-12-18T10:00:00' if expiry.endswith('18') else '2026-12-18T10:00:01')
            self.add(expiry=expiry,side='put',oi=50)
        app=Flask(__name__);app.register_blueprint(analysis.gex_analysis_bp)
        with patch.object(analysis,'DB_PATH',self.path),patch.object(analysis,'fetch_live_spot',return_value=100),patch.object(analysis,'market_now',return_value=NOW),patch.object(analysis,'market_today',return_value=NOW.date()):
            response=app.test_client().get('/gex-analysis/api/data?symbol=ABC&expiration=all&oi_from=2026-12-17&oi_to=2026-12-18')
        self.assertEqual(response.status_code,200,response.get_json())
        item=response.get_json()['series'][0]
        self.assertEqual(item['call_oi'],200)
        self.assertEqual(item['call_oi_change'],40)


class TrackerTests(unittest.TestCase):
    def setUp(self):
        tracker._baselines.clear()

    def test_new_et_session_recaptures_baseline(self):
        old=dict(session_date='2026-12-17',expiry='2026-12-18')
        tracker._baselines['ABC']=old
        with patch.object(spy,'_future_exps',return_value=['2026-12-18']),patch.object(spy,'_pick_exp',return_value=('2026-12-18',0)),patch.object(tracker,'market_today',return_value=NOW.date()),patch.object(tracker,'capture_baseline',return_value={'fresh':True}) as capture:
            self.assertEqual(tracker._session_baseline('ABC'),{'fresh':True})
            capture.assert_called_once_with('ABC')

    def test_same_session_and_expiry_reuses_baseline(self):
        current=dict(session_date='2026-12-18',expiry='2026-12-18');tracker._baselines['ABC']=current
        with patch.object(spy,'_future_exps',return_value=['2026-12-18']),patch.object(spy,'_pick_exp',return_value=('2026-12-18',0)),patch.object(tracker,'market_today',return_value=NOW.date()),patch.object(tracker,'capture_baseline') as capture:
            self.assertIs(tracker._session_baseline('ABC'),current);capture.assert_not_called()

    def test_expiry_change_recaptures_even_same_day(self):
        tracker._baselines['ABC']=dict(session_date='2026-12-18',expiry='2026-12-18')
        with patch.object(spy,'_future_exps',return_value=['2026-12-21']),patch.object(spy,'_pick_exp',return_value=('2026-12-21',3)),patch.object(tracker,'market_today',return_value=NOW.date()),patch.object(tracker,'capture_baseline',return_value={'new':True}):
            self.assertEqual(tracker._session_baseline('ABC'),{'new':True})

    def test_trend_log_persists_non_null_net_and_evidence(self):
        with tempfile.TemporaryDirectory() as temp,patch.object(tracker,'DB_PATH',str(Path(temp)/'db')):
            tracker._ensure_table()
            tracker._log('ABC',100,'2026-12-18',.01,{'total_gex':123,'engine_version':'fixture','input_hash':'fixture'},NOW.isoformat())
            with sqlite3.connect(tracker.DB_PATH) as c:
                self.assertEqual(c.execute('SELECT net_gex FROM gex_trend_log').fetchone()[0],123)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM signal_events').fetchone()[0],1)


class DecisionResearchTests(unittest.TestCase):
    def test_confirmed_low_rr_stays_ready_and_missing_rr_is_disclosed(self):
        base=dict(status='collecting',assessment=dict(confirmed=True,gex_qualified=True,direction='bullish',levels=[{'label':'Structure trigger','price':100},{'label':'Invalidation','price':99},{'label':'Next gamma reaction','price':100.3}]))
        with patch(PKG+'.services.delta_setup_candidates.features',return_value={}),patch(PKG+'.services.delta_setup_candidates.candidates',return_value=[]):
            d=opportunity.decision(base)
            self.assertEqual(d['status'],'Ready');self.assertAlmostEqual(d['rr'],.3)
            self.assertEqual(d['rr_advisory'],'Low reward/risk')
            base['assessment']['levels']=[]
            self.assertEqual(opportunity.decision(base)['status'],'Ready')
            self.assertEqual(opportunity.decision(base)['rr_advisory'],'Unavailable')

    def test_data_failure_still_blocks_ready(self):
        frame=dict(status='collecting',stale=True,assessment=dict(confirmed=True,gex_qualified=True,direction='bullish'))
        with patch(PKG+'.services.delta_setup_candidates.features',return_value={}),patch(PKG+'.services.delta_setup_candidates.candidates',return_value=[]):self.assertEqual(opportunity.decision(frame)['status'],'Watch')

    def test_low_gamma_room_does_not_revoke_confirmation(self):
        stamp=NOW.timestamp()
        state={'expiry':'2026-12-18','gex_snapshot':{'captured_at':NOW.isoformat(),'expiry':'2026-12-18','gex_quality':'OK','walls':{'call':[{'strike':100.3}]}}}
        rows=[{'time':datetime.fromtimestamp(stamp-360+i*120,timezone.utc).isoformat(),'price':100} for i in range(3)]
        a={'confirmed':True,'direction':'bullish','levels':[{'label':'Invalidation','price':99}]}
        result=confluence.confluence(a,rows,2,state,stamp)
        self.assertTrue(result['confirmed']);self.assertIn('rr_warning',result)

    def test_session_count_does_not_treat_etfs_as_independent_days(self):
        rows=[dict(day='2026-12-18',symbol=s,correct=True,bias='bullish',move=1) for s in ('SPY','QQQ','IWM')]
        result=stats.metrics(rows)
        self.assertEqual(result['n'],3);self.assertEqual(result['independent_return_sessions'],1)
        self.assertIsNone(result['session_return_interval_pct'])
        self.assertIsNone(result['observed_option_net_expectancy'])

    def test_wilson_bounds_and_high_accuracy_negative_expectancy(self):
        lo,hi=stats.wilson(8,10);self.assertLess(lo,.8);self.assertGreater(hi,.8)
        rows=[dict(day=str(i),correct=i%10!=0,bias='bullish',move=-20 if i%10==0 else 1) for i in range(40)]
        m=stats.metrics(rows);self.assertEqual(m['accuracy'],.9)
        self.assertLess(m['mean_session_signed_return_pct'],0)
        self.assertFalse(stats.paired_edge(rows,rows)['eligible'])

    def test_signal_evidence_is_versioned_and_idempotent(self):
        events=module('services.signal_events')
        with sqlite3.connect(':memory:') as c:
            args=('fixture','ABC',NOW.isoformat(),'v1',{'spot':100},{'status':'Ready'})
            one=events.record(c,*args);two=events.record(c,*args)
            self.assertEqual(one,two)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM signal_events').fetchone()[0],1)
            raw=c.execute('SELECT inputs_json FROM signal_events').fetchone()[0]
            self.assertEqual(json.loads(raw),{'spot':100})


class BacktestTests(unittest.TestCase):
    def test_bar_close_is_available_at_end_of_two_minute_interval(self):
        with tempfile.TemporaryDirectory() as temp:
            path=str(Path(temp)/'db')
            with sqlite3.connect(path) as c:
                c.execute('CREATE TABLE intraday_2m_price_cache(symbol TEXT,timeframe TEXT,ts_et TEXT,session TEXT,open REAL,high REAL,low REAL,close REAL,volume REAL)')
                c.execute("INSERT INTO intraday_2m_price_cache VALUES('ABC','2m','2026-12-18T09:30:00-05:00','regular',100,101,99,100.5,1000)")
            with patch.object(backtest,'DB_PATH',path):rows=backtest._bars('ABC','2026-12-18')
            self.assertEqual(rows[0]['ts'],clock.parse_market_stamp('2026-12-18T09:32:00-05:00'))


    def test_only_asof_snapshots_are_eligible(self):
        entries=[dict(asof=clock.parse_market_stamp('2026-12-18T10:15:00'),source_symbol='ABC',iv=.2)]
        self.assertIsNone(backtest._context_at(entries,clock.parse_market_stamp('2026-12-18T09:30:00'),'ABC'))
        self.assertEqual(backtest._context_at(entries,clock.parse_market_stamp('2026-12-18T10:16:00'),'ABC')['iv'],.2)

    def test_database_context_rejects_future_wrong_expiry_and_missing_iv(self):
        with tempfile.TemporaryDirectory() as temp:
            path=str(Path(temp)/'db')
            with sqlite3.connect(path) as c:
                c.execute('CREATE TABLE gex_plan_snapshots(id INTEGER PRIMARY KEY,symbol TEXT,regime TEXT,payload_json TEXT,captured_at TEXT)')
                for i,(stamp,expiry,iv) in enumerate([('10:15','2026-12-18',20),('09:00','2026-12-21',20),('09:01','2026-12-18',None)]):
                    c.execute('INSERT INTO gex_plan_snapshots VALUES(?,?,?,?,?)',(i,'ABC','POSITIVE',json.dumps({'expiry':expiry,'iv_atm':iv}),'2026-12-18T'+stamp+':00-05:00'))
            with patch.object(backtest,'DB_PATH',path):
                self.assertIsNone(backtest._gex_context('ABC','2026-12-18'))
                context=backtest._gex_context('ABC','2026-12-18',asof='2026-12-18T10:16:00-05:00')
                self.assertEqual(context['iv'],.2)

    def test_costs_are_per_leg_per_side_and_never_increase_pnl(self):
        trade={'strikes':dict(a=1,b=2,c=3,d=4),'pnl':100}
        result=backtest._costs(trade,dict(contracts=2,half_spread=.02,fee_per_leg=.65))
        self.assertEqual(result['transaction_cost'],42.4)
        self.assertEqual(result['pnl'],57.6)

    def test_expiry_zero_returns_intrinsic_and_early_close_remaining(self):
        self.assertEqual(backtest._option_value(101,100,0,.2,'call'),1)
        before=clock.parse_market_stamp('2026-11-27T12:30:00-05:00')
        self.assertAlmostEqual(backtest._years_left(before),30/(365*1440))


class FeedAndWriterTests(ObservationFixture):
    def test_verified_zero_beats_older_static_and_missing_is_not_zero(self):
        feed=module('services.tastytrade_feed')
        self.assertEqual(feed._pick_open_interest(('summary',0),('static_attr',100)),(0.,'summary'))
        self.assertEqual(feed._pick_open_interest(('summary',None),('rest',0),('static_attr',100)),(0.,'rest'))
        self.assertEqual(feed._pick_open_interest(('summary',float('nan')),('static_attr',-1)),(None,'none'))

    def test_source_safe_writer_preserves_tasty_greeks_and_empty_capture(self):
        import pandas as pd
        db=module('db')
        self.add(oi=100)
        with sqlite3.connect(self.path) as c:c.execute('ALTER TABLE options ADD COLUMN price REAL')
        frame=pd.DataFrame([dict(strike=100,openInterest=0,volume=20,bid=1,ask=1.2,impliedVolatility=.3)])
        chain=types.SimpleNamespace(calls=frame,puts=pd.DataFrame())
        with patch.object(db,'_connect',side_effect=lambda:sqlite3.connect(self.path)),patch.object(clock,'market_now',return_value=NOW):
            db.store_option_chain('ABC','2026-12-18',chain,100)
            db.store_option_chain('ABC','2026-12-18',types.SimpleNamespace(calls=pd.DataFrame(),puts=pd.DataFrame()),100)
        with sqlite3.connect(self.path) as c:
            rows=c.execute('SELECT data_source,oi,gamma FROM options ORDER BY rowid').fetchall()
        self.assertEqual(rows,[('tastytrade',100,.1),('tastytrade_adapter',0,None)])

    def test_backfill_retains_reported_zero_and_ignores_unknown_oi(self):
        backfill=module('services.tastytrade_options_backfill')
        with sqlite3.connect(self.path) as c:c.execute('ALTER TABLE options ADD COLUMN price REAL')
        with patch.object(backfill,'_conn',side_effect=lambda:sqlite3.connect(self.path)):
            count=backfill._write_chain_rows('ABC','2026-12-18',[dict(type='call',strike=100,oi=0,iv=.2)])
            self.assertEqual(count,1)
            self.assertEqual(backfill._write_chain_rows('ABC','2026-12-18',[dict(type='call',strike=100,oi=None)]),0)
        with sqlite3.connect(self.path) as c:self.assertEqual(c.execute('SELECT oi FROM options').fetchone()[0],0)

    def test_spot_cache_cannot_label_a_daily_close_live(self):
        market=module('services.market');cache=module('scanners._spot_cache')
        with patch.object(market,'get_spot_snapshot',return_value={'price':100,'stale':True}):
            self.assertIsNone(cache._fetch('ABC'))
        with patch.object(market,'get_spot_snapshot',return_value={'price':101,'stale':False}):
            self.assertEqual(cache._fetch('ABC'),101)


class ExportTests(unittest.TestCase):
    def test_pine_keeps_22_fields_and_missing_flip_sentinel(self):
        from flask import Flask
        export=module('scanners.gex_pine_export')
        app=Flask(__name__);app.register_blueprint(export.gex_pine_bp)
        row=dict(symbol='ABC',spot=100,iv_atm=20,net_gex=100,gross_gex=200,gex_ratio=.5,pcr=1,dte=0,score=1,confidence=60,engine_version='fixture')
        with patch.object(export,'_market_overview_row',return_value=row):
            response=app.test_client().get('/gex/pine?symbol=ABC')
            self.assertEqual(response.status_code,200)
            fields=response.get_data(as_text=True).split(',')
            self.assertEqual(len(fields),22);self.assertEqual(fields[1],'-1')

    def test_theta_clock_uses_early_close_calendar_minutes(self):
        export=module('scanners.gex_pine_export')
        now=clock.parse_market_stamp('2026-11-27T12:30:00-05:00')
        rows=[dict(type=kind,strike=100,iv=.2) for kind in ('call','put')]
        result=export._theta_clock(rows,100,0,now,100,100,99,101)
        self.assertTrue(result['available']);self.assertEqual(result['minutes_remaining'],30)


class CollectorAndIVTests(unittest.TestCase):
    def test_iv_rank_requires_comparable_observed_history(self):
        iv=module('services.iv_context')
        rows=[]
        begin=datetime(2026,8,1).date()
        for i in range(70):
            day=begin+timedelta(days=i)
            rows.append(dict(date=day.isoformat(),expiration=(day+timedelta(days=30)).isoformat(),strike=100,underlying=100,iv=.1+i*.001,oi=100))
            # A distant wing and wrong tenor cannot distort the ATM series.
            rows.append(dict(rows[-1],strike=150,iv=2))
            rows.append(dict(rows[-2],expiration=(day+timedelta(days=1)).isoformat(),iv=3))
        short=iv.from_observations(rows[:30])
        self.assertIsNone(short['iv_rank'])
        result=iv.from_observations(rows)
        self.assertEqual(result['iv_history_points'],70)
        self.assertEqual(result['iv_rank'],100)
        self.assertAlmostEqual(result['observed_atm_iv_pct'],16.9)

    def test_missing_option_iv_rank_is_not_a_realized_volatility_rank(self):
        import pandas as pd
        market=module('services.market');iv=module('services.iv_context')
        frame=pd.DataFrame({'Close':[100+i*.1 for i in range(100)],'High':[101+i*.1 for i in range(100)],'Low':[99+i*.1 for i in range(100)]})
        history=module('services.gex_price_history')
        with patch.object(history,'daily_history',return_value=frame),patch.object(iv,'option_iv_context',return_value={}):
            ta=spy._compute_ta('ABC')
        self.assertIsNotNone(ta)
        self.assertIsNone(ta['iv_rank']);self.assertEqual(ta['iv_rank_source'],'unavailable')
        self.assertIsNotNone(ta['realized_volatility_ratio'])
        self.assertEqual(spy._build_strats('ABC','2026-12-21',ta,{},'weekly'),[])

    def test_collector_window_moves_with_spot_and_requires_multiplier(self):
        flow=module('services.delta_flow_live')
        options=[types.SimpleNamespace(strike_price=k,shares_per_contract=100,option_type='C',streamer_symbol=str(k)) for k in range(90,111)]
        old,meta=flow.contract_window(options,100,3)
        new,_=flow.contract_window(options,104,3)
        self.assertEqual(old,{98,99,100,101,102,103})
        self.assertEqual(new,{102,103,104,105,106,107})
        options[10].shares_per_contract=None
        _,meta=flow.contract_window(options,100,3)
        self.assertNotIn('100',meta)

    def test_ninth_collector_has_capacity_and_tenth_is_rejected(self):
        flow=module('services.delta_flow_live')
        now=NOW.astimezone(clock.ET)
        class Fixed(datetime):
            @classmethod
            def now(cls,tz=None):return now.astimezone(tz) if tz else now.replace(tzinfo=None)
        future=types.SimpleNamespace(done=lambda:False)
        active={('EXISTING',str(i),'next'):future for i in range(8)}
        def schedule(coro,loop):coro.close();return future
        with patch.object(flow,'ACTIVE',active),patch.object(flow,'STATE',{}),patch.object(flow,'datetime',Fixed),patch.object(flow,'restore',return_value=None),patch.object(flow.feed,'_ensure_loop'),patch.object(flow.feed,'_loop',object()),patch.object(flow.asyncio,'run_coroutine_threadsafe',side_effect=schedule):
            self.assertTrue(flow.start('IWM',10))
            self.assertEqual(len(active),9)
            with self.assertRaises(ValueError):flow.start('QQQ',10)

    def test_forward_schedule_requests_all_nine_when_expiries_differ(self):
        flow=module('services.delta_flow_live');forward=module('services.forward_positioning_schedule')
        class Fixed(datetime):
            @classmethod
            def now(cls,tz=None):return NOW.astimezone(tz) if tz else NOW
        with patch.object(forward,'datetime',Fixed),patch.object(forward,'resolve_expiry',side_effect=lambda day,selection:'2026-12-21' if selection=='next' else '2026-12-24'),patch.object(flow,'start',return_value=True) as start:
            forward.start_daily()
        self.assertEqual(start.call_count,9)
        self.assertIn(('IWM',10,'next',570,'weekly'),[c.args for c in start.call_args_list])

    def test_modeled_flow_greeks_respect_early_close(self):
        flow=module('services.delta_flow_live')
        before=clock.parse_market_stamp('2026-11-27T12:30:00-05:00').timestamp()
        after=clock.parse_market_stamp('2026-11-27T13:01:00-05:00').timestamp()
        self.assertIsNotNone(flow.model_greeks(100,100,.2,before,'2026-11-27','call'))
        self.assertIsNone(flow.model_greeks(100,100,.2,after,'2026-11-27','call'))


class AnalyticsCacheTests(ObservationFixture):
    def test_derived_summaries_use_canonical_rows_and_ignore_old_version(self):
        name=PKG+'.services.actual_analytics_cache'
        spec=importlib.util.spec_from_file_location(name,ROOT/'oiapp/services/analytics_cache.py')
        actual=importlib.util.module_from_spec(spec);spec.loader.exec_module(actual)
        self.add(oi=100);self.add(oi=500,source='yf',stamp='2026-12-18T15:00:00')
        cache_path=Path(self.temp.name)/'derived.db'
        with patch.object(actual,'CACHE_PATH',cache_path),sqlite3.connect(self.path) as raw:
            raw.row_factory=sqlite3.Row
            raw.execute('CREATE TABLE price_cache(symbol TEXT,date TEXT)')
            actual.install_revision_tracking(raw)
            revision=raw.execute('SELECT id FROM analytics_source_identity').fetchone()[0]+':0'
            derived=actual.connect()
            derived.execute('INSERT INTO summaries VALUES(?,?,?,?,?,?)',('oi_date','ABC','2026-12-18',2,revision,json.dumps({'call_oi':999})))
            derived.commit();derived.close()
            result=actual.daily_oi_rows(raw,['ABC'],'2026-12-17')
            self.assertIsNotNone(result)
            self.assertEqual(result[0]['call_oi'],100)
            iv=actual.daily_iv_observations(raw,['ABC'],'2026-12-17',calculate=lambda rows:len(rows))
            self.assertEqual(iv,{'ABC':[('2026-12-18',1)]})


if __name__=='__main__':unittest.main(verbosity=2)
