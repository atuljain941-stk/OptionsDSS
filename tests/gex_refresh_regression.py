"""Demand-driven overview refresh admission, progress, freshness and retry tests."""
import ast
import importlib.util
import subprocess
import tempfile
import unittest
from concurrent.futures import Future
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('overview_cache', ROOT/'oiapp/services/gex_overview_cache.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class CacheTests(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.tasks = []
        self.cache = module.OverviewCache(clock=lambda: self.now, submit=self.submit, limit=2)

    def submit(self, fn, *args):
        future = Future()
        self.tasks.append((future, fn, args))
        return future

    def complete(self):
        future, fn, args = self.tasks.pop(0)
        future.set_running_or_notify_cancel()
        future.set_result(fn(*args))

    def read(self, key='today', loader=lambda s: {'symbol': s}):
        return self.cache.read(key, ['SPY', 'QQQ', 'IWM'], loader)

    def test_requests_return_before_any_provider_work_and_single_flight(self):
        calls = []
        first = self.read(loader=lambda s: calls.append(s))
        self.assertTrue(first['pending'])
        for _ in range(50):
            self.read()
            self.assertTrue(self.read('next')['busy'])
        self.assertEqual(calls, [])
        self.assertEqual(len(self.tasks), 1)

    def test_partial_progress_visible_while_other_symbols_load(self):
        def load(symbol):
            if symbol == 'QQQ':
                partial = self.read()
                self.assertEqual([r['symbol'] for r in partial['results']], ['SPY'])
                self.assertTrue(partial['pending'])
            return {'symbol': symbol}
        self.read(loader=load)
        self.complete()
        self.assertEqual(len(self.read()['results']), 3)
        self.assertEqual(self.tasks, [])

    def test_stale_rows_keep_observation_time_while_refresh_runs(self):
        self.read()
        self.complete()
        self.now += 61
        stale = self.read()
        self.assertEqual(stale['snapshot_at'], 1000)
        self.assertEqual(stale['cache_age'], 61)
        self.assertTrue(stale['stale'])
        self.assertTrue(stale['pending'])
        self.complete()
        self.assertEqual(self.read()['snapshot_at'], 1061)

    def test_provider_error_preserves_old_row_and_retries_after_backoff(self):
        self.read()
        self.complete()
        self.now += 61
        def load(symbol):
            if symbol == 'QQQ':
                raise RuntimeError('provider down')
            return {'symbol': symbol}
        self.read(loader=load)
        self.complete()
        result = self.read()
        self.assertEqual(len(result['results']), 3)
        self.assertEqual(result['errors'][0]['symbol'], 'QQQ')
        self.assertEqual(result['snapshot_at'], 1000)
        self.assertFalse(result['pending'])
        self.assertEqual(self.tasks, [])
        self.now += 20
        self.assertTrue(self.read()['pending'])

    def test_cancelled_queued_work_releases_admission(self):
        self.read()
        self.tasks.pop()[0].cancel()
        result = self.read()
        self.assertFalse(result['pending'])
        self.assertIn('cancelled', result['errors'][0]['error'])
        self.assertTrue(self.read('next')['refreshing'])

    def test_submit_failure_does_not_poison_cache(self):
        def fail(*args):
            raise RuntimeError('pool unavailable')
        self.cache.submit = fail
        result = self.read()
        self.assertFalse(result['pending'])
        self.assertIn('Could not queue', result['errors'][0]['error'])
        self.cache.submit = self.submit
        self.now += 20
        self.assertTrue(self.read()['pending'])

    def test_cache_bounded_without_evicting_inflight_entry(self):
        self.read()
        for i in range(100):
            self.read(str(i))
        self.assertEqual(len(self.cache.entries), 2)
        self.assertIn('today', self.cache.entries)
        self.complete()
        self.assertEqual(len(self.read()['results']), 3)

    def test_payload_is_copied_not_mutable_cache_reference(self):
        self.read()
        self.complete()
        self.read()['results'][0]['symbol'] = 'changed'
        self.assertEqual(self.read()['results'][0]['symbol'], 'SPY')

    def test_production_scheduler_isolates_jobs_and_bounds_full_body_reads(self):
        tree = ast.parse((ROOT/'oiapp/scanners/gex_pine_export.py').read_text())
        script = next(n.value.value for n in tree.body if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == '_MARKET_OVERVIEW_SCRIPT' for t in n.targets))
        scheduler = script[script.index('const gexRefresh='):script.index('function gammaSpotPct')]
        js = r"""
const assert=require('assert');const elements=new Map();
global.document={getElementById:id=>{if(!elements.has(id))elements.set(id,{value:'0',textContent:''});return elements.get(id);}};
global.window={addEventListener(){}};const diagnostic=()=>{};
""" + scheduler + r"""
const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
(async()=>{
let completed=0;
gexRefresh.register('overview','Overview',signal=>new Promise(resolve=>signal.addEventListener('abort',resolve,{once:true})));
gexRefresh.register('today','Flow',async()=>{completed++;});
gexRefresh.request('overview');await wait(20);
assert(gexRefresh.state().running.includes('overview'));
gexRefresh.request('today');await wait(20);assert.equal(completed,1);
for(let i=0;i<200;i++)gexRefresh.request('overview');
assert(gexRefresh.state().pending<=1);
await wait(20);gexRefresh.setActive('today');
document.getElementById('global-stop').onclick();await wait(20);
assert.deepEqual(gexRefresh.state().running,[]);assert.equal(gexRefresh.state().pending,0);
global.fetch=async(url,init)=>new Response(new ReadableStream({start(c){init.signal.addEventListener('abort',()=>c.error(new DOMException('cancelled','AbortError')));}}));
const started=Date.now();await assert.rejects(gexFetch('/body',{timeoutMs:40}),/timed out/);assert(Date.now()-started<1500);
const controller=new AbortController();const read=gexFetch('/cancel',{signal:controller.signal});controller.abort();await assert.rejects(read,e=>e.name==='AbortError');
})().catch(e=>{console.error(e);process.exitCode=1;});
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'scheduler.js'
            path.write_text(js)
            result = subprocess.run(['node', str(path)], capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main(verbosity=2)
