"""Run: python tests/earnings_swing_regression.py

Pure regressions use an explicit session fixture. Calendar/library and Flask
integration tests require the corresponding installed runtime dependencies.
"""
import importlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
# Isolated namespace avoids starting the application's unrelated integrations.
PKG = '_es_regression'
pkg = types.ModuleType(PKG)
pkg.__path__ = [str(ROOT/'oiapp')]
sys.modules[PKG] = pkg
es = importlib.import_module(PKG+'.services.earnings_swing')
calendar,store,engine,instruments,data,research,service = [importlib.import_module(PKG+'.services.earnings_swing.'+x)
    for x in ('calendar','store','engine','instruments','data','research','service')]
NOW = datetime(2026,12,18,20,0,tzinfo=timezone.utc)  # Friday 15:00 EST


def schedule_fixture(start,end):
    dates = pd.bdate_range(start,end)
    holidays = {'2026-11-26','2026-12-25','2026-07-03','2026-01-01','2026-01-19','2026-02-16',
                '2026-04-03','2026-05-25','2026-06-19','2026-09-07'}
    dates = dates[~dates.strftime('%Y-%m-%d').isin(holidays)]
    opens, closes = [],[]
    for d in dates:
        local = d.tz_localize('America/New_York')
        opens.append((local+pd.Timedelta(hours=9,minutes=30)).tz_convert('UTC'))
        closes.append((local+pd.Timedelta(hours=13 if str(d.date())=='2026-11-27' else 16)).tz_convert('UTC'))
    return pd.DataFrame({'market_open':opens,'market_close':closes},index=dates)


def frames():
    s = schedule_fixture('2026-08-01','2026-12-18')
    ends = pd.DatetimeIndex(s.market_close)
    close = np.linspace(85.,100.,len(s))
    df = pd.DataFrame(dict(Open=close-.3,High=close+1,Low=close-1,Close=close,Volume=100000),index=ends)
    # Event after close Dec 14; first reaction Dec 15. Post-event acceptance.
    for day,o,h,l,c in [('2026-12-15',100,102,98,101),('2026-12-16',102,105,101.5,104),('2026-12-17',104,107,103,106)]:
        stamp = s.loc[day].market_close
        df.loc[stamp,['Open','High','Low','Close']] = [o,h,l,c]
    df = df.loc[df.index<=pd.Timestamp(NOW)]
    conf = pd.DataFrame([(103,105,102.5,104,10000),(104,106,103,105,10000),(105,108,104,107,10000)],
                        columns=['Open','High','Low','Close','Volume'],
                        index=pd.to_datetime(['2026-12-17T18:30Z','2026-12-17T21:00Z','2026-12-18T18:30Z']))
    bench = df.copy()
    bench[['Open','High','Low','Close']] = 100.
    return df,conf,bench


def event():
    return dict(id='event1',symbol='ABC',event_time='2026-12-14T21:10:00+00:00',
                available_at='2026-12-14T21:11:00+00:00',received_at='2026-12-14T21:12:00+00:00',
                source='fixture',source_url='https://issuer.example/release',verified=True,information='improving',source_passage='FICTIONAL TEST FIXTURE: outlook improved',changes=[])


class CalendarTests(unittest.TestCase):
    def setUp(self):
        self.calendar_patch=patch.object(calendar,'sessions',schedule_fixture)
        self.calendar_patch.start()
        self.addCleanup(self.calendar_patch.stop)

    def test_release_mapping_after_before_and_in_session(self):
        self.assertEqual(calendar.reaction('2026-12-14T16:10:00-05:00'),('2026-12-15','after-close'))
        self.assertEqual(calendar.reaction('2026-12-15T08:00:00-05:00'),('2026-12-15','before-open'))
        self.assertEqual(calendar.reaction('2026-12-15T11:00:00-05:00'),('2026-12-15','in-session'))

    def test_holiday_and_early_close_reaction(self):
        self.assertEqual(calendar.reaction('2026-11-26T10:00:00-05:00'),('2026-11-27','non-session'))
        self.assertEqual(calendar.reaction('2026-11-27T13:01:00-05:00'),('2026-11-30','after-close'))

    def test_dst_open(self):
        self.assertEqual(calendar.expected_end('2026-03-06T14:00:00-05:00','4h').hour,18)
        self.assertEqual(calendar.expected_end('2026-03-09T14:00:00-04:00','4h').hour,17)

    def test_anchoring_incomplete_short_bar(self):
        idx=pd.date_range('2026-12-18T09:30:00-05:00',periods=7,freq='h')
        f=pd.DataFrame(dict(Open=100,High=102,Low=99,Close=101,Volume=100),index=idx)
        a=calendar.complete(f,'4h','2026-12-18T13:29:00-05:00')
        self.assertTrue(a.empty)
        a=calendar.complete(f,'4h','2026-12-18T13:30:00-05:00')
        self.assertEqual(len(a),1)
        b=calendar.complete(f,'4h','2026-12-18T16:00:00-05:00')
        self.assertEqual(len(b),2)
        self.assertEqual(b.index[-1],pd.Timestamp('2026-12-18T16:00:00-05:00'))
        self.assertEqual(len(calendar.complete(f.drop(idx[1]),'4h','2026-12-18T16:00:00-05:00')),1)

    def test_early_close_bucket(self):
        idx=pd.date_range('2026-11-27T09:30:00-05:00',periods=4,freq='h')
        f=pd.DataFrame(dict(Open=100,High=102,Low=99,Close=101,Volume=100),index=idx)
        self.assertEqual(len(calendar.complete(f,'4h','2026-11-27T12:59:00-05:00')),0)
        self.assertEqual(len(calendar.complete(f,'4h','2026-11-27T13:00:00-05:00')),1)

    def test_naive_timestamp_and_duplicate_rejection(self):
        with self.assertRaises(ValueError):calendar.instant('2026-12-18T15:00:00')
        f=pd.DataFrame(dict(Open=[1,1],High=[1,1],Low=[1,1],Close=[1,1],Volume=[1,1]),index=pd.to_datetime(['2026-12-17','2026-12-17']))
        with self.assertRaises(ValueError):calendar.complete(f,'1d',NOW)

    def test_week_no_lookahead(self):
        daily,_,_=frames()
        levels=engine.levels(daily,event(),NOW)
        self.assertIsNone(levels['completed_week_high'])
        self.assertIsNotNone(levels['developing_week_high'])


class EngineTests(unittest.TestCase):
    setUp = CalendarTests.setUp
    def evaluate(self,**overrides):
        d,c,b=frames()
        return engine.evaluate('ABC','Bullish',event(),d,c,b,b,engine.policy(overrides),NOW)

    def test_low_and_negative_rr_still_confirmed(self):
        result=self.evaluate(advisory_rr=20)
        self.assertEqual(result['state'],'CONFIRMED')
        self.assertLess(result['underlying_rr'],20)
        self.assertTrue(any('R/R below' in x for x in result['warnings']))

    def test_rr_does_not_move_stop(self):
        a=self.evaluate(advisory_rr=.1)
        b=self.evaluate(advisory_rr=20)
        self.assertEqual(a['invalidation'],b['invalidation'])
        self.assertEqual(a['state'],b['state'])

    def test_stale_bars_block_confirmation(self):
        d,c,b=frames()
        c.index=c.index-pd.Timedelta(days=1)
        r=engine.evaluate('ABC','Bullish',event(),d,c,b,b,engine.policy({}),NOW)
        self.assertNotEqual(r['state'],'CONFIRMED')
        self.assertIn('Missing latest completed exchange-session bar',r['blockers'])

    def test_bearish_mirror(self):
        d,c,b=frames()
        def mirror(f):
            x=f.copy()
            x['Open']=200-f.Open;x['Close']=200-f.Close;x['High']=200-f.Low;x['Low']=200-f.High
            return x
        e=dict(event(),information='deteriorating')
        r=engine.evaluate('ABC','Bearish',e,mirror(d),mirror(c),mirror(b),mirror(b),engine.policy({}),NOW)
        self.assertEqual(r['state'],'CONFIRMED')
        self.assertGreater(r['invalidation'],r['entry'])

    def test_ordinary_oi_cannot_replace_observed_flow(self):
        d,c,b=frames()
        r=engine.evaluate('ABC','Bullish',event(),d,c,b,b,engine.policy({'variant':'observed_flow_required'}),NOW,{'daily_oi_available':True,'status':'INFERRED FLOW'})
        self.assertNotEqual(r['state'],'CONFIRMED')

    def test_unverified_and_missing_information_fail_closed(self):
        d,c,b=frames()
        for e in (None,dict(event(),verified=False),dict(event(),information='mixed')):
            r=engine.evaluate('ABC','Bullish',e,d,c,b,b,engine.policy({}),NOW)
            self.assertNotEqual(r['state'],'CONFIRMED')

    def test_weekly_provisional_cannot_trigger(self):
        self.assertNotEqual(self.evaluate(boundary='week')['state'],'CONFIRMED')

    def test_split_discontinuity_and_future_bars_block(self):
        d,c,b=frames();d.iloc[-1,d.columns.get_loc('Open')]=50
        r=engine.evaluate('ABC','Bullish',event(),d,c,b,b,engine.policy({}),NOW)
        self.assertNotEqual(r['state'],'CONFIRMED')
        c.index=c.index+pd.Timedelta(days=10)
        with self.assertRaises(ValueError):engine.evaluate('ABC','Bullish',event(),d,c,b,b,engine.policy({}),NOW)

    def test_policy_rejects_nonfinite_and_unknown(self):
        for p in ({'min_rr':1},{'advisory_rr':float('nan')},{'acceptance_bars':1},{'telegram':'false'}):
            with self.assertRaises(ValueError):engine.policy(p)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=str(Path(self.temp.name)/'history.db')
        with sqlite3.connect(self.path) as c:
            c.execute('CREATE TABLE user_data(value TEXT)');c.execute("INSERT INTO user_data VALUES('keep me')")
        data.migrate(self.path)

    def test_additive_idempotent_migration_preserves_data(self):
        data.migrate(self.path)
        with sqlite3.connect(self.path) as c:
            self.assertEqual(c.execute('SELECT value FROM user_data').fetchone()[0],'keep me')
            self.assertEqual(c.execute('SELECT count(*) FROM es_migrations').fetchone()[0],1)

    def test_append_only_event_and_received_time_gate(self):
        e=event();e.pop('id')
        ident=store.ingest_event(e,NOW,self.path)
        with store.connect(self.path) as c:
            self.assertIsNone(store.latest_event(c,'ABC',NOW-timedelta(seconds=1)))
            self.assertEqual(store.latest_event(c,'ABC',NOW)['id'],ident)
        store.ingest_event(dict(e,information='mixed'),NOW+timedelta(seconds=1),self.path)
        with store.connect(self.path) as c:self.assertEqual(c.execute('SELECT count(*) FROM es_events').fetchone()[0],2)

    def test_lease_concurrency_restart_and_stale_owner(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            owners=list(pool.map(lambda _:store.claim('scan',NOW,self.path),range(4)))
        self.assertEqual(sum(x is not None for x in owners),1)
        old=next(x for x in owners if x)
        later=NOW+timedelta(seconds=301)
        new=store.claim('scan',later,self.path)
        self.assertIsNotNone(new)
        store.release('scan',old,self.path)
        self.assertIsNone(store.claim('scan',later,self.path))
        with self.assertRaises(RuntimeError):store.renew('scan',old,later,self.path)

    def row(self):
        return dict(lifecycle_id='life1',symbol='ABC',direction='Bullish',event_id='event1',state='CONFIRMED',
                    entry=100.,invalidation=95.,target=110.,underlying_r=5.,exit_at=calendar.iso(NOW+timedelta(days=10)),
                    warnings=[],blockers=[],rs={'stock_market':{'event':.1,'20':.2}},holding_sessions=10)

    def test_decisions_deduplicated_and_original_stop_retained(self):
        a=store.record('run1','src',self.row(),NOW,self.path)
        b=store.record('run2','src',dict(self.row(),invalidation=99.),NOW+timedelta(minutes=15),self.path)
        self.assertEqual(b['invalidation'],95.)
        with store.connect(self.path) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM es_evaluations').fetchone()[0],2)
            self.assertEqual(c.execute('SELECT count(*) FROM es_notifications').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT count(*) FROM es_positions').fetchone()[0],0)

    def test_terminal_state_cannot_reopen(self):
        store.record('r1','src',dict(self.row(),state='INVALIDATED'),NOW,self.path)
        r=store.record('r2','src',self.row(),NOW+timedelta(minutes=1),self.path)
        self.assertEqual(r['state'],'INVALIDATED')

    def test_learning_insufficient_sample_is_noop(self):
        result=research.learn(NOW,self.path)
        self.assertEqual(result['status'],'Insufficient evidence')
        self.assertEqual(research.active_model(self.path)[0],'baseline-rank-v1')

    def test_event_ingestion_rejects_future_or_fabricated_knowledge(self):
        for e in (dict(event(),available_at='2026-12-20T20:00:00Z'),dict(event(),available_at='2026-12-13T20:00:00Z'),dict(event(),source_url='http://example.org')):
            with self.assertRaises(ValueError):store.ingest_event(e,NOW,self.path)

    def test_snapshot_requires_real_quote_times_and_observed_open_close(self):
        b=dict(symbol='ABC',kind='flow',source='provider',source_url='https://provider.example/docs',verified=True,
               event_time=calendar.iso(NOW),available_at=calendar.iso(NOW),status='INFERRED FLOW')
        with self.assertRaises(ValueError):data.ingest_snapshot(b,NOW,self.path)
        with self.assertRaises(KeyError):data.ingest_snapshot(dict(b,kind='chain',contracts=[]),NOW,self.path)


class InstrumentTests(unittest.TestCase):
    def row(self):
        return dict(direction='Bullish',entry=100.,invalidation=95.,target=110.,underlying_r=5.,underlying_rr=2.,exit_at='2027-01-04T21:00:00+00:00')

    def contracts(self):
        common=dict(type='CALL',expiration='2027-02-19',iv=.3,oi=500,quote_time=calendar.iso(NOW),standard=True,multiplier=100)
        return [dict(common,strike=100.,bid=5.,ask=5.2,delta=.6),dict(common,strike=110.,bid=2.,ask=2.1,delta=.3)]

    @patch.object(calendar,'sessions',schedule_fixture)
    def test_preexpiry_scenario_is_not_max_payoff(self):
        rows=instruments.build(self.row(),self.contracts(),engine.policy({}),NOW)
        vertical=next(x for x in rows if x['structure']=='Debit vertical')
        target=next(x for x in vertical['scenarios'] if x['name']=='slow_target')
        self.assertLess(target['estimated_pnl'],vertical['max_expiration_gain'])
        self.assertIsNone(vertical['expected_value'])
        self.assertEqual(vertical['quotes'][0]['ask'],5.2)

    @patch.object(calendar,'sessions',schedule_fixture)
    def test_stale_crossed_or_adjusted_contracts_excluded(self):
        for changes in ({'quote_time':'2026-12-17T20:00:00Z'},{'bid':9.},{'standard':False},{'iv':None}):
            contracts=[dict(x,**changes) for x in self.contracts()]
            rows=instruments.build(self.row(),contracts,engine.policy({}),NOW)
            self.assertEqual(len(rows),1)

    @patch.object(calendar,'sessions',schedule_fixture)
    def test_spread_scenario_is_bounded_by_width_and_all_in_loss(self):
        contracts=self.contracts();contracts[0]['iv']=3.;contracts[1]['iv']=.01
        result=instruments.build(self.row(),contracts,engine.policy({}),NOW)
        vertical=next(x for x in result if x['structure']=='Debit vertical')
        for scenario in vertical['scenarios']:
            self.assertLessEqual(scenario['estimated_pnl'],vertical['max_expiration_gain']+.01)
            self.assertGreaterEqual(scenario['estimated_pnl'],-vertical['max_loss']-.01)

    def test_terminal_expiration_intrinsic(self):
        self.assertEqual(instruments.european_estimate(110,100,0,.3,True),10.)
        self.assertEqual(instruments.european_estimate(90,100,0,.3,False),10.)

    @patch.object(calendar,'sessions',schedule_fixture)
    def test_underlying_reward_does_not_filter_option(self):
        cfg=engine.policy({'advisory_rr':20})
        self.assertGreater(len(instruments.build(self.row(),self.contracts(),cfg,NOW)),1)


class OutcomeTests(unittest.TestCase):
    def row(self):
        return dict(confirmed_at='2026-12-15T18:30:00Z',exit_at='2026-12-16T21:00:00Z',direction='Bullish',entry=100.,invalidation=95.,target=110.,underlying_r=5.)

    def bars(self,rows):
        return pd.DataFrame(rows,columns=['Open','High','Low','Close','Volume'],index=pd.to_datetime(['2026-12-15T21:00Z','2026-12-16T18:30Z','2026-12-16T21:00Z'][:len(rows)]))

    def test_gap_stop_not_assumed_at_intended_stop(self):
        out=research.outcome(self.row(),self.bars([(90,92,88,91,100)]),NOW)
        self.assertEqual(out['gross_r'],-2.)
        self.assertEqual(out['exit_reason'],'gap_invalidation')

    def test_both_stop_and_target_intrabar_ambiguous(self):
        out=research.outcome(self.row(),self.bars([(100,116,94,101,100)]),NOW)
        self.assertEqual(out['target_before_invalidation']['1'],'Ambiguous intrabar order')
        self.assertIsNone(out['options_pnl'])

    def test_fixed_horizon_exit_and_mfe_mae(self):
        out=research.outcome(self.row(),self.bars([(100,106,99,104,100),(104,109,102,108,100),(108,111,107,110,100)]),NOW)
        self.assertEqual(out['exit_reason'],'time_exit')
        self.assertEqual(out['gross_r'],2.)
        self.assertAlmostEqual(out['mfe_r'],2.2)
        self.assertIsNone(out['net_r'])



class ServiceTests(unittest.TestCase):
    row = PersistenceTests.row
    # Reuse only setup helpers, avoiding duplicate inherited test execution.
    def setUp(self):
        PersistenceTests.setUp(self)
        self.calendar_patch=patch.object(calendar,'sessions',schedule_fixture)
        self.calendar_patch.start();self.addCleanup(self.calendar_patch.stop)
        with store.connect(self.path) as c:
            c.execute('CREATE TABLE watchlist_symbols(watchlist_id INTEGER,symbol TEXT)')
            c.execute("INSERT INTO watchlist_symbols VALUES(1,'ABC')")
        store.ingest_event(event(),NOW,self.path)
        d,conf,b=frames()
        self.adapter=types.SimpleNamespace(
            history=lambda symbol,tf,now:conf.copy() if tf=='4h' else d.copy() if symbol=='ABC' else b.copy(),
            sector_for=lambda symbol,cfg:('XLK','test fixture'),
            option_context=lambda symbol,cfg,now,path:(InstrumentTests().contracts(),{'status':'UNAVAILABLE'},
                {'underlying_price':107.,'underlying_quote_time':calendar.iso(NOW)}))
        self.source=dict(id='fixture1',watchlist_id=1,query_text=json.dumps({'advisory_rr':20,'risk_budget':1000}))

    def test_preview_does_not_record_recommendations_or_positions(self):
        result=service.run(self.source,True,False,self.path,NOW,self.adapter)
        self.assertTrue(result['ok'],result.get('errors'))
        self.assertEqual(result['candidates'],1)
        self.assertEqual(result['rows'][0]['state'],'CONFIRMED')
        with store.connect(self.path) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM es_evaluations').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT count(*) FROM es_positions').fetchone()[0],0)

    def test_recorded_scan_survives_restart_and_rr_does_not_suppress(self):
        first=service.run(self.source,False,False,self.path,NOW,self.adapter)
        self.assertTrue(first['ok'],first.get('errors'))
        second=service.run(self.source,False,False,self.path,NOW+timedelta(minutes=15),self.adapter)
        self.assertTrue(second['ok'],second.get('errors'))
        confirmed=[x for x in first['rows'] if x['state']=='CONFIRMED']
        self.assertEqual(len(confirmed),1)
        self.assertTrue(confirmed[0]['instruments'])
        self.assertFalse(confirmed[0].get('notification_queued',False))
        with store.connect(self.path) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM es_evaluations').fetchone()[0],4)
            self.assertEqual(c.execute('SELECT count(*) FROM es_lifecycle').fetchone()[0],2)

    def test_source_revision_does_not_create_new_setup_and_can_invalidate(self):
        service.run(self.source,False,False,self.path,NOW,self.adapter)
        store.ingest_event(dict(event(),information='deteriorating'),NOW+timedelta(minutes=15),self.path)
        result=service.run(self.source,False,False,self.path,NOW+timedelta(minutes=15),self.adapter)
        self.assertEqual(next(x for x in result['rows'] if x['direction']=='Bullish')['state'],'INVALIDATED')
        with store.connect(self.path) as c:self.assertEqual(c.execute('SELECT count(*) FROM es_lifecycle').fetchone()[0],2)

    def test_portfolio_risk_blocks_entry_without_hiding_signal(self):
        with store.connect(self.path) as c:
            c.execute('INSERT INTO es_positions VALUES(?,?,?,?,?)',('p','other','actual',calendar.iso(NOW),json.dumps(
                dict(symbol='XYZ',sector='XLK',status='open',max_loss=3000))))
        result=service.run(self.source,True,False,self.path,NOW,self.adapter)
        row=next(x for x in result['rows'] if x['state']=='CONFIRMED')
        self.assertFalse(row['entry_eligible'])
        self.assertIn('Portfolio limit',row['execution_status'])

    def test_unconfirmed_counterfactual_outcomes_stay_out_of_confirmed_training(self):
        row=dict(self.row(),state='PREPARING')
        store.record('seed','fixture',row,NOW,self.path)
        bar=pd.DataFrame([(100.,103.,99.,102.,1000)],columns=['Open','High','Low','Close','Volume'],
                         index=pd.to_datetime([row['exit_at']]))
        result=research.update_outcomes(NOW+timedelta(days=11),self.path,loader=lambda *args:bar)
        self.assertEqual(result['rejected_references_updated'],1)
        with store.connect(self.path) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM es_outcomes').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT count(*) FROM es_rejected_outcomes').fetchone()[0],1)

    def test_learning_uses_frozen_features_and_seals_final_test(self):
        for n in range(10):
            day=datetime(2026,9,1,12,tzinfo=timezone.utc)+timedelta(days=n)
            for sym,evt,twenty,value in [('WIN',.1,.5,1.),('LOSS',.2,.05,-1.)]:
                rs={'stock_market':{'event':evt,'20':twenty}}
                row=dict(self.row(),lifecycle_id=sym+str(n),symbol=sym,event_key=sym+str(n),
                    confirmed_at=calendar.iso(day),exit_at=calendar.iso(day+timedelta(hours=4)),
                    rs={'stock_market':{'event':999,'20':-999}},entry_snapshot={'rs':rs})
                store.record('seed'+sym+str(n),'src',row,day,self.path)
                with store.connect(self.path) as c:
                    c.execute('INSERT INTO es_outcomes VALUES(?,?,?)',(row['lifecycle_id'],calendar.iso(NOW),
                        json.dumps(dict(status='resolved',gross_r=value,ambiguous=[]))))
        learned=research.learn(NOW,self.path,min_train=2,min_test=2)
        self.assertEqual(learned['status'],'Promoted ranking challenger')
        self.assertEqual(learned['candidate']['event_weight'],0.)
        self.assertEqual(learned['final_test_status'],'Sealed; not evaluated or used for selection/promotion')
        again=research.learn(NOW+timedelta(days=1),self.path,min_train=2,min_test=2)
        self.assertEqual(again['status'],'Insufficient evidence')


# Exercise real notifier functions in isolation from unrelated integrations.
def notifier_namespace(path):
    import ast
    tree=ast.parse((ROOT/'oiapp/scanners/signal_notifier.py').read_text())
    names={'_conn','_table_columns','_ensure_table','_source_row_to_dict','get_source','list_sources',
           '_normalize_direction_tags','_validate_schedule_times','_validate_schedule_kind','create_source',
           'update_source','_source_due','run_source','_mark_source_run'}
    selected=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0)]
    selected += [node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name in names]
    module=ast.fix_missing_locations(ast.Module(body=selected,type_ignores=[]))
    namespace=dict(__package__=PKG+'.scanners',DB_PATH=path,sqlite3=sqlite3,json=json,datetime=datetime,
        date=datetime,scan_prices=types.SimpleNamespace(scoped=lambda fn:fn,
            summary=lambda:dict(cached=0,refreshed=0,unavailable=0),partial_warning=lambda stats:None),
        alert_source_policy=importlib.import_module(PKG+'.services.alert_source_policy'),
        SOURCE_KINDS=('earnings_swing','scanner_query'),VALID_DIRECTION_TAGS=('MRT','BULLISH','BEARISH','SIDEWAYS'))
    exec(compile(module,'signal_notifier-isolated','exec'),namespace)
    return namespace


class NotifierTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.ns=notifier_namespace(str(Path(self.temp.name)/'notifier.db'))

    def test_source_creation_disabled_and_explicit_enable_persists(self):
        source=self.ns['create_source'](dict(kind='earnings_swing',watchlist_id=1,enabled=True))
        self.assertEqual(source['enabled'],0)
        self.ns['update_source'](source['id'],{'enabled':True})
        restarted=notifier_namespace(self.ns['DB_PATH'])
        self.assertEqual(restarted['get_source'](source['id'])['enabled'],1)

    def test_configuration_validation_rejects_invalid_rr_filter(self):
        with self.assertRaises(ValueError):self.ns['create_source'](
            dict(kind='earnings_swing',watchlist_id=1,query_text='{"min_rr":2}'))

    def test_manual_notifier_run_is_dry_run_and_does_not_mark_schedule(self):
        source=self.ns['create_source'](dict(kind='earnings_swing',watchlist_id=1))
        with patch.object(service,'run',return_value={'ok':True,'sent':0}) as scan:
            result=self.ns['run_source'](source,dry_run=False,scheduled=False)
            self.assertTrue(result['ok'])
            self.assertTrue(scan.call_args.kwargs['dry_run'])
        self.assertIsNone(self.ns['get_source'](source['id'])['last_run_at'])

    @patch.object(calendar,'sessions',schedule_fixture)
    def test_schedule_uses_new_york_and_skips_stale_time_misfire(self):
        source=dict(kind='earnings_swing',schedule_kind='time',schedule_times=['14:55'],last_run_at=None)
        self.assertTrue(self.ns['_source_due'](source,NOW))
        source['schedule_times']=['10:00']
        self.assertFalse(self.ns['_source_due'](source,NOW))
        self.assertFalse(self.ns['_source_due'](source,datetime(2026,12,19,20,tzinfo=timezone.utc)))



class OutboxTests(unittest.TestCase):
    def setUp(self):
        import ast
        import threading
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=str(Path(self.temp.name)/'outbox.db');data.migrate(self.path)
        tree=ast.parse((ROOT/'oiapp/services/alert_outbox.py').read_text())
        nodes=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0)]
        nodes += [x for x in tree.body if isinstance(x,ast.FunctionDef) and x.name in
                  ('_conn','_ensure_table','enqueue_in_transaction','process_due_alerts')]
        module=ast.fix_missing_locations(ast.Module(body=nodes,type_ignores=[]))
        self.outbox=types.ModuleType(PKG+'.services.alert_outbox')
        self.calls=[]
        self.outbox.__dict__.update(dict(__package__=PKG+'.services',DB_PATH=self.path,sqlite3=sqlite3,json=json,
            datetime=datetime,_table_ready=False,_table_lock=threading.Lock(),
            _dispatch=lambda row:(self.calls.append(row['id']) or True,None)))
        exec(compile(module,'outbox-isolated','exec'),self.outbox.__dict__)
        self.notifier=types.ModuleType(PKG+'.scanners.signal_notifier')
        self.notifier.get_config=lambda:{'enabled':True}
        self.notifier.get_source=lambda i:{'enabled':True,'query_text':'{"telegram":true}'}
        m=patch.dict(sys.modules,{self.outbox.__name__:self.outbox,self.notifier.__name__:self.notifier})
        m.start();self.addCleanup(m.stop)

    def test_atomic_dedupe_and_multiworker_delivery(self):
        now=datetime.now(timezone.utc)
        store.record('one','1',PersistenceTests.row(self),now,self.path,notify=True)
        store.record('two','1',PersistenceTests.row(self),now+timedelta(seconds=1),self.path,notify=True)
        with ThreadPoolExecutor(max_workers=2) as pool:
            list(pool.map(lambda _:self.outbox.process_due_alerts(),range(2)))
        self.assertEqual(len(self.calls),1)
        with store.connect(self.path) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM alert_outbox').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT status FROM alert_outbox').fetchone()[0],'sent')

    def test_disable_before_delivery_suppresses_external_dispatch(self):
        store.record('one','1',PersistenceTests.row(self),datetime.now(timezone.utc),self.path,notify=True)
        self.notifier.get_config=lambda:{'enabled':False}
        self.outbox.process_due_alerts()
        self.assertEqual(self.calls,[])
        with store.connect(self.path) as c:
            self.assertIn('disabled',c.execute('SELECT error FROM alert_outbox').fetchone()[0])

@unittest.skipUnless(importlib.util.find_spec('flask'),'Flask not installed')
class FlaskTests(unittest.TestCase):
    def setUp(self):
        from flask import Flask
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.path=str(Path(self.temp.name)/'routes.db')
        self.original_connect=store.connect
        self.connection_patch=patch.object(store,'connect',lambda path=None:self.original_connect(path or self.path))
        self.connection_patch.start();self.addCleanup(self.connection_patch.stop)
        data.migrate()
        with store.connect() as c:
            c.execute('CREATE TABLE watchlists(id INTEGER,name TEXT)')
            c.execute("INSERT INTO watchlists VALUES(1,'Fixture')")
            c.execute('CREATE TABLE watchlist_symbols(watchlist_id INTEGER,symbol TEXT)')
            c.execute("INSERT INTO watchlist_symbols VALUES(1,'ABC')")
        self.notifier=types.ModuleType(PKG+'.scanners.signal_notifier')
        self.notifier.__dict__.update(notifier_namespace(self.path))
        self.notifier.get_config=lambda:{'enabled':False}
        module_patch=patch.dict(sys.modules,{PKG+'.scanners.signal_notifier':self.notifier})
        module_patch.start();self.addCleanup(module_patch.stop)
        routes=importlib.import_module(PKG+'.scanners.earnings_swing')
        app=Flask(__name__,template_folder=str(ROOT/'templates'),static_folder=str(ROOT/'oiapp/static'))
        app.config['TESTING']=True
        app.register_blueprint(routes.bp)
        self.client=app.test_client()

    def test_page_loads_and_status_never_scan(self):
        with patch.object(service,'run',side_effect=AssertionError('Unexpected scan')):
            self.assertEqual(self.client.get('/earnings-swing/').status_code,200)
            self.assertEqual(self.client.get('/earnings-swing/status').status_code,200)
        with store.connect() as c:self.assertEqual(c.execute('SELECT count(*) FROM es_runs').fetchone()[0],0)

    def test_save_disabled_schedule_and_explicit_json_validation(self):
        response=self.client.post('/earnings-swing/schedule',json={'watchlist_id':1,'config':{},'interval_sec':900})
        self.assertEqual(response.status_code,201)
        self.assertEqual(response.json['enabled'],0)
        self.assertEqual(self.client.post('/earnings-swing/events',json={'symbol':'ABC'}).status_code,400)
        self.assertEqual(self.client.post('/earnings-swing/jobs',json={'action':'execute_order'}).status_code,400)

    def test_position_confirmation_and_export_audit(self):
        row=dict(PersistenceTests.row(self),source_id='fixture')
        store.record('seed','fixture',row,NOW)
        payload=dict(lifecycle_id='life1',kind='actual',status='open',instrument='test-defined-risk-option',entry_price=2.,quantity=1,max_loss=200.,fees=1.3,source='user',user_confirmed=False)
        self.assertEqual(self.client.post('/earnings-swing/positions',json=payload).status_code,400)
        payload['user_confirmed']=True
        response=self.client.post('/earnings-swing/positions',json=payload)
        self.assertEqual(response.status_code,201)
        payload.update(position_id=response.json['position_id'],status='closed')
        self.assertEqual(self.client.post('/earnings-swing/positions',json=payload).status_code,201)
        with store.connect() as c:
            self.assertEqual(c.execute('SELECT count(*) FROM es_positions').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT count(*) FROM es_position_events').fetchone()[0],2)
        exported=self.client.get('/earnings-swing/export.jsonl').get_data(as_text=True)
        self.assertTrue(all(json.loads(line)['table'].startswith('es_') for line in exported.splitlines()))


class BrokerNormalizationTests(unittest.TestCase):
    def setUp(self):
        self.module=types.ModuleType(PKG+'.services.tastytrade_feed')
        self.module.feed=types.SimpleNamespace()
        m=patch.dict(sys.modules,{self.module.__name__:self.module});m.start();self.addCleanup(m.stop)

    def raw(self):
        now=datetime.now(timezone.utc)
        stamp=int(now.timestamp()*1000)
        return dict(ok=True,by_expiry={'2027-02-19':[dict(type='call',strike=100.,bid=5.,ask=5.1,
            iv=.3,delta=.6,oi=1000,bid_time=stamp,ask_time=stamp,contract_multiplier=100,root_symbol='ABC',underlying_symbol='ABC')]})

    def test_preserves_provider_quote_time_and_iv_units(self):
        raw=self.raw();stamp=raw['by_expiry']['2027-02-19'][0]['bid_time']
        self.module.feed.get_multi_expiry_chain_snapshot=lambda *a,**k:raw
        self.module.feed.get_snapshot=lambda *a,**k:dict(status='live',last=100.,updated_at=datetime.fromtimestamp(stamp/1000,timezone.utc).isoformat())
        result=data.collect_chain('ABC',engine.policy({}),save=False)
        self.assertEqual(result['contracts'][0]['iv'],.3)
        self.assertEqual(result['contracts'][0]['quote_time'],result['underlying_quote_time'])
        self.assertEqual(result['source'],'tastytrade')

    def test_quote_budget_rotates_even_after_provider_failures(self):
        self.module.feed.get_multi_expiry_chain_snapshot=lambda *a,**k:dict(ok=False)
        self.module.feed.get_snapshot=lambda *a,**k:dict(status='error')
        with tempfile.TemporaryDirectory() as folder:
            path=str(Path(folder)/'quotes.db');data.migrate(path)
            self.assertIsNone(data.collect_chain('AAA',engine.policy({}),path,save=True))
            self.assertIsNone(data.collect_chain('BBB',engine.policy({}),path,save=True))
            self.assertEqual(data.quote_refresh_order(['BBB','AAA','CCC'],path),['CCC','AAA','BBB'])
            with store.connect(path) as c:self.assertEqual(c.execute('SELECT count(*) FROM es_market_snapshots').fetchone()[0],0)

    def test_delayed_or_timestamp_missing_feed_is_not_executable(self):
        self.module.feed.get_multi_expiry_chain_snapshot=lambda *a,**k:self.raw()
        for spot in (dict(status='error'),dict(status='live',last=100.)):
            self.module.feed.get_snapshot=lambda *a,**k:spot
            self.assertIsNone(data.collect_chain('ABC',engine.policy({}),save=False))

@unittest.skipUnless(importlib.util.find_spec('pandas_market_calendars'),'pandas_market_calendars not installed')
class RealCalendarTests(unittest.TestCase):
    def test_actual_exchange_holiday_and_early_close(self):
        self.assertFalse(calendar.is_open('2026-11-26T11:00:00-05:00'))
        self.assertFalse(calendar.is_open('2026-11-27T13:01:00-05:00'))
        self.assertEqual(calendar.reaction('2026-11-27T13:01:00-05:00')[0],'2026-11-30')


if __name__=='__main__':unittest.main(verbosity=2)
