"""Production Scanner Builder inline JS, deterministic API; no broker or Telegram."""
import argparse,json,threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[2]
POSTS=[];DEFINITIONS=[];PRIMITIVES=[];MODE="ok"
QUERY='CISDThenMSS("bull", "selected", 20, 5, 0, 2, false)'
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*a):pass
 def send(self,data,kind='application/json',status=200):
  self.send_response(status);self.send_header('Content-Type',kind);self.end_headers();self.wfile.write((data if isinstance(data,str) else json.dumps(data)).encode())
 def do_GET(self):
  path=urlparse(self.path).path
  if path=='/scanner-builder':return self.send((ROOT/'templates/scanner_builder.html').read_text(),'text/html')
  if path in ('/static/style.css','/static/theme_uplift.css','/static/panel_tools.js','/static/custom_primitives.js','/static/scanner_diagnostics.js'):
   target=ROOT/'oiapp'/path.lstrip('/');return self.send(target.read_text(),'text/css' if path.endswith('.css') else 'application/javascript')
  if path.endswith('/api/settings/timeout'):return self.send(dict(timeout_sec=120))
  if path.endswith('/api/watchlists'):return self.send(dict(watchlists=[dict(id=1,name='Options Watchlist',symbol_count=223,is_default=1)]))
  if path.endswith('/api/definitions'):return self.send(dict(definitions=DEFINITIONS))
  if path.endswith('/api/catalog'):return self.send(dict(saved_scanners=DEFINITIONS,builtin_scanners=[],function_meta=[dict(name=r['name'],signature=r['name']+'('+r['parameters']+')',description=r['description'],return_type='value',category='My primitives',custom=True) for r in PRIMITIVES]))
  if path.endswith('/api/custom-primitives'):return self.send(dict(primitives=PRIMITIVES))
  if path.endswith('/api/column-templates'):return self.send(dict(templates=[]))
  self.send({})
 def do_POST(self):
  path=urlparse(self.path).path;d=json.loads(self.rfile.read(int(self.headers['Content-Length'])));POSTS.append((path,d))
  if path.endswith('/api/custom-primitives/validate'):return self.send(dict(ok=True,primitive=d))
  if path.endswith('/api/custom-primitives'):
   row=dict(d,revision=1);PRIMITIVES.append(row);return self.send(dict(ok=True,primitive=row))
  if path.endswith('/api/definitions'):
   row=dict(d,id=len(DEFINITIONS)+1);DEFINITIONS.append(row);return self.send(dict(ok=True,definition=row))
  if path.endswith('/api/run'):
   if MODE=='parse':return self.send(dict(error='Unknown primitive: BadATR',stage='query parsing',error_type='ValueError',request_id='parse-ref',suggestions=['Check the primitive name and parameter help.']),status=400)
   if MODE=='html':return self.send('<html><h1>Internal Server Error</h1></html>','text/html',500)
   if MODE=='partial':return self.send(dict(count=0,results=[],error_count=2,loaded_count=1,errors=[dict(symbol='SPY',error='Missing weekly history',stage='history loading',timeframe='1w'),dict(symbol='QQQ',error='Bad OHLC values',stage='evaluation',timeframe='4h',expression='ATR(14, "4h")')]))
   if MODE=='exception':return self.send(dict(error='Cannot convert OHLC values',stage='condition evaluation',error_type='ValueError',request_id='eval-ref'),status=500)
   return self.send(dict(ok=True,count=1,default_timeframe=d['default_timeframe'],benchmark='SPY',symbols=['TEST'],results=[dict(symbol='TEST',price=102,reason=['Synthetic candle close'],_result_columns={})],clauses=[],loaded_count=1,result_columns=d['columns']))
  self.send({})
 def do_PUT(self):
  d=json.loads(self.rfile.read(int(self.headers['Content-Length'])));POSTS.append((self.path,d));sid=int(self.path.rsplit('/',1)[1]);row=next(r for r in DEFINITIONS if r['id']==sid);row.update(d);self.send(dict(ok=True,definition=row))
def run(out):
 global MODE
 out.mkdir(parents=True,exist_ok=True)
 server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
 try:
  with sync_playwright() as p:
   browser=p.chromium.launch();page=browser.new_page(viewport=dict(width=1440,height=1050));errors=[]
   page.on('pageerror',lambda e:errors.append(str(e)))
   page.goto(f'http://127.0.0.1:{server.server_port}/scanner-builder')
   page.wait_for_function("document.querySelector('#watchlistSel').value==='1' && document.querySelector('#logic-chips').children.length>0")
   page.wait_for_function("document.querySelector('[data-pt-title*=\"Tools\"]').classList.contains('pt-on')")
   page.locator('[data-pt-title*="Tools"].pt-collapsed .pt-c').click()
   assert not POSTS,'Opening Scanner Builder must not start a scan'
   page.locator('#customPrimitivePanel > summary').click()
   page.wait_for_function("document.querySelector('#cp-body').value.includes('StrongCandle')")
   page.locator('#cp-validate').click();page.wait_for_function("document.querySelector('#cp-status').textContent.includes('valid')")
   assert all('/api/run' not in path for path,d in POSTS),'Validating a primitive must not run a scanner'
   page.locator('#cp-save').click();page.wait_for_function("document.querySelector('#cp-status').textContent.includes('Saved StrongSRBreak')")
   assert PRIMITIVES[0]['parameters']=='side="bear", tf="selected", bars=1, pivot=10'
   page.wait_for_function("[...document.querySelector('#primitiveSelect').options].some(o=>o.textContent.includes('StrongSRBreak'))")
   page.locator('#cp-insert').click();assert 'StrongSRBreak()' in page.input_value('#queryText')
   page.locator('#customPrimitivePanel').evaluate("el=>el.scrollIntoView({block:'start'})")
   page.screenshot(path=str(out/'custom-primitives-desktop.png'))
   page.set_viewport_size(dict(width=390,height=844))
   page.locator('#customPrimitivePanel').evaluate("el=>el.scrollIntoView({block:'start'})")
   for selector in ['#cp-name','#cp-parameters','#cp-body']:
    bounds=page.locator(selector).bounding_box();assert bounds['x']>=0 and bounds['x']+bounds['width']<=390,(selector,bounds)
   page.screenshot(path=str(out/'custom-primitives-mobile.png'))
   page.locator('#cp-save').scroll_into_view_if_needed();page.screenshot(path=str(out/'custom-primitives-mobile-actions.png'))
   page.set_viewport_size(dict(width=1440,height=1050));page.locator('#customPrimitivePanel > summary').click()

   assert page.input_value('#timeframeSel')=='1d'
   page.fill('#queryText',QUERY);page.select_option('#timeframeSel','1h');page.click('#runBtn')
   page.wait_for_function("document.querySelector('#resultsSummary').textContent.includes('Query timeframe: 1h')")
   assert POSTS[-1][1]['default_timeframe']=='1h' and POSTS[-1][1]['query_text']==QUERY
   page.select_option('#timeframeSel','4h');assert page.input_value('#queryText')==QUERY
   page.click('#validateBtn')
   page.wait_for_function("document.querySelector('#status').textContent.includes('Valid query')")
   assert POSTS[-1][1]['default_timeframe']=='4h'
   page.fill('#scannerName','Options CISD');page.click('#saveBtn')
   page.wait_for_function("document.querySelector('#savedScannerSelect').options.length===2")
   assert DEFINITIONS[0]['default_timeframe']=='4h'
   page.select_option('#timeframeSel','2h');page.click('#loadSavedBtn')
   page.wait_for_function("document.querySelector('#timeframeSel').value==='4h'")
   page.select_option('#timeframeSel','2h')
   with page.expect_response(lambda r:r.request.method=='PUT' and '/api/definitions/' in r.url):page.click('#updateBtn')
   assert DEFINITIONS[0]['default_timeframe']=='2h'
   page.click('#runSavedBtn');page.wait_for_function("document.querySelector('#resultsSummary').textContent.includes('Query timeframe: 2h')")
   assert POSTS[-1][1]['default_timeframe']=='2h' and POSTS[-1][1]['query_text']==QUERY
   page.reload();page.wait_for_function("document.querySelector('#logic-chips').children.length>0")
   assert page.input_value('#timeframeSel')=='2h' and page.input_value('#queryText')==QUERY
   page.locator('[data-pt-title*="Tools"] .pt-c').click()
   assert page.evaluate("getComputedStyle(document.body).backgroundColor !== 'rgba(0, 0, 0, 0)'")
   for width,height in [(1440,1050),(390,844)]:
    page.set_viewport_size(dict(width=width,height=height));page.screenshot(path=str(out/f'scanner-timeframe-{width}.png'),full_page=True)
    assert page.locator('#timeframeSel').is_visible()
    assert page.locator('#timeframeSel').bounding_box()['x']+page.locator('#timeframeSel').bounding_box()['width']<=width, 'Timeframe selector outside viewport'
   # Exercise the production Run and Validate handlers with detailed failures.
   weekly='(ema13("1w") - ema50("1w") >= ATR(14,"1w")*1.2 AND CrossAbove(ema13("4h") - ema50("4h"),ATR(14,"4h")*1.2)) OR (ema13("1w") - ema50("1w") <= -ATR(14,"1w")*1.2 AND CrossBelow(ema13("4h") - ema50("4h"),-ATR(14,"4h")*1.2))'
   page.fill('#queryText',weekly)
   MODE='parse';page.click('#runBtn')
   page.wait_for_function("document.querySelector('#status').textContent.includes('BadATR')")
   assert 'HTTP 400' in page.locator('#scanDiagnostics').inner_text()
   assert 'parse-ref' in page.locator('#scanDiagnostics').inner_text()
   assert 'parameter help' in page.locator('#scanDiagnostics').inner_text()
   assert page.locator('#resultsCsvBox').input_value()==''
   MODE='html';page.click('#runBtn')
   page.wait_for_function("document.querySelector('#scanDiagnostics').textContent.includes('non-JSON')")
   assert 'HTTP 500' in page.locator('#scanDiagnostics').inner_text()
   assert '<html>' not in page.locator('#scanDiagnostics').inner_text()
   MODE='exception';page.click('#validateBtn')
   page.wait_for_function("document.querySelector('#status').textContent.includes('Validation failed: Cannot convert OHLC values')")
   assert 'eval-ref' in page.locator('#scanDiagnostics').inner_text()
   MODE='partial';page.click('#runBtn')
   page.wait_for_function("document.querySelector('#status').textContent.includes('incomplete')")
   assert 'SPY' in page.locator('#scanDiagnostics').inner_text()
   assert 'QQQ' in page.locator('#scanDiagnostics').inner_text()
   assert 'ATR(14, "4h")' in page.locator('#scanDiagnostics').inner_text()
   assert 'backfill' in page.locator('#scanDiagnostics').inner_text()
   page.set_viewport_size(dict(width=1440,height=1050))
   page.locator('#scanDiagnostics').scroll_into_view_if_needed();page.screenshot(path=str(out/'scanner-errors-desktop.png'))
   page.set_viewport_size(dict(width=390,height=844))
   page.locator('#scanDiagnostics').scroll_into_view_if_needed();page.screenshot(path=str(out/'scanner-errors-mobile.png'))
   MODE='ok';page.click('#runBtn')
   page.wait_for_function("document.querySelector('#scanDiagnostics').hidden && document.querySelector('#status').textContent.includes('Done')")
   assert 'Done' in page.locator('#status').inner_text()
   assert not errors,errors
   (out/'scanner-timeframe-report.json').write_text(json.dumps(dict(passed=True,requests=len(POSTS),errors=errors),indent=2));browser.close()
 finally:server.shutdown()
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--out',type=Path,default=Path('visual-results'));run(p.parse_args().out)


