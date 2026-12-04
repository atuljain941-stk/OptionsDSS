(()=> {
const $=id=>document.getElementById(id);
let config={},sources={},result=null;
const tabs=['overview','settings','history','factors','optimization','diagnostics','lab','improvement','versions','backtesting'];
function tab(t){for(const x of tabs){$(x).hidden=x!==t; $('tab-'+x).classList.toggle('active',x===t);}}
for(const t of tabs){const b=document.createElement('button');b.id='tab-'+t;b.textContent=t==='settings'?'Tracking Settings':t==='improvement'?'Scanner Improvement':t==='versions'?'Scanner Versions':t[0].toUpperCase()+t.slice(1);b.onclick=()=>{tab(t);if(t==='versions')guard(loadVersions)();};$('tabs').append(b);}
tab('settings');
async function api(path,body){const r=await fetch('/alert-intelligence'+path,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});const p=await r.json();if(!r.ok)throw Error(p.error||r.status);return p;}
function status(t){$('status').textContent=t;}
function guard(fn){return async()=>{try{await fn();}catch(e){status(e.message);}};}
function table(id,headers,rows){const t=document.createElement('table');for(const [i,row] of [headers,...rows].entries()){const tr=t.insertRow();for(const v of row){const td=document.createElement(i?'td':'th');td.textContent=v??'—';tr.append(td);}}$(id).replaceChildren(t);}
function renderSources(){const box=$('sources');box.replaceChildren();const q=$('search').value.toLowerCase();for(const [k,v] of Object.entries(sources)){if(!(v.label+' '+v.kind+' '+(v.query||'')).toLowerCase().includes(q))continue;const line=document.createElement('div'),label=document.createElement('label'),cb=document.createElement('input'),sel=document.createElement('select');cb.type='checkbox';cb.checked=k in config.sources;for(const d of ['auto','bullish','bearish','neutral'])sel.add(new Option(d,d));sel.value=config.sources[k]||'auto';sel.disabled=!cb.checked;cb.onchange=()=>{if(cb.checked)config.sources[k]=sel.value;else delete config.sources[k];sel.disabled=!cb.checked;};sel.onchange=()=>config.sources[k]=sel.value;label.append(cb,document.createTextNode(v.label+' · '+v.kind+' · '+v.count+' alerts · '+(v.first_date||'—')+' to '+(v.last_date||'—')));line.append(label,sel);if(v.query){const p=document.createElement('small');p.textContent=v.query;line.append(p);}box.append(line);}}
async function load(){const p=await api('/settings');config=p.config;sources=p.sources;for(const k of ['historical','continuous'])$(k).checked=config[k];for(const k of ['start','end','timezone'])$(k).value=config[k]||'';$('horizons').replaceChildren();for(const h of [1,3,5,10,15,30,'expiry']){const l=document.createElement('label'),c=document.createElement('input');c.type='checkbox';c.checked=config.horizons.includes(h);c.onchange=()=>{config.horizons=c.checked?[...config.horizons,h]:config.horizons.filter(x=>x!==h);};l.append(c,document.createTextNode(h==='expiry'?'Expiry':h+' trading days'));$('horizons').append(l);}renderSources();}
$('search').oninput=renderSources;$('all').onclick=()=>{for(const k of Object.keys(sources))config.sources[k]??='auto';renderSources();};$('none').onclick=()=>{config.sources={};renderSources();};
async function saveSettings(){for(const k of ['historical','continuous'])config[k]=$(k).checked;for(const k of ['start','end','timezone'])config[k]=$(k).value;const p=await api('/settings',config);config=p.config;$('save-state').textContent='Saved: '+Object.keys(config.sources).length+' sources';status('Tracking settings saved.');}
$('save').onclick=$('save-top').onclick=guard(saveSettings);
$('clear-dates').onclick=()=>{$('start').value='';$('end').value='';$('historical').checked=true;$('save-state').textContent='Unsaved changes';};
$('settings').addEventListener('change',()=>{$('save-state').textContent='Unsaved changes';});
let comparison=null;
function regimeControls(p){
 const box=$('regime-controls');box.replaceChildren();comparison=null;$('regime-results').replaceChildren();
 const rows=(p.results||[]).filter(x=>x.horizon==='expiry'&&x.estimated_pnl!=null);
 const controls={};
 function select(name,values){const l=document.createElement('label'),s=document.createElement('select');l.textContent=name+' ';s.add(new Option('All',''));for(const v of [...new Set(values.filter(Boolean))].sort())s.add(new Option(v,v));l.append(s);box.append(l);controls[name]=s;}
 select('Source',rows.map(x=>x.source));select('Strategy',rows.map(x=>x.trade_type));select('Setup',rows.map(x=>x.setup));select('Market', ['Bullish','Bearish','Mixed','Unknown','Aligned','Countertrend']);select('Sector',['Bullish','Bearish','Transition','Unknown','Aligned']);
 const grades=[...new Set(rows.map(x=>x.grade||'Unknown'))].sort();const checks=grades.map(g=>{const l=document.createElement('label'),c=document.createElement('input');c.type='checkbox';c.checked=true;l.append(c,document.createTextNode(g));box.append(l);return [g,c];});
 function min(name){const l=document.createElement('label'),n=document.createElement('input');n.type='number';n.min='0';n.step='any';n.placeholder='Optional';l.textContent=name+' ';l.append(n);box.append(l);return n;}
 const score=min('Min score'),pop=min('Min POP'),rr=min('Min reward/risk');
 $('regime-run').onclick=()=>{
 const v=k=>controls[k].value,align=x=>x.trade_type==='PS'?'Bullish':x.trade_type==='CS'?'Bearish':x.trade_type==='IC'?'Mixed':'Unknown';
 const baseline=rows.filter(x=>(!v('Source')||x.source===v('Source'))&&(!v('Strategy')||x.trade_type===v('Strategy')));
 const filtered=baseline.filter(x=>{
 const m=x.regime?.market_daily||'Unknown',s=x.regime?.sector_daily||'Unknown',a=align(x);
 return (!v('Setup')||x.setup===v('Setup'))&&checks.some(([g,c])=>c.checked&&g===(x.grade||'Unknown'))&&(!v('Market')||(v('Market')==='Aligned'?a!=='Unknown'&&m===a:v('Market')==='Countertrend'?['Bullish','Bearish'].includes(a)&&['Bullish','Bearish'].includes(m)&&m!==a:m===v('Market')))&&(!v('Sector')||(v('Sector')==='Aligned'?a!=='Unknown'&&s===a:s===v('Sector')))&&(!score.value||x.score!=null&&x.score>=Number(score.value))&&(!pop.value||x.pop!=null&&x.pop>=Number(pop.value))&&(!rr.value||x.risk>0&&100*x.credit/x.risk>=Number(rr.value));
 });
 function stats(a){const gain=a.reduce((s,x)=>s+Math.max(0,x.estimated_pnl),0),loss=a.reduce((s,x)=>s-Math.min(0,x.estimated_pnl),0);return [a.length,a.length?100*a.filter(x=>x.option_win).length/a.length:null,gain-loss,a.length?(gain-loss)/a.length:null,loss?gain/loss:null,a.length?a.reduce((s,x)=>s+x.ror,0)/a.length:null];}
 comparison={config:{...Object.fromEntries(Object.entries(controls).map(([k,s])=>[k,s.value])),grades:checks.filter(x=>x[1].checked).map(x=>x[0]),score:score.value,pop:pop.value,rr:rr.value},baseline:stats(baseline),filtered:stats(filtered),alert_ids:filtered.map(x=>x.alert_id)};
 table('regime-results',['Sample','Trades','Win %','P&L $','Expectancy $','Profit factor','ROR %'],[['Baseline',...comparison.baseline],['Filtered',...comparison.filtered]].map(a=>a.map(x=>typeof x==='number'?Math.round(x*100)/100:x)));
 };
 $('regime-export').onclick=()=>{if(!comparison)return;const u=URL.createObjectURL(new Blob([JSON.stringify(comparison,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=u;a.download='regime-comparison.json';a.click();URL.revokeObjectURL(u);};
}
function renderAdvisorReport(p){
 const box=$('advisor-report');box.replaceChildren();
 const reports=p.advisor_report||[];
 const label=k=>sources[k]?.label||k;
 const headers=['Sample','Trades','P&L $','Expectancy $','Win %','Profit factor','Risk-weighted ROR %','Symbols','Entry dates'];
 const row=(n,x)=>[n,x.option_n,x.pnl,x.expectancy,x.option_win_pct,x.profit_factor,x.risk_weighted_ror,x.symbols,x.entry_dates];
 for(const [i,r] of reports.entries()){
 const panel=document.createElement('section');box.append(panel);
 const add=(tag,text)=>{const n=document.createElement(tag);n.textContent=text;panel.append(n);return n;};
 add('h3',label(r.source)+' / '+r.strategy);
 add('p','Eligible clean expiry outcomes: '+r.eligible+' / '+r.alerts+'; excluded '+r.excluded+'.');
 const d=add('div','');d.id='advisor-base-'+i;table(d.id,headers,[row('All eligible',r.baseline)]);
 const f=add('div','');f.id='advisor-findings-'+i;table(f.id,['Factor','Value',...headers.slice(1)],r.findings.slice(0,5).map(x=>[x.field,x.value,...row('',x).slice(1)]));
 if(!r.candidate){add('p','Action: collect more evidence / retain current rules. '+(r.reason||''));continue;}
 const c=r.candidate;
 add('h4',c.improved?'Candidate for further validation':'Do not promote: test criteria not met');
 add('p','Retain alerts where '+c.rule.map(x=>x.join(' ')).join(' AND ')+'; test starts '+r.split+'.');
 add('p','Estimated P&L change: $'+(c.pnl_delta??'—')+'. '+c.note);
 const m=add('div','');m.id='advisor-test-'+i;table(m.id,headers,[row('Test baseline',c.baseline),row('Test filtered',c.filtered)]);
 const b=add('button','View retained test alerts');b.onclick=()=>{const ids=new Set(c.alert_ids);table('candidate-evidence',['Alert','Symbol','Date','Grade','Setup','P&L $'],p.results.filter(x=>x.horizon==='expiry'&&ids.has(x.alert_id)).map(x=>[x.alert_id,x.symbol,x.alert_date,x.grade,x.setup,x.estimated_pnl]));$('candidate-evidence').scrollIntoView({block:'nearest'});};
 }
 if(!reports.length)box.textContent='No strategy reports. Run a fresh analysis with expiry selected.';
 $('advisor-export').onclick=()=>{const u=URL.createObjectURL(new Blob([JSON.stringify({run_id:p.run_id,config:p.config,reports},null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=u;a.download='scanner-advisor-report.json';a.click();URL.revokeObjectURL(u);};
}
function advisor(p){
 const box=$('advisor-actions');box.replaceChildren();
 const label=k=>sources[k]?.label||k;
 const unique=[...new Map((p.results||[]).map(x=>[x.alert_id,x])).values()];
 const coverage=['SPY','QQQ','IWM'].map(s=>{const a=unique.map(x=>x.regime?.benchmark_context?.[s]).filter(Boolean);return [s,a.filter(x=>x.daily!=='Unknown').length,unique.length,a.length?Math.min(...a.map(x=>x.bars||0)):null,a.find(x=>x.fetch_error)?.fetch_error||a.find(x=>x.reason)?.reason||'—'];});
 table('advisor-coverage',['Benchmark','Known alerts','Total alerts','Minimum prior bars','Coverage issue'],coverage);
 function note(t){const n=document.createElement('p');n.textContent=t;box.append(n);}
 if(p.analysis_version!==8)note('Rerun analysis with V8 to obtain full advisor reports.');
 renderAdvisorReport(p);
 const research=p.research||{};
 table('advisor-strikes',['Source','Strategy','Short strike distance','Trades','P&L 
 const unknown=unique.filter(x=>!x.regime?.market_daily||x.regime.market_daily==='Unknown').length;
 if(unknown)note('Priority: repair market coverage. '+unknown+' of '+unique.length+' alerts have unknown regime. Use Rebuild Historical Regimes & Run.');
 const rows=(p.improvements||[]).filter(x=>x.improved&&x.pnl_delta!=null);
 if(!rows.length)note('No candidate currently meets positive expectancy and improved total P&L on the later test sample. Do not change production based on these results; extend the date range.');
 for(const [i,c] of rows.entries()){
 note((i+1)+'. '+label(c.source)+' / '+c.strategy+': test retaining '+Object.entries(c.rule).map(([k,v])=>k+' = '+v).join(' AND ')+'. Estimated test P&L improvement $'+c.pnl_delta+'; expectancy $'+c.baseline.expectancy+' to $'+c.filtered.expectancy+'; retained '+c.retained_pct+'%; winners excluded '+c.wins_removed+', non-winners excluded '+c.nonwins_removed+'. Save candidate below for review; not a live setting.');
 }
 const grades=(p.advanced?.breakdown||[]).filter(x=>x.factor==='Grade × Strategy'&&x.horizon==='expiry'&&x.option_n>=10);
 for(const source of [...new Set(grades.map(x=>x.source))]){
 const a=grades.filter(x=>x.source===source);const bad=a.filter(x=>x.expectancy<0).sort((x,y)=>x.pnl-y.pnl)[0],good=a.filter(x=>x.expectancy>0).sort((x,y)=>y.expectancy-x.expectancy)[0];
 if(bad)note('Investigate '+label(source)+' '+bad.value+': estimated P&L $'+bad.pnl+' across '+bad.option_n+' trades. Check regime and scoring components before changing grades.');
 if(good)note('Promising descriptive scenario: '+good.value+' with expectancy $'+good.expectancy+' across '+good.option_n+' trades. Requires independent validation.');
 }
}
$('rebuild-regimes').onclick=guard(async()=>{const b=$('rebuild-regimes');b.disabled=true;try{await saveSettings();status('Fetching historical benchmark prices and rebuilding regimes…');render(await api('/run',{backfill:true}));await runs();tab('improvement');}finally{b.disabled=false;}});
function improvement(p){
 advisor(p);
 const a=p.advanced||{},rows=(a.breakdown||[]).filter(x=>x.horizon==='expiry'),label=k=>sources[k]?.label||k;
 const box=$('overview-breakdowns');box.replaceChildren();
 const headers=['Source','Group','Alerts','Options n','Win %','P&L $','Expectancy $','Profit factor','ROR %'];
 const values=x=>[label(x.source),x.value,x.n,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror];
 for(const [i,f] of ['Strategy','Grade','Setup','Market regime','Setup × Strategy','Grade × Strategy'].entries()){
 const h=document.createElement('h3'),d=document.createElement('div');h.textContent=f;d.id='overview-group-'+i;d.className='scroll';box.append(h,d);table(d.id,headers,rows.filter(x=>x.factor===f).map(values));
 }
 const rank=()=>table('scenario-ranking',headers,rows.filter(x=>x.factor==='Regime × Setup × Strategy × Grade'&&x.option_n>=Math.max(1,Number($('scenario-min').value)||10)).sort((a,b)=>b.expectancy-a.expectancy).map(values));
 $('scenario-min').oninput=rank;rank();
 const candidates=$('candidate-rules');candidates.replaceChildren();$('candidate-evidence').replaceChildren();
 if(!(p.improvements||[]).length)candidates.textContent='No candidate met training/test sample requirements. Try a longer date range; older runs need rerunning.';
 for(const [i,c] of (p.improvements||[]).entries()){
 const panel=document.createElement('section'),h=document.createElement('h3'),desc=document.createElement('p'),e=document.createElement('button'),save=document.createElement('button'),d=document.createElement('div');
 h.textContent=label(c.source)+' / '+c.strategy+' — '+(c.improved?'Positive test improvement':'Not validated');
 desc.textContent=Object.entries(c.rule).map(([k,v])=>k+' = '+v).join(' AND ')+' | Test begins '+c.split+' | '+c.note;
 e.textContent='View supporting alerts';save.textContent='Save candidate version';save.disabled=!p.run_id;d.id='candidate-metrics-'+i;
 panel.append(h,desc,d,e,save);candidates.append(panel);
 table(d.id,['Sample','Trades','Win %','P&L $','Expectancy $','Profit factor','ROR %'],[['Baseline',c.baseline],['Filtered',c.filtered]].map(([n,x])=>[n,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror]));
 e.onclick=()=>{const ids=new Set(c.alert_ids);table('candidate-evidence',['Alert','Symbol','Date','Grade','Setup','Market','P&L $'],p.results.filter(x=>x.horizon==='expiry'&&ids.has(x.alert_id)).map(x=>[x.alert_id,x.symbol,x.alert_date,x.grade,x.setup,x.regime?.market_daily,x.estimated_pnl]));$('candidate-evidence').scrollIntoView({block:'nearest'});};
 save.onclick=guard(async()=>{await api('/versions',{run_id:p.run_id,index:i});status('Candidate saved as draft. No production changes.');});
 }
}
async function loadVersions(){
 const rows=await api('/versions'),box=$('versions-list');box.replaceChildren();
 for(const r of rows){const d=document.createElement('section'),h=document.createElement('h3'),p=document.createElement('p'),sel=document.createElement('select'),b=document.createElement('button');h.textContent=(sources[r.candidate.source]?.label||r.candidate.source)+' / '+r.candidate.strategy+' · '+r.created_at;p.textContent=JSON.stringify(r.candidate.rule)+' | Test expectancy '+r.candidate.filtered.expectancy+' vs '+r.candidate.baseline.expectancy;for(const x of ['draft','reviewed','archived'])sel.add(new Option(x,x));sel.value=r.status;b.textContent='Save review status';b.onclick=guard(async()=>{await api('/versions/'+encodeURIComponent(r.id)+'/status',{status:sel.value});status('Review status saved. No production changes.');});d.append(h,p,sel,b);box.append(d);}
 if(!rows.length)box.textContent='No saved candidates yet.';
}
$('versions-refresh').onclick=guard(loadVersions);
function advanced(p){
 improvement(p);
 regimeControls(p);
 const a=p.advanced||{}, label=k=>sources[k]?.label||k;
 const b=a.breakdown||[], f=$('diag-factor'),h=$('diag-horizon');
 f.replaceChildren(...[...new Set(b.map(x=>x.factor))].map(x=>new Option(x,x)));
 h.replaceChildren(...[...new Set(b.map(x=>x.horizon))].map(x=>new Option(x,x)));if([...h.options].some(o=>o.value==='expiry'))h.value='expiry';
 const draw=()=>table('diag-breakdown',['Source','Factor','Range','Horizon','Alerts','Evaluated','Direction n','Direction win %','Options n','Option win %','P&L $','Expectancy $','Profit factor','ROR %'],b.filter(x=>x.factor===f.value&&x.horizon===h.value).map(x=>[label(x.source),x.factor,x.value,x.horizon,x.n,x.evaluated,x.direction_n,x.direction_win_pct,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror]));
 f.onchange=h.onchange=draw;draw();
 table('diag-cohort',['Source','Horizon','Matched alerts','Directional win %'],(a.cohorts||[]).map(x=>[label(x.source),x.horizon,x.n,x.direction_win_pct]));
 $('diag-quality').textContent=JSON.stringify({unique_alerts:a.unique_alerts,missing_or_warning_records:a.quality,recorded_factor_coverage:a.coverage},null,2);
 table('diag-experiments',['Source','Factor','Rule','Train n','Test n','Retained n','Baseline expectancy $','Filtered expectancy $','Baseline P&L $','Filtered P&L $','Baseline win %','Filtered win %','Improved'],(a.experiments||[]).map(x=>[label(x.source),x.factor,x.operator+' '+x.threshold,x.train_n,x.test_n,x.filtered_n,x.baseline.expectancy,x.filtered.expectancy,x.baseline.pnl,x.filtered.pnl,x.baseline.option_win_pct,x.filtered.option_win_pct,x.improved?'Yes':'No']));
 $('diag-notes').textContent=(p.summary||[]).filter(x=>x.horizon==='expiry'&&x.option_n).map(x=>label(x.source)+': '+(x.estimated_pnl<0?'Negative estimated expiry expectancy. Review strategy/DTE breakdown and data quality.':'Nonnegative estimated expiry expectancy; validate on unseen periods.')).join(String.fromCharCode(10))||'No eligible expiry outcomes.';
 if(!p.advanced)$('diag-notes').textContent='Older saved run: rerun analysis to populate diagnostics.';
}
function render(p){result=p;advanced(p);const label=k=>sources[k]?.label||k;table('summary',['Source','Horizon','Alerts','Evaluated','Directional n','Directional win %','Options n','Options win %','Estimated P&L $','Profit factor','Avg ROR %'],p.summary.map(x=>[label(x.source),x.horizon,x.alerts,x.evaluated,x.direction_n,x.direction_win_pct,x.option_n,x.option_win_pct,x.estimated_pnl,x.profit_factor,x.avg_ror]));table('results',['Alert','Source','Symbol','Date','Horizon','Direction','Score','POP','Entry','Entry source','Target','Close','Return %','MFE %','MAE %','Est P&L $','Status','Reason'],p.results.map(x=>[x.alert_id,label(x.source),x.symbol,x.alert_date,x.horizon,x.direction,x.score,x.pop,x.entry,x.entry_source,x.target,x.close,x.return_pct,x.mfe,x.mae,x.estimated_pnl,x.status,x.reason]));table('suggestions',['Source','Horizon','Min score','Train n','Test n','Filtered n','Baseline win %','Filtered win %','Note'],p.optimization.map(x=>[label(x.source),x.horizon,x.suggested_min_score,x.train_n,x.test_n,x.filtered_test_n,x.baseline_test_win_pct,x.filtered_test_win_pct,x.note]));const bands=new Map();for(const x of p.results){for(const f of ['score','pop']){if(x[f]==null||!Number.isFinite(Number(x[f])))continue;const metric=x.horizon==='expiry'?'option_win':'direction_win';if(!(metric in x))continue;const low=Math.floor(Number(x[f])/10)*10,k=JSON.stringify([label(x.source),x.horizon,f,low]);const a=bands.get(k)||[0,0];a[0]++;a[1]+=Number(x[metric]);bands.set(k,a);}}table('bands',['Source','Horizon','Factor','Band lower bound','n','Win %'],[...bands].map(([k,v])=>[...JSON.parse(k),v[0],(100*v[1]/v[0]).toFixed(1)]));const d=p.diagnostics||{};status('Analysis loaded: '+p.results.length+' alert/horizon records. '+(d.message||'')+(d.total_alerts==null?'':' | Database alerts: '+d.total_alerts+' | Selected source alerts: '+d.source_matched+' | Date matches: '+d.date_matched+' | Matched: '+d.matched_alerts+' | Evaluated: '+(d.evaluated||0)+' | Pending: '+(d.pending||0)+' | Missing: '+(d.missing||0)));}
async function runs(){const p=await api('/runs');$('runs').replaceChildren(new Option('Select saved run',''));for(const r of p)$('runs').add(new Option(r.created_at,r.id));}
$('run').onclick=$('save-run').onclick=guard(async()=>{$('run').disabled=$('save-run').disabled=true;try{await saveSettings();status('Evaluating current tracking configuration…');render(await api('/run',{}));await runs();tab('overview');}finally{$('run').disabled=$('save-run').disabled=false;}});
$('refresh').onclick=guard(runs);$('runs').onchange=guard(async()=>{if($('runs').value){render(await api('/runs/'+encodeURIComponent($('runs').value)));tab('overview');}});
$('export').onclick=()=>{if(!result)return;const u=URL.createObjectURL(new Blob([JSON.stringify(result,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=u;a.download='alert-intelligence.json';a.click();URL.revokeObjectURL(u);};
guard(async()=>{await load();$('save-state').textContent='Saved configuration loaded';await runs();})()
})();,'Expectancy 
 const unknown=unique.filter(x=>!x.regime?.market_daily||x.regime.market_daily==='Unknown').length;
 if(unknown)note('Priority: repair market coverage. '+unknown+' of '+unique.length+' alerts have unknown regime. Use Rebuild Historical Regimes & Run.');
 const rows=(p.improvements||[]).filter(x=>x.improved&&x.pnl_delta!=null);
 if(!rows.length)note('No candidate currently meets positive expectancy and improved total P&L on the later test sample. Do not change production based on these results; extend the date range.');
 for(const [i,c] of rows.entries()){
 note((i+1)+'. '+label(c.source)+' / '+c.strategy+': test retaining '+Object.entries(c.rule).map(([k,v])=>k+' = '+v).join(' AND ')+'. Estimated test P&L improvement $'+c.pnl_delta+'; expectancy $'+c.baseline.expectancy+' to $'+c.filtered.expectancy+'; retained '+c.retained_pct+'%; winners excluded '+c.wins_removed+', non-winners excluded '+c.nonwins_removed+'. Save candidate below for review; not a live setting.');
 }
 const grades=(p.advanced?.breakdown||[]).filter(x=>x.factor==='Grade × Strategy'&&x.horizon==='expiry'&&x.option_n>=10);
 for(const source of [...new Set(grades.map(x=>x.source))]){
 const a=grades.filter(x=>x.source===source);const bad=a.filter(x=>x.expectancy<0).sort((x,y)=>x.pnl-y.pnl)[0],good=a.filter(x=>x.expectancy>0).sort((x,y)=>y.expectancy-x.expectancy)[0];
 if(bad)note('Investigate '+label(source)+' '+bad.value+': estimated P&L $'+bad.pnl+' across '+bad.option_n+' trades. Check regime and scoring components before changing grades.');
 if(good)note('Promising descriptive scenario: '+good.value+' with expectancy $'+good.expectancy+' across '+good.option_n+' trades. Requires independent validation.');
 }
}
$('rebuild-regimes').onclick=guard(async()=>{const b=$('rebuild-regimes');b.disabled=true;try{await saveSettings();status('Fetching historical benchmark prices and rebuilding regimes…');render(await api('/run',{backfill:true}));await runs();tab('improvement');}finally{b.disabled=false;}});
function improvement(p){
 advisor(p);
 const a=p.advanced||{},rows=(a.breakdown||[]).filter(x=>x.horizon==='expiry'),label=k=>sources[k]?.label||k;
 const box=$('overview-breakdowns');box.replaceChildren();
 const headers=['Source','Group','Alerts','Options n','Win %','P&L $','Expectancy $','Profit factor','ROR %'];
 const values=x=>[label(x.source),x.value,x.n,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror];
 for(const [i,f] of ['Strategy','Grade','Setup','Market regime','Setup × Strategy','Grade × Strategy'].entries()){
 const h=document.createElement('h3'),d=document.createElement('div');h.textContent=f;d.id='overview-group-'+i;d.className='scroll';box.append(h,d);table(d.id,headers,rows.filter(x=>x.factor===f).map(values));
 }
 const rank=()=>table('scenario-ranking',headers,rows.filter(x=>x.factor==='Regime × Setup × Strategy × Grade'&&x.option_n>=Math.max(1,Number($('scenario-min').value)||10)).sort((a,b)=>b.expectancy-a.expectancy).map(values));
 $('scenario-min').oninput=rank;rank();
 const candidates=$('candidate-rules');candidates.replaceChildren();$('candidate-evidence').replaceChildren();
 if(!(p.improvements||[]).length)candidates.textContent='No candidate met training/test sample requirements. Try a longer date range; older runs need rerunning.';
 for(const [i,c] of (p.improvements||[]).entries()){
 const panel=document.createElement('section'),h=document.createElement('h3'),desc=document.createElement('p'),e=document.createElement('button'),save=document.createElement('button'),d=document.createElement('div');
 h.textContent=label(c.source)+' / '+c.strategy+' — '+(c.improved?'Positive test improvement':'Not validated');
 desc.textContent=Object.entries(c.rule).map(([k,v])=>k+' = '+v).join(' AND ')+' | Test begins '+c.split+' | '+c.note;
 e.textContent='View supporting alerts';save.textContent='Save candidate version';save.disabled=!p.run_id;d.id='candidate-metrics-'+i;
 panel.append(h,desc,d,e,save);candidates.append(panel);
 table(d.id,['Sample','Trades','Win %','P&L $','Expectancy $','Profit factor','ROR %'],[['Baseline',c.baseline],['Filtered',c.filtered]].map(([n,x])=>[n,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror]));
 e.onclick=()=>{const ids=new Set(c.alert_ids);table('candidate-evidence',['Alert','Symbol','Date','Grade','Setup','Market','P&L $'],p.results.filter(x=>x.horizon==='expiry'&&ids.has(x.alert_id)).map(x=>[x.alert_id,x.symbol,x.alert_date,x.grade,x.setup,x.regime?.market_daily,x.estimated_pnl]));$('candidate-evidence').scrollIntoView({block:'nearest'});};
 save.onclick=guard(async()=>{await api('/versions',{run_id:p.run_id,index:i});status('Candidate saved as draft. No production changes.');});
 }
}
async function loadVersions(){
 const rows=await api('/versions'),box=$('versions-list');box.replaceChildren();
 for(const r of rows){const d=document.createElement('section'),h=document.createElement('h3'),p=document.createElement('p'),sel=document.createElement('select'),b=document.createElement('button');h.textContent=(sources[r.candidate.source]?.label||r.candidate.source)+' / '+r.candidate.strategy+' · '+r.created_at;p.textContent=JSON.stringify(r.candidate.rule)+' | Test expectancy '+r.candidate.filtered.expectancy+' vs '+r.candidate.baseline.expectancy;for(const x of ['draft','reviewed','archived'])sel.add(new Option(x,x));sel.value=r.status;b.textContent='Save review status';b.onclick=guard(async()=>{await api('/versions/'+encodeURIComponent(r.id)+'/status',{status:sel.value});status('Review status saved. No production changes.');});d.append(h,p,sel,b);box.append(d);}
 if(!rows.length)box.textContent='No saved candidates yet.';
}
$('versions-refresh').onclick=guard(loadVersions);
function advanced(p){
 improvement(p);
 regimeControls(p);
 const a=p.advanced||{}, label=k=>sources[k]?.label||k;
 const b=a.breakdown||[], f=$('diag-factor'),h=$('diag-horizon');
 f.replaceChildren(...[...new Set(b.map(x=>x.factor))].map(x=>new Option(x,x)));
 h.replaceChildren(...[...new Set(b.map(x=>x.horizon))].map(x=>new Option(x,x)));if([...h.options].some(o=>o.value==='expiry'))h.value='expiry';
 const draw=()=>table('diag-breakdown',['Source','Factor','Range','Horizon','Alerts','Evaluated','Direction n','Direction win %','Options n','Option win %','P&L $','Expectancy $','Profit factor','ROR %'],b.filter(x=>x.factor===f.value&&x.horizon===h.value).map(x=>[label(x.source),x.factor,x.value,x.horizon,x.n,x.evaluated,x.direction_n,x.direction_win_pct,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror]));
 f.onchange=h.onchange=draw;draw();
 table('diag-cohort',['Source','Horizon','Matched alerts','Directional win %'],(a.cohorts||[]).map(x=>[label(x.source),x.horizon,x.n,x.direction_win_pct]));
 $('diag-quality').textContent=JSON.stringify({unique_alerts:a.unique_alerts,missing_or_warning_records:a.quality,recorded_factor_coverage:a.coverage},null,2);
 table('diag-experiments',['Source','Factor','Rule','Train n','Test n','Retained n','Baseline expectancy $','Filtered expectancy $','Baseline P&L $','Filtered P&L $','Baseline win %','Filtered win %','Improved'],(a.experiments||[]).map(x=>[label(x.source),x.factor,x.operator+' '+x.threshold,x.train_n,x.test_n,x.filtered_n,x.baseline.expectancy,x.filtered.expectancy,x.baseline.pnl,x.filtered.pnl,x.baseline.option_win_pct,x.filtered.option_win_pct,x.improved?'Yes':'No']));
 $('diag-notes').textContent=(p.summary||[]).filter(x=>x.horizon==='expiry'&&x.option_n).map(x=>label(x.source)+': '+(x.estimated_pnl<0?'Negative estimated expiry expectancy. Review strategy/DTE breakdown and data quality.':'Nonnegative estimated expiry expectancy; validate on unseen periods.')).join(String.fromCharCode(10))||'No eligible expiry outcomes.';
 if(!p.advanced)$('diag-notes').textContent='Older saved run: rerun analysis to populate diagnostics.';
}
function render(p){result=p;advanced(p);const label=k=>sources[k]?.label||k;table('summary',['Source','Horizon','Alerts','Evaluated','Directional n','Directional win %','Options n','Options win %','Estimated P&L $','Profit factor','Avg ROR %'],p.summary.map(x=>[label(x.source),x.horizon,x.alerts,x.evaluated,x.direction_n,x.direction_win_pct,x.option_n,x.option_win_pct,x.estimated_pnl,x.profit_factor,x.avg_ror]));table('results',['Alert','Source','Symbol','Date','Horizon','Direction','Score','POP','Entry','Entry source','Target','Close','Return %','MFE %','MAE %','Est P&L $','Status','Reason'],p.results.map(x=>[x.alert_id,label(x.source),x.symbol,x.alert_date,x.horizon,x.direction,x.score,x.pop,x.entry,x.entry_source,x.target,x.close,x.return_pct,x.mfe,x.mae,x.estimated_pnl,x.status,x.reason]));table('suggestions',['Source','Horizon','Min score','Train n','Test n','Filtered n','Baseline win %','Filtered win %','Note'],p.optimization.map(x=>[label(x.source),x.horizon,x.suggested_min_score,x.train_n,x.test_n,x.filtered_test_n,x.baseline_test_win_pct,x.filtered_test_win_pct,x.note]));const bands=new Map();for(const x of p.results){for(const f of ['score','pop']){if(x[f]==null||!Number.isFinite(Number(x[f])))continue;const metric=x.horizon==='expiry'?'option_win':'direction_win';if(!(metric in x))continue;const low=Math.floor(Number(x[f])/10)*10,k=JSON.stringify([label(x.source),x.horizon,f,low]);const a=bands.get(k)||[0,0];a[0]++;a[1]+=Number(x[metric]);bands.set(k,a);}}table('bands',['Source','Horizon','Factor','Band lower bound','n','Win %'],[...bands].map(([k,v])=>[...JSON.parse(k),v[0],(100*v[1]/v[0]).toFixed(1)]));const d=p.diagnostics||{};status('Analysis loaded: '+p.results.length+' alert/horizon records. '+(d.message||'')+(d.total_alerts==null?'':' | Database alerts: '+d.total_alerts+' | Selected source alerts: '+d.source_matched+' | Date matches: '+d.date_matched+' | Matched: '+d.matched_alerts+' | Evaluated: '+(d.evaluated||0)+' | Pending: '+(d.pending||0)+' | Missing: '+(d.missing||0)));}
async function runs(){const p=await api('/runs');$('runs').replaceChildren(new Option('Select saved run',''));for(const r of p)$('runs').add(new Option(r.created_at,r.id));}
$('run').onclick=$('save-run').onclick=guard(async()=>{$('run').disabled=$('save-run').disabled=true;try{await saveSettings();status('Evaluating current tracking configuration…');render(await api('/run',{}));await runs();tab('overview');}finally{$('run').disabled=$('save-run').disabled=false;}});
$('refresh').onclick=guard(runs);$('runs').onchange=guard(async()=>{if($('runs').value){render(await api('/runs/'+encodeURIComponent($('runs').value)));tab('overview');}});
$('export').onclick=()=>{if(!result)return;const u=URL.createObjectURL(new Blob([JSON.stringify(result,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=u;a.download='alert-intelligence.json';a.click();URL.revokeObjectURL(u);};
guard(async()=>{await load();$('save-state').textContent='Saved configuration loaded';await runs();})()
})();,'Profit factor','ROR %'],(research.strike_distance||[]).map(x=>[label(x.source),x.strategy,x.distance,x.option_n,x.pnl,x.expectancy,x.profit_factor,x.risk_weighted_ror]));
 table('advisor-risk',['Source','Peak reserved risk 
 const unknown=unique.filter(x=>!x.regime?.market_daily||x.regime.market_daily==='Unknown').length;
 if(unknown)note('Priority: repair market coverage. '+unknown+' of '+unique.length+' alerts have unknown regime. Use Rebuild Historical Regimes & Run.');
 const rows=(p.improvements||[]).filter(x=>x.improved&&x.pnl_delta!=null);
 if(!rows.length)note('No candidate currently meets positive expectancy and improved total P&L on the later test sample. Do not change production based on these results; extend the date range.');
 for(const [i,c] of rows.entries()){
 note((i+1)+'. '+label(c.source)+' / '+c.strategy+': test retaining '+Object.entries(c.rule).map(([k,v])=>k+' = '+v).join(' AND ')+'. Estimated test P&L improvement $'+c.pnl_delta+'; expectancy $'+c.baseline.expectancy+' to $'+c.filtered.expectancy+'; retained '+c.retained_pct+'%; winners excluded '+c.wins_removed+', non-winners excluded '+c.nonwins_removed+'. Save candidate below for review; not a live setting.');
 }
 const grades=(p.advanced?.breakdown||[]).filter(x=>x.factor==='Grade × Strategy'&&x.horizon==='expiry'&&x.option_n>=10);
 for(const source of [...new Set(grades.map(x=>x.source))]){
 const a=grades.filter(x=>x.source===source);const bad=a.filter(x=>x.expectancy<0).sort((x,y)=>x.pnl-y.pnl)[0],good=a.filter(x=>x.expectancy>0).sort((x,y)=>y.expectancy-x.expectancy)[0];
 if(bad)note('Investigate '+label(source)+' '+bad.value+': estimated P&L $'+bad.pnl+' across '+bad.option_n+' trades. Check regime and scoring components before changing grades.');
 if(good)note('Promising descriptive scenario: '+good.value+' with expectancy $'+good.expectancy+' across '+good.option_n+' trades. Requires independent validation.');
 }
}
$('rebuild-regimes').onclick=guard(async()=>{const b=$('rebuild-regimes');b.disabled=true;try{await saveSettings();status('Fetching historical benchmark prices and rebuilding regimes…');render(await api('/run',{backfill:true}));await runs();tab('improvement');}finally{b.disabled=false;}});
function improvement(p){
 advisor(p);
 const a=p.advanced||{},rows=(a.breakdown||[]).filter(x=>x.horizon==='expiry'),label=k=>sources[k]?.label||k;
 const box=$('overview-breakdowns');box.replaceChildren();
 const headers=['Source','Group','Alerts','Options n','Win %','P&L $','Expectancy $','Profit factor','ROR %'];
 const values=x=>[label(x.source),x.value,x.n,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror];
 for(const [i,f] of ['Strategy','Grade','Setup','Market regime','Setup × Strategy','Grade × Strategy'].entries()){
 const h=document.createElement('h3'),d=document.createElement('div');h.textContent=f;d.id='overview-group-'+i;d.className='scroll';box.append(h,d);table(d.id,headers,rows.filter(x=>x.factor===f).map(values));
 }
 const rank=()=>table('scenario-ranking',headers,rows.filter(x=>x.factor==='Regime × Setup × Strategy × Grade'&&x.option_n>=Math.max(1,Number($('scenario-min').value)||10)).sort((a,b)=>b.expectancy-a.expectancy).map(values));
 $('scenario-min').oninput=rank;rank();
 const candidates=$('candidate-rules');candidates.replaceChildren();$('candidate-evidence').replaceChildren();
 if(!(p.improvements||[]).length)candidates.textContent='No candidate met training/test sample requirements. Try a longer date range; older runs need rerunning.';
 for(const [i,c] of (p.improvements||[]).entries()){
 const panel=document.createElement('section'),h=document.createElement('h3'),desc=document.createElement('p'),e=document.createElement('button'),save=document.createElement('button'),d=document.createElement('div');
 h.textContent=label(c.source)+' / '+c.strategy+' — '+(c.improved?'Positive test improvement':'Not validated');
 desc.textContent=Object.entries(c.rule).map(([k,v])=>k+' = '+v).join(' AND ')+' | Test begins '+c.split+' | '+c.note;
 e.textContent='View supporting alerts';save.textContent='Save candidate version';save.disabled=!p.run_id;d.id='candidate-metrics-'+i;
 panel.append(h,desc,d,e,save);candidates.append(panel);
 table(d.id,['Sample','Trades','Win %','P&L $','Expectancy $','Profit factor','ROR %'],[['Baseline',c.baseline],['Filtered',c.filtered]].map(([n,x])=>[n,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror]));
 e.onclick=()=>{const ids=new Set(c.alert_ids);table('candidate-evidence',['Alert','Symbol','Date','Grade','Setup','Market','P&L $'],p.results.filter(x=>x.horizon==='expiry'&&ids.has(x.alert_id)).map(x=>[x.alert_id,x.symbol,x.alert_date,x.grade,x.setup,x.regime?.market_daily,x.estimated_pnl]));$('candidate-evidence').scrollIntoView({block:'nearest'});};
 save.onclick=guard(async()=>{await api('/versions',{run_id:p.run_id,index:i});status('Candidate saved as draft. No production changes.');});
 }
}
async function loadVersions(){
 const rows=await api('/versions'),box=$('versions-list');box.replaceChildren();
 for(const r of rows){const d=document.createElement('section'),h=document.createElement('h3'),p=document.createElement('p'),sel=document.createElement('select'),b=document.createElement('button');h.textContent=(sources[r.candidate.source]?.label||r.candidate.source)+' / '+r.candidate.strategy+' · '+r.created_at;p.textContent=JSON.stringify(r.candidate.rule)+' | Test expectancy '+r.candidate.filtered.expectancy+' vs '+r.candidate.baseline.expectancy;for(const x of ['draft','reviewed','archived'])sel.add(new Option(x,x));sel.value=r.status;b.textContent='Save review status';b.onclick=guard(async()=>{await api('/versions/'+encodeURIComponent(r.id)+'/status',{status:sel.value});status('Review status saved. No production changes.');});d.append(h,p,sel,b);box.append(d);}
 if(!rows.length)box.textContent='No saved candidates yet.';
}
$('versions-refresh').onclick=guard(loadVersions);
function advanced(p){
 improvement(p);
 regimeControls(p);
 const a=p.advanced||{}, label=k=>sources[k]?.label||k;
 const b=a.breakdown||[], f=$('diag-factor'),h=$('diag-horizon');
 f.replaceChildren(...[...new Set(b.map(x=>x.factor))].map(x=>new Option(x,x)));
 h.replaceChildren(...[...new Set(b.map(x=>x.horizon))].map(x=>new Option(x,x)));if([...h.options].some(o=>o.value==='expiry'))h.value='expiry';
 const draw=()=>table('diag-breakdown',['Source','Factor','Range','Horizon','Alerts','Evaluated','Direction n','Direction win %','Options n','Option win %','P&L $','Expectancy $','Profit factor','ROR %'],b.filter(x=>x.factor===f.value&&x.horizon===h.value).map(x=>[label(x.source),x.factor,x.value,x.horizon,x.n,x.evaluated,x.direction_n,x.direction_win_pct,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror]));
 f.onchange=h.onchange=draw;draw();
 table('diag-cohort',['Source','Horizon','Matched alerts','Directional win %'],(a.cohorts||[]).map(x=>[label(x.source),x.horizon,x.n,x.direction_win_pct]));
 $('diag-quality').textContent=JSON.stringify({unique_alerts:a.unique_alerts,missing_or_warning_records:a.quality,recorded_factor_coverage:a.coverage},null,2);
 table('diag-experiments',['Source','Factor','Rule','Train n','Test n','Retained n','Baseline expectancy $','Filtered expectancy $','Baseline P&L $','Filtered P&L $','Baseline win %','Filtered win %','Improved'],(a.experiments||[]).map(x=>[label(x.source),x.factor,x.operator+' '+x.threshold,x.train_n,x.test_n,x.filtered_n,x.baseline.expectancy,x.filtered.expectancy,x.baseline.pnl,x.filtered.pnl,x.baseline.option_win_pct,x.filtered.option_win_pct,x.improved?'Yes':'No']));
 $('diag-notes').textContent=(p.summary||[]).filter(x=>x.horizon==='expiry'&&x.option_n).map(x=>label(x.source)+': '+(x.estimated_pnl<0?'Negative estimated expiry expectancy. Review strategy/DTE breakdown and data quality.':'Nonnegative estimated expiry expectancy; validate on unseen periods.')).join(String.fromCharCode(10))||'No eligible expiry outcomes.';
 if(!p.advanced)$('diag-notes').textContent='Older saved run: rerun analysis to populate diagnostics.';
}
function render(p){result=p;advanced(p);const label=k=>sources[k]?.label||k;table('summary',['Source','Horizon','Alerts','Evaluated','Directional n','Directional win %','Options n','Options win %','Estimated P&L $','Profit factor','Avg ROR %'],p.summary.map(x=>[label(x.source),x.horizon,x.alerts,x.evaluated,x.direction_n,x.direction_win_pct,x.option_n,x.option_win_pct,x.estimated_pnl,x.profit_factor,x.avg_ror]));table('results',['Alert','Source','Symbol','Date','Horizon','Direction','Score','POP','Entry','Entry source','Target','Close','Return %','MFE %','MAE %','Est P&L $','Status','Reason'],p.results.map(x=>[x.alert_id,label(x.source),x.symbol,x.alert_date,x.horizon,x.direction,x.score,x.pop,x.entry,x.entry_source,x.target,x.close,x.return_pct,x.mfe,x.mae,x.estimated_pnl,x.status,x.reason]));table('suggestions',['Source','Horizon','Min score','Train n','Test n','Filtered n','Baseline win %','Filtered win %','Note'],p.optimization.map(x=>[label(x.source),x.horizon,x.suggested_min_score,x.train_n,x.test_n,x.filtered_test_n,x.baseline_test_win_pct,x.filtered_test_win_pct,x.note]));const bands=new Map();for(const x of p.results){for(const f of ['score','pop']){if(x[f]==null||!Number.isFinite(Number(x[f])))continue;const metric=x.horizon==='expiry'?'option_win':'direction_win';if(!(metric in x))continue;const low=Math.floor(Number(x[f])/10)*10,k=JSON.stringify([label(x.source),x.horizon,f,low]);const a=bands.get(k)||[0,0];a[0]++;a[1]+=Number(x[metric]);bands.set(k,a);}}table('bands',['Source','Horizon','Factor','Band lower bound','n','Win %'],[...bands].map(([k,v])=>[...JSON.parse(k),v[0],(100*v[1]/v[0]).toFixed(1)]));const d=p.diagnostics||{};status('Analysis loaded: '+p.results.length+' alert/horizon records. '+(d.message||'')+(d.total_alerts==null?'':' | Database alerts: '+d.total_alerts+' | Selected source alerts: '+d.source_matched+' | Date matches: '+d.date_matched+' | Matched: '+d.matched_alerts+' | Evaluated: '+(d.evaluated||0)+' | Pending: '+(d.pending||0)+' | Missing: '+(d.missing||0)));}
async function runs(){const p=await api('/runs');$('runs').replaceChildren(new Option('Select saved run',''));for(const r of p)$('runs').add(new Option(r.created_at,r.id));}
$('run').onclick=$('save-run').onclick=guard(async()=>{$('run').disabled=$('save-run').disabled=true;try{await saveSettings();status('Evaluating current tracking configuration…');render(await api('/run',{}));await runs();tab('overview');}finally{$('run').disabled=$('save-run').disabled=false;}});
$('refresh').onclick=guard(runs);$('runs').onchange=guard(async()=>{if($('runs').value){render(await api('/runs/'+encodeURIComponent($('runs').value)));tab('overview');}});
$('export').onclick=()=>{if(!result)return;const u=URL.createObjectURL(new Blob([JSON.stringify(result,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=u;a.download='alert-intelligence.json';a.click();URL.revokeObjectURL(u);};
guard(async()=>{await load();$('save-state').textContent='Saved configuration loaded';await runs();})()
})();,'Settlement-only drawdown 
 const unknown=unique.filter(x=>!x.regime?.market_daily||x.regime.market_daily==='Unknown').length;
 if(unknown)note('Priority: repair market coverage. '+unknown+' of '+unique.length+' alerts have unknown regime. Use Rebuild Historical Regimes & Run.');
 const rows=(p.improvements||[]).filter(x=>x.improved&&x.pnl_delta!=null);
 if(!rows.length)note('No candidate currently meets positive expectancy and improved total P&L on the later test sample. Do not change production based on these results; extend the date range.');
 for(const [i,c] of rows.entries()){
 note((i+1)+'. '+label(c.source)+' / '+c.strategy+': test retaining '+Object.entries(c.rule).map(([k,v])=>k+' = '+v).join(' AND ')+'. Estimated test P&L improvement $'+c.pnl_delta+'; expectancy $'+c.baseline.expectancy+' to $'+c.filtered.expectancy+'; retained '+c.retained_pct+'%; winners excluded '+c.wins_removed+', non-winners excluded '+c.nonwins_removed+'. Save candidate below for review; not a live setting.');
 }
 const grades=(p.advanced?.breakdown||[]).filter(x=>x.factor==='Grade × Strategy'&&x.horizon==='expiry'&&x.option_n>=10);
 for(const source of [...new Set(grades.map(x=>x.source))]){
 const a=grades.filter(x=>x.source===source);const bad=a.filter(x=>x.expectancy<0).sort((x,y)=>x.pnl-y.pnl)[0],good=a.filter(x=>x.expectancy>0).sort((x,y)=>y.expectancy-x.expectancy)[0];
 if(bad)note('Investigate '+label(source)+' '+bad.value+': estimated P&L $'+bad.pnl+' across '+bad.option_n+' trades. Check regime and scoring components before changing grades.');
 if(good)note('Promising descriptive scenario: '+good.value+' with expectancy $'+good.expectancy+' across '+good.option_n+' trades. Requires independent validation.');
 }
}
$('rebuild-regimes').onclick=guard(async()=>{const b=$('rebuild-regimes');b.disabled=true;try{await saveSettings();status('Fetching historical benchmark prices and rebuilding regimes…');render(await api('/run',{backfill:true}));await runs();tab('improvement');}finally{b.disabled=false;}});
function improvement(p){
 advisor(p);
 const a=p.advanced||{},rows=(a.breakdown||[]).filter(x=>x.horizon==='expiry'),label=k=>sources[k]?.label||k;
 const box=$('overview-breakdowns');box.replaceChildren();
 const headers=['Source','Group','Alerts','Options n','Win %','P&L $','Expectancy $','Profit factor','ROR %'];
 const values=x=>[label(x.source),x.value,x.n,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror];
 for(const [i,f] of ['Strategy','Grade','Setup','Market regime','Setup × Strategy','Grade × Strategy'].entries()){
 const h=document.createElement('h3'),d=document.createElement('div');h.textContent=f;d.id='overview-group-'+i;d.className='scroll';box.append(h,d);table(d.id,headers,rows.filter(x=>x.factor===f).map(values));
 }
 const rank=()=>table('scenario-ranking',headers,rows.filter(x=>x.factor==='Regime × Setup × Strategy × Grade'&&x.option_n>=Math.max(1,Number($('scenario-min').value)||10)).sort((a,b)=>b.expectancy-a.expectancy).map(values));
 $('scenario-min').oninput=rank;rank();
 const candidates=$('candidate-rules');candidates.replaceChildren();$('candidate-evidence').replaceChildren();
 if(!(p.improvements||[]).length)candidates.textContent='No candidate met training/test sample requirements. Try a longer date range; older runs need rerunning.';
 for(const [i,c] of (p.improvements||[]).entries()){
 const panel=document.createElement('section'),h=document.createElement('h3'),desc=document.createElement('p'),e=document.createElement('button'),save=document.createElement('button'),d=document.createElement('div');
 h.textContent=label(c.source)+' / '+c.strategy+' — '+(c.improved?'Positive test improvement':'Not validated');
 desc.textContent=Object.entries(c.rule).map(([k,v])=>k+' = '+v).join(' AND ')+' | Test begins '+c.split+' | '+c.note;
 e.textContent='View supporting alerts';save.textContent='Save candidate version';save.disabled=!p.run_id;d.id='candidate-metrics-'+i;
 panel.append(h,desc,d,e,save);candidates.append(panel);
 table(d.id,['Sample','Trades','Win %','P&L $','Expectancy $','Profit factor','ROR %'],[['Baseline',c.baseline],['Filtered',c.filtered]].map(([n,x])=>[n,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror]));
 e.onclick=()=>{const ids=new Set(c.alert_ids);table('candidate-evidence',['Alert','Symbol','Date','Grade','Setup','Market','P&L $'],p.results.filter(x=>x.horizon==='expiry'&&ids.has(x.alert_id)).map(x=>[x.alert_id,x.symbol,x.alert_date,x.grade,x.setup,x.regime?.market_daily,x.estimated_pnl]));$('candidate-evidence').scrollIntoView({block:'nearest'});};
 save.onclick=guard(async()=>{await api('/versions',{run_id:p.run_id,index:i});status('Candidate saved as draft. No production changes.');});
 }
}
async function loadVersions(){
 const rows=await api('/versions'),box=$('versions-list');box.replaceChildren();
 for(const r of rows){const d=document.createElement('section'),h=document.createElement('h3'),p=document.createElement('p'),sel=document.createElement('select'),b=document.createElement('button');h.textContent=(sources[r.candidate.source]?.label||r.candidate.source)+' / '+r.candidate.strategy+' · '+r.created_at;p.textContent=JSON.stringify(r.candidate.rule)+' | Test expectancy '+r.candidate.filtered.expectancy+' vs '+r.candidate.baseline.expectancy;for(const x of ['draft','reviewed','archived'])sel.add(new Option(x,x));sel.value=r.status;b.textContent='Save review status';b.onclick=guard(async()=>{await api('/versions/'+encodeURIComponent(r.id)+'/status',{status:sel.value});status('Review status saved. No production changes.');});d.append(h,p,sel,b);box.append(d);}
 if(!rows.length)box.textContent='No saved candidates yet.';
}
$('versions-refresh').onclick=guard(loadVersions);
function advanced(p){
 improvement(p);
 regimeControls(p);
 const a=p.advanced||{}, label=k=>sources[k]?.label||k;
 const b=a.breakdown||[], f=$('diag-factor'),h=$('diag-horizon');
 f.replaceChildren(...[...new Set(b.map(x=>x.factor))].map(x=>new Option(x,x)));
 h.replaceChildren(...[...new Set(b.map(x=>x.horizon))].map(x=>new Option(x,x)));if([...h.options].some(o=>o.value==='expiry'))h.value='expiry';
 const draw=()=>table('diag-breakdown',['Source','Factor','Range','Horizon','Alerts','Evaluated','Direction n','Direction win %','Options n','Option win %','P&L $','Expectancy $','Profit factor','ROR %'],b.filter(x=>x.factor===f.value&&x.horizon===h.value).map(x=>[label(x.source),x.factor,x.value,x.horizon,x.n,x.evaluated,x.direction_n,x.direction_win_pct,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror]));
 f.onchange=h.onchange=draw;draw();
 table('diag-cohort',['Source','Horizon','Matched alerts','Directional win %'],(a.cohorts||[]).map(x=>[label(x.source),x.horizon,x.n,x.direction_win_pct]));
 $('diag-quality').textContent=JSON.stringify({unique_alerts:a.unique_alerts,missing_or_warning_records:a.quality,recorded_factor_coverage:a.coverage},null,2);
 table('diag-experiments',['Source','Factor','Rule','Train n','Test n','Retained n','Baseline expectancy $','Filtered expectancy $','Baseline P&L $','Filtered P&L $','Baseline win %','Filtered win %','Improved'],(a.experiments||[]).map(x=>[label(x.source),x.factor,x.operator+' '+x.threshold,x.train_n,x.test_n,x.filtered_n,x.baseline.expectancy,x.filtered.expectancy,x.baseline.pnl,x.filtered.pnl,x.baseline.option_win_pct,x.filtered.option_win_pct,x.improved?'Yes':'No']));
 $('diag-notes').textContent=(p.summary||[]).filter(x=>x.horizon==='expiry'&&x.option_n).map(x=>label(x.source)+': '+(x.estimated_pnl<0?'Negative estimated expiry expectancy. Review strategy/DTE breakdown and data quality.':'Nonnegative estimated expiry expectancy; validate on unseen periods.')).join(String.fromCharCode(10))||'No eligible expiry outcomes.';
 if(!p.advanced)$('diag-notes').textContent='Older saved run: rerun analysis to populate diagnostics.';
}
function render(p){result=p;advanced(p);const label=k=>sources[k]?.label||k;table('summary',['Source','Horizon','Alerts','Evaluated','Directional n','Directional win %','Options n','Options win %','Estimated P&L $','Profit factor','Avg ROR %'],p.summary.map(x=>[label(x.source),x.horizon,x.alerts,x.evaluated,x.direction_n,x.direction_win_pct,x.option_n,x.option_win_pct,x.estimated_pnl,x.profit_factor,x.avg_ror]));table('results',['Alert','Source','Symbol','Date','Horizon','Direction','Score','POP','Entry','Entry source','Target','Close','Return %','MFE %','MAE %','Est P&L $','Status','Reason'],p.results.map(x=>[x.alert_id,label(x.source),x.symbol,x.alert_date,x.horizon,x.direction,x.score,x.pop,x.entry,x.entry_source,x.target,x.close,x.return_pct,x.mfe,x.mae,x.estimated_pnl,x.status,x.reason]));table('suggestions',['Source','Horizon','Min score','Train n','Test n','Filtered n','Baseline win %','Filtered win %','Note'],p.optimization.map(x=>[label(x.source),x.horizon,x.suggested_min_score,x.train_n,x.test_n,x.filtered_test_n,x.baseline_test_win_pct,x.filtered_test_win_pct,x.note]));const bands=new Map();for(const x of p.results){for(const f of ['score','pop']){if(x[f]==null||!Number.isFinite(Number(x[f])))continue;const metric=x.horizon==='expiry'?'option_win':'direction_win';if(!(metric in x))continue;const low=Math.floor(Number(x[f])/10)*10,k=JSON.stringify([label(x.source),x.horizon,f,low]);const a=bands.get(k)||[0,0];a[0]++;a[1]+=Number(x[metric]);bands.set(k,a);}}table('bands',['Source','Horizon','Factor','Band lower bound','n','Win %'],[...bands].map(([k,v])=>[...JSON.parse(k),v[0],(100*v[1]/v[0]).toFixed(1)]));const d=p.diagnostics||{};status('Analysis loaded: '+p.results.length+' alert/horizon records. '+(d.message||'')+(d.total_alerts==null?'':' | Database alerts: '+d.total_alerts+' | Selected source alerts: '+d.source_matched+' | Date matches: '+d.date_matched+' | Matched: '+d.matched_alerts+' | Evaluated: '+(d.evaluated||0)+' | Pending: '+(d.pending||0)+' | Missing: '+(d.missing||0)));}
async function runs(){const p=await api('/runs');$('runs').replaceChildren(new Option('Select saved run',''));for(const r of p)$('runs').add(new Option(r.created_at,r.id));}
$('run').onclick=$('save-run').onclick=guard(async()=>{$('run').disabled=$('save-run').disabled=true;try{await saveSettings();status('Evaluating current tracking configuration…');render(await api('/run',{}));await runs();tab('overview');}finally{$('run').disabled=$('save-run').disabled=false;}});
$('refresh').onclick=guard(runs);$('runs').onchange=guard(async()=>{if($('runs').value){render(await api('/runs/'+encodeURIComponent($('runs').value)));tab('overview');}});
$('export').onclick=()=>{if(!result)return;const u=URL.createObjectURL(new Blob([JSON.stringify(result,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=u;a.download='alert-intelligence.json';a.click();URL.revokeObjectURL(u);};
guard(async()=>{await load();$('save-state').textContent='Saved configuration loaded';await runs();})()
})();,'Most frequent symbols','Method'],(research.risk_timeline||[]).map(x=>[label(x.source),x.peak_reserved_risk,x.settlement_only_drawdown,JSON.stringify(x.top_symbols),x.note]));
 $('advisor-research-coverage').textContent=JSON.stringify({...research.coverage,scanner_attempt_capture:p.capture_coverage||{}},null,2);
 const unknown=unique.filter(x=>!x.regime?.market_daily||x.regime.market_daily==='Unknown').length;
 if(unknown)note('Priority: repair market coverage. '+unknown+' of '+unique.length+' alerts have unknown regime. Use Rebuild Historical Regimes & Run.');
 const rows=(p.improvements||[]).filter(x=>x.improved&&x.pnl_delta!=null);
 if(!rows.length)note('No candidate currently meets positive expectancy and improved total P&L on the later test sample. Do not change production based on these results; extend the date range.');
 for(const [i,c] of rows.entries()){
 note((i+1)+'. '+label(c.source)+' / '+c.strategy+': test retaining '+Object.entries(c.rule).map(([k,v])=>k+' = '+v).join(' AND ')+'. Estimated test P&L improvement $'+c.pnl_delta+'; expectancy $'+c.baseline.expectancy+' to $'+c.filtered.expectancy+'; retained '+c.retained_pct+'%; winners excluded '+c.wins_removed+', non-winners excluded '+c.nonwins_removed+'. Save candidate below for review; not a live setting.');
 }
 const grades=(p.advanced?.breakdown||[]).filter(x=>x.factor==='Grade × Strategy'&&x.horizon==='expiry'&&x.option_n>=10);
 for(const source of [...new Set(grades.map(x=>x.source))]){
 const a=grades.filter(x=>x.source===source);const bad=a.filter(x=>x.expectancy<0).sort((x,y)=>x.pnl-y.pnl)[0],good=a.filter(x=>x.expectancy>0).sort((x,y)=>y.expectancy-x.expectancy)[0];
 if(bad)note('Investigate '+label(source)+' '+bad.value+': estimated P&L $'+bad.pnl+' across '+bad.option_n+' trades. Check regime and scoring components before changing grades.');
 if(good)note('Promising descriptive scenario: '+good.value+' with expectancy $'+good.expectancy+' across '+good.option_n+' trades. Requires independent validation.');
 }
}
$('rebuild-regimes').onclick=guard(async()=>{const b=$('rebuild-regimes');b.disabled=true;try{await saveSettings();status('Fetching historical benchmark prices and rebuilding regimes…');render(await api('/run',{backfill:true}));await runs();tab('improvement');}finally{b.disabled=false;}});
function improvement(p){
 advisor(p);
 const a=p.advanced||{},rows=(a.breakdown||[]).filter(x=>x.horizon==='expiry'),label=k=>sources[k]?.label||k;
 const box=$('overview-breakdowns');box.replaceChildren();
 const headers=['Source','Group','Alerts','Options n','Win %','P&L $','Expectancy $','Profit factor','ROR %'];
 const values=x=>[label(x.source),x.value,x.n,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror];
 for(const [i,f] of ['Strategy','Grade','Setup','Market regime','Setup × Strategy','Grade × Strategy'].entries()){
 const h=document.createElement('h3'),d=document.createElement('div');h.textContent=f;d.id='overview-group-'+i;d.className='scroll';box.append(h,d);table(d.id,headers,rows.filter(x=>x.factor===f).map(values));
 }
 const rank=()=>table('scenario-ranking',headers,rows.filter(x=>x.factor==='Regime × Setup × Strategy × Grade'&&x.option_n>=Math.max(1,Number($('scenario-min').value)||10)).sort((a,b)=>b.expectancy-a.expectancy).map(values));
 $('scenario-min').oninput=rank;rank();
 const candidates=$('candidate-rules');candidates.replaceChildren();$('candidate-evidence').replaceChildren();
 if(!(p.improvements||[]).length)candidates.textContent='No candidate met training/test sample requirements. Try a longer date range; older runs need rerunning.';
 for(const [i,c] of (p.improvements||[]).entries()){
 const panel=document.createElement('section'),h=document.createElement('h3'),desc=document.createElement('p'),e=document.createElement('button'),save=document.createElement('button'),d=document.createElement('div');
 h.textContent=label(c.source)+' / '+c.strategy+' — '+(c.improved?'Positive test improvement':'Not validated');
 desc.textContent=Object.entries(c.rule).map(([k,v])=>k+' = '+v).join(' AND ')+' | Test begins '+c.split+' | '+c.note;
 e.textContent='View supporting alerts';save.textContent='Save candidate version';save.disabled=!p.run_id;d.id='candidate-metrics-'+i;
 panel.append(h,desc,d,e,save);candidates.append(panel);
 table(d.id,['Sample','Trades','Win %','P&L $','Expectancy $','Profit factor','ROR %'],[['Baseline',c.baseline],['Filtered',c.filtered]].map(([n,x])=>[n,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror]));
 e.onclick=()=>{const ids=new Set(c.alert_ids);table('candidate-evidence',['Alert','Symbol','Date','Grade','Setup','Market','P&L $'],p.results.filter(x=>x.horizon==='expiry'&&ids.has(x.alert_id)).map(x=>[x.alert_id,x.symbol,x.alert_date,x.grade,x.setup,x.regime?.market_daily,x.estimated_pnl]));$('candidate-evidence').scrollIntoView({block:'nearest'});};
 save.onclick=guard(async()=>{await api('/versions',{run_id:p.run_id,index:i});status('Candidate saved as draft. No production changes.');});
 }
}
async function loadVersions(){
 const rows=await api('/versions'),box=$('versions-list');box.replaceChildren();
 for(const r of rows){const d=document.createElement('section'),h=document.createElement('h3'),p=document.createElement('p'),sel=document.createElement('select'),b=document.createElement('button');h.textContent=(sources[r.candidate.source]?.label||r.candidate.source)+' / '+r.candidate.strategy+' · '+r.created_at;p.textContent=JSON.stringify(r.candidate.rule)+' | Test expectancy '+r.candidate.filtered.expectancy+' vs '+r.candidate.baseline.expectancy;for(const x of ['draft','reviewed','archived'])sel.add(new Option(x,x));sel.value=r.status;b.textContent='Save review status';b.onclick=guard(async()=>{await api('/versions/'+encodeURIComponent(r.id)+'/status',{status:sel.value});status('Review status saved. No production changes.');});d.append(h,p,sel,b);box.append(d);}
 if(!rows.length)box.textContent='No saved candidates yet.';
}
$('versions-refresh').onclick=guard(loadVersions);
function advanced(p){
 improvement(p);
 regimeControls(p);
 const a=p.advanced||{}, label=k=>sources[k]?.label||k;
 const b=a.breakdown||[], f=$('diag-factor'),h=$('diag-horizon');
 f.replaceChildren(...[...new Set(b.map(x=>x.factor))].map(x=>new Option(x,x)));
 h.replaceChildren(...[...new Set(b.map(x=>x.horizon))].map(x=>new Option(x,x)));if([...h.options].some(o=>o.value==='expiry'))h.value='expiry';
 const draw=()=>table('diag-breakdown',['Source','Factor','Range','Horizon','Alerts','Evaluated','Direction n','Direction win %','Options n','Option win %','P&L $','Expectancy $','Profit factor','ROR %'],b.filter(x=>x.factor===f.value&&x.horizon===h.value).map(x=>[label(x.source),x.factor,x.value,x.horizon,x.n,x.evaluated,x.direction_n,x.direction_win_pct,x.option_n,x.option_win_pct,x.pnl,x.expectancy,x.profit_factor,x.ror]));
 f.onchange=h.onchange=draw;draw();
 table('diag-cohort',['Source','Horizon','Matched alerts','Directional win %'],(a.cohorts||[]).map(x=>[label(x.source),x.horizon,x.n,x.direction_win_pct]));
 $('diag-quality').textContent=JSON.stringify({unique_alerts:a.unique_alerts,missing_or_warning_records:a.quality,recorded_factor_coverage:a.coverage},null,2);
 table('diag-experiments',['Source','Factor','Rule','Train n','Test n','Retained n','Baseline expectancy $','Filtered expectancy $','Baseline P&L $','Filtered P&L $','Baseline win %','Filtered win %','Improved'],(a.experiments||[]).map(x=>[label(x.source),x.factor,x.operator+' '+x.threshold,x.train_n,x.test_n,x.filtered_n,x.baseline.expectancy,x.filtered.expectancy,x.baseline.pnl,x.filtered.pnl,x.baseline.option_win_pct,x.filtered.option_win_pct,x.improved?'Yes':'No']));
 $('diag-notes').textContent=(p.summary||[]).filter(x=>x.horizon==='expiry'&&x.option_n).map(x=>label(x.source)+': '+(x.estimated_pnl<0?'Negative estimated expiry expectancy. Review strategy/DTE breakdown and data quality.':'Nonnegative estimated expiry expectancy; validate on unseen periods.')).join(String.fromCharCode(10))||'No eligible expiry outcomes.';
 if(!p.advanced)$('diag-notes').textContent='Older saved run: rerun analysis to populate diagnostics.';
}
function render(p){result=p;advanced(p);const label=k=>sources[k]?.label||k;table('summary',['Source','Horizon','Alerts','Evaluated','Directional n','Directional win %','Options n','Options win %','Estimated P&L $','Profit factor','Avg ROR %'],p.summary.map(x=>[label(x.source),x.horizon,x.alerts,x.evaluated,x.direction_n,x.direction_win_pct,x.option_n,x.option_win_pct,x.estimated_pnl,x.profit_factor,x.avg_ror]));table('results',['Alert','Source','Symbol','Date','Horizon','Direction','Score','POP','Entry','Entry source','Target','Close','Return %','MFE %','MAE %','Est P&L $','Status','Reason'],p.results.map(x=>[x.alert_id,label(x.source),x.symbol,x.alert_date,x.horizon,x.direction,x.score,x.pop,x.entry,x.entry_source,x.target,x.close,x.return_pct,x.mfe,x.mae,x.estimated_pnl,x.status,x.reason]));table('suggestions',['Source','Horizon','Min score','Train n','Test n','Filtered n','Baseline win %','Filtered win %','Note'],p.optimization.map(x=>[label(x.source),x.horizon,x.suggested_min_score,x.train_n,x.test_n,x.filtered_test_n,x.baseline_test_win_pct,x.filtered_test_win_pct,x.note]));const bands=new Map();for(const x of p.results){for(const f of ['score','pop']){if(x[f]==null||!Number.isFinite(Number(x[f])))continue;const metric=x.horizon==='expiry'?'option_win':'direction_win';if(!(metric in x))continue;const low=Math.floor(Number(x[f])/10)*10,k=JSON.stringify([label(x.source),x.horizon,f,low]);const a=bands.get(k)||[0,0];a[0]++;a[1]+=Number(x[metric]);bands.set(k,a);}}table('bands',['Source','Horizon','Factor','Band lower bound','n','Win %'],[...bands].map(([k,v])=>[...JSON.parse(k),v[0],(100*v[1]/v[0]).toFixed(1)]));const d=p.diagnostics||{};status('Analysis loaded: '+p.results.length+' alert/horizon records. '+(d.message||'')+(d.total_alerts==null?'':' | Database alerts: '+d.total_alerts+' | Selected source alerts: '+d.source_matched+' | Date matches: '+d.date_matched+' | Matched: '+d.matched_alerts+' | Evaluated: '+(d.evaluated||0)+' | Pending: '+(d.pending||0)+' | Missing: '+(d.missing||0)));}
async function runs(){const p=await api('/runs');$('runs').replaceChildren(new Option('Select saved run',''));for(const r of p)$('runs').add(new Option(r.created_at,r.id));}
$('run').onclick=$('save-run').onclick=guard(async()=>{$('run').disabled=$('save-run').disabled=true;try{await saveSettings();status('Evaluating current tracking configuration…');render(await api('/run',{}));await runs();tab('overview');}finally{$('run').disabled=$('save-run').disabled=false;}});
$('refresh').onclick=guard(runs);$('runs').onchange=guard(async()=>{if($('runs').value){render(await api('/runs/'+encodeURIComponent($('runs').value)));tab('overview');}});
$('export').onclick=()=>{if(!result)return;const u=URL.createObjectURL(new Blob([JSON.stringify(result,null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=u;a.download='alert-intelligence.json';a.click();URL.revokeObjectURL(u);};
guard(async()=>{await load();$('save-state').textContent='Saved configuration loaded';await runs();})()
})();