"""Mother-week retention, causal hourly confirmation and real scanner integration."""
import importlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import types
import unittest
from unittest.mock import patch
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
PKG = '_mother_tests'
pkg = types.ModuleType(PKG); pkg.__path__ = [str(ROOT/'oiapp')]; sys.modules[PKG] = pkg
engine = importlib.import_module(PKG+'.services.mother_range')
patterns = importlib.import_module(PKG+'.services.price_action_patterns')
policy = importlib.import_module(PKG+'.services.alert_source_policy')
ET = 'America/New_York'
NOW = pd.Timestamp('2026-12-21 11:31', tz=ET)


def calendar(*_):
    idx = pd.bdate_range('2024-01-01', '2026-12-31').difference(pd.to_datetime(['2026-11-26','2026-12-25']))
    return pd.DataFrame(dict(market_open=[(d+pd.Timedelta(hours=9,minutes=30)).tz_localize(ET).tz_convert('UTC') for d in idx],
                             market_close=[(d+pd.Timedelta(hours=13 if str(d.date())=='2026-11-27' else 16)).tz_localize(ET).tz_convert('UTC') for d in idx]), index=idx)


def frame(rows, index):
    return pd.DataFrame(rows, columns=['Open','High','Low','Close'], index=pd.DatetimeIndex(index), dtype=float)


def baseline(f, tf='1w', count=60):
    if tf=='1w':
        idx=pd.date_range(end=f.index[0]-pd.Timedelta(weeks=1),periods=count,freq='W-FRI')
    elif tf=='1d':
        idx=calendar().index[calendar().index<f.index[0]][-count:]
    else:
        starts=[]
        for row in calendar().itertuples():
            starts.extend(pd.date_range(row.market_open,row.market_close,freq=tf,inclusive='left'))
        idx=pd.DatetimeIndex([t for t in starts if t<f.index[0]])[-count:]
    return pd.concat([frame([(100,105,95,100)]*len(idx),idx),f])


def context(now=NOW, closes=(110,116), forming=True):
    w = frame([(100,120,80,110),(105,112,90,100),(100,115,85,105)], ['2026-12-04','2026-12-11','2026-12-18'])
    w = baseline(w)
    h = frame([(110,max(111,c),min(109,c),c) for c in closes], pd.date_range('2026-12-21 09:30',periods=len(closes),freq='h',tz=ET))
    if forming:
        h.loc[pd.Timestamp('2026-12-21 11:30',tz=ET)] = [116,150,70,140]
        w.loc[pd.Timestamp('2026-12-25')] = [105,200,1,180]
    return dict(symbol='TEST',_price_action_asof=now,timeframes={tf:dict(series={col.lower():f[col] for col in f.columns}) for tf,f in [('1w',w),('1h',h)]})


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.patches=[patch.object(engine,'schedule_for',calendar),patch.object(patterns,'schedule_for',calendar)]
        for p in self.patches:p.start();self.addCleanup(p.stop)

    def test_retains_outer_mother_when_later_inside_week_expands(self):
        c=context();r=engine.evaluate(c)
        self.assertTrue(r['active']);self.assertEqual(r['inside_count'],2)
        self.assertEqual((r['mother_high'],r['mother_low']),(120,80))
        self.assertEqual((r['inside_high'],r['inside_low']),(115,85))
        self.assertTrue(r['bull_break']);self.assertFalse(r['bear_break'])
        self.assertEqual(r['signal_close'],116);self.assertIn('11:30:00',r['signal_time'])
        self.assertEqual(len(r['event_id']),24)

    def test_bearish_break_uses_inside_low_before_mother_low(self):
        r=engine.evaluate(context(closes=(90,84)))
        self.assertTrue(r['bear_break']);self.assertFalse(r['bull_break'])
        self.assertGreater(r['signal_close'],r['mother_low'])

    def test_wicks_equal_closes_and_staying_above_are_not_crosses(self):
        for closes in [(110,114),(110,115),(116,117),(90,85),(84,83)]:
            with self.subTest(closes=closes):
                c=context(closes=closes);c['timeframes']['1h']['series']['high'].iloc[1]=130
                r=engine.evaluate(c);self.assertFalse(r['bull_break']);self.assertFalse(r['bear_break'])

    def test_minimum_inside_count_and_mother_age_limit(self):
        self.assertTrue(engine.query_value(context(),'active',[52,2]))
        self.assertFalse(engine.query_value(context(),'active',[52,3]))
        self.assertFalse(engine.query_value(context(),'active',[1,1]))

    def test_outside_or_equal_boundary_resets_the_mother(self):
        for high,low in [(121,85),(120,85),(115,80),(125,75)]:
            c=context();c['timeframes']['1w']['series']['high'].loc['2026-12-18']=high
            c['timeframes']['1w']['series']['low'].loc['2026-12-18']=low
            r=engine.evaluate(c);self.assertFalse(r['active']);self.assertFalse(r['bull_break'])

    def test_weekly_gap_cannot_be_counted_as_consecutive_inside_weeks(self):
        c=context()
        for s in c['timeframes']['1w']['series'].values():s.drop(pd.Timestamp('2026-12-11'),inplace=True)
        self.assertFalse(engine.evaluate(c)['active'])

    def test_missing_last_week_or_last_hour_fails_closed(self):
        c=context()
        for s in c['timeframes']['1w']['series'].values():s.drop(pd.Timestamp('2026-12-18'),inplace=True)
        self.assertIn('Missing most recent',engine.evaluate(c)['data_status'])
        c=context()
        for s in c['timeframes']['1h']['series'].values():s.drop(pd.Timestamp('2026-12-21 10:30',tz=ET),inplace=True)
        self.assertFalse(engine.evaluate(c)['bull_break'])

    def test_friday_final_hour_uses_prior_week_even_after_weekly_close(self):
        c=context(now=pd.Timestamp('2026-12-18 16:01',tz=ET),forming=False)
        h=frame([(110,111,109,110),(110,114,109,113)],pd.date_range('2026-12-18 14:30',periods=2,freq='h',tz=ET))
        c['timeframes']['1h']['series']={k.lower():h[k] for k in h}
        r=engine.evaluate(c)
        self.assertEqual(r['inside_high'],112);self.assertTrue(r['bull_break'])
        self.assertIn('16:00:00',r['signal_time'])

    def test_shift_steps_hourly_closes_without_using_forming_or_future_week(self):
        c=context(now=pd.Timestamp('2026-12-21 12:31',tz=ET),closes=(110,116,117),forming=False)
        self.assertFalse(engine.query_value(c,'bull_break'))
        self.assertTrue(engine.query_value(c,'bull_break',shift=1))
        self.assertFalse(engine.query_value(c,'bull_break',shift=100))

    def test_early_close_holiday_week_and_closed_final_short_hour(self):
        c=context(now=pd.Timestamp('2026-11-27 13:01',tz=ET),forming=False)
        w=frame([(100,120,80,110),(105,115,85,105)],['2026-11-13','2026-11-20'])
        h=frame([(110,111,109,110),(110,117,109,116)],pd.date_range('2026-11-27 11:30',periods=2,freq='h',tz=ET))
        w=baseline(w)
        c['timeframes']={tf:dict(series={k.lower():f[k] for k in f}) for tf,f in [('1w',w),('1h',h)]}
        r=engine.evaluate(c);self.assertTrue(r['bull_break']);self.assertIn('13:00:00',r['signal_time'])

    def test_extended_hourly_session_is_explicit_and_weekly_stays_regular(self):
        c=context(now=pd.Timestamp('2026-12-21 06:01',tz=ET),forming=False)
        h=frame([(110,111,109,110),(110,117,109,116)],pd.date_range('2026-12-21 04:00',periods=2,freq='h',tz=ET))
        c['timeframes']['1h']['series']={k.lower():h[k] for k in h}
        def windows(day,extended):
            d=pd.Timestamp(day)
            return [((d+pd.Timedelta(hours=4)).tz_localize(ET),(d+pd.Timedelta(hours=20)).tz_localize(ET))] if d in calendar().index else []
        with patch.object(policy,'current',return_value={'candle_session':'extended'}),patch.object(policy,'windows',windows):
            self.assertTrue(engine.evaluate(c)['bull_break'])

    def test_context_cache_reused_for_all_columns_and_event_id_stable(self):
        c=context()
        with patch.object(engine,'evaluate',wraps=engine.evaluate) as work:
            a=engine.query_value(c,'event_id');engine.query_value(c,'inside_high')
            self.assertEqual(work.call_count,1);self.assertEqual(a,engine.query_value(context(),'event_id'))

    def test_bad_parameters_and_unknown_fields_raise(self):
        for values in [[0],[521],[52,0],[2,3],[1.5],[52,1,2],[float('nan')]]:
            with self.subTest(values=values),self.assertRaises(ValueError):engine.query_value(context(),'active',values)
        with self.assertRaises(ValueError):engine.query_value(context(),'wrong')

    def test_invalid_completed_bar_blocks_but_invalid_forming_bar_does_not(self):
        c=context();c['timeframes']['1h']['series']['close'].iloc[-1]=float('nan')
        self.assertTrue(engine.evaluate(c)['bull_break'])
        c=context();c['timeframes']['1h']['series']['close'].iloc[1]=float('nan')
        self.assertFalse(engine.evaluate(c)['bull_break'])

    def test_daily_setup_and_hourly_trigger_are_both_parameters(self):
        c=context()
        d=baseline(frame([(100,120,80,110),(105,112,90,100),(100,115,85,105)],
                         ['2026-12-16','2026-12-17','2026-12-18']),'1d')
        c['timeframes']['1d']=dict(series={k.lower():d[k] for k in d})
        self.assertTrue(engine.query_value(c,'bull_break',['1d','1h',52,1,1.5,60]))
        self.assertEqual(engine.query_value(c,'setup_tf',['1d','1h']),'1d')
        self.assertTrue(engine.query_value(context(),'bull_break',['1w','1h']))

    def test_four_hour_setup_and_fifteen_minute_confirmation(self):
        now=pd.Timestamp('2026-12-21 14:01',tz=ET)
        setup=frame([(100,120,80,110),(105,112,90,100),(100,115,85,105)],
                    [pd.Timestamp(t,tz=ET) for t in ['2026-12-18 09:30','2026-12-18 13:30','2026-12-21 09:30']])
        # Use session-aligned 4h starts, including the shortened final bucket.
        starts=[]
        for row in calendar().itertuples():
            starts.extend(pd.date_range(row.market_open,row.market_close,freq='4h',inclusive='left'))
        idx=pd.DatetimeIndex([t for t in starts if t<setup.index[0]])[-60:]
        setup=pd.concat([frame([(100,105,95,100)]*60,idx.tz_convert(ET)),setup])
        trigger=frame([(110,111,109,110),(110,117,109,116)],pd.date_range('2026-12-21 13:30',periods=2,freq='15min',tz=ET))
        c=dict(symbol='TFTEST',_price_action_asof=now,timeframes={tf:dict(series={k.lower():f[k] for k in f}) for tf,f in [('4h',setup),('15m',trigger)]})
        self.assertTrue(engine.query_value(c,'bull_break',['4h','15m',52,1,1.5,60]))
        self.assertEqual(engine.query_value(c,'inside_high',['4h','15m']),115)
        self.assertFalse(engine.query_value(c,'bull_break',['4h','15m'],shift=1))

    def test_mother_strength_uses_sixty_PRECEDING_ranges_and_includes_exact_threshold(self):
        for size,wanted in [(14.99,False),(15,True),(16,True)]:
            f=baseline(frame([(100,100+size,100,105),(105,110,102,106)],['2026-12-11','2026-12-18']))
            r=engine.retained_range(f)
            self.assertEqual(r['active'],wanted)
            if wanted:
                self.assertEqual(r['mother_avg_range'],10)
                self.assertAlmostEqual(r['mother_range_multiple'],size/10)
        f=frame([(100,120,80,110),(100,115,85,105)],['2026-12-11','2026-12-18'])
        self.assertFalse(engine.retained_range(f)['active'])

    def test_strong_body_with_small_range_is_not_a_range_filter_substitute(self):
        c=context()
        for s in c['timeframes']['1w']['series'].values():s.loc['2026-12-04']=100
        c['timeframes']['1w']['series']['high'].loc['2026-12-04']=110
        c['timeframes']['1w']['series']['low'].loc['2026-12-04']=99
        c['timeframes']['1w']['series']['close'].loc['2026-12-04']=110
        self.assertFalse(engine.query_value(c,'bull_break'))

    def test_zero_or_insufficient_strength_baseline_never_qualifies(self):
        f=baseline(frame([(100,120,80,110),(105,115,85,105)],['2026-12-11','2026-12-18']))
        f.iloc[:60,f.columns.get_loc('High')]=100
        f.iloc[:60,f.columns.get_loc('Low')]=100
        self.assertFalse(engine.retained_range(f)['active'])
        self.assertFalse(engine.retained_range(f.iloc[1:])['active'])

    def test_settings_timeframe_order_strength_validation_and_legacy_compatibility(self):
        self.assertEqual(engine.settings([52,1]),engine.settings(['1w','1h',52,1,1.5,60]))
        for values in [['1h','1d'],['1d','1d'],['garbage','1h'],['1w','1h',52,1,0],
                       ['1w','1h',52,1,float('nan')],['1w','1h',52,1,1.5,0],['1w','1h',52,1,1.5,60,2]]:
            with self.subTest(values=values),self.assertRaises(ValueError):engine.settings(values)


@unittest.skipUnless(importlib.util.find_spec('flask'), 'Full builder dependencies are exercised in CI')
class ScannerIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec=importlib.util.spec_from_file_location('_mother_builder_fixture',ROOT/'tests/mtf_sweep_cisd_regression.py')
        fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
        cls.sb=fixture.builder();cls.real_engine=fixture.module('services.mother_range')
        cls.real_patterns=fixture.module('services.price_action_patterns')

    def test_presets_parse_request_both_timeframes_and_evaluate(self):
        for preset in engine.PRESETS:
            root=self.sb._parse_query(preset['query_text'])
            self.assertEqual(set(self.sb._required_timeframes(root)),{'1d','1w','1h'})
            self.assertTrue(self.sb._price_only_filter(root))
            with patch.object(self.real_engine,'schedule_for',calendar),patch.object(self.real_patterns,'schedule_for',calendar):
                result=self.sb._eval(root,context())
            self.assertEqual(bool(result),'Bullish' in preset['name'])

    def test_explicit_timeframe_planning_and_numeric_legacy_defaults(self):
        for text,wanted in [('MotherRange("bull_break", "4h", "15m")',{'1d','4h','15m'}),
                            ('MotherRange("bull_break", "1d", "1h")',{'1d','1h'}),
                            ('MotherRange("bull_break", 52, 1)',{'1d','1w','1h'})]:
            self.assertEqual(set(self.sb._required_timeframes(self.sb._parse_query(text))),wanted)
        with self.assertRaises(ValueError):self.sb._required_timeframes(self.sb._parse_query('MotherRange("bull_break", "1h", "1d")'))

    def test_presets_seed_with_columns_and_preserve_custom_columns(self):
        with sqlite3.connect(':memory:') as c:
            c.execute('CREATE TABLE scanner_definitions(name TEXT UNIQUE,description TEXT,query_text TEXT,builder_json TEXT,benchmark TEXT,created_at TEXT,updated_at TEXT,result_columns_json TEXT)')
            self.sb._seed_builtin_scanners(c)
            for p in engine.PRESETS:
                row=c.execute('SELECT query_text,result_columns_json FROM scanner_definitions WHERE name=?',(p['name'],)).fetchone()
                self.assertEqual(row[0],p['query_text']);self.assertIn('Inside high',[x['label'] for x in json.loads(row[1])])
            c.execute('UPDATE scanner_definitions SET result_columns_json=? WHERE name=?',('[{"label":"Custom","expr":"symbol"}]',engine.PRESETS[0]['name']))
            self.sb._seed_builtin_scanners(c)
            self.assertEqual(json.loads(c.execute('SELECT result_columns_json FROM scanner_definitions WHERE name=?',(engine.PRESETS[0]['name'],)).fetchone()[0])[0]['label'],'Custom')

    def test_catalog_contains_parameters_fields_and_copyable_examples(self):
        entry=next(e for e in self.sb.FUNCTION_CATALOG if e['name']=='MotherRange')
        self.assertEqual({f['name'] for f in entry['fields']},set(engine.FIELDS))
        self.assertTrue(entry['insert_text'].startswith('MotherRange('))
        for e in entry['examples']:self.sb._parse_query(e)


if __name__=='__main__':unittest.main()
