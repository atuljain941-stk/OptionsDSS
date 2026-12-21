"""Check the shared function registry and both actual in-app help views."""
import ast
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('_help_fixture',ROOT/'tests/mtf_sweep_cisd_regression.py')
fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)


class HelpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sb=fixture.builder()
        cls.catalog={m['name'].lower():m for m in cls.sb.FUNCTION_CATALOG}

    def test_every_function_has_a_parseable_example(self):
        self.assertEqual(len(self.catalog),len(self.sb.FUNCTION_CATALOG))
        def check_calls(node):
            if isinstance(node,self.sb.FuncCallNode):
                self.assertIn(node.name.lower(),self.catalog)
                for arg in node.args:check_calls(arg)
            elif isinstance(node,(self.sb.BinaryNode,self.sb.CompareNode)):
                check_calls(node.left);check_calls(node.right)
            elif isinstance(node,(self.sb.UnaryNode,self.sb.IndexNode)):check_calls(node.expr)
        for entry in self.catalog.values():
            with self.subTest(function=entry['name']):
                self.assertTrue(entry.get('help'));self.assertTrue(entry.get('examples'))
                for example in entry['examples']:check_calls(self.sb._parse_query(example))
                call=self.sb._parse_query(entry['insert_text'])
                self.assertIsInstance(call,self.sb.FuncCallNode)
                self.assertEqual(call.name.lower(),entry['name'].lower())
        self.assertEqual(self.sb.FUNCTION_SIGNATURES,[m['signature'] for m in self.sb.FUNCTION_CATALOG])

    def test_existing_builtin_queries_and_result_columns_are_documented(self):
        def visit(node):
            if isinstance(node,self.sb.FuncCallNode):
                self.assertIn(node.name.lower(),self.catalog)
                for arg in node.args:visit(arg)
            elif isinstance(node,(self.sb.BinaryNode,self.sb.CompareNode)):
                visit(node.left);visit(node.right)
            elif isinstance(node,(self.sb.UnaryNode,self.sb.IndexNode)):visit(node.expr)
        for preset in self.sb.BUILTIN_SCANNERS:
            visit(self.sb._parse_query(preset['query_text']))
            for col in preset.get('columns',[]):visit(self.sb._parse_query(col['expr']))
        for template in self.sb.DEFAULT_COLUMN_TEMPLATES:
            for col in template['columns']:visit(self.sb._parse_query(col['expr']))

    def test_new_public_entries_really_exist_in_evaluator(self):
        helper=fixture.module('services.scanner_function_help')
        tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text())
        evaluator=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_eval_inner')
        # Restrict the audit to actual fname dispatch tests, not comments/strings.
        accepted=set()
        for n in ast.walk(evaluator):
            if isinstance(n,ast.Compare) and isinstance(n.left,ast.Name) and n.left.id=='fname':
                for right in n.comparators:
                    values=right.elts if isinstance(right,(ast.Set,ast.List,ast.Tuple)) else [right]
                    accepted.update(v.value for v in values if isinstance(v,ast.Constant) and isinstance(v.value,str))
        for entry in helper.additional_functions():self.assertIn(entry['name'].lower(),accepted)
        for name,aliases in helper.SPELLING_ALIASES.items():
            self.assertIn(name,self.catalog)
            for alias in aliases:
                self.assertIn(alias,accepted)
                self.assertIn(alias,self.catalog[name]['aliases'])

    def test_sequence_parameter_defaults_and_return_fields_match_engine(self):
        engine=fixture.module('services.price_action_patterns')
        info=self.catalog['cisdthenmssinfo'];boolean=self.catalog['cisdthenmss']
        self.assertEqual([p['name'] for p in boolean['parameters']],['side','timeframe','lookback','maxWait','signalAge','pivotBars','requireMSS'])
        self.assertIs(boolean['parameters'][-1]['default'],True)
        self.assertEqual(set(f['name'] for f in info['fields']),engine.FIELDS)
        self.assertIn('ANY',boolean['parameters'][3]['description'])
        self.assertTrue(any('false' in e for e in boolean['examples']))
        self.assertEqual(info['parameters'][0]['name'],'field')
        self.assertFalse(info['parameters'][0]['optional'])

    def test_flags_document_the_correct_cap_and_window(self):
        for name in ('isbullflag','isbearflag'):
            entry=self.catalog[name]
            self.assertIn('50',entry['parameters'][3]['description'])
            self.assertIn('excluded',entry['help'])
            self.assertIn('wick',entry['help'])
            self.assertTrue(entry['aliases'])

    def test_mtf_fields_match_engine_and_explain_ordering(self):
        engine=fixture.module('services.mtf_sweep_cisd')
        tree=ast.parse((ROOT/'oiapp/services/mtf_sweep_cisd.py').read_text())
        function=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='query_value')
        assignment=next(n for n in function.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='fields' for t in n.targets))
        expected=engine.BIAS_FIELDS|set(ast.literal_eval(assignment.value.right.args[0]))
        entry=self.catalog['mtfsweepcisd']
        self.assertEqual({f['name'] for f in entry['fields']},expected)
        self.assertEqual(len(entry['parameters']),7)
        self.assertIn('not a later MSS',entry['help'])

    def test_lightweight_help_endpoint_needs_no_database(self):
        from flask import Flask
        from unittest.mock import patch
        app=Flask(__name__);app.register_blueprint(self.sb.scanner_builder_bp)
        with patch.object(self.sb,'_conn',side_effect=AssertionError('Help must not open a DB')):
            r=app.test_client().get('/scanner-builder/api/function_catalog')
        self.assertEqual(r.status_code,200)
        data=r.get_json();self.assertEqual(data['function_meta'],self.sb.FUNCTION_CATALOG)
        self.assertEqual(len(data['function_meta']),len(self.catalog))

    def test_guide_page_serves_and_browser_renderers_work(self):
        from flask import Flask
        guide=fixture.module('services.scanner_primitives_guide')
        app=Flask(__name__,template_folder=str(ROOT/'templates'))
        app.register_blueprint(guide.scanner_primitives_guide_bp)
        self.assertEqual(app.test_client().get('/scanner-primitives-guide/').status_code,200)
        with tempfile.TemporaryDirectory() as tmp:
            file=Path(tmp)/'catalog.json';file.write_text(json.dumps(self.sb.FUNCTION_CATALOG))
            result=subprocess.run(['node',str(ROOT/'tests/scanner_help_browser.js'),str(file)],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
            self.assertIn('Both help views passed',result.stdout)

    def test_all_template_scripts_have_valid_javascript(self):
        for name in ('scanner_builder.html','scanner_primitives_guide.html'):
            template=(ROOT/'templates'/name).read_text()
            for script in re.findall(r'<script(?:\s[^>]*)?>(.*?)</script>',template,re.S):
                if not script.strip():continue
                with tempfile.TemporaryDirectory() as tmp:
                    p=Path(tmp)/'script.js';p.write_text(script)
                    r=subprocess.run(['node','--check',str(p)],capture_output=True,text=True)
                    self.assertEqual(r.returncode,0,r.stderr)


if __name__=='__main__':unittest.main(verbosity=2)
