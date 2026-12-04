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
  document.getElementById('wk-bt-status').textContent=(p.method||'')+'\nCompleted: '+s.count+' | Skipped: '+s.skipped+' | Net P&L: $'+s.pnl+' | Win rate: '+(s.win_rate??'—')+'%'+(p.saved===false?' | NOT SAVED':'');
  const summaryText=Object.entries(s.by_symbol||{}).map(([k,v])=>k+': '+v.count+' completed, '+v.skipped+' skipped, P&L 
  const add=(values,header=false)=>{const tr=table.insertRow(); for(const v of values){const td=document.createElement(header?'th':'td');td.textContent=v??'—';tr.appendChild(td);}};
  add(['Symbol','Entry','Exit','Expiry','Strategy','Entry snapshot','Exit snapshot','Put wall / ΔOI','Call wall / ΔOI','Legs','Credit','Risk $','P&L $','ROR %','Status / reason'],true);
  for(const r of p.results||[]) add([r.symbol,r.entry_date,r.exit_date,r.expiry,r.strategy,r.entry_snapshot,r.exit_snapshot,r.put_wall? r.put_wall.strike+' / '+(r.put_wall.oi_change??'—'):null,r.call_wall?r.call_wall.strike+' / '+(r.call_wall.oi_change??'—'):null,r.legs?.map(l=>l.side+' '+l.type+' '+l.strike).join('; '),r.credit,r.risk,r.pnl,r.ror,r.reason||r.status]);
  document.getElementById('wk-bt-results').replaceChildren(table);
}
window.weeklyBacktest=async function(e){
  e.preventDefault();const f=e.currentTarget,fd=new FormData(f),config=Object.fromEntries(fd);config.symbols=fd.getAll('symbols');
  const b=f.querySelector('button[type=submit]'),status=document.getElementById('wk-bt-status');b.disabled=true;status.textContent='Running historical replay…';
  try{const r=await fetch('/weekly-backtest/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(config)});const p=await r.json();if(!r.ok)throw Error(p.error||r.status);weeklyBacktestRender(p);await weeklyBacktestSaved();}
  catch(err){status.textContent=err.message;}finally{b.disabled=false;}
};
window.weeklyBacktestSaved=async function(){
  try{const r=await fetch('/weekly-backtest/saved');if(!r.ok)throw Error(r.status);const rows=await r.json(),sel=document.getElementById('wk-bt-saved');sel.replaceChildren(new Option('Select saved run',''));for(const x of rows)sel.add(new Option((x.config?.start||'')+' to '+(x.config?.end||'')+' | '+(x.config?.strategy||'')+' | P&L $'+x.summary.pnl+' | '+x.name.slice(-8),x.name));}
  catch(e){document.getElementById('wk-bt-status').textContent='Saved runs: '+e.message;}
};
window.weeklyBacktestLoad=async function(name){if(!name)return;try{const r=await fetch('/weekly-backtest/saved/'+encodeURIComponent(name));if(!r.ok)throw Error(r.status);weeklyBacktestRender(await r.json());}catch(e){document.getElementById('wk-bt-status').textContent=e.message;}};
window.weeklyBacktestExport=function(){if(!weeklyBacktestResult)return;const url=URL.createObjectURL(new Blob([JSON.stringify(weeklyBacktestResult,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='weekly-backtest.json';a.click();URL.revokeObjectURL(url);};
+v.pnl+', average ROR '+(v.average_ror??'—')+'%').join('\n');
  document.getElementById('wk-bt-status').textContent+='\n'+summaryText;
  const table=document.createElement('table');
  const add=(values,header=false)=>{const tr=table.insertRow(); for(const v of values){const td=document.createElement(header?'th':'td');td.textContent=v??'—';tr.appendChild(td);}};
  add(['Symbol','Entry','Exit','Expiry','Strategy','Entry snapshot','Exit snapshot','Put wall / ΔOI','Call wall / ΔOI','Legs','Credit','Risk $','P&L $','ROR %','Status / reason'],true);
  for(const r of p.results||[]) add([r.symbol,r.entry_date,r.exit_date,r.expiry,r.strategy,r.entry_snapshot,r.exit_snapshot,r.put_wall? r.put_wall.strike+' / '+(r.put_wall.oi_change??'—'):null,r.call_wall?r.call_wall.strike+' / '+(r.call_wall.oi_change??'—'):null,r.legs?.map(l=>l.side+' '+l.type+' '+l.strike).join('; '),r.credit,r.risk,r.pnl,r.ror,r.reason||r.status]);
  document.getElementById('wk-bt-results').replaceChildren(table);
}
window.weeklyBacktest=async function(e){
  e.preventDefault();const f=e.currentTarget,fd=new FormData(f),config=Object.fromEntries(fd);config.symbols=fd.getAll('symbols');
  const b=f.querySelector('button[type=submit]'),status=document.getElementById('wk-bt-status');b.disabled=true;status.textContent='Running historical replay…';
  try{const r=await fetch('/weekly-backtest/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(config)});const p=await r.json();if(!r.ok)throw Error(p.error||r.status);weeklyBacktestRender(p);await weeklyBacktestSaved();}
  catch(err){status.textContent=err.message;}finally{b.disabled=false;}
};
window.weeklyBacktestSaved=async function(){
  try{const r=await fetch('/weekly-backtest/saved');if(!r.ok)throw Error(r.status);const rows=await r.json(),sel=document.getElementById('wk-bt-saved');sel.replaceChildren(new Option('Select saved run',''));for(const x of rows)sel.add(new Option((x.config?.start||'')+' to '+(x.config?.end||'')+' | '+(x.config?.strategy||'')+' | P&L $'+x.summary.pnl+' | '+x.name.slice(-8),x.name));}
  catch(e){document.getElementById('wk-bt-status').textContent='Saved runs: '+e.message;}
};
window.weeklyBacktestLoad=async function(name){if(!name)return;try{const r=await fetch('/weekly-backtest/saved/'+encodeURIComponent(name));if(!r.ok)throw Error(r.status);weeklyBacktestRender(await r.json());}catch(e){document.getElementById('wk-bt-status').textContent=e.message;}};
window.weeklyBacktestExport=function(){if(!weeklyBacktestResult)return;const url=URL.createObjectURL(new Blob([JSON.stringify(weeklyBacktestResult,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='weekly-backtest.json';a.click();URL.revokeObjectURL(url);};
