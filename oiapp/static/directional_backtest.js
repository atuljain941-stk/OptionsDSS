/* Manual candle-close price replay, mounted inside the main Backtest page. */
window.DirectionalBacktest=(()=>{
 'use strict';
 let root=null,pollTimer=null,job=null,result=null,page=0,loading=false;
 const $=id=>document.getElementById('dbt-'+id);
 const esc=v=>String(v??'—').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
 const num=v=>v==null?'—':Number(v).toLocaleString(undefined,{maximumFractionDigits:3});
 const yes=v=>v==null?'Unknown':v?'Yes':'No';
 function day(offset=0){const parts=new Intl.DateTimeFormat('en-US',{timeZone:'America/New_York',year:'numeric',month:'2-digit',day:'2-digit'}).formatToParts(new Date(Date.now()+offset*86400000));return ['year','month','day'].map(k=>parts.find(p=>p.type===k).value).join('-');}
 async function api(url,options={}){const r=await fetch(url,{...options,headers:{'Content-Type':'application/json',...options.headers}});const d=await r.json();if(!r.ok)throw Error(d.error||'HTTP '+r.status);return d;}
 function status(message){$('status').textContent=message;}
 function busy(on){$('run').disabled=on;$('cancel').disabled=!on;}
 function remember(){try{if(job)sessionStorage.setItem('directional-backtest-job',job);else sessionStorage.removeItem('directional-backtest-job');}catch(_){}}
 function mount(target){
  if(!target||target.dataset.directionalBuilt)return;
  root=target;root.dataset.directionalBuilt='1';
  root.innerHTML=`<style>
  .dbt{padding:18px;border:1px solid var(--border,#334155);border-radius:12px;background:var(--surface,#111827);color:var(--text,#e5e7eb)}
  .dbt [hidden]{display:none!important}.dbt h2{margin:0 0 5px}.dbt p{font-size:12px;color:var(--muted,#a1aab9);line-height:1.5}
  .dbt-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:12px}.dbt label{font-size:12px;display:block}.dbt input:not([type=checkbox]),.dbt select,.dbt textarea{box-sizing:border-box;width:100%;margin-top:5px;padding:8px;background:var(--bg,#0b1220);color:inherit;border:1px solid var(--border,#334155);border-radius:6px}
  .dbt-actions{display:flex;gap:8px;flex-wrap:wrap;margin-top:14px;align-items:center}.dbt button{cursor:pointer}.dbt button:disabled{opacity:.5;cursor:default}.dbt details{margin:14px 0}.dbt summary{cursor:pointer;font-weight:650}.dbt-kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(145px,1fr));gap:10px;margin:16px 0}.dbt-kpis>div{padding:12px;border:1px solid var(--border,#334155);border-radius:8px}.dbt-kpis b{display:block;font-size:20px;margin-top:6px}.dbt-scroll{overflow-x:auto;width:100%;margin-top:12px}.dbt table{border-collapse:collapse;min-width:100%;font-size:12px}.dbt th,.dbt td{text-align:left;padding:8px;border-bottom:1px solid var(--border,#334155);white-space:nowrap}.dbt pre{white-space:pre-wrap;word-break:break-word;font-size:12px}.dbt-warning{color:#fbbf24}.dbt small{color:var(--muted,#a1aab9)}
  @media(max-width:500px){.dbt{padding:12px}.dbt-grid{grid-template-columns:minmax(0,1fr)}.dbt-actions button{padding:8px}}
  </style><section class="dbt"><h2>Candle-close directional test</h2>
  <p>Replay a saved scanner or price-based query at each completed entry candle. Compare the ending price with whether price stayed favorable throughout the hold. Underlying-price outcomes; no option P&amp;L.</p>
  <form id="dbt-form"><div class="dbt-grid">
   <label>Universe<select id="dbt-universe"><option value="watchlist">Watchlist</option><option value="symbols">Comma-separated symbols</option></select></label>
   <label id="dbt-watchlist-label">Watchlist<select id="dbt-watchlist"><option value="">Loading…</option></select></label>
   <label id="dbt-symbols-label" hidden>Symbols<input id="dbt-symbols" placeholder="SPY,QQQ,IWM" maxlength="4000" disabled></label>
   <label>Entry dates: from<input id="dbt-start" type="date" required value="${day(-90)}"></label>
   <label>Through (inclusive)<input id="dbt-end" type="date" required value="${day()}"></label>
   <label>Entry / evaluation timeframe<select id="dbt-timeframe">${['2m','5m','15m','1h','2h','4h','1d','1w','1m','3m'].map(tf=>`<option ${tf==='1h'?'selected':''}>${tf}</option>`).join('')}</select></label>
   <label>Intraday session<select id="dbt-session"><option value="regular">Regular hours</option><option value="extended">Extended hours</option></select></label>
   <label>Strategy direction<select id="dbt-direction"><option value="bullish">Bullish — above entry</option><option value="bearish">Bearish — below entry</option></select></label>
   <label>Holding days<input id="dbt-holding" type="number" min="1" max="365" value="5" required></label>
   <label>Holding unit<select id="dbt-days"><option value="calendar">Calendar days</option><option value="trading">Trading sessions</option></select></label>
   <label>Stayed-favorable check<select id="dbt-path"><option value="close">Every subsequent candle close</option><option value="wick">Every subsequent candle high/low</option></select></label>
   <label>Saved or built-in scanner<select id="dbt-scanner"><option value="">Custom query below</option></select></label>
  </div><label style="margin-top:14px">Scanner query<textarea id="dbt-query" rows="3" required spellcheck="false">CrossAbove(ema13, ema50)</textarea></label>
  <p>Unqualified prices/indicators use the selected entry timeframe. Explicit query timeframes override that. Price-only history is supported; current OI, earnings or fundamentals are rejected. Direction is your selection and never inferred.</p>
  <details><summary>Data and evaluation settings</summary><div class="dbt-grid" style="margin-top:12px">
   <label><input id="dbt-touches" type="checkbox" checked> Entry-price touches are allowed for path checks</label>
   <label><input id="dbt-overlap" type="checkbox" checked> Measure overlapping signals independently</label>
   <label><input id="dbt-fetch" type="checkbox" checked> Fetch and cache missing warm-up / replay candles</label>
   <label>Max symbols<input id="dbt-limit" type="number" min="1" max="500" value="250" required></label>
   <label>Max evaluations<input id="dbt-evaluations" type="number" min="1" max="500000" value="200000" required></label>
   <label>Time limit (seconds)<input id="dbt-timeout" type="number" min="10" max="900" value="600" required></label>
  </div><p>The session applies to the full intraday warm-up, indicators, entries and outcome path. Regular: 09:30–16:00 ET. Extended: 04:00–20:00 ET (17:00 on half days); 1h/2h/4h derive from separately cached 30-minute bars anchored at 04:00. Daily/higher candles keep official regular-session values. Missing history is fetched only when needed, subject to provider retention; no missing bars are invented. Turn fetching off for a read-only local replay.</p></details>
  <div class="dbt-actions"><button class="btn btn-primary" id="dbt-run" type="submit">Run candle-close test</button><button class="btn" id="dbt-cancel" type="button" disabled>Cancel</button><button class="btn" id="dbt-csv" type="button" disabled>Export CSV</button><button class="btn" id="dbt-json" type="button" disabled>Export JSON</button></div></form>
  <p id="dbt-status" role="status" aria-live="polite">Ready. No test starts until you click Run.</p><div id="dbt-results" hidden><div id="dbt-kpis" class="dbt-kpis"></div><p id="dbt-quality"></p><div id="dbt-table" class="dbt-scroll"></div><div class="dbt-actions"><button id="dbt-prev" class="btn" type="button">Previous</button><span id="dbt-page"></span><button id="dbt-next" class="btn" type="button">Next</button></div><details><summary>Data coverage and engine notes</summary><pre id="dbt-coverage"></pre></details></div></section>`;
  $('universe').onchange=()=>{const symbols=$('universe').value==='symbols';$('symbols-label').hidden=!symbols;$('watchlist-label').hidden=symbols;$('symbols').disabled=!symbols;$('watchlist').disabled=symbols;};
  $('form').onsubmit=e=>{e.preventDefault();start();};$('cancel').onclick=cancel;
  $('csv').onclick=()=>download('csv');$('json').onclick=()=>download('json');
  $('prev').onclick=()=>{page=Math.max(0,page-1);renderRows();};$('next').onclick=()=>{page++;renderRows();};
  $('scanner').onchange=()=>{const option=$('scanner').selectedOptions[0];if(option?.dataset.query)$('query').value=option.dataset.query;};
  try{$('session').value=localStorage.getItem('directional-backtest-session')||'regular';}catch(_){}
  $('session').onchange=()=>{try{localStorage.setItem('directional-backtest-session',$('session').value);}catch(_){}};
  try{job=sessionStorage.getItem('directional-backtest-job');}catch(_){}
  loadSelectors();if(job){busy(true);poll();}
 }
 async function loadSelectors(){
  if(!root||loading||root.dataset.selectorsLoaded)return;
  loading=true;
  try{
   const [watch,scans]=await Promise.all([api('/backtest/api/watchlists'),api('/backtest/api/scanners')]);
   $('watchlist').replaceChildren();
   for(const row of watch.watchlists||[]){const o=new Option(row.name||String(row.id),row.id);o.selected=String(row.id)===String(watch.preferred_watchlist_id);$('watchlist').add(o);}
   for(const row of [...(scans.saved_scanners||[]),...(scans.builtin_scanners||[])]){if([...$('scanner').options].some(o=>o.value===row.name))continue;const o=new Option(row.name,row.name);o.dataset.query=row.query_text||'';$('scanner').add(o);}
   root.dataset.selectorsLoaded='1';
  }catch(e){status('Unable to load scanner/watchlist choices: '+e.message+'. Custom query and symbols remain available.');}
  finally{loading=false;}
 }
 function payload(){return {scanner_name:$('scanner').value,query_text:$('query').value,watchlist_id:$('universe').value==='watchlist'?$('watchlist').value:null,symbol:$('universe').value==='symbols'?$('symbols').value:'',start_date:$('start').value,end_date:$('end').value,entry_timeframe:$('timeframe').value,session:$('session').value,direction:$('direction').value,holding_days:Number($('holding').value),day_mode:$('days').value,path_mode:$('path').value,touches_allowed:$('touches').checked,allow_overlap:$('overlap').checked,fetch_missing:$('fetch').checked,max_symbols:Number($('limit').value),max_evaluations:Number($('evaluations').value),timeout_sec:Number($('timeout').value)};}
 async function start(){
  if(job){busy(true);poll();return;}
  if($('universe').value==='symbols'&&!$('symbols').value.trim()){status('Enter one or more comma-separated symbols.');return;}
  busy(true);$('results').hidden=true;status('Starting manual replay…');$('csv').disabled=true;$('json').disabled=true;
  try{const d=await api('/backtest/api/directional/run',{method:'POST',body:JSON.stringify(payload())});job=d.job_id;remember();poll();}
  catch(e){status(e.message);busy(false);}
 }
 async function poll(){
  clearTimeout(pollTimer);if(!job)return;
  try{
   const d=await api('/backtest/api/directional/jobs/'+encodeURIComponent(job));
   status(`${d.status} · ${d.symbols_done||0}/${d.symbols_total||0} symbols · ${d.evaluated||0} evaluations · ${d.signals||0} signals${d.symbol?' · '+d.symbol:''}`);
   if(d.status==='completed'){result=d.result;job=null;remember();busy(false);render();return;}
   if(['failed','cancelled'].includes(d.status)){job=null;remember();busy(false);status(d.error||d.status);return;}
   pollTimer=setTimeout(poll,1500);
  }catch(e){status('Status unavailable: '+e.message+'. Click Run to retry this job’s status.');busy(false);if(e.message.includes('not found')||e.message.includes('expired')){job=null;remember();}}
 }
 async function cancel(){if(!job)return;try{await api('/backtest/api/directional/jobs/'+encodeURIComponent(job)+'/cancel',{method:'POST'});status('Cancellation requested…');poll();}catch(e){status(e.message);}}
 function render(){
  if(!result)return;
  page=0;$('results').hidden=false;$('csv').disabled=false;$('json').disabled=false;
  const s=result.summary||{};
  const metric=(label,value)=>`<div><small>${esc(label)}</small><b>${esc(value)}</b></div>`;
  $('kpis').innerHTML=metric('Signals',s.signals)+metric('Ending-price wins',`${s.ending_wins}/${s.ending_known} · ${num(s.ending_win_pct)}%`)+metric('Stayed-favorable wins',`${s.stayed_wins}/${s.stayed_known} · ${num(s.stayed_win_pct)}%`)+metric('Incomplete paths / horizons',s.incomplete)+metric('Average directional return',num(s.average_directional_return_pct)+'%');
  $('quality').className=result.complete_universe?'':'dbt-warning';$('quality').textContent=(result.complete_universe?'Observed coverage available. ':'Partial coverage — rates apply only to known outcomes. ')+`Session: ${result.config.session||'regular'}. Skipped contexts: ${result.skipped_contexts||0}. `+Object.entries(result.skipped_by_reason||{}).map(([reason,count])=>`${reason}: ${count}`).join('; ')+` Flat endings: ${s.flat||0}. Ending wins require strictly above/below entry. Path: ${result.config.path_mode}; touches ${result.config.touches_allowed?'allowed':'count as breach'}.`;
  $('coverage').textContent=JSON.stringify({config:result.config,skipped_by_reason:result.skipped_by_reason,skipped_samples:result.skipped_samples,coverage:result.coverage,errors:result.errors,notes:result.notes},null,2);
  status(`Completed · ${result.evaluated} evaluations · ${s.signals} signals · ${result.elapsed_seconds}s. Missing outcomes remain unknown.`);renderRows();
 }
 function renderRows(){
  const rows=result?.trades||[];const pages=Math.max(1,Math.ceil(rows.length/100));page=Math.min(page,pages-1);
  $('prev').disabled=page===0;$('next').disabled=page>=pages-1;$('page').textContent=`Page ${page+1} / ${pages} · ${rows.length} signals`;
  const headers=['Symbol','Candle start (ET)','Entry close (ET)','Entry price','EMA13','EMA50','Expected exit (ET)','Exit price','Ending','Stayed favorable','First breach candle (ET)','Return %','MFE %','MAE %','Status'];
  $('table').innerHTML='<table><thead><tr>'+headers.map(h=>'<th>'+esc(h)+'</th>').join('')+'</tr></thead><tbody>'+rows.slice(page*100,page*100+100).map(r=>'<tr>'+[r.symbol,r.entry_candle_start,r.entry_time,num(r.entry_price),num(r.ema13),num(r.ema50),r.expected_exit_time,num(r.exit_price),r.ending_state,yes(r.stayed_favorable),r.first_breach_end?(result.config.path_mode==='close'?r.first_breach_end:r.first_breach_start+' → '+r.first_breach_end):'—',num(r.directional_return_pct),num(r.mfe_pct),num(r.mae_pct),r.status].map(v=>'<td>'+esc(v)+'</td>').join('')+'</tr>').join('')+'</tbody></table>';
 }
 function download(kind){
  if(!result)return;
  let data,mime;
  if(kind==='json'){data=JSON.stringify(result,null,2);mime='application/json';}
  else{const cols=Object.keys(result.trades?.[0]||{symbol:0,entry_time:0,entry_price:0,ending_success:0,stayed_favorable:0,status:0});const cell=v=>{let t=v==null?'':String(v);if(typeof v==='string'&&/^[=+\-@\t\r]/.test(t))t="'"+t;return '"'+t.replace(/"/g,'""')+'"';};data=[cols,...result.trades.map(r=>cols.map(k=>r[k]))].map(row=>row.map(cell).join(',')).join('\r\n');mime='text/csv';}
  const url=URL.createObjectURL(new Blob([data],{type:mime}));const a=document.createElement('a');a.href=url;a.download='directional-backtest.'+kind;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
 }
 window.addEventListener('pagehide',()=>clearTimeout(pollTimer));
 window.addEventListener('pageshow',()=>{if(job)poll();});
 return {mount,loadSelectors};
})();
