"""Causal second-HL/LH turns, mirrors, frozen levels and real builder routing."""
from __future__ import annotations
import ast
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
import pandas as pd
import numpy as np
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'tests'))
import scanner_timeframe_regression as fx
ns=fx.engine();PKG=fx.PKG
stub=types.ModuleType(PKG+'.services.delta_flow');stub.ET=ZoneInfo('America/New_York');sys.modules.setdefault(stub.__name__,stub)
wm=importlib.import_module(PKG+'.services.early_wm');pa=importlib.import_module(PKG+'.services.price_action_patterns')
QUIET=(110,111,109,110)
ROWS=[QUIET]*12+[(110,111,106,108),(108,112,108,111),(111,113,110,112)]+[(111,116,110,114),(113,114,108,109),(109,110,100,102),(103,108,102,107),(107,112,105,110),(109,110,105,106),(106,108,103,104),(104,109,104,108.5)]
AFTER=(108,109,107,108)
def mirror(rows):return [(220-o,220-l,220-h,220-c) for o,h,l,c in rows]
def frame(rows):
    f=pd.DataFrame(rows,index=pd.date_range('2026-12-21 09:30',periods=len(rows),freq='2min',tz='America/New_York'),columns=['Open','High','Low','Close'],dtype=float)
    f['_closed_at']=f.index+pd.Timedelta(minutes=2);return f

def context(rows=ROWS,tf='2m',asof=None):
    f=frame(rows)
    return dict(timeframes={tf:dict(series={k.lower():f[k] for k in ('Open','High','Low','Close')})},_historical_candles={tf:f},_price_action_asof=asof or f._closed_at.iloc[-1])
def result(rows=ROWS,side='bull',**kw):
    args=wm.settings(side,kw.pop('tf','2m'),kw.pop('lookback',60),kw.pop('recent_bars',1),kw.pop('pivot_bars',1),kw.pop('min_swing_atr',.5),kw.pop('max_wait',5))
    assert not kw,kw
    return wm.scan(frame(rows),*args)

class PatternTests(unittest.TestCase):
    def test_early_higher_second_low_before_neckline(self):
        r=result();self.assertTrue(r['match'],r);self.assertEqual(r['first_pivot'],100)
        self.assertEqual(r['second_pivot'],103);self.assertEqual(r['neckline'],112);self.assertEqual(r['trigger_level'],108)
        self.assertEqual(r['entry'],108.5);self.assertTrue(r['before_neckline']);self.assertEqual(r['signal_age'],0)
        self.assertEqual(r['signal_time'],frame(ROWS)._closed_at.iloc[-1].isoformat())
    def test_bearish_lower_second_top_is_exact_mirror(self):
        r=result(mirror(ROWS),'bear');self.assertTrue(r['match'],r)
        self.assertEqual(r['first_pivot'],120);self.assertEqual(r['second_pivot'],117)
        self.assertEqual(r['trigger_level'],112);self.assertEqual(r['entry'],111.5)
        self.assertTrue(r['before_neckline']);self.assertFalse(result(mirror(ROWS),'bull')['match'])
    def test_wick_or_equal_close_is_not_an_entry(self):
        for close in (107.5,108):
            rows=[*ROWS[:-1],(104,109,104,close)];r=result(rows)
            self.assertFalse(r['match']);self.assertEqual(r['status'],'Waiting for close through second-pivot candle')
    def test_equal_or_lower_second_bottom_is_not_a_higher_low(self):
        for price in (100,99):
            rows=list(ROWS);rows[-2]=(106,108,price,104)
            self.assertFalse(result(rows)['match'])
            self.assertFalse(result(mirror(rows),'bear')['match'])
    def test_initial_bounce_can_break_previous_high_and_noise_filter_is_optional(self):
        rows=list(ROWS);rows[19]=(107,118,105,117)
        self.assertTrue(result(rows)['match'])
        self.assertTrue(result(mirror(rows),'bear')['match'])
        self.assertFalse(result(min_swing_atr=5)['match']);self.assertTrue(result(min_swing_atr=0)['match'])
    def test_routine_higher_lows_after_the_first_reversal_do_not_retrigger(self):
        rows=ROWS+[(108.5,114,108,113),(113,113.5,109,110),(110,111,105,106),(106,112,106,111.5)]
        r=result(rows);self.assertFalse(r['match']);self.assertEqual(r['event_id'],result()['event_id'])
        self.assertFalse(result(mirror(rows),'bear')['match'])
        absent=[QUIET]*15+ROWS[15:]
        self.assertFalse(result(absent)['match'])

    def test_only_completed_candles_count_and_prefixes_do_not_repaint(self):
        f=frame(ROWS);ctx=context(asof=f._closed_at.iloc[-1]-pd.Timedelta(seconds=1))
        self.assertFalse(wm.query_value(ctx,tf='2m'))
        future=ROWS+[(108.5,130,90,95),(95,96,91,92)]
        earlier=context(future,asof=f._closed_at.iloc[-1])
        self.assertTrue(wm.query_value(earlier,tf='2m'))
        self.assertEqual(wm.query_value(earlier,'event_id',tf='2m'),wm.query_value(context(),'event_id',tf='2m'))
        for end in range(6,len(ROWS)+1):
            ctx=context(ROWS,asof=f._closed_at.iloc[end-1])
            self.assertEqual(bool(wm.query_value(ctx,tf='2m')),bool(result(ROWS[:end])['match']))
    def test_pivot_confirmation_delay_is_not_backdated(self):
        self.assertFalse(result(pivot_bars=2)['match'])
        rows=ROWS+[(108.5,110,105,109)]
        r=result(rows,pivot_bars=2);self.assertTrue(r['match'],r)
        self.assertEqual(r['signal_time'],frame(rows)._closed_at.iloc[-1].isoformat())
    def test_frozen_trigger_wait_expiry_and_second_low_failure(self):
        rows=[*ROWS[:-1],(104,109,104,107.5),(107.5,110,106,108.5)]
        r=result(rows);self.assertTrue(r['match']);self.assertEqual(r['trigger_level'],108)
        broken=[*ROWS[:-1],(104,109,104,107.5),(107.5,110,102,109)]
        self.assertFalse(result(broken)['match'])
        waiting=[*ROWS[:-1],(104,107.8,104,107),(107,107.9,104,107),(107,107.9,104,107),(107,110,105,109)]
        self.assertFalse(result(waiting,max_wait=2)['match'])
    def test_recent_window_and_shift_do_not_repeat_the_same_turn(self):
        rows=ROWS+[AFTER,AFTER];r=result(rows)
        self.assertFalse(r['match']);self.assertEqual(r['signal_age'],2)
        self.assertFalse(result(rows,recent_bars=2)['match']);self.assertTrue(result(rows,recent_bars=3)['match'])
        self.assertTrue(wm.query_value(context(rows),tf='2m',shift=2))
        self.assertEqual(result(rows)['event_id'],result()['event_id'])
    def test_invalid_parameters_data_and_missing_timeframe_fail_closed(self):
        for kw in [dict(side='both'),dict(tf='8h'),dict(lookback=9),dict(recent_bars=0),dict(pivot_bars=0),dict(min_swing_atr=float('nan')),dict(max_wait=0)]:
            with self.subTest(kw=kw),self.assertRaises(ValueError):wm.settings(**kw)
        with self.assertRaises(ValueError):wm.query_value(context(),'made_up',tf='2m')
        self.assertFalse(wm.query_value(context(),tf='4h'))
        rows=list(ROWS);rows[-1]=(104,float('nan'),104,108.5)
        self.assertFalse(result(rows)['match'])
    def test_live_completion_path_uses_the_existing_calendar(self):
        ctx=context();ctx.pop('_historical_candles')
        cal=pd.DataFrame(dict(market_open=[pd.Timestamp('2026-12-21 14:30Z')],market_close=[pd.Timestamp('2026-12-21 21:00Z')]),index=pd.DatetimeIndex(['2026-12-21']))
        with patch.object(pa,'schedule_for',return_value=cal):self.assertTrue(wm.query_value(ctx,tf='2m'))
        self.assertNotIn('_price_action_frames',ctx)

class BuilderTests(unittest.TestCase):
    def test_actual_parser_evaluator_all_timeframes_defaults_info_and_arity(self):
        for tf in pa.TIMEFRAMES:
            for side,rows in [('bull',ROWS),('bear',mirror(ROWS))]:
                q=f'EarlyWMReversal("{side}","selected",60,1)'
                self.assertTrue(ns['_eval'](ns['_parse_query'](q),context(rows,tf),tf_default=tf))
                self.assertIn(tf,ns['_required_timeframes'](ns['_parse_query'](q),default_tf=tf))
        self.assertTrue(ns['_eval'](ns['_parse_query']('EarlyWMReversal("bull","2m",60,1)'),context(),tf_default='4h'))
        self.assertTrue(ns['_eval'](ns['_parse_query']('Shift(EarlyWMReversal("bull","2m",60,1),2)'),context(ROWS+[AFTER,AFTER])))
        self.assertEqual(ns['_eval'](ns['_parse_query']('EarlyWMReversalInfo("trigger_level","bull","2m",60,1)'),context()),108)
        with self.assertRaises(ValueError):ns['_eval'](ns['_parse_query']('EarlyWMReversal("bull","2m",60,1,1,0.5,5,1)'),context())
    def test_alert_reason_contains_frozen_price_levels_and_close_time(self):
        tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text());node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_explain')
        exec(compile(ast.Module(body=[node],type_ignores=[]),'builder.py','exec'),ns)
        root=ns['_parse_query']('EarlyWMReversal("bull","selected",60,1)')
        text=ns['_explain'](root,context(),tf_default='2m')[0]
        self.assertIn('higher low 100 -> 103',text);self.assertIn('close 108.5 > 108',text);self.assertIn('neckline 112',text)
        self.assertIn(frame(ROWS)._closed_at.iloc[-1].isoformat(),text)

    def test_public_catalog_entries_have_help_examples_and_insert_text(self):
        tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text());entries=[]
        for node in tree.body:
            if not isinstance(node,ast.Expr) or not isinstance(node.value,ast.Call):continue
            call=node.value
            if not isinstance(call.func,ast.Attribute) or call.func.attr!='extend' or not call.args:continue
            try:items=ast.literal_eval(call.args[0])
            except (ValueError,TypeError):continue
            entries.extend(row for row in items if isinstance(row,dict) and row.get('name','').startswith('EarlyWMReversal'))
        self.assertEqual(len(entries),2)
        for entry in entries:
            self.assertTrue(entry.get('help'));self.assertTrue(entry.get('examples'))
            for text in [entry['insert_text'],*entry['examples']]:self.assertIsInstance(ns['_parse_query'](text),ns['FuncCallNode'])

    def test_price_only_and_backtest_warmup(self):
        tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text());node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_price_only_filter')
        exec(compile(ast.Module(body=[node],type_ignores=[]),'builder.py','exec'),ns)
        root=ns['_parse_query']('EarlyWMReversal("bull","selected",60,1)');self.assertTrue(ns['_price_only_filter'](root))
        tree=ast.parse((ROOT/'oiapp/services/directional_backtest.py').read_text());node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='warmup_requirements')
        scope=dict(re=__import__('re'),TFS=pa.TIMEFRAMES);exec(compile(ast.Module(body=[node],type_ignores=[]),'replay.py','exec'),scope)
        self.assertEqual(scope['warmup_requirements'](root,types.SimpleNamespace(**ns),'4h'),{'4h':78})

if __name__=='__main__':unittest.main()
