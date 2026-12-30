"""Production JS: qualified sign regimes, fresh transitions and mirrored session volume."""
import ast
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
ROOT=Path(__file__).resolve().parents[1]

def script():
    tree=ast.parse((ROOT/'oiapp/scanners/gex_pine_export.py').read_text())
    return next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='_MARKET_OVERVIEW_SCRIPT' for t in n.targets))

def node_test(body):
    source=script();helpers=source[source.index('function overviewEscape('):source.index('function levels(')]
    prefix="const assert=require('assert');const n=v=>v==null?'—':String(Math.round(v*100)/100);let now=Date.parse('2026-12-30T16:45:00Z');Date.now=()=>now;const storage={};const sessionStorage={getItem:k=>storage[k]||null,setItem:(k,v)=>storage[k]=v};\n"
    with tempfile.TemporaryDirectory() as tmp:
        p=Path(tmp)/'test.js';p.write_text(prefix+helpers+'\n'+body)
        result=subprocess.run(['node',str(p)],capture_output=True,text=True)
    if result.returncode:raise AssertionError(result.stderr)

class VisibilityTests(unittest.TestCase):
    def test_regime_sign_value_and_signed_percentage_outside_commentary(self):
        node_test('''
const row={symbol:'SPY',expiry:'2026-12-30',gex_quality:'OK',model_quality:'OK',net_gex:-100e6,gross_gex:400e6,regime:'BULLISH REGIME',chain_asof:new Date(now).toISOString()};
const r=gammaReading(row);assert.equal(r.state,'negative');assert.equal(r.pct,-25);
const html=gexSummary(row);assert(html.includes('Negative gamma'));assert(html.includes('-$100M'));assert(html.includes('-25%'));assert(!html.includes('BULLISH REGIME'));
assert.equal(gammaReading({...row,net_gex:100e6}).state,'positive');assert.equal(gammaReading({...row,net_gex:0}).state,'balanced');
assert.equal(gammaReading({...row,gex_quality:'STALE_OR_UNVERIFIED_INPUT'}).state,'unqualified');
assert.equal(gammaReading({...row,model_quality:'PARTIAL'}).state,'unqualified');
assert.equal(gammaReading({...row,net_gex:null}).net,null);
assert.equal(gammaReading({...row,gross_gex:null,net_gex_share_pct:25}).pct,-25);
''')
        source=script();card=source[source.index('function card('):source.index('function draw(')]
        self.assertLess(card.index('gexSummary(x)'),card.index('overview-commentary'))

    def test_changes_only_for_newer_fresh_qualified_same_expiry_session(self):
        node_test('''
function row(net,symbol='SPY',expiry='2026-12-30',offset=0){return {symbol,expiry,gex_quality:'OK',model_quality:'OK',net_gex:net,gross_gex:400,chain_asof:new Date(now+offset).toISOString()};}
trackOverviewRegimes([row(100)]);assert(!overviewRegimeMemory.SPY.notice);
now+=15000;const changed=row(-100);trackOverviewRegimes([changed]);assert.equal(overviewRegimeMemory.SPY.notice.from,'Positive gamma');
let text=gexSummary(changed);assert(text.includes('Regime changed: Positive gamma → Negative gamma'));assert(text.includes('Expansion risk increased'));
const notice=JSON.stringify(overviewRegimeMemory.SPY.notice);trackOverviewRegimes([changed]);gexSummary(changed);assert.equal(JSON.stringify(overviewRegimeMemory.SPY.notice),notice);
trackOverviewRegimes([row(100,'SPY','2026-12-30',-1000)]);assert.equal(overviewRegimeMemory.SPY.state,'negative');
trackOverviewRegimes([row(100,'QQQ','2026-12-30',-121000)]);assert(!overviewRegimeMemory.QQQ);
trackOverviewRegimes([{...row(100,'QQQ'),gex_quality:'UNVERIFIED'}]);assert(!overviewRegimeMemory.QQQ);
assert(!gexSummary({...changed,chain_asof:new Date(now-121000).toISOString()}).includes('Regime changed:'));
now+=15000;trackOverviewRegimes([row(100,'SPY','2026-12-31')]);assert(!overviewRegimeMemory.SPY.notice);
now+=86400000;trackOverviewRegimes([row(-100,'SPY','2026-12-31')]);assert(!overviewRegimeMemory.SPY.notice);
assert(storage.gex_overview_regime_v1);assert.equal(Object.keys(overviewRegimeMemory).length,1);
''')

    def test_initial_stale_or_missing_snapshots_do_not_trigger_change(self):
        node_test('''
const row={symbol:'IWM',expiry:'2026-12-30',gex_quality:'OK',net_gex:-10,gross_gex:100};
trackOverviewRegimes([row]);assert(!overviewRegimeMemory.IWM);assert(gexSummary(row).includes('Stale snapshot'));
assert(!gexSummary(row).includes('Regime changed:'));
assert(gexSummary({...row,gex_quality:'UNAVAILABLE'}).includes('Provisional model values'));
''')

    def test_volume_totals_timestamps_table_and_shared_zero_line(self):
        node_test('''
const row={symbol:'SPY',spot:100,volume_asof:new Date(now).toISOString(),volume_expected_contracts:4,volume_by_strike:[{strike:100,call:1200,put:600},{strike:101,call:0,put:null}]};
const html=volumeChart(row);assert(html.includes('Intraday option volume by strike'));assert(html.includes('Observed calls 1200'));assert(html.includes('observed puts 600'));assert(html.includes('Cumulative session volume'));assert(html.includes('ET'));assert(html.includes('3/4 contracts'));
assert(html.includes('Strike volume values'));assert(html.includes('<td>1200</td><td>600</td>'));assert(html.includes('<td>0</td><td>—</td>'));
const call=html.match(/class="volume-bar volume-call" data-strike="100"[^>]+/)[0],put=html.match(/class="volume-bar volume-put" data-strike="100"[^>]+/)[0];
assert(Number(call.match(/ y="([^"]+)/)[1])<117);assert.equal(Number(put.match(/ y="([^"]+)/)[1]),117);
assert.equal(call.match(/ x="([^"]+)/)[1],put.match(/ x="([^"]+)/)[1]);assert(put.includes('data-volume="600"'));
assert(volumeChart({...row,volume_asof:new Date(now-121000).toISOString()}).includes('Stale snapshot'));
assert(volumeChart({...row,volume_by_strike:[]}).includes('missing values are not zero'));
assert(!html.includes('NaN'));assert(!html.includes('Infinity'));
''')

if __name__=='__main__':unittest.main()
