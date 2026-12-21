"""Synthetic, causal MTF scanner tests. No app startup or external I/O."""
import importlib
import json
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
PKG='_mtf_cisd_tests'
pkg=types.ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg
def module(name):return importlib.import_module(PKG+'.'+name)
engine=module('services.mtf_sweep_cisd');recipes=module('services.mtf_sweep_presets')
ET='America/New_York'
NOW=pd.Timestamp('2026-12-21 13:45',tz=ET)


def frame(rows,idx):
    return pd.DataFrame(rows,index=pd.DatetimeIndex(idx),columns=['Open','High','Low','Close'],dtype=float).assign(Volume=1000)


def close_times(f):
    out=f.copy()
    if out.index.tz is None:
        out['_closed_at']=[x.tz_localize(ET)+pd.Timedelta(hours=16) for x in out.index]
    else:
        out['_closed_at']=[min(x+pd.Timedelta(hours=1),x.normalize()+pd.Timedelta(hours=16)) for x in out.index]
    return out


def setup_frames(bear=False,mss=False):
    d=close_times(frame([(100,105,99,104),(104,111,103,110)],['2026-12-17','2026-12-18']))
    w=close_times(frame([(90,100,85,98),(98,111,97,110)],['2026-12-11','2026-12-18']))
    idx=list(pd.date_range('2026-12-18 09:30',periods=7,freq='h',tz=ET))+list(pd.date_range('2026-12-21 09:30',periods=4,freq='h',tz=ET))
    rows=[(106,107.2 if mss else 109,104,106)]*8+[(108,108.5,104,105),(105,105.5,102,103),(103,109,102.5,108.5)]
    if mss:rows[4]=(106,108.2,104,106)
    h=close_times(frame(rows,idx))
    if bear:
        for f in (d,w,h):
            old=f.copy();f['Open']=220-old.Open;f['Close']=220-old.Close;f['High']=220-old.Low;f['Low']=220-old.High
    return d,w,h


def real_frames():
    import pandas_market_calendars as mcal
    schedule=mcal.get_calendar('NYSE').schedule(start_date='2026-08-01',end_date='2026-12-21')
    d=frame([(90,100,85,95)]*len(schedule),schedule.index)
    d.loc['2026-12-17',['Open','High','Low','Close']]=[100,105,99,104]
    d.loc['2026-12-18',['Open','High','Low','Close']]=[104,111,103,110]
    d.loc['2026-12-21',['Open','High','Low','Close']]=[200,300,1,2]  # forming: must be ignored
    index=[]
    for _,r in schedule.tail(10).iterrows():
        t=r.market_open
        while t<r.market_close:
            index.append(t);t+=pd.Timedelta(hours=1)
    h=frame([(106,109,104,106)]*len(index),index)
    for time,values in [('10:30',[108,108.5,104,105]),('11:30',[105,105.5,102,103]),('12:30',[103,109,102.5,108.5]),('13:30',[200,500,1,2])]:
        h.loc[pd.Timestamp('2026-12-21 '+time,tz=ET),['Open','High','Low','Close']]=values
    return d,h


class BiasTests(unittest.TestCase):
    def test_all_four_exact_patterns(self):
        cases=[([(90,100,85,98),(98,110,97,108)],('Bullish','Bullish Continuation')),
               ([(100,105,90,95),(91,96,89,94)],('Bullish','Bullish Reversal')),
               ([(110,115,100,102),(102,104,90,95)],('Bearish','Bearish Continuation')),
               ([(90,105,85,100),(102,104,98,99)],('Bearish','Bearish Reversal'))]
        for rows,expected in cases:
            with self.subTest(expected=expected):self.assertEqual(engine.candle_bias(frame(rows,['2026-12-17','2026-12-18'])),expected)

    def test_equality_doji_and_missing_pattern_are_neutral(self):
        for rows in [[(90,100,85,98),(98,101,97,100)],[(90,100,85,98),(98,101,97,98)],[(100,105,90,95),(89,90,85,90)]]:
            self.assertEqual(engine.candle_bias(frame(rows,['2026-12-17','2026-12-18']))[0],'Neutral')

    def test_parameter_validation(self):
        for values in [[4],[20,0],[20,5,-1],[20,5,0,2],[20,5,0,0,2],[20,5,0,0,0,0],[float('nan')],[20.5]]:
            with self.subTest(values=values),self.assertRaises(ValueError):engine.settings(values)


class SequenceTests(unittest.TestCase):
    def scan(self,bear=False,mss=False,c=None,change=None):
        d,w,h=setup_frames(bear,mss)
        if change:change(d,w,h)
        return engine.scan_completed(d,w,h,c or engine.Settings(),NOW)

    def test_bullish_first_delivery_open_and_low_rr_retained(self):
        r=self.scan()
        self.assertTrue(r['match']);self.assertEqual(r['alignment'],'Aligned Bullish')
        self.assertEqual(r['cisd_level'],108);self.assertEqual(r['sweep_level'],103)
        self.assertEqual(r['entry'],108.5);self.assertLess(r['invalidation'],102)
        self.assertLess(r['rr'],1);self.assertIn('retained',r['rr_warning'])

    def test_bearish_symmetry(self):
        r=self.scan(bear=True)
        self.assertTrue(r['match']);self.assertEqual(r['alignment'],'Aligned Bearish')
        self.assertEqual(r['cisd_level'],112);self.assertEqual(r['sweep_level'],117)
        self.assertGreater(r['invalidation'],118)

    def test_intrabar_wick_and_equal_close_are_not_cisd(self):
        for close in (107.9,108.):
            def change(d,w,h):h.loc[h.index[-1],'Close']=close
            r=self.scan(change=change)
            self.assertFalse(r['match']);self.assertFalse(r['cisd_triggered']);self.assertTrue(r['pending_sweep'])

    def test_a_level_touch_is_not_a_sweep(self):
        def change(d,w,h):
            h['Low']=103.;h.loc[h.index[-1],'Low']=103.2
            h.loc[h.index[-2],['Open','Close']]=[105,103.5]
        r=self.scan(change=change)
        self.assertFalse(r['cisd_triggered'])

    def test_countertrend_is_opt_in_with_warning(self):
        def change(d,w,h):w.loc[:,['Open','High','Low','Close']]=[[120,125,110,115],[115,120,100,105]]
        r=self.scan(change=change);self.assertFalse(r['match'])
        r=self.scan(change=change,c=engine.Settings(countertrend=1))
        self.assertTrue(r['match']);self.assertEqual(r['alignment'],'Counter-trend Bullish');self.assertIn('disagree',r['warning'])

    def test_neutral_weekly_is_not_countertrend(self):
        def change(d,w,h):w.loc[w.index[-1],'Close']=w.Open.iloc[-1]
        self.assertFalse(self.scan(change=change,c=engine.Settings(countertrend=1))['match'])

    def test_mss_is_optional_and_uses_only_pre_sweep_confirmed_pivots(self):
        self.assertTrue(self.scan()['match'])
        self.assertFalse(self.scan(c=engine.Settings(require_bos=1))['match'])
        r=self.scan(mss=True,c=engine.Settings(require_bos=1))
        self.assertTrue(r['match']);self.assertTrue(r['structure_break']);self.assertEqual(r['structure_level'],108.2)

    def test_a_pivot_confirmed_on_sweep_bar_cannot_be_used(self):
        def change(d,w,h):
            h.loc[h.index[:8],'High']=107.2
            h.loc[h.index[7],'High']=108.2
        r=self.scan(change=change,c=engine.Settings(require_bos=1))
        self.assertFalse(r['structure_break']);self.assertFalse(r['match'])

    def test_signal_age_and_post_signal_stop_are_independent_of_rr(self):
        d,w,h=setup_frames()
        stamp=h.index[-1]+pd.Timedelta(hours=1)
        h.loc[stamp]=[108.5,108.7,108,108.6,1000,stamp+pd.Timedelta(hours=1)]
        self.assertFalse(engine.scan_completed(d,w,h,engine.Settings(),NOW+pd.Timedelta(hours=1))['match'])
        self.assertTrue(engine.scan_completed(d,w,h,engine.Settings(signal_age=1),NOW+pd.Timedelta(hours=1))['match'])
        h.loc[stamp,'Low']=101
        r=engine.scan_completed(d,w,h,engine.Settings(signal_age=1),NOW+pd.Timedelta(hours=1))
        self.assertFalse(r['match']);self.assertEqual(r['status'],'Invalidated')

    def test_future_daily_bias_cannot_qualify_an_earlier_hourly_trigger(self):
        def change(d,w,h):d.loc[d.index[-1],'_closed_at']=NOW+pd.Timedelta(minutes=1)
        self.assertFalse(self.scan(change=change)['match'])

    def test_event_identity_is_stable_and_does_not_depend_on_poll_time(self):
        d,w,h=setup_frames();c=engine.Settings()
        a=engine.scan_completed(d,w,h,c,NOW);b=engine.scan_completed(d,w,h,c,NOW+pd.Timedelta(minutes=5))
        self.assertEqual(a['event_id'],b['event_id'])


class CompletionTests(unittest.TestCase):
    def test_current_day_week_and_hour_are_excluded(self):
        d,h=real_frames();r=engine.analyze(d,h,asof=NOW)
        self.assertEqual(r['data_status'],'OK');self.assertTrue(r['match'],r)
        self.assertEqual(r['weekly_bias'],'Bullish');self.assertEqual(r['daily_bias'],'Bullish')
        self.assertEqual(r['entry'],108.5);self.assertEqual(r['daily_low'],103)

    def test_missing_hour_and_stale_daily_data_fail_closed(self):
        d,h=real_frames()
        missing=h.drop(pd.Timestamp('2026-12-21 11:30',tz=ET))
        self.assertFalse(engine.analyze(d,missing,asof=NOW)['match'])
        self.assertIn('missing',engine.analyze(d,missing,asof=NOW)['data_status'])
        stale=d.drop(pd.Timestamp('2026-12-18'))
        self.assertFalse(engine.analyze(stale,h,asof=NOW)['match'])

    def test_shift_replays_at_prior_hour_close_without_future_bias(self):
        d,h=real_frames();r=engine.analyze(d,h,asof=NOW,shift=1)
        self.assertFalse(r['cisd_triggered']);self.assertTrue(r['pending_sweep'])

    def test_naive_asof_is_rejected(self):
        d,h=real_frames()
        with self.assertRaises(ValueError):engine.analyze(d,h,asof=pd.Timestamp('2026-12-21 13:45'))

    def test_missing_hour_keeps_known_higher_timeframe_bias(self):
        d,h=real_frames()
        h=h.drop(pd.Timestamp('2026-12-21 11:30',tz=ET))
        r=engine.analyze(d,h,asof=NOW)
        self.assertFalse(r['match']);self.assertEqual(r['daily_bias'],'Bullish')
        self.assertNotEqual(r['data_status'],'OK')

    def test_holiday_week_completes_only_at_actual_early_close(self):
        import pandas_market_calendars as mcal
        schedule=mcal.get_calendar('NYSE').schedule(start_date='2026-08-01',end_date='2026-11-27')
        d=frame([(90,100,85,95)]*len(schedule),schedule.index)
        d.loc['2026-11-27',['Open','High','Low','Close']]=[99,201,98,200]
        before=engine.analyze(d,asof=pd.Timestamp('2026-11-27 12:59',tz=ET))
        after=engine.analyze(d,asof=pd.Timestamp('2026-11-27 13:01',tz=ET))
        self.assertEqual(before['daily_high'],100);self.assertEqual(before['weekly_high'],100)
        self.assertEqual(after['daily_high'],201);self.assertEqual(after['weekly_high'],201)
        self.assertEqual(after['weekly_bias'],'Bullish')

    def test_duplicate_or_non_timestamp_input_is_not_silently_compressed(self):
        d,h=real_frames()
        self.assertFalse(engine.analyze(d,pd.concat([h,h.tail(1)]),asof=NOW)['match'])
        bad=d.reset_index(drop=True)
        self.assertNotEqual(engine.analyze(bad,h,asof=NOW)['data_status'],'OK')

    def test_invalid_forming_values_do_not_enter_or_block_completed_signal(self):
        d,h=real_frames()
        d.loc['2026-12-21','Close']=float('nan')
        h.loc[pd.Timestamp('2026-12-21 13:30',tz=ET),'Close']=float('nan')
        r=engine.analyze(d,h,asof=NOW)
        self.assertTrue(r['match'],r);self.assertEqual(r['entry'],108.5)
        h.loc[pd.Timestamp('2026-12-21 11:30',tz=ET),'Close']=float('nan')
        self.assertFalse(engine.analyze(d,h,asof=NOW)['match'])


def builder():
    # Stub only unrelated app IO imports; parse/evaluate actual production code.
    for path,attrs in [('scanners.watchlist_manager',{'_ensure_tables':lambda:None}),
        ('services.fundamentals',{'beta_info':lambda *a:None,'get_beta':lambda *a:None}),
        ('scanners.earnings_calendar',{'get_earnings_info':lambda *a:None}),('config',{'DB_PATH':':memory:'})]:
        stub=types.ModuleType(PKG+'.'+path)
        for key,value in attrs.items():setattr(stub,key,value)
        sys.modules[stub.__name__]=stub
    return module('scanners.scanner_builder')


class QueryIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.sb=builder()

    def ctx(self):
        d,h=real_frames()
        return {'symbol':'FIXTURE','_mtf_sweep_asof':NOW,'timeframes':{tf:{'series':{col.lower():f[col] for col in ('Open','High','Low','Close')}} for tf,f in [('1d',d),('1h',h)]}}

    def test_ready_query_parses_and_evaluates_on_real_snapshot_shape(self):
        root=self.sb._parse_query(recipes.PRESETS[0]['query_text'])
        self.assertEqual(self.sb._required_timeframes(root),['1h','1d'])
        self.assertTrue(self.sb._price_only_filter(root))
        self.assertTrue(self.sb._eval(root,self.ctx()))

    def test_output_columns_reuse_one_computation(self):
        ctx=self.ctx();columns=self.sb._parse_column_nodes(recipes.columns())
        with patch.object(engine,'analyze',wraps=engine.analyze) as compute:
            result=self.sb._eval_result_columns(ctx,columns)
        self.assertEqual(compute.call_count,1)
        self.assertEqual(result['Weekly Bias'],'Bullish');self.assertEqual(result['1H CISD'],'Bullish')
        self.assertNotIn('_errors',result)
        self.assertLess(result['RR at CISD'],1)

    def test_bias_alert_query_requires_only_daily_history(self):
        root=self.sb._parse_query(recipes.expression('new_alignment'))
        self.assertEqual(self.sb._required_timeframes(root),['1d'])
        health=self.sb._parse_query(recipes.expression('data_status'))
        self.assertEqual(self.sb._required_timeframes(health),['1h','1d'])

    def test_all_presets_and_result_columns_parse(self):
        for p in recipes.PRESETS:
            self.sb._parse_query(p['query_text'])
            for c in self.sb._parse_column_nodes(p['columns']):self.assertFalse(c.get('error'),c)

    def test_unknown_field_is_an_explicit_error(self):
        with self.assertRaises(ValueError):engine.query_value(self.ctx(),'not_a_field')

    def test_preset_seeding_adds_columns_without_overwriting_customizations(self):
        import sqlite3
        with sqlite3.connect(':memory:') as c:
            c.execute('CREATE TABLE scanner_definitions(name TEXT UNIQUE,description TEXT,query_text TEXT,builder_json TEXT,benchmark TEXT,created_at TEXT,updated_at TEXT,result_columns_json TEXT)')
            self.sb._seed_builtin_scanners(c)
            name=recipes.PRESETS[0]['name']
            stored=json.loads(c.execute('SELECT result_columns_json FROM scanner_definitions WHERE name=?',(name,)).fetchone()[0])
            self.assertIn('Weekly Bias',[x['label'] for x in stored])
            c.execute('UPDATE scanner_definitions SET result_columns_json=? WHERE name=?',('[{"label":"My column","expr":"symbol"}]',name))
            self.sb._seed_builtin_scanners(c)
            custom=json.loads(c.execute('SELECT result_columns_json FROM scanner_definitions WHERE name=?',(name,)).fetchone()[0])
            self.assertEqual(custom[0]['label'],'My column')

    def test_http_function_catalog_exposes_new_query_primitive(self):
        from flask import Flask
        app=Flask(__name__);app.register_blueprint(self.sb.scanner_builder_bp)
        response=app.test_client().get('/scanner-builder/api/function_catalog')
        self.assertEqual(response.status_code,200)
        self.assertIn('MTFSweepCISD',[x['name'] for x in response.get_json()['function_meta']])

    def test_http_catalog_initializes_presets_and_column_template(self):
        import tempfile
        from flask import Flask
        app=Flask(__name__);app.register_blueprint(self.sb.scanner_builder_bp)
        with tempfile.TemporaryDirectory() as tmp,patch.object(self.sb,'DB_PATH',tmp+'/test.db'),patch.object(self.sb,'_SCHEMA_INITIALIZED',False):
            response=app.test_client().get('/scanner-builder/api/catalog')
            self.assertEqual(response.status_code,200,response.get_data(as_text=True))
            data=response.get_json()
            preset=next(x for x in data['saved_scanners'] if x['name']==recipes.PRESETS[0]['name'])
            columns=json.loads(preset['result_columns_json'])
            self.assertIn('Weekly Bias',[x['label'] for x in columns])
            self.assertTrue(any(x['name']=='Weekly-Daily Sweep CISD' for x in data['column_templates']))


if __name__=='__main__':unittest.main(verbosity=2)
