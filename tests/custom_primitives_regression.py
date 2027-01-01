"""Real parser/evaluator, temporary SQLite; no broker or Telegram calls."""
import ast
import importlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from scanner_timeframe_regression import engine, context, PKG, ROOT

custom=importlib.import_module(PKG+'.services.custom_primitives')


class Composition(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.ns=engine();self.path=str(Path(self.tmp.name)/'test.db')
        self.ns.update(DB_PATH=self.path,_CUSTOM_PRIMITIVES_READY=True)
    def save(self,name,parameters='',body='close > 1',**more):
        return custom.save(self.path,dict(name=name,parameters=parameters,body=body,**more),self.ns)
    def evaluate(self,query,tf='1d'):
        return self.ns['_eval'](self.ns['_parse_query'](query),context(),tf_default=tf)

    def test_selected_and_explicit_timeframes_scope_entire_body(self):
        self.save('MyCross','tf="selected"','CrossAbove(ema13, ema50) AND close > 100')
        self.assertTrue(self.evaluate('MyCross()','1h'))
        self.assertFalse(self.evaluate('MyCross()','4h'))
        self.assertTrue(self.evaluate('MyCross("1h")','4h'))
        self.assertEqual(self.ns['_required_timeframes'](self.ns['_parse_query']('MyCross("1h")'),'4h'),['1h','4h'])

    def test_positional_named_defaults_and_numeric_result(self):
        self.save('MyLevel','amount=2, tf="selected"','close + amount')
        self.assertEqual(self.evaluate('MyLevel()','1h'),104)
        self.assertEqual(self.evaluate('MyLevel(5,"4h")','1h'),203)
        self.assertEqual(self.evaluate('MyLevel(tf="1h", amount=7)','4h'),109)
        self.assertTrue(self.evaluate('MyLevel(amount=7) > close','1h'))

    def test_nested_primitives_substitute_named_keys_hygienically(self):
        self.save('MyLevel','bars=2, tf="selected"','Shift(close, bars)')
        self.save('MyParent','bars=1, tf="selected"','MyLevel(bars=bars,tf=tf)')
        self.assertEqual(self.evaluate('MyParent(tf="1h")','4h'),100)

    def test_required_expression_parameter_and_history_index(self):
        self.save('MyDouble','source, tf="selected"','source * 2')
        self.assertEqual(self.evaluate('MyDouble(close + 1,"1h")'),206)
        self.assertEqual(self.evaluate('MyDouble(close,"1h")[1]'),200)
        with self.assertRaisesRegex(ValueError,'Missing required'):self.evaluate('MyDouble()')

    def test_invalid_calls_fail_instead_of_wrapping_first_argument(self):
        self.save('MyLevel','bars=2, tf="selected"','close + bars')
        for query in ['MyLevel(unknown=1)','MyLevel(bars=1,bars=2)','MyLevel(2,"99h")',
                      'MyLevel(2.5)','MyLevel("bad")','MyLevel(1,"1h",3)','MyLevel(bars=1,2)',
                      'DeletedPrimitive(close)']:
            with self.subTest(query=query),self.assertRaises(ValueError):self.ns['_parse_query'](query)

    def test_seed_strong_sr_definition_validates_without_market_io(self):
        body='lookback(StrongCandle() AND ((side="bear" AND close < open AND close < Shift(SupportLower(pivot),1)) OR (side="bull" AND close > open AND close > Shift(ResistanceUpper(pivot),1))), bars)'
        row=self.save('StrongSRBreak','side="bear", tf="selected", bars=1, pivot=10',body)
        node=self.ns['_parse_query']('StrongSRBreak(side="bull", tf="4h", bars=3)')
        self.assertIn('4h',self.ns['_required_timeframes'](node))
        self.assertEqual(row['revision'],1)

    def test_cycles_and_invalid_edit_leave_previous_definition_intact(self):
        self.save('FirstRule');self.save('SecondRule',body='FirstRule()')
        with self.assertRaisesRegex(ValueError,'Circular'):self.save('FirstRule',body='SecondRule()',revision=1)
        self.assertEqual(custom.definitions(self.path)['firstrule']['body'],'close > 1')
        with self.assertRaisesRegex(ValueError,'Circular'):self.save('SelfRule',body='SelfRule()')

    def test_no_python_execution_and_no_overriding_builtins(self):
        for name,params,body in [('EMA','','close'),('close','','1'),('Bad-Name','','1'),
                                 ('Unsafe','x=__import__("os")','close'),('Unsafe','','__import__("os")'),
                                 ('Unsafe','tf="99h"','close'),('Unsafe','close=1','close'),
                                 ('Unsafe','','scan("Other scanner")')]:
            with self.subTest(name=name,params=params,body=body),self.assertRaises((ValueError,SyntaxError)):
                self.save(name,params,body)

    def test_revisions_persist_and_recompile_without_restart(self):
        self.save('MyValue','x=1','close+x')
        compiled=self.ns['_parse_query']('MyValue()')
        self.assertEqual(self.evaluate('MyValue()','1h'),103)
        self.save('MyValue','x=2','close+x',revision=1)
        self.assertEqual(self.evaluate('MyValue()','1h'),104)
        self.assertEqual(self.ns['_eval'](compiled,context(),tf_default='1h'),103)
        with self.assertRaisesRegex(ValueError,'reload'):self.save('MyValue',revision=1)
        self.assertEqual(custom.catalog(self.path)[0]['signature'],'MyValue(x=2)')

    def test_deletion_checks_dependencies_and_revision(self):
        self.save('FirstRule');self.save('SecondRule',body='FirstRule()')
        with self.assertRaisesRegex(ValueError,'Used by'):custom.delete(self.path,'FirstRule',1)
        custom.delete(self.path,'SecondRule',1)
        with sqlite3.connect(self.path) as c:
            c.execute('CREATE TABLE scanner_definitions(name TEXT, query_text TEXT)')
            c.execute('INSERT INTO scanner_definitions VALUES(?,?)',('My scanner','FirstRule()'))
        with self.assertRaisesRegex(ValueError,'scanner My scanner'):custom.delete(self.path,'FirstRule',1)
        with sqlite3.connect(self.path) as c:c.execute('DELETE FROM scanner_definitions')
        custom.delete(self.path,'FirstRule',1)
        with self.assertRaisesRegex(ValueError,'Unknown primitive'):self.evaluate('FirstRule(close)')

    def test_parameter_expansion_is_bounded_even_when_subtrees_are_shared(self):
        self.save('MyRepeat','source','source+source')
        q='close'
        for _ in range(14):q='MyRepeat('+q+')'
        with self.assertRaisesRegex(ValueError,'size/depth'):self.ns['_parse_query'](q)

    def test_windows_ansi_locale_reads_registry_as_utf8_and_saves_user_definition(self):
        # Windows cp1252 cannot decode several UTF-8 bytes in scanner source.
        original=Path.read_text;reads=[]
        def windows_read(path,encoding=None,errors=None):
            reads.append(encoding)
            return original(path,encoding=encoding or 'cp1252',errors=errors)
        custom.builtin_names.cache_clear()
        self.addCleanup(custom.builtin_names.cache_clear)
        body='let bearLow = StrongCandleLow("bear", bars);\nclose < bearLow AND Shift(close, 1) >= bearLow'
        with patch.object(Path,'read_text',windows_read):
            self.save('CrossBelowStrongBearLow','bars=10, tf="selected"',body)
            node=self.ns['_parse_query']('CrossBelowStrongBearLow(bars=10, tf="1d")')
        self.assertEqual(reads,['utf-8'])
        self.assertIn('1d',self.ns['_required_timeframes'](node))
        self.assertEqual(custom.definitions(self.path)['crossbelowstrongbearlow']['body'],body)

    def test_reads_do_not_create_database_or_tables(self):
        self.assertTrue(self.evaluate('close > 1'))
        self.assertFalse(Path(self.path).exists())

    @unittest.skipUnless(importlib.util.find_spec('flask'),'Flask endpoints verified in CI')
    def test_real_http_crud_validation_and_no_scan(self):
        from flask import Flask,request,jsonify
        tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text(encoding='utf-8'))
        names={'api_custom_primitives_list','api_custom_primitives_validate','api_custom_primitives_save','api_custom_primitives_delete'}
        nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
        for n in nodes:n.decorator_list=[]
        self.ns.update(request=request,jsonify=jsonify)
        exec(compile(ast.Module(body=nodes,type_ignores=[]),'scanner_builder.py','exec'),self.ns)
        app=Flask(__name__)
        for path,name,method in [('', 'list','GET'),('', 'save','POST'),('/validate','validate','POST'),('/<name>','delete','DELETE')]:
            app.add_url_rule('/primitives'+path,name,self.ns['api_custom_primitives_'+name],methods=[method])
        client=app.test_client();payload=dict(name='MyCross',parameters='tf="selected"',body='CrossAbove(ema13,ema50)')
        self.assertEqual(client.post('/primitives/validate',json=payload).status_code,200)
        self.assertEqual(client.get('/primitives').json,dict(primitives=[]))
        self.assertEqual(client.post('/primitives',json=payload).status_code,200)
        self.assertTrue(self.evaluate('MyCross()','1h'))
        self.assertEqual(client.post('/primitives',json=payload).status_code,400)
        self.assertEqual(client.delete('/primitives/MyCross',json=dict(revision=1)).status_code,200)


if __name__=='__main__':unittest.main(verbosity=2)
