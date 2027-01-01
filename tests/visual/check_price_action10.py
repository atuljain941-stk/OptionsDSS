"""New production page/JS, real synthetic engine readings, no trading services."""
import argparse
from copy import deepcopy
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import importlib
import json
from pathlib import Path
import sys
import threading
import types
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[2]
for suffix,path in [('',ROOT/'oiapp'),('.services',ROOT/'oiapp/services')]:
    pkg=types.ModuleType('_pa10_ui'+suffix);pkg.__path__=[str(path)];sys.modules[pkg.__name__]=pkg
engine=importlib.import_module('_pa10_ui.services.price_action10.engine');book=importlib.import_module('_pa10_ui.services.price_action10.playbook')
sys.path.insert(0,str(ROOT/'tests'));from pa10_fixtures import fixtures
DATA=fixtures();POSTS=[]
CFG=engine.config();MONITORS=[];SOURCE=None

def rows(preview=False):
    out=[]
    for k,symbol in [(1,'SPY'),(5,'QQQ'),(8,'IWM')]:
        r=engine.analyze(DATA[k],CFG,external=dict(prior_high=103,prior_low=95),can_arm=not preview)
        r.update(symbol=symbol,baseline=False,checked_at=DATA[k].index[-1].isoformat(),gamma=dict(regime='unknown',qualified=False,note='Synthetic missing gamma'),data_error=None)
        out.append(r)
    return out

def state():return dict(source=SOURCE,config=CFG,monitors=MONITORS,watchlists=[dict(id=1,name='Options Watchlist (223)')],rows=rows(),events=[],runtime=dict(scanned=3,total=3,cached=0,queued=0,checked_at=DATA[1].index[-1].isoformat(),errors=[]),notifier_enabled=True,telegram_connected=True)
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def send(self,data,kind='application/json'):
        self.send_response(200);self.send_header('Content-Type',kind+'; charset=utf-8');self.end_headers();self.wfile.write((data if isinstance(data,str) else json.dumps(data)).encode())
    def do_GET(self):
        path=urlparse(self.path).path
        if path=='/':return self.send((ROOT/'templates/price_action10.html').read_text(),'text/html')
        if path=='/static/price_action10.js':return self.send((ROOT/'oiapp/static/price_action10.js').read_text(),'application/javascript')
        if path.endswith('/api/playbook'):return self.send(book.document())
        if path.endswith('/api/state'):return self.send(state())
        self.send({})
    def do_POST(self):
        global CFG,SOURCE
        body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));POSTS.append((self.path,body))
        if self.path.endswith('/settings'):
            CFG=engine.config(body['config']);SOURCE=dict(id=7,label=body['label'],enabled=body['enabled'],watchlist_id=body['watchlist_id']);MONITORS[:]=[dict(id=7,label=body['label'])];return self.send(state())
        return self.send(dict(ok=True,preview=True,scanned=3,total=3,candidates=3,rows=rows(True),errors=[]))

def run(out):
    out.mkdir(parents=True,exist_ok=True);server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch();page=browser.new_page(viewport=dict(width=1440,height=1050));errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)));page.goto(f'http://127.0.0.1:{server.server_port}/')
            page.wait_for_selector('[data-pa-setup]');page.wait_for_function('document.querySelector("#pa-timeframe").value==="5m"')
            assert len(POSTS)==0,'Opening page must not start scan/save/send'
            assert page.locator('[data-pa-setup]').count()==11
            page.select_option('#pa-universe','watchlist');assert page.locator('#pa-watchlist').is_visible()
            page.select_option('#pa-watchlist','1');page.fill('#pa-label','Options PA10');page.check('#pa-enabled')
            page.select_option('#pa-timeframe','1h');page.select_option('#pa-session','extended');page.select_option('#pa-gex_mode','strict')
            page.fill('#pa-level_lookback_days','7')
            page.uncheck('[data-pa-setup="2"]');page.click('#pa-save')
            page.wait_for_function('document.querySelector("#pa-action").textContent.includes("Saved")')
            saved=POSTS[-1][1];assert saved['watchlist_id']=='1' and saved['enabled'] and saved['config']['telegram']
            assert saved['config']['timeframe']=='1h' and saved['config']['session']=='extended' and 2 not in saved['config']['setups']
            assert saved['config']['level_lookback_days']==7 and 11 in saved['config']['setups']
            page.click('#pa-preview');page.wait_for_function('document.querySelector("#pa-status").textContent.includes("PREVIEW")')
            assert POSTS[-1][0].endswith('/preview');assert page.locator('#pa-rows tr').count()==3
            page.locator('[data-pa-row="0"]').click();assert page.locator('#pa-chart svg').is_visible()
            assert page.locator('#pa-details').text_content()
            page.locator('#pa-playbook summary').first.click();assert page.locator('#pa-rules .rule').count()==11
            page.locator('#pa-rules .rule summary').first.click()
            assert 'trend line' in page.locator('#pa-rules .rule').first.text_content()
            for width,height in [(1440,1050),(390,844)]:
                page.set_viewport_size(dict(width=width,height=height));page.screenshot(path=str(out/f'price-action10-{width}.png'),full_page=True)
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'),'Page must contain mobile overflow'
            page.click('#pa-return');page.wait_for_function('!document.querySelector("#pa-status").textContent.includes("PREVIEW")')
            assert not errors,errors
            (out/'price-action10-report.json').write_text(json.dumps(dict(passed=True,errors=errors,requests=len(POSTS)),indent=2));browser.close()
    finally:server.shutdown()
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--out',type=Path,default=Path('visual-results'));run(ap.parse_args().out)
