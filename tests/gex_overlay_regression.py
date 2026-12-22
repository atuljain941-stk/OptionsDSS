"""Full-chain top-two selection and actual overlay JS guards/labels."""
import ast,importlib.util,json,subprocess,tempfile,unittest
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('overlay',ROOT/'oiapp/services/gex_overlay_levels.py');module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
class OverlayTests(unittest.TestCase):
 def test_top_two_per_side_and_strength(self):
  levels=module.strongest([dict(strike=100+i,call=i+1,put=5-i) for i in range(5)])
  self.assertEqual([r['strike'] for r in levels],[104,103,100,101]);self.assertAlmostEqual(levels[0]['strength_pct'],100/3)
 def test_numeric_strings_bad_values_and_duplicates(self):
  rows=[dict(strike='100',call='10',put=0),dict(strike=100,call=10,put=0),dict(strike=None,call=999),dict(strike=101,call=float('nan'),put=-1)]
  levels=module.strongest(rows);self.assertEqual(len(levels),1);self.assertEqual(levels[0]['strength_pct'],100)
 def test_selection_not_limited_to_chart_window(self):
  rows=[dict(strike=i,call=1,put=1) for i in range(1,100)];rows[-1]['call']=1000
  self.assertEqual(module.strongest(rows)[0]['strike'],99)
 def test_actual_js_selection_diagnostics_and_labels(self):
  tree=ast.parse((ROOT/'oiapp/scanners/gex_pine_export.py').read_text());script=next(n.value.value for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='_DELTA_FLOW_SCRIPT' for t in n.targets))
  functions=script[script.index(' const gammaNotes={}'):script.index(' async function refresh(packet)')]
  js='''const assert=require('assert');let enabled=true,flowMode='today';const $=()=>({checked:enabled}),todayET=()=>"2026-12-21",gammaCache=new Map(),gammaErrors=new Map();\n'''+functions+'''
const row={expiry:'2026-12-21',top_gex_levels:[{side:'call',strike:'730',exposure:5000000,strength_pct:50},{side:'call',strike:731,exposure:2000000,strength_pct:20},{side:'call',strike:732,exposure:1,strength_pct:0.1},{side:'put',strike:725,exposure:4000000,strength_pct:40}],gex_quality:'OK'};
gammaCache.set('2026-12-21',{at:Date.now(),rows:{SPY:row}});
let levels=gammaLevels('SPY','2026-12-21');assert.equal(levels.length,3);assert.equal(levels[0].price,730);assert(gammaLabel(levels[0]).includes('50.0% of call GEX'));
assert.equal(gammaLevels('QQQ','2026-12-21').length,0);assert(gammaNotes.QQQ.includes('no snapshot'));
row.expiry='2026-12-22';assert.equal(gammaLevels('SPY','2026-12-21').length,0);assert(gammaNotes.SPY.includes('mismatch'));row.expiry='2026-12-21';
gammaCache.get('2026-12-21').at=Date.now()-301000;assert.equal(gammaLevels('SPY','2026-12-21').length,0);assert(gammaNotes.SPY.includes('expired'));
enabled=false;assert.equal(gammaLevels('SPY','2026-12-21').length,0);assert.equal(gammaNotes.SPY,'');
'''
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp)/'check.js';p.write_text(js);r=subprocess.run(['node',str(p)],capture_output=True,text=True);self.assertEqual(r.returncode,0,r.stderr)
   p.write_text(script);r=subprocess.run(['node','--check',str(p)],capture_output=True,text=True);self.assertEqual(r.returncode,0,r.stderr)
if __name__=='__main__':unittest.main(verbosity=2)
