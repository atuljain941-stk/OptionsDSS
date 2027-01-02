"""Production template/JS and synthetic causal engine state, no broker calls."""
import argparse
from copy import deepcopy
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
from pathlib import Path
import sys
import threading
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[2];sys.path.insert(0,str(ROOT/'tests'))
from leadership_bases_regression import engine,lifecycle,verticals
CFG=engine.config();SOURCE=None;POSTS=[];MONITORS=[];FAIL=False


def rows():
    c,first,second,third=lifecycle();result=[]
    for symbol,stage in [('LEAD',first),('BREAK',second),('RETEST',third)]:
        r=deepcopy(stage[2]);r.update(symbol=symbol,profile=CFG['profile'],timeframe=CFG['timeframe'],checked_at=stage[0].index[-1].isoformat(),member=True)
        if CFG['profile']=='credit_vertical':r['vertical']=verticals.select(r,CFG,None,{},stage[0].index[-1],False)
        result.append(r)
    return result


def state():return dict(source=SOURCE,config=CFG,monitors=MONITORS,watchlists=[dict(id=1,name='Options Watchlist')],rows=rows(),events=[],
    runtime=dict(scanned=3,total=3,cached=0,remaining=0,errors=[],checked_at='2026-12-30T21:00:10+00:00'),notifier_enabled=True)


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def send(self,data,kind='application/json',status=200):
        self.send_response(status);self.send_header('Content-Type',kind+'; charset=utf-8');self.end_headers();self.wfile.write((data if isinstance(data,str) else json.dumps(data)).encode())
    def do_GET(self):
        path=urlparse(self.path).path
        if path=='/':return self.send((ROOT/'templates/leadership_bases.html').read_text(),'text/html')
        if path=='/static/leadership_bases.js':return self.send((ROOT/'oiapp/static/leadership_bases.js').read_text(),'application/javascript')
        if path.endswith('/api/state'):return self.send(state())
        if path.endswith('/observations'):return self.send(dict(observations=[]))
        self.send({})
    def do_POST(self):
        global CFG,SOURCE
        body=json.loads(self.rfile.read(int(self.headers['Content-Length'])));POSTS.append((self.path,body))
        if FAIL:return self.send(dict(error='Synthetic missing completed 4h history for LEAD; refresh required prices.'),status=400)
        if self.path.endswith('/settings'):
            CFG=engine.config(body['config']);SOURCE=dict(id=9,label=body['label'],watchlist_id=body['watchlist_id'],enabled=body['enabled'],
                interval_sec=body['interval_sec'],refresh_before_run=body['refresh_before_run'],run_session=body['run_session']);MONITORS[:]=[dict(id=9,label=body['label'])];return self.send(state())
        if self.path.endswith('/note'):return self.send(dict(ok=True))
        self.send(dict(ok=True,preview=True,scanned=3,total=3,rows=rows(),errors=[]))


def run(out):
    global FAIL
    out.mkdir(parents=True,exist_ok=True);server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch();page=browser.new_page(viewport=dict(width=1440,height=1050));errors=[]
            page.on('pageerror',lambda e:errors.append(str(e)));page.goto(f'http://127.0.0.1:{server.server_port}/')
            page.wait_for_selector('#lb-num-base_bars',state='attached');page.wait_for_function('!document.querySelector("#lb-save").disabled');assert not POSTS
            assert not page.is_visible('#lb-symbol-wrap');assert page.is_visible('#lb-watch-wrap');assert not page.is_checked('#lb-option-check');assert not page.is_checked('#lb-enabled');assert page.is_checked('#lb-refresh')
            page.select_option('#lb-watch','1');page.fill('#lb-label','Options · Daily leaders');page.select_option('#lb-profile','credit_vertical')
            page.click('#lb-save');page.wait_for_function('document.querySelector("#lb-status").textContent.includes("saved")')
            saved=POSTS[-1][1];assert not saved['config']['option_check'] and not saved['enabled']
            assert saved['config']['timeframe']=='1d' and saved['watchlist_id']=='1' and saved['refresh_before_run']
            assert page.locator('.candidate').count()==3;assert 'Underlying-only idea' in page.locator('#lb-rows').inner_text()
            page.locator('[data-chart="LEAD"] summary').click();page.wait_for_selector('[data-symbol="LEAD"] svg')
            assert page.locator('[data-symbol="LEAD"] svg').count()==1
            page.locator('#lb-options summary').click();assert page.is_disabled('#lb-option-refresh')
            page.check('#lb-option-check');assert not page.is_disabled('#lb-option-refresh');page.check('#lb-option-refresh')
            page.check('#lb-enabled');page.select_option('#lb-timeframe','4h');page.select_option('#lb-session','extended')
            page.click('#lb-save');page.wait_for_function('document.querySelector("#lb-timeframe").value==="4h" && !document.querySelector("#lb-save").disabled')
            saved=POSTS[-1][1];assert saved['config']['option_check'] and saved['config']['option_refresh'] and saved['enabled'];assert saved['config']['session']=='extended'
            page.fill('#lb-label','Unsaved change');page.select_option('#lb-filter','Ready');assert page.locator('.candidate').count()==1
            page.select_option('#lb-filter','all');page.click('#lb-preview');page.wait_for_function('document.querySelector("#lb-status").textContent.includes("Preview complete")')
            assert POSTS[-1][0].endswith('/preview');assert page.input_value('#lb-label')=='Unsaved change'
            FAIL=True;page.click('#lb-preview');page.wait_for_selector('#lb-error:visible');assert 'missing completed 4h history' in page.inner_text('#lb-error');FAIL=False
            page.click('#lb-preview');page.wait_for_function('document.querySelector("#lb-error").hidden && !document.querySelector("#lb-preview").disabled')
            page.select_option('#lb-screen','0');page.locator('[data-chart="RETEST"] summary').click()
            for width,height in [(1440,1050),(390,844)]:
                page.set_viewport_size(dict(width=width,height=height));page.screenshot(path=str(out/f'leadership-bases-{width}.png'),full_page=True)
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+1'),'Mobile horizontal overflow'
            assert not errors,errors
            (out/'leadership-bases-report.json').write_text(json.dumps(dict(passed=True,page_errors=errors,requests=len(POSTS),option_checks_default_off=True),indent=2));browser.close()
    finally:server.shutdown()


if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--out',type=Path,default=Path('visual-results'));run(ap.parse_args().out)
