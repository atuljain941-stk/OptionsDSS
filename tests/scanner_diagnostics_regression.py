"""Scanner error contracts and exact MTF query; no provider/Telegram calls."""
import ast
import importlib
import logging
import sys
import threading
import types
import unittest
from unittest.mock import Mock, patch
from scanner_timeframe_regression import engine, PKG, ROOT
import pandas as pd

diag=importlib.import_module(PKG+'.services.scanner_diagnostics')
QUERY='(ema13("1w") - ema50("1w") >= ATR(14, "1w") * 1.2 AND CrossAbove(ema13("4h") - ema50("4h"),ATR(14, "4h") * 1.2)) OR (ema13("1w") - ema50("1w") <= -ATR(14, "1w") * 1.2 AND CrossBelow(ema13("4h") - ema50("4h"),-ATR(14, "4h") * 1.2))'


class Diagnostics(unittest.TestCase):
    def test_failure_reports_type_stage_reference_and_relevant_hints(self):
        result=diag.failure(ValueError('Unknown primitive: BadATR'),'query parsing','abc123')
        self.assertEqual((result['error_type'],result['stage'],result['request_id']),('ValueError','query parsing','abc123'))
        self.assertIn('parameter',result['suggestions'][0])
        self.assertIn('backfill',diag.hints('Missing 4h candle history')[0])
        self.assertIn('smaller watchlist',diag.hints('Provider timed out')[0])
        self.assertIn('UTF-8',diag.hints("charmap codec can't decode byte")[0])

    def test_diagnostics_redact_tokens_and_preserve_readable_cause(self):
        text=diag.clean('Provider unavailable: access_token="SECRET" refresh_token=TOKEN client_secret: TOPSECRET Bearer abc.def.xyz')
        for secret in ('SECRET','TOKEN','TOPSECRET','abc.def.xyz'):self.assertNotIn(secret,text)
        self.assertIn('Provider unavailable',text)

    def test_evaluator_retains_failing_primitive_and_timeframe(self):
        ns=engine();ctx={'symbol':'SPY'}
        ns['_eval_inner']=Mock(side_effect=ValueError('Bad OHLC values'))
        node=ns['FuncCallNode']('ATR',[ns['NumberNode'](14.),ns['StringNode']('4h')])
        with self.assertRaisesRegex(ValueError,'Bad OHLC'):
            ns['_eval'](node,ctx)
        result=diag.evaluation_error(ValueError('Bad OHLC values'),ctx)
        self.assertEqual(result['symbol'],'SPY');self.assertEqual(result['timeframe'],'4h')
        self.assertEqual(result['expression'],'ATR(14, "4h")')

    def test_users_exact_weekly_four_hour_query_parses_and_evaluates(self):
        ns=engine();tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text(encoding='utf-8'))
        helpers=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ('_atr_series','_true_range')]
        exec(compile(ast.Module(body=helpers,type_ignores=[]),'scanner_builder.py','exec'),ns)
        root=ns['_parse_query'](QUERY)
        self.assertEqual(ns['_required_timeframes'](root),['4h','1d','1w'])
        for sign in (1,-1):
            frames={}
            for tf in ('1d','1w','4h'):
                gap=[sign*x for x in ([1.]*7+[3.] if tf=='4h' else [3.]*8)]
                frames[tf]={'series':{'ema13':pd.Series([100+x for x in gap]),'ema50':pd.Series([100.]*8),'close':pd.Series([100.]*8),'high':pd.Series([101.]*8),'low':pd.Series([99.]*8)}}
            self.assertTrue(ns['_eval'](root,{'timeframes':frames},tf_default='1d'))

    def test_api_evaluation_loop_returns_failed_symbol_in_errors(self):
        tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text(encoding='utf-8'))
        fn=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_api_run_impl')
        loop=next(n for n in fn.body if isinstance(n,ast.For) and isinstance(n.iter,ast.Name) and n.iter.id=='snapshots' and any(isinstance(x,ast.Call) and isinstance(x.func,ast.Name) and x.func.id=='_explain' for x in ast.walk(n)))
        row=dict(symbol='SPY',_scan_diagnostic=dict(expression='ATR(14, "4h")',timeframe='4h'))
        ns=dict(__package__=PKG+'.scanners',snapshots=[row],passed=[],errors=[],_staged=False,_plan=None,
                _eval=Mock(side_effect=ValueError('Cannot convert OHLC values')),_optimized_root=None,default_tf='1d')
        exec(compile(ast.Module(body=[loop],type_ignores=[]),'scanner_builder.py','exec'),ns)
        self.assertEqual(ns['passed'],[])
        self.assertEqual(ns['errors'][0]['symbol'],'SPY')
        self.assertEqual(ns['errors'][0]['stage'],'evaluation')
        self.assertEqual(ns['errors'][0]['expression'],'ATR(14, "4h")')

    @unittest.skipUnless(importlib.util.find_spec('werkzeug'),'HTTP exception dependency verified in CI')
    def test_api_guard_returns_json_for_unexpected_server_failure_and_releases_slot(self):
        tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text(encoding='utf-8'))
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='api_run');node.decorator_list=[]
        req=types.SimpleNamespace(environ={},get_json=lambda **kw:{})
        def crash():
            req.environ['scanner_stage']='history loading'
            raise RuntimeError('Weekly history unavailable')
        sem=threading.BoundedSemaphore(1)
        ns=dict(__package__=PKG+'.scanners',__name__='diagnostic_test',logging=logging,request=req,_scan_admission=sem,_api_run_impl=crash,jsonify=lambda value=None,**kw:value if value is not None else kw)
        exec(compile(ast.Module(body=[node],type_ignores=[]),'scanner_builder.py','exec'),ns)
        with self.assertLogs('diagnostic_test',level='ERROR'):
            result,status=ns['api_run']()
        self.assertEqual(status,500);self.assertEqual(result['error'],'Weekly history unavailable')
        self.assertEqual(result['stage'],'history loading');self.assertEqual(len(result['request_id']),12)
        self.assertTrue(sem.acquire(False));sem.release()


if __name__=='__main__':unittest.main(verbosity=2)
