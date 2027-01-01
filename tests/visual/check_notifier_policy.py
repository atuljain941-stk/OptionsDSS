"""Actual notifier HTML/JS; fixture APIs only, no messages or live providers."""
import argparse
import json
from pathlib import Path
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from flask import Flask, render_template
from playwright.sync_api import sync_playwright
from check_price_action10 import engine

ROOT=Path(__file__).resolve().parents[2]
APP=Flask(__name__,template_folder=str(ROOT/'templates'))
SOURCE=dict(id=1,kind='scanner_query',label='EMA13_EMA50_1h_CO',enabled=1,
            interval_sec=3600,watchlist_id='1',benchmark='SPY',query_text='CrossAbove(ema13("1h"),ema50("1h"))',
            run_session='regular',candle_session='regular',refresh_before_run=1,
            last_error='Partial price refresh: 18/40 symbols ready; 22 skipped. No stale prices used.')


class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_GET(self):
  path=urlparse(self.path).path;kind='application/json';body={'ok':True}
  if path=='/signal-notifier/':
   kind='text/html'
   with APP.test_request_context():body=render_template('signal_notifier.html')
  elif path=='/static/signal_notifier.js':kind='application/javascript';body=(ROOT/'oiapp/static/signal_notifier.js').read_text()
  elif path.startswith('/static/'):kind='text/css';body=''
  elif path.endswith('/picker/watchlists'):body={'watchlists':[{'id':1,'name':'Options Watchlist'}]}
  elif path.endswith('/picker/scanners'):body={'scanners':[]}
  elif path.endswith('/picker/dashboards'):body={'dashboards':[]}
  elif path=='/signal-notifier/sources':body={'sources':[SOURCE]}
  elif path=='/price-action-10/api/state':
   body={'config':engine.config(),'setups':engine.NAMES,'watchlists':[{'id':1,'name':'Options Watchlist'}]}
  elif path.endswith('/config'):body={'enabled':True,'interval_sec':3600}
  elif path.endswith('/history/sources'):body={'sources':[]}
  elif path.endswith('/history'):body={'rows':[]}
  elif path=='/pattern-scanner/patterns':body={'patterns':[],'timeframes':['1d','1h']}
  self.reply(body,kind)
 def do_PUT(self):
  SOURCE.update(json.loads(self.rfile.read(int(self.headers.get('Content-Length',0)))))
  self.reply({'ok':True,'source':SOURCE})
 def reply(self,body,kind='application/json'):
  if not isinstance(body,str):body=json.dumps(body)
  self.send_response(200);self.send_header('Content-Type',kind+'; charset=utf-8');self.end_headers();self.wfile.write(body.encode())


def run(out):
 out.mkdir(parents=True,exist_ok=True)
 server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
 errors=[]
 try:
  with sync_playwright() as p:
   browser=p.chromium.launch();page=browser.new_page(viewport={'width':1440,'height':1050})
   page.on('pageerror',lambda e:errors.append(str(e)))
   response=page.goto(f'http://127.0.0.1:{server.server_port}/signal-notifier/');assert response.status==200
   page.locator('[data-action="edit"]').first.wait_for(state='attached')
   if not page.locator('[data-action="edit"]').first.is_visible():page.locator('#sn-sources-title > span').click()
   assert 'Partial price refresh: 18/40' in page.locator('body').inner_text()
   page.screenshot(path=str(out/'notifier-partial-price-refresh.png'),full_page=True)
   page.locator('[data-action="edit"]').first.click()
   page.select_option('#sn-f-run-session','extended');page.select_option('#sn-f-candle-session','extended')
   assert page.locator('#sn-f-refresh-prices').is_checked()
   page.locator('#sn-f-refresh-prices').uncheck()
   page.screenshot(path=str(out/'notifier-source-policy-desktop.png'),full_page=True)
   page.locator('#sn-modal-save').click()
   page.wait_for_function("document.querySelector('#sn-modal-backdrop').style.display==='none'")
   assert SOURCE['refresh_before_run'] is False and SOURCE['run_session']=='extended' and SOURCE['candle_session']=='extended',SOURCE
   page.reload();page.locator('[data-action="edit"]').first.wait_for(state='attached')
   if not page.locator('[data-action="edit"]').first.is_visible():page.locator('#sn-sources-title > span').click()
   page.locator('[data-action="edit"]').first.click()
   assert page.locator('#sn-f-run-session').input_value()=='extended'
   assert page.locator('#sn-f-candle-session').input_value()=='extended'
   assert page.locator('#sn-f-interval').input_value()=='60'
   assert not page.locator('#sn-f-refresh-prices').is_checked()
   for tab in page.locator('.sn-kind-tab').all():
    tab.click();assert page.locator('#sn-f-refresh-prices').is_visible()
   page.locator('[data-kind="pa10"]').click()
   page.locator('#sn-pa10-timeframe').wait_for()
   assert page.locator('.sn-pa10-setup').count()==11
   page.screenshot(path=str(out/'notifier-pa10-desktop.png'),full_page=True)
   page.set_viewport_size({'width':390,'height':844});page.screenshot(path=str(out/'notifier-source-policy-mobile.png'),full_page=True)
   page.locator('#sn-modal-cancel').click()
   SOURCE.update(kind='pa10',label='Hourly price action',query_text=json.dumps(engine.config()),refresh_before_run=1,run_session='regular',candle_session='regular')
   page.reload();page.locator('[data-action="edit"]').first.wait_for(state='attached')
   if not page.locator('[data-action="edit"]').first.is_visible():page.locator('#sn-sources-title > span').click()
   page.locator('[data-action="edit"]').first.click();page.locator('#sn-pa10-timeframe').wait_for()
   page.select_option('#sn-pa10-timeframe','1h');page.select_option('#sn-f-candle-session','extended')
   for box in page.locator('.sn-pa10-setup').all():box.uncheck()
   page.locator('.sn-pa10-setup[value="11"]').check()
   page.locator('#sn-pa10-level_lookback_days').fill('25')
   page.locator('#sn-f-refresh-prices').check();page.locator('#sn-modal-save').click()
   page.wait_for_function("document.querySelector('#sn-modal-backdrop').style.display==='none'")
   saved=json.loads(SOURCE['query_text'])
   assert saved['timeframe']=='1h' and saved['session']=='extended' and saved['setups']==[11] and saved['level_lookback_days']==25,saved
   assert SOURCE['refresh_before_run'] is True
   assert not errors,errors
   (out/'notifier-report.json').write_text(json.dumps({'http':200,'saved_policy':{k:SOURCE[k] for k in ['refresh_before_run','run_session','candle_session']},'page_errors':errors},indent=2))
   browser.close()
 finally:server.shutdown()


if __name__=='__main__':
 parser=argparse.ArgumentParser();parser.add_argument('--out',type=Path,default=Path('visual-results'));args=parser.parse_args();run(args.out)


