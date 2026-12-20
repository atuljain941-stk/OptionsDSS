'use strict';
(()=>{const root=document.getElementById('broker-security');if(!root)return;const get=id=>document.getElementById(id);let challenge=null;
async function api(path,body){const r=await fetch('/connections/api/security/'+path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{});const d=await r.json();if(!r.ok)throw Error(d.error||'Request failed');return d;}
const payload=()=>({operation:'broker_permissions',broker:get('secure-broker').value,enabled:get('secure-access').checked,live_enabled:get('secure-live').checked,password:get('secure-password').value});
async function status(){const d=await api('status');get('secure-state').textContent=JSON.stringify(d,null,2);get('secure-setup').hidden=d.password_configured;}
function bind(id,fn){get(id).onclick=async()=>{get(id).disabled=true;try{await fn();}catch(e){get('secure-message').textContent=e.message;}finally{get(id).disabled=false;}};}
bind('secure-send',async()=>{challenge=await api('challenge',payload());get('secure-message').textContent='Review the requested permissions in Telegram, then enter its code.';});
bind('secure-apply',async()=>{const p=payload();if(p.enabled&&!challenge)throw Error('Request a Telegram code first');await api('execute',{...p,challenge_id:challenge?.challenge_id,code:get('secure-code').value});challenge=null;get('secure-password').value='';get('secure-code').value='';await status();get('secure-message').textContent='Broker permissions updated.';});
const recovery=()=>({operation:'execution_reconcile',execution_id:get('recovery-id').value,note:get('recovery-note').value,confirmed_flat:get('recovery-flat').checked,password:get('secure-password').value});
bind('recovery-send',async()=>{challenge=await api('challenge',recovery());get('secure-message').textContent='Recovery confirmation sent to Telegram.';});
bind('recovery-apply',async()=>{if(!challenge)throw Error('Request recovery approval first');await api('execute',{...recovery(),challenge_id:challenge.challenge_id,code:get('secure-code').value});challenge=null;get('secure-password').value='';get('secure-code').value='';get('secure-message').textContent='Owner reconciliation recorded. Brokers remain disabled.';await status();});
for(const id of ['secure-broker','secure-access','secure-live'])get(id).addEventListener('change',()=>{challenge=null;});
status().catch(e=>{get('secure-message').textContent=e.message;});})();
