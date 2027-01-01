"""Recent actual swing age versus signal age, causal continuation and mirrors."""
from __future__ import annotations
import ast
import importlib
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'tests'))
import early_wm_regression as fx
ns=fx.ns;engine=importlib.import_module(fx.PKG+'.services.trend_pullback')
ROWS=fx.ROWS+[(108.5,114,108,113),(113,113.5,109,110),(110,111,105,106),(106,112,106,111.5)]
AFTER=(111.5,113,107,112)

def result(rows=ROWS,side='bull',**kwargs):
    args=engine.settings(side,kwargs.pop('tf','2m'),kwargs.pop('lookback',60),kwargs.pop('max_swing_age',2),kwargs.pop('recent_bars',1),kwargs.pop('pivot_bars',1),kwargs.pop('min_swing_atr',.5))
    assert not kwargs,kwargs
    return engine.scan(fx.frame(rows),*args)

class TrendTests(unittest.TestCase):
    def test_continuation_is_separate_from_early_wm_reversal(self):
        self.assertFalse(result(fx.ROWS)['match'])
        r=result();self.assertTrue(r['match'],r)
        self.assertEqual((r['older_swing'],r['previous_swing'],r['swing_price']),(100,103,105))
        self.assertEqual((r['previous_trend_extreme'],r['trend_extreme']),(112,114))
        self.assertEqual(r['trigger_level'],111);self.assertEqual(r['entry'],111.5)
        self.assertEqual(r['swing_age'],1);self.assertEqual(r['confirmation_age'],0);self.assertEqual(r['signal_age'],0)
        self.assertFalse(fx.result(ROWS)['match'])
    def test_lower_high_downtrend_is_exact_mirror(self):
        r=result(fx.mirror(ROWS),'bear');self.assertTrue(r['match'],r)
        self.assertEqual((r['older_swing'],r['previous_swing'],r['swing_price']),(120,117,115))
        self.assertEqual(r['trigger_level'],109);self.assertEqual(r['entry'],108.5)
        self.assertFalse(result(fx.mirror(ROWS))['match'])
    def test_both_highs_and_lows_must_trend_and_noise_filter_is_optional(self):
        rows=list(ROWS);rows[23]=(108.5,111,108,110);rows[24]=(110,110.5,109,110)
        self.assertFalse(result(rows)['match'])
        self.assertFalse(result(min_swing_atr=5)['match']);self.assertTrue(result(min_swing_atr=0)['match'])
    def test_two_bars_is_actual_swing_age_not_signal_age(self):
        two=ROWS+[AFTER];three=two+[AFTER]
        self.assertFalse(result(two)['match'])  # default fresh signal only
        r=result(two,recent_bars=2);self.assertTrue(r['match']);self.assertEqual(r['swing_age'],2);self.assertEqual(r['signal_age'],1)
        r=result(three,recent_bars=3);self.assertFalse(r['match']);self.assertEqual(r['swing_age'],3)
        self.assertEqual(r['status'],'Swing outside age limit')
        self.assertTrue(result(three,max_swing_age=5,recent_bars=3)['match'])
    def test_confirmation_can_happen_on_second_bar_but_not_after_age_limit(self):
        waiting=[*ROWS[:-1],(106,112,106,110.5)]
        self.assertFalse(result(waiting)['match'])
        second=waiting+[(110.5,113,107,111.5)]
        r=result(second);self.assertTrue(r['match'],r);self.assertEqual(r['swing_age'],2)
        self.assertFalse(result(second,max_swing_age=1)['match'])
        late=waiting+[(110.5,111,107,110.5),(110.5,113,107,111.5)]
        self.assertFalse(result(late)['match'])
    def test_wick_equal_close_and_broken_pivot_do_not_qualify(self):
        for close in (110.5,111):
            self.assertFalse(result([*ROWS[:-1],(106,112,106,close)])['match'])
        broken=ROWS+[(111.5,114,104,112)]
        r=result(broken,recent_bars=2);self.assertFalse(r['match']);self.assertEqual(r['status'],'Swing broken')
        # No rewriting of the original historical event when later prices fail.
        at=fx.frame(ROWS)._closed_at.iloc[-1]
        self.assertTrue(engine.query_value(fx.context(broken,asof=at),tf='2m'))
    def test_each_new_pullback_can_signal_but_same_one_does_not_repeat(self):
        rows=ROWS+[(111.5,116,111,115),(115,115.5,112,113),(113,114,108,109),(109,115,109,114.5)]
        r=result(rows);self.assertTrue(r['match'],r);self.assertNotEqual(r['event_id'],result()['event_id'])
        self.assertFalse(result(ROWS+[AFTER])['match'])
        self.assertEqual(result(ROWS+[AFTER])['event_id'],result()['event_id'])
    def test_forming_candle_prefix_causality_and_pivot_delay(self):
        f=fx.frame(ROWS)
        self.assertFalse(engine.query_value(fx.context(ROWS,asof=f._closed_at.iloc[-1]-fx.pd.Timedelta(seconds=1)),tf='2m'))
        future=ROWS+[(111.5,130,90,95),(95,96,91,92)]
        earlier=fx.context(future,asof=f._closed_at.iloc[-1])
        self.assertTrue(engine.query_value(earlier,tf='2m'))
        self.assertEqual(engine.query_value(earlier,'event_id',tf='2m'),result()['event_id'])
        for end in range(6,len(ROWS)+1):
            self.assertEqual(bool(engine.query_value(fx.context(ROWS,asof=f._closed_at.iloc[end-1]),tf='2m')),bool(result(ROWS[:end])['match']))
        self.assertFalse(result(pivot_bars=2)['match'])
        delayed=ROWS+[(111.5,114,107,113)]
        r=result(delayed,pivot_bars=2);self.assertTrue(r['match'],r)
        self.assertEqual(r['swing_age'],2);self.assertEqual(r['confirmation_age'],0)
    def test_live_completion_shift_and_cached_info_do_not_leak_history(self):
        ctx=fx.context(ROWS);ctx.pop('_historical_candles')
        cal=fx.pd.DataFrame(dict(market_open=[fx.pd.Timestamp('2026-12-21 14:30Z')],market_close=[fx.pd.Timestamp('2026-12-21 21:00Z')]),index=fx.pd.DatetimeIndex(['2026-12-21']))
        with patch.object(fx.pa,'schedule_for',return_value=cal),patch.object(engine,'scan',wraps=engine.scan) as scan:
            self.assertTrue(engine.query_value(ctx,tf='2m'))
            self.assertEqual(engine.query_value(ctx,'swing_age',tf='2m'),1)
            self.assertEqual(engine.query_value(ctx,'entry',tf='2m'),111.5)
            self.assertEqual(scan.call_count,1)
        self.assertNotIn('_price_action_frames',ctx)
        self.assertTrue(engine.query_value(fx.context(ROWS+[AFTER,AFTER]),tf='2m',shift=2))
    def test_invalid_settings_and_data_fail_closed(self):
        for kwargs in [dict(side='both'),dict(tf='8h'),dict(lookback=9),dict(max_swing_age=0),dict(recent_bars=0),dict(pivot_bars=0),dict(pivot_bars=3,max_swing_age=2),dict(min_swing_atr=float('nan'))]:
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):engine.settings(**kwargs)
        with self.assertRaises(ValueError):engine.query_value(fx.context(ROWS),'unknown',tf='2m')
        self.assertFalse(engine.query_value(fx.context(ROWS),tf='4h'))
        bad=list(ROWS);bad[-1]=(106,float('nan'),106,111.5);self.assertFalse(result(bad)['match'])

class BuilderTests(unittest.TestCase):
    def test_defaults_selected_explicit_all_timeframes_and_info(self):
        for tf in fx.pa.TIMEFRAMES:
            for side,rows in [('bull',ROWS),('bear',fx.mirror(ROWS))]:
                query=f'TrendPullback("{side}","selected",60,2)'
                self.assertTrue(ns['_eval'](ns['_parse_query'](query),fx.context(rows,tf),tf_default=tf))
                self.assertIn(tf,ns['_required_timeframes'](ns['_parse_query'](query),default_tf=tf))
        self.assertTrue(ns['_eval'](ns['_parse_query']('TrendPullback("bull")'),fx.context(ROWS),tf_default='2m'))
        self.assertTrue(ns['_eval'](ns['_parse_query']('TrendPullback("bull","2m",60,2)'),fx.context(ROWS),tf_default='4h'))
        self.assertEqual(ns['_eval'](ns['_parse_query']('TrendPullbackInfo("swing_age","bull","2m",60,2)'),fx.context(ROWS)),1)
        self.assertTrue(ns['_eval'](ns['_parse_query']('Shift(TrendPullback("bull","2m",60,2),2)'),fx.context(ROWS+[AFTER,AFTER])))
        with self.assertRaises(ValueError):ns['_eval'](ns['_parse_query']('TrendPullback("bull","2m",60,2,1,1,0.5,5)'),fx.context(ROWS))
    def test_catalog_help_examples_price_only_replay_and_alert_reason(self):
        tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text());entries=[]
        for node in tree.body:
            if isinstance(node,ast.Expr) and isinstance(node.value,ast.Call) and isinstance(node.value.func,ast.Attribute) and node.value.func.attr=='extend':
                try:items=ast.literal_eval(node.value.args[0])
                except (ValueError,TypeError):continue
                entries.extend(e for e in items if isinstance(e,dict) and e.get('name','').startswith('TrendPullback'))
        self.assertEqual(len(entries),2)
        for entry in entries:
            self.assertTrue(entry['help']);self.assertTrue(entry['examples'])
            for text in [entry['insert_text'],*entry['examples']]:self.assertIsInstance(ns['_parse_query'](text),ns['FuncCallNode'])
        nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ('_price_only_filter','_explain')]
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'builder.py','exec'),ns)
        root=ns['_parse_query']('TrendPullback("bull","selected",60,2)');self.assertTrue(ns['_price_only_filter'](root))
        text=ns['_explain'](root,fx.context(ROWS),tf_default='2m')[0]
        self.assertIn('higher lows 100 -> 103 -> 105',text);self.assertIn('swing age 1 bars',text);self.assertIn('close 111.5 > 111',text)
        tree=ast.parse((ROOT/'oiapp/services/directional_backtest.py').read_text());node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='warmup_requirements')
        scope=dict(re=__import__('re'),TFS=fx.pa.TIMEFRAMES);exec(compile(ast.Module(body=[node],type_ignores=[]),'replay.py','exec'),scope)
        self.assertEqual(scope['warmup_requirements'](root,types.SimpleNamespace(**ns),'4h'),{'4h':80})

if __name__=='__main__':unittest.main()
