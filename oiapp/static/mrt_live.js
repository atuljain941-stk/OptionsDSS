'use strict';
(() => {
  const $ = id => document.getElementById(id);
  const TFS = ['15m','30m','1h','2h','4h','8h','1d','1w'];
  const ALL = ['2m','5m',...TFS];
  const widths = [2,5,15,30,60,120,240,480,1440,10080];
  const fields = ['diff','use_price','use_gap','unit','price_min','gap_min','stretch_mode','interval','expiry_bars','early','retest_alert','stock_session','show_developing'];
  let cfg, latest, calendars = ['NYSE','CME Globex Equity','CMEGlobex_Gold','CME Globex Crypto'], roots = {}, dirty = false, busy = false;
  const esc = value => String(value ?? '').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  const num = value => Number.isFinite(value) ? value.toLocaleString('en-US',{maximumFractionDigits:2}) : '—';
  const time = value => value ? new Date(value).toLocaleString('en-US',{timeZone:'America/New_York',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit',second:'2-digit'}) : '—';
  const terminal = p => ['ENTRY TRIGGER','EXPIRED','INVALIDATED'].includes(p.state);
  const side = p => `<span class="${p.sign>0?'bull':'bear'}">${p.sign>0?'Bullish':'Bearish'}</span>`;
  function message(text, error=false) { $('message').textContent=text; $('message').className=error?'warn':'muted'; }
  function changed() { dirty=true; $('dirty').textContent=' Unsaved changes'; }
  async function api(url, options={}) {
    const res=await fetch('/mrt-live/api/'+url,{...options,cache:'no-store',signal:AbortSignal.timeout(12000)});
    const body=await res.json(); if(!res.ok) throw Error(body.error||`Request failed (${res.status})`); return body;
  }
  function symbols() {
    $('symbols').innerHTML=cfg.symbols.map((s,i)=>`<span class="symbol"><label><input type="checkbox" data-enable="${i}" ${s.enabled?'checked':''}>${esc(s.symbol)}</label>${s.symbol.startsWith('/')?`<select data-calendar="${i}" aria-label="Calendar for ${esc(s.symbol)}">${calendars.map(c=>`<option ${c===s.calendar?'selected':''}>${esc(c)}</option>`).join('')}</select>`:''}<button data-remove="${i}" aria-label="Remove ${esc(s.symbol)}">×</button></span>`).join('');
    $('symbols').querySelectorAll('[data-enable]').forEach(el=>el.onchange=()=>{cfg.symbols[+el.dataset.enable].enabled=el.checked;changed();});
    $('symbols').querySelectorAll('[data-calendar]').forEach(el=>el.onchange=()=>{cfg.symbols[+el.dataset.calendar].calendar=el.value;changed();});
    $('symbols').querySelectorAll('[data-remove]').forEach(el=>el.onclick=()=>{cfg.symbols.splice(+el.dataset.remove,1);symbols();changed();});
  }
  function form() {
    $('monitoring').checked=cfg.enabled; $('telegram').checked=cfg.telegram;
    for(const id of fields) { const el=$(id); if(el.type==='checkbox') el.checked=cfg[id]; else el.value=cfg[id]; }
    symbols();
    $('timeframes').innerHTML=TFS.map(tf=>`<label><input type="checkbox" data-tf="${tf}" ${cfg.timeframes.includes(tf)?'checked':''}>${tf} → <select data-map="${tf}" aria-label="Entry timeframe for ${tf}">${ALL.filter(x=>widths[ALL.indexOf(x)]<widths[ALL.indexOf(tf)]).map(e=>`<option ${cfg.mapping[tf]===e?'selected':''}>${e}</option>`).join('')}</select></label>`).join('');
  }
  function collect() {
    const result=structuredClone(cfg);
    for(const id of fields) { const el=$(id); result[id]=el.type==='checkbox'?el.checked:el.type==='number'?Number(el.value):el.value; }
    result.timeframes=[...document.querySelectorAll('[data-tf]:checked')].map(el=>el.dataset.tf);
    document.querySelectorAll('[data-map]').forEach(el=>result.mapping[el.dataset.map]=el.value);
    return result;
  }
  function render(data) {
    latest=data;
    $('runtime').textContent=data.config.enabled?(data.running?'Monitoring enabled':'Monitoring stopped'):'Monitoring OFF';
    $('runtime').className='badge '+(data.running?'bull':data.config.enabled?'warn':'');
    $('backgroundStatus').textContent=data.paused?'Other background jobs paused':'';
    const active=data.setups.filter(p=>!terminal(p));
    $('counts').textContent=`${data.config.symbols.filter(s=>s.enabled).length} symbols · ${active.length} active setups`;
    const map=new Map(data.health.map(h=>[`${h.symbol}|${h.tf}`,h])); let rows=[];
    for(const s of data.config.symbols.filter(s=>s.enabled)) for(const tf of data.config.timeframes) {
      if(tf==='8h'&&!s.symbol.startsWith('/')) continue;
      const h=map.get(`${s.symbol}|${tf}`)||{};
      const dev=data.config.show_developing?h.developing:null;
      const overdue=h.age>Math.max(90,data.monitored_pairs*15);
      const session=({regular:'Regular hours',extended:'Extended hours',futures:'Futures session'}[h.session]||'')+(h.provider==='yfinance'?' · Yahoo fallback (may be delayed)':h.provider?' · Tastytrade':'');
      const math=`RSI14 ${num(h.rsi14)} − EMA90(RSI14) ${num(h.rsi_ema90)}`;
      const devMath=dev?`RSI14 ${num(dev.rsi14)} − EMA90(RSI14) ${num(dev.rsi_ema90)}`:'';
      rows.push(`<tr><td>${esc(s.symbol)} <small>${esc(h.contract||'')}</small></td><td>${tf} → ${esc(data.config.mapping[tf])}</td><td title="${esc(math)}">${num(h.diff)} <small>closed</small>${data.config.show_developing?`<br><small title="${esc(devMath)}">${num(dev?.diff)} developing</small>`:''}</td><td>${num(h.price)} <small>closed</small>${dev?`<br><small>${num(dev.price)} developing</small>`:''}</td><td class="${overdue?'warn':''}">${esc(session)}<br>${esc(h.status||'Awaiting first check')}${overdue?' · check overdue':''}</td><td title="${esc(h.start||'')}">Closed: ${time(h.bar)}${dev?`<br><small>Developing ends: ${time(dev.bar)}</small>`:''}<br><small>Checked: ${time(h.checked)}</small></td></tr>`);
    }
    $('health').innerHTML=rows.join('')||'<tr><td colspan="6" class="empty">Enable symbols and setup timeframes in Settings.</td></tr>';
    $('coverage').textContent=`${data.health.length}/${data.monitored_pairs} pairs checked · bounded round-robin monitoring · ${time(data.now)} ET`;
    const order={'ENTRY TRIGGER':0,'RETEST HOLDING':1,'REVERSAL CONFIRMED':2,'WATCHING':3};
    $('setups').innerHTML=data.setups.filter(p=>$('showClosed').checked||!terminal(p)||(p.state==='ENTRY TRIGGER'&&p.last&&Date.now()-Date.parse(p.last)<=120000)).sort((a,b)=>(order[a.state]??9)-(order[b.state]??9)).map(p=>{
      const stale=p.last && Date.now()-Date.parse(p.last)>120000;
      const state=p.state==='ENTRY TRIGGER'&&stale?'ENTRY TRIGGER · historical':p.state;
      const explanation={'WATCHING':'Waiting for a completed close through opposing structure','REVERSAL CONFIRMED':'Structure broken; waiting for a confirmed pullback','RETEST HOLDING':p.sign>0?'Higher low held; waiting for the pullback high to break':'Lower high held; waiting for the pullback low to break','ENTRY TRIGGER':p.sign>0?'Completed close above the pullback high':'Completed close below the pullback low'};
      return `<tr><td>${esc(p.symbol)}</td><td>${side(p)}</td><td>${esc(p.tf)} → ${esc(p.entry_tf)}</td><td>${esc(state)}</td><td>${num(p.original_diff)}</td><td>${num(p.trigger??p.level)}</td><td>${time(p.created)}</td><td class="reason">${esc(p.data_error||p.reason||explanation[p.state]||p.state)}</td></tr>`;
    }).join('')||'<tr><td colspan="8" class="empty">No active candidates. Setups stay remembered while RSI normalizes.</td></tr>';
    const filter=$('filter').value.toUpperCase();
    $('events').innerHTML=data.events.filter(e=>(e.symbol+' '+e.event).includes(filter)).map(e=>`<tr><td>${time(e.bar)}</td><td>${esc(e.symbol)}</td><td>${side(e)}</td><td>${esc(e.tf)} → ${esc(e.entry_tf)}</td><td>${esc(e.event)}</td><td>${num(e.price)}</td><td>${esc(e.delivery)}${e.recovered?' · recovered / historical':''}</td><td><details><summary>Reason</summary><pre>${esc(e.message)}</pre></details></td></tr>`).join('')||'<tr><td colspan="8" class="empty">Alerts will appear here, including when Telegram is OFF.</td></tr>';
  }
  async function refresh(initial=false) {
    if(busy) return;
    try { const data=await api('status'); if(initial||!cfg) {cfg=data.config;form();} else if(!dirty&&cfg.revision!==data.config.revision){cfg=data.config;form();} render(data); }
    catch(e) { message(e.message,true); }
  }
  async function persist(next) {
    if(busy) return; busy=true;
    try { const result=await api('settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(next)}); cfg=result.config;dirty=false;$('dirty').textContent='';form();message('Settings saved.'); }
    catch(e) { message(e.message,true);$('monitoring').checked=cfg.enabled;$('telegram').checked=cfg.telegram; }
    finally { busy=false;await refresh(); }
  }
  $('save').onclick=()=>persist(collect());
  for(const id of ['monitoring','telegram']) $(id).onchange=()=>{
    const key=id==='monitoring'?'enabled':'telegram';
    const next=structuredClone(cfg);next[key]=$(id).checked;
    if(dirty){message('Save or reload the unsaved settings before changing a master switch.',true);$(id).checked=cfg[key];return;}
    persist(next);
  };
  $('settings').addEventListener('change',e=>{if(!e.target.closest('#symbols'))changed();});
  $('add').onclick=()=>{
    let s=$('newSymbol').value.trim().toUpperCase();if(!s)return;
    const root=s.replace(/=F$|1!$|!$/,'').replace(/^\//,'');
    if(roots[root])s='/'+root;
    if(!/^\/?[A-Z][A-Z0-9.\-]{0,19}$/.test(s)){message('Enter a supported stock, ETF or futures symbol.',true);return;}
    if(cfg.symbols.some(x=>x.symbol===s)){message('Symbol already present.',true);return;}
    cfg.symbols.push({symbol:s,enabled:true,calendar:roots[root]||(s.startsWith('/')?'CME Globex Equity':'NYSE')});$('newSymbol').value='';symbols();changed();
  };
  $('import').onclick=async()=>{try{if(!$('watchlists').value)return;cfg.symbols=(await api('watchlists/'+$('watchlists').value)).symbols;symbols();changed();}catch(e){message(e.message,true);}};
  $('refresh').onclick=()=>refresh();
  $('showClosed').onchange=$('filter').oninput=()=>{if(latest)render(latest);};
  async function start(){
    try{const meta=await api('calendars');calendars=meta.calendars;roots=meta.roots;}
    catch(e){message(e.message,true);}
    await refresh(true);
    try{const lists=await api('watchlists');for(const list of lists.lists){const option=document.createElement('option');option.value=list.id;option.textContent=list.name;$('watchlists').append(option);}}catch(e){message(e.message,true);}
    setInterval(()=>{if(!document.hidden)refresh();},10000);
  }
  start();
})();
