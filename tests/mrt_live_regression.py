"""Isolated MRT tests: synthetic candles, temporary DB, no live subscriptions."""
import ast
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import importlib
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import patch, MagicMock

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
TMP = tempfile.TemporaryDirectory()
PKG = "mrt_test_app"
for name, path in ((PKG, ROOT/"oiapp"), (PKG+".services", ROOT/"oiapp/services"),
                   (PKG+".scanners", ROOT/"oiapp/scanners")):
    module = types.ModuleType(name)
    module.__path__ = [str(path)]
    sys.modules[name] = module
config = types.ModuleType(PKG+".config")
config.DB_PATH = TMP.name+"/mrt.db"
config._SQLITE_CONNECT = sqlite3.connect
sys.modules[config.__name__] = config
engine = importlib.import_module(PKG+".services.mrt_monitor_engine")
data = importlib.import_module(PKG+".services.mrt_monitor_data")
monitor = importlib.import_module(PKG+".services.mrt_monitor")
registry = monitor.job_registry
scheduler = types.ModuleType(PKG+".services.unified_scheduler")
scheduler.register = lambda *a, **k: None
sys.modules[scheduler.__name__] = scheduler
NOW = datetime(2026, 12, 18, 15, 0, 10, tzinfo=timezone.utc)


def frame(count=650):
    rng = np.random.default_rng(5)
    close = 100+np.cumsum(rng.normal(0, .4, count))
    return pd.DataFrame(dict(Open=close-.1, High=close+.5, Low=close-.5, Close=close),
                        index=pd.date_range(end=NOW-timedelta(minutes=1), periods=count, freq="h"))


def sequence(sign=1):
    hi = [110,112,115,112,110,111,113,110,108,109,110,108,106,108,111,114,113,112,110,111,112,114,116]
    lo = [108,110,112,109,107,108,110,107,104,106,107,104,101,104,108,111,110,108,106,108,109,111,113]
    b = pd.DataFrame(dict(Open=[x-.7 for x in hi], High=hi, Low=lo, Close=[x-.5 for x in hi]),
                     index=pd.date_range(end=NOW-timedelta(seconds=10), periods=len(hi), freq="5min"))
    if sign < 0:
        original = b.copy()
        b.Open, b.Close = 300-original.Open, 300-original.Close
        b.High, b.Low = 300-original.Low, 300-original.High
    snap = dict(sign=sign, diff=-22*sign, bar=b.index[12].isoformat())
    p = engine.candidate("SPY", "1h", "5m", snap, 600, "SPY")
    return b, p


class Indicators(unittest.TestCase):
    def test_incremental_exactly_matches_established_engine(self):
        b = frame(800)
        seeded, _ = engine.readings(b.head(650))
        updated, actual = engine.readings(b, seeded)
        _, expected = engine.readings(b)
        for key in expected:
            if key != "bar":
                self.assertAlmostEqual(actual[key], expected[key], places=10, msg=key)
        self.assertEqual(updated["count"], 800)
        same, again = engine.readings(b, updated)
        self.assertEqual(same, updated)
        self.assertEqual(again, actual)

    def test_math_parity_with_scanner_builder(self):
        tree = ast.parse((ROOT/"oiapp/scanners/scanner_builder.py").read_text())
        defs = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ("_ema", "_rsi", "_true_range", "_atr_series")]
        ns = {"pd": pd}
        exec(compile(ast.Module(body=defs, type_ignores=[]), "scanner_helpers", "exec"), ns)
        b = frame()
        _, r = engine.readings(b)
        rsi = ns["_rsi"](b.Close, 14)
        self.assertAlmostEqual(r["diff"], (rsi-ns["_ema"](rsi, 90)).iloc[-1], places=10)
        self.assertAlmostEqual(r["price_atr"], ((b.Close-ns["_ema"](b.Close, 13))/ns["_atr_series"](b.High, b.Low, b.Close)).iloc[-1], places=10)

    def test_threshold_inclusive_and_signed_optional_distances(self):
        cfg = deepcopy(monitor.DEFAULT)
        for sign in (1, -1):
            snap = dict(diff=-20*sign, price_atr=-2*sign, gap_atr=-.5*sign)
            self.assertEqual(engine.direction(snap, cfg), sign)
            cfg.update(use_price=True, use_gap=True, stretch_mode="both")
            self.assertEqual(engine.direction(snap, cfg), 0)
            cfg["stretch_mode"] = "either"
            self.assertEqual(engine.direction(snap, cfg), sign)
            snap["price_atr"] *= -1
            self.assertEqual(engine.direction(snap, cfg), 0)
            cfg = deepcopy(monitor.DEFAULT)

    def test_insufficient_warmup(self):
        with self.assertRaises(ValueError):
            engine.readings(frame(500))

    def test_developing_preview_never_mutates_closed_state(self):
        b = frame()
        state, closed = engine.readings(b)
        original = deepcopy(state)
        row = dict(bar=(b.index[-1]+pd.Timedelta(hours=1)).isoformat(), Open=100., High=106., Low=98., Close=105.)
        preview = engine.developing_reading(state, row)
        self.assertNotEqual(preview["diff"], closed["diff"])
        self.assertEqual(state, original)
        appended = pd.concat([b, pd.DataFrame([{k: row[k] for k in ("Open", "High", "Low", "Close")}],
                                              index=pd.DatetimeIndex([row["bar"]]))])
        _, actual = engine.readings(appended)
        self.assertAlmostEqual(preview["diff"], actual["diff"], places=10)
        self.assertIsNone(engine.developing_reading(state, dict(row, bar=state["last"])))


class Reversals(unittest.TestCase):
    def test_bullish_and_bearish_break_retest_entry(self):
        for sign in (1, -1):
            b, p = sequence(sign)
            out, events = engine.advance(p, b)
            self.assertEqual(out["state"], "ENTRY TRIGGER", out)
            self.assertEqual([e["event"] for e in events], ["REVERSAL CONFIRMED", "RETEST HOLDING", "ENTRY TRIGGER"])
            self.assertEqual(events[0]["bar"], b.index[14].isoformat())
            self.assertEqual(events[1]["bar"], b.index[20].isoformat())
            self.assertEqual(events[2]["bar"], b.index[22].isoformat())

    def test_live_prefix_replay_parity_and_no_duplicates(self):
        b, initial = sequence()
        expected, history = engine.advance(initial, b)
        p = initial
        observed = []
        for i in range(1, len(b)+1):
            p, events = engine.advance(p, b.iloc[:i])
            observed.extend(events)
            p = json.loads(json.dumps(p))  # restart at every candle
        self.assertEqual(p, expected)
        self.assertEqual(observed, history)
        self.assertEqual(engine.advance(p, b)[1], [])

    def test_wick_alone_does_not_confirm(self):
        b, p = sequence()
        b.loc[b.index[14]:, "Close"] = 109.5
        b.loc[b.index[14]:, "Low"] = b.loc[b.index[14]:, "Low"].clip(upper=109)
        p, events = engine.advance(p, b.head(16))
        self.assertEqual(events, [])
        self.assertEqual(p["state"], "WATCHING")

    def test_no_entry_without_confirmed_pullback(self):
        b, p = sequence()
        out, events = engine.advance(p, b.head(19))
        self.assertEqual(out["state"], "REVERSAL CONFIRMED")
        self.assertEqual(len(events), 1)

    def test_reversal_base_includes_detection_candle_extreme(self):
        b, p = sequence()
        out, events = engine.advance(p, b.head(15))
        self.assertEqual(out["base"], b.Low.iloc[12])

    def test_structural_failure_stops_candidate(self):
        b, p = sequence()
        b.iloc[16, b.columns.get_loc("Close")] = 100
        out, events = engine.advance(p, b.head(17))
        self.assertEqual(out["state"], "INVALIDATED")


class Persistence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        monitor.install()
        registry.set_global_pause(False)

    def setUp(self):
        registry.set_global_pause(False)
        self.addCleanup(registry.set_global_pause, False)
        days = pd.bdate_range(end=NOW.date(), periods=20)
        cal = pd.DataFrame(dict(market_open=days.tz_localize("UTC")+pd.Timedelta(hours=14, minutes=30),
                                market_close=days.tz_localize("UTC")+pd.Timedelta(hours=21)), index=days)
        stub = patch.object(data, "schedule", return_value=cal)
        stub.start()
        self.addCleanup(stub.stop)
        with monitor.db() as c:
            for table in ("mrt_live_config", "mrt_live_readings", "mrt_live_setups", "mrt_live_health", "mrt_live_events", "alert_outbox"):
                c.execute("DELETE FROM "+table)
        registry.set_enabled(monitor.KEY, False)

    def enable(self, **extra):
        cfg = deepcopy(monitor.DEFAULT)
        cfg.update(enabled=True, **extra)
        return monitor.save(cfg)

    def test_default_off_settings_persist_and_revision_conflicts(self):
        self.assertFalse(monitor.view()["running"])
        cfg = self.enable()
        monitor.install()
        self.assertTrue(monitor.view()["running"])
        cfg.update(telegram=True)
        saved = monitor.save(cfg)
        self.assertTrue(saved["telegram"])
        with self.assertRaises(ValueError):
            monitor.save(cfg)

    def test_symbol_validation_and_aliases(self):
        for original, expected in [("mnq=f", "/MNQ"), ("MGC1!", "/MGC"), ("mbt!", "/MBT"), ("aapl", "AAPL")]:
            self.assertEqual(monitor.normalize(original), expected)
        for invalid in ("<script>", "A;DROP", "", "../../x"):
            with self.assertRaises(ValueError):
                monitor.normalize(invalid)
        cfg = deepcopy(monitor.DEFAULT)
        cfg["symbols"] *= 2
        with self.assertRaises(ValueError):
            monitor.validate(cfg)

    def test_invalid_parameters(self):
        for key, value in [("enabled", "true"), ("diff", float("nan")), ("timeframes", ["2m"]),
                           ("interval", 0), ("expiry_bars", -1), ("mapping", {"1h": "1h"})]:
            with self.assertRaises((ValueError, TypeError)):
                monitor.validate(dict(deepcopy(monitor.DEFAULT), **{key: value}))

    def test_master_off_never_calls_provider(self):
        with patch.object(data, "load") as load:
            monitor.tick()
        load.assert_not_called()

    def test_on_screen_alert_dedup_and_no_telegram_backlog(self):
        cfg = self.enable()
        b, p = sequence()
        out, events = engine.advance(p, b)
        event = events[-1]
        with monitor.db() as c:
            for _ in range(2):
                monitor.record(c, 1, out, event, cfg, NOW)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM mrt_live_events").fetchone()[0], 1)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM alert_outbox").fetchone()[0], 0)
        monitor.save(dict(cfg, telegram=True))
        with monitor.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM alert_outbox").fetchone()[0], 0)

    def test_recovered_alert_is_not_sent(self):
        cfg = self.enable(telegram=True)
        b, p = sequence()
        p, events = engine.advance(p, b)
        with monitor.db() as c:
            monitor.record(c, 1, p, events[0], cfg, NOW+timedelta(hours=1))
            self.assertEqual(c.execute("SELECT COUNT(*) FROM alert_outbox").fetchone()[0], 0)
            self.assertTrue(json.loads(c.execute("SELECT body FROM mrt_live_events").fetchone()[0])["recovered"])

    def test_outbox_expiration_and_disable_guard(self):
        cfg = self.enable(telegram=True)
        b, p = sequence()
        p, events = engine.advance(p, b)
        with monitor.db() as c:
            c.execute("INSERT INTO mrt_live_setups(id,symbol,tf,created,state,body) VALUES(1,'SPY','1h',?,?,?)", (p["created"], p["state"], json.dumps(p)))
            monitor.record(c, 1, p, events[-1], cfg, NOW)
            payload = json.loads(c.execute("SELECT payload_json FROM alert_outbox").fetchone()[0])
        with patch.object(monitor, "datetime") as clock:
            clock.now.return_value = NOW
            self.assertTrue(monitor.delivery_allowed(payload))
            clock.now.return_value = NOW+timedelta(minutes=3)
            self.assertFalse(monitor.delivery_allowed(payload))
        monitor.save(dict(cfg, telegram=False))
        with monitor.db() as c:
            self.assertEqual(c.execute("SELECT status FROM alert_outbox").fetchone()[0], "failed")

    def test_page_switch_runs_mrt_while_other_jobs_remain_paused(self):
        registry.set_global_pause(True)
        for key in ("momentum_radar", "reversal_monitor", "background_refresh"):
            registry.set_enabled(key, True)
        with monitor.db() as c:
            before = list(c.execute("SELECT * FROM scheduled_jobs_state WHERE job_key<>? ORDER BY job_key", (monitor.KEY,)))
        cfg = self.enable()
        status = monitor.view()
        self.assertTrue(status["running"])
        self.assertTrue(status["paused"])
        self.assertTrue(registry.is_globally_paused())
        self.assertTrue(registry.is_enabled(monitor.KEY))
        for key in ("momentum_radar", "reversal_monitor", "background_refresh"):
            self.assertFalse(registry.is_enabled(key))
        with patch.object(data, "in_session", return_value=True), patch.object(monitor, "pair") as pair:
            monitor.tick()
        self.assertEqual(pair.call_count, len(cfg["symbols"]))
        monitor.install()  # saved ON preference survives restart registration
        self.assertTrue(monitor.view()["running"])
        with monitor.db() as c:
            after = list(c.execute("SELECT * FROM scheduled_jobs_state WHERE job_key<>? ORDER BY job_key", (monitor.KEY,)))
        self.assertEqual(before, after)
        monitor.save(dict(cfg, enabled=False))
        with patch.object(monitor, "pair") as pair:
            monitor.tick()
        pair.assert_not_called()
        self.assertTrue(registry.is_globally_paused())

    def test_mrt_requires_explicit_on_row_with_or_without_global_pause(self):
        for pause in (None, False, True):
            for enabled in (None, False, True):
                rows = {}
                if pause is not None:
                    rows[registry._GLOBAL_PAUSE_KEY] = dict(enabled=int(pause))
                if enabled is not None:
                    rows[monitor.KEY] = dict(enabled=int(enabled))
                self.assertEqual(registry.enabled_from_rows(monitor.KEY, rows), enabled is True)

    def test_real_dispatcher_admits_only_mrt_under_global_pause(self):
        registry.set_global_pause(True)
        self.enable()
        registry.set_enabled("momentum_radar", True)
        path = ROOT/"oiapp/services/unified_scheduler.py"
        spec = importlib.util.spec_from_file_location(PKG+".services.mrt_dispatch_test", path)
        dispatcher = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(dispatcher)
        executor = MagicMock()
        for key in (monitor.KEY, "momentum_radar"):
            dispatcher._jobs[key] = dict(fn=MagicMock(), ready=None, interval_seconds=15,
                                         low_priority=False, last_run=0, running=False)
        self.addCleanup(registry.mark_finished, monitor.KEY)
        with patch.object(dispatcher, "_get_executor", return_value=executor):
            dispatcher._dispatch_once(NOW.timestamp())
        self.assertEqual(executor.submit.call_count, 1)
        self.assertEqual(executor.submit.call_args.args[1], monitor.KEY)
        self.assertFalse(dispatcher._jobs["momentum_radar"]["running"])

    def test_off_during_tick_stops_before_the_next_symbol(self):
        registry.set_global_pause(True)
        cfg = self.enable()
        def stop(*args):
            monitor.save(dict(cfg, enabled=False))
        with patch.object(data, "in_session", return_value=True), patch.object(monitor, "pair", side_effect=stop) as pair:
            monitor.tick()
        self.assertEqual(pair.call_count, 1)
        self.assertTrue(registry.is_globally_paused())

    def test_price_only_candidate_does_not_fetch_options_or_all_lower_frames(self):
        cfg = self.enable()
        b = frame()
        b.attrs["contract"] = "SPY"
        with patch.object(data, "load", return_value=b) as load, patch.object(engine, "direction", return_value=0):
            monitor.pair(cfg["symbols"][0], "1h", cfg, NOW)
        self.assertEqual(load.call_count, 1)

    def test_unchanged_setup_close_does_not_refetch_history(self):
        cfg = self.enable(show_developing=False)
        b = frame()
        b.index = pd.date_range(end="2026-12-18T15:30Z", periods=len(b), freq="h")
        b.attrs["contract"] = "SPY"
        with patch.object(data, "load", return_value=b) as load, patch.object(engine, "direction", return_value=0):
            monitor.pair(cfg["symbols"][0], "1h", cfg, NOW+timedelta(hours=1))
            monitor.pair(cfg["symbols"][0], "1h", cfg, NOW+timedelta(hours=1, seconds=30))
        self.assertEqual(load.call_count, 1)

    def test_session_settings_persist_and_reject_invalid_modes(self):
        cfg = self.enable(stock_session="regular", show_developing=False)
        self.assertEqual(monitor.view()["config"]["stock_session"], "regular")
        cfg = monitor.save(dict(cfg, stock_session="extended", show_developing=True))
        self.assertEqual(monitor.view()["config"], cfg)
        with self.assertRaises(ValueError):
            monitor.validate(dict(cfg, stock_session="overnight_guess"))

    def test_legacy_config_gets_explicit_session_defaults(self):
        cfg = deepcopy(monitor.DEFAULT)
        cfg.pop("stock_session")
        cfg.pop("show_developing")
        with monitor.db() as c:
            c.execute("INSERT INTO mrt_live_config VALUES(1,?)", (json.dumps(cfg),))
        self.assertEqual(monitor.view()["config"]["stock_session"], "extended")

    def test_session_change_reseeds_even_on_the_same_candle(self):
        cfg = self.enable(stock_session="regular", show_developing=False)
        b = frame()
        b.attrs["contract"] = "SPY"
        with patch.object(data, "load", side_effect=[b, ValueError("No entry data")]), patch.object(engine, "direction", return_value=1):
            monitor.pair(cfg["symbols"][0], "1h", cfg, NOW)
        cfg = monitor.save(dict(cfg, stock_session="extended"))
        with patch.object(data, "load", side_effect=[b, ValueError("No entry data")]), patch.object(engine, "direction", return_value=1):
            monitor.pair(cfg["symbols"][0], "1h", cfg, NOW)
        with monitor.db() as c:
            saved = json.loads(c.execute("SELECT body FROM mrt_live_readings").fetchone()[0])
            rows = c.execute("SELECT state,body FROM mrt_live_setups ORDER BY id").fetchall()
        self.assertIn(":extended:", saved["policy"])
        self.assertEqual([r[0] for r in rows], ["EXPIRED", "WATCHING"])
        self.assertEqual(json.loads(rows[1][1])["source_bar"], b.index[-1].isoformat())

    def test_developing_value_does_not_create_a_candidate(self):
        cfg = self.enable()
        b = frame()
        b.attrs.update(contract="SPY", developing=dict(bar=(b.index[-1]+pd.Timedelta(hours=1)).isoformat(),
                      Open=100., High=102., Low=10., Close=11.))
        with patch.object(data, "load", return_value=b), patch.object(engine, "direction", return_value=0):
            monitor.pair(cfg["symbols"][0], "1h", cfg, NOW)
        with monitor.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM mrt_live_setups").fetchone()[0], 0)
            health = json.loads(c.execute("SELECT body FROM mrt_live_health").fetchone()[0])
        self.assertIsNotNone(health["developing"])

    def test_settings_change_during_io_discards_evaluation(self):
        cfg = self.enable()
        b = frame()
        b.attrs["contract"] = "SPY"
        def fetch(*args, **kwargs):
            monitor.save(dict(cfg, enabled=False))
            return b
        with patch.object(data, "load", side_effect=fetch), patch.object(engine, "direction", return_value=0):
            monitor.pair(cfg["symbols"][0], "1h", cfg, NOW)
        with monitor.db() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM mrt_live_readings").fetchone()[0], 0)

    def test_candidate_survives_normalization_and_missing_entry_data(self):
        cfg = self.enable()
        b = frame()
        b.attrs["contract"] = "SPY"
        original = engine.direction
        with patch.object(data, "load", side_effect=[b, ValueError("Unavailable")]), patch.object(engine, "direction", return_value=1):
            monitor.pair(cfg["symbols"][0], "1h", cfg, NOW)
        with patch.object(data, "load", side_effect=[b, ValueError("Unavailable")]), patch.object(engine, "direction", return_value=0):
            monitor.pair(cfg["symbols"][0], "1h", cfg, NOW)
        with monitor.db() as c:
            rows = c.execute("SELECT state,body FROM mrt_live_setups").fetchall()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0][0], "WATCHING")
            self.assertEqual(json.loads(rows[0][1])["data_error"], "Unavailable")


class Candles(unittest.TestCase):
    def cal(self):
        return pd.DataFrame(dict(market_open=pd.to_datetime(["2026-12-18T14:30Z"]),
                                 market_close=pd.to_datetime(["2026-12-18T21:00Z"])),
                            index=pd.to_datetime(["2026-12-18"]))

    def test_completed_and_missing_candles(self):
        raw = frame(61)
        raw.index = pd.date_range("2026-12-18T14:30Z", periods=61, freq="min")
        cut = pd.Timestamp("2026-12-18T15:30Z")
        b = data.complete(raw, self.cal(), "5m", 1, cut)
        self.assertEqual(len(b), 12)
        self.assertEqual(b.index[-1], cut)
        broken = data.complete(raw.drop(raw.index[57]), self.cal(), "5m", 1, cut)
        self.assertEqual(len(broken), 11)
        self.assertNotEqual(broken.index[-1], cut)

    def test_hourly_and_four_hour_use_aligned_half_hours(self):
        self.assertEqual(data.base_interval("1h"), "30m")
        self.assertEqual(data.base_interval("4h"), "30m")
        raw = frame(13)
        raw.index = pd.date_range("2026-12-18T14:30Z", periods=13, freq="30min")
        end = pd.Timestamp("2026-12-18T21:00Z")
        hour = data.complete(raw, self.cal(), "1h", 30, end)
        four = data.complete(raw, self.cal(), "4h", 30, end)
        self.assertEqual(len(hour), 7)
        self.assertEqual(len(four), 2)
        self.assertEqual(hour.index[0], pd.Timestamp("2026-12-18T15:30Z"))
        self.assertEqual(four.index[0], pd.Timestamp("2026-12-18T18:30Z"))
        self.assertEqual(four.index[-1], end)

    def test_extended_session_changes_history_and_hour_boundaries(self):
        cal = self.cal()
        cal["market_open"] = pd.to_datetime(["2026-12-18T09:00Z"])
        cal["market_close"] = pd.to_datetime(["2026-12-19T01:00Z"])
        raw = frame(64)
        raw.index = pd.date_range("2026-12-18T09:00Z", periods=64, freq="15min")
        cut = pd.Timestamp("2026-12-18T16:00Z")
        extended = data.complete(raw, cal, "1h", 15, cut)
        regular = data.complete(raw, self.cal(), "1h", 15, cut)
        self.assertEqual(extended.index[-1], cut)
        self.assertEqual(regular.index[-1], pd.Timestamp("2026-12-18T15:30Z"))
        self.assertGreater(len(extended), len(regular))

    def test_forming_candle_requires_all_source_slots_and_is_separate(self):
        raw = frame(5)
        raw.index = pd.date_range("2026-12-18T14:30Z", periods=5, freq="30min")
        now = pd.Timestamp("2026-12-18T16:10Z")
        closed = data.complete(raw, self.cal(), "1h", 30, now)
        developing = data.complete(raw, self.cal(), "1h", 30, now, forming=True)
        self.assertEqual(closed.index[-1], pd.Timestamp("2026-12-18T15:30Z"))
        self.assertEqual(developing.index[-1], pd.Timestamp("2026-12-18T16:30Z"))
        self.assertEqual(developing.Close.iloc[0], raw.Close.iloc[3])
        missing = data.complete(raw.drop(raw.index[2]), self.cal(), "1h", 30, now, forming=True)
        self.assertTrue(missing.empty)

    def test_futures_and_daily_sessions_ignore_stock_extended_switch(self):
        future = dict(symbol="/MNQ", calendar="CME Globex Equity", session="regular")
        self.assertEqual(data.session_mode(future, "1h"), "futures")
        stock = dict(symbol="SPY", calendar="NYSE", session="extended")
        self.assertEqual(data.session_mode(stock, "1d"), "regular")
        self.assertEqual(data.session_mode(stock, "15m"), "extended")
        self.assertEqual(data.session_mode(dict(symbol="SPY", calendar="NYSE"), "15m"), "regular")

    def test_provider_session_flags_cache_isolation_and_forming_prices(self):
        regular = self.cal()
        extended = regular.copy()
        extended["market_open"] = pd.to_datetime(["2026-12-18T09:00Z"])
        extended["market_close"] = pd.to_datetime(["2026-12-19T01:00Z"])
        raw = frame(16)
        raw.index = pd.date_range("2026-12-18T09:00Z", periods=16, freq="30min")
        events = [types.SimpleNamespace(time=int(b.Index.timestamp()*1000),
                  open=b.Open, high=b.High, low=b.Low, close=b.Close) for b in raw.itertuples()]
        module = types.ModuleType(PKG+".services.tastytrade_feed")
        module.feed = types.SimpleNamespace(get_candles=MagicMock(return_value=events))
        data._cache.clear()
        self.addCleanup(data._cache.clear)
        item = dict(symbol="SPY", calendar="NYSE", session="regular", show_developing=True, refresh=30)
        now = pd.Timestamp("2026-12-18T16:10Z")
        def schedule(item, *args, **kwargs):
            return extended if item["session"] == "extended" else regular
        with patch.dict(sys.modules, {module.__name__: module}), patch.object(data, "schedule", side_effect=schedule):
            first = data.load(item, "1h", now, warmup=False)
            data.load(item, "1h", now+pd.Timedelta(seconds=10), warmup=False)
            second = data.load(dict(item, session="extended"), "1h", now, warmup=False)
        calls = module.feed.get_candles.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertEqual([c.kwargs["extended_hours"] for c in calls], [False, True])
        self.assertEqual([c.args[1] for c in calls], ["30m", "30m"])
        self.assertNotEqual(first.index[-1], second.index[-1])
        self.assertEqual(first.attrs["developing"]["Close"], raw.Close.iloc[14])
        self.assertEqual(second.attrs["developing"]["Close"], raw.Close.iloc[14])

    def test_new_close_refetches_a_cached_forming_candle_before_ttl(self):
        raw=frame(4);raw.index=pd.date_range('2026-12-18T14:30Z',periods=4,freq='30min');raw['Volume']=100.
        final=raw.copy();final.iloc[-1,final.columns.get_loc('High')]+=5;final.iloc[-1,final.columns.get_loc('Close')]+=4;final.iloc[-1,final.columns.get_loc('Volume')]=200.
        def events(f):return [types.SimpleNamespace(time=int(t.timestamp()*1000),**{k.lower():float(r[k]) for k in f}) for t,r in f.iterrows()]
        module=types.ModuleType(PKG+'.services.tastytrade_feed');module.feed=types.SimpleNamespace(get_candles=MagicMock(side_effect=[events(raw),events(final)]))
        item=dict(symbol='SPY',calendar='NYSE',session='regular',refresh=60)
        data._cache.clear();self.addCleanup(data._cache.clear)
        with patch.dict(sys.modules,{module.__name__:module}),patch.object(data,'schedule',return_value=self.cal()):
            before=data.load(item,'1h',pd.Timestamp('2026-12-18T16:29:50Z'),warmup=False,include_volume=True)
            after=data.load(item,'1h',pd.Timestamp('2026-12-18T16:30:05Z'),warmup=False,include_volume=True)
        self.assertEqual(module.feed.get_candles.call_count,2)
        self.assertEqual(before.index[-1],pd.Timestamp('2026-12-18T15:30Z'))
        self.assertEqual(after.index[-1],pd.Timestamp('2026-12-18T16:30Z'))
        self.assertEqual(after.Close.iloc[-1],final.Close.iloc[-1]);self.assertEqual(after.Volume.iloc[-1],300.)

    def test_source_refresh_precedes_evaluation_and_is_per_run(self):
        policy=importlib.import_module(PKG+'.services.alert_source_policy')
        raw=frame(4);raw.index=pd.date_range('2026-12-18T14:30Z',periods=4,freq='30min')
        events=[types.SimpleNamespace(time=int(t.timestamp()*1000),**{k.lower():float(r[k]) for k in raw}) for t,r in raw.iterrows()]
        order=[]
        def fetch(*args,**kwargs):order.append('fetch');return events
        module=types.ModuleType(PKG+'.services.tastytrade_feed');module.feed=types.SimpleNamespace(get_candles=MagicMock(side_effect=fetch))
        item=dict(symbol='SPY',calendar='NYSE',session='regular',refresh=60)
        now=pd.Timestamp('2026-12-18T16:30:10Z')
        data._cache.clear();self.addCleanup(data._cache.clear)
        @policy.scoped
        def run(source):
            bars=data.load(item,'1h',now,warmup=False)
            data.load(item,'1h',now,warmup=False)
            order.append('evaluate')
            return {'close':bars.Close.iloc[-1]}
        with patch.dict(sys.modules,{module.__name__:module}),patch.object(data,'schedule',return_value=self.cal()):
            run({'refresh_before_run':1});run({'refresh_before_run':1})
            self.assertEqual(order,['fetch','evaluate','fetch','evaluate'])
            module.feed.get_candles.side_effect=RuntimeError('offline')
            with self.assertRaisesRegex(ValueError,'Provider unavailable'):run({'refresh_before_run':1})
            self.assertEqual(order,['fetch','evaluate','fetch','evaluate'])
            module.feed.get_candles.side_effect=fetch
            run({'refresh_before_run':1})
            self.assertEqual(order[-2:],['fetch','evaluate'])

    def test_cache_only_never_fetches_and_requires_post_close_evidence(self):
        raw=frame(4);raw.index=pd.date_range('2026-12-18T14:30Z',periods=4,freq='30min')
        events=[types.SimpleNamespace(time=int(t.timestamp()*1000),**{k.lower():float(r[k]) for k in raw}) for t,r in raw.iterrows()]
        module=types.ModuleType(PKG+'.services.tastytrade_feed');module.feed=types.SimpleNamespace(get_candles=MagicMock(return_value=events))
        item=dict(symbol='SPY',calendar='NYSE',session='regular',refresh=60)
        data._cache.clear();self.addCleanup(data._cache.clear)
        with patch.dict(sys.modules,{module.__name__:module}),patch.object(data,'schedule',return_value=self.cal()):
            with self.assertRaisesRegex(ValueError,'not cached'):data.load(item,'1h',pd.Timestamp('2026-12-18T16:30:10Z'),warmup=False,cache_only=True)
            module.feed.get_candles.assert_not_called()
            live=data.load(item,'1h',pd.Timestamp('2026-12-18T16:30:10Z'),warmup=False)
            cached=data.load(item,'1h',pd.Timestamp('2026-12-18T16:31:20Z'),warmup=False,cache_only=True)
            self.assertEqual(module.feed.get_candles.call_count,1);self.assertEqual(live.Close.iloc[-1],cached.Close.iloc[-1])
            with self.assertRaisesRegex(ValueError,'not cached'):data.load(item,'1h',pd.Timestamp('2026-12-18T17:30:05Z'),warmup=False,cache_only=True)
            self.assertEqual(module.feed.get_candles.call_count,1)

    @unittest.skipUnless(importlib.util.find_spec("pandas_market_calendars"), "Exchange calendars are verified in CI")
    def test_real_extended_calendar_includes_pre_and_post_and_holidays(self):
        item = dict(symbol="SPY", calendar="NYSE", session="extended")
        self.assertTrue(data.in_session(item, pd.Timestamp("2026-12-22T10:00Z")))
        self.assertTrue(data.in_session(item, pd.Timestamp("2026-12-22T23:00Z")))
        self.assertFalse(data.in_session(dict(item, session="regular"), pd.Timestamp("2026-12-22T10:00Z")))
        self.assertFalse(data.in_session(item, pd.Timestamp("2026-12-25T15:00Z")))

    def test_duplicate_invalid_and_future_rows(self):
        raw = frame(61)
        raw.index = pd.date_range("2026-12-18T14:30Z", periods=61, freq="min")
        cut = pd.Timestamp("2026-12-18T15:30Z")
        duplicate = pd.concat([raw, raw.iloc[[-2]]])
        self.assertEqual(len(data.complete(duplicate, self.cal(), "5m", 1, cut)), 11)
        raw.iloc[-2, raw.columns.get_loc("High")] = 0
        self.assertEqual(len(data.complete(raw, self.cal(), "5m", 1, cut)), 11)

    def test_mixed_timestamp_resolutions(self):
        raw = frame(60)
        raw.index = pd.date_range("2026-12-18T14:30Z", periods=60, freq="min").as_unit("us")
        cal = self.cal()
        for col in ("market_open", "market_close"):
            cal[col] = pd.DatetimeIndex(cal[col]).as_unit("ns")
        cut = pd.Timestamp("2026-12-18T15:30Z")
        self.assertEqual(len(data.complete(raw, cal, "5m", 1, cut)), 12)
        raw.index = raw.index.as_unit("ns")
        for col in ("market_open", "market_close"):
            cal[col] = pd.DatetimeIndex(cal[col]).as_unit("us")
        self.assertEqual(len(data.complete(raw, cal, "5m", 1, cut)), 12)

    def test_session_break_and_partial_final_bucket(self):
        cal = self.cal()
        cal["break_start"] = pd.to_datetime(["2026-12-18T15:00Z"])
        cal["break_end"] = pd.to_datetime(["2026-12-18T15:15Z"])
        raw = frame(390)
        raw.index = pd.date_range("2026-12-18T14:30Z", periods=390, freq="min")
        raw = raw.loc[(raw.index < cal.break_start.iloc[0]) | (raw.index >= cal.break_end.iloc[0])]
        b = data.complete(raw, cal, "1h", 1, pd.Timestamp("2026-12-18T21:00Z"))
        self.assertEqual(len(b), 7)
        self.assertEqual(b.index[-1], cal.market_close.iloc[0])

    def test_daily_and_weekly_completion(self):
        days = pd.bdate_range("2026-12-14", periods=5)
        cal = pd.DataFrame(dict(market_open=days.tz_localize("UTC")+pd.Timedelta(hours=14, minutes=30),
                                market_close=days.tz_localize("UTC")+pd.Timedelta(hours=21)), index=days)
        raw = frame(5)
        raw.index = days.tz_localize("UTC")
        before = data.complete(raw, cal, "1w", 1440, pd.Timestamp("2026-12-18T20:59Z"))
        self.assertTrue(before.empty)
        after = data.complete(raw, cal, "1w", 1440, pd.Timestamp("2026-12-18T21:00Z"))
        self.assertEqual(len(after), 1)
        self.assertEqual(after.Close.iloc[0], raw.Close.iloc[-1])
        missing = data.complete(raw.drop(raw.index[1]), cal, "1w", 1440, pd.Timestamp("2026-12-18T21:00Z"))
        self.assertTrue(missing.empty)

    @unittest.skipUnless(importlib.util.find_spec("pandas_market_calendars"), "Exchange calendars are verified in CI")
    def test_real_calendars_overnight_maintenance_holiday_dst(self):
        for symbol in ("/MNQ", "/MGC", "/MBT"):
            item = dict(symbol=symbol, calendar=data.ROOTS[symbol[1:]])
            self.assertTrue(data.in_session(item, pd.Timestamp("2026-12-21T23:00Z")))
            self.assertFalse(data.in_session(item, pd.Timestamp("2026-12-21T22:30Z")))
            self.assertFalse(data.in_session(item, pd.Timestamp("2026-12-20T17:00Z")))
        item = dict(symbol="SPY", calendar="NYSE")
        self.assertFalse(data.in_session(item, pd.Timestamp("2026-12-25T16:00Z")))
        self.assertTrue(data.in_session(item, pd.Timestamp("2026-03-09T13:31Z")))
        self.assertFalse(data.in_session(item, pd.Timestamp("2026-03-06T13:31Z")))


@unittest.skipUnless(importlib.util.find_spec("flask"), "Flask routes are verified in CI")
class Routes(unittest.TestCase):
    def setUp(self):
        from flask import Flask
        monitor.install()
        self.app = Flask(__name__, template_folder=str(ROOT/"templates"))
        self.app.register_blueprint(importlib.import_module(PKG+".scanners.mrt_monitor").bp)
        self.client = self.app.test_client()

    def test_page_and_status_do_not_fetch_market_data(self):
        with patch.object(data, "load") as load:
            self.assertEqual(self.client.get("/mrt-live/").status_code, 200)
            response = self.client.get("/mrt-live/api/status")
            self.assertEqual(response.status_code, 200)
            self.assertIn("config", response.json)
        load.assert_not_called()

    def test_save_reload_and_bad_payload(self):
        cfg = self.client.get("/mrt-live/api/status").json["config"]
        cfg["telegram"] = not cfg["telegram"]
        res = self.client.post("/mrt-live/api/settings", json=cfg)
        self.assertEqual(res.status_code, 200, res.json)
        self.assertEqual(self.client.get("/mrt-live/api/status").json["config"], res.json["config"])
        self.assertEqual(self.client.post("/mrt-live/api/settings", data="bad").status_code, 415)
        self.assertEqual(self.client.post("/mrt-live/api/settings", json={"enabled": "true"}).status_code, 400)


if __name__ == "__main__":
    unittest.main(verbosity=2)

