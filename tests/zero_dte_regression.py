"""0DTE plan rules on synthetic sessions; no provider or production database."""
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import zero_dte_fixture as fx
from oiapp.services import zero_dte_data as source
from oiapp.services.zero_dte_plan import build, completed, oi_read, wall_flow


def setup(plan, key):
    return next((s for s in plan['playbook'] if s['key'] == key), None)


def lean(plan, key):
    return next(c['lean'] for c in plan['checks'] if c['key'] == key)


def level(plan, key):
    return next(v for v in plan['levels'] if v['key'] == key)


class PlanTests(unittest.TestCase):
    def test_premarket_overnight_range_and_translation(self):
        plan = build(fx.inputs(fx.at(9), None, night=690))
        json.dumps(plan, allow_nan=False)
        night = plan['overnight']
        self.assertEqual(plan['phase'], 'PREMARKET')
        self.assertAlmostEqual(night['prior_rth_close'], 689*fx.RATIO)
        self.assertGreater(night['change'], 0)
        self.assertAlmostEqual(night['change_vs_settlement']-night['change'], 2, places=1)
        self.assertAlmostEqual(night['relative_volume'], 1)
        self.assertEqual(plan['open_interest']['label'], 'No net change')
        call = level(plan, 'call_wall')
        self.assertEqual((call['price'], level(plan, 'put_wall')['price']), (693, 687))
        self.assertAlmostEqual(call['futures'], 693*fx.RATIO, delta=.6)
        self.assertAlmostEqual(call['index_futures'], 6930+fx.BASIS, delta=.1)
        self.assertEqual(plan['verdict']['status'], 'WAITING')
        self.assertTrue(all(s['status'] == 'WAIT' for s in plan['playbook']))

    def test_before_globex_opens_it_is_a_plan_without_invented_overnight_data(self):
        now = fx.DAY-timedelta(days=3)
        data = fx.inputs(fx.at(9), None)
        data.update(now=now, spot=689.)
        plan = build(data)
        self.assertEqual(plan['phase'], 'PLANNING')
        self.assertFalse(plan['overnight']['available'])
        self.assertNotIn('high', plan['overnight'])

    def test_forming_candle_is_ignored(self):
        data = fx.inputs(fx.at(10), lambda m: 690)
        self.assertEqual(completed(data['bars'], fx.at(9, 47)).index[-1], fx.at(9, 40))

    def test_positive_gamma_wall_rejection_triggers_fade_only_after_1030(self):
        def path(m):
            return 690+(2.9 if m % 60 == 45 else 1.6 if m % 60 == 40 else .1*math.sin(m))
        volume = fx.strike_volume()
        early = build(fx.inputs(fx.at(10, 25), path, volume=volume))
        self.assertEqual(early['regime']['state'], 'POSITIVE')
        self.assertEqual(lean(early, 'call_wall'), 'RANGE')
        self.assertEqual(setup(early, 'fade_call')['status'], 'ARMED')
        self.assertIsNone(early['first_hour'])
        late = build(fx.inputs(fx.at(11, 25), path, volume=volume))
        self.assertEqual(setup(late, 'fade_call')['status'], 'TRIGGERED')
        self.assertEqual(late['verdict']['status'], 'CONFIRMED')
        self.assertIsNotNone(late['first_hour'])
        # The same evidence with unverified option inputs can never trigger.
        blocked = build(fx.inputs(fx.at(11, 25), path, volume=volume, quality='STALE_OR_UNVERIFIED_INPUT'))
        self.assertEqual(setup(blocked, 'fade_call')['status'], 'ARMED')
        # Missing CVD is unknown, not a pass.
        data = fx.inputs(fx.at(11, 25), path, volume=volume)
        data['futures_bars'] = data['futures_bars'].assign(Delta=float('nan'))
        self.assertEqual(setup(build(data), 'fade_call')['status'], 'ARMED')

    def test_accepted_break_above_call_wall_flips_the_playbook(self):
        path = lambda m: 690+m*.05
        plan = build(fx.inputs(fx.at(11), path, volume=fx.strike_volume(call_at=695), pace=2.))
        self.assertEqual(plan['thesis']['kind'], 'RANGE')
        self.assertEqual(lean(plan, 'call_wall'), 'UP')
        self.assertEqual(lean(plan, 'flow'), 'UP')
        self.assertEqual(plan['verdict']['status'], 'INVALIDATED')
        self.assertEqual(setup(plan, 'fade_call')['status'], 'INVALID')
        breakout = setup(plan, 'breakout')
        self.assertEqual(breakout['status'], 'TRIGGERED')
        self.assertTrue(all(t['price'] > breakout['trigger'] for t in breakout['targets']))

    def test_negative_gamma_breakdown(self):
        path = lambda m: 689-m*.05
        plan = build(fx.inputs(fx.at(11), path, night=687.5, call_oi=8000, put_oi=40000, volume=fx.strike_volume(put_at=684), pace=2.))
        self.assertEqual(plan['regime']['state'], 'NEGATIVE')
        self.assertEqual(plan['thesis']['kind'], 'DOWN')
        # A dominant wall right beside the open is not skipped for a tiny one.
        self.assertEqual(level(plan, 'put_wall')['price'], 687)
        self.assertEqual(plan['verdict']['status'], 'CONFIRMED')
        down = setup(plan, 'breakdown')
        self.assertEqual(down['status'], 'TRIGGERED')
        self.assertTrue(all(t['price'] < down['trigger'] for t in down['targets']))

    def test_no_entry_near_expiry_and_no_options(self):
        late = build(fx.inputs(fx.at(15, 30), lambda m: 690, volume=fx.strike_volume()))
        self.assertTrue(all(s['status'] == 'CLOSED' for s in late['playbook']))
        empty = build(fx.inputs(fx.at(11), lambda m: 690, rows=[], live_rows=[], iv_atm=None, baseline=None))
        json.dumps(empty, allow_nan=False)
        self.assertEqual(empty['regime']['state'], 'UNKNOWN')
        self.assertFalse(any(s['status'] == 'TRIGGERED' for s in empty['playbook']))
        for missing in (dict(futures_bars=None), dict(bars=None), dict(index=dict(symbol='SPX', error='x'))):
            json.dumps(build(fx.inputs(fx.at(11), lambda m: 690, **missing)), allow_nan=False)
        closed = build(fx.inputs(fx.at(16, 5), lambda m: 690))
        self.assertEqual(closed['phase'], 'CLOSED')

    def test_oi_quadrants(self):
        data = fx.inputs(fx.at(9), None)
        frame = data['futures_bars'].copy()
        frame.loc[frame.index >= fx.SESSIONS[-1][0], 'Close'] += 10
        for change, label in ((5, 'New longs added'), (-5, 'Short covering')):
            self.assertEqual(oi_read(dict(change=change), frame, fx.SESSIONS, fx.at(9))['label'], label)
        frame.loc[frame.index >= fx.SESSIONS[-1][0], 'Close'] -= 20
        for change, label in ((5, 'New shorts added'), (-5, 'Long liquidation')):
            self.assertEqual(oi_read(dict(change=change), frame, fx.SESSIONS, fx.at(9))['label'], label)

    def test_wall_flow_states(self):
        rows = fx.options()
        read = lambda **k: wall_flow(rows, fx.strike_volume(**k), 693, 'call', 690, 3)['status']
        self.assertEqual((read(), read(call_at=695), read(call_at=691), read(high=0, low=0)), ('HOLDING', 'ROLLING', 'CLOSER', 'UNKNOWN'))


class DataTests(unittest.TestCase):
    def test_futures_oi_is_roll_safe_and_read_only(self):
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder)/'t.db')
            now = fx.at(9)
            self.assertIsNone(source.futures_oi(path, '/ES', now)['change'])
            with sqlite3.connect(path) as con:
                con.execute('CREATE TABLE futures_oi_daily(contract,trade_date,oi)')
                con.executemany('INSERT INTO futures_oi_daily VALUES(?,?,?)', [
                    ('/ESH27', '2026-12-23', 100), ('/ESM27', '2026-12-23', 10), ('/ESH7', '2026-12-24', 130), ('ESM27', '2026-12-24', 5),
                    ('/ESU7', '2026-12-24', 999), ('/MESH7', '2026-12-24', 999)])
            result = source.futures_oi(path, '/ES', now)
            self.assertEqual((result['change'], result['contracts']), (25, 2))
            self.assertIsNone(source.futures_oi(path, '/ES', now+timedelta(days=9))['change'])

    def test_delta_needs_a_real_volume_split(self):
        event = lambda i, **k: SimpleNamespace(time=1_800_000_000_000+i*300_000, open=1, high=2, low=1, close=2, volume=10, **k)
        out = source.frame([event(0, bid_volume=3, ask_volume=7), event(1, bid_volume=0, ask_volume=0), event(2)])
        self.assertEqual(out.Delta.iloc[0], 4)
        self.assertTrue(out.Delta.iloc[1:].isna().all())

    def test_default_session_skips_the_holiday_weekend(self):
        try:
            import pandas_market_calendars  # noqa: F401
        except ImportError:
            self.skipTest('calendar package not installed')
        days, default = source.choices(datetime(2026, 12, 25, 14, tzinfo=fx.ET))
        self.assertEqual((days[0], default), ('2026-12-28', '2026-12-28'))
        self.assertEqual(source.choices(fx.at(16, 1))[1], '2026-12-29')

    def load(self, now, **chain):
        try:
            import pandas_market_calendars, flask  # noqa: F401
            from oiapp.services import tastytrade_feed  # noqa: F401
            from oiapp.scanners import spy_strategies, realtime_dashboard  # noqa: F401
        except ImportError as exc:
            self.skipTest(str(exc))
        data = fx.inputs(now, lambda m: 690)
        calls = []

        def candles(symbol, start, *, extended=True):
            calls.append((symbol, extended))
            return dict(SPY=data['bars'], SPX=data['index']['bars'])[symbol] if symbol in ('SPY', 'SPX') else data['futures_bars']
        signature = dict(gex_quality='OK', iv_source='observed_contract_iv', fetch_ts='2026-12-24T12:00:00-05:00', warnings=[])
        signature.update(chain)
        answer = dict(rows=data['rows'], signature=signature, spot=data['spot'], iv_atm=12., live_available=True,
                      volume_rows=[dict(r, session_volume=100) for r in data['rows']])
        with tempfile.TemporaryDirectory() as folder, patch('oiapp.config.DB_PATH', str(Path(folder)/'t.db')), \
             patch.object(source, 'candles', candles), patch.object(source, 'index_chain', lambda *a: data['index']['rows']), \
             patch('oiapp.services.market.get_spot_snapshot', lambda s: dict(price=6900. if s == 'SPX' else data['spot'])), \
             patch('oiapp.scanners.spy_strategies._canonical_gex_input', lambda *a, **k: answer), \
             patch('oiapp.services.mrt_monitor_data.resolve', lambda *a: '/ESH7'), \
             patch('oiapp.scanners.realtime_dashboard.get_futures_open_interest', lambda r: dict(symbol='/ESH7', prev_day_close=6920.)):
            loaded = source.load('SPY', '2026-12-28', now)
        return loaded, build(loaded), calls

    def test_loader_feeds_the_plan(self):
        loaded, plan, calls = self.load(fx.at(11))
        json.dumps(plan, allow_nan=False)
        self.assertEqual(loaded['sessions'][-1][0].date().isoformat(), '2026-12-24')
        self.assertEqual(loaded['sessions'][-1][1].astimezone(fx.ET).hour, 13)
        self.assertEqual(calls, [('SPY', True), ('/ESH7', True), ('SPX', False)])
        self.assertEqual((plan['overnight']['settlement'], plan['qualified'], loaded['warnings']), (6920., True, []))
        self.assertIsNotNone(level(plan, 'call_wall')['index_futures'])
        self.assertEqual(self.load(fx.at(9))[0]['volume'], [])

    def test_volatility_proxy_never_becomes_an_expected_move(self):
        loaded, _, _ = self.load(fx.at(11), iv_source='realized_volatility_proxy')
        self.assertIsNone(loaded['iv_atm'])


if __name__ == '__main__':
    unittest.main(verbosity=2)
