"""Selected-timeframe evaluation and persistence; synthetic bars, no provider IO."""
import ast
from contextlib import nullcontext
from dataclasses import dataclass
from datetime import datetime, date
from functools import lru_cache
import importlib.util
import json
import math
from pathlib import Path
import re
import sqlite3
import sys
import tempfile
import threading
import types
import typing
import unittest
from unittest.mock import Mock, patch
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
PKG='_scanner_timeframe_test'
pkg=types.ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg
scanners=types.ModuleType(PKG+'.scanners');scanners.__path__=[];sys.modules[scanners.__name__]=scanners

def engine():
    """Load real AST/parser/evaluator without app startup or optional broker SDK."""
    tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text())
    constants={'TIMEFRAMES','_TOKEN_RE','_LET_RESERVED_NAMES','_LET_STMT_RE'}
    names={'_parse_query','_strip_line_comments','_extract_let_bindings','_substitute_let_refs',
        '_normalize_tf','_normalize_indicator','_scanner_default_timeframe','_eval','_eval_inner',
        '_split_timeframe_args','_cross_value','_required_timeframes','_node_to_text','_flatten_chain',
        '_adaptive_group','_scan_symbol_adaptive','_eval_result_columns','_json_safe',
        '_result_column_required_tfs','_is_price_identifier','_expand_scan_nodes','_scanner_ref_name',
        '_ensure_tables','api_definitions_create','api_definitions_update','api_definitions_list','_series_at'}
    selected=[]
    for node in tree.body:
        if isinstance(node,ast.ClassDef) or isinstance(node,ast.FunctionDef) and node.name in names:
            if isinstance(node,ast.FunctionDef):node.decorator_list=[]
            selected.append(node)
        elif isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id in constants for t in node.targets):selected.append(node)
    ns=dict(__name__=__name__,__package__=PKG+'.scanners',dataclass=dataclass,lru_cache=lru_cache,
            re=re,np=np,pd=pd,math=math,json=json,sqlite3=sqlite3,Path=Path,datetime=datetime,date=date)
    body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),*selected]
    exec(compile(ast.fix_missing_locations(ast.Module(body=body,type_ignores=[])),'scanner_builder.py','exec'),ns)
    return ns


def context():
    def snap(a,b,close):return dict(series=dict(ema13=pd.Series(a),ema50=pd.Series(b),close=pd.Series(close)))
    return dict(symbol='TEST',timeframes={'1d':snap([12.,13.],[10.,10.],[50.,51.]),
        '1h':snap([9.,11.],[10.,10.],[100.,102.]),'4h':snap([11.,9.],[10.,10.],[200.,198.])})


class TimeframeTests(unittest.TestCase):
    def setUp(self):self.ns=engine()
    def evaluate(self,q,tf='1d',ctx=None):return self.ns['_eval'](self.ns['_parse_query'](q),ctx or context(),tf_default=tf)

    def test_same_cross_query_uses_selection_in_both_directions(self):
        q='CrossAbove(ema13,ema50)'
        self.assertFalse(self.evaluate(q,'1d'));self.assertTrue(self.evaluate(q,'1h'));self.assertFalse(self.evaluate(q,'4h'))
        self.assertTrue(self.evaluate('CrossBelow(ema13,ema50)','4h'))

    def test_explicit_identifier_and_function_timeframes_override_selection(self):
        self.assertTrue(self.evaluate('CrossAbove(ema13("1h"),ema50("1h"))','4h'))
        self.assertTrue(self.evaluate('close[1h] > 100 AND close[4h] < 200','1d'))

    def test_shift_and_saved_scanner_expansion_keep_selected_timeframe(self):
        self.assertEqual(self.evaluate('Shift(close,1)','4h'),200.)
        self.ns['_load_scanner_ast']=lambda *a,**k:self.ns['_parse_query']('CrossBelow(ema13,ema50)')
        root=self.ns['_expand_scan_nodes'](self.ns['_parse_query']('scan("Nested")'),())
        self.assertTrue(self.ns['_eval'](root,context(),tf_default='4h'))
        self.assertFalse(self.ns['_eval'](root,context(),tf_default='1h'))

    def test_cisd_selected_timeframe_reaches_engine_but_fixed_tf_stays_fixed(self):
        module=types.ModuleType(PKG+'.services.price_action_patterns');module.sequence_value=Mock(return_value=True)
        with patch.dict(sys.modules,{module.__name__:module}):
            self.assertTrue(self.evaluate('CISDThenMSS("bull","selected",20,5,0,2,false)','4h'))
            self.assertEqual(module.sequence_value.call_args.args[3],'4h')
            self.assertEqual(module.sequence_value.call_args.args[-1],0.)
            self.evaluate('CISDThenMSS("bear","2h",20,5,0,2,true)','4h')
            self.assertEqual(module.sequence_value.call_args.args[3],'2h')
            self.evaluate('CISDThenMSS("bull")','4h')
            self.assertEqual(module.sequence_value.call_args.args[3],'1h')
            self.evaluate('CISDThenMSSInfo("entry","bull","selected")','1h')
            self.assertEqual(module.sequence_value.call_args.args[3],'1h')
        root=self.ns['_parse_query']('CISDThenMSS("bull","selected",20,5,0,2,false)')
        self.assertEqual(self.ns['_required_timeframes'](root,default_tf='4h'),['4h'])

    def test_unqualified_columns_follow_selection_and_explicit_columns_remain(self):
        columns=[dict(label='Selected',node=self.ns['_parse_query']('close')),
                 dict(label='Daily',node=self.ns['_parse_query']('close[1d]'))]
        self.assertEqual(self.ns['_eval_result_columns'](context(),columns,default_tf='4h'),{'Selected':198.,'Daily':51.})
        self.assertEqual(set(self.ns['_result_column_required_tfs'](columns,default_tf='4h')),{'1d','4h'})

    def test_adaptive_path_loads_and_evaluates_selected_timeframe(self):
        spec=importlib.util.spec_from_file_location('_tf_optimizer',ROOT/'oiapp/services/query_optimizer.py')
        opt=importlib.util.module_from_spec(spec);spec.loader.exec_module(opt)
        ns=self.ns;root=ns['_parse_query']('CrossBelow(ema13,ema50)');loaded=[]
        plan=opt.AdaptivePlan(ns['_adaptive_group'],ns['_node_to_text'],lambda n:ns['_required_timeframes'](n,default_tf='4h'),lambda *a:1)
        ns['_symbol_ctx']=lambda *a,**k:dict(symbol='TEST',timeframes={'1d':context()['timeframes']['1d']})
        def snapshot(sym,bench,tf,**kw):loaded.append(tf);return context()['timeframes'][tf],None
        ns['_scan_timeframe_snapshot']=snapshot;ns['_enrich_scan_metadata']=lambda ctx:None
        # Only replace the unrelated demand-scope import; real adaptive evaluator remains.
        qi=types.ModuleType(PKG+'.services.query_indicators');qi.scope=lambda *a:nullcontext();qi.INDICATORS=set()
        with patch.dict(sys.modules,{qi.__name__:qi}):
            result,error=ns['_scan_symbol_adaptive']('TEST',root,'SPY',['4h'],plan,'4h')
        self.assertIsNone(error);self.assertTrue(result['_optimizer_hit']);self.assertEqual(loaded,['4h'])

    def test_default_validation_is_compatible_with_daily_and_aliases(self):
        self.assertEqual(self.ns['_scanner_default_timeframe'](),'1d')
        self.assertEqual(self.ns['_scanner_default_timeframe']('1H'),'1h')
        self.assertEqual(self.ns['_scanner_default_timeframe']('weekly'),'1w')
        with self.assertRaises(ValueError):self.ns['_scanner_default_timeframe']('17h')


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Path(self.tmp.name)/'test.db';self.ns=engine()
        def conn():
            c=sqlite3.connect(self.db);c.row_factory=sqlite3.Row;return c
        self.ns.update(_conn=conn,_SCHEMA_INITIALIZED=False,_SCHEMA_INIT_LOCK=threading.RLock(),
            _ensure_watchlist_tables=lambda:None,_seed_builtin_scanners=lambda c:None,_seed_column_templates=lambda c:None,
            _scanner_query_text=Mock(),jsonify=lambda *a,**k:a[0] if a else k,
            _normalize_result_columns=lambda values,**kw:values,request=Mock())
        self.ns['_ensure_tables']()
    def tearDown(self):self.tmp.cleanup()
    def test_save_load_update_and_legacy_daily_default(self):
        ns=self.ns
        for name,tf in [('hourly','1h'),('four-hour','4h'),('legacy',None)]:
            payload=dict(name=name,query_text='CrossAbove(ema13,ema50)')
            if tf:payload['default_timeframe']=tf
            ns['request'].get_json.return_value=payload
            response=ns['api_definitions_create']()
            self.assertTrue(response['ok']);self.assertEqual(response['definition']['default_timeframe'],tf or '1d')
        defs=ns['api_definitions_list']()['definitions'];self.assertEqual(len(defs),3)
        byname={d['name']:d for d in defs};sid=byname['hourly']['id']
        self.assertEqual(ns['_scanner_default_timeframe'](definition_id=sid),'1h')
        self.assertEqual(ns['_scanner_default_timeframe']('4h',sid),'4h')
        ns['request'].get_json.return_value=dict(default_timeframe='2h')
        self.assertEqual(ns['api_definitions_update'](sid)['definition']['default_timeframe'],'2h')
        ns['request'].get_json.return_value=dict(description='Keep timeframe')
        self.assertEqual(ns['api_definitions_update'](sid)['definition']['default_timeframe'],'2h')
        ns['request'].get_json.return_value=dict(default_timeframe='bad')
        self.assertEqual(ns['api_definitions_update'](sid)[1],400)

    def test_saved_notifier_uses_stored_timeframe_and_custom_query_needs_no_builder_import(self):
        tree=ast.parse((ROOT/'oiapp/scanners/signal_notifier.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='run_source')
        node.decorator_list=[]
        execute=Mock(return_value=dict(ok=True,sent=0))
        ns=dict(vars(typing),__package__=PKG+'.scanners',_run_scanner_query=execute,
            _normalize_direction_tags=lambda v:[],scan_prices=types.SimpleNamespace(partial_warning=lambda x:None,summary=lambda:{}))
        exec(compile(ast.Module(body=[node],type_ignores=[]),'signal_notifier.py','exec'),ns)
        with patch.dict(sys.modules,{PKG+'.scanners.scanner_builder':None}):
            response=ns['run_source'](dict(id=1,kind='scanner_query',query_text='close>0'),dry_run=True)
        self.assertTrue(response['ok']);self.assertEqual(execute.call_args.kwargs['default_timeframe'],'1d')
        self.ns['request'].get_json.return_value=dict(name='4H alerts',query_text='CrossBelow(ema13,ema50)',default_timeframe='4h')
        saved=self.ns['api_definitions_create']()['definition']
        builder=types.ModuleType(PKG+'.scanners.scanner_builder')
        builder._scanner_default_timeframe=self.ns['_scanner_default_timeframe'];builder._conn=self.ns['_conn']
        with patch.dict(sys.modules,{builder.__name__:builder}):
            response=ns['run_source'](dict(id=2,kind='scanner_query',definition_id=saved['id']),dry_run=True)
        self.assertTrue(response['ok']);self.assertEqual(execute.call_args.kwargs['default_timeframe'],'4h')
        self.assertEqual(execute.call_args.kwargs['query_text'],saved['query_text'])

    def test_migration_preserves_existing_rows(self):
        ns=self.ns
        with ns['_conn']() as c:
            c.execute('DROP TABLE scanner_definitions')
            c.execute('CREATE TABLE scanner_definitions(id INTEGER PRIMARY KEY, name TEXT UNIQUE, query_text TEXT)')
            c.execute('INSERT INTO scanner_definitions VALUES(7,?,?)',('existing','close>10'))
        ns['_SCHEMA_INITIALIZED']=False;ns['_ensure_tables']()
        with ns['_conn']() as c:row=dict(c.execute('SELECT * FROM scanner_definitions WHERE id=7').fetchone())
        self.assertEqual(row['query_text'],'close>10');self.assertEqual(row['default_timeframe'],'1d')

if __name__=='__main__':unittest.main()
