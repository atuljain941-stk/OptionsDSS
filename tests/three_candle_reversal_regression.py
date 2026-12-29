"""Exact query equivalence, mirrors, recent closed bars, routing and replay warmup."""
import ast
from datetime import datetime
import importlib.util
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'tests'))
import scanner_timeframe_regression as fixture
ns=fixture.engine();PKG=fixture.PKG
stub=types.ModuleType(PKG+'.services.delta_flow');stub.ET=ZoneInfo('America/New_York');sys.modules.setdefault(stub.__name__,stub)
import importlib
pa=importlib.import_module(PKG+'.services.price_action_patterns')
ROWS=[(110,111,99,100),(100,103,99,101),(101,112,100,110)]
QUIET=(106,108,104,106)
QUERY='''Shift(close,2)<Shift(open,2)
AND Shift(open-close,2)>=0.60*Shift(high-low,2)
AND Shift(Abs(close-open),1)<=0.30*Shift(high-low,1)
AND Shift(high-low,1)<=0.75*Shift(high-low,2)
AND close>open AND close-open>=0.60*(high-low)
AND close>Shift((open+close)/2,2)'''

def frame(rows):
    f=pd.DataFrame(rows,index=pd.date_range('2026-12-21 09:30',periods=len(rows),freq='h',tz='America/New_York'),columns=['Open','High','Low','Close'],dtype=float)
    f['_closed_at']=f.index+pd.Timedelta(hours=1)
    return f

def mirror(rows):return [(220-o,220-l,220-h,220-c) for o,h,l,c in rows]

def context(rows=ROWS,tf='1h',asof=None):
    f=frame(rows)
    return dict(timeframes={tf:dict(series={k.lower():f[k] for k in ('Open','High','Low','Close')})},
        _historical_candles={tf:f},_price_action_asof=asof or f._closed_at.iloc[-1])


class PatternTests(unittest.TestCase):
    def test_exact_query_and_bearish_mirror(self):
        self.assertTrue(pa.three_candle_reversal(context(),'bull','1h'))
        self.assertFalse(pa.three_candle_reversal(context(),'bear','1h'))
        self.assertTrue(pa.three_candle_reversal(context(mirror(ROWS)),'bear','1h'))
        self.assertFalse(pa.three_candle_reversal(context(mirror(ROWS)),'bull','1h'))

    def test_recent_window_includes_latest_and_uses_rejection_age(self):
        ctx=context(ROWS+[QUIET,QUIET])
        self.assertFalse(pa.three_candle_reversal(ctx,'bull','1h',1))
        self.assertFalse(pa.three_candle_reversal(ctx,'bull','1h',2))
        self.assertTrue(pa.three_candle_reversal(ctx,'bull','1h',3))
        self.assertTrue(pa.three_candle_reversal(ctx,'bull','1h',1,shift=2))
        self.assertFalse(pa.three_candle_reversal(ctx,'bull','1h',1,shift=1))

    def test_forming_rejection_is_ignored_until_exact_close(self):
        f=frame(ROWS)
        self.assertFalse(pa.three_candle_reversal(context(asof=f._closed_at.iloc[-1]-pd.Timedelta(seconds=1)),'bull','1h'))
        self.assertTrue(pa.three_candle_reversal(context(asof=f._closed_at.iloc[-1]),'bull','1h'))

    def test_each_filter_and_strict_midpoint_are_required(self):
        cases=[[(105,111,99,100),*ROWS[1:]], [ROWS[0],(100,103,99,102),ROWS[2]],
            [ROWS[0],(100,108,98,100),ROWS[2]], [*ROWS[:2],(101,114,100,108)],
            [*ROWS[:2],(99,105,98,104)], [*ROWS[:2],(99,106,98,105)]]
        for rows in cases:
            with self.subTest(rows=rows):
                self.assertFalse(pa.three_candle_reversal(context(rows),'bull','1h'))
                self.assertFalse(pa.three_candle_reversal(context(mirror(rows)),'bear','1h'))

    def test_middle_colour_is_not_a_filter(self):
        rows=[ROWS[0],(101,103,99,100),ROWS[2]]
        self.assertTrue(pa.three_candle_reversal(context(rows),'bull','1h'))

    def test_zero_range_invalid_values_and_insufficient_data_fail_closed(self):
        for rows in [ROWS[:2],[ROWS[0],(100,100,100,100),ROWS[2]],[*ROWS[:2],(101,109,100,110)],
                     [*ROWS[:2],(101,float('nan'),100,110)],[*ROWS[:2],(-1,112,100,110)]]:
            with self.subTest(rows=rows):self.assertFalse(pa.three_candle_reversal(context(rows),'bull','1h'))

    def test_invalid_parameters_are_explicit(self):
        for kwargs in [dict(side='both'),dict(tf='8h'),dict(lookback=0),dict(lookback=501),dict(lookback=1.5),dict(lookback=float('nan')),dict(shift=-1)]:
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):pa.three_candle_reversal(context(),**dict(dict(side='bull',tf='1h'),**kwargs))

    def test_matches_original_expression_for_many_valid_ohlc_sequences(self):
        rng=np.random.default_rng(73);root=ns['_parse_query'](QUERY)
        examples=[ROWS,mirror(ROWS)]
        for _ in range(250):
            opened=rng.uniform(95,110,3);closed=rng.uniform(95,110,3)
            highs=np.maximum(opened,closed)+rng.uniform(.1,4,3);lows=np.minimum(opened,closed)-rng.uniform(.1,4,3)
            examples.append(list(zip(opened,highs,lows,closed)))
        for rows in examples:
            ctx=context(rows)
            expected=ns['_eval'](root,ctx,tf_default='1h')
            self.assertEqual(pa.three_candle_reversal(ctx,'bull','1h'),expected)

    def test_native_completion_path_excludes_forming_bar(self):
        ctx=context();ctx.pop('_historical_candles');last=frame(ROWS)._closed_at.iloc[-1]
        calendar=pd.DataFrame(dict(market_open=[pd.Timestamp('2026-12-21 14:30Z')],market_close=[pd.Timestamp('2026-12-21 21:00Z')]),index=pd.DatetimeIndex(['2026-12-21']))
        with patch.object(pa,'schedule_for',return_value=calendar):
            ctx['_price_action_asof']=last-pd.Timedelta(seconds=1)
            self.assertFalse(pa.three_candle_reversal(ctx,'bull','1h'))
            ctx['_price_action_asof']=last
            self.assertTrue(pa.three_candle_reversal(ctx,'bull','1h'))
        self.assertNotIn('_price_action_frames',ctx,'Do not expose historical OHLC caches in scanner output')


class BuilderTests(unittest.TestCase):
    def test_selected_fixed_and_default_timeframes(self):
        for tf in ('2m','5m','15m','1h','2h','4h','1d','1w','1m','3m'):
            for query in ['ThreeCandleReversal("bull","selected",1)','ThreeCandleReversal("bull")',f'ThreeCandleReversal("bull","{tf}",1)']:
                with self.subTest(tf=tf,query=query):
                    self.assertTrue(ns['_eval'](ns['_parse_query'](query),context(tf=tf),tf_default=tf))
                    self.assertIn(tf,ns['_required_timeframes'](ns['_parse_query'](query),default_tf=tf))
        self.assertTrue(ns['_eval'](ns['_parse_query']('ThreeCandleReversal("bear","1h",1)'),context(mirror(ROWS)),tf_default='4h'))

    def test_query_lookback_shift_and_wrong_arity(self):
        ctx=context(ROWS+[QUIET,QUIET])
        self.assertTrue(ns['_eval'](ns['_parse_query']('ThreeCandleReversal("bull","1h",3)'),ctx))
        self.assertTrue(ns['_eval'](ns['_parse_query']('Shift(ThreeCandleReversal("bull","1h",1),2)'),ctx))
        with self.assertRaises(ValueError):ns['_eval'](ns['_parse_query']('ThreeCandleReversal("bull","1h",1,2)'),ctx)

    def test_primitive_uses_price_only_scan_path(self):
        tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_price_only_filter')
        exec(compile(ast.Module(body=[node],type_ignores=[]),'scanner_builder.py','exec'),ns)
        root=ns['_parse_query']('ThreeCandleReversal("bear","selected",5)')
        self.assertTrue(ns['_price_only_filter'](root))

    def test_backtest_warmup_is_only_lookback_plus_two_candles(self):
        tree=ast.parse((ROOT/'oiapp/services/directional_backtest.py').read_text());node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='warmup_requirements')
        scope=dict(re=__import__('re'),TFS=pa.TIMEFRAMES)
        exec(compile(ast.Module(body=[node],type_ignores=[]),'directional_backtest.py','exec'),scope)
        builder=types.SimpleNamespace(**ns)
        for lookback in (1,5,500):
            root=ns['_parse_query'](f'ThreeCandleReversal("bull","selected",{lookback})')
            self.assertEqual(scope['warmup_requirements'](root,builder,'4h'),{'4h':lookback+2})

if __name__=='__main__':unittest.main()
