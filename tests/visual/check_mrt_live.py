"""Real Chromium against production MRT routes and JS, with isolated saved data."""
import argparse
import importlib
import json
from pathlib import Path
import sys
import threading

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import mrt_live_regression as fixture
from flask import Flask
from playwright.sync_api import sync_playwright
from werkzeug.serving import make_server


def run(out):
    out.mkdir(parents=True, exist_ok=True)
    fixture.monitor.install()
    fixture.registry.set_global_pause(True)
    fixture.registry.set_enabled("momentum_radar", True)

    def assert_isolated():
        assert fixture.registry.is_globally_paused()
        assert not fixture.registry.is_enabled("momentum_radar")
    app = Flask(__name__, template_folder=str(fixture.ROOT/"templates"),
                static_folder=str(fixture.ROOT/"oiapp/static"), static_url_path="/static")
    app.register_blueprint(importlib.import_module(fixture.PKG+".scanners.mrt_monitor").bp)
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    errors = []
    results = []
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page(viewport=dict(width=1366, height=768))
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"http://127.0.0.1:{server.server_port}/mrt-live/")
            page.wait_for_function("document.querySelector('#runtime').textContent==='Monitoring OFF'")
            page.locator("#settings summary").click()
            page.locator("#newSymbol").fill("MNQ1!")
            page.locator("#add").click()
            page.locator('[data-tf="4h"]').check()
            page.locator("#stock_session").select_option("regular")
            page.locator("#show_developing").uncheck()
            page.locator("#save").click()
            page.wait_for_function("document.querySelector('#dirty').textContent===''")
            page.reload()
            page.wait_for_function("document.querySelector('#symbols').textContent.includes('/MNQ')")
            assert page.locator('[data-tf="4h"]').is_checked()
            assert page.locator("#stock_session").input_value() == "regular"
            assert not page.locator("#show_developing").is_checked()
            page.locator("#settings summary").click()
            page.locator("#stock_session").select_option("extended")
            page.locator("#show_developing").check()
            page.locator("#save").click()
            page.wait_for_function("document.querySelector('#dirty').textContent===''")
            page.reload()
            page.wait_for_function("document.querySelector('#symbols').textContent.includes('/MNQ')")
            assert page.locator("#stock_session").input_value() == "extended"
            assert page.locator("#show_developing").is_checked()
            page.locator("#monitoring").check()
            page.wait_for_function("document.querySelector('#runtime').textContent==='Monitoring enabled'")
            assert page.locator("#backgroundStatus").inner_text() == "Other background jobs paused"
            assert_isolated()
            page.reload()
            page.wait_for_function("document.querySelector('#monitoring').checked")
            assert fixture.monitor.view()["running"]
            assert_isolated()
            assert not page.locator("#telegram").is_checked()
            page.locator("#telegram").check()
            page.wait_for_function("document.querySelector('#message').textContent==='Settings saved.'")
            page.reload()
            page.wait_for_function("document.querySelector('#telegram').checked")
            page.locator("#telegram").uncheck()
            page.wait_for_function("document.querySelector('#message').textContent==='Settings saved.'")
            # Synthetic saved state exercises escaping and historical presentation;
            # no provider requests or notifications occur in this fixture server.
            b, setup = fixture.sequence()
            setup, events = fixture.engine.advance(setup, b)
            cfg = fixture.monitor.view()["config"]
            with fixture.monitor.db() as c:
                ident = c.execute("INSERT INTO mrt_live_setups(symbol,tf,created,state,body) VALUES(?,?,?,?,?)",
                        (setup["symbol"], setup["tf"], setup["created"], setup["state"], json.dumps(setup))).lastrowid
                for event in events:
                    fixture.monitor.record(c, ident, setup, event, cfg, fixture.NOW)
                item = dict(symbol="SPY", calendar="NYSE", session="extended")
                checked = fixture.datetime.now(fixture.timezone.utc).isoformat()
                health = dict(status="Current completed candles", checked=checked, bar=fixture.NOW.isoformat(),
                              start=(fixture.NOW-fixture.timedelta(hours=1)).isoformat(), contract="SPY",
                              session="extended", policy=fixture.data.policy(item, "1h"),
                              diff=-18.5, rsi14=30., rsi_ema90=48.5, price=100.,
                              developing=dict(diff=-9.5, rsi14=39., rsi_ema90=48.5, price=101.2,
                                              bar=(fixture.NOW+fixture.timedelta(hours=1)).isoformat()))
                c.execute("INSERT INTO mrt_live_health VALUES('SPY','1h',?)", (json.dumps(health),))
            page.locator("#refresh").click()
            page.wait_for_function("document.querySelectorAll('#events tr').length===3")
            assert "Extended hours" in page.locator("#health").inner_text()
            assert "-9.5 developing" in page.locator("#health").inner_text()
            page.locator("#showClosed").check()
            assert "ENTRY TRIGGER" in page.locator("#setups").inner_text()
            assert "Completed close above the pullback high" in page.locator("#setups").inner_text()
            page.locator("#filter").fill("ENTRY TRIGGER")
            assert page.locator("#events tr").count() == 1
            page.locator("#filter").fill("")
            for width, height in [(1366,768), (1920,1080), (390,844)]:
                page.set_viewport_size(dict(width=width, height=height))
                page.screenshot(path=str(out/f"mrt-live-{width}.png"), full_page=True)
                measurements = page.evaluate("""()=>({width:innerWidth,documentWidth:document.documentElement.scrollWidth,
                  headerHeight:document.querySelector('header').getBoundingClientRect().height})""")
                assert measurements["documentWidth"] <= width, measurements
                results.append(measurements)
            page.locator("#settings summary").click()
            for width, height in [(1366,768), (390,844)]:
                page.set_viewport_size(dict(width=width, height=height))
                page.screenshot(path=str(out/f"mrt-settings-{width}.png"), full_page=True)
                assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
            page.locator("#monitoring").uncheck()
            page.wait_for_function("document.querySelector('#runtime').textContent==='Monitoring OFF'")
            assert not fixture.registry.is_enabled(fixture.monitor.KEY)
            assert_isolated()
            page.reload()
            page.wait_for_function("document.querySelector('#runtime').textContent==='Monitoring OFF'")
            assert not page.locator("#telegram").is_checked()
            assert not errors, errors
            results.append(dict(chromium=browser.version, errors=errors, persistent_switches=True,
                                saved_symbols=True, alert_filter=True, global_pause_preserved=True,
                                session_setting_persisted=True, developing_reading_labeled=True,
                                unrelated_job_stayed_paused=True, live_provider_verified=False))
            browser.close()
    except BaseException as exc:
        if "page" in locals() and not page.is_closed():
            page.screenshot(path=str(out/"failure.png"), full_page=True)
        (out/"report.json").write_text(json.dumps(dict(error=str(exc), page_errors=errors), indent=2))
        raise
    finally:
        server.shutdown()
    (out/"report.json").write_text(json.dumps(results, indent=2))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, default=Path("mrt-visual-results"))
    run(parser.parse_args().out)
