/* Market Read tab. Renders /gex/flow-read: GEX, walls, option flow and price as one read. Places no orders. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id), root = $('read-panel');
  if (!root || !window.gexRefresh) return;
  const SYMBOLS = ['SPY', 'QQQ', 'IWM'];
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const finite = v => typeof v === 'number' && Number.isFinite(v);
  const num = (v, d = 2) => finite(v) ? v.toLocaleString('en-US', {minimumFractionDigits: d, maximumFractionDigits: d}) : '—';
  const signed = (v, d = 0) => finite(v) ? (v > 0 ? '+' : v < 0 ? '−' : '') + num(Math.abs(v), d) : '—';
  const money = v => finite(v) ? Math.abs(v) < 5e5 ? '$0' : (v < 0 ? '−$' : '+$') + (Math.abs(v) >= 1e9 ? num(Math.abs(v) / 1e9) + 'B' : num(Math.abs(v) / 1e6, 0) + 'M') : '—';
  const clock = epoch => epoch ? new Date(epoch * 1000).toLocaleTimeString('en-US', {timeZone: 'America/New_York', hour: 'numeric', minute: '2-digit'}) + ' ET' : '—';
  const DIRECTION = {UP: ['▲ Up', 'good'], DOWN: ['▼ Down', 'bad'], RANGE: ['↔ Range', 'warn']};
  const WALL = {BROKEN: ['Broken', 'bad'], TESTING: ['Being tested', 'warn'], HELD: ['Held', 'good'], AWAY: ['Not reached', '']};
  const chip = ([text, tone]) => `<span class="zp-chip ${tone}">${esc(text)}</span>`;
  const lean = r => chip(DIRECTION[r?.direction] || ['No direction', '']);
  let visible = false, symbol = 'SPY', data = null;

  const style = document.createElement('style');
  style.textContent = `
#read-panel h3{margin:24px 0 8px;font-size:16px}#read-panel h4{margin:0 0 6px;font-size:14px}#read-panel p{margin:6px 0;max-width:85ch}
.mr-cards,.mr-two,.mr-trades{display:grid;gap:12px}.mr-cards{grid-template-columns:repeat(3,minmax(0,1fr))}.mr-two{grid-template-columns:repeat(2,minmax(0,1fr))}.mr-trades{grid-template-columns:repeat(auto-fit,minmax(min(100%,300px),1fr))}
#read-panel .mr-card{background:#111827;color:inherit;border:1px solid #263349;border-radius:10px;padding:14px;text-align:left;font:inherit;min-width:0}#read-panel button.mr-card[aria-pressed=true]{border-color:#60a5fa}
.mr-head{display:flex;justify-content:space-between;gap:8px;align-items:baseline;flex-wrap:wrap}#read-panel .mr-headline{font-size:22px;line-height:1.3;margin:0 0 8px}
#read-panel ul{margin:8px 0;padding-left:18px}#read-panel li{padding:2px 0}#read-panel dl{display:grid;grid-template-columns:auto minmax(0,1fr);gap:5px 12px;margin:8px 0 0}#read-panel dt{color:#94a3b8}#read-panel dd{margin:0}
.mr-scroll{overflow-x:auto}#read-panel table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}#read-panel th,#read-panel td{padding:7px 8px;border-bottom:1px solid #1f2937;text-align:left;vertical-align:top}#read-panel th{color:#94a3b8;font-weight:500;font-size:12px}#read-panel .r{text-align:right;white-space:nowrap}
#mr-chart{height:720px;min-width:0}@media(max-width:900px){.mr-two,.mr-cards{grid-template-columns:minmax(0,1fr)}}`;
  document.head.append(style);
  root.innerHTML = `<div class="top"><h2>Market Read</h2><label class="field">Refresh every<select id="mr-refresh"><option value="inherit">Use global</option><option value="0">Off</option><option value="60">1 min</option><option value="300">5 min</option></select></label><button id="mr-manual">Refresh now</button><label><input type="checkbox" id="mr-record" checked> Record trades every session</label><span id="mr-status" class="note" aria-live="polite"></span></div><div id="mr-cards" class="mr-cards"></div><div id="mr-detail"></div>`;

  const running = r => ['connecting', 'collecting', 'reconnecting'].includes(r.status);

  function card(s) {
    const r = data?.results?.find(x => x.symbol === s), p = r?.latest;
    return `<button class="mr-card" data-symbol="${s}" aria-pressed="${s === symbol}"><div class="mr-head"><h4>${s} ${p ? num(p.price) : ''}</h4>${p ? lean(p.read) : ''}</div><div>${esc(p ? p.read.headline : data ? 'No readings yet' : 'Loading…')}</div>${p ? `<div class="note">${r.day === data.today ? '' : esc(r.day) + ', '}${clock(p.at)}</div>` : ''}</button>`;
  }

  function readCard(p) {
    const r = p.read;
    const say = p.commentary?.say, why = `<ul>${r.why.map(w => `<li>${esc(w)}</li>`).join('')}</ul>`;
    if (!say) return `<div class="mr-card"><div class="mr-headline">${esc(r.headline)}</div>${why}${r.change ? `<p>${esc(r.change)}</p>` : ''}</div>`;
    return `<div class="mr-card"><div class="mr-headline">${esc(r.headline)}</div><p><b>${esc(symbol)} ${num(p.price)}.</b> ${esc(say.situation)}</p><p><b>Possible trade:</b> ${esc(say.trade)}</p>${say.wrong ? `<p><b>Wrong if:</b> ${esc(say.wrong)}</p>` : ''}${say.futures ? `<p><b>${esc(p.futures?.root || 'Index')} futures:</b> ${esc(say.futures)}</p>` : ''}${say.next ? `<p><b>What would change it:</b> ${esc(say.next)}</p>` : ''}${say.note ? `<p class="note">${esc(say.note)}</p>` : ''}<details><summary>Why this read</summary>${why}<p>${esc(r.meaning)}</p></details></div>`;
  }

  function moves(c) {
    return `<div class="mr-card"><h4>Possible moves from here</h4><p>${esc(c.outlook)}</p><dl>${c.paths.map(x => `<dt>${esc(x.name)}</dt><dd>${esc(x.text)}</dd>`).join('')}</dl>${c.avoid ? `<p><b>Avoid:</b> ${esc(c.avoid)}</p>` : ''}</div>`;
  }

  function trades(c, r) {
    if (!c.trades.length) return '';
    return `<h3>${r.direction ? 'Trade details' : 'What would create a trade'}</h3><div class="mr-trades">${c.trades.map(t => `<div class="mr-card" data-trade="${t.status}"><div class="mr-head"><h4>${esc(t.name)}</h4>${chip(t.status === 'FITS' ? ['Fits the read', 'good'] : ['Wait', 'warn'])}</div><div>${esc(t.legs)}</div><dl><dt>When</dt><dd>${esc(t.when)}</dd><dt>Target</dt><dd>${esc(t.target)}</dd><dt>Exit</dt><dd>${esc(t.exit)}</dd>${t.ratio == null ? '' : `<dt>Room</dt><dd>${num(t.ratio, 1)} to target for every 1 to exit, in ${esc(symbol)} price</dd>`}<dt>Why</dt><dd>${esc(t.why)}</dd></dl></div>`).join('')}</div><p class="note">0DTE spreads. Check the live premium before using one: option prices are not part of this page.</p>`;
  }

  function story(p) {
    const s = p.story;
    return s ? `GEX started at ${money(s.start)} at ${clock(s.since)} from last night's open interest and is now <b>${money(s.now)}</b>. Today's trades changed it by ${money(s.by_trades)}; price and time changed it by ${money(s.by_price_time)}.` : 'GEX is unavailable for this reading.';
  }

  function walls(p) {
    const rows = ['call', 'put'].map(k => p.walls?.[k]).filter(Boolean);
    return `<div class="mr-card"><h4>Call and put walls</h4>${rows.length ? rows.map(w => `<div style="margin-top:12px"><div class="mr-head"><b>${w.side === 'call' ? 'Call' : 'Put'} wall ${num(w.strike)}</b>${chip(WALL[w.status])}</div><p>${esc(w.text)}${w.next ? ` Next ${w.side} strike: ${num(w.next)}.` : ''}</p><div class="note">${num(Math.abs(w.distance))} ${w.distance > 0 ? 'above' : 'below'} price${w.change_pct == null || Math.abs(w.change_pct) < .5 ? '' : ` · today's trades ${w.change_pct >= 0 ? 'added' : 'removed'} the equivalent of ${num(Math.abs(w.change_pct), 0)}% of its open interest`}</div></div>`).join('') : '<p>Walls need open interest for today\'s expiry.</p>'}</div>`;
  }

  function futures(p) {
    const f = p.futures;
    if (!f) return '';
    if (!f.available) return `<div class="mr-card" style="margin-top:12px"><h4>${esc(f.root)} futures</h4><p>Unavailable (${esc(f.note)}).</p></div>`;
    const n = f.night, rows = [];
    if (n) rows.push(['Overnight range', `${num(n.low)} to ${num(n.high)}${f.low == null ? '' : `, or ${num(f.low)} to ${num(f.high)} in ${esc(symbol)}`}`],
      ['Overnight move', `${n.change_pct == null ? 'Unknown' : `${signed(n.change_pct, 2)}% from the prior close`}${n.relative_volume == null ? '' : `, on ${num(n.relative_volume, 1)}x normal volume`}`]);
    rows.push(['Open interest', f.oi ? `${esc(f.oi.label)}: ${signed(f.oi.change)} contracts in the ${esc(f.oi.date)} report. Published once a day, so it does not affect the read.` : 'No saved daily report to compare.']);
    return `<div class="mr-card" style="margin-top:12px"><h4>${esc(f.root)} futures background</h4><dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl></div>`;
  }

  function strikes(p) {
    return `<div class="mr-card"><h4>Strikes moving GEX, last 30 minutes</h4>${p.strikes.length ? `<div class="mr-scroll"><table><thead><tr><th>Strike</th><th>Activity</th><th class="r">Bought</th><th class="r">Sold</th><th class="r">Side unknown</th><th class="r">GEX effect</th></tr></thead><tbody>${p.strikes.map(s => `<tr><td>${num(s.strike, s.strike % 1 ? 2 : 0)} ${s.kind}</td><td>${esc(s.label)}</td><td class="r">${num(s.bought, 0)}</td><td class="r">${num(s.sold, 0)}</td><td class="r">${num(s.unknown, 0)}</td><td class="r">${money(s.gex_effect)}</td></tr>`).join('')}</tbody></table></div>` : '<p>No option trades recorded in this window.</p>'}<p class="note">Bought and sold are customer trades with a known side: ${num(p.coverage.share * 100, 0)}% of ${num(p.coverage.seen, 0)} trades.</p></div>`;
  }

  function record(r) {
    const seen = r.score.filter(s => s.n || s.pending), need = data.need;
    return `<h3>Has this read worked?</h3><div class="mr-card">${seen.length ? `<div class="mr-scroll"><table><thead><tr><th>Read</th><th class="r">Times</th><th class="r">Days</th><th class="r">Higher</th><th class="r">Lower</th><th class="r">Flat</th><th>Worked</th><th>With / against futures</th></tr></thead><tbody>${seen.map(s => `<tr${s.state === r.latest?.read.state ? ' style="background:#1e293b"' : ''}><td>${esc(s.name)}</td><td class="r">${s.n}</td><td class="r">${s.days}</td><td class="r">${s.up}</td><td class="r">${s.down}</td><td class="r">${s.flat}</td><td>${!s.direction ? 'No direction to test' : s.rate == null ? `${s.hits} of ${s.n}, too few to judge` : `${s.rate}% (likely ${s.range[0]} to ${s.range[1]}%), against ${s.usual}% at any time`}</td><td>${s.direction ? `${s.agrees.hits} of ${s.agrees.n} / ${s.disagrees.hits} of ${s.disagrees.n}` : ''}</td></tr>`).join('')}</tbody></table></div>` : '<p>No finished readings yet.</p>'}<p class="note">${esc(r.symbol)} price 30 minutes after each read. Repeats of the same read within 30 minutes count once. A percentage appears after ${need.sample} readings on ${need.days} different days. For range reads, worked means price stayed within the option-implied move.</p></div>`;
  }

  async function chart(r) {
    const el = $('mr-chart');
    if (!el || !window.Plotly) return;
    const s = r.start ? [{time: r.start.time, price: r.start.price, gex_oi: r.start.gex, gex: r.start.gex, flip: null, delta: 0, heat: {}, state: null}, ...r.series] : r.series, x = s.map(p => p.time), last = s[s.length - 1], narrow = el.clientWidth < 600, grid = 'rgba(148,163,184,0.16)';
    const prices = r.prices.map(p => p[1]), wallLines = Object.entries(r.walls || {}).filter(([, k]) => k != null);
    const f = last.time && r.latest.futures, nights = [['Overnight high', f?.high], ['Overnight low', f?.low]].filter(n => n[1] != null);
    const values = [...prices, ...wallLines.map(w => w[1])], pad = Math.max(.6, (Math.max(...values) - Math.min(...values)) * .08);
    const bottom = Math.min(...values) - pad, top = Math.max(...values) + pad;
    const keys = [...new Set(s.flatMap(p => Object.keys(p.heat)))].map(Number).filter(k => k > bottom - 1 && k < top + 1).sort((a, b) => a - b);
    const z = keys.map(k => s.map(p => p.heat[String(k)] ?? null)), sizes = z.flat().filter(v => v).map(Math.abs).sort((a, b) => a - b);
    // A single huge trade must not wash out the rest of the map.
    const cap = sizes[Math.floor(sizes.length * .95)] || 1;
    const traces = [];
    if (keys.length) traces.push({type: 'heatmap', name: 'Trades', x, y: keys, z, zmin: -cap, zmax: cap, xgap: 1, ygap: 2, showscale: false, customdata: z.map(row => row.map(money)), hovertemplate: 'Strike %{y}: trades changed GEX by %{customdata}<extra></extra>',
      colorscale: [[0, 'rgba(217,89,38,0.95)'], [.5, 'rgba(56,65,81,0.15)'], [1, 'rgba(144,133,233,0.95)']]});
    traces.push({type: 'scatter', mode: 'lines', name: 'Price', showlegend: false, x: r.prices.map(p => p[0]), y: prices, line: {color: '#f8fafc', width: 2.5}},
      {type: 'scatter', mode: 'lines', name: 'Gamma flip', x, y: s.map(p => p.flip), line: {color: '#eab308', width: 2, dash: 'dot', shape: 'hv'}},
      {type: 'scatter', mode: 'lines', name: 'GEX after today\'s trades', x, y: s.map(p => p.gex), customdata: s.map(p => money(p.gex)), hovertemplate: '%{customdata}', yaxis: 'y2', line: {color: '#f8fafc', width: 2.5}},
      {type: 'scatter', mode: 'lines', name: 'GEX from open interest only', x, y: s.map(p => p.gex_oi), customdata: s.map(p => money(p.gex_oi)), hovertemplate: '%{customdata}', yaxis: 'y2', line: {color: '#94a3b8', width: 2, dash: 'dash'}},
      {type: 'scatter', mode: 'lines', name: 'Option flow lean', x, y: s.map(p => p.delta), customdata: s.map(p => money(p.delta)), hovertemplate: '%{customdata}', yaxis: 'y3', showlegend: false, line: {color: '#f8fafc', width: 2}});
    for (const [key, name, mark, color] of [['UP', 'Read: up', 'triangle-up', '#60a5fa'], ['DOWN', 'Read: down', 'triangle-down', '#f87171'], ['RANGE', 'Read: range', 'square', '#eab308'], [null, 'Read: none', 'circle-open', '#64748b']]) {
      const at = s.filter(p => p.state && (p.direction || null) === key);
      if (at.length) traces.push({type: 'scatter', mode: 'markers', name, x: at.map(p => p.time), y: at.map(() => 0), text: at.map(p => esc(p.headline)), hovertemplate: '%{text}<extra></extra>', yaxis: 'y4', marker: {symbol: mark, color, size: key ? 11 : 7}});
    }
    const label = (y, text, axis = 'y') => ({xref: 'paper', x: 1.005, xanchor: 'left', yref: axis, y, text, showarrow: false, font: {size: 11, color: '#cbd5e1'}});
    const notes = wallLines.map(([k, v]) => label(v, `${k === 'call' ? 'Call' : 'Put'} wall ${num(v)}`));
    const clear = v => wallLines.every(w => Math.abs(w[1] - v) > (top - bottom) * .05);
    if (last.price != null && clear(last.price)) notes.push(label(last.price, 'Price ' + num(last.price)));
    if (last.flip != null && last.flip > bottom && last.flip < top && clear(last.flip) && Math.abs(last.flip - last.price) > (top - bottom) * .05) notes.push(label(last.flip, 'Gamma flip ' + num(last.flip)));
    // Overnight levels stay in the text when they are outside the plotted range.
    const nightLines = nights.filter(n => n[1] > bottom && n[1] < top);
    for (const [name, v] of nightLines) if (notes.every(n => Math.abs(n.y - v) > (top - bottom) * .05)) notes.push(label(v, `${name} ${num(v)}`));
    const titles = [[1, 'Price, walls and where trades changed GEX'], [.47, 'Total GEX, dollars per 1% move'], [.23, narrow ? 'Option flow lean (up: calls bought)' : 'Option flow lean since the start: up means calls bought or puts sold'], [.06, 'Read']];
    const line = (y, axis, color, dash) => ({type: 'line', xref: 'paper', x0: 0, x1: 1, yref: axis, y0: y, y1: y, line: {color, width: 1.5, dash}});
    await Plotly.react(el, traces, {
      paper_bgcolor: 'transparent', plot_bgcolor: 'transparent', font: {color: '#cbd5e1', size: 11}, hovermode: 'x', hoverlabel: {bgcolor: '#111827'}, margin: {l: 60, r: narrow ? 12 : 130, t: 24, b: 30},
      xaxis: {type: 'date', gridcolor: grid, anchor: 'y4', tickformat: '%H:%M', showspikes: true, spikemode: 'across', spikethickness: 1, spikecolor: '#64748b', spikedash: 'solid'},
      yaxis: {domain: [.52, 1], range: [bottom, top], gridcolor: grid}, yaxis2: {domain: [.28, .46], gridcolor: grid, exponentformat: 'B', zeroline: false}, yaxis3: {domain: [.1, .22], gridcolor: grid, exponentformat: 'B', zeroline: false, nticks: 4},
      yaxis4: {domain: [0, .045], range: [-1, 1], visible: false, fixedrange: true}, legend: {orientation: 'h', y: -.05, yanchor: 'top'}, uirevision: r.symbol + r.day,
      shapes: [...wallLines.map(([, k]) => line(k, 'y', '#cbd5e1', 'dash')), ...nightLines.map(n => line(n[1], 'y', '#64748b', 'dot')), line(0, 'y2', '#64748b', 'solid'), line(0, 'y3', '#64748b', 'solid')],
      annotations: [...(narrow ? [] : notes), ...titles.map(([y, text]) => ({xref: 'paper', x: 0, xanchor: 'left', yref: 'paper', y, yanchor: 'bottom', text, showarrow: false, font: {size: 12, color: '#94a3b8'}}))]
    }, {responsive: true, displayModeBar: false});
  }

  function draw() {
    if (!visible) return;
    $('mr-cards').innerHTML = SYMBOLS.map(card).join('');
    const r = data?.results?.find(x => x.symbol === symbol), p = r?.latest, detail = $('mr-detail');
    if (!r) { detail.innerHTML = ''; return; }
    const off = data.live && !running(r);
    const notice = off ? data.recording ? 'Trades are not being recorded right now, so this page cannot tell buying from selling. The app retries every ten minutes. Check the market-data connection, or whether collection was stopped on the flow tab.' : 'Recording is off, so this page cannot tell buying from selling. Turn it on above; the first read appears about 30 minutes later.' :
      p && r.day !== data.today ? `Showing ${esc(r.day)}, the last session with readings.` :
      p && data.live && Date.now() / 1000 - p.at > 480 ? `The last reading is from ${clock(p.at)}. New ones are not being saved.` : '';
    if (!p) {
      detail.innerHTML = `<p class="mr-card" style="margin-top:12px">${notice || (data.live ? 'Recording. The first reading appears within five minutes.' : 'Readings appear here during the next regular session. The app has to be running from 9:30 AM ET to catch the whole day.')}</p>`;
      return;
    }
    const c = p.commentary, gaps = [];
    if (p.story?.late) gaps.push(`Recording started at ${clock(p.started)}, so trades before then are missing.`);
    if (r.oi?.kind === 'older') gaps.push(`Last night's open interest was not found; using figures from ${esc((r.oi.asof || 'an earlier day').slice(0, 10))}.`);
    detail.innerHTML = `${notice ? `<p class="mr-card" style="margin-top:12px">${notice}</p>` : ''}<h3>${r.symbol} at ${clock(p.at)}</h3><div class="${c ? 'mr-two' : ''}">${readCard(p)}${c ? moves(c) : ''}</div>${c ? trades(c, p.read) : ''}
<h3>How the day has built up</h3><div class="mr-card"><p>${story(p)}${gaps.length ? ' ' + gaps.join(' ') : ''}</p><p class="note"><span style="color:#d95926">■</span> Options bought at that strike: GEX falls, moves can grow. <span style="color:#9085e9">■</span> Options sold: GEX rises, moves slow down.</p><div id="mr-chart"></div></div>
<h3>Walls and strikes</h3><div class="mr-two">${walls(p)}${strikes(p)}</div>${futures(p)}${record(r)}
<p class="note">Starting GEX assumes dealers are long calls and short puts in overnight open interest, which cannot be observed. Changes during the day use trades whose buyer or seller is known, near the current price, and assume a dealer took the other side. The rules are rules of thumb until the table above has enough readings. Nothing here places an order.</p>`;
    chart(r).catch(e => { $('mr-status').textContent = 'Chart unavailable: ' + e.message; });
  }

  function show(body) {
    data = body;
    $('mr-record').checked = body.recording;
    const on = body.results.filter(running).map(r => r.symbol);
    $('mr-status').textContent = body.live ? (on.length ? 'Recording ' + on.join(', ') : 'Not recording') : 'Market closed. ' + (body.recording ? 'Recording starts at the next open while the app is running.' : 'Recording is off.');
    draw();
  }

  async function load(signal) {
    try {
      const response = await gexFetch('/gex/flow-read', {cache: 'no-store', signal}), body = await response.json();
      if (!response.ok) throw Error(body.error || 'HTTP ' + response.status);
      show(body);
    } catch (e) {
      if (e.name === 'AbortError') return;
      $('mr-status').textContent = 'Could not load readings: ' + e.message;
      throw e;
    }
  }

  gexRefresh.register('read', 'Market Read', signal => visible ? load(signal) : Promise.resolve());
  root.addEventListener('click', e => { const b = e.target.closest('[data-symbol]'); if (b) { symbol = b.dataset.symbol; draw(); } });
  let narrow = innerWidth < 700;
  window.addEventListener('resize', () => { if (narrow !== innerWidth < 700) { narrow = innerWidth < 700; draw(); } });
  $('mr-refresh').onchange = e => gexRefresh.setOverride('read', e.target.value);
  $('mr-manual').onclick = () => gexRefresh.request('read');
  $('mr-record').onchange = async e => {
    const box = e.target, value = box.checked;
    box.disabled = true;
    try {
      const response = await fetch('/gex/flow-read', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({enabled: value})}), body = await response.json();
      if (!response.ok) throw Error(body.error || 'HTTP ' + response.status);
      show(body);
    } catch (error) {
      box.checked = !value;
      $('mr-status').textContent = 'Could not change recording: ' + error.message;
    } finally { box.disabled = false; }
  };
  const hide = () => { visible = false; root.classList.add('hidden'); $('read-tab').classList.remove('active'); };
  window.addEventListener('gex-tab-change', hide);
  window.addEventListener('gex-plan-open', hide);
  $('read-tab').onclick = () => {
    window.dispatchEvent(new Event('gex-plan-open'));
    visible = true;
    for (const id of ['gex-panel', 'flow-panel']) $(id).classList.add('hidden');
    for (const id of ['gex-tab', 'flow-tab', 'next-flow-tab']) $(id).classList.remove('active');
    root.classList.remove('hidden'); $('read-tab').classList.add('active');
    gexRefresh.setActive('read'); draw(); gexRefresh.request('read');
  };
})();
