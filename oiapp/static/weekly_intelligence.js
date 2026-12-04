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
