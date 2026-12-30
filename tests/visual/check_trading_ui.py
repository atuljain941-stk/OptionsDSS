"""Real Chromium + Plotly screenshots of production renderers with synthetic APIs.
Run: python -m playwright install --with-deps chromium
     python tests/visual/check_trading_ui.py --out visual-results
Never contacts a market provider, Telegram, credentials or a production database.
"""
import argparse,json,math,re,sys,threading,time,urllib.request
from datetime import datetime,timedelta
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlparse,parse_qs
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from zoneinfo import ZoneInfo
from jinja2 import Environment,FileSystemLoader
from playwright.sync_api import sync_playwright
ROOT=Path(__file__).resolve().parents[2]
DAY=datetime.now(ZoneInfo('America/New_York')).date().isoformat()
SYMS=['SPY','QQQ','IWM'];PRICES=[730,675,267]
SECTORS=['XLK','XLF','XLV','XLY','XLP','XLE','XLI','XLB','XLRE','XLU','XLC']
sys.path.insert(0,str(ROOT/'tests'))
from gex_route_fixture import create_route_app
GEX_APP=create_route_app()
DATA=dict(date=DAY,member_count=223,watchlists=[dict(id=1,name='Options Watchlist')],watchlist=1,default_watchlist=1,markets=[dict(symbol=s,close=PRICES[i] if i<3 else 25,d1=1.15,d5=3.13,as_of=DAY) for i,s in enumerate(SYMS+['^VIX','^TNX','DX-Y.NYB','CL=F'])],sectors=[dict(symbol=s,name=s+' sector',quadrant=i%4+1,quad_label=['BULLISH','RECOVERING','EXTENDED','BEARISH'][i%4],d5=2,rsi_diff=10,as_of=DAY,leaders=[dict(symbol=x,relative5=2) for x in ['AAA','BBB','CCC']]) for i,s in enumerate(SECTORS)],plan=None,errors={},past_earnings=[],upcoming_earnings=[],focus=[],previous_earnings=[],previous_session=DAY)
MONITOR=dict(now=datetime.now().timestamp(),symbols=SYMS,enabled=False,selected=False,telegram=False,mode='classic',alerts=[],rows=[dict(symbol=s,state='Watch',price=p,reason='Near OR low · wait for reaction',anchor=p-.16,support=p-.16,resistance=p+.5,daily=1,weekly=-1,hour=1,quarter=-1,rsidiff90={tf:dict(value=-2.72,price_atr=-.65,bar=DAY+'T10:00:00-05:00') for tf in ['2m','5m','15m','1h','2h','4h']}) for s,p in zip(SYMS,PRICES)])
def gamma(symbol):
 p=PRICES[SYMS.index(symbol)]
 volumes=[dict(strike=p+i,call=1000+300*i*i,put=700+200*(i-2)**2) for i in range(-10,11)]
 gamma_rows=[dict(strike=p+i,call=(12-abs(i))*1e6,put=(11-abs(i+1))*1e6) for i in range(-10,11)]
 return dict(symbol=symbol,expiry=DAY,dte=0,chain_source='Synthetic layout fixture',regime='Synthetic fixture',net_gex=300e6 if symbol=='SPY' else -150e6,gross_gex=1e9,model_quality='OK',chain_asof=datetime.now(ZoneInfo('America/New_York')).isoformat(),volume_asof=datetime.now(ZoneInfo('America/New_York')).isoformat(),location='Selected strike window',trade_read='Synthetic data for layout verification',gex_quality='OK',spot=p,pin=p,max_pain=p-.5,gamma_flip=p+.25,oi_walls=dict(calls=[dict(strike=p+i,oi=21000-i*1000) for i in (1,2)],puts=[dict(strike=p-i,oi=23000-i*1000) for i in (1,2)]),volume_quality='COMPLETE',volume_observed_contracts=42,volume_expected_contracts=42,volume_by_strike=volumes,gamma_by_strike=gamma_rows,gamma_totals=dict(call=sum(r['call'] for r in gamma_rows),put=sum(r['put'] for r in gamma_rows)),live_volume=dict(quality='COMPLETE',call_volume=sum(r['call'] for r in volumes),put_volume=sum(r['put'] for r in volumes)),top_gex_levels=[dict(side=k,rank=i+1,strike=p+(i if k=='call' else -i),exposure=(5-i)*1e6,strength_pct=50-i*10) for k in ['call','put'] for i in range(2)])
def flow(symbol):
 p=PRICES[SYMS.index(symbol)]
 return dict(symbol=symbol,expiry=DAY,status='collecting',seen=100,classified=97,rows=[dict(time=DAY+f'T{9+(30+2*i)//60:02d}:{(30+2*i)%60:02d}:00-05:00',price=p+math.sin(i/5),ema13=p+.3*math.sin(i/7),ema50=p,call=-i*1e6,put=-i*.7e6) for i in range(60)],assessment=dict(status='No qualified reversal',levels=[]),momentum=[],opportunity={})
ARCHIVE_ENABLED=True
def archive_data():
 return dict(enabled=ARCHIVE_ENABLED,day=DAY,rows=[dict(symbol=s,slot=DAY+'T10:00:00-05:00',captured_at=DAY+'T10:00:08-05:00',expiry=DAY,atm=p,contracts=42,status='OBSERVED',underlying=dict(price=p,change_pct_since_previous=.15,session_vwap=p-.2,vwap_method='provider_30m_vwap_volume_weighted',coverage='COMPLETE')) for s,p in zip(SYMS,PRICES)])
class Handler(BaseHTTPRequestHandler):
 def log_message(self,*args):pass
 def do_GET(self):
  url=urlparse(self.path);path=url.path;query=parse_qs(url.query);kind='application/json';status=200
  if path=='/command-center/':
   kind='text/html';body=Environment(loader=FileSystemLoader(ROOT/'templates')).get_template('command_center.html').render(request=SimpleNamespace(args={k:v[0] for k,v in query.items()}))
  elif path=='/command-center/api/snapshot':body=DATA
  elif path=='/command-center/api/quotes':body=dict(rows=[],quotes=[],error='synthetic quotes; saved reference used')
  elif path=='/command-center/api/oi-levels':body=dict(rows=[])
  elif path=='/momentum-radar/etfs':body=MONITOR
  elif path=='/momentum-radar/session':body=dict(rows=[],date=DAY)
  elif (path in ('/gex/market-overview','/gex/market-overview/') and query.get('format')!=['json']) or path in ('/gex/market-overview.js','/gex/delta-flow.js'):
   with GEX_APP.test_client() as client:
    response=client.get(self.path);status=response.status_code;kind=response.mimetype
    body=response.get_data(as_text=True).replace('https://cdn.plot.ly/plotly-2.35.2.min.js','/plotly.js')
  elif path in ('/gex/market-overview','/gex/overlay-levels'):body=dict(results=[dict(gamma(s),expiry=query.get('expiry',[DAY])[0]) for s in SYMS],errors=[],pending=False,snapshot_at=time.time(),updated=DAY)
  elif path=='/gex-analysis/api/delta-flow':
   body=flow(query.get('symbol',['SPY'])[0]);body['status']=query.get('flow_mode',['today'])[0]+' collecting'
   if query.get('flow_mode')==['next']:body['expiry']=(datetime.fromisoformat(DAY)+timedelta(days=1)).date().isoformat()
  elif path=='/gex/shared-indicators':body=dict(rows=MONITOR['rows'],pending=False)
  elif path=='/gex/pin-references':body=dict(results=[])
  elif path=='/gex/strike-snapshots':body=archive_data()
  elif path=='/static/strike_snapshots.js':kind='application/javascript';body=(ROOT/'oiapp/static/strike_snapshots.js').read_text()
  elif path=='/plotly.js':kind='application/javascript';body=PLOTLY.read_text()
  else:status=404;body=dict(error='No fixture for '+path)
  if not isinstance(body,str):body=json.dumps(body)
  self.send_response(status);self.send_header('Content-Type',kind+'; charset=utf-8');self.end_headers();self.wfile.write(body.encode())
 def do_POST(self):
  global ARCHIVE_ENABLED
  body=self.rfile.read(int(self.headers.get('Content-Length',0)))
  if urlparse(self.path).path=='/gex/strike-snapshots':ARCHIVE_ENABLED=json.loads(body)['enabled']
  self.do_GET()

def fault_checks(browser,url,out,results):
 """Use unmodified production scripts, real Plotly and deliberately broken APIs."""
 page=browser.new_page(viewport=dict(width=1366,height=900));errors=[]
 page.on('pageerror',lambda e:errors.append(str(e)))
 # Both the initial overview and optional gamma API never return. Neither may
 # hold up healthy flow symbols, even when SPY also fails.
 blocked=[]
 page.route('**/gex/market-overview?*',lambda route:blocked.append(route))
 page.route('**/gex/overlay-levels?*',lambda route:blocked.append(route))
 def fail_spy(route):
  if parse_qs(urlparse(route.request.url).query).get('symbol')==['SPY']:
   route.fulfill(status=503,json={'error':'fixture SPY unavailable'})
  else:route.continue_()
 page.route('**/gex-analysis/api/delta-flow?*',fail_spy)
 page.goto(url+'/gex/market-overview')
 page.wait_for_function("gexRefresh.state().running.includes('overview')")
 page.locator('#flow-tab').click()
 page.wait_for_function("document.querySelector('#df-all-plot-QQQ')?.data?.[0]?.y?.length===60 && document.querySelector('#df-all-plot-IWM')?.data?.[0]?.y?.length===60")
 page.wait_for_function("document.querySelector('#df-all-title-SPY').textContent.includes('Unavailable')")
 assert page.locator('#flow-panel').is_visible()
 page.screenshot(path=str(out/'gex-stalled-overview-partial-flow.png'),full_page=True)
 page.select_option('#df-interval','5')
 page.locator('#next-flow-tab').click()
 page.wait_for_function("document.querySelector('#df-all-title-QQQ').textContent.includes('next collecting')")
 assert page.locator('#df-interval').input_value()=='2'
 page.screenshot(path=str(out/'gex-forward-stalled-overlay.png'),full_page=True)
 page.locator('#flow-tab').click()
 assert page.locator('#df-interval').input_value()=='5'
 page.wait_for_function("document.querySelector('#df-all-title-QQQ').textContent.includes('today collecting')")
 page.locator('#gex-tab').click();assert page.locator('#gex-panel').is_visible()
 # A hard browser timeout must cover headers AND reading a never-ending body.
 bounded=page.evaluate("""async()=>{
 const saved=window.fetch;window.fetch=async(url,init)=>new Response(new ReadableStream({start(c){init.signal.addEventListener('abort',()=>c.error(new DOMException('aborted','AbortError')));}}));
 const start=performance.now();let message='';try{await gexFetch('/stalled-body',{timeoutMs:120});}catch(e){message=e.message;}finally{window.fetch=saved;}
 return {elapsed:performance.now()-start,message};
 }""")
 assert 'timed out' in bounded['message'] and bounded['elapsed']<2000,bounded
 # Flooding manual requests may keep one latest pending read, never a queue
 # proportional to clicks. Changing tabs cancels the old view's read.
 page.evaluate("""()=>{gexRefresh.register('blocked','Blocked',signal=>new Promise(resolve=>signal.addEventListener('abort',resolve,{once:true})));gexRefresh.setActive('blocked');for(let i=0;i<200;i++)gexRefresh.request('blocked');}""")
 page.wait_for_function("gexRefresh.state().running.includes('blocked')")
 state=page.evaluate('gexRefresh.state()');assert state['pending']<=3,state
 page.locator('#global-stop').click()
 page.wait_for_function('gexRefresh.state().running.length===0 && gexRefresh.state().pending===0')
 assert not errors,errors
 results.append(dict(name='stalled APIs, partial ETF charts, independent tabs, bounded clicks, stop, body timeout',timeout=bounded,state=state))
 page.close()
 # Explicit all-symbol collector actions produce one POST per mode.
 page=browser.new_page();posts=[]
 page.on('pageerror',lambda e:errors.append(str(e)))
 page.on('request',lambda request:posts.append(request.url) if request.method=='POST' and '/api/delta-flow?' in request.url else None)
 page.goto(url+'/gex/market-overview');page.select_option('#global-lag','0')
 page.locator('#flow-tab').click()
 # The scheduler's idle/off state can already be true before it dispatches
 # this manual mutation. Wait for its actual response before counting POSTs.
 with page.expect_response(lambda response: response.request.method=='POST' and '/api/delta-flow?' in response.url):
  page.locator('#df-start').click()
 page.wait_for_function("document.querySelector('#global-refresh-status').textContent.includes('0DTE: Off') && gexRefresh.state().running.length===0")
 assert len(posts)==1,posts
 page.locator('#global-collect-start').click()
 page.wait_for_function("document.querySelector('#global-collect-status').textContent.includes('Forward start requested') && document.querySelector('#global-collect-status').textContent.includes('0DTE start requested')")
 assert len(posts)==3,posts
 assert not errors,errors
 results.append(dict(name='collector mutation sent once per mode',posts=len(posts)))
 page.close()
 # Reproduce a bundle with fresh SPY but expired QQQ/IWM timestamps. A fresh
 # response timestamp must not make those rows appear fresh or suppress retry.
 page=browser.new_page(viewport=dict(width=1440,height=1050));requests=[]
 page.on('pageerror',lambda e:errors.append(str(e)))
 def mixed_ages(route):
  requests.append(route.request.url)
  expiry=parse_qs(urlparse(route.request.url).query)['expiry'][0]
  now=time.time()
  rows=[dict(gamma(s),expiry=expiry,overview_cached_at=now-(600 if len(requests)==1 and s!='SPY' else 0)) for s in SYMS]
  route.fulfill(json=dict(results=rows,snapshot_at=now,pending=False,errors=[]))
 page.route('**/gex/overlay-levels?*',mixed_ages)
 page.goto(url+'/gex/market-overview');page.locator('#flow-tab').click()
 page.wait_for_function("document.querySelector('#df-all-plot-SPY')?._fullLayout?.annotations?.length===4 && document.querySelector('#df-all-plot-QQQ')?._fullLayout?.annotations?.length===0 && document.querySelector('#df-all-plot-IWM')?._fullLayout?.annotations?.length===0")
 page.locator('#df-manual').click()
 page.wait_for_function("['SPY','QQQ','IWM'].every(s=>document.querySelector('#df-all-plot-'+s)?._fullLayout?.annotations?.length===4)")
 assert len(requests)>=2,requests
 names=page.evaluate("['SPY','QQQ','IWM'].flatMap(s=>document.querySelector('#df-all-plot-'+s).data.map(t=>t.name))")
 assert 'Combined delta' not in names and 'Flow EMA13' not in names,names
 page.screenshot(path=str(out/'gex-qqq-iwm-recovered.png'),full_page=True)
 page.select_option('#df-symbol','SPY')
 page.wait_for_function("document.querySelector('#df-chart')?._fullLayout?.annotations?.length===4")
 page.locator('#df-manual').click()
 page.wait_for_function("!gexRefresh.state().running.includes('today')")
 names=page.evaluate("document.querySelector('#df-chart').data.map(t=>t.name)")
 assert 'Combined delta' not in names and 'Flow EMA13' not in names,names
 assert not errors,errors
 results.append(dict(name='expired QQQ/IWM recover despite fresh bundle timestamp; removed traces stay absent after refresh',requests=len(requests),traces=names))
 page.close()

def pin_checks(browser,url,out,results):
 page=browser.new_page(viewport=dict(width=1440,height=1000));errors=[]
 page.on('pageerror',lambda e:errors.append(str(e)))
 def references(route):
  expiry=parse_qs(urlparse(route.request.url).query)['expiry'][0]
  rows=[]
  for s,p in zip(SYMS,PRICES):
   opening=dict(slot=DAY+'T09:30:00-05:00',captured_at=DAY+'T09:30:10-05:00',oi=dict(max_pain=p-.8,pin=p+.8),strikes=[p-10,p+10])
   current=dict(slot=DAY+'T10:30:00-05:00',captured_at=DAY+'T10:30:10-05:00',activity=dict(max_pain=p-.4,pin=p+.4),flow=dict(focus=p,bias='positive',coverage=.92),strikes=[p-10,p+10])
   rows.append(dict(symbol=s,expiry=expiry,day=DAY,opening=opening,latest=current,stale=False))
  route.fulfill(json=dict(results=rows))
 page.route('**/gex/pin-references?*',references)
 page.goto(url+'/gex/market-overview');page.locator('#flow-tab').click()
 page.wait_for_function("['SPY','QQQ','IWM'].every(s=>document.querySelector('#df-all-plot-'+s)?._fullLayout?.annotations?.length===8)")
 for width,height in [(1440,1000),(390,844)]:
  page.set_viewport_size(dict(width=width,height=height));page.wait_for_timeout(500)
  page.screenshot(path=str(out/f'gex-opening-activity-pins-{width}.png'),full_page=True)
  assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
 page.set_viewport_size(dict(width=1440,height=1000))
 note=page.locator('#df-all-pins-SPY').inner_text()
 assert 'Opening OI MP' in note and 'Volume proxies' in note and 'Classified flow focus' in note,note
 shapes=page.evaluate("document.querySelector('#df-all-plot-SPY').layout.shapes")
 assert all(x['xref']=='x' and x['x0']>='09:32:00' for x in shapes[-4:]),shapes
 page.uncheck('#df-show-activity-pins')
 page.wait_for_function("document.querySelector('#df-all-plot-SPY')._fullLayout.annotations.length===6")
 page.uncheck('#df-show-opening-pins')
 page.wait_for_function("document.querySelector('#df-all-plot-SPY')._fullLayout.annotations.length===4")
 page.check('#df-show-opening-pins');page.check('#df-show-activity-pins')
 page.select_option('#df-symbol','SPY')
 page.wait_for_function("document.querySelector('#df-chart')?._fullLayout?.annotations?.length===8")
 assert 'Volume proxies' in page.locator('#df-pin-status').inner_text()
 assert not errors,errors
 results.append(dict(name='opening OI and 30m activity levels; separate flow; no backdated chart lines; independent toggles; all/single; desktop/mobile',note=note))
 page.close()

def run(out):
 global PLOTLY
 out.mkdir(parents=True,exist_ok=True);PLOTLY=out/'plotly.min.js'
 if not PLOTLY.exists():urllib.request.urlretrieve('https://cdn.plot.ly/plotly-2.35.2.min.js',PLOTLY)
 server=ThreadingHTTPServer(('127.0.0.1',0),Handler);threading.Thread(target=server.serve_forever,daemon=True).start();url=f'http://127.0.0.1:{server.server_port}'
 results=[]
 try:
  with sync_playwright() as p:
   browser=p.chromium.launch();results.append(dict(chromium=browser.version))
   page=browser.new_page(viewport=dict(width=1920,height=1080));errors=[];page.on('pageerror',lambda e:errors.append(str(e)))
   for embedded in (False,True):
    page.goto(url+'/command-center/'+('?embedded=1' if embedded else ''));page.wait_for_function("document.querySelectorAll('.etfCard').length===3 && document.querySelectorAll('.sectorCard').length===11")
    for width,height in [(1920,1080),(1366,768),(1280,720),(900,900),(390,844)]:
     page.set_viewport_size(dict(width=width,height=height));page.wait_for_timeout(150)
     name=f'center-{width}x{height}-'+('embedded' if embedded else 'standalone');page.screenshot(path=str(out/(name+'.png')),full_page=True)
     metrics=page.evaluate("""()=>({width:innerWidth,docWidth:document.documentElement.scrollWidth,contentTop:document.querySelector('.layout').getBoundingClientRect().top,sectorHeight:document.querySelector('.sectorPanel').getBoundingClientRect().height,footerBottom:document.querySelector('.researchDock').getBoundingClientRect().bottom,viewport:innerHeight})""")
     results.append(dict(name=name,**metrics));assert metrics['docWidth']<=width,(name,metrics)
     if width>1150:
      assert metrics['contentTop']<300,(name,metrics)
      assert metrics['sectorHeight']>height*.45,(name,metrics)
      assert metrics['footerBottom']<=height+1,(name,metrics)
     assert page.locator('.researchDock a').count()==9
     if width>1150:
      bottom=page.locator('.sectorPanel').bounding_box()['y']+page.locator('.sectorPanel').bounding_box()['height']
      for quadrant in page.locator('.quadrant h3').all():assert quadrant.bounding_box()['y']<bottom
     assert 'Â·' not in page.locator('main').inner_text()
    page.locator('[data-popup="etfDetail"]').click();assert page.locator('#etfDetail').evaluate('(d)=>d.open');page.locator('#etfDetail button').first.click()
   page.set_viewport_size(dict(width=1920,height=1080));response=page.goto(url+'/gex/market-overview');assert response.status==200
   page.wait_for_function("document.querySelectorAll('#grid .card').length===3");page.screenshot(path=str(out/'gex-overview-flask.png'),full_page=True)
   results.append(dict(name='production Flask HTML route',status=response.status,cards=page.locator('#grid .card').count()))
   assert page.locator('#grid .strike-volume svg').count()==3
   assert page.locator('#grid .gamma').count()==3
   page.wait_for_function("document.querySelectorAll('#grid .overview-rsi').length===3 && [...document.querySelectorAll('#grid .overview-rsi')].every(el=>el.textContent.includes('-2.72'))")
   assert page.locator('#grid .overview-rsi b').count()==30
   assert page.locator('#grid .overview-atr').count()==3
   assert page.locator('#grid .overview-commentary[open]').count()==0
   assert page.locator('#grid .overview-gex-summary').count()==3
   assert 'Positive gamma' in page.locator('#grid .overview-gex-summary').first.inner_text()
   assert '+30%' in page.locator('#grid .overview-gex-summary').first.inner_text()
   assert page.locator('#grid .volume-summary').count()==3
   assert all('Cumulative session volume' in text and 'ET' in text for text in page.locator('#grid .volume-summary').all_text_contents())
   assert page.locator('#grid .clock:visible').count()==0
   assert page.locator('#grid .overview-key-levels').count()==3
   reads=[]
   page.on('request',lambda request:reads.append(request.url) if '/gex/shared-indicators' in request.url else None)
   page.evaluate("gexRefresh.setOverride('overview','15')")
   page.wait_for_function("!gexRefresh.state().running.includes('overview')")
   # The configured cross-tab lag can delay the first refresh. Observe two
   # real requests instead of assuming the override starts synchronously.
   page.wait_for_event('request',predicate=lambda request:'/gex/shared-indicators' in request.url and len(reads)>=2,timeout=35000)
   assert len(reads)>=2,reads
   page.select_option('#interval','0')
   page.locator('#grid .overview-commentary summary').first.click()
   assert page.locator('#grid .overview-commentary[open]').count()==1
   page.locator('#grid .overview-commentary summary').first.click()
   page.locator('#grid .volume-details summary').first.click()
   assert page.locator('#grid .volume-details[open] tbody tr').count()==21
   volumes=page.locator('#grid .strike-volume').evaluate_all('(els)=>els.map(el=>el.innerHTML)')
   page.locator('[data-mode="split"]').click()
   assert volumes==page.locator('#grid .strike-volume').evaluate_all('(els)=>els.map(el=>el.innerHTML)')
   assert page.locator('#grid .volume-details[open]').count()==1
   page.locator('#grid .volume-details summary').first.click()
   page.locator('[data-mode="net"]').click()
   def flipped(route):
    rows=[gamma(symbol) for symbol in SYMS];rows[0]['net_gex']=-400e6
    route.fulfill(json=dict(results=rows,pending=False,snapshot_at=time.time(),updated=DAY))
   page.route('**/gex/market-overview?format=json',flipped)
   page.evaluate("gexRefresh.request('overview')")
   page.wait_for_function("document.querySelector('#grid .gex-regime-change')?.textContent.includes('Positive gamma → Negative gamma')")
   assert 'Negative gamma' in page.locator('#grid .overview-gex-summary').first.inner_text()
   assert '-40%' in page.locator('#grid .overview-gex-summary').first.inner_text()
   assert page.locator('#grid .overview-commentary[open]').count()==0
   page.screenshot(path=str(out/'gex-regime-change.png'),full_page=True)
   for width,height in [(1440,1000),(390,844)]:
    page.set_viewport_size(dict(width=width,height=height));page.wait_for_timeout(500)
    assert page.locator('#grid .volume-call').count()==63
    assert page.locator('#grid .volume-put').count()==63
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
    page.screenshot(path=str(out/f'overview-strike-volume-{width}.png'),full_page=True)
   results.append(dict(name='compact ETF overview; shared six TCC RSI values and four ATR distances; top-two OI walls; collapsed commentary; gamma/volume; desktop/mobile'))
   page.set_viewport_size(dict(width=1920,height=1080))
   page.locator('#strike-archive').evaluate('(el)=>el.open=true')
   page.wait_for_function("document.querySelector('#strike-archive-status').textContent.includes('Recorder ON')")
   assert page.locator('#strike-archive-enabled').is_checked()
   assert page.locator('#strike-archive-history tr').count()==4
   page.uncheck('#strike-archive-enabled')
   page.wait_for_function("document.querySelector('#strike-archive-status').textContent.includes('Recorder OFF')")
   page.reload()
   page.wait_for_function("document.querySelector('#strike-archive-status').textContent.includes('Recorder OFF')")
   assert not page.locator('#strike-archive-enabled').is_checked()
   page.locator('#strike-archive').evaluate('(el)=>el.open=true')
   page.check('#strike-archive-enabled')
   page.wait_for_function("document.querySelector('#strike-archive-status').textContent.includes('Recorder ON')")
   for width,height in [(1366,768),(390,844)]:
    page.set_viewport_size(dict(width=width,height=height))
    page.screenshot(path=str(out/f'strike-snapshots-{width}.png'),full_page=True)
    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'),width
   results.append(dict(name='strike snapshots default on; toggle saved/reloaded; prices and VWAP; desktop/mobile'))
   page.locator('#strike-archive').evaluate('(el)=>el.open=false')
   page.set_viewport_size(dict(width=1920,height=1080))
   page.locator('#flow-tab').click()
   page.wait_for_function("document.querySelector('#df-all-plot-SPY')?._fullLayout?.annotations?.length===4")
   for width,height in [(1920,1080),(1366,768),(390,844)]:
    page.set_viewport_size(dict(width=width,height=height));page.wait_for_timeout(500)
    name=f'gex-all-{width}x{height}';page.screenshot(path=str(out/(name+'.png')),full_page=True)
    metrics=page.evaluate("""()=>({width:innerWidth,docWidth:document.documentElement.scrollWidth,plots:['SPY','QQQ','IWM'].map(s=>({symbol:s,annotations:document.querySelector('#df-all-plot-'+s)._fullLayout.annotations.map(a=>({text:a.text,x:a.x,y:a.y})),note:document.querySelector('#df-all-gex-'+s).textContent,width:document.querySelector('#df-all-plot-'+s).getBoundingClientRect().width}))})""")
    results.append(dict(name=name,**metrics));assert metrics['docWidth']<=width,(name,metrics)
    for plot in metrics['plots']:
     assert len(plot['annotations'])==4,plot
     assert all('% of ' in a['text'] and 'Â·' not in a['text'] for a in plot['annotations']),plot
     assert plot['width']>=280,plot
   page.set_viewport_size(dict(width=1366,height=768));page.select_option('#df-symbol','SPY');page.wait_for_function("document.querySelector('#df-chart')?._fullLayout?.annotations?.length===4");page.screenshot(path=str(out/'gex-single.png'),full_page=True)
   page.uncheck('#df-show-gex');page.wait_for_function("document.querySelector('#df-chart')._fullLayout.annotations.length===0")
   assert not errors,errors
   fault_checks(browser,url,out,results)
   pin_checks(browser,url,out,results)
   browser.close()
 finally:
  (out/'report.json').write_text(json.dumps(results,indent=2));server.shutdown()
 print(json.dumps(results,indent=2))
if __name__=='__main__':
 parser=argparse.ArgumentParser();parser.add_argument('--out',type=Path,default=Path('visual-results'));args=parser.parse_args();run(args.out)
