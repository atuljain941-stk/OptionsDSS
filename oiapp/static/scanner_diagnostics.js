/* Shared by Run, Run saved and Validate. Display server evidence, never HTML. */
(function (root) {
  const redact = value => String(value ?? '').replace(/(bearer\s+)[A-Za-z0-9._~+/=-]+/gi,'$1[redacted]')
    .replace(/((?:client_secret|refresh_token|access_token|api_key|password)["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;&}]+)/gi,'$1[redacted]');
  const text = value => redact(typeof value === 'object' && value !== null ? JSON.stringify(value) : value).slice(0,2400);
  function hints(message, status) {
    const s=String(message).toLowerCase(), out=[];
    if(status===429 || /already running|busy/.test(s)) out.push('Wait for the current scan to finish, then run once more.');
    if(/unknown primitive|unknown scanner|missing required|unexpected token|unclosed|could not parse|expected |invalid bracket|duplicate parameter|too many arguments/.test(s)) out.push('Check function names, parameter help, quoted timeframes, commas and matching parentheses.');
    if(/timeframe/.test(s) && /invalid|unsupported|must be/.test(s)) out.push('Use a supported quoted timeframe such as "15m", "4h" or "1w".');
    if(/history|candle|warmup|insufficient|stale|fresh benchmark|price refresh|market data/.test(s)) out.push('Refresh or backfill the affected symbols and requested timeframes; EMA50 and ATR14 need sufficient completed history.');
    if(/timeout|timed out|time budget|deadline/.test(s)) out.push('Try a smaller watchlist or fewer result columns. Check provider connectivity before increasing the timeout.');
    if(/invalid_grant|unauthorized|authentication|invalid jwt|grant deactivated/.test(s)) out.push('Test and renew broker authorization on the Connections page.');
    if(/charmap|codec|decode byte/.test(s)) out.push('Update and restart the app; Windows source-file reads require UTF-8.');
    if(/network|failed to fetch|connection|non-json|empty response/.test(s)) out.push('Check that the app is running and inspect the failed request in the browser Network panel.');
    if(!out.length) out.push('Check the app log using the reference ID and failing stage shown here.');
    return out;
  }
  function report(data={}, status=200, operation='Scan') {
    const rows=[];
    for(const e of Array.isArray(data.errors)?data.errors:[]) rows.push(typeof e==='string'?{error:text(e)}:{...Object.fromEntries(['symbol','column','stage','timeframe','expression','error_type'].filter(k=>e?.[k]!=null).map(k=>[k,text(e[k])])),error:text(e?.error||e?.message||e?.detail||e)});
    for(const [symbol,error] of Object.entries(data.price_errors||{})) rows.push({symbol,stage:'price refresh',error:text(error)});
    for(const symbol of Array.isArray(data.timed_out_symbols)?data.timed_out_symbols:[]) rows.push({symbol,stage:'timeout',error:'Symbol did not finish before the scan deadline'});
    for(const e of Array.isArray(data.column_errors)?data.column_errors:[]) rows.push({...e,stage:'result column',error:text(e.error)});
    const fatal=status>=400 || !!data.error || data.ok===false;
    const count=Math.max(Number(data.error_count)||0,(Array.isArray(data.errors)?data.errors.length:0))+Object.keys(data.price_errors||{}).length+(Array.isArray(data.timed_out_symbols)?data.timed_out_symbols.length:0)+(Array.isArray(data.column_errors)?data.column_errors.length:0);
    if(!fatal && !count && !rows.length)return null;
    const message=text(data.error||data.message||data.detail||(fatal?operation+' failed':`${count||rows.length} evaluation issue(s); results have partial coverage`));
    const fixes=[...(Array.isArray(data.suggestions)?data.suggestions:[]),...hints([message,...rows.map(r=>r.error)].join(' '),status)];
    return {fatal,operation,http_status:status,stage:text(data.stage||(fatal?'request':'symbol evaluation')),
      message,error_type:text(data.error_type||''),request_id:text(data.request_id||''),
      error_count:count||rows.length,errors:rows.slice(0,100).map(r=>Object.fromEntries(Object.entries(r).map(([k,v])=>[k,text(v)]))),suggestions:[...new Set(fixes.map(text))],
      shown:rows.length,reported_error_count:Number(data.error_count)||0};
  }
  let latest=null, sequence=0;
  function render(value) {
    latest=value;
    if(typeof document==='undefined')return;
    const panel=document.getElementById('scanDiagnostics');if(!panel)return;
    panel.hidden=!value;panel.replaceChildren();if(!value)return;
    panel.style.borderColor=value.fatal?'#ef4444':'#eab308';
    const add=(tag,content,parent=panel)=>{const el=document.createElement(tag);el.textContent=text(content);parent.append(el);return el;};
    add('strong',(value.fatal?'Run failed: ':'Partial results: ')+value.message);
    add('div',`${value.operation} · HTTP ${value.http_status} · Stage: ${value.stage}${value.error_type?' · '+value.error_type:''}${value.request_id?' · Reference: '+value.request_id:''}`);
    if(value.errors.length){
      const wrap=document.createElement('div');wrap.style.overflowX='auto';panel.append(wrap);
      const table=document.createElement('table');table.style.width='100%';wrap.append(table);
      const head=document.createElement('tr');table.append(head);['Symbol / column','Stage / timeframe / expression','Error'].forEach(x=>add('th',x,head));
      value.errors.forEach(e=>{const row=document.createElement('tr');table.append(row);add('td',e.symbol||e.column||'—',row);add('td',[e.stage,e.timeframe,e.expression].filter(Boolean).join(' · ')||'—',row);add('td',e.error,row);});
      if(value.reported_error_count>value.shown)add('div',`Showing returned details; server reports ${value.reported_error_count} errors in total.`);
    }
    add('b','Possible fixes');const list=document.createElement('ul');panel.append(list);value.suggestions.forEach(s=>add('li',s,list));
    const button=add('button','Copy error details');button.type='button';button.className='btn secondary smallbtn';
    button.onclick=async()=>{try{await navigator.clipboard.writeText(JSON.stringify(latest,null,2));button.textContent='Copied';}catch{add('pre',JSON.stringify(latest,null,2));button.disabled=true;}};
  }
  async function execute(payload, options={}) {
    const token=++sequence;
    const operation=options.operation||'Scan', started=Date.now();let status=0,stage='request';render(null);
    try {
      const fetcher=options.fetcher||fetch;
      const response=await fetcher('/scanner-builder/api/run',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      status=response.status;let data;
      const raw=await response.text();
      try{data=JSON.parse(raw);}catch{
        data={error:raw.trim()?'Server returned a non-JSON response':'Server returned an empty response',stage:'response decoding',request_id:response.headers?.get?.('X-Request-ID')||''};
      }
      if(!data || typeof data!=='object' || Array.isArray(data))data={error:'Server returned an invalid scanner response',stage:'response decoding'};
      if(!data.error && data.ok!==false && status<400 && (!Array.isArray(data.results) || !Number.isFinite(Number(data.count))))data={error:'Server returned an invalid scanner response',stage:'response decoding'};
      if(token!==sequence)return {data,superseded:true};
      const diagnostics=report(data,status,operation);
      if(diagnostics?.fatal){render(diagnostics);options.onStatus?.(`${operation} failed: ${diagnostics.message}`);options.onFailure?.(diagnostics);return {data,diagnostics};}
      stage='display';await options.onSuccess?.(data,Date.now()-started,!!diagnostics);
      if(token!==sequence)return {data,superseded:true};
      render(diagnostics);
      if(diagnostics)options.onStatus?.(`${operation} incomplete: ${diagnostics.error_count} issue(s). See error details below.`);
      return {data,diagnostics};
    } catch(error) {
      if(token!==sequence)return {superseded:true};
      const diagnostics=report({error:text(error?.message || String(error) || "Unknown browser error"),stage},status,operation);
      render(diagnostics);options.onStatus?.(`${operation} failed: ${diagnostics.message}`);options.onFailure?.(diagnostics);
      return {diagnostics};
    }
  }
  const api={report,hints,execute,render};root.ScannerDiagnostics=api;
  if(typeof module!=='undefined' && module.exports)module.exports=api;
})(globalThis);
