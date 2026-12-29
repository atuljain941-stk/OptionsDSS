"""Actual CVD page/JS with synthetic provider checks, no live credentials."""
import argparse,json,threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[2];POSTS=[];SAVED=None
CONFIG=dict(symbols=['/NQ','BTC/USD'],interval='15m',session='extended')
ROWS=[dict(symbol='/NQ',contract='/NQH27',asset='future',unit='contracts',interval='15m',session='futures',supported=True,status='Provider aggregates validated',method='Provider bid/ask aggregate CVD',bar_close='2026-12-24T17:00Z',cvd=15,delta=5,errors=[],bars=[dict(cvd=10,delta=10),dict(cvd=15,delta=5)]),dict(symbol='BTC/USD',supported=False,status='Unavailable / not validated',cvd=None,delta=None,bars=[],errors=['Missing volume fields'])]
def state():return dict(source=SAVED,config=json.loads(SAVED['query_text']) if SAVED else CONFIG,sources=[dict(id=8,label='CVD aggregates')] if SAVED else [],rows=ROWS,notifier_enabled=False)
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*a):pass
 def send(self,data,kind='application/json'):
  self.send_response(200);self.send_header('Content-Type',kind);self.end_headers();self.wfile.write((data if isinstance(data,str) else json.dumps(data)).encode())
 def do_GET(self):
  path=urlparse(self.path).path
  if path.endswith('/api/state'):return self.send(state())
  if path=='/static/cvd.js':return self.send((ROOT/'oiapp/static/cvd.js').read_text(),'application/javascript')
  self.send((ROOT/'templates/cvd.html').read_text(),'text/html')
 def do_POST(self):
  global SAVED
  data=json.loads(self.rfile.read(int(self.headers['Content-Length'])));POSTS.append((self.path,data))
  if self.path.endswith('/validate'):return self.send(dict(ok=True,rows=ROWS,errors=[dict(symbol='BTC/USD',error='Missing volume fields')]))
  c=data['config'];c['symbols']=c['symbols'].split(',');SAVED=dict(id=8,label=data['label'],enabled=data['enabled'],query_text=json.dumps(c));self.send(state())
def run(out):
 out.mkdir(parents=True,exist_ok=True);server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
 try:
  with sync_playwright() as p:
   browser=p.chromium.launch();page=browser.new_page(viewport=dict(width=1440,height=1000));errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
   page.goto(f'http://127.0.0.1:{server.server_port}/mrt-scanner/cvd');page.wait_for_selector('#cvd-results tbody tr')
   assert not POSTS,'Opening must not probe broker or start collectors'
   assert 'master is OFF' in page.inner_text('#cvd-master')
   page.click('#cvd-validate');page.wait_for_function("document.querySelector('#cvd-status').textContent.startsWith('Validation finished')")
   assert POSTS[-1][0].endswith('/validate')
   assert 'Missing volume fields' in page.inner_text('#cvd-results')
   cells=page.locator('#cvd-results tbody tr').nth(1).locator('td');assert cells.nth(3).inner_text()=='—' and cells.nth(4).inner_text()=='—'
   page.select_option('#cvd-chart-symbol','BTC/USD');assert 'unavailable' in page.inner_text('#cvd-chart-note')
   page.select_option('#cvd-chart-symbol','/NQ');assert 'contracts' in page.inner_text('#cvd-chart-note')
   page.check('#cvd-enabled');page.click('#cvd-save');page.wait_for_function("document.querySelector('#cvd-status').textContent.startsWith('Saved.')")
   assert POSTS[-1][1]['enabled'] and POSTS[-1][1]['config']['interval']=='15m'
   page.reload();page.wait_for_selector('#cvd-results tbody tr');assert page.is_checked('#cvd-enabled')
   for width,height in [(1440,1000),(390,844)]:
    page.set_viewport_size(dict(width=width,height=height));page.screenshot(path=str(out/f'cvd-{width}.png'),full_page=True)
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
   assert not errors,errors;browser.close()
  (out/'cvd-report.json').write_text(json.dumps(dict(ok=True,checks=['no opening fetch','explicit live validation','missing data masks CVD','unavailable chart hidden','persisted opt-in capture','master-off notice','desktop/mobile layout'],errors=errors),indent=2))
 finally:server.shutdown()
if __name__=='__main__':
 ap=argparse.ArgumentParser();ap.add_argument('--out',default='visual-results');run(Path(ap.parse_args().out))
