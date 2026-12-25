"""Real Chromium check of the 0DTE Playbook tab on synthetic plans.
Run: python tests/visual/check_zero_dte.py --out visual-results
Production page, scripts and plan rules; never contacts a provider or database.
"""
import argparse, json, math, sys, threading, time, urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT/'tests')]
import zero_dte_fixture as fx
from gex_route_fixture import create_route_app
from oiapp.services.zero_dte_plan import build

APP = create_route_app()
rejection = lambda m: 690+(2.9 if m % 60 == 45 else 1.6 if m % 60 == 40 else .1*math.sin(m))


def named(plan, symbol, root):
    return dict(plan, symbol=symbol, root=root, overview_cached_at=time.time())


SCENES = {
    'premarket': lambda: [named(build(fx.inputs(fx.at(9), None)), s, r) for s, r in (('SPY', 'ES'), ('QQQ', 'NQ'), ('IWM', 'RTY'))],
    'live': lambda: [named(build(fx.inputs(fx.at(11, 25), rejection, volume=fx.strike_volume())), 'SPY', 'ES'),
                     named(build(fx.inputs(fx.at(11), lambda m: 689-m*.05, night=687.5, call_oi=8000, put_oi=40000, volume=fx.strike_volume(put_at=684), pace=2.)), 'QQQ', 'NQ')],
    'degraded': lambda: [named(build(fx.inputs(fx.at(11), lambda m: 690, futures_bars=None, rows=[], live_rows=[], baseline=None, iv_atm=None, quality=None,
                         oi=dict(change=None, note='No saved futures OI table.'), index=dict(symbol='SPX', error='Unavailable'), warnings=['<b>/ES</b> candles unavailable.'])), 'SPY', 'ES')],
}
scene = 'premarket'


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass

    def do_GET(self):
        path, kind, status = urlparse(self.path).path, 'application/json', 200
        if path == '/gex/zero-dte':
            rows = SCENES[scene]()
            body = dict(results=rows, errors=[] if scene != 'live' else [dict(symbol='IWM', error='No price available for IWM')], pending=False, pending_symbols=[],
                        snapshot_at=time.time(), retry_after=2, session='2026-12-28', sessions=['2026-12-28', '2026-12-29'])
        elif path in ('/gex/market-overview', '/gex/market-overview.js', '/gex/delta-flow.js') and 'format=json' not in self.path:
            with APP.test_client() as client:
                response = client.get(self.path)
                kind, body = response.mimetype, response.get_data(as_text=True).replace('https://cdn.plot.ly/plotly-2.35.2.min.js', '/plotly.js')
        elif path.startswith('/static/'):
            kind, body = 'application/javascript', (ROOT/'oiapp'/path[1:]).read_text()
        elif path == '/plotly.js':
            kind, body = 'application/javascript', PLOTLY.read_text()
        else:
            body = dict(results=[], rows=[], errors=[], pending=False, enabled=True, day='2026-12-28')
        self.send_response(status)
        self.send_header('Content-Type', kind+'; charset=utf-8')
        self.end_headers()
        self.wfile.write((body if isinstance(body, str) else json.dumps(body, allow_nan=False)).encode())


def main(out):
    global PLOTLY, scene
    out.mkdir(parents=True, exist_ok=True)
    PLOTLY = out/'plotly.min.js'
    if not PLOTLY.exists():
        urllib.request.urlretrieve('https://cdn.plot.ly/plotly-2.35.2.min.js', PLOTLY)
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        for name in SCENES:
            scene = name
            page, errors = browser.new_page(viewport=dict(width=1440, height=1000)), []
            page.on('pageerror', lambda e: errors.append(str(e)))
            page.goto(f'http://127.0.0.1:{server.server_port}/gex/market-overview')
            page.locator('#plan-tab').click()
            page.wait_for_selector('[data-setup="fade_call"]')
            assert not page.locator('#gex-panel').is_visible() and not page.locator('#flow-panel').is_visible()
            assert page.locator('.zp-matrix tbody tr').count() == 9
            for symbol in ('SPY', 'QQQ') if name == 'live' else ('SPY',):
                page.locator(f'.zp-cards [data-symbol={symbol}]').click()
                for width, height in ((1440, 1000), (390, 844)):
                    page.set_viewport_size(dict(width=width, height=height))
                    page.wait_for_timeout(500)
                    page.locator('#plan-panel').screenshot(path=str(out/f'plan-{name}-{symbol}-{width}.png'))
                    assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'), (name, width)
                page.set_viewport_size(dict(width=1440, height=1000))
            if name == 'live':
                page.locator('.zp-cards [data-symbol=SPY]').click()
                assert 'Triggered' in page.locator('[data-setup="fade_call"]').inner_text()
                assert 'No price available for IWM' in page.locator('.zp-cards [data-symbol=IWM]').inner_text()
            if name == 'degraded':
                assert page.locator('#zp-detail b', has_text='/ES').count() == 0, 'provider text must be escaped'
                assert 'Triggered' not in page.locator('#zp-detail').inner_text()
            # The other tabs still work and hide the playbook.
            page.locator('#flow-tab').click()
            assert page.locator('#flow-panel').is_visible() and not page.locator('#plan-panel').is_visible()
            page.locator('#plan-tab').click()
            assert page.locator('#plan-panel').is_visible() and not page.locator('#flow-panel').is_visible()
            page.locator('#gex-tab').click()
            assert page.locator('#gex-panel').is_visible() and not page.locator('#plan-panel').is_visible()
            assert not errors, errors
            page.close()
        browser.close()
    print('0DTE playbook visual checks passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, default=Path('visual-results'))
    main(parser.parse_args().out)
