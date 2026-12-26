(()=>{'use strict';
 const $=id=>document.getElementById('ema-'+id),status=document.getElementById('status');let source=null,config={},timer=null,busy=false,previewing=false,newProfile=false;
 const esc=v=>String(v??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const number=v=>v==null?'—':Number(v).toLocaleString(undefined,{maximumFractionDigits:2});
 const time=v=>v?new Date(v).toLocaleString('en-US',{timeZone:'America/New_York',month:'short',day:'numeric',hour:'numeric',minute:'2-digit'})+' ET':'—';
 const base='/mrt-scanner/ema-context/api';
 async function api(path,body){const r=await fetch(base+path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});const d=await r.json();if(!r.ok)throw Error(d.error||'HTTP '+r.status);return d;}
 function stateURL(){return '/state'+(source?'?source_id='+encodeURIComponent(source.id):newProfile?'?source_id=new':'');}
 function universe(){const watch=$('universe').value==='watchlist';$('watch-label').hidden=!watch;$('symbol-label').hidden=watch;$('watchlist').disabled=!watch;$('symbols').disabled=watch;}
 function session(){const daily=['1d','1w'].includes($('timeframe').value);$('session-label').hidden=daily;}
 function form(){return {source_id:source?.id,label:$('name').value.trim(),watchlist_id:$('universe').value==='watchlist'?$('watchlist').value:'',enabled:$('enabled').checked,
  config:{...config,min_ema_gap_pct:Number($('gap').value),first_touch_only:$('first-touch').checked,timeframe:$('timeframe').value,side:$('side').value,session:$('session').value,symbols:$('symbols').value.split(',').map(s=>s.trim()).filter(Boolean),telegram:$('telegram').checked,
   contexts:[...document.querySelectorAll('[data-context]:checked')].map(x=>x.dataset.context),lookback:Number($('lookback').value),max_stretch:Number($('stretch').value),range_atr:Number($('range').value),reversal_move:Number($('reversal').value)}};}
 function setup(d){source=d.source;newProfile=!source;config=d.config||{};history.replaceState(null,'','?source_id='+(source?encodeURIComponent(source.id):'new'));$('name').value=source?.label||'EMA Context · '+(config.timeframe||'1d');$('first-touch').checked=config.first_touch_only!==false;
  $('symbols').value=(config.symbols||[]).join(',');$('watchlist').replaceChildren(...(d.watchlists||[]).map(w=>new Option(w.name,w.id)));
  $('universe').value=source?.watchlist_id?'watchlist':'symbols';if(source?.watchlist_id)$('watchlist').value=source.watchlist_id;
  for(const [id,key] of [['timeframe','timeframe'],['side','side'],['session','session'],['lookback','lookback'],['stretch','max_stretch'],['gap','min_ema_gap_pct'],['range','range_atr'],['reversal','reversal_move']])if(config[key]!=null)$(id).value=config[key];
  $('enabled').checked=!!source?.enabled;$('telegram').checked=!!config.telegram;
  for(const box of document.querySelectorAll('[data-context]'))box.checked=(config.contexts||[]).includes(box.dataset.context);
  universe();session();render(d);
 }
 function render(d){
  if(d.monitors){$('monitors').replaceChildren(new Option('New monitor','new'),...d.monitors.map(m=>new Option(m.label+' · #'+m.id,m.id)));$('monitors').value=source?String(source.id):'new';}
  if('notifier_enabled'in d){$('connections').className=d.notifier_enabled?'muted':'warn';$('connections').textContent=`Signal Notifier: ${d.notifier_enabled?'on':'OFF — enable its master switch for automatic scanning'} · Telegram: ${d.telegram_connected?'connected':'not configured'}`;}
  if(d.rows){const rows=[...d.rows,...(d.errors||[]).map(e=>({symbol:e.symbol,error:e.error,status:'Data unavailable'}))];const headers=['Symbol','Context','Direction','Candle close','Underlying close','EMA13 / EMA50','SPY / sector (daily)','Idea and evidence'];
   $('results').innerHTML=rows.length?'<table><thead><tr>'+headers.map(x=>'<th>'+esc(x)+'</th>').join('')+'</tr></thead><tbody>'+rows.map(r=>{const s=r.setup||{};return '<tr>'+[
    '<b>'+esc(r.symbol)+'</b>','<span class="badge">'+esc(r.context||'unavailable')+'</span>',esc(r.side==='bull'?'Bullish':r.side==='bear'?'Bearish':'—'),esc(time(r.bar_close)),esc(number(r.entry??s.close)),esc(number(s.ema13)+' / '+number(s.ema50))+'<br><small>'+esc('Gap '+number(s.ema_gap_pct)+'% · min '+number(s.min_ema_gap_pct??config.min_ema_gap_pct??0)+'%')+'</small>',esc((r.market_regime?.state||'Unavailable')+' / '+(r.sector?.etf||r.sector?.name||'Unavailable')+' '+(r.sector?.regime?.state||''))+'<br><small>'+esc(r.market_alignment||'')+'</small>',
    '<b class="'+(r.match?'good':'')+'">'+esc(r.error||r.idea||r.status)+'</b><br>'+esc(r.error?'':r.commentary||'')+(r.baseline?'<br><small>Baseline established; watching the next completed candle.</small>':'')+(r.next_level!=null?'<br><small>Next observed level '+esc(number(r.next_level))+'</small>':'')].map((v,i)=>'<td'+(i===7?' class="summary"':'')+'>'+v+'</td>').join('')+'</tr>';}).join('')+'</tbody></table>':'<p class="empty">No readings yet. Preview or enable monitoring.</p>';}
  if(d.events){$('events').innerHTML=d.events.length?'<table><thead><tr><th>Symbol</th><th>Signal close</th><th>Delivery</th><th>Commentary</th></tr></thead><tbody>'+d.events.map(e=>'<tr><td>'+esc(e.symbol)+'</td><td>'+esc(time(e.bar))+'</td><td>'+esc(e.status)+(e.error?'<br>'+esc(e.error):'')+'</td><td class="summary">'+esc(e.signal?.commentary)+'</td></tr>').join('')+'</tbody></table>':'<p class="empty">No new qualifying signals recorded.</p>';}
  const scan=d.runtime||d;$('diagnostics').textContent=JSON.stringify({...scan,source_id:source?.id},null,2);
 }
 async function load(initial=false){if(busy)return;try{const id=new URLSearchParams(location.search).get('source_id');const d=await api(initial&&id?'/state?source_id='+encodeURIComponent(id):stateURL());if(initial)setup(d);else{if(previewing)delete d.rows;render(d);}if(initial)status.textContent=source?'Saved settings loaded. Preview never sends Telegram.':'Ready. Save and enable monitoring to create an alert source.';}catch(e){status.textContent=e.message;}}
 async function action(fn){if(busy)return;busy=true;for(const id of ['save','preview','refresh'])$(id).disabled=true;try{await fn();}catch(e){status.textContent=e.message;}finally{busy=false;for(const id of ['save','preview','refresh'])$(id).disabled=false;}}
 $('form').onsubmit=e=>{e.preventDefault();action(async()=>{const d=await api('/settings',form());previewing=false;setup(d);status.textContent=source.enabled?'Saved. Monitoring enabled; the first reading establishes a baseline.':'Saved. Monitoring is off.';});};
 $('preview').onclick=()=>action(async()=>{status.textContent='Reading completed candles…';const d=await api('/preview',form());previewing=true;render(d);status.textContent=`Preview only · ${d.scanned}/${d.total} symbols · ${d.candidates} qualifying closes · ${d.errors?.length||0} data issues. No Telegram sent.`;});
 $('refresh').onclick=()=>{previewing=false;load();};$('universe').onchange=universe;$('timeframe').onchange=()=>{session();if($('name').value.startsWith('EMA Context ·'))$('name').value='EMA Context · '+$('timeframe').value;};
 async function choose(id){await action(async()=>{previewing=false;const d=await api('/state?source_id='+encodeURIComponent(id));setup(d);status.textContent=id==='new'?'New monitor. Configure and save it independently.':'Saved monitor loaded.';});}
 $('new').onclick=()=>choose('new');$('monitors').onchange=()=>choose($('monitors').value);
 function startRefresh(){clearInterval(timer);timer=setInterval(()=>{if(!document.hidden)load();},30000);}
 document.addEventListener('visibilitychange',()=>{if(document.hidden)clearInterval(timer);else{load();startRefresh();}});
 window.addEventListener('pagehide',()=>clearInterval(timer));window.addEventListener('pageshow',startRefresh);
 load(true);startRefresh();
})();
