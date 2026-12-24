"""Persistent research snapshots, bounded sessions and compact price context."""
import importlib
import ast
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
PKG = '_strike_archive_test'
pkg = ModuleType(PKG); pkg.__path__ = [str(ROOT/'oiapp')]; sys.modules[PKG] = pkg
a = importlib.import_module(PKG+'.services.strike_snapshots')
ET = ZoneInfo('America/New_York')


def stamp(time='10:00', day='2026-12-23'):
    return datetime.fromisoformat(day+'T'+time).replace(tzinfo=ET)


def data(spot=100, volume=100, expiry='2026-12-23'):
    return dict(spot=spot, expiry=expiry, source='fixture',
                underlying=dict(price=spot, price_asof=stamp().isoformat(), price_source='fixture', coverage='COMPLETE'),
                rows=[dict(strike=k, type=side, oi=1000, day_volume=volume, volume=3,
                           iv=.25, delta=.5, bid=1, ask=1.1, streamer_symbol=f'{side}{k}')
                      for k in range(50,151) for side in ('call','put')])


def payload(d=None, previous=None, time='10:00'):
    t = stamp(time)
    return a.make_payload('SPY', t, t, t+timedelta(seconds=5), d or data(), previous)


def bar(start, price=100, volume=100, vwap=None):
    return SimpleNamespace(time=int(stamp(start).timestamp()*1000), open=price,
                           high=price+1, low=price-1, close=price, volume=volume, vwap=vwap)


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.path = str(Path(self.temp.name)/'archive.db')
        a.install(self.path, start_worker=False)

    def tearDown(self):
        self.temp.cleanup()

    def test_default_on_switch_persists_without_changing_existing_data(self):
        self.assertTrue(a.enabled(self.path))
        a.set_enabled(self.path, False)
        a.install(self.path, start_worker=False)
        self.assertFalse(a.enabled(self.path))
        self.assertFalse(a.capture(self.path, 'SPY', stamp(), lambda *_: data(), stamp))
        for invalid in ('false', 0, None):
            with self.assertRaises(ValueError): a.set_enabled(self.path, invalid)

    def test_exact_21_strikes_both_sides_atm_and_raw_fields(self):
        p = payload()
        self.assertEqual(p['strikes'], list(range(90,111)))
        self.assertEqual(len(p['rows']), 42)
        self.assertEqual(sum(r['is_atm'] for r in p['rows']), 2)
        self.assertEqual(p['quality'], 'OBSERVED')
        self.assertEqual(p['rows'][0]['bid'], 1)
        self.assertIsNone(p['rows'][0]['oi_asof'])
        self.assertNotIn('volume', p['rows'][0])
        self.assertEqual(p['rows'][0]['capture_trade_size'], 3)

    def test_only_cumulative_volume_compared_and_negative_changes_flagged(self):
        before = payload()
        after = payload(data(volume=140), before, '10:30')
        self.assertEqual(after['rows'][0]['volume_since_previous'], 40)
        reset = payload(data(volume=80), before, '10:30')
        self.assertIsNone(reset['rows'][0]['volume_since_previous'])
        self.assertEqual(reset['rows'][0]['volume_quality'], 'RESET_OR_CORRECTION')
        d = data(volume=None); d['rows'][100]['day_volume'] = 0
        missing = payload(d)
        self.assertIsNone(missing['rows'][0]['day_volume'])
        self.assertIn(0, [r['day_volume'] for r in missing['rows']])

    def test_window_shift_matches_contracts_not_positions(self):
        p = payload(data(spot=101, volume=130), payload(), '10:30')
        self.assertTrue(p['window_changed'])
        self.assertIsNone(next(r for r in p['rows'] if r['strike']==111)['volume_since_previous'])
        self.assertEqual(next(r for r in p['rows'] if r['strike']==101)['volume_since_previous'], 30)

    def test_expiry_and_day_changes_never_create_comparable_volume(self):
        before = payload()
        for previous, d in [(before, data(expiry='2026-12-24')),
                            ({**before, 'slot':'2026-12-22T10:00:00-05:00'}, data())]:
            self.assertIsNone(payload(d, previous)['rows'][0]['volume_since_previous'])

    def test_price_change_and_unknown_first_observation(self):
        first = payload()
        self.assertIsNone(first['underlying'].get('change_pct_since_previous'))
        second = payload(data(spot=102), first, '10:30')
        self.assertAlmostEqual(second['underlying']['change_pct_since_previous'], 2)

    def test_durable_claim_prevents_duplicate_fetch_across_threads_and_restart(self):
        loader = Mock(side_effect=lambda *_: data())
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: a.capture(self.path, 'SPY', stamp(), loader, stamp), range(2)))
        self.assertEqual(sorted(results), [False, True])
        a.install(self.path, start_worker=False)
        self.assertFalse(a.capture(self.path, 'SPY', stamp(), loader, stamp))
        loader.assert_called_once()
        saved = a.read(self.path, '2026-12-23', details=True)
        self.assertEqual(len(saved['rows']), 1)
        self.assertEqual(len(saved['rows'][0]['data']['rows']), 42)

    def test_provider_failures_remain_visible_and_do_not_leak_secrets(self):
        loader = Mock(side_effect=RuntimeError('secret-token'))
        a.capture(self.path, 'SPY', stamp(), loader, stamp)
        saved = a.read(self.path, '2026-12-23', details=True)
        self.assertEqual(saved['rows'][0]['status'], 'ERROR')
        self.assertNotIn('secret-token', json.dumps(saved))
        self.assertIsNone(saved['rows'][0]['data'])

    def test_option_failure_still_preserves_compact_price_context(self):
        p = payload(dict(rows=[], underlying=dict(price=100, coverage='COMPLETE')))
        self.assertEqual(p['quality'], 'PARTIAL')
        self.assertEqual(p['underlying']['price'], 100)
        self.assertEqual(p['rows'], [])

    def test_partial_rows_nonfinite_values_and_incomplete_wings(self):
        d = data(); d['rows'] = d['rows'][99:106]; d['rows'][0]['iv'] = float('nan')
        p = payload(d)
        self.assertEqual(p['quality'], 'PARTIAL')
        self.assertIn('null', json.dumps(p, allow_nan=False))

    def test_regular_hours_boundaries_and_no_backfill(self):
        session = (stamp('09:30'), stamp('16:00'))
        for t in ('09:29', '10:04', '16:04'):
            self.assertIsNone(a.due_slot(stamp(t), session))
        for t, expected in [('09:30','09:30'), ('10:02','10:00'), ('16:01','16:00')]:
            self.assertEqual(a.due_slot(stamp(t), session), stamp(expected))
        self.assertIsNone(a.due_slot(stamp(), None))
        with self.assertRaises(ValueError): a.due_slot(datetime(2026,12,23,10), session)

    def test_holiday_early_close_and_dst(self):
        early = (stamp('09:30', '2026-12-24'), stamp('13:00', '2026-12-24'))
        self.assertEqual(a.due_slot(stamp('13:01', '2026-12-24'), early), early[1])
        self.assertIsNone(a.due_slot(stamp('13:30', '2026-12-24'), early))
        for day in ('2026-07-01','2026-12-23'):
            session = (stamp('09:30',day), stamp('16:00',day))
            self.assertEqual(a.due_slot(stamp('10:00',day).astimezone(ZoneInfo('UTC')),session), stamp('10:00',day))

    def test_actual_calendar_holidays_and_early_close(self):
        try: import pandas_market_calendars
        except ImportError: self.skipTest('Calendar dependency installed in CI')
        self.assertIsNone(a.bounds(datetime(2026,12,25).date()))
        self.assertEqual(a.bounds(datetime(2026,12,24).date())[1].astimezone(ET).hour, 13)

    def test_tick_three_symbols_once_and_disabled_never_fetches(self):
        loader = Mock(side_effect=lambda *_: data())
        session = (stamp('09:30'), stamp('16:00'))
        for _ in range(2): a.tick(self.path, stamp, loader, session)
        self.assertEqual(loader.call_count, 3)
        a.set_enabled(self.path, False)
        a.tick(self.path, lambda: stamp('10:30'), loader, session)
        self.assertEqual(loader.call_count, 3)

    def test_query_validation_and_bounded_summary_vs_full_export(self):
        a.capture(self.path, 'SPY', stamp(), lambda *_: data(), stamp)
        self.assertNotIn('data', a.read(self.path, '2026-12-23')['rows'][0])
        for kwargs in [dict(day='bad'), dict(symbol='AAPL')]:
            with self.assertRaises(ValueError): a.read(self.path, **kwargs)

    def test_price_summary_uses_complete_regular_30m_bars_and_no_raw_history(self):
        events = [bar('09:00'), bar('09:30', 100, 100, 100), bar('10:00', 104, 300, 104), bar('10:30')]
        quote = dict(price=105, stale=False, timestamp=stamp('10:30').isoformat(), source='fixture')
        p = a.summarize_prices(events, stamp('10:30'), (stamp('09:30'),stamp('16:00')), quote, 'fixture')
        self.assertEqual(p['session_vwap'], 103)
        self.assertEqual(p['session_volume'], 400)
        self.assertEqual(p['completed_bars'], 2)
        self.assertEqual(p['latest_interval']['start'], stamp('10:00').isoformat())
        self.assertNotIn('events', p)
        self.assertNotIn('bars', p)
        self.assertEqual(p['vwap_method'], 'provider_30m_vwap_volume_weighted')

    def test_gaps_duplicates_stale_quote_and_approximate_vwap_are_explicit(self):
        session = (stamp('09:30'),stamp('16:00'))
        p = a.summarize_prices([bar('10:00')], stamp('10:30'), session, dict(price=100,stale=True), 'fixture')
        self.assertIsNone(p['session_vwap']); self.assertIsNone(p['price'])
        self.assertEqual(p['coverage'], 'INCOMPLETE')
        p = a.summarize_prices([bar('09:30')], stamp(), session, {}, 'fixture')
        self.assertEqual(p['session_vwap'], 100)
        self.assertIn('approximation', p['vwap_method'])
        p = a.summarize_prices([bar('09:30'),bar('09:30')], stamp(), session, {}, 'fixture')
        self.assertIsNone(p['session_vwap'])

    def test_provider_only_requests_one_expiry_and_bounded_atm_window(self):
        feed = SimpleNamespace(discover_expiries=Mock(return_value=dict(ok=True,expiries=['2026-12-23','2026-12-24'])),
                               get_multi_expiry_chain_snapshot=Mock(return_value=dict(ok=True,spot=100,by_expiry={'2026-12-23':data()['rows']})))
        module = ModuleType(PKG+'.services.tastytrade_feed'); module.feed = feed
        with patch.dict(sys.modules,{module.__name__:module}), patch.object(a,'price_summary',return_value={'price':100}):
            result = a.load('SPY', '2026-12-23')
        self.assertEqual(result['expiry'], '2026-12-23')
        call = feed.get_multi_expiry_chain_snapshot.call_args.kwargs
        self.assertEqual(call['expiries'], ['2026-12-23'])
        self.assertEqual(call['strikes_each_side'], 10)
        self.assertTrue(call['include_atm']); self.assertTrue(call['include_liquidity'])

    def test_production_api_persistence_export_and_validation(self):
        try:
            from flask import Flask, Blueprint, jsonify, request
        except ImportError:
            self.skipTest('Flask installed in CI')
        source = ROOT/'oiapp/scanners/gex_pine_export.py'
        node = next(n for n in ast.parse(source.read_text()).body if isinstance(n,ast.FunctionDef) and n.name=='strike_snapshots_api')
        bp = Blueprint('archive_test', __name__)
        ns = dict(__package__=PKG+'.scanners', gex_pine_bp=bp, jsonify=jsonify, request=request)
        exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),'exec'),ns)
        app = Flask(__name__); app.register_blueprint(bp, url_prefix='/gex')
        config = ModuleType(PKG+'.config'); config.DB_PATH=self.path
        with patch.dict(sys.modules, {config.__name__:config}), app.test_client() as client:
            a.capture(self.path,'SPY',stamp(),lambda *_:data(),stamp)
            self.assertTrue(client.get('/gex/strike-snapshots').get_json()['enabled'])
            self.assertEqual(client.post('/gex/strike-snapshots',json={'enabled':'false'}).status_code,400)
            self.assertFalse(client.post('/gex/strike-snapshots',json={'enabled':False}).get_json()['enabled'])
            response=client.get('/gex/strike-snapshots?day=2026-12-23&download=1')
            self.assertEqual(response.status_code,200)
            self.assertIn('attachment',response.headers['Content-Disposition'])
            self.assertEqual(len(response.get_json()['rows'][0]['data']['rows']),42)
            self.assertEqual(client.get('/gex/strike-snapshots?day=bad').status_code,400)


if __name__ == '__main__':
    unittest.main(verbosity=2)
