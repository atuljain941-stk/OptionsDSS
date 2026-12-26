/* 0DTE Playbook tab. Renders /gex/zero-dte; places no orders and starts no collectors. */
(() => {
  'use strict';
  const $ = id => document.getElementById(id), root = $('plan-panel');
  if (!root || !window.gexRefresh) return;
  const SYMBOLS = ['SPY', 'QQQ', 'IWM'];
  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  const num = (v, d = 2) => typeof v === 'number' && Number.isFinite(v) ? v.toLocaleString('en-US', {minimumFractionDigits: d, maximumFractionDigits: d}) : '—';
  const signed = (v, d = 2) => typeof v === 'number' && Number.isFinite(v) ? (v > 0 ? '+' : '') + num(v, d) : '—';
  const time = v => v ? new Date(v).toLocaleString('en-US', {timeZone: 'America/New_York', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit'}) + ' ET' : '—';
  const STATUS = {
    WAITING: ['Waiting for 10:00', ''], CONFIRMED: ['Confirmed', 'good'], INVALIDATED: ['Invalidated', 'bad'], MIXED: ['Not confirmed', 'warn'], NO_THESIS: ['No thesis', ''],
    TRIGGERED: ['Triggered', 'good'], ARMED: ['Armed', 'warn'], WAIT: ['Wait', ''], INVALID: ['Invalid', 'bad'], CLOSED: ['Too late', '']};
  const LEAN = {UP: ['▲ Up', 'good'], DOWN: ['▼ Down', 'bad'], RANGE: ['↔ Range', 'warn'], NEUTRAL: ['Neutral', ''], PENDING: ['No reading', '']};
  const THESIS = {RANGE: 'Range', UP: 'Up', DOWN: 'Down', EXPANSION: 'Breakout', NONE: 'None'};
  const chip = ([text, tone]) => `<span class="zp-chip ${tone}">${esc(text)}</span>`;
  let visible = false, symbol = 'SPY', session = '', data = null, poll = null;

  const style = document.createElement('style');
  style.textContent = `
#plan-panel h3{margin:24px 0 8px;font-size:16px}#plan-panel h4{margin:0 0 6px;font-size:14px}#plan-panel p{margin:6px 0;max-width:85ch}
.zp-cards,.zp-two,.zp-setups{display:grid;gap:12px}.zp-cards{grid-template-columns:repeat(3,minmax(0,1fr))}.zp-two{grid-template-columns:minmax(0,2fr) minmax(0,3fr)}.zp-setups{grid-template-columns:repeat(auto-fit,minmax(min(100%,340px),1fr))}
#plan-panel .zp-card{background:#111827;color:inherit;border:1px solid #263349;border-radius:10px;padding:14px;text-align:left;font:inherit;min-width:0}#plan-panel button.zp-card[aria-pressed=true]{border-color:#60a5fa}
.zp-head{display:flex;justify-content:space-between;gap:8px;align-items:baseline;flex-wrap:wrap}.zp-chip{border:1px solid #475569;border-radius:5px;padding:2px 7px;font-size:12px;white-space:nowrap;color:#cbd5e1}.zp-chip.good{border-color:#60a5fa;color:#93c5fd}.zp-chip.bad{border-color:#f87171;color:#fca5a5}.zp-chip.warn{border-color:#eab308;color:#fde047}
.zp-scroll{overflow-x:auto}#plan-panel table{border-collapse:collapse;width:100%;font-variant-numeric:tabular-nums}#plan-panel th,#plan-panel td{padding:7px 8px;border-bottom:1px solid #1f2937;text-align:left;vertical-align:top}#plan-panel th{color:#94a3b8;font-weight:500;font-size:12px}#plan-panel .r{text-align:right;white-space:nowrap}
#plan-panel ul{list-style:none;margin:8px 0;padding:0}#plan-panel li{padding:3px 0 3px 22px;position:relative}#plan-panel li i{position:absolute;left:0;font-style:normal}#plan-panel dl{display:grid;grid-template-columns:auto minmax(0,1fr);gap:5px 12px;margin:8px 0 0}#plan-panel dt{color:#94a3b8}#plan-panel dd{margin:0}#zp-chart{height:440px;min-width:0}
.zp-matrix td:nth-child(1){min-width:120px}.zp-matrix td:nth-child(n+2){min-width:170px}.zp-matrix td:last-child{min-width:90px}
@media(max-width:900px){.zp-two{grid-template-columns:minmax(0,1fr)}}@media(max-width:700px){.zp-cards{grid-template-columns:minmax(0,1fr)}}`;
  document.head.append(style);
  root.innerHTML = `<div class="top"><h2>0DTE Playbook</h2><label class="field">Session<select id="zp-session"></select></label><label class="field">Refresh every<select id="zp-refresh"><option value="inherit">Use global</option><option value="0">Off</option><option value="60">1 min</option><option value="120">2 min</option><option value="300">5 min</option></select></label><button id="zp-manual">Refresh now</button><span id="zp-status" class="note" aria-live="polite"></span></div><div id="zp-cards" class="zp-cards"></div><div id="zp-detail"></div>`;

  function summary(s) {
    const p = data?.results?.find(r => r.symbol === s), error = data?.errors?.find(e => e.symbol === s);
    if (!p) return `<button class="zp-card" data-symbol="${s}" aria-pressed="${s === symbol}"><h4>${s}</h4><span class="note">${esc(error ? 'Unavailable: ' + error.error : 'Loading…')}</span></button>`;
    const live = p.playbook.filter(x => x.status === 'TRIGGERED'), armed = p.playbook.filter(x => x.status === 'ARMED');
    const action = live.length ? 'Triggered: ' + live.map(x => x.name).join(', ') : armed.length ? 'Armed: ' + armed.map(x => x.name).join(', ') : 'No setup active';
    return `<button class="zp-card" data-symbol="${s}" aria-pressed="${s === symbol}"><div class="zp-head"><h4>${s} ${num(p.spot)}</h4>${chip(STATUS[p.verdict.status])}</div><div>${esc(p.regime.label)} · thesis: ${THESIS[p.thesis.kind]}</div><div class="note">${esc(action)}</div></button>`;
  }

  function snapshot(p) {
    const o = p.overnight, oi = p.open_interest, x = p.index;
    const pairs = [];
    if (o.available) pairs.push(
      [`${p.root} now`, `${num(p.futures_price)}${p.contract ? ` <span class="muted">${esc(p.contract)}</span>` : ''}`],
      ['Globex high / low', `${num(o.high)} / ${num(o.low)}`],
      ['Overnight close', `${num(o.last)}, ${num(o.range_position_pct, 0)}% of the range`],
      ['Against prior cash close', `${signed(o.change)} (${signed(o.change_pct)}%) from ${num(o.prior_rth_close)}, ${esc(o.location || '')}`],
      ['Against settlement', o.settlement == null ? 'Unavailable' : `${signed(o.change_vs_settlement)} from ${num(o.settlement)}`],
      ['Overnight volume', o.relative_volume == null ? `${num(o.volume, 0)}` : `${num(o.volume, 0)}, ${num(o.relative_volume)}x normal`],
      ['Overnight delta', o.delta == null ? 'Unavailable' : `${signed(o.delta, 0)} contracts`]);
    else pairs.push([`${p.root} overnight`, esc(o.note)], ['Prior cash close', num(o.prior_rth_close)]);
    pairs.push([`${p.root} open interest`, oi.available ? `<b>${esc(oi.label)}</b>: ${signed(oi.change, 0)} (${esc(oi.previous_date)} to ${esc(oi.date)})<br><span class="note">${esc(oi.note)}</span>` : esc(oi.note)]);
    const hasIndex = x && !x.error;
    const levels = p.levels.map(l => `<tr><td>${esc(l.name)}</td><td class="r"><b>${num(l.price)}</b></td><td class="r">${num(l.futures)}</td>${hasIndex ? `<td class="r">${num(l.index)}</td><td class="r">${num(l.index_futures)}</td>` : ''}<td class="r">${signed(l.distance)}</td></tr>`).join('');
    const wall = (rows, name) => rows.length ? `${name}: ` + rows.map(w => `${num(w.strike)} (${num(w.share_pct, 0)}% of ${name.toLowerCase().split(' ')[0]} gamma, ${num(w.oi, 0)} OI)`).join(', ') : '';
    return `<h3>1. Overnight futures and gamma levels</h3><div class="zp-two"><div class="zp-card"><h4>${esc(p.root)} futures, 6:00 PM to 9:30 AM ET</h4><dl>${pairs.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join('')}</dl></div>
<div class="zp-card"><h4>Key option levels</h4><div class="zp-scroll"><table><thead><tr><th>Level</th><th class="r">${p.symbol}</th><th class="r">in ${esc(p.root)}</th>${hasIndex ? `<th class="r">${esc(x.symbol)}</th><th class="r">in ${esc(p.root)}</th>` : ''}<th class="r">From ${p.symbol} price</th></tr></thead><tbody>${levels}</tbody></table></div>
<p class="note">${[wall(p.walls.calls, 'Call strikes'), wall(p.walls.puts, 'Put strikes'), `Largest OI: call ${num(p.walls.largest_call_oi)}, put ${num(p.walls.largest_put_oi)}`].filter(Boolean).map(esc).join('<br>')}</p>
<p class="note">${p.ratio ? `${esc(p.root)}/${p.symbol} ratio ${num(p.ratio, 4)} at ${time(p.ratio_asof)}.` : `No ${esc(p.root)} conversion: matching candles unavailable.`}${hasIndex && x.basis != null ? ` ${esc(x.symbol)} basis ${signed(x.basis)} at ${time(x.basis_asof)}.` : x?.error ? ` ${esc(x.symbol)}: ${esc(x.error)}.` : ''} OI captured ${/(Z|[+-]\d\d:\d\d)$/.test(p.oi_asof || '') ? time(p.oi_asof) : esc((p.oi_asof || 'live').replace('T', ' '))}.</p></div></div>
<div class="zp-card" style="margin-top:12px"><div class="zp-head"><h4>${esc(p.regime.label)}</h4><span class="muted">Net gamma ${p.regime.net_gex == null ? '—' : signed(p.regime.net_gex / 1e6, 0) + 'M per 1%'} · expected move ±${num(p.expected_move)} for the day${p.remaining_move == null ? '' : `, ±${num(p.remaining_move)} left`}</span></div><p>${esc(p.regime.text)}</p>${p.opening_regime.state !== p.regime.state ? `<p><b>Changed since the open:</b> it was ${esc(p.opening_regime.label.toLowerCase())} at the opening price.</p>` : ''}${hasIndex ? `<p class="muted">${esc(x.symbol)}: ${esc(x.regime.label.toLowerCase())}${x.regime.state !== p.regime.state ? ', which disagrees. Reduce size until they agree.' : ', in agreement.'}</p>` : ''}<div id="zp-chart"></div></div>`;
  }

  function matrix(p) {
    const f = p.first_hour, v = p.verdict;
    return `<h3>2. First-hour confirmation (9:30 to 10:30 AM ET)</h3><div class="zp-card"><div class="zp-head"><h4>Thesis: ${esc(p.thesis.text)}</h4>${chip(STATUS[v.status])}</div><p class="muted">Now: ${v.votes.RANGE} checks favour range, ${v.votes.UP} up, ${v.votes.DOWN} down.${f ? ` At 10:30, on candles alone: ${esc(STATUS[f.status][0].toLowerCase())}.` : ''}</p>
<div class="zp-scroll"><table class="zp-matrix"><thead><tr><th>Check</th><th>Favours range</th><th>Favours a break</th><th>Current reading</th><th>Leans</th></tr></thead><tbody>${p.checks.map(c => `<tr><td><b>${esc(c.name)}</b></td><td>${esc(c.range_rule)}</td><td>${esc(c.break_rule)}</td><td>${esc(c.reading)}</td><td>${chip(LEAN[c.lean])}</td></tr>`).join('')}</tbody></table></div>${p.option_delta_15m == null ? '' : `<p class="muted">Classified 0DTE delta flow, last 15 minutes: ${signed(p.option_delta_15m / 1e6, 1)}M dollars.</p>`}</div>`;
  }

  function setups(p) {
    return `<h3>3. If/then playbook (entries after 10:30 AM ET)</h3><div class="zp-setups">${p.playbook.map(s => `<div class="zp-card" data-setup="${esc(s.key)}"><div class="zp-head"><h4>${esc(s.name)}</h4>${chip(STATUS[s.status])}</div><div class="note">${esc(s.family)} · ${esc(s.note)}</div>
<ul>${s.conditions.map(c => `<li><i aria-label="${c.met === true ? 'met' : c.met === false ? 'not met' : 'no data'}">${c.met === true ? '✓' : c.met === false ? '✕' : '–'}</i>${esc(c.text)}</li>`).join('')}</ul>
<dl><dt>Then</dt><dd>${esc(s.action)}</dd><dt>Level</dt><dd>${num(s.trigger)} <span class="muted">(${esc(p.root)} ${num(s.trigger_futures)})</span></dd><dt>Targets</dt><dd>${s.targets.map(t => `${num(t.price)} <span class="muted">(${esc(p.root)} ${num(t.futures)})</span>`).join(', ') || 'None within the strike window'}</dd><dt>Exit if</dt><dd>${esc(s.invalidation_text)} <span class="muted">(${esc(p.root)} ${num(s.invalidation_futures)})</span></dd><dt>Hedging</dt><dd>${esc(s.hedge_text)}</dd></dl></div>`).join('')}</div>`;
  }

  async function chart(p) {
    const el = $('zp-chart');
    if (!el || !window.Plotly) return;
    if (!p.candles.length) { el.style.height = 'auto'; el.innerHTML = '<p class="note">The price chart appears once this session has five-minute candles.</p>'; return; }
    const x = p.candles.map(c => c[0]), colors = {call_wall: '#60a5fa', put_wall: '#f87171', gamma_flip: '#a78bfa', pin: '#94a3b8', max_pain: '#94a3b8'};
    const low = Math.min(...p.candles.map(c => c[3])), high = Math.max(...p.candles.map(c => c[2])), pad = Math.max((p.expected_move || 0) * 1.5, (high - low) * .75);
    // Levels sharing a price share one label; distant ones stay in the table.
    const lines = new Map();
    for (const l of p.levels) if (l.price != null && l.price > low - pad && l.price < high + pad) {
      const old = lines.get(l.price), name = l.name.replace(/ \(.*/, '');
      lines.set(l.price, {names: [...(old?.names || []), name], color: old?.color || colors[l.key]});
    }
    if (p.ib.high != null) for (const [k, name] of [[p.ib.high, 'Range high'], [p.ib.low, 'Range low']]) lines.set(k, {names: [...(lines.get(k)?.names || []), name], color: lines.get(k)?.color || '#64748b', dash: 'dot'});
    const sorted = [...lines].sort((a, b) => a[0] - b[0]);
    const values = [low, high, ...sorted.map(l => l[0])], bottom = Math.min(...values), top = Math.max(...values), margin = (top - bottom) * .06 || 1;
    // Keep labels at least 15 px apart on the plotted height.
    const hasDelta = p.cvd.length > 0, gap = (top - bottom + 2 * margin) * 15 / ((hasDelta ? .72 : 1) * 390);
    let previous = -Infinity;
    const annotations = sorted.map(([k, l]) => { const y = Math.max(k, previous + gap); previous = y; return {xref: 'paper', x: 1.005, xanchor: 'left', yref: 'y', y, text: esc(l.names.join(' / ')) + ' ' + num(k), showarrow: false, font: {size: 11, color: '#cbd5e1'}}; });
    const traces = [
      {type: 'candlestick', name: p.symbol, x, open: p.candles.map(c => c[1]), high: p.candles.map(c => c[2]), low: p.candles.map(c => c[3]), close: p.candles.map(c => c[4]), increasing: {line: {color: '#60a5fa', width: 1}}, decreasing: {line: {color: '#f87171', width: 1}}}];
    if (p.candles.some(c => c[5] != null)) traces.push({type: 'scatter', mode: 'lines', name: p.symbol + ' VWAP', x, y: p.candles.map(c => c[5]), line: {color: '#eab308', width: 2}});
    if (hasDelta) traces.push({type: 'scatter', mode: 'lines', name: p.root + ' cumulative delta', x: p.cvd.map(c => c[0]), y: p.cvd.map(c => c[1]), yaxis: 'y2', line: {color: '#94a3b8', width: 2}});
    const narrow = el.clientWidth < 600, grid = 'rgba(148,163,184,0.16)';
    await Plotly.react(el, traces, {
      paper_bgcolor: 'transparent', plot_bgcolor: 'transparent', font: {color: '#cbd5e1', size: 11}, margin: {l: 55, r: narrow ? 12 : 200, t: 10, b: 40}, hovermode: 'x unified', hoverlabel: {bgcolor: '#111827'},
      xaxis: {type: 'date', rangeslider: {visible: false}, gridcolor: grid, anchor: hasDelta ? 'y2' : 'y', tickformat: '%H:%M'},
      yaxis: {domain: hasDelta ? [.28, 1] : [0, 1], range: [bottom - margin, Math.max(top, previous) + margin], gridcolor: grid, title: {text: p.symbol}},
      ...(hasDelta ? {yaxis2: {domain: [0, .2], gridcolor: grid, tickformat: '~s', title: {text: p.root + ' CVD'}}} : {}),
      legend: {orientation: 'h', y: 1.08}, annotations: narrow ? [] : annotations, uirevision: p.symbol + p.session,
      shapes: sorted.map(([k, l]) => ({type: 'line', xref: 'paper', x0: 0, x1: 1, yref: 'y', y0: k, y1: k, line: {color: l.color, width: 1.5, dash: l.dash || 'dash'}}))
    }, {responsive: true, displayModeBar: false});
  }

  function draw() {
    if (!visible) return;
    $('zp-cards').innerHTML = SYMBOLS.map(summary).join('');
    const p = data?.results?.find(r => r.symbol === symbol), detail = $('zp-detail');
    if (!p) { detail.innerHTML = ''; return; }
    const age = p.overview_cached_at ? Date.now() / 1000 - p.overview_cached_at : 0;
    const issues = [...(p.is_zero_dte ? [] : ['Not a 0DTE expiry']), ...(p.qualified ? [] : ['Option inputs are not fully verified, so setups can arm but not trigger']), ...p.warnings, ...(age > 180 ? ['This plan is ' + Math.round(age / 60) + ' minutes old'] : [])];
    detail.innerHTML = `<p><b>${p.symbol}, ${esc(p.phase_label.toLowerCase())}</b> for ${esc(p.session)}, as of ${time(p.asof)}${p.close_et === '16:00' ? '' : `. Early close at ${esc(p.close_et)} ET`}</p>${issues.length ? `<p class="zp-card">${issues.map(esc).join('<br>')}</p>` : ''}` + snapshot(p) + matrix(p) + setups(p) +
      '<p class="note">Gamma assumes dealers are long calls and short puts. This is a model, not observed dealer positions. Option volume does not show direction or new positions. Check thresholds are rules of thumb, not tested probabilities. Nothing here places an order.</p>';
    chart(p).catch(e => { $('zp-status').textContent = 'Chart unavailable: ' + e.message; });
  }

  async function load(signal) {
    clearTimeout(poll);
    if (visible && !data) $('zp-status').textContent = 'Loading…';
    try {
      const response = await gexFetch('/gex/zero-dte' + (session ? '?session=' + encodeURIComponent(session) : ''), {cache: 'no-store', signal});
      const body = await response.json();
      if (!response.ok) { session = ''; throw Error(body.error || 'HTTP ' + response.status); }
      if (signal?.aborted) return;
      data = body;
      const select = $('zp-session');
      if (document.activeElement !== select) {
        select.innerHTML = body.sessions.map(d => `<option value="${esc(d)}">${esc(new Date(d + 'T12:00:00Z').toLocaleDateString('en-US', {timeZone: 'UTC', weekday: 'short', month: 'short', day: 'numeric'}))}</option>`).join('');
        select.value = body.session;
      }
      $('zp-status').textContent = [body.pending ? 'Updating ' + body.pending_symbols.join(', ') : 'Updated ' + time(body.snapshot_at * 1000), ...body.errors.map(e => e.symbol + ': ' + e.error)].join(' · ');
      draw();
      if (body.pending && gexRefresh.isActive('plan')) poll = setTimeout(() => gexRefresh.isActive('plan') && gexRefresh.request('plan'), (body.retry_after || 2) * 1000);
    } catch (e) {
      if (e.name === 'AbortError') return;
      $('zp-status').textContent = 'Could not load the playbook: ' + e.message;
      throw e;
    }
  }
  // Provider reads are heavy: this view refreshes only while it is open.
  gexRefresh.register('plan', '0DTE Playbook', signal => visible ? load(signal) : Promise.resolve());
  root.addEventListener('click', e => { const card = e.target.closest('[data-symbol]'); if (card) { symbol = card.dataset.symbol; draw(); } });
  // Labels beside the plot need room, so redraw when the width class changes.
  let narrow = innerWidth < 700;
  window.addEventListener('resize', () => { if (narrow !== innerWidth < 700) { narrow = innerWidth < 700; draw(); } });
  $('zp-session').onchange = e => { session = e.target.value; data = null; e.target.blur(); draw(); gexRefresh.request('plan'); };
  $('zp-refresh').onchange = e => gexRefresh.setOverride('plan', e.target.value);
  $('zp-manual').onclick = () => gexRefresh.request('plan');
  $('global-stop').addEventListener('click', () => clearTimeout(poll));
  window.addEventListener('pagehide', () => clearTimeout(poll));
  const hide = () => { visible = false; clearTimeout(poll); root.classList.add('hidden'); $('plan-tab').classList.remove('active'); };
  window.addEventListener('gex-tab-change', hide);
  window.addEventListener('gex-plan-open', hide);
  $('plan-tab').onclick = () => {
    window.dispatchEvent(new Event('gex-plan-open'));
    visible = true;
    for (const id of ['gex-panel', 'flow-panel']) $(id).classList.add('hidden');
    for (const id of ['gex-tab', 'flow-tab', 'next-flow-tab']) $(id).classList.remove('active');
    root.classList.remove('hidden'); $('plan-tab').classList.add('active');
    gexRefresh.setActive('plan'); draw(); gexRefresh.request('plan');
  };
})();
