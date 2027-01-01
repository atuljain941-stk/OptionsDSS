"""Cumulative session volume, missing-data semantics and mirrored renderer."""
import ast
import importlib.util
import json
import math
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
import pandas as pd

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('strike_volume',ROOT/'oiapp/services/strike_volume.py')
volume=importlib.util.module_from_spec(spec);spec.loader.exec_module(volume)


class VolumeTests(unittest.TestCase):
    def test_calls_puts_and_totals_use_cumulative_volume(self):
        p=volume.by_strike([dict(strike=100,type='call',session_volume=1200,volume=3),dict(strike=100,type='put',session_volume=600,volume=4)])
        self.assertEqual(p['rows'],[dict(strike=100,call=1200,put=600)])
        self.assertEqual(p['put_call_ratio'],.5)
        self.assertEqual(p['quality'],'COMPLETE')

    def test_capture_size_and_saved_volume_are_not_fallbacks(self):
        p=volume.by_strike([dict(strike=100,type='call',volume=100000),dict(strike=100,type='put',session_volume=0)])
        self.assertIsNone(p['rows'][0]['call']);self.assertEqual(p['rows'][0]['put'],0)
        self.assertEqual(p['quality'],'PARTIAL');self.assertIsNone(p['put_call_ratio'])

    def test_duplicate_snapshots_are_not_summed(self):
        row=dict(strike=100,type='call',session_volume=12)
        self.assertEqual(volume.by_strike([row,row])['totals']['call'],12)
        self.assertIsNone(volume.by_strike([row,dict(row,session_volume=13),row])['totals']['call'])

    def test_invalid_values_are_missing_and_strikes_sorted(self):
        p=volume.by_strike([dict(strike=102,type='put',session_volume=float('nan')),
                           dict(strike=100,type='call',session_volume=-1),dict(strike=0,type='call',session_volume=5)])
        self.assertEqual([r['strike'] for r in p['rows']],[100,102])
        self.assertEqual(p['quality'],'UNAVAILABLE')

    def test_missing_whole_strike_remains_visible_with_expected_window(self):
        rows=[dict(strike=100,type='call',session_volume=5),dict(strike=100,type='put',session_volume=7)]
        expected=[dict(strike=k,type=side) for k in (100,101) for side in ('call','put')]
        result=volume.by_strike(rows,expected_rows=expected)
        self.assertEqual(result['expected_contracts'],4);self.assertEqual(result['observed_contracts'],2)
        self.assertEqual(result['rows'][1],dict(strike=101,call=None,put=None));self.assertEqual(result['quality'],'PARTIAL')

    def test_true_zero_is_complete_but_ratio_undefined_without_calls(self):
        p=volume.by_strike([dict(strike=100,type=k,session_volume=0) for k in ('call','put')])
        self.assertEqual(p['quality'],'COMPLETE');self.assertIsNone(p['put_call_ratio'])

    def test_actual_chain_normalizer_retains_session_volume_separately(self):
        tree=ast.parse((ROOT/'oiapp/scanners/spy_strategies.py').read_text())
        functions=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in ('_live_chain_rows','_finite_number')]
        frame=pd.DataFrame([dict(strike=100,openInterest=20,volume=3,day_volume=1200,impliedVolatility=.2)])
        chain=SimpleNamespace(calls=frame,puts=pd.DataFrame())
        ns=dict(math=math,yf=SimpleNamespace(Ticker=lambda _:SimpleNamespace(option_chain=lambda _:chain)))
        exec(compile(ast.Module(body=functions,type_ignores=[]),'normalizer','exec'),ns)
        rows,error=ns['_live_chain_rows']('SPY','2026-12-24')
        self.assertIsNone(error);self.assertEqual(rows[0]['session_volume'],1200);self.assertEqual(rows[0]['volume'],3)

    def test_production_renderer_mirrors_puts_preserves_zero_and_ignores_gamma_mode(self):
        tree=ast.parse((ROOT/'oiapp/scanners/gex_pine_export.py').read_text())
        script=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='_MARKET_OVERVIEW_SCRIPT' for t in n.targets))
        fn=script[script.index('function volumeChart('):script.index('function levels(')]
        js="const assert=require('assert');const n=v=>String(v);let mode='net';\n"+fn+'''
const data={symbol:'SPY',spot:100,volume_quality:'COMPLETE',volume_by_strike:[{strike:99,call:0,put:null},{strike:100,call:1000,put:500}]};
const html=volumeChart(data);assert(html.includes('role="img"'));assert(html.includes('volume-call'));assert(html.includes('volume-put'));
assert(html.includes('data-volume="0"'));assert(!html.includes('NaN'));assert(!html.includes('Infinity'));
const call=html.match(/class="volume-bar volume-call" data-strike="100"[^>]+/)[0],put=html.match(/class="volume-bar volume-put" data-strike="100"[^>]+/)[0];
assert(Number(call.match(/ y="([^"]+)/)[1])<117);assert.equal(Number(put.match(/ y="([^"]+)/)[1]),117);
assert(!html.includes('volume-put" data-strike="99"'));mode='absolute';assert.equal(volumeChart(data),html);
assert(volumeChart({volume_by_strike:[]}).includes('unavailable'));
'''
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/'renderer.js';p.write_text(js)
            result=subprocess.run(['node',str(p)],capture_output=True,text=True)
        self.assertEqual(result.returncode,0,result.stderr)


if __name__=='__main__':unittest.main(verbosity=2)
