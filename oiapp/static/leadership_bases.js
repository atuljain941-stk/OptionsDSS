/* Independent scanner UI. Opening/polling reads stored state only. */
(() => {
  const $=id=>document.getElementById(id), esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const fmt=(v,d=2)=>Number.isFinite(Number(v))&&v!==null?Number(v).toFixed(d):'—';
  let model=null,busy=false,sequence=0,timer=null,preview=false;const drafts=new Map();
  const labels={base_bars:'Base length · candles',impulse_bars:'Prior impulse window · candles',impulse_pct:'Prior impulse minimum %',max_depth_pct:'Maximum base depth %',contraction:'Last / first 5-bar range · max',volume_dryup:'Late / early base volume · max',rs_min:'20/60-bar relative return · min %',rs_extreme_pct:'Distance to RS extreme · max %',near_pct:'Distance to base edge · max %',demand_ratio:'Directional / opposite volume · min',breakout_volume:'Breakout / prior-20 volume · min',min_price:'Minimum share price',min_dollar_volume:'Minimum daily dollar volume',buffer_atr:'Trigger / invalidation buffer ATR',retest_atr:'Retest tolerance ATR',retest_bars:'Retest window · candles',max_age:'Setup expiry · candles',min_revenue:'Revenue growth threshold %',min_earnings:'Earnings growth threshold %',growth_age_days:'Stored growth age · max days',min_dte:'Minimum calendar DTE',max_dte:'Maximum calendar DTE',min_oi:'Minimum OI per leg',max_delta:'Maximum short absolute delta',min_delta:'Minimum short absolute delta',max_quote_spread:'Leg bid/ask spread / midpoint · max',max_width:'Maximum strike width',min_credit_risk:'Minimum credit / max-loss ratio',strike_buffer_atr:'Short strike beyond invalidation · ATR',risk_budget:'Reference risk budget · $ · 0 manual',quote_age_sec:'Maximum quote age · seconds',earnings_age_days:'Earnings calendar age · max days'};
  const optionNumbers=new Set(['min_dte','max_dte','min_oi','max_delta','min_delta','max_quote_spread','max_width','min_credit_risk','strike_buffer_atr','risk_budget','quote_age_sec','earnings_age_days']);
  function error(message=''){$('lb-error').hidden=!message;$('lb-error').textContent=message;}
  async function api(path,method='GET',body){
    const controller=new AbortController(), timeout=setTimeout(()=>controller.abort(),75000);
    try{const response=await fetch('/leadership-bases/api/'+path,{method,signal:controller.signal,headers:{'Content-Type':'application/json'},...(body===undefined?{}:{body:JSON.stringify(body)})});
      let value;try{value=await response.json();}catch{throw Error(`HTTP ${response.status}: server did not return JSON; inspect the app log.`);}
      if(!response.ok||value.error&&!Array.isArray(value.errors))throw Error(value.error||`HTTP ${response.status}`);return value;
    }catch(e){throw Error(e.name==='AbortError'?'Request timed out. Use a smaller universe and inspect the provider status.':e.message);}finally{clearTimeout(timeout);}
  }
  function sourceId(){return model?.source?.id||null;}
  function build(){
    const c={...model.config};for(const key of ['timeframe','direction','profile','session','option_entry'])c[key]=$('lb-'+key.replaceAll('_','-')).value;
    for(const key of Object.keys(labels)){const n=Number($('lb-num-'+key).value);if(!Number.isFinite(n))throw Error('Invalid '+labels[key]);c[key]=n;}
    for(const key of ['telegram','require_sector','require_growth','option_check','option_refresh','market_gate'])c[key]=$('lb-'+key.replaceAll('_','-')).checked;
    c.alert_stages=[...document.querySelectorAll('.lb-alert:checked')].map(x=>x.value);
    const watch=$('lb-universe').value==='watchlist';c.symbols=watch?[]:$('lb-symbols').value.split(',').map(x=>x.trim()).filter(Boolean);
    if(watch&&!$('lb-watch').value)throw Error('Select a watchlist');
    return {source_id:sourceId(),config:c,label:$('lb-label').value.trim(),watchlist_id:watch?$('lb-watch').value:'',enabled:$('lb-enabled').checked,
      refresh_before_run:$('lb-refresh').checked,interval_sec:Number($('lb-interval').value)*60,run_session:$('lb-run-session').value};
  }
  function fill(value){
    model=value;const c=value.config,s=value.source;
    $('lb-monitor').innerHTML='<option value="new">New monitor</option>'+value.monitors.map(m=>`<option value="${m.id}">${esc(m.label)}</option>`).join('');$('lb-monitor').value=s?.id||'new';
    $('lb-watch').innerHTML='<option value="">Select watchlist</option>'+value.watchlists.map(w=>`<option value="${w.id}">${esc(w.name)}</option>`).join('');
    $('lb-watch').value=s?.watchlist_id||'';$('lb-label').value=s?.label||'Leadership & Bases · '+c.timeframe;
    $('lb-universe').value=s?(s.watchlist_id?'watchlist':'symbols'):'watchlist';$('lb-symbols').value=c.symbols.join(', ');
    for(const key of ['timeframe','direction','profile','session','option_entry'])$('lb-'+key.replaceAll('_','-')).value=c[key];
    $('lb-interval').value=(s?.interval_sec||60)/60;$('lb-enabled').checked=!!s?.enabled;$('lb-refresh').checked=![false,0,'0'].includes(s?.refresh_before_run??true);$('lb-run-session').value=s?.run_session||'always';
    for(const group of ['rule','option'])$('lb-'+group+'-numbers').innerHTML=Object.entries(labels).filter(([k])=>optionNumbers.has(k)===(group==='option')).map(([k,label])=>`<label>${esc(label)}<input id="lb-num-${k}" type="number" step="any" value="${c[k]}" required></label>`).join('');
    for(const key of ['telegram','require_sector','require_growth','option_check','option_refresh','market_gate'])$('lb-'+key.replaceAll('_','-')).checked=c[key];
    $('lb-alert-stages').innerHTML=['Ready','Triggered','Retest','Invalidated','Expired'].map(k=>`<label><input type="checkbox" class="lb-alert" value="${k}" ${c.alert_stages.includes(k)?'checked':''}> ${k}</label>`).join('');
    toggle();render();
  }
  function toggle(){
    const watch=$('lb-universe').value==='watchlist';$('lb-watch-wrap').hidden=!watch;$('lb-symbol-wrap').hidden=watch;
    const checking=$('lb-option-check').checked;$('lb-option-refresh').disabled=!checking;
    $('lb-options').style.opacity=$('lb-profile').value==='credit_vertical'?'1':'.7';
  }
  function svg(row){
    const bars=row.chart||[];if(!bars.length)return '<p class="muted">No chart available</p>';
    const base=row.base||{},levels=[['Trigger',base.trigger,'#83b7ff'],['Invalidation',base.invalidation,'#fa909a']].filter(x=>Number.isFinite(x[1]));
    const min=Math.min(...bars.map(b=>b.low),...levels.map(l=>l[1])),max=Math.max(...bars.map(b=>b.high),...levels.map(l=>l[1])),span=Math.max(.01,max-min);
    const y=v=>25+(max-v)/span*190,x=i=>30+i*520/Math.max(1,bars.length-1),w=Math.max(2,370/bars.length);
    return `<div class="checks" style="font-size:12px;margin:8px 0">${levels.map(([name,value,color])=>`<span style="color:${color}">${name} ${fmt(value)}</span>`).join('')}</div><svg viewBox="0 0 620 245" role="img" aria-label="${esc(row.symbol)} completed candles and frozen levels"><rect width="620" height="245" fill="#0b1320"/>${bars.map((b,i)=>{const color=b.close>=b.open?'#70dcb3':'#f0808e';return `<line x1="${x(i)}" y1="${y(b.high)}" x2="${x(i)}" y2="${y(b.low)}" stroke="${color}"/><rect x="${x(i)-w/2}" y="${Math.min(y(b.open),y(b.close))}" width="${w}" height="${Math.max(1,Math.abs(y(b.open)-y(b.close)))}" fill="${color}"/>`;}).join('')}${levels.map(([name,value,color])=>`<line x1="20" x2="560" y1="${y(value)}" y2="${y(value)}" stroke="${color}" stroke-dasharray="5 4"/>`).join('')}<text x="20" y="238" fill="#a5b4cc" font-size="10">${esc(bars[0].time.slice(0,10))} → ${esc(bars.at(-1).time.slice(0,10))} · completed candles</text></svg>`;
  }
  function renderRows(){
    if(!model)return;const filter=$('lb-filter').value,all=model.rows||[],open=new Set([...document.querySelectorAll('[data-chart][open]')].map(x=>x.dataset.chart));
    const rows=all.filter(r=>filter==='all'||filter==='errors'&&r.data_error||filter==='candidates'&&!r.data_error&&['Developing','Ready','Triggered','Retest'].includes(r.state)||r.state===filter).sort((a,b)=>(b.score||0)-(a.score||0));
    $('lb-rows').innerHTML=rows.slice(0,80).map(r=>{
      const m=r.metrics||{},rs=m.rs||{},base=r.base,v=r.vertical||{},q=v.candidate,draft=drafts.get(r.symbol),story=draft||r.story||{};
      return `<article class="card candidate" data-symbol="${esc(r.symbol)}"><div class="title"><b>${esc(r.symbol)} <span class="${r.side==='bull'?'bull':'bear'}">${esc(r.side||'').toUpperCase()}</span></b><span class="badge">${esc(r.data_error?'Data unavailable':r.state)}${preview?' · preview':''}</span></div><p>${esc(r.commentary||r.data_error||'No setup')}</p>${r.data_error?`<p class="error">${esc(r.data_error)}</p>`:''}<div class="stats"><div><small>Heuristic score</small><b>${fmt(r.score,0)}/100</b></div><div><small>Close</small><b>${fmt(r.close)}</b></div><div><small>RS/SPY · 20 / 60 bars</small><b>${fmt(rs.rs20)} / ${fmt(rs.rs60)}%</b></div><div><small>Range / volume contraction</small><b>${fmt(m.contraction)} / ${fmt(m.volume_dryup)}</b></div><div><small>Frozen trigger</small><b>${fmt(base?.trigger)}</b></div><div><small>Underlying invalidation</small><b>${fmt(base?.invalidation)}</b></div></div>
      <p class="muted">SPY daily: ${esc(r.market_regime?.state||'Unavailable')} · ${esc(r.market_regime?.bar_close?.slice(0,10)||'unknown')}<br>Sector ${esc(r.sector?.etf||r.sector?.name||'Unknown')}: ${esc(r.sector_regime?.state||'Unavailable')} · ${r.alignment?'Aligned daily context':'Mixed/opposing/incomplete context'}</p>
      ${r.profile==='credit_vertical'?`<div class="note"><b>${esc(v.strategy||'Credit vertical idea')}</b><br>${esc(r.data_error?'Data unavailable':v.status||'Underlying-only idea')} · ${esc(v.dte||'30–45 DTE')}${!r.data_error&&q?`<p>${esc(q.expiration)} · Sell ${fmt(q.short_strike)} / buy ${fmt(q.long_strike)}<br>Bid/ask credit ${fmt(q.credit)} · Profit/loss $${fmt(q.max_profit)}/$${fmt(q.max_loss)} per spread<br>Credit/risk ${fmt(q.credit_risk)} · Quotes ${esc(q.quote_time)}${q.reference_contracts?`<br>Reference budget capacity: ${q.reference_contracts} spreads`:''}</p>`:`<p>${esc((v.reasons||[]).join('; ')||v.note||'Optional option checks disabled')}</p>`}${r.option_error?`<p class="error">${esc(r.option_error)}</p>`:''}</div>`:''}
      <details data-chart="${esc(r.symbol)}" ${open.has(r.symbol)?'open':''}><summary>Chart, checks &amp; research note</summary><div class="lb-chart"></div><p class="muted">Price as of ${esc(r.bar_close||'unknown')} · Last observation ${esc(r.checked_at||'unknown')}${r.member===false?' · Removed from current universe':''}</p><div class="checks">${Object.entries(r.checks||{}).map(([k,pass])=>`<span class="badge">${(r.disabled_checks||[]).includes(k)?'off':pass?'✓':'·'} ${esc(k.replaceAll('_',' '))}</span>`).join('')}</div><p class="muted">Growth: ${esc(r.growth?.status||'Unavailable')} · Revenue ${fmt(r.growth?.revenue)}% / earnings ${fmt(r.growth?.earnings)}% · ${esc(r.growth?.asof||'no timestamp')}</p><label>Sourced product/business thesis<textarea class="lb-note" maxlength="1500">${esc(story.note||'')}</textarea></label><label>Source URL<input class="lb-note-url" value="${esc(story.source_url||'')}" placeholder="https://..."></label><button type="button" class="secondary lb-note-save">Save research note</button></details></article>`;
    }).join('')||'<section class="card muted">No observations match this filter. Save and explicitly enable a monitor, or preview the current settings.</section>';
    for(const el of document.querySelectorAll('[data-chart]')){
      const row=rows.find(r=>r.symbol===el.dataset.chart),draw=()=>{if(el.open&&!el.querySelector('svg'))el.querySelector('.lb-chart').innerHTML=svg(row);};el.addEventListener('toggle',draw);draw();
    }
    for(const card of document.querySelectorAll('.candidate')){
      const draft=()=>drafts.set(card.dataset.symbol,{note:card.querySelector('.lb-note').value,source_url:card.querySelector('.lb-note-url').value});
      card.querySelector('.lb-note').oninput=draft;card.querySelector('.lb-note-url').oninput=draft;
      card.querySelector('.lb-note-save').onclick=()=>action(async()=>{draft();await api('note','POST',{symbol:card.dataset.symbol,...drafts.get(card.dataset.symbol)});drafts.delete(card.dataset.symbol);$('lb-status').textContent='Research note saved.';});
    }
    const runtime=model.runtime||{};$('lb-coverage').textContent=`${preview?'Preview · ':''}${all.length} stored/read rows · ${rows.length} in filter${rows.length>80?' · showing top 80':''} · Last pass ${runtime.scanned??0}/${runtime.total??all.length}; ${runtime.cached??0} unchanged; ${runtime.remaining??0} remaining · ${runtime.checked_at||'not run'}`;
  }
  function render(){
    $('lb-master').textContent='Signal Notifier global: '+(model.notifier_enabled?'ON':'OFF');
    renderRows();const events=model.events||[];
    $('lb-events').innerHTML='<table><thead><tr><th>Symbol / state</th><th>Price candle</th><th>Observed / delivery</th></tr></thead><tbody>'+events.map(e=>`<tr><td>${esc(e.symbol)} · ${esc(e.stage)}</td><td>${esc(e.bar_close)}</td><td>${esc(e.created)} · ${esc(e.delivery||'screen only')}${e.error?'<br>'+esc(e.error):''}</td></tr>`).join('')+'</tbody></table>';
    const errors=model.runtime?.errors||[];if(errors.length)error(errors.map(e=>`${e.symbol}: ${e.error}`).join('\n'));
  }
  async function load(id='new',form=true){const token=++sequence;const value=await api('state?source_id='+encodeURIComponent(id));if(token!==sequence)return;preview=false;if(form)fill(value);else{model={...value,config:model.config};render();}}
  async function action(fn){
    if(busy)return;busy=true;error();for(const id of ['lb-save','lb-preview','lb-export'])$(id).disabled=true;
    try{await fn();}catch(e){error(e.message);}finally{busy=false;for(const id of ['lb-save','lb-preview','lb-export'])$(id).disabled=false;}
  }
  function screenTimer(){clearInterval(timer);const seconds=Number($('lb-screen').value);localStorage.setItem('leadership_bases_screen',String(seconds));if(seconds)timer=setInterval(()=>{if(!busy&&!document.hidden)load(sourceId()||'new',false).catch(e=>error(e.message));},seconds*1000);}
  $('lb-form').onsubmit=e=>{e.preventDefault();action(async()=>{const value=await api('settings','POST',build());preview=false;fill(value);history.replaceState(null,'','?source_id='+value.source.id);$('lb-status').textContent='Monitor saved. It runs only when its switch and Signal Notifier global are enabled.';});};
  $('lb-preview').onclick=()=>action(async()=>{const r=await api('preview','POST',build());preview=true;model={...model,rows:r.rows,runtime:r};render();$('lb-status').textContent='Preview complete. No state transition or Telegram event was saved.';});
  $('lb-export').onclick=()=>action(async()=>{if(!sourceId())throw Error('Save a monitor first');const value=await api('observations?source_id='+sourceId()+'&limit=5000');const url=URL.createObjectURL(new Blob([JSON.stringify(value,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='leadership-observations-'+sourceId()+'.json';a.click();URL.revokeObjectURL(url);});
  $('lb-monitor').onchange=()=>action(()=>load($('lb-monitor').value));$('lb-new').onclick=()=>action(()=>load());
  for(const id of ['lb-universe','lb-profile','lb-option-check'])$(id).addEventListener('change',toggle);
  $('lb-filter').onchange=renderRows;$('lb-screen').onchange=screenTimer;
  const saved=localStorage.getItem('leadership_bases_screen');if(['0','30','60'].includes(saved))$('lb-screen').value=saved;
  action(async()=>{await load(new URLSearchParams(location.search).get('source_id')||'new');screenTimer();});
})();
