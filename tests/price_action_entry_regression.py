"""Six mirrored MTF patterns, causal close confirmation, native data and builder integration."""
import importlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('_pa_entry_fixture',ROOT/'tests/mother_range_regression.py')
fx=importlib.util.module_from_spec(spec);spec.loader.exec_module(fx)
engine=importlib.import_module(fx.PKG+'.services.price_action_entry')
bars=fx.engine
ET=fx.ET


def grid(tf,before):
    starts=[]
    for row in fx.calendar().loc['2026-11-01':'2026-12-21'].itertuples():
        starts.extend(pd.date_range(row.market_open,row.market_close,freq=tf,inclusive='left'))
    return pd.DatetimeIndex([t for t in starts if t<before]).tz_convert(ET)


def context(pattern='reclaim',side='bull',small=False):
    setup_tf,entry_tf=('15m','2m') if small else ('1h','5m')
    at=pd.Timestamp('2026-12-21 10:00' if small else '2026-12-21 09:30',tz=ET)
    baseline=(105,110,100,105) if pattern=='reclaim' else (99,100,98,99.5)
    indices=grid('15min' if small else '1h',at)[-65:]
    f=fx.frame([baseline]*len(indices),indices)
    candidate=(101,102,99,100.5) if pattern=='reclaim' else (99.7,102,99.5,101)
    f.loc[at]=candidate
    closed=at+pd.Timedelta(minutes=15 if small else 60)
    start=closed.ceil('2min') if small else closed
    rows=([(100.5,100.7,100.05,100.2),(100.2,100.3,100.,100.1),(100.1,100.9,100.05,100.8)]
          if pattern=='reclaim' else [(100.2,100.3,100.,100.2),(100.2,100.6,100.05,100.5)])
    step=pd.Timedelta(minutes=2 if small else 5)
    times=pd.date_range(start,periods=len(rows),freq=step)
    h=fx.frame(rows,times)
    h.loc[start-step]=(100,100.1,99.9,100)
    h=h.sort_index()
    now=times[-1]+step+pd.Timedelta(seconds=1)
    return make_ctx(f,h,setup_tf,entry_tf,now,side)


def impulse(side='bull'):
    at=pd.Timestamp('2026-12-18 14:30',tz=ET)
    idx=grid('1h',at)[-60:]
    f=fx.frame([(100,100.5,99.5,100)]*len(idx),idx)
    f.loc[at]=(99.5,103,99,102.8)
    f.loc[at+pd.Timedelta(hours=1)]=(102.5,102.8,101.5,102.)
    h=fx.frame([(102,102.2,101.9,102),(102.7,103,102.4,102.9),
                (102.9,102.95,102.79,102.85),(102.85,103.1,102.8,103.)],
               [pd.Timestamp('2026-12-18 15:55',tz=ET),*pd.date_range('2026-12-21 09:30',periods=3,freq='5min',tz=ET)])
    return make_ctx(f,h,'1h','5m',pd.Timestamp('2026-12-21 09:46',tz=ET),side)


def make_ctx(f,h,setup,entry,now,side='bull'):
    if side=='bear':
        for x in (f,h):
            old=x.copy();x['Open']=220-old.Open;x['Close']=220-old.Close
            x['High']=220-old.Low;x['Low']=220-old.High
    return dict(symbol='FIXTURE',_price_action_asof=now,timeframes={tf:dict(series={k.lower():v[k] for k in v.columns}) for tf,v in [(setup,f),(entry,h)]})


def config(pattern='reclaim',side='bull',small=False,**changes):
    d=dict(pattern=pattern,side=side,setup_tf='15m' if small else '1h',entry_tf='2m' if small else '5m')
    d.update(changes)
    return engine.Settings(**d)


class EntryTests(unittest.TestCase):
    def setUp(self):
        p=patch.object(bars,'schedule_for',fx.calendar);p.start();self.addCleanup(p.stop)

    def test_all_six_confirm_only_on_the_completed_entry_candle(self):
        for pattern in engine.PATTERNS:
            for side in ('bull','bear'):
                with self.subTest(pattern=pattern,side=side):
                    ctx=impulse(side) if pattern=='impulse_inside' else context(pattern,side)
                    r=engine.analyze(ctx,config(pattern,side))
                    self.assertTrue(r['match'],r);self.assertEqual(r['signal_age'],0)
                    self.assertGreater(r['risk_distance'],0);self.assertEqual(len(r['event_id']),24)
                    self.assertLess(r['setup_time'],r['signal_time'])
                    self.assertEqual(r['data_status'],'OK')

    def test_actual_fifteen_minute_to_two_minute_entry(self):
        r=engine.analyze(context(small=True),config(small=True))
        self.assertTrue(r['match'],r);self.assertIn('10:22:00',r['signal_time'])

    def test_reclaim_requires_reclaimed_setup_and_higher_low(self):
        ctx=context();ctx['timeframes']['1h']['series']['close'].iloc[-1]=99.9
        self.assertFalse(engine.analyze(ctx,config())['match'])
        ctx=context();ctx['timeframes']['5m']['series']['low'].iloc[-2]=98.9
        self.assertFalse(engine.analyze(ctx,config())['match'])

    def test_wicks_equal_closes_or_same_bar_retest_break_do_not_confirm(self):
        for pattern in ('reclaim','break_retest'):
            ctx=context(pattern);s=ctx['timeframes']['5m']['series']
            s['high'].iloc[-1]=110
            s['close'].iloc[-1]=100.7 if pattern=='reclaim' else 100.3
            self.assertFalse(engine.analyze(ctx,config(pattern))['match'])
        ctx=context('break_retest');ctx['_price_action_asof']-=pd.Timedelta(minutes=5)
        self.assertFalse(engine.analyze(ctx,config('break_retest'))['match'])

    def test_impulse_requires_cross_then_later_retest_then_later_confirmation(self):
        ctx=impulse();ctx['_price_action_asof']-=pd.Timedelta(minutes=5)
        self.assertFalse(engine.analyze(ctx,config('impulse_inside'))['match'])
        ctx=impulse();ctx['timeframes']['5m']['series']['low'].iloc[-2]=103.
        ctx['timeframes']['5m']['series']['open'].iloc[-2]=103.1
        ctx['timeframes']['5m']['series']['high'].iloc[-2]=103.2
        ctx['timeframes']['5m']['series']['close'].iloc[-2]=103.1
        self.assertFalse(engine.analyze(ctx,config('impulse_inside'))['match'])

    def test_weak_or_deep_impulse_consolidation_cannot_qualify(self):
        ctx=impulse();ctx['timeframes']['1h']['series']['low'].iloc[-1]=99.5
        self.assertFalse(engine.analyze(ctx,config('impulse_inside'))['match'])
        ctx=impulse();ctx['timeframes']['1h']['series']['open'].iloc[-2]=102.7
        self.assertFalse(engine.analyze(ctx,config('impulse_inside'))['match'])
        self.assertFalse(engine.analyze(impulse(),config('impulse_inside',strength=5))['match'])

    def test_invalidation_of_first_retest_cannot_move_the_reference(self):
        ctx=context('break_retest');ctx['timeframes']['5m']['series']['low'].iloc[-1]=99.9
        self.assertFalse(engine.analyze(ctx,config('break_retest'))['match'])

    def test_forming_setup_and_entry_bars_cannot_enter_the_signal(self):
        ctx=context();ctx['_price_action_asof']-=pd.Timedelta(minutes=1)
        self.assertFalse(engine.analyze(ctx,config())['match'])
        ctx=context();f=ctx['timeframes']['1h']['series']
        for k,v in [('open',100),('high',float('nan')),('low',1),('close',float('nan'))]:
            f[k].loc[pd.Timestamp('2026-12-21 10:30',tz=ET)]=v
        self.assertTrue(engine.analyze(ctx,config())['match'])

    def test_stale_duplicate_missing_or_misaligned_candles_fail_closed(self):
        ctx=context();ctx['_price_action_asof']+=pd.Timedelta(minutes=5)
        self.assertFalse(engine.analyze(ctx,config())['match'])
        ctx=context()
        for key in ctx['timeframes']['5m']['series']:
            ctx['timeframes']['5m']['series'][key]=ctx['timeframes']['5m']['series'][key].iloc[[0,1,3]]
        self.assertFalse(engine.analyze(ctx,config())['match'])
        ctx=context()
        for key,s in ctx['timeframes']['5m']['series'].items():
            s.index=s.index+pd.Timedelta(minutes=1)
        self.assertFalse(engine.analyze(ctx,config())['match'])

    def test_expiry_is_measured_in_entry_bars(self):
        ctx=context();r=engine.analyze(ctx,config(max_wait=3))
        self.assertTrue(r['match'])
        for k,s in ctx['timeframes']['5m']['series'].items():
            s.loc[pd.Timestamp('2026-12-21 10:45',tz=ET)]=dict(open=100.8,high=101,low=100.2,close=100.9)[k]
        ctx['_price_action_asof']+=pd.Timedelta(minutes=5)
        ctx.pop('_mother_frames',None)
        self.assertFalse(engine.analyze(ctx,config(max_wait=3))['match'])

    def test_shift_replays_entry_close_without_future_setup(self):
        ctx=context();self.assertFalse(engine.analyze(ctx,config(),shift=1)['match'])
        self.assertFalse(engine.analyze(ctx,config(),shift=1000)['match'])

    def test_event_identity_is_stable_and_all_output_fields_share_one_calculation(self):
        ctx=context();values=['reclaim','bull','1h','5m']
        with patch.object(engine,'analyze',wraps=engine.analyze) as work:
            event=engine.query_value(ctx,'event_id',values)
            engine.query_value(ctx,'invalidation',values);engine.query_value(ctx,'room_r',values)
            self.assertEqual(work.call_count,1)
        self.assertEqual(event,engine.query_value(context(),'event_id',values))

    def test_room_r_is_observed_and_advisory_not_a_match_filter(self):
        r=engine.analyze(context('break_retest'),config('break_retest'))
        self.assertTrue(r['match']);self.assertEqual(r['next_level'],102)
        self.assertAlmostEqual(r['room_r'],(102-100.5)/.5)

    def test_replay_cannot_see_a_later_completed_setup_candle(self):
        original=context();expected=engine.analyze(original,config())
        ctx=context();series=ctx['timeframes']['5m']['series']
        for k,s in series.items():
            for t in pd.date_range('2026-12-21 10:45',periods=9,freq='5min',tz=ET):
                s.loc[t]=dict(open=100.8,high=101.,low=100.7,close=100.8)[k]
        for k,s in ctx['timeframes']['1h']['series'].items():
            s.loc[pd.Timestamp('2026-12-21 10:30',tz=ET)]=dict(open=100,high=120,low=90,close=115)[k]
        ctx['_price_action_asof']=pd.Timestamp('2026-12-21 11:31',tz=ET)
        replay=engine.analyze(ctx,config(),shift=9)
        self.assertTrue(replay['match'],replay)
        self.assertEqual(replay['level'],expected['level'])
        self.assertEqual(replay['event_id'],expected['event_id'])

    def test_newer_inside_setup_supersedes_reference_before_break(self):
        c=config('impulse_inside')
        f=fx.frame([(102.7,103,102.4,102.9),(102.9,102.95,102.79,102.85),(102.85,103.1,102.8,103)],
                   pd.date_range('2026-12-21 09:30',periods=3,freq='5min',tz=ET))
        f['_closed_at']=f.index+pd.Timedelta(minutes=5)
        event,status=engine.sequence(f,102.8,101.5,c,next_setup=pd.Timestamp('2026-12-21 09:34',tz=ET),prior_close=102)
        self.assertIsNone(event);self.assertIn('Superseded',status)

    def test_invalid_parameters_and_unknown_fields_raise(self):
        for values in [['bad'],['reclaim','long'],['reclaim','bull','2m','15m'],
                       ['reclaim','bull','1h','1h'],['reclaim','bull','1h','5m',0],
                       ['reclaim','bull','1h','5m',20,2],['reclaim','bull','1h','5m',20,12,-1]]:
            with self.subTest(values=values),self.assertRaises(ValueError):engine.settings(values)
        with self.assertRaises(ValueError):engine.query_value(context(),'not_a_field')


@unittest.skipUnless(importlib.util.find_spec('flask'),'Full builder dependencies run in CI')
class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec=importlib.util.spec_from_file_location('_pa_entry_sb',ROOT/'tests/mtf_sweep_cisd_regression.py')
        fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
        cls.sb=fixture.builder();cls.bars=fixture.module('services.mother_range')

    def test_six_presets_parse_and_discover_both_timeframes(self):
        self.assertEqual(len(engine.PRESETS),6)
        for p in engine.PRESETS:
            root=self.sb._parse_query(p['query_text'])
            self.assertEqual(set(self.sb._required_timeframes(root)),{'1d','15m','2m'})
            self.assertTrue(self.sb._price_only_filter(root))
            for col in p['columns']:self.sb._parse_query(col['expr'])
        for query,tfs in [('PriceActionEntry("match", "reclaim", "bull", "1w", "1h")',{'1d','1w','1h'}),
                          ('PriceActionEntry("match", "break_retest", "bear", "4h", "15m")',{'1d','4h','15m'})]:
            self.assertEqual(set(self.sb._required_timeframes(self.sb._parse_query(query))),tfs)

    def test_production_evaluator_returns_six_correct_sides(self):
        for pattern in engine.PATTERNS:
            for side in ('bull','bear'):
                ctx=impulse(side) if pattern=='impulse_inside' else context(pattern,side)
                query=engine.expression(pattern=pattern,side=side,setup='1h',entry='5m')
                with patch.object(self.bars,'schedule_for',fx.calendar):
                    self.assertTrue(self.sb._eval(self.sb._parse_query(query),ctx),(pattern,side))

    def test_presets_seed_with_columns_preserving_custom_columns(self):
        with sqlite3.connect(':memory:') as con:
            con.execute('CREATE TABLE scanner_definitions(name TEXT UNIQUE,description TEXT,query_text TEXT,builder_json TEXT,benchmark TEXT,created_at TEXT,updated_at TEXT,result_columns_json TEXT)')
            self.sb._seed_builtin_scanners(con)
            for preset in engine.PRESETS:
                row=con.execute('SELECT query_text,result_columns_json FROM scanner_definitions WHERE name=?',(preset['name'],)).fetchone()
                self.assertEqual(row[0],preset['query_text']);self.assertIn('Entry close',[c['label'] for c in json.loads(row[1])])
            con.execute('UPDATE scanner_definitions SET result_columns_json=? WHERE name=?',('[{"label":"My column","expr":"symbol"}]',engine.PRESETS[0]['name']))
            self.sb._seed_builtin_scanners(con)
            self.assertEqual(json.loads(con.execute('SELECT result_columns_json FROM scanner_definitions WHERE name=?',(engine.PRESETS[0]['name'],)).fetchone()[0])[0]['label'],'My column')

    def test_shared_help_and_native_two_minute_interval(self):
        meta=next(m for m in self.sb.FUNCTION_CATALOG if m['name']=='PriceActionEntry')
        self.assertEqual({f['name'] for f in meta['fields']},set(engine.FIELDS))
        self.assertEqual(self.sb._tf_interval_period('2m'),('2m','59d',None))
        self.assertEqual(self.sb._normalize_tf('2min'),'2m')
        for example in meta['examples']:self.sb._parse_query(example)


if __name__=='__main__':unittest.main()
