"""Synthetic causal price-action tests; no providers, orders or production DB."""
import importlib.util
from pathlib import Path
import sqlite3
import unittest
from unittest.mock import patch
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('_pa_fixture', ROOT/'tests/mtf_sweep_cisd_regression.py')
fixture = importlib.util.module_from_spec(spec); spec.loader.exec_module(fixture)
engine = fixture.module('services.price_action_patterns')
presets = fixture.module('services.price_action_presets')


def sequence_rows():
    return [(108,111,107,110), (110,116,109,115), (115,120,114,117),
            (117,118,113,114), (114,116,112,115), (115,116,110,111),
            (111,112,107,108), (108,117,108,116), (116,119,115,118),
            (118,123,117,122)]


def flag_rows():
    return ([(100+2*i,102+2*i,100+2*i,102+2*i) for i in range(10)] +
            [(119,120,116,117), (117,118,113,114), (114,116,110,112),
             (112,117,111,116), (116,119,115,118), (118,122,117,121)])


def mirror(rows):
    return [(220-o,220-l,220-h,220-c) for o,h,l,c in rows]


def frame(rows, tf='1h'):
    n=len(rows)
    if tf in ('2m','5m','15m','1h','2h','4h'):
        minutes={'2m':2,'5m':5,'15m':15,'1h':60,'2h':120,'4h':240}[tf]
        # One valid session bucket per day avoids synthetic overnight bars.
        idx=pd.bdate_range('2026-10-01',periods=n).tz_localize('America/New_York')+pd.Timedelta(hours=9,minutes=30)
    else:
        freq={'1d':'B','1w':'W-MON','1m':'MS','3m':'QS'}[tf]
        idx=pd.date_range('2026-10-01' if tf=='1d' else '2020-01-01',periods=n,freq=freq)
    f=pd.DataFrame(rows,index=idx,columns=['Open','High','Low','Close'],dtype=float)
    f['_closed_at']=pd.date_range('2020-01-01',periods=n,tz='UTC')
    return f


def ctx(rows,tf='1h'):
    f=frame(rows,tf)
    return {'_price_action_asof':pd.Timestamp('2026-12-21 13:00',tz='America/New_York'),
            'symbol':'FIXTURE','timeframes':{tf:{'series':{k.lower():f[k] for k in ('Open','High','Low','Close')}}}}


class SequenceTests(unittest.TestCase):
    def scan(self,rows=None,sign=1,wait=5,age=0,pivot=2):
        return engine.scan_sequence(frame(sequence_rows() if rows is None else rows),sign,20,wait,age,pivot)

    def test_bullish_strict_sequence(self):
        r=self.scan();self.assertTrue(r['match']);self.assertEqual(r['structure_level'],120)
        self.assertEqual(r['cisd_level'],115);self.assertEqual(r['invalidation'],107)
        self.assertLess(pd.Timestamp(r['cisd_time']),pd.Timestamp(r['mss_time']))

    def test_bearish_mirror(self):
        r=self.scan(mirror(sequence_rows()),-1);self.assertTrue(r['match'])
        self.assertEqual(r['structure_level'],100);self.assertEqual(r['direction'],'Bearish')

    def test_cisd_without_mss_stays_pending(self):
        r=self.scan(sequence_rows()[:-1]);self.assertFalse(r['match']);self.assertEqual(r['status'],'CISD / awaiting MSS')

    def test_same_bar_cisd_and_mss_rejected(self):
        rows=sequence_rows()[:8];rows[-1]=(108,123,108,122)
        self.assertFalse(self.scan(rows)['match'])

    def test_wick_only_structure_break_rejected(self):
        rows=sequence_rows();rows[-1]=(118,123,117,119)
        self.assertFalse(self.scan(rows)['match'])

    def test_close_at_structure_rejected(self):
        rows=sequence_rows();rows[-1]=(118,123,117,120)
        self.assertFalse(self.scan(rows)['match'])

    def test_mss_before_cisd_is_not_a_sequence(self):
        rows=sequence_rows()[:8];rows[5]=(115,124,110,123);rows[6]=(123,124,107,108)
        self.assertFalse(self.scan(rows)['match'])

    def test_invalidation_before_mss(self):
        rows=sequence_rows();rows[8]=(116,119,106,118)
        self.assertFalse(self.scan(rows)['match'])

    def test_stop_and_mss_on_same_bar_rejected(self):
        rows=sequence_rows();rows[-1]=(118,123,106,122)
        self.assertFalse(self.scan(rows)['match'])

    def test_timeout(self):
        self.assertFalse(self.scan(wait=1)['match']);self.assertTrue(self.scan(wait=2)['match'])

    def test_mss_can_be_fifth_candle_after_cisd(self):
        rows=sequence_rows()[:-1]+[(118,119,115,118)]*3+[sequence_rows()[-1]]
        self.assertTrue(self.scan(rows,wait=5)['match'])
        self.assertFalse(self.scan(rows,wait=4)['match'])

    def test_cisd_only_requires_no_pivot_or_mss(self):
        rows=[(101,103,100,102),(105,106,101,102),(102,104,100,101),(101,107,100.5,106)]
        for sign,data in ((1,rows),(-1,mirror(rows))):
            result=engine.scan_sequence(frame(data),sign,20,5,0,2,False)
            self.assertTrue(result['match']);self.assertEqual(result['status'],'CISD confirmed')
            self.assertIsNone(result['mss_time']);self.assertIsNone(result['structure_level'])
            self.assertFalse(engine.scan_sequence(frame(data),sign,20,5,0,2,True)['match'])

    def test_cisd_only_age_and_invalidation(self):
        rows=sequence_rows()[:8]
        self.assertTrue(engine.scan_sequence(frame(rows),1,20,5,0,2,False)['match'])
        rows.append((116,119,115,118))
        self.assertFalse(engine.scan_sequence(frame(rows),1,20,5,0,2,False)['match'])
        self.assertTrue(engine.scan_sequence(frame(rows),1,20,5,1,2,False)['match'])
        rows[-1]=(116,119,106,118)
        self.assertFalse(engine.scan_sequence(frame(rows),1,20,5,1,2,False)['match'])

    def test_age_and_post_confirmation_stop(self):
        rows=sequence_rows()+[(122,124,121,123)]
        self.assertFalse(self.scan(rows)['match']);self.assertTrue(self.scan(rows,age=1)['match'])
        rows[-1]=(122,124,106,123);self.assertFalse(self.scan(rows,age=1)['match'])

    def test_structure_frozen_at_cisd(self):
        rows=sequence_rows();rows[8]=(116,125,115,118)
        r=self.scan(rows);self.assertTrue(r['match']);self.assertEqual(r['structure_level'],120)

    def test_no_pivot_cannot_use_future_pivot(self):
        rows=[(100+i,102+i,99+i,101+i) for i in range(6)] + [(107,108,104,105),(105,110,104,109),(109,115,108,114)]
        self.assertFalse(self.scan(rows)['match'])

    def test_prefix_is_causal(self):
        for n in range(7,10):self.assertFalse(self.scan(sequence_rows()[:n])['match'])
        self.assertTrue(self.scan()['match'])

    def test_deterministic_event_id(self):
        self.assertEqual(self.scan()['event_id'],self.scan()['event_id'])
        self.assertNotEqual(self.scan()['event_id'],self.scan(mirror(sequence_rows()),-1)['event_id'])


class FlagTests(unittest.TestCase):
    def test_exact_pole_threshold_is_inclusive(self):
        self.assertTrue(engine.flag_result(ctx(flag_rows(),'1d'),'bull',20,10,5,50)['breakout'])

    def test_flags_on_all_supported_timeframes(self):
        for tf in engine.TIMEFRAMES:
            self.assertTrue(engine.flag_result(ctx(flag_rows(),tf),'bull',8,10,5,50,tf)['breakout'],tf)

    def test_both_directions_exact_fifty_percent(self):
        for side,rows in [('bull',flag_rows()),('bear',mirror(flag_rows()))]:
            r=engine.flag_result(ctx(rows,'1d'),side,8,10,5,50)
            self.assertTrue(r['breakout']);self.assertEqual(r['retrace_pct'],50)

    def test_deep_wick_rejected_even_if_close_is_shallow(self):
        rows=flag_rows();rows[12]=(114,116,109.9,112)
        for side,data in [('bull',rows),('bear',mirror(rows))]:
            self.assertFalse(engine.flag_result(ctx(data,'1d'),side,8,10,5,50)['detected'])

    def test_signal_candle_retracement_is_checked(self):
        rows=flag_rows();rows[-1]=(118,122,109,121)
        self.assertFalse(engine.flag_result(ctx(rows,'1d'),'bull',8,10,5,50)['breakout'])

    def test_touch_or_wick_is_not_close_breakout(self):
        for close in (119,120):
            rows=flag_rows();rows[-1]=(118,122,117,close)
            self.assertFalse(engine.flag_result(ctx(rows,'1d'),'bull',8,10,5,50)['breakout'])

    def test_smaller_limit_and_invalid_larger_limit(self):
        self.assertFalse(engine.flag_result(ctx(flag_rows(),'1d'),'bull',8,10,5,40)['detected'])
        for limit in (0,-1,51,float('nan')):
            with self.assertRaises(ValueError):engine.flag_result(ctx(flag_rows(),'1d'),'bull',8,10,5,limit)

    def test_opposite_pole_and_short_history(self):
        self.assertFalse(engine.flag_result(ctx(flag_rows(),'1d'),'bear',8,10,5,50)['detected'])
        self.assertFalse(engine.flag_result(ctx(flag_rows()[:8],'1d'),'bull',8,10,5,50)['detected'])


class CompletionTests(unittest.TestCase):
    def test_all_supported_timeframes_and_info(self):
        for tf in engine.TIMEFRAMES:
            with self.subTest(tf=tf):
                c=ctx(sequence_rows(),tf)
                # Use NYSE sessions (Jan 1 is deliberately a holiday).
                if tf=='1d':
                    for s in c['timeframes'][tf]['series'].values():s.index=pd.bdate_range('2020-01-06',periods=len(s))
                self.assertTrue(engine.sequence_value(c,tf=tf),tf)

    def test_latest_forming_bar_excluded_for_every_timeframe(self):
        stamps={'2m':'2026-12-21 12:59','5m':'2026-12-21 12:58','15m':'2026-12-21 12:50','1h':'2026-12-21 12:30',
                '2h':'2026-12-21 12:00','4h':'2026-12-21 12:00','1d':'2026-12-21',
                '1w':'2026-12-21','1m':'2026-12-01','3m':'2026-10-01'}
        for tf,stamp in stamps.items():
            c=ctx(sequence_rows(),tf)
            for s in c['timeframes'][tf]['series'].values():
                index=list(s.index);index[-1]=pd.Timestamp(stamp,tz=index[-1].tzinfo);s.index=pd.DatetimeIndex(index)
            self.assertFalse(engine.sequence_value(c,tf=tf),tf)

    def test_intraday_exact_close_and_early_close(self):
        for now,expected in [('2026-11-27 12:59',0),('2026-11-27 13:00',1)]:
            c=ctx([(100,102,99,101)])
            for s in c['timeframes']['1h']['series'].values():s.index=pd.DatetimeIndex(['2026-11-27 12:30'],tz='America/New_York')
            c['_price_action_asof']=pd.Timestamp(now,tz='America/New_York')
            f,_=engine.completed_frame(c,'1h');self.assertEqual(0 if f is None else len(f),expected)

    def test_current_week_completes_on_holiday_thursday_close(self):
        c=ctx([(100,102,99,101)],'1w')
        for s in c['timeframes']['1w']['series'].values():s.index=pd.DatetimeIndex(['2026-12-21'])
        c['_price_action_asof']=pd.Timestamp('2026-12-24 13:00',tz='America/New_York')
        f,status=engine.completed_frame(c,'1w');self.assertEqual(status,'OK');self.assertEqual(len(f),1)

    def test_invalid_duplicate_and_nan_inputs_fail_closed(self):
        for mode in ('duplicate','nan','rangeindex'):
            c=ctx(sequence_rows())
            for s in c['timeframes']['1h']['series'].values():
                if mode=='duplicate':s.index=pd.DatetimeIndex([s.index[0]]*len(s))
                elif mode=='rangeindex':s.index=pd.RangeIndex(len(s))
                else:s.iloc[0]=float('nan')
            self.assertFalse(engine.sequence_value(c))

    def test_shift_steps_completed_bars(self):
        self.assertTrue(engine.sequence_value(ctx(sequence_rows())))
        self.assertFalse(engine.sequence_value(ctx(sequence_rows()),shift=1))

    def test_bad_settings_rejected(self):
        for kwargs in ({'side':'sideways'},{'tf':'7m'},{'lookback':5.2},{'max_wait':0},{'pivot_bars':0},{'field':'unknown'}):
            with self.assertRaises(ValueError):engine.sequence_value(ctx(sequence_rows()),**kwargs)


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.sb=fixture.builder()

    def test_boolean_parser_and_timeframe_discovery(self):
        for tf in engine.TIMEFRAMES:
            root=self.sb._parse_query(f'CISDThenMSS("bull", "{tf}", 20, 5)')
            self.assertIn(tf,self.sb._required_timeframes(root));self.assertTrue(self.sb._price_only_filter(root))
        root=self.sb._parse_query('CISDThenMSS()')
        self.assertIn('1h',self.sb._required_timeframes(root));self.assertTrue(self.sb._eval(root,ctx(sequence_rows())))

    def test_output_fields_share_one_sequence_computation(self):
        c=ctx(sequence_rows())
        with patch.object(engine,'scan_sequence',wraps=engine.scan_sequence) as run:
            self.assertTrue(self.sb._eval(self.sb._parse_query(presets.expression()),c))
            for col in self.sb._parse_column_nodes(presets.columns()):
                self.assertFalse(col.get('error'),col)
            result=self.sb._eval_result_columns(c,self.sb._parse_column_nodes(presets.columns()))
            self.assertNotIn('_errors',result);self.assertEqual(result['Frozen MSS Level'],120)
            self.assertEqual(run.call_count,1)

    def test_all_presets_and_columns_parse(self):
        for preset in presets.PRESETS:
            self.sb._parse_query(preset['query_text'])
            for col in self.sb._parse_column_nodes(preset.get('columns',[])):
                self.assertFalse(col.get('error'),col)

    def test_info_timeframe_discovery_and_shift(self):
        node=self.sb._parse_query('CISDThenMSSInfo("match", "bear", "4h")')
        self.assertIn('4h',self.sb._required_timeframes(node))
        self.assertTrue(self.sb._eval(node,ctx(mirror(sequence_rows()),'4h')))
        node=self.sb._parse_query('Shift(CISDThenMSS("bull", "1h"), 1)')
        self.assertFalse(self.sb._eval(node,ctx(sequence_rows())))

    def test_false_parameter_and_let_and_cache_isolation(self):
        c=ctx(sequence_rows()[:8])
        for flag in ('false','0','"false"'):
            query=f'CISDThenMSS("bull", "1h", 20, 5, 0, 2, {flag})'
            node=self.sb._parse_query(query);self.assertTrue(self.sb._price_only_filter(node))
            self.assertTrue(self.sb._eval(node,c))
        node=self.sb._parse_query('let need_mss = false; CISDThenMSS("bull", "1h", 20, 5, 0, 2, need_mss)')
        self.assertTrue(self.sb._eval(node,c))
        node=self.sb._parse_query('CISDThenMSS("bull", "1h", 20, 5, 0, 2, true)')
        self.assertFalse(self.sb._eval(node,c))
        info=self.sb._parse_query('CISDThenMSSInfo("mss_time", "bull", "1h", 20, 5, 0, 2, false)')
        self.assertIsNone(self.sb._eval(info,c))
        with self.assertRaises(ValueError):engine.sequence_value(c,require_mss='maybe')

    def test_flag_aliases_price_only_and_parser(self):
        for name,rows in [('IsBullFlag',flag_rows()),('is_bull_flag',flag_rows()),('IsBearFlag',mirror(flag_rows())),('is_bear_flag',mirror(flag_rows()))]:
            node=self.sb._parse_query(f'{name}(8, 10, 5, 50, "1d")')
            self.assertTrue(self.sb._price_only_filter(node));self.assertTrue(self.sb._eval(node,ctx(rows,'1d')))

    def test_presets_seed_with_columns_preserving_customizations(self):
        with sqlite3.connect(':memory:') as con:
            con.execute('CREATE TABLE scanner_definitions(name TEXT UNIQUE,description TEXT,query_text TEXT,builder_json TEXT,benchmark TEXT,created_at TEXT,updated_at TEXT,result_columns_json TEXT)')
            self.sb._seed_builtin_scanners(con)
            name=presets.PRESETS[0]['name']
            cols=con.execute('SELECT result_columns_json FROM scanner_definitions WHERE name=?',(name,)).fetchone()[0]
            self.assertIn('Frozen MSS Level',cols)
            con.execute('UPDATE scanner_definitions SET result_columns_json=? WHERE name=?',('[{"label":"Custom","expr":"symbol"}]',name))
            self.sb._seed_builtin_scanners(con)
            self.assertIn('Custom',con.execute('SELECT result_columns_json FROM scanner_definitions WHERE name=?',(name,)).fetchone()[0])

    def test_function_catalog_endpoint(self):
        from flask import Flask
        app=Flask(__name__);app.register_blueprint(self.sb.scanner_builder_bp)
        response=app.test_client().get('/scanner-builder/api/function_catalog')
        self.assertEqual(response.status_code,200)
        names=[x['name'] for x in response.get_json()['function_meta']]
        self.assertIn('CISDThenMSS',names);self.assertIn('CISDThenMSSInfo',names)


if __name__=='__main__': unittest.main(verbosity=2)
