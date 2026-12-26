"""Real Chromium check of the Market Read tab on synthetic sessions.
Run: python tests/visual/check_market_read.py --out visual-results
Production page, script, rules and saved table (temporary database); no provider.
"""
import argparse, json, sys, tempfile, threading, urllib.request
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT/'tests')]
import gex_flow_fixture as fx
from gex_route_fixture import create_route_app
from oiapp.services import gex_flow_read as flow

APP = create_route_app()
MINUTES = 150


def turn(m):
    """Morning range, a rejection at the call wall, then a break of the put wall."""
    if m < 60:
        return 690.4+1.1*((m % 24)/12 if m % 24 < 12 else 2-(m % 24)/12)
    return 692.7-(m-60)*.075 if m > 66 else 692.7


def tape(m, price):
    base = [(k, kind, 160, 160) for k in range(round(price)-2, round(price)+3) for kind in ('call', 'put')]
    if m < 66:
        return base+[(693, 'call', 80, 420), (688, 'put', 60, 300)]
    return base+[(round(price)-1, 'put', 1500, 250), (687, 'put', 900, 150)]


def squeeze(m):
    return 690+m*.05


def calls(m, price):
    return [*fx.quiet(m, price), (693, 'call', 2600, 300)]


def es(symbol, m):
    down = m > 66
    if symbol == 'QQQ':
        return dict(available=False, root='NQ', note='TimeoutError')
    return dict(available=True, root='ES', last=6900., lean='DOWN' if down else 'NONE', share=-.09 if down else .01, pace=1.6, vwap='BELOW' if down else 'ROTATING',
                night=dict(high=6962.5, low=6911.25, change_pct=.18, relative_volume=1.2, location='inside the prior cash range'), high=692.2, low=687.6,
                oi=dict(label='New longs added', change=12000, date='2026-12-24'))


def build(path):
    rows = fx.chain()
    for symbol, price, trades in (('SPY', turn, tape), ('QQQ', squeeze, calls)):
        for m in range(1, MINUTES+1):
            flow.record(path, symbol, fx.collector(m, price, trades),
                        lambda known: dict(rows=rows, futures=es(symbol, m), asof=None, night=dict(oi=flow.nearest(rows, 690), kind='overnight', asof='2026-12-28T07:30:00-05:00')), fx.OPEN+60*m+5)


def main(out):
    out.mkdir(parents=True, exist_ok=True)
    plotly = out/'plotly.min.js'
    if not plotly.exists():
        urllib.request.urlretrieve('https://cdn.plot.ly/plotly-2.35.2.min.js', plotly)
    folder = tempfile.TemporaryDirectory()
    path = str(Path(folder.name)/'t.db')
    build(path)
    state = dict(recording=True)
    now = datetime.fromtimestamp(fx.OPEN+60*MINUTES+30, flow.ET)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args): pass

        def reply(self, body, kind='application/json'):
            self.send_response(200)
            self.send_header('Content-Type', kind+'; charset=utf-8')
            self.end_headers()
            self.wfile.write((body if isinstance(body, str) else json.dumps(body, allow_nan=False)).encode())

        def result(self):
            status = dict(SPY='collecting', QQQ='collecting', IWM='collecting') if state['recording'] else {}
            return dict(recording=state['recording'], **flow.read(path, now, status))

        def do_POST(self):
            state['recording'] = json.loads(self.rfile.read(int(self.headers['Content-Length'])))['enabled']
            self.reply(self.result())

        def do_GET(self):
            url = urlparse(self.path).path
            if url == '/gex/flow-read':
                self.reply(self.result())
            elif url in ('/gex/market-overview', '/gex/market-overview.js', '/gex/delta-flow.js') and 'format=json' not in self.path:
                with APP.test_client() as client:
                    response = client.get(self.path)
                    self.reply(response.get_data(as_text=True).replace('https://cdn.plot.ly/plotly-2.35.2.min.js', '/plotly.js'), response.mimetype)
            elif url.startswith('/static/'):
                self.reply((ROOT/'oiapp'/url[1:]).read_text(), 'application/javascript')
            elif url == '/plotly.js':
                self.reply(plotly.read_text(), 'application/javascript')
            else:
                self.reply(dict(results=[], rows=[], errors=[], sessions=[], pending=False, enabled=True, day='2026-12-28'))

    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page, errors = browser.new_page(viewport=dict(width=1440, height=1000), device_scale_factor=2), []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.clock.set_fixed_time(now)
        page.goto(f'http://127.0.0.1:{server.server_port}/gex/market-overview')
        page.locator('#read-tab').click()
        page.wait_for_selector('#mr-chart .main-svg', timeout=10000)
        assert not page.locator('#gex-panel').is_visible()
        for symbol, words in (('SPY', 'Down'), ('QQQ', 'Up through the call wall')):
            page.locator(f'.mr-cards [data-symbol={symbol}]').click()
            assert words in page.locator('#mr-detail .mr-headline').inner_text()
            for width, height in ((1440, 1000), (390, 844)):
                page.set_viewport_size(dict(width=width, height=height))
                page.wait_for_timeout(600)
                page.locator('#read-panel').screenshot(path=str(out/f'read-{symbol}-{width}.png'))
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth'), (symbol, width, page.evaluate("[...document.querySelectorAll('body *')].filter(e=>e.getBoundingClientRect().right>innerWidth+1).slice(0,8).map(e=>e.tagName+'#'+e.id+'.'+e.className)"))
            page.set_viewport_size(dict(width=1440, height=1000))
        assert 'options and price only' in page.locator('#mr-detail').inner_text(), 'QQQ has no futures here'
        assert '%' not in page.locator('#mr-detail h3:has-text("Has this read worked?") + div tbody').inner_text(), 'no rate from one day'
        page.locator('.mr-cards [data-symbol=IWM]').click()
        assert 'first reading appears' in page.locator('#mr-detail').inner_text()
        page.locator('#mr-record').uncheck()
        page.wait_for_function("document.querySelector('#mr-detail').innerText.includes('Recording is off')")
        # Tabs exclude each other in both directions.
        for tab, panel in (('plan', 'plan'), ('read', 'read'), ('flow', 'flow'), ('read', 'read'), ('gex', 'gex')):
            page.locator(f'#{tab}-tab').click()
            shown = [name for name in ('read', 'plan', 'flow', 'gex') if page.locator(f'#{name}-panel').is_visible()]
            assert shown == [panel], (tab, shown)
        assert not errors, errors
        browser.close()
    print('Market Read visual checks passed')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--out', type=Path, default=Path('visual-results'))
    main(parser.parse_args().out)
