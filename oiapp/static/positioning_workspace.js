(() => {
 const states = {};
 const el = id => document.getElementById(id);
 const sum = (a,b) => a == null || b == null ? null : a+b;
 const layout = {paper_bgcolor:'transparent',plot_bgcolor:'transparent',font:{color:'#94a3b8',size:10},margin:{l:55,r:12,t:12,b:30},legend:{orientation:'h',y:1.15},xaxis:{type:'linear',gridcolor:'#263243'},yaxis:{gridcolor:'#263243',zeroline:true},barmode:'group'};
 function bindStrike(prefix) {
   const ids=prefix==='dash-pos'?['options-chart','oiChangeChart']:['aggregate-chart','aggregate-oi-change-chart'];
   ids.push(prefix+'-gamma',prefix+'-delta',prefix+'-heat');
   for(const id of ids){
     const node=el(id);
     if(!node?.on||node._positionClick)continue;
     node._positionClick=true;
     node.on('plotly_click',event=>{
       const strike=Number(event.points?.[0]?.x);
       if(!Number.isFinite(strike))return;
       for(const target of ids){
         const chart=el(target);
         if(!chart?.layout)continue;
         const shapes=(chart.layout.shapes||[]).filter(s=>s.name!=='position-selected-strike');
         shapes.push({name:'position-selected-strike',type:'line',xref:'x',yref:'paper',x0:strike,x1:strike,y0:0,y1:1,line:{color:'#f8fafc',width:2,dash:'dash'}});
         Plotly.relayout(chart,{shapes});
       }
     });
   }
 }
 function readout(prefix,d){
   const node=el(prefix+'-analysis'); if(!node)return;
   node.replaceChildren();
   const a=d.analysis||{}, summary=d.summary||{};
   const fmt=v=>v==null?'n/a':Number(v).toLocaleString(undefined,{maximumFractionDigits:2});
   const money=v=>v==null?'n/a':new Intl.NumberFormat('en-US',{notation:'compact',maximumFractionDigits:2}).format(v);
   const list=(xs,unit='')=>(xs||[]).map(x=>fmt(x.strike)+' ('+(unit?'
   const state=states[prefix], d=state?.data;
   if (!d) return;
   const mode=el(prefix+'-mode').value, side=el(prefix+'-side').value, metric=el(prefix+'-metric').value;
   const shapes=Number.isFinite(state.spot)&&state.spot>0?[{type:'line',x0:state.spot,x1:state.spot,y0:0,y1:1,yref:'paper',line:{color:'#eab308',dash:'dot'}}]:[];
   const plots=[];
   for(const m of ['gamma','delta']){
     const v=d.metrics[m], suffix=mode==='change'?'_change':mode==='driven'?'_oi_driven':'', c=v['c'+suffix], p=v['p'+suffix];
     const traces=mode==='net'||mode==='abs'?[{type:'bar',x:d.strikes,y:c.map((x,i)=>mode==='abs'?sum(x==null?null:Math.abs(x),p[i]==null?null:Math.abs(p[i])):sum(x,p[i])),name:mode,marker:{color:'#60a5fa'}}]:[{type:'bar',x:d.strikes,y:c,name:'Call',marker:{color:'#3b82f6'}},{type:'bar',x:d.strikes,y:p,name:'Put',marker:{color:'#ef4444'}}];
     const node=el(prefix+'-'+m);
     if(!node._fullLayout)node.replaceChildren();
     const empty=!traces.some(t=>t.y.some(v=>v!=null&&Number.isFinite(v)));
     plots.push(Plotly.react(node,traces,{...layout,shapes,annotations:empty?[{text:'No usable '+m+' exposure for this selection',xref:'paper',yref:'paper',x:.5,y:.5,showarrow:false,font:{color:'#fbbf24'}}]:[]},{responsive:true,displayModeBar:false}));
   }
   const z=d.metrics[metric][side+'_history'];
   const heat=el(prefix+'-heat');if(!heat._fullLayout)heat.replaceChildren();
   plots.push(Plotly.react(heat,[{type:'heatmap',x:d.strikes,y:d.dates,z,zmid:0,colorscale:[[0,'#b91c1c'],[.5,'#172033'],[1,'#16a34a']],hoverongaps:false,hovertemplate:'%{y} · %{x}<br>Change %{z:,.2f}<extra></extra>'}],{...layout,shapes,yaxis:{type:'category',autorange:'reversed'}},{responsive:true,displayModeBar:false}));
   await Promise.all(plots);if(states[prefix]===state)bindStrike(prefix);
 }
 async function load(prefix,args){
   const previous=states[prefix], token=(previous?.token||0)+1;
   states[prefix]={token,args,spot:Number(args.spot)};
   const status=el(prefix+'-status');
   if(!status)return;
   for(const suffix of ['gamma','delta','heat']){const node=el(prefix+'-'+suffix);Plotly.purge(node);node._positionClick=false;node.textContent='Loading saved positioning…';}
   status.textContent='Loading saved snapshots…';
   if(el(prefix+'-summary')) el(prefix+'-summary').textContent='';
   if(el(prefix+'-analysis'))el(prefix+'-analysis').textContent='Analyzing saved OI and exposure…';
   const q=new URLSearchParams({symbol:args.symbol,days:el(prefix+'-days').value});
   for(const exp of args.expiries||[])q.append('expiry',exp);
   for(const k of args.strikes||[])q.append('strike',k);
   if(args.latest)q.set('latest',args.latest);
   if(args.prior)q.set('prior',args.prior);
   try{
     const controller=new AbortController();
     const timeout=setTimeout(()=>controller.abort(),30000);
     let r,d;
     try {r=await fetch('/api/positioning_workspace?'+q,{signal:controller.signal});d=await r.json();}
     finally {clearTimeout(timeout);}
     if(states[prefix].token!==token)return;
     if(!r.ok||d.error)throw Error(d.error||'Positioning unavailable');
     states[prefix].data=d;
     states[prefix].spot=d.summary?.spot==null?NaN:Number(d.summary.spot);
     status.textContent=d.latest+' vs '+(d.prior||'no prior')+' · '+d.expiries.length+' expiry(s) · provider/model Greeks, standard 100 multiplier; call-positive/put-negative proxy; gaps = unavailable';
     status.textContent += ' · '+Object.entries(d.coverage||{}).map(([k,v])=>k+' coverage '+v.available+'/'+v.total+' (provider '+(v.provider||0)+', model '+(v.model||0)+')').join(' · ')+' · '+(d.cache_hits||0)+' cached snapshots';
     const summary=el(prefix+'-summary');
     if(summary) summary.textContent=Object.entries(d.summary||{}).map(([k,v])=>k.replaceAll('_',' ').toUpperCase()+': '+(v==null?'n/a':Number(v).toLocaleString(undefined,{maximumFractionDigits:2}))).join('  |  ');
     status.textContent+=' · Spot basis: '+Object.entries(d.spot_sources||{}).filter(([k,v])=>v>0).map(([k,v])=>k.replaceAll('_',' ')+': '+v).join(', ');
     readout(prefix,d);
     await draw(prefix);
   }catch(e){if(states[prefix].token!==token)return;if(e.name==='AbortError')e=Error('Saved positioning request timed out; refresh to retry');status.textContent=e.message;if(el(prefix+'-analysis'))el(prefix+'-analysis').textContent='Positioning unavailable: '+e.message;for(const suffix of ['gamma','delta','heat']){const node=el(prefix+'-'+suffix);Plotly.purge(node);node.textContent='Unavailable: '+e.message;}}
 }
 window.loadPositioningWorkspace=load;
 for(const prefix of ['dash-pos','agg-pos']){
   for(const suffix of ['mode','side','metric'])el(prefix+'-'+suffix)?.addEventListener('change',()=>draw(prefix).catch(e=>{el(prefix+'-status').textContent=e.message;}));
   el(prefix+'-days')?.addEventListener('change',()=>{if(states[prefix]?.args)load(prefix,states[prefix].args);});
 }
})();
+money(x.value):fmt(x.value))+')').join(' · ')||'n/a';
   function line(label,value){const row=document.createElement('div'), b=document.createElement('b');b.textContent=label+' ';row.append(b,document.createTextNode(value));node.append(row);}
   line('Positioning Intelligence —',a.bias||'Unavailable');
   line('Regime:',(a.regime||'')+' · '+(a.flip_context||'')+' · Data: '+(a.confidence||'n/a'));
   line('Snapshot:',d.latest+' vs '+(d.prior||'no comparable prior')+' · Spot reference '+fmt(summary.spot)+' · PCR '+fmt(summary.pcr)+' · Gamma flip '+fmt(summary.gamma_flip));
   line('Coverage:',Object.entries(d.coverage||{}).map(([k,v])=>k+' '+v.available+'/'+v.total+' ('+(v.provider||0)+' provider, '+(v.model||0)+' model)').join(' · ')+' | Spot: '+Object.entries(d.spot_sources||{}).filter(([k,v])=>v>0).map(([k,v])=>k.replaceAll('_',' ')+': '+v).join(', '));
   for(const [m,label] of [['oi','OI walls'],['gamma','Gamma walls ($/1%)'],['delta','Delta walls ($)']]){
     line(label+':','Calls '+list(a.walls?.[m]?.c,m==='oi'?'':'
   const state=states[prefix], d=state?.data;
   if (!d) return;
   const mode=el(prefix+'-mode').value, side=el(prefix+'-side').value, metric=el(prefix+'-metric').value;
   const shapes=Number.isFinite(state.spot)&&state.spot>0?[{type:'line',x0:state.spot,x1:state.spot,y0:0,y1:1,yref:'paper',line:{color:'#eab308',dash:'dot'}}]:[];
   for(const m of ['gamma','delta']){
     const v=d.metrics[m], suffix=mode==='change'?'_change':mode==='driven'?'_oi_driven':'', c=v['c'+suffix], p=v['p'+suffix];
     const traces=mode==='net'||mode==='abs'?[{type:'bar',x:d.strikes,y:c.map((x,i)=>mode==='abs'?sum(x==null?null:Math.abs(x),p[i]==null?null:Math.abs(p[i])):sum(x,p[i])),name:mode,marker:{color:'#60a5fa'}}]:[{type:'bar',x:d.strikes,y:c,name:'Call',marker:{color:'#3b82f6'}},{type:'bar',x:d.strikes,y:p,name:'Put',marker:{color:'#ef4444'}}];
     Plotly.react(el(prefix+'-'+m),traces,{...layout,shapes},{responsive:true,displayModeBar:false});
   }
   const z=d.metrics[metric][side+'_history'];
   Plotly.react(el(prefix+'-heat'),[{type:'heatmap',x:d.strikes,y:d.dates,z,zmid:0,colorscale:[[0,'#b91c1c'],[.5,'#172033'],[1,'#16a34a']],hoverongaps:false,hovertemplate:'%{y} · %{x}<br>Change %{z:,.2f}<extra></extra>'}],{...layout,shapes,yaxis:{type:'category',autorange:'reversed'}},{responsive:true,displayModeBar:false}).then(()=>bindStrike(prefix));
 }
 async function load(prefix,args){
   const previous=states[prefix], token=(previous?.token||0)+1;
   states[prefix]={token,args,spot:Number(args.spot)};
   const status=el(prefix+'-status');
   if(!status)return;
   for(const suffix of ['gamma','delta','heat']){const node=el(prefix+'-'+suffix);Plotly.purge(node);node._positionClick=false;node.textContent='Loading saved positioning…';}
   status.textContent='Loading saved snapshots…';
   if(el(prefix+'-summary')) el(prefix+'-summary').textContent='';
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
     status.textContent += ' · '+Object.entries(d.coverage||{}).map(([k,v])=>k+' coverage '+v.available+'/'+v.total).join(' · ')+' · '+(d.cache_hits||0)+' cached snapshots';
     const summary=el(prefix+'-summary');
     if(summary) summary.textContent=Object.entries(d.summary||{}).map(([k,v])=>k.replaceAll('_',' ').toUpperCase()+': '+(v==null?'n/a':Number(v).toLocaleString(undefined,{maximumFractionDigits:2}))).join('  |  ');
     draw(prefix);
   }catch(e){if(states[prefix].token!==token)return;status.textContent=e.message;for(const suffix of ['gamma','delta','heat'])el(prefix+'-'+suffix).textContent='Unavailable';}
 }
 window.loadPositioningWorkspace=load;
 for(const prefix of ['dash-pos','agg-pos']){
   for(const suffix of ['mode','side','metric'])el(prefix+'-'+suffix)?.addEventListener('change',()=>draw(prefix));
   el(prefix+'-days')?.addEventListener('change',()=>{if(states[prefix]?.args)load(prefix,states[prefix].args);});
 }
})();
)+' | Puts '+list(a.walls?.[m]?.p,m==='oi'?'':'
   const state=states[prefix], d=state?.data;
   if (!d) return;
   const mode=el(prefix+'-mode').value, side=el(prefix+'-side').value, metric=el(prefix+'-metric').value;
   const shapes=Number.isFinite(state.spot)&&state.spot>0?[{type:'line',x0:state.spot,x1:state.spot,y0:0,y1:1,yref:'paper',line:{color:'#eab308',dash:'dot'}}]:[];
   for(const m of ['gamma','delta']){
     const v=d.metrics[m], suffix=mode==='change'?'_change':mode==='driven'?'_oi_driven':'', c=v['c'+suffix], p=v['p'+suffix];
     const traces=mode==='net'||mode==='abs'?[{type:'bar',x:d.strikes,y:c.map((x,i)=>mode==='abs'?sum(x==null?null:Math.abs(x),p[i]==null?null:Math.abs(p[i])):sum(x,p[i])),name:mode,marker:{color:'#60a5fa'}}]:[{type:'bar',x:d.strikes,y:c,name:'Call',marker:{color:'#3b82f6'}},{type:'bar',x:d.strikes,y:p,name:'Put',marker:{color:'#ef4444'}}];
     Plotly.react(el(prefix+'-'+m),traces,{...layout,shapes},{responsive:true,displayModeBar:false});
   }
   const z=d.metrics[metric][side+'_history'];
   Plotly.react(el(prefix+'-heat'),[{type:'heatmap',x:d.strikes,y:d.dates,z,zmid:0,colorscale:[[0,'#b91c1c'],[.5,'#172033'],[1,'#16a34a']],hoverongaps:false,hovertemplate:'%{y} · %{x}<br>Change %{z:,.2f}<extra></extra>'}],{...layout,shapes,yaxis:{type:'category',autorange:'reversed'}},{responsive:true,displayModeBar:false}).then(()=>bindStrike(prefix));
 }
 async function load(prefix,args){
   const previous=states[prefix], token=(previous?.token||0)+1;
   states[prefix]={token,args,spot:Number(args.spot)};
   const status=el(prefix+'-status');
   if(!status)return;
   for(const suffix of ['gamma','delta','heat']){const node=el(prefix+'-'+suffix);Plotly.purge(node);node._positionClick=false;node.textContent='Loading saved positioning…';}
   status.textContent='Loading saved snapshots…';
   if(el(prefix+'-summary')) el(prefix+'-summary').textContent='';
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
     status.textContent += ' · '+Object.entries(d.coverage||{}).map(([k,v])=>k+' coverage '+v.available+'/'+v.total).join(' · ')+' · '+(d.cache_hits||0)+' cached snapshots';
     const summary=el(prefix+'-summary');
     if(summary) summary.textContent=Object.entries(d.summary||{}).map(([k,v])=>k.replaceAll('_',' ').toUpperCase()+': '+(v==null?'n/a':Number(v).toLocaleString(undefined,{maximumFractionDigits:2}))).join('  |  ');
     draw(prefix);
   }catch(e){if(states[prefix].token!==token)return;status.textContent=e.message;for(const suffix of ['gamma','delta','heat'])el(prefix+'-'+suffix).textContent='Unavailable';}
 }
 window.loadPositioningWorkspace=load;
 for(const prefix of ['dash-pos','agg-pos']){
   for(const suffix of ['mode','side','metric'])el(prefix+'-'+suffix)?.addEventListener('change',()=>draw(prefix));
   el(prefix+'-days')?.addEventListener('change',()=>{if(states[prefix]?.args)load(prefix,states[prefix].args);});
 }
})();
));
   }
   line('OI additions:','Calls '+list(a.additions?.c)+' | Puts '+list(a.additions?.p));
   line('OI reductions:','Calls '+list(a.reductions?.c)+' | Puts '+list(a.reductions?.p));
   line('Matched OI change:','Calls '+fmt(a.net_change?.c)+' | Puts '+fmt(a.net_change?.p)+' · '+(a.matched_contracts||0)+' / '+(a.current_contracts||0)+' current contracts matched');
   line('Net exposure proxy:','Gamma 
   const state=states[prefix], d=state?.data;
   if (!d) return;
   const mode=el(prefix+'-mode').value, side=el(prefix+'-side').value, metric=el(prefix+'-metric').value;
   const shapes=Number.isFinite(state.spot)&&state.spot>0?[{type:'line',x0:state.spot,x1:state.spot,y0:0,y1:1,yref:'paper',line:{color:'#eab308',dash:'dot'}}]:[];
   for(const m of ['gamma','delta']){
     const v=d.metrics[m], suffix=mode==='change'?'_change':mode==='driven'?'_oi_driven':'', c=v['c'+suffix], p=v['p'+suffix];
     const traces=mode==='net'||mode==='abs'?[{type:'bar',x:d.strikes,y:c.map((x,i)=>mode==='abs'?sum(x==null?null:Math.abs(x),p[i]==null?null:Math.abs(p[i])):sum(x,p[i])),name:mode,marker:{color:'#60a5fa'}}]:[{type:'bar',x:d.strikes,y:c,name:'Call',marker:{color:'#3b82f6'}},{type:'bar',x:d.strikes,y:p,name:'Put',marker:{color:'#ef4444'}}];
     Plotly.react(el(prefix+'-'+m),traces,{...layout,shapes},{responsive:true,displayModeBar:false});
   }
   const z=d.metrics[metric][side+'_history'];
   Plotly.react(el(prefix+'-heat'),[{type:'heatmap',x:d.strikes,y:d.dates,z,zmid:0,colorscale:[[0,'#b91c1c'],[.5,'#172033'],[1,'#16a34a']],hoverongaps:false,hovertemplate:'%{y} · %{x}<br>Change %{z:,.2f}<extra></extra>'}],{...layout,shapes,yaxis:{type:'category',autorange:'reversed'}},{responsive:true,displayModeBar:false}).then(()=>bindStrike(prefix));
 }
 async function load(prefix,args){
   const previous=states[prefix], token=(previous?.token||0)+1;
   states[prefix]={token,args,spot:Number(args.spot)};
   const status=el(prefix+'-status');
   if(!status)return;
   for(const suffix of ['gamma','delta','heat']){const node=el(prefix+'-'+suffix);Plotly.purge(node);node._positionClick=false;node.textContent='Loading saved positioning…';}
   status.textContent='Loading saved snapshots…';
   if(el(prefix+'-summary')) el(prefix+'-summary').textContent='';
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
     status.textContent += ' · '+Object.entries(d.coverage||{}).map(([k,v])=>k+' coverage '+v.available+'/'+v.total).join(' · ')+' · '+(d.cache_hits||0)+' cached snapshots';
     const summary=el(prefix+'-summary');
     if(summary) summary.textContent=Object.entries(d.summary||{}).map(([k,v])=>k.replaceAll('_',' ').toUpperCase()+': '+(v==null?'n/a':Number(v).toLocaleString(undefined,{maximumFractionDigits:2}))).join('  |  ');
     draw(prefix);
   }catch(e){if(states[prefix].token!==token)return;status.textContent=e.message;for(const suffix of ['gamma','delta','heat'])el(prefix+'-'+suffix).textContent='Unavailable';}
 }
 window.loadPositioningWorkspace=load;
 for(const prefix of ['dash-pos','agg-pos']){
   for(const suffix of ['mode','side','metric'])el(prefix+'-'+suffix)?.addEventListener('change',()=>draw(prefix));
   el(prefix+'-days')?.addEventListener('change',()=>{if(states[prefix]?.args)load(prefix,states[prefix].args);});
 }
})();
+money(summary.net_gamma)+' | Delta 
   const state=states[prefix], d=state?.data;
   if (!d) return;
   const mode=el(prefix+'-mode').value, side=el(prefix+'-side').value, metric=el(prefix+'-metric').value;
   const shapes=Number.isFinite(state.spot)&&state.spot>0?[{type:'line',x0:state.spot,x1:state.spot,y0:0,y1:1,yref:'paper',line:{color:'#eab308',dash:'dot'}}]:[];
   for(const m of ['gamma','delta']){
     const v=d.metrics[m], suffix=mode==='change'?'_change':mode==='driven'?'_oi_driven':'', c=v['c'+suffix], p=v['p'+suffix];
     const traces=mode==='net'||mode==='abs'?[{type:'bar',x:d.strikes,y:c.map((x,i)=>mode==='abs'?sum(x==null?null:Math.abs(x),p[i]==null?null:Math.abs(p[i])):sum(x,p[i])),name:mode,marker:{color:'#60a5fa'}}]:[{type:'bar',x:d.strikes,y:c,name:'Call',marker:{color:'#3b82f6'}},{type:'bar',x:d.strikes,y:p,name:'Put',marker:{color:'#ef4444'}}];
     Plotly.react(el(prefix+'-'+m),traces,{...layout,shapes},{responsive:true,displayModeBar:false});
   }
   const z=d.metrics[metric][side+'_history'];
   Plotly.react(el(prefix+'-heat'),[{type:'heatmap',x:d.strikes,y:d.dates,z,zmid:0,colorscale:[[0,'#b91c1c'],[.5,'#172033'],[1,'#16a34a']],hoverongaps:false,hovertemplate:'%{y} · %{x}<br>Change %{z:,.2f}<extra></extra>'}],{...layout,shapes,yaxis:{type:'category',autorange:'reversed'}},{responsive:true,displayModeBar:false}).then(()=>bindStrike(prefix));
 }
 async function load(prefix,args){
   const previous=states[prefix], token=(previous?.token||0)+1;
   states[prefix]={token,args,spot:Number(args.spot)};
   const status=el(prefix+'-status');
   if(!status)return;
   for(const suffix of ['gamma','delta','heat']){const node=el(prefix+'-'+suffix);Plotly.purge(node);node._positionClick=false;node.textContent='Loading saved positioning…';}
   status.textContent='Loading saved snapshots…';
   if(el(prefix+'-summary')) el(prefix+'-summary').textContent='';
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
     status.textContent += ' · '+Object.entries(d.coverage||{}).map(([k,v])=>k+' coverage '+v.available+'/'+v.total).join(' · ')+' · '+(d.cache_hits||0)+' cached snapshots';
     const summary=el(prefix+'-summary');
     if(summary) summary.textContent=Object.entries(d.summary||{}).map(([k,v])=>k.replaceAll('_',' ').toUpperCase()+': '+(v==null?'n/a':Number(v).toLocaleString(undefined,{maximumFractionDigits:2}))).join('  |  ');
     draw(prefix);
   }catch(e){if(states[prefix].token!==token)return;status.textContent=e.message;for(const suffix of ['gamma','delta','heat'])el(prefix+'-'+suffix).textContent='Unavailable';}
 }
 window.loadPositioningWorkspace=load;
 for(const prefix of ['dash-pos','agg-pos']){
   for(const suffix of ['mode','side','metric'])el(prefix+'-'+suffix)?.addEventListener('change',()=>draw(prefix));
   el(prefix+'-days')?.addEventListener('change',()=>{if(states[prefix]?.args)load(prefix,states[prefix].args);});
 }
})();
+money(summary.net_delta));
   for(const scenario of a.scenarios||[])line('Watch:',scenario);
   const note=document.createElement('small');note.textContent=a.note||'';note.style.color='var(--muted)';node.append(note);
 }
 async function draw(prefix) {
   const state=states[prefix], d=state?.data;
   if (!d) return;
   const mode=el(prefix+'-mode').value, side=el(prefix+'-side').value, metric=el(prefix+'-metric').value;
   const shapes=Number.isFinite(state.spot)&&state.spot>0?[{type:'line',x0:state.spot,x1:state.spot,y0:0,y1:1,yref:'paper',line:{color:'#eab308',dash:'dot'}}]:[];
   for(const m of ['gamma','delta']){
     const v=d.metrics[m], suffix=mode==='change'?'_change':mode==='driven'?'_oi_driven':'', c=v['c'+suffix], p=v['p'+suffix];
     const traces=mode==='net'||mode==='abs'?[{type:'bar',x:d.strikes,y:c.map((x,i)=>mode==='abs'?sum(x==null?null:Math.abs(x),p[i]==null?null:Math.abs(p[i])):sum(x,p[i])),name:mode,marker:{color:'#60a5fa'}}]:[{type:'bar',x:d.strikes,y:c,name:'Call',marker:{color:'#3b82f6'}},{type:'bar',x:d.strikes,y:p,name:'Put',marker:{color:'#ef4444'}}];
     Plotly.react(el(prefix+'-'+m),traces,{...layout,shapes},{responsive:true,displayModeBar:false});
   }
   const z=d.metrics[metric][side+'_history'];
   Plotly.react(el(prefix+'-heat'),[{type:'heatmap',x:d.strikes,y:d.dates,z,zmid:0,colorscale:[[0,'#b91c1c'],[.5,'#172033'],[1,'#16a34a']],hoverongaps:false,hovertemplate:'%{y} · %{x}<br>Change %{z:,.2f}<extra></extra>'}],{...layout,shapes,yaxis:{type:'category',autorange:'reversed'}},{responsive:true,displayModeBar:false}).then(()=>bindStrike(prefix));
 }
 async function load(prefix,args){
   const previous=states[prefix], token=(previous?.token||0)+1;
   states[prefix]={token,args,spot:Number(args.spot)};
   const status=el(prefix+'-status');
   if(!status)return;
   for(const suffix of ['gamma','delta','heat']){const node=el(prefix+'-'+suffix);Plotly.purge(node);node._positionClick=false;node.textContent='Loading saved positioning…';}
   status.textContent='Loading saved snapshots…';
   if(el(prefix+'-summary')) el(prefix+'-summary').textContent='';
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
     status.textContent += ' · '+Object.entries(d.coverage||{}).map(([k,v])=>k+' coverage '+v.available+'/'+v.total).join(' · ')+' · '+(d.cache_hits||0)+' cached snapshots';
     const summary=el(prefix+'-summary');
     if(summary) summary.textContent=Object.entries(d.summary||{}).map(([k,v])=>k.replaceAll('_',' ').toUpperCase()+': '+(v==null?'n/a':Number(v).toLocaleString(undefined,{maximumFractionDigits:2}))).join('  |  ');
     draw(prefix);
   }catch(e){if(states[prefix].token!==token)return;status.textContent=e.message;for(const suffix of ['gamma','delta','heat'])el(prefix+'-'+suffix).textContent='Unavailable';}
 }
 window.loadPositioningWorkspace=load;
 for(const prefix of ['dash-pos','agg-pos']){
   for(const suffix of ['mode','side','metric'])el(prefix+'-'+suffix)?.addEventListener('change',()=>draw(prefix));
   el(prefix+'-days')?.addEventListener('change',()=>{if(states[prefix]?.args)load(prefix,states[prefix].args);});
 }
})();
