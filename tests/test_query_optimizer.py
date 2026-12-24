import itertools
import tempfile
import unittest
from unittest.mock import patch
from oiapp.services.query_optimizer import AdaptivePlan, load_stats, save_stats


def group(n):
    return (n[0], n[1:]) if isinstance(n, tuple) else (None, ())


def label(n): return str(n)
def req(n): return {'1h'} if n == 'hourly' else {'1d'}
def cost(n, loaded): return 20 if n == 'hourly' else 1


class OptimizerTests(unittest.TestCase):
    def test_boolean_equivalence(self):
        tree = ('AND', 'daily', ('OR', 'hourly', 'weekly'))
        plan = AdaptivePlan(group, label, req, cost)
        for d, h, w in itertools.product([False, True], repeat=3):
            ctx = dict(daily=d, hourly=h, weekly=w, timeframes={'1d': True})
            self.assertEqual(plan.evaluate(tree, ctx, lambda n,c:c[n], lambda c,t:None), d and (h or w))

    def test_reject_before_intraday(self):
        plan = AdaptivePlan(group, label, req, cost)
        loaded = []
        self.assertFalse(plan.evaluate(('AND','hourly','daily'), {'daily':False,'hourly':True,'timeframes':{'1d':True}}, lambda n,c:c[n], lambda c,t:loaded.extend(t)))
        self.assertNotIn('1h', loaded)

    def test_selectivity_can_beat_cost(self):
        plan = AdaptivePlan(group, label, req, cost)
        for name, decisive, ms in [('daily',0,100),('hourly',100,2000)]:
            base, conditional = plan._keys(name,'AND',[],{'1d'})
            plan.prior[base] = [100,decisive,ms]
        self.assertGreater(plan._priority('hourly','AND',[],{'1d'}),plan._priority('daily','AND',[],{'1d'}))

    def test_or_short_circuit_and_error(self):
        plan = AdaptivePlan(group, label, req, cost)
        def ensure(c,t):
            if '1h' in t: raise ValueError('missing history')
        self.assertTrue(plan.evaluate(('OR','hourly','daily'), {'daily':True,'timeframes':{'1d':True}},lambda n,c:c[n],ensure))
        with self.assertRaises(ValueError):
            plan.evaluate(('OR','hourly','daily'), {'daily':False,'timeframes':{'1d':True}},lambda n,c:c[n],ensure)

    def test_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            db = tmp+'/test.db'
            plan = AdaptivePlan(group,label,req,cost)
            plan.evaluate(('AND','daily','weekly'),{'daily':True,'weekly':False},lambda n,c:c[n],lambda c,t:None)
            self.assertTrue(save_stats(db,'test',plan))
            self.assertEqual(load_stats(db,'test'),plan.merged())


class ScannerIntegrationTests(unittest.TestCase):
    def test_named_ema_cross_computes_only_the_requested_query_indicators(self):
        import numpy as np
        import pandas as pd
        from oiapp.scanners import scanner_builder as sb
        values=100+np.sin(np.arange(620)/6)+np.arange(620)*.01
        frame=pd.DataFrame(dict(Open=values,High=values+1,Low=values-1,Close=values,Volume=500.),
                           index=pd.date_range('2026-01-01',periods=620,freq='h'))
        root=sb._parse_query('CrossAbove(ema13("1h"),ema50("1h")) OR CrossBelow(ema13("1h"),ema50("1h"))')
        self.assertTrue(sb._price_only_filter(root))
        with patch.object(sb,'_history',return_value=frame),patch.object(sb,'_ema',wraps=sb._ema) as ema, \
             patch.object(sb,'_rsi',side_effect=AssertionError('Unrequested RSI')), \
             patch.object(sb,'_macd',side_effect=AssertionError('Unrequested MACD')), \
             patch.object(sb,'_options_history',side_effect=AssertionError('Unrequested options')), \
             patch.object(sb,'_enrich_scan_metadata',side_effect=AssertionError('Unrequested metadata')):
            ctx,error=sb._scan_symbol('TEST',root,'SPY',sb._required_timeframes(root))
            self.assertIsNone(error)
            self.assertIsInstance(sb._eval(root,ctx),(bool,np.bool_))
        self.assertEqual(sorted(call.args[1] for call in ema.call_args_list),[13,50])

    def test_real_query_stages(self):
        from oiapp.scanners import scanner_builder as sb
        root = sb._parse_query('ema(close,13,"1w") < ema(close,50,"1w") AND close[1d] > ema(close,5,"1d") AND DistanceFromResistance(20,"1d") < 1 AND (ChochBearish(60,2,2,"1h") OR ChochBearish(60,2,2,"4h"))')
        self.assertTrue(sb._price_only_filter(root))
        tfs = sb._required_timeframes(root)
        self.assertTrue({'1d','1w','1h','4h'}.issubset(tfs))
        def make_ctx(*a,**k): return {'symbol':'TEST','timeframes':{'1d':{}}}
        def evaluate(n,c,**k): return False
        plan = AdaptivePlan(sb._adaptive_group,sb._node_to_text,sb._required_timeframes,sb._adaptive_cost)
        with patch.object(sb,'_symbol_ctx',side_effect=make_ctx), patch.object(sb,'_scan_timeframe_snapshot',return_value=({},None)) as loader, patch.object(sb,'_eval',side_effect=evaluate):
            row, err = sb._scan_symbol_adaptive('TEST',root,'SPY',tfs,plan)
            self.assertIsNone(err)
            self.assertFalse(row['_optimizer_hit'])
            self.assertFalse(any(c.args[2] in ('1h','4h') for c in loader.call_args_list))

    def test_missing_required_history_is_not_match(self):
        from oiapp.scanners import scanner_builder as sb
        root = sb._parse_query('close[1d] > 0 AND ChochBearish(60,2,2,"1h")')
        plan = AdaptivePlan(sb._adaptive_group,sb._node_to_text,sb._required_timeframes,sb._adaptive_cost)
        with patch.object(sb,'_symbol_ctx',return_value={'symbol':'TEST','timeframes':{'1d':{}}}), patch.object(sb,'_scan_timeframe_snapshot',side_effect=ValueError('insufficient 1h history')), patch.object(sb,'_eval',return_value=True):
            row, err = sb._scan_symbol_adaptive('TEST',root,'SPY',sb._required_timeframes(root),plan)
            self.assertIsNone(row)
            self.assertIn('insufficient 1h history',err)


if __name__ == '__main__': unittest.main()
