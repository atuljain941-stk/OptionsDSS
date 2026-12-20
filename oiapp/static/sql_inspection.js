'use strict';
const el=id=>document.getElementById(id);let challenge=null;
async function post(url,body){const r=await fetch(url,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const d=await r.json();if(!r.ok||d.error)throw Error(d.error||'Request failed');return d;}
const payload=()=>({operation:'sql_delete',query:el('query').value,confirm_all:el('all').checked,password:el('password').value});
function bind(id,fn){el(id).onclick=async()=>{el(id).disabled=true;try{await fn();}catch(e){el('status').textContent=e.message;}finally{el(id).disabled=false;}};}
bind('inspect',async()=>{const d=await post('/sqlviewer/run_sql',{query:el('query').value});el('result').replaceChildren();const table=document.createElement('table');for(const row of [d.columns,...d.rows]){const tr=document.createElement('tr');for(const value of row){const td=document.createElement('td');td.textContent=value??'';tr.append(td);}table.append(tr);}el('result').append(table);el('status').textContent=`${d.rows.length} rows${d.truncated?' (result capped)':''}`;});
bind('challenge',async()=>{challenge=await post('/connections/api/security/challenge',payload());el('status').textContent='Code sent to your enrolled Telegram destination. Review the exact deletion there.';});
bind('delete',async()=>{if(!challenge)throw Error('Request a code first');const d=await post('/connections/api/security/execute',{...payload(),challenge_id:challenge.challenge_id,code:el('code').value});el('status').textContent=`Deleted ${d.deleted_rows} rows. Approval consumed.`;challenge=null;el('password').value='';el('code').value='';});
for(const id of ['query','all'])el(id).addEventListener('input',()=>{challenge=null;});
