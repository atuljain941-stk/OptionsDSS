/* User-defined query composition. No scanning or provider IO on editor actions. */
(() => {
  const $ = id => document.getElementById(id);
  let rows = [], current = null, loaded = false;
  const seed = `lookback(
  StrongCandle()
  AND (
    (side = "bear" AND close < open
      AND close < Shift(SupportLower(pivot), 1)
      AND Shift(close, 1) >= Shift(SupportLower(pivot), 1))
    OR
    (side = "bull" AND close > open
      AND close > Shift(ResistanceUpper(pivot), 1)
      AND Shift(close, 1) <= Shift(ResistanceUpper(pivot), 1))
  ), bars
)`;
  async function api(path = '', method = 'GET', data) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 15000);
    try {
      const r = await fetch('/scanner-builder/api/custom-primitives' + path, {
        method, signal: controller.signal, headers: {'Content-Type': 'application/json'},
        ...(data === undefined ? {} : {body: JSON.stringify(data)})
      });
      const d = await r.json();
      if (!r.ok) throw Error(d.error || 'Primitive request failed');
      return d;
    } finally { clearTimeout(timer); }
  }
  function status(message, error = false) {
    $('cp-status').textContent = message;
    $('cp-status').style.color = error ? '#f87171' : 'var(--muted,#94a3b8)';
  }
  function edit(row) {
    current = row || null;
    $('cp-name').value = row?.name || 'StrongSRBreak';
    $('cp-name').readOnly = !!row;
    $('cp-parameters').value = row?.parameters ?? 'side="bear", tf="selected", bars=1, pivot=10';
    $('cp-body').value = row?.body ?? seed;
    $('cp-description').value = row?.description || '';
    $('cp-delete').disabled = !row;
    $('cp-select').value = row?.name || '';
    status(row ? `Editing ${row.name} · revision ${row.revision}. Changes affect every caller on its next run.` : 'New definition; save it before using its call.');
  }
  async function reload(selected) {
    rows = (await api()).primitives || [];
    $('cp-select').replaceChildren(new Option('New primitive', ''), ...rows.map(r => new Option(r.name, r.name)));
    loaded = true;
    if (selected) edit(rows.find(r => r.name.toLowerCase() === selected.toLowerCase()));
  }
  function payload() {
    return {name: $('cp-name').value.trim(), description: $('cp-description').value.trim(),
      parameters: $('cp-parameters').value.trim(), body: $('cp-body').value.trim(),
      ...(current ? {revision: current.revision} : {})};
  }
  async function action(fn) {
    const buttons = ['cp-save','cp-validate','cp-delete','cp-new','cp-from-query','cp-insert'].map($);
    buttons.forEach(b => b.disabled = true);
    try { await fn(); } catch (e) { status(e.name === 'AbortError' ? 'Request timed out; reload to check whether a save completed.' : e.message, true); }
    finally { buttons.forEach(b => b.disabled = false); $('cp-delete').disabled = !current; }
  }
  function init() {
    if (!$('customPrimitivePanel')) return;
    edit(null);
    $('customPrimitivePanel').addEventListener('toggle', () => {
      if ($('customPrimitivePanel').open && !loaded) action(() => reload());
    });
    $('cp-select').onchange = () => edit(rows.find(r => r.name === $('cp-select').value));
    $('cp-new').onclick = () => edit(null);
    $('cp-from-query').onclick = () => { $('cp-body').value = $('queryText').value; status('Query copied. Replace tunable constants with your parameter names.'); };
    $('cp-validate').onclick = () => action(async () => { await api('/validate', 'POST', payload()); status('Definition valid. No market data was fetched and no scan ran.'); });
    $('cp-save').onclick = () => action(async () => {
      const d = await api('', 'POST', payload());
      await reload(d.primitive.name);
      if (typeof loadCatalog === 'function') await loadCatalog();
      status(`Saved ${current.name} · revision ${current.revision}. Available in autocomplete and queries.`);
    });
    $('cp-insert').onclick = () => {
      if (!current) return status('Save this primitive before inserting its call.', true);
      const call = `${current.name}()`;
      if (typeof replaceAutocompleteFragment === 'function') replaceAutocompleteFragment(call, `Inserted ${call}`, current.name.length + 1);
      else $('queryText').value += call;
    };
    $('cp-delete').onclick = () => action(async () => {
      if (!current || !confirm(`Delete ${current.name}? Ad hoc queries and alert sources referencing it will fail until updated.`)) return;
      await api('/' + encodeURIComponent(current.name), 'DELETE', {revision: current.revision});
      await reload(); edit(null);
      if (typeof loadCatalog === 'function') await loadCatalog();
      status('Primitive deleted.');
    });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})();
