(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  let busy = false;
  async function api(url, body) {
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 45000);
    try {
      const response = await fetch(url, {method: body === undefined ? 'GET' : 'POST',
        headers: {'Content-Type': 'application/json'}, cache: 'no-store', signal: controller.signal,
        ...(body === undefined ? {} : {body: JSON.stringify(body)})});
      const result = await response.json();
      if (!response.ok) throw new Error(result.error || `HTTP ${response.status}`);
      return result;
    } finally { clearTimeout(timer); }
  }
  function show(data) {
    $('message').textContent = data.error || `${data.ok ? 'PASS' : 'FAIL'}${data.tested_at ? ' · ' + new Date(data.tested_at).toLocaleString() : ''}${data.credentials ? ' · ' + data.credentials : ''}`;
    $('message').className = data.ok ? 'pass' : 'fail';
    $('results').replaceChildren();
    const rows = data.results || (data.detail ? [{name: data.source || 'Result', status: data.ok ? 'pass' : 'fail', ...data}] : []);
    for (const row of rows) {
      const box = document.createElement('div'); box.className = 'result';
      const title = document.createElement('strong'); title.className = row.status;
      title.textContent = `${row.status.toUpperCase()} · ${row.name}${row.http_status ? ' · HTTP ' + row.http_status : ''}`;
      box.append(title);
      for (const text of [row.detail, row.hint, row.price ? 'SPY: ' + row.price : '',
        row.timestamp ? 'Provider timestamp: ' + row.timestamp : '', row.candles ? 'Candles: ' + row.candles : '']) {
        if (text) { const p = document.createElement('p'); p.textContent = text; box.append(p); }
      }
      $('results').append(box);
    }
  }
  async function refreshStatus() {
    const data = await api('/connections/api/market-data');
    $('connectionStatus').textContent = `${data.configured ? 'Credentials saved; authentication needs testing.' : 'Credentials missing.'} Environment: ${data.environment}. SDK: ${data.sdk_version}. Secret: ${data.credential_sources.client_secret}; token: ${data.credential_sources.refresh_token}.`;
    $('fallback').checked = data.fallback_enabled;
    $('fallback').disabled = busy;
  }
  function entered() {
    const client_secret = $('clientSecret').value.trim(), refresh_token = $('refreshToken').value.trim();
    if (!client_secret || !refresh_token) throw new Error('Enter both the Client Secret and Refresh Token.');
    return {client_secret, refresh_token};
  }
  async function action(work) {
    if (busy) return;
    busy = true;
    document.querySelectorAll('button, input').forEach(el => { el.disabled = true; });
    $('message').className = 'muted'; $('message').textContent = 'Checking…'; $('results').replaceChildren();
    try { show(await work()); }
    catch (error) { show({ok: false, error: error.name === 'AbortError' ? 'Request timed out. Retry after the current test finishes.' : error.message}); }
    finally {
      busy = false;
      document.querySelectorAll('button, input').forEach(el => { el.disabled = false; });
      try { await refreshStatus(); } catch (_) { /* keep the diagnostic result visible */ }
    }
  }
  $('testSaved').onclick = () => action(() => api('/connections/api/market-data/test', {use_saved: true}));
  $('testEntered').onclick = () => action(() => api('/connections/api/market-data/test', {use_saved: false, ...entered()}));
  $('testYahoo').onclick = () => action(() => api('/connections/api/market-data/yahoo-test', {}));
  $('credentials').onsubmit = event => {
    event.preventDefault();
    action(async () => {
      const data = await api('/realtime/config', entered());
      if (!data.ok) throw new Error(data.error || 'Save failed');
      $('clientSecret').value = ''; $('refreshToken').value = '';
      if (data.still_connecting) return {ok: true, detail: 'Credentials saved; connection still pending. Run Test saved Tastytrade connection shortly.'};
      if (data.feed_start_error) return {ok: false, detail: 'Credentials saved. '+data.feed_start_error};
      return api('/connections/api/market-data/test', {use_saved: true});
    });
  };
  $('fallback').onchange = () => action(async () => {
    const enabled = $('fallback').checked;
    await api('/connections/api/market-data/fallback', {enabled});
    return {ok: true, detail: `Automatic Yahoo price fallback ${enabled ? 'enabled' : 'disabled'} and saved.`};
  });
  refreshStatus().catch(error => show({ok: false, error: 'Could not read connection settings: '+error.message}));
})();
