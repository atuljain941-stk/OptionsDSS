"""Actual EMA Context page/JS; deterministic APIs, no market calls or Telegram."""
import argparse,json,threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse,parse_qs
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[2]
POSTS=[];SOURCES={}
CONFIG=dict(timeframe='1d',min_ema_gap_pct=0,side='both',session='extended',symbols=['SPY','QQQ','IWM'],telegram=False,contexts=['consolidation','continuation','reversal'],first_touch_only=True,lookback=20,max_stretch=2,range_atr=4,reversal_move=3)
ROW=dict(symbol='SPY',timeframe='1d',min_ema_gap_pct=0,side='bull',context='continuation',match=True,bar_close='2026-12-23T21:00:00Z',entry=100,idea='First EMA13 touch after bullish crossover',commentary='First EMA13 touch confirmed. RSI rising; MACD improving.',setup=dict(ema13=99,ema50=96,ema_gap_pct=3.125,min_ema_gap_pct=.5),market_regime=dict(state='Bullish'),sector=dict(name='Broad-market / futures',regime=dict(state='Not applicable')),market_alignment='Aligned with SPY')
def state(sid):
 src=SOURCES.get(sid)
 cfg=json.loads(src['query_text']) if src else CONFIG
 row=dict(ROW,context='stretch_cisd',setup_timeframe=cfg['timeframe'],timeframe=cfg.get('confirmation_tf','1h'),side='bear',idea='CISD then MSS candle-close confirmation',commentary='Weekly stretch: RSIDiff90 +25, close/EMA13 +2 ATR. 4H CISD and later MSS confirmed. Countertrend candidate; review resistance.') if cfg.get('mode')=='stretch_cisd' else ROW
 return dict(source=src,config=cfg,monitors=[dict(id=s['id'],label=s['label']) for s in SOURCES.values()],watchlists=[dict(id=1,name='Options Watchlist'),dict(id=2,name='UltraLiquid')],rows=[row] if src else [],events=[dict(symbol='SPY',bar=ROW['bar_close'],status='sent',signal=ROW)] if src else [],notifier_enabled=True,telegram_connected=True)
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*a):pass
 def send(self,data,kind='application/json'):
  self.send_response(200);self.send_header('Content-Type',kind);self.end_headers();self.wfile.write((data if isinstance(data,str) else json.dumps(data)).encode())
 def do_GET(self):
  u=urlparse(self.path)
  if u.path=='/static/ema_context.js':return self.send((ROOT/'oiapp/static/ema_context.js').read_text(),'application/javascript')
  if u.path.endswith('/api/state'):return self.send(state(parse_qs(u.query).get('source_id',['new'])[0]))
  self.send((ROOT/'templates/ema_context.html').read_text(),'text/html')
 def do_POST(self):
  d=json.loads(self.rfile.read(int(self.headers['Content-Length'])));POSTS.append((self.path,d))
  if self.path.endswith('/preview'):return self.send(dict(rows=[ROW],scanned=3,total=3,candidates=1,errors=[],preview=True))
  sid=str(d.get('source_id') or len(SOURCES)+1)
  SOURCES[sid]=dict(id=int(sid),label=d['label'],watchlist_id=d['watchlist_id'],enabled=d['enabled'],query_text=json.dumps(d['config']))
  self.send(state(sid))
def run(out):
 out.mkdir(parents=True,exist_ok=True)
 server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
 try:
  with sync_playwright() as p:
   browser=p.chromium.launch();page=browser.new_page(viewport=dict(width=1440,height=1050));errors=[]
   page.on('pageerror',lambda e:errors.append(str(e)))
   page.goto(f'http://127.0.0.1:{server.server_port}/mrt-scanner/ema-context');page.wait_for_function("document.querySelector('#status').textContent.startsWith('Ready')")
   assert not POSTS
   assert not page.locator('#ema-session-label').is_visible()
   assert len(page.locator('#ema-timeframe option').all())==10
   page.select_option('#ema-universe','watchlist');page.select_option('#ema-watchlist','1');page.fill('#ema-name','Daily first touches')
   page.fill('#ema-gap','0.5');page.check('#ema-enabled');page.check('#ema-telegram');page.click('#ema-save')
   page.wait_for_function("document.querySelector('#status').textContent.startsWith('Saved.')")
   assert POSTS[-1][1]['config']['timeframe']=='1d' and POSTS[-1][1]['watchlist_id']=='1'
   assert POSTS[-1][1]['config']['min_ema_gap_pct']==.5
   page.click('#ema-new');page.wait_for_function("document.querySelector('#status').textContent.startsWith('New monitor.')")
   page.select_option('#ema-universe','watchlist');page.select_option('#ema-watchlist','2');page.select_option('#ema-timeframe','4h');page.fill('#ema-name','4H UltraLiquid')
   assert page.locator('#ema-session-label').is_visible()
   page.fill('#ema-gap','0.25')
   page.check('#ema-enabled');page.check('#ema-telegram');page.click('#ema-save');page.wait_for_function("document.querySelector('#status').textContent.startsWith('Saved.')")
   assert len(SOURCES)==2 and POSTS[-1][1].get('source_id') is None
   assert json.loads(SOURCES['1']['query_text'])['timeframe']=='1d'
   assert json.loads(SOURCES['2']['query_text'])['timeframe']=='4h'
   assert json.loads(SOURCES['2']['query_text'])['min_ema_gap_pct']==.25
   assert json.loads(SOURCES['1']['query_text'])['min_ema_gap_pct']==.5
   page.select_option('#ema-monitors','1');page.wait_for_function("document.querySelector('#ema-name').value==='Daily first touches'")
   assert page.input_value('#ema-gap')=='0.5'
   assert page.input_value('#ema-watchlist')=='1' and page.is_checked('#ema-telegram')
   page.click('#ema-preview');page.wait_for_function("document.querySelector('#status').textContent.startsWith('Preview only')")
   assert POSTS[-1][0].endswith('/preview') and POSTS[-1][1]['config']['min_ema_gap_pct']==.5
   assert 'First EMA13 touch' in page.inner_text('#ema-results') and 'SPY / sector (daily)' in page.inner_text('#ema-results')
   assert 'sent' in page.inner_text('#ema-events')
   for width,height in [(1440,1050),(390,844)]:
    page.set_viewport_size(dict(width=width,height=height));page.screenshot(path=str(out/f'ema-context-{width}.png'),full_page=True)
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Page overflow'
   page.reload();page.wait_for_function("document.querySelector('#ema-name').value==='Daily first touches'")
   assert page.input_value('#ema-timeframe')=='1d' and page.input_value('#ema-gap')=='0.5'
   page.select_option('#ema-monitors','2');page.wait_for_function("document.querySelector('#ema-gap').value==='0.25'")
   assert page.input_value('#ema-timeframe')=='4h'
   page.click('#ema-new');page.wait_for_function("document.querySelector('#status').textContent.startsWith('New monitor.')")
   page.select_option('#ema-mode','stretch_cisd');page.select_option('#ema-timeframe','1w');page.select_option('#ema-confirmation','4h')
   assert page.locator('#ema-session-label').is_visible() and page.locator('#ema-cisd-settings').is_visible()
   assert not page.locator('#ema-context-checks').is_visible()
   page.check('#ema-mss');page.fill('#ema-name','Weekly stretch to 4H CISD');page.click('#ema-save')
   page.wait_for_function("document.querySelector('#status').textContent.startsWith('Saved.')")
   assert POSTS[-1][1]['config']['mode']=='stretch_cisd' and POSTS[-1][1]['config']['confirmation_tf']=='4h'
   assert POSTS[-1][1]['config']['timeframe']=='1w' and POSTS[-1][1]['config']['require_mss']
   page.reload();page.wait_for_function("document.querySelector('#ema-heading').textContent==='Overstretch → CISD'")
   assert page.input_value('#ema-timeframe')=='1w' and page.input_value('#ema-confirmation')=='4h' and page.is_checked('#ema-mss')
   assert page.locator('#ema-nav-cisd').get_attribute('class')=='active'
   assert not page.locator('#ema-base-help').is_visible()
   assert 'Stretch → CISD' in page.inner_text('#ema-results')
   for width,height in [(1440,1050),(390,844)]:
    page.set_viewport_size(dict(width=width,height=height));page.screenshot(path=str(out/f'stretch-cisd-{width}.png'),full_page=True)
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
   assert not errors,errors
   browser.close()
  (out/'ema-context-report.json').write_text(json.dumps(dict(ok=True,monitors=3,checks=['no opening scan','separate watchlists/timeframes','persistent monitor selection','source switches','per-monitor EMA gap save/switch/reload/preview','first touch evidence','preview only','daily sector context','responsive layout'],errors=errors),indent=2))
 finally:server.shutdown()
if __name__=='__main__':
 ap=argparse.ArgumentParser();ap.add_argument('--out',default='visual-results');run(Path(ap.parse_args().out))
