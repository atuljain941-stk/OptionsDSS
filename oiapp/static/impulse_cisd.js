'use strict';
const $=id=>document.getElementById(id);
let current={rows:[]};
async function api(path,options){const r=await fetch('/impulse-cisd/api/'+path,options);const d=await r.json();if(!r.ok)throw Error(d.error||r.status);return d;}
const num=(v,n=2)=>v==null?'—':Number(v).toFixed(n);
function cell(tr,v,cls){const td=tr.insertCell();td.textContent=v??'—';if(cls)td.className=cls;return td;}
function table(root,rows,history=false){
 root.replaceChildren();if(!rows.length){root.textContent='No matching setups in this view.';return;}
 const t=document.createElement('table'),h=t.insertRow();
 for(const k of ['Symbol','Direction','Impulse','ATR','Efficiency','Retrace','Entry TF','Stage','CISD level','Entry','Stop','Target','R:R','Current R:R','Volume ×','Trigger (bar start)','Reason',...(history?['Outcome']:[])]){
  const th=document.createElement('th');th.textContent=k;h.append(th);
 }
 for(const r of rows){
  const tr=t.insertRow();cell(tr,r.symbol);cell(tr,r.direction,r.direction==='bullish'?'green':'red');
  cell(tr,r.impulse_tf+' · '+r.impulse_end);cell(tr,num(r.impulse_atr,1));cell(tr,num(r.efficiency*100,0)+'%');cell(tr,r.retrace==null?'—':num(r.retrace*100,0)+'%');
  cell(tr,r.entry_tf);cell(tr,r.stage,r.stage==='Confirmed'?'green':r.stage==='CISD watch'?'amber':'');
  for(const v of [r.level,r.entry,r.stop,r.target,r.rr,r.current_rr,r.volume_ratio])cell(tr,num(v));
  cell(tr,r.trigger_time);cell(tr,r.reason);if(history)cell(tr,r.outcome||'Open / ungraded');
 }root.append(t);
}
function draw(){table($('results'),(current.rows||[]).filter(r=>(!$('only').checked||r.stage==='Confirmed')&&($('resolved').checked||!['Resolved','Invalidated'].includes(r.stage))));}
function show(d){
 current=d;const count=(d.rows||[]).filter(r=>r.stage==='Confirmed').length;
 $('status').textContent=d.captured?'Saved '+d.captured+' | Universe '+d.universe+' | Daily valid '+d.daily_ok+' | Impulse candidates '+d.shortlisted+' | H1 reads '+d.hourly_loads+' | Confirmed '+count+' | Missing '+(d.missing||[]).length+' | '+d.elapsed+'s':'No saved scan. Select a watchlist and run.';
 $('missing').replaceChildren();for(const r of d.missing||[]){const p=document.createElement('div');p.textContent=r.symbol+' · '+r.tf+' · '+r.reason;$('missing').append(p);}
 draw();
}
function cfg(){return {watchlist_id:$('watchlist').value,impulse_tfs:[...document.querySelectorAll('.htf:checked')].map(x=>x.value),entry_tfs:[...document.querySelectorAll('.ltf:checked')].map(x=>x.value),direction:$('direction').value,min_atr:Number($('min_atr').value),efficiency:Number($('efficiency').value)/100,min_retrace:Number($('min_retrace').value)/100,max_retrace:Number($('max_retrace').value)/100,min_rr:Number($('min_rr').value),max_age:Number($('max_age').value),impulse_lookback:Number($('impulse_lookback').value),volume_required:$('volume_required').checked,volume_ratio:Number($('volume_ratio').value)};}
function restore(d){if(!d.config)return;const c=d.config;$('watchlist').value=String(d.watchlist_id);for(const k of ['direction','min_atr','min_rr','max_age','impulse_lookback','volume_ratio'])$(k).value=c[k];for(const k of ['efficiency','min_retrace','max_retrace'])$(k).value=c[k]*100;$('volume_required').checked=c.volume_required;document.querySelectorAll('.htf').forEach(x=>x.checked=c.impulse_tfs.includes(x.value));document.querySelectorAll('.ltf').forEach(x=>x.checked=c.entry_tfs.includes(x.value));}
$('run').onclick=async()=>{const c=cfg();$('run').disabled=true;$('status').textContent='Scanning completed daily/weekly bars, then shortlisted intraday history…';try{show(await api('scan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(c)}));}catch(e){$('status').textContent=e.message;}finally{$('run').disabled=false;}};
$('only').onchange=$('resolved').onchange=draw;
$('history').onclick=async()=>{ $('hist-panel').hidden=false;$('hist').textContent='Loading…';try{table($('hist'),(await api('history')).rows,true);}catch(e){$('hist').textContent=e.message;}};
(async()=>{try{for(const w of await api('watchlists')){const o=document.createElement('option');o.value=w.id;o.textContent=w.name+' ('+w.count+')';$('watchlist').append(o);}const d=await api('latest');restore(d);show(d);}catch(e){$('status').textContent=e.message;}})();
