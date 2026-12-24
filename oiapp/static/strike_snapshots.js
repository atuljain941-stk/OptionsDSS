(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  if (!$('strike-archive')) return;
  let busy = false;
  const enabled = $('strike-archive-enabled'), day = $('strike-archive-day');
  async function refresh(body) {
    if (busy) return;
    busy = true; enabled.disabled = true;
    const controller = new AbortController(), timer = setTimeout(() => controller.abort(), 10000);
    try {
      const query = new URLSearchParams(day.value ? {day: day.value} : {});
      const response = await fetch('/gex/strike-snapshots?' + query, {
        method: body === undefined ? 'GET' : 'POST', cache: 'no-store', signal: controller.signal,
        ...(body === undefined ? {} : {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)})
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || 'Recorder status unavailable');
      enabled.checked = data.enabled;
      if (!day.value) day.value = data.day;
      $('strike-archive-export').href = '/gex/strike-snapshots?download=1&day=' + encodeURIComponent(day.value);
      const rows = data.rows || [];
      $('strike-archive-status').textContent = (data.enabled ? 'Recorder ON' : 'Recorder OFF') +
        ' · ' + rows.filter(r => r.status === 'OBSERVED' || r.status === 'PARTIAL').length +
        ' symbol snapshots saved on ' + data.day + ' · intervals use actual capture timestamps';
      const table = document.createElement('table');
      table.style.cssText = 'width:100%;text-align:left;border-spacing:8px';
      const header = table.insertRow();
      for (const text of ['Symbol', 'Scheduled ET', 'Captured ET', 'Expiry', 'ATM', 'Price', 'Change %', 'Session VWAP', 'Contracts', 'Status']) {
        const cell = document.createElement('th'); cell.textContent = text; header.append(cell);
      }
      for (const r of rows.slice(0, 12)) {
        const row = table.insertRow();
        const stamp = v => v ? new Date(v).toLocaleTimeString('en-US', {timeZone: 'America/New_York'}) : '—';
        const p = r.underlying || {}, number = v => typeof v === 'number' ? v.toFixed(2) : '—';
        for (const text of [r.symbol, stamp(r.slot), stamp(r.captured_at), r.expiry || '—',
          r.atm ?? '—', number(p.price), number(p.change_pct_since_previous), number(p.session_vwap),
          `${r.contracts}/42`, r.status + (r.window_changed ? ' · window moved' : '')]) {
          const cell = row.insertCell(); cell.textContent = text;
        }
        row.title = [r.error, p.vwap_method, p.coverage, ...(r.warnings || [])].filter(Boolean).join(' · ');
      }
      $('strike-archive-history').replaceChildren(rows.length ? table : document.createTextNode('No observations saved for this date. Collection requires the app running during the scheduled session window.'));
    } catch (error) {
      $('strike-archive-status').textContent = error.name === 'AbortError' ? 'Recorder status request timed out' : error.message;
      // A failed write must not display an unconfirmed switch state.
      if (body !== undefined) enabled.checked = !body.enabled;
    } finally {
      clearTimeout(timer); busy = false; enabled.disabled = false;
    }
  }
  enabled.onchange = () => refresh({enabled: enabled.checked});
  day.onchange = () => refresh();
  $('strike-archive-refresh').onclick = () => refresh();
  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 60000);
})();
