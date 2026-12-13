(() => {
 const states = {};
 const el = id => document.getElementById(id);
 const sum = (a,b) => a == null || b == null ? null : a+b;
 const layout = {paper_bgcolor:'transparent',plot_bgcolor:'transparent',font:{color:'#94a3b8',size:10},margin:{l:55,r:12,t:12,b:30},legend:{orientation:'h',y:1.15},xaxis:{type:'linear',gridcolor:'#263243'},yaxis:{gridcolor:'#263243',zeroline:true},barmode:'group'};
 function draw(prefix) {
   const state=states[prefix], d=state?.data;
   if (!d) return;
   const mode=el(prefix+'-mode').value, side=el(prefix+'-side').value, metric=el(prefix+'-metric').value;
   const shapes=Number.isFinite(state.spot)&&state.spot>0?[{type:'line',x0:state.spot,x1:state.spot,y0:0,y1:1,yref:'paper',line:{color:'#eab308',dash:'dot'}}]:[];
   for(const m of ['gamma','delta']){
     const v=d.metrics[m], change=mode==='change', c=v[change?'c_change':'c'], p=v[change?'p_change':'p'];
     const traces=mode==='net'||mode==='abs'?[{type:'bar',x:d.strikes,y:c.map((x,i)=>mode==='abs'?sum(x==null?null:Math.abs(x),p[i]==null?null:Math.abs(p[i])):sum(x,p[i])),name:mode,marker:{color:'#60a5fa'}}]:[{type:'bar',x:d.strikes,y:c,name:'Call',marker:{color:'#3b82f6'}},{type:'bar',x:d.strikes,y:p,name:'Put',marker:{color:'#ef4444'}}];
     Plotly.react(el(prefix+'-'+m),traces,{...layout,shapes},{responsive:true,displayModeBar:false});
   }
   const z=d.metrics[metric][side+'_history'];
   Plotly.react(el(prefix+'-heat'),[{type:'heatmap',x:d.strikes,y:d.dates,z,zmid:0,colorscale:[[0,'#b91c1c'],[.5,'#172033'],[1,'#16a34a']],hoverongaps:false,hovertemplate:'%{y} · %{x}<br>Change %{z:,.2f}<extra></extra>'}],{...layout,shapes,yaxis:{type:'category',autorange:'reversed'}},{responsive:true,displayModeBar:false});
 }
 async function load(prefix,args){
   const previous=states[prefix], token=(previous?.token||0)+1;
   states[prefix]={token,args,spot:Number(args.spot)};
   const status=el(prefix+'-status');
   if(!status)return;
   for(const suffix of ['gamma','delta','heat']){const node=el(prefix+'-'+suffix);Plotly.purge(node);node.textContent='Loading saved positioning…';}
   status.textContent='Loading saved snapshots…';
   const q=new URLSearchParams({symbol:args.symbol,days:el(prefix+'-days').value});
   for(const exp of args.expiries||[])q.append('expiry',exp);
   for(const k of args.strikes||[])q.append('strike',k);
   if(args.latest)q.set('latest',args.latest);
   if(args.prior)q.set('prior',args.prior);
   try{
     const r=await fetch('/api/positioning_workspace?'+q),d=await r.json();
     if(states[prefix].token!==token)return;
     if(!r.ok||d.error)throw Error(d.error||'Positioning unavailable');
     states[prefix].data=d;
     status.textContent=d.latest+' vs '+(d.prior||'no prior')+' · '+d.expiries.length+' expiry(s) · stored Greeks, standard 100 multiplier; call-positive/put-negative proxy; gaps = unavailable';
     draw(prefix);
   }catch(e){if(states[prefix].token!==token)return;status.textContent=e.message;for(const suffix of ['gamma','delta','heat'])el(prefix+'-'+suffix).textContent='Unavailable';}
 }
 window.loadPositioningWorkspace=load;
 for(const prefix of ['dash-pos','agg-pos']){
   for(const suffix of ['mode','side','metric'])el(prefix+'-'+suffix)?.addEventListener('change',()=>draw(prefix));
   el(prefix+'-days')?.addEventListener('change',()=>{if(states[prefix]?.args)load(prefix,states[prefix].args);});
 }
})();
