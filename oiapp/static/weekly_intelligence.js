window.weeklyIntel = async function(run) {
  const status = document.getElementById('wk-intel-status');
  const results = document.getElementById('wk-intel-results');
  try {
    if (run) {
      const r = await fetch('/weekly-intelligence/run', {method:'POST'});
      const p = await r.json(); if (!r.ok) throw Error(p.error || r.status);
    }
    const r = await fetch('/weekly-intelligence/status');
    if (!r.ok) throw Error('Status HTTP '+r.status);
    const p = await r.json();
    const toggle=document.getElementById('wk-enabled');toggle.checked=!!p.enabled;toggle.disabled=false;
    weeklyKpis('wk-intel-kpis',[['Scheduler',p.enabled?(p.worker_started?'Enabled':'Worker offline'):'Paused'],['Next capture',p.enabled&&p.next?p.next[1].slice(0,16).replace('T',' ')+' ET':'—'],...['SPY','QQQ','IWM'].map(s=>[s+' latest capture',(p.runs||[]).find(x=>x.symbol===s)?.scheduled_et?.slice(0,16).replace('T',' ')||'No capture'])]);
    status.textContent = 'Next ET: '+(p.next || 'Unavailable')+' | '+(p.running?'Running':'Idle')+'\n'+Object.entries(p.status||{}).map(([k,v])=>k+': '+v).join('\n');
    const table = document.createElement('table');
    const add = (values, header=false) => {const tr=table.insertRow(); values.forEach(v=>{const td=document.createElement(header?'th':'td'); td.textContent=v??'—'; tr.appendChild(td);});};
    add(['Symbol','Scheduled ET','Type','Spot','Bias','Confidence','Return %','Range held','Support held','Resistance held'],true);
    for(const x of p.runs||[]) {const o=x.outcome||{}; add([x.symbol,x.scheduled_et,x.schedule_kind,x.spot,x.bias,x.confidence,o.return_pct?.toFixed(2),o.expected_range_held,o.support_held,o.resistance_held]);}
    results.replaceChildren(table);
    if(p.running || run) setTimeout(()=>weeklyIntel(false),5000);
  } catch(e) {status.textContent='Weekly intelligence: '+e.message;}
};

window.weeklyMainTab = function(tab) {
  for (const key of ['plan','intel','backtest']) {
    document.getElementById('wk-main-'+key+'-pane').style.display=key===tab?'':'none';
    const b=document.getElementById('wk-main-'+key);
    b.classList.toggle('btn-primary',key===tab); b.classList.toggle('btn-secondary',key!==tab);
  }
  if(tab==='intel') weeklyIntel(false);
  if(tab==='backtest') weeklyBacktestSaved();
};
let weeklyBacktestResult=null;
function weeklyBacktestRender(p) {
  weeklyBacktestResult=p;
  const s=p.summary||{};
  document.getElementById('wk-bt-save').disabled=!p.preview_id||p.saved===true;
  weeklyKpis('wk-bt-kpis',[['Completed',s.count],['Skipped',s.skipped],['Net P&L','$'+(s.pnl??0)],['Win rate',s.win_rate==null?'—':s.win_rate+'%'],['Average ROR',s.average_ror==null?'—':s.average_ror+'%'],['Run status',p.saved?'Saved':'Unsaved']]);
  document.getElementById('wk-bt-status').textContent=(p.method||'')+'\nCompleted: '+s.count+' | Skipped: '+s.skipped+' | Net P&L: $'+s.pnl+' | Win rate: '+(s.win_rate??'—')+'%'+(p.saved===false?' | Unsaved preview':'');
  if(s.performance)document.getElementById('wk-bt-status').textContent+=' | Replay '+s.performance.elapsed_seconds+'s | SQL '+s.performance.query_seconds+'s | Queries '+s.performance.snapshot_queries;
  const summaryText=Object.entries(s.by_symbol||{}).map(([k,v])=>k+': '+v.count+' completed, '+v.skipped+' skipped, P&L $'+v.pnl+', average ROR '+(v.average_ror??'—')+'%').join('\n');
  document.getElementById('wk-bt-status').textContent+='\n'+summaryText;
  document.getElementById('wk-bt-status').textContent+='\n'+Object.entries(s.skip_reasons||{}).map(([k,v])=>k+': '+v).join('\n');
  const table=document.createElement('table');
  const add=(values,header=false)=>{const tr=table.insertRow(); for(const v of values){const td=document.createElement(header?'th':'td');td.textContent=v??'—';tr.appendChild(td);}};
  add(['Symbol','Entry','Exit','Expiry','Strategy','Entry snapshot','Exit snapshot','Put wall / ΔOI','Call wall / ΔOI','Legs','Est POP %','Reward/risk','Selection reason','Credit','Risk $','P&L $','ROR %','Status / reason'],true);
  for(const r of p.results||[]) add([r.symbol,r.entry_date,r.exit_date,r.expiry,r.strategy,r.entry_snapshot,r.exit_snapshot,r.put_wall? r.put_wall.strike+' / '+(r.put_wall.oi_change??'—'):null,r.call_wall?r.call_wall.strike+' / '+(r.call_wall.oi_change??'—'):null,r.legs?.map(l=>l.side+' '+l.type+' '+l.strike).join('; '),r.estimated_pop,r.reward_risk,r.selection_reason,r.credit,r.risk,r.pnl,r.ror,r.reason||r.status]);
  document.getElementById('wk-bt-results').replaceChildren(table);
}
window.weeklyBacktest=async function(e){
  e.preventDefault();const f=e.currentTarget,fd=new FormData(f),config=Object.fromEntries(fd);config.symbols=fd.getAll('symbols');
  const b=f.querySelector('button[type=submit]'),status=document.getElementById('wk-bt-status');b.disabled=true;document.getElementById('wk-bt-save').disabled=true;weeklyBacktestResult=null;status.textContent='Running historical replay…';
  const started=Date.now();const timer=setInterval(()=>{status.textContent='Running historical replay… '+Math.floor((Date.now()-started)/1000)+'s';},1000);
  try{const r=await fetch('/weekly-backtest/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(config)});const p=await r.json();if(!r.ok)throw Error(p.error||r.status);weeklyBacktestRender(p);}
  catch(err){status.textContent=err.message;}finally{clearInterval(timer);b.disabled=false;}
};
window.weeklyBacktestSaved=async function(){
  try{const r=await fetch('/weekly-backtest/saved');if(!r.ok)throw Error(r.status);const rows=await r.json(),sel=document.getElementById('wk-bt-saved');sel.replaceChildren(new Option('Select saved run',''));for(const x of rows)sel.add(new Option((x.display_name||x.name)+' | '+(x.config?.start||'')+' to '+(x.config?.end||'')+' | '+(x.config?.strategy||'')+' | P&L $'+x.summary.pnl+' | '+x.name.slice(-8),x.name));}
  catch(e){document.getElementById('wk-bt-status').textContent='Saved runs: '+e.message;}
};
window.weeklyBacktestLoad=async function(name){if(!name)return;try{const r=await fetch('/weekly-backtest/saved/'+encodeURIComponent(name));if(!r.ok)throw Error(r.status);weeklyBacktestRender(await r.json());}catch(e){document.getElementById('wk-bt-status').textContent=e.message;}};
window.weeklyBacktestExport=function(){if(!weeklyBacktestResult)return;const url=URL.createObjectURL(new Blob([JSON.stringify(weeklyBacktestResult,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='weekly-backtest.json';a.click();URL.revokeObjectURL(url);};

window.weeklyCoverage=async function(){
 const el=document.getElementById('wk-bt-coverage');el.textContent='Checking stored option quotes...';
 try{const r=await fetch('/weekly-backtest/coverage');if(!r.ok)throw Error('HTTP '+r.status);const rows=await r.json();el.textContent=rows.length?rows.map(x=>x.symbol+' | '+x.table+' | '+x.first_snapshot+' to '+x.last_snapshot+' | '+x.days+' days | '+x.snapshots+' snapshots | '+x.executable_rows+'/'+x.total_rows+' valid bid/ask rows').join('\n'):'No stored ETF option snapshots found.';}catch(e){el.textContent='Coverage check: '+e.message;}
};

function weeklyKpis(id,items){const box=document.getElementById(id);box.replaceChildren();for(const [label,value] of items){const d=document.createElement('div'),l=document.createElement('small'),v=document.createElement('strong');d.className='wk-kpi';l.textContent=label;v.textContent=value??'—';d.append(l,v);box.append(d);}}
window.weeklyEnable=async function(enabled){const t=document.getElementById('wk-enabled');t.disabled=true;try{const r=await fetch('/weekly-intelligence/settings',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({enabled})});const p=await r.json();if(!r.ok)throw Error(p.error||r.status);await weeklyIntel(false);}catch(e){t.checked=!enabled;document.getElementById('wk-intel-status').textContent=e.message;}finally{t.disabled=false;}};
window.weeklySave=async function(){const b=document.getElementById('wk-bt-save'),status=document.getElementById('wk-bt-status'),name=document.getElementById('wk-bt-name').value.trim();if(!name){status.textContent='Enter a name for this run.';return;}if(!weeklyBacktestResult?.preview_id)return;b.disabled=true;try{const r=await fetch('/weekly-backtest/save',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({name,preview_id:weeklyBacktestResult.preview_id})});const p=await r.json();if(!r.ok)throw Error(p.error||r.status);weeklyBacktestRender(p);await weeklyBacktestSaved();}catch(e){status.textContent=e.message;b.disabled=false;}};
