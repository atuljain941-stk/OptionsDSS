"""Real main Backtest mount/navigation + new form. All APIs are synthetic."""
import argparse,json,re,threading,time
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright

ROOT=Path(__file__).resolve().parents[2]
app=(ROOT/'oiapp/static/app.js').read_text()
mode=app[app.index('function _btSetTab(tab) {'):app.index('async function _loadBacktest()',app.index('function _btSetTab(tab) {'))]
start=app.rindex('async function _loadBacktest() {');end=app.index('\nfunction _btApiDefaultTargetsText',start)
mount=app[start:end]
helpers=(set(re.findall(r'\b(_(?:bt|rpl)\w+)\(',mount))|{'_btApplyScannerSelection'}) - {'_btSetTab'}
bootstrap='\n'.join(f'window.{name}=()=>"";' for name in helpers)+"\nwindow._btTodayName=()=>\"Synthetic run\";window._btDefaultStart=()=>\"2026-01-01\";window._btEsc=x=>String(x??'');\n"+mode+mount+'\n_loadBacktest();'
POSTS=[];STATE={'checks':0,'cancelled':False,'pending':False}
RESULT=dict(ok=True,complete_universe=False,evaluated=120,skipped_contexts=2,elapsed_seconds=.5,
 config=dict(entry_timeframe='2h',session='extended',direction='bearish',path_mode='wick',touches_allowed=False,holding_days=5,day_mode='trading'),
 summary=dict(signals=3,ending_known=2,ending_wins=2,ending_win_pct=100,stayed_known=2,stayed_wins=1,stayed_win_pct=50,incomplete=1,flat=0,average_directional_return_pct=1.25),
 trades=[dict(symbol=s,entry_time='2026-01-05T11:30:00-05:00',entry_price=100,expected_exit_time='2026-01-12T11:30:00-05:00',exit_price=99 if i<2 else None,ending_state='win' if i<2 else 'incomplete',ending_success=True if i<2 else None,stayed_favorable=(i==0) if i<2 else None,stayed_close=True if i<2 else None,stayed_wick=(i==0) if i<2 else None,first_breach_start='2026-01-06T09:30:00-05:00' if i==1 else None,first_breach_end='2026-01-06T11:30:00-05:00' if i==1 else None,directional_return_pct=1 if i<2 else None,mfe_pct=2 if i<2 else None,mae_pct=-.5 if i<2 else None,status='complete' if i<2 else 'incomplete_horizon') for i,s in enumerate(['SPY','QQQ','IWM'])],
 coverage=[dict(symbol='IWM',available_entry_bars=20,expected_entry_bars=21,missing_entry_bars=1)],errors=[],notes=['Synthetic fixtures only. Entry candle high/low excluded.'])
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def send(self,body,status=200,kind='application/json'):
  text=body if isinstance(body,str) else json.dumps(body)
  self.send_response(status);self.send_header('Content-Type',kind+'; charset=utf-8');self.end_headers();self.wfile.write(text.encode())
 def do_GET(self):
  path=urlparse(self.path).path
  if path=='/':self.send('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><style>:root{--surface:#101827;--bg:#09111d;--text:#e5e7eb;--muted:#a1aab9;--border:#334155}body{background:var(--bg);color:var(--text);font:14px Arial;padding:12px;margin:0}.btn{background:#1e40af;border:1px solid #475569;color:white;border-radius:6px;padding:8px}#backtest-root{max-width:1500px;margin:auto}</style><div id="backtest-root"></div><script src="/static/directional_backtest.js"></script><script src="/fixture-main.js"></script>',kind='text/html')
  elif path=='/fixture-main.js':self.send(bootstrap,kind='application/javascript')
  elif path=='/watchlist-fixture':self.send('<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1"><style>:root{--bg:#09111d;--text:#e5e7eb;--muted:#a1aab9;--border:#334155}body{background:var(--bg);color:var(--text);font:14px Arial;padding:12px}select,button{background:#16253b;color:white;border:1px solid #475569;border-radius:5px;padding:6px}#wl-table-wrap{max-width:100%;overflow:auto}</style><div id="wl-table-wrap"></div><script src="/static/watchlist_ui.js"></script><script>window.api=async(u,o={})=>(await fetch(u,{...o,headers:{"Content-Type":"application/json"}})).json();window.addNotif=()=>{};_wlLoadFutureOiSchedule=()=>{};_wlData=[{id:7,name:"UltraLiquid",symbol_count:24,fetch_options_oi:false}];_wlRenderTable();</script>',kind='text/html')
  elif path=='/static/watchlist_ui.js':self.send((ROOT/'oiapp/static/watchlist_ui.js').read_text(),kind='application/javascript')
  elif path=='/scanner-builder/api/bulk-backfill-intraday/status':self.send(dict(running=False,processed=24,total=24,succeeded=24,failed=0,session='extended',results=[dict(coverage_limited=True)],sample_errors=[]))
  elif path=='/static/directional_backtest.js':self.send((ROOT/'oiapp/static/directional_backtest.js').read_text(),kind='application/javascript')
  elif path=='/backtest/api/watchlists':self.send(dict(watchlists=[dict(id=1,name='Options Watchlist')],preferred_watchlist_id=1))
  elif path=='/backtest/api/scanners':self.send(dict(saved_scanners=[dict(name='Hourly EMA Cross',query_text='CrossBelow(ema13, ema50)')],builtin_scanners=[]))
  elif path.startswith('/backtest/api/directional/jobs/'):
   STATE['checks']+=1
   status='cancelled' if STATE['cancelled'] else 'running' if STATE['pending'] or STATE['checks']<2 else 'completed'
   self.send(dict(id='fixture',status=status,symbols_total=3,symbols_done=3 if status=='completed' else 1,evaluated=120,signals=3,result=RESULT if status=='completed' else None,error='Backtest cancelled' if status=='cancelled' else None))
  else:self.send(dict(error='Unknown fixture '+path),404)
 def do_POST(self):
  path=urlparse(self.path).path;data=json.loads(self.rfile.read(int(self.headers.get('Content-Length',0))) or '{}')
  POSTS.append((path,data))
  if path=='/backtest/api/directional/run':
   if 'OI(' in data.get('query_text',''):self.send(dict(error='Historical price-only queries required; current OI has no point-in-time history'),400);return
   STATE.update(checks=0,cancelled=False,pending='close > 100' in data.get('query_text',''))
   self.send(dict(ok=True,job_id='fixture'),202)
  elif path.endswith('/cancel'):STATE['cancelled']=True;self.send(dict(status='cancelling'))
  elif path=='/scanner-builder/api/bulk-backfill-intraday':self.send(dict(ok=True,started=True,symbol_count=24,days=data['days'],session=data['session']))
  else:self.send(dict(error='Unknown POST'),404)


def run(out):
 out.mkdir(parents=True,exist_ok=True)
 server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start()
 try:
  with sync_playwright() as p:
   browser=p.chromium.launch();page=browser.new_page(viewport=dict(width=1440,height=1050),accept_downloads=True);errors=[]
   page.on('pageerror',lambda e:errors.append(str(e)))
   page.goto(f'http://127.0.0.1:{server.server_port}/');page.wait_for_selector('#dbt-form')
   page.wait_for_function("document.querySelector('#dbt-scanner').options.length===2")
   assert not POSTS,'No replay may start from opening the page'
   assert page.locator('[data-bt-tab="directional"]').count()==1
   assert page.locator('#dbt-form').is_visible()
   assert page.locator('#dbt-watchlist-label').is_visible()
   assert not page.locator('#dbt-symbols-label').is_visible()
   page.screenshot(path=str(out/'directional-backtest-form-1440.png'),full_page=True)
   page.select_option('#dbt-universe','symbols');page.fill('#dbt-symbols','SPY,QQQ,IWM')
   assert not page.locator('#dbt-watchlist-label').is_visible()
   assert page.locator('#dbt-symbols-label').is_visible()
   page.fill('#dbt-start','2026-01-01');page.fill('#dbt-end','2026-04-01');page.select_option('#dbt-timeframe','2h')
   page.select_option('#dbt-direction','bearish');page.select_option('#dbt-days','trading');page.select_option('#dbt-path','wick');page.select_option('#dbt-session','extended')
   page.select_option('#dbt-scanner','Hourly EMA Cross')
   assert page.input_value('#dbt-query')=='CrossBelow(ema13, ema50)'
   page.locator('#dbt-form details summary').click();page.uncheck('#dbt-touches')
   page.click('#dbt-run');page.wait_for_function("document.querySelector('#dbt-status').textContent.startsWith('Completed')")
   payload=POSTS[0][1]
   assert payload['entry_timeframe']=='2h' and payload['direction']=='bearish' and payload['day_mode']=='trading'
   assert payload['symbol']=='SPY,QQQ,IWM' and payload['watchlist_id'] is None
   assert payload['holding_days']==5 and not payload['touches_allowed'] and payload['fetch_missing'] and payload['session']=='extended'
   assert '2/2' in page.inner_text('#dbt-kpis') and '1/2' in page.inner_text('#dbt-kpis')
   assert 'Partial coverage' in page.inner_text('#dbt-quality')
   assert page.locator('#dbt-table tbody tr').count()==3
   with page.expect_download() as downloaded:page.click('#dbt-csv')
   csv=Path(downloaded.value.path()).read_text();assert 'ending_success' in csv and 'stayed_favorable' in csv
   with page.expect_download() as downloaded:page.click('#dbt-json')
   assert json.loads(Path(downloaded.value.path()).read_text())['summary']['signals']==3
   page.locator('#dbt-form details summary').click()
   for width,height in [(1440,1050),(390,844)]:
    page.set_viewport_size(dict(width=width,height=height));page.screenshot(path=str(out/f'directional-backtest-results-{width}.png'),full_page=True)
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth+2')
   page.set_viewport_size(dict(width=1440,height=1050))
   page.click('[data-bt-tab="replay"]');assert not page.locator('#dbt-form').is_visible()
   page.click('[data-bt-tab="directional"]');assert page.locator('#dbt-form').is_visible()
   assert len(POSTS)==1
   page.fill('#dbt-query','OI()>0');page.click('#dbt-run')
   page.wait_for_function("document.querySelector('#dbt-status').textContent.includes('point-in-time')")
   assert page.locator('#dbt-run').is_enabled()
   page.fill('#dbt-query','close > 100');page.click('#dbt-run');page.wait_for_selector('#dbt-cancel:enabled');page.click('#dbt-cancel')
   page.wait_for_function("document.querySelector('#dbt-status').textContent==='Backtest cancelled'")
   assert any(path.endswith('/cancel') for path,_ in POSTS)
   # Watchlist's actual renderer/fetch handler shares an explicit persistent
   # session selector; opening the page never starts a historical fetch.
   count=len(POSTS);page.goto(f'http://127.0.0.1:{server.server_port}/watchlist-fixture')
   page.wait_for_selector('#wl-intraday-session-7')
   assert len(POSTS)==count
   assert page.input_value('#wl-intraday-session-7')=='regular'
   page.select_option('#wl-intraday-session-7','extended');page.reload();page.wait_for_selector('#wl-intraday-session-7')
   assert page.input_value('#wl-intraday-session-7')=='extended'
   page.once('dialog',lambda dialog:dialog.accept('60'))
   with page.expect_response(lambda r:r.request.method=='POST' and '/bulk-backfill-intraday' in r.url):page.click('#wl-backfill-intraday-7')
   assert POSTS[-1][1]==dict(watchlist_id=7,days=60,session='extended')
   page.wait_for_function("document.querySelector('#wl-status-7').textContent.includes('limited history')")
   page.screenshot(path=str(out/'watchlist-extended-session-1440.png'),full_page=True)
   assert not errors,errors
   browser.close()
  (out/'directional-backtest-report.json').write_text(json.dumps(dict(ok=True,checks=['production main Backtest mounting/navigation','no automatic replay','all requested inputs and explicit direction','separate terminal/path metrics and incomplete coverage','CSV/JSON exports','desktop/mobile layout','validation recovery','manual cancellation'],requests=len(POSTS)),indent=2))
 finally:server.shutdown();server.server_close()

if __name__=='__main__':
 parser=argparse.ArgumentParser();parser.add_argument('--out',type=Path,default=Path('visual-results'));args=parser.parse_args();run(args.out)
