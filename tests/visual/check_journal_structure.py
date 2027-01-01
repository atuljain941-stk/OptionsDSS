"""Production journal reason controls/edit/payload/status, synthetic API only."""
import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import threading
from playwright.sync_api import sync_playwright

ROOT=Path(__file__).resolve().parents[2]
source=(ROOT/'oiapp/static/app.js').read_text()
html=(ROOT/'templates/index.html').read_text()
def between(start,end):
    i=source.index(start);return source[i:source.index(end,i)]
scripts='\n'.join([
    between('function _jrnOpenEdit(tid)', 'function _jrnCloseUnitQty('),
    between('function _jrnBuildDraftPayload(opts={})', 'async function jrnAddTrade('),
    between('async function _jrnLoadStructureStatus()', 'async function jrnLoadClosed(')])
selects=''.join(re.search(r'<select id="'+name+r'"[^>]*>.*?</select>',html,re.S).group(0) for name in ('jrn-add-reason-type','quick-trade-reason-type'))
status=re.search(r'<div id="jrn-structure-status".*?</div>',html,re.S).group(0)
PAGE='''<!doctype html><meta name="viewport" content="width=device-width, initial-scale=1">
<style>:root{--text:#e5e7eb;--muted:#a1aab9}body{background:#0b1220;color:var(--text);font:14px Arial;margin:20px}main{max-width:850px;padding:20px;background:#141e30;border-radius:10px}select,input{display:block;background:#101827;color:#e5e7eb;padding:8px;border:1px solid #475569;margin:8px 0;max-width:100%;box-sizing:border-box}h2{font-size:18px}</style>
<main><h2>Trading Journal · entry reasons</h2>'''+selects+'''
<input id="jrn-add-symbol" value="SPY"><select id="jrn-add-type"><option>PS</option><option>CB</option><option>CS</option><option>PB</option></select>
<input id="jrn-add-entry-date" type="date"><input id="jrn-add-price" value="1.50"><input id="jrn-add-reason">
<h2>Automatic structure alerts</h2>'''+status+'''</main><script>
window.jrnTab=()=>{};window._jrnLegs=[];window._jrnInferQtyFromLegs=()=>1;window._quickTradeScheduleDraftScore=()=>{};
window.api=async(u)=>(await fetch(u)).json();
</script><script src="/fixture.js"></script>'''
STATE=dict(enabled=True,last_result=dict(time='2026-12-30T15:00:10-05:00',errors=[]))
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        body=PAGE if self.path=='/' else scripts if self.path=='/fixture.js' else json.dumps(STATE)
        self.send_response(200);self.send_header('Content-Type',('text/html' if self.path=='/' else 'application/javascript' if self.path=='/fixture.js' else 'application/json')+'; charset=utf-8');self.end_headers();self.wfile.write(body.encode())
    def do_POST(self):raise AssertionError('UI must not send a trade or alert')

def run(out):
    out.mkdir(parents=True,exist_ok=True)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch();page=browser.new_page(viewport=dict(width=1200,height=800));errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)))
            page.goto(f'http://127.0.0.1:{server.server_port}/')
            for reason in ('EMA13','HLLH'):
                for field in ('jrn-add-reason-type','quick-trade-reason-type'):
                    page.select_option('#'+field,reason);assert page.input_value('#'+field)==reason
                page.select_option('#jrn-add-reason-type','OTHER');page.fill('#jrn-add-reason','stale notes')
                page.evaluate('(reason)=>{window._jrnTrades=[{id:9,symbol:"SPY",trade_type:"PS",entry_date:"2026-12-29",entry_reason:"["+reason+"] original notes"}];_jrnOpenEdit(9)}',reason)
                page.wait_for_function('(r)=>document.querySelector("#jrn-add-reason-type").value===r && document.querySelector("#jrn-add-reason").value==="original notes"',arg=reason)
                payload=page.evaluate('_jrnBuildDraftPayload()')
                assert payload['entry_reason']==f'[{reason}] original notes'
            page.evaluate('_jrnLoadStructureStatus()');page.wait_for_function('document.querySelector("#jrn-structure-status").textContent.includes("Last check:")')
            for width,height in [(1200,800),(390,844)]:
                page.set_viewport_size(dict(width=width,height=height));page.screenshot(path=str(out/f'journal-structure-{width}.png'),full_page=True)
                assert page.locator('#jrn-structure-status').is_visible()
            STATE['enabled']=False;page.evaluate('_jrnLoadStructureStatus()');page.wait_for_function('document.querySelector("#jrn-structure-status").textContent.includes("global switch is off")')
            STATE['enabled']=True;STATE['last_result']['errors']=['SPY 1h: Missing completed history']
            page.evaluate('_jrnLoadStructureStatus()');page.wait_for_function('document.querySelector("#jrn-structure-status").textContent.includes("Missing completed history")')
            assert not errors,errors
            (out/'journal-structure-report.json').write_text(json.dumps(dict(passed=True,errors=errors)))
            browser.close()
    finally:server.shutdown()
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--out',type=Path,default=Path('visual-results'));run(ap.parse_args().out)
