"""Real connection page/JS in Chromium; synthetic provider endpoints only."""
import argparse
import json
from pathlib import Path
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

ROOT=Path(__file__).resolve().parents[2]
STATE=dict(fallback=True,saved=False,tests=0)


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def do_GET(self):
        path=urlparse(self.path).path
        if path=='/connections/market-data':
            return self.reply((ROOT/'templates/market_data_connection.html').read_text(),'text/html')
        if path=='/static/market_data_connection.js':
            return self.reply((ROOT/'oiapp/static/market_data_connection.js').read_text(),'application/javascript')
        return self.reply(dict(configured=True,environment='production',sdk_version='fixture',
                          credential_sources=dict(client_secret='saved settings',refresh_token='saved settings'),
                          fallback_enabled=STATE['fallback']))
    def do_POST(self):
        path=urlparse(self.path).path
        data=json.loads(self.rfile.read(int(self.headers.get('Content-Length',0))))
        if path.endswith('/fallback'):
            STATE['fallback']=data['enabled'];return self.reply(dict(ok=True))
        if path=='/realtime/config':
            STATE['saved']=True;return self.reply(dict(ok=True,still_connecting=False))
        if path.endswith('/yahoo-test'):
            return self.reply(dict(ok=True,source='yfinance',candles=90,timestamp='2026-12-23T11:30:00-05:00',
                                   detail='Yahoo history works; may be delayed. Tastytrade not verified.'))
        STATE['tests']+=1
        if not data.get('use_saved',True):
            return self.reply(dict(ok=False,results=[dict(name='Tastytrade OAuth',status='fail',http_status=400,
                detail='Tastytrade OAuth: invalid_grant / Invalid JWT',
                hint='Verify production vs sandbox. This test does not save credentials.')]))
        return self.reply(dict(ok=True,credentials='saved',results=[
            dict(name='Tastytrade OAuth',status='pass',detail='Production grant accepted'),
            dict(name='Tastytrade SPY quote',status='pass',price=727.12,timestamp='2026-12-23T16:30:00Z'),
            dict(name='Tastytrade SPY 15m candles',status='pass',candles=100,detail='Native DXLink test; no fallback used')]))
    def reply(self,value,kind='application/json'):
        if not isinstance(value,str):value=json.dumps(value)
        self.send_response(200);self.send_header('Content-Type',kind+'; charset=utf-8');self.end_headers()
        self.wfile.write(value.encode())


def run(out):
    out.mkdir(parents=True,exist_ok=True)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    errors=[]
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch();page=browser.new_page(viewport=dict(width=1440,height=1050))
            page.on('pageerror',lambda error:errors.append(str(error)))
            response=page.goto(f'http://127.0.0.1:{server.server_port}/connections/market-data')
            assert response.status==200
            page.wait_for_function("document.querySelector('#connectionStatus').textContent.includes('production')")
            assert STATE['tests']==0 # Page load must never authenticate automatically.
            page.locator('#clientSecret').fill('fixture-secret');page.locator('#refreshToken').fill('fixture-token')
            page.locator('#testEntered').click()
            page.get_by_text('Tastytrade OAuth: invalid_grant / Invalid JWT',exact=True).wait_for()
            assert not STATE['saved']
            assert 'fixture-secret' not in page.locator('body').inner_text()
            page.screenshot(path=str(out/'market-data-auth-failure-desktop.png'),full_page=True)
            page.locator('#testSaved').click()
            page.get_by_text('PASS · Tastytrade SPY 15m candles',exact=True).wait_for()
            page.screenshot(path=str(out/'market-data-connection-desktop.png'),full_page=True)
            page.locator('#fallback').uncheck()
            page.get_by_text('Automatic Yahoo price fallback disabled and saved.',exact=True).wait_for()
            page.reload();page.wait_for_function("!document.querySelector('#fallback').disabled")
            assert not page.locator('#fallback').is_checked()
            page.locator('#fallback').check()
            page.get_by_text('Automatic Yahoo price fallback enabled and saved.',exact=True).wait_for()
            page.locator('#testYahoo').click()
            page.get_by_text('Yahoo history works; may be delayed. Tastytrade not verified.',exact=True).wait_for()
            page.set_viewport_size(dict(width=390,height=844))
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(out/'market-data-connection-mobile.png'),full_page=True)
            page.locator('#clientSecret').fill('fixture-secret');page.locator('#refreshToken').fill('fixture-token')
            page.locator('#save').click()
            page.get_by_text('PASS · Tastytrade SPY 15m candles',exact=True).wait_for()
            assert STATE['saved'];assert page.locator('#clientSecret').input_value()==''
            assert page.locator('#refreshToken').input_value()==''
            assert not errors,errors
            (out/'market-data-report.json').write_text(json.dumps(dict(http=200,page_errors=errors,
                persistent_switch=True,entered_test_does_not_save=True,credentials_hidden=True,
                auth_failure_visible=True,saved_test_stages=3,save_retests=True),indent=2))
            browser.close()
    finally:server.shutdown()


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--out',type=Path,default=Path('visual-results'))
    run(parser.parse_args().out)
