"""Market Read rules, saved readings and hit counts; synthetic data and a temporary database."""
from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]
import gex_flow_fixture as fx
from oiapp import services
from oiapp.services import gex_flow_read as flow, gex_flow_recorder as recorder


def given(rows, kind='overnight'):
    return dict(rows=rows, asof='2026-12-23T07:30:00-05:00', night=kind and dict(oi=flow.nearest(rows, 690), kind=kind, asof='2026-12-28T07:30:00-05:00') if rows else None)


def point(minutes, path, trades, rows=None, earlier=(), kind='overnight', **options):
    return flow.sample(fx.collector(minutes, path, trades, **options), given(fx.chain() if rows is None else rows, kind), list(earlier), fx.OPEN+60*minutes)


FALL, RISE, STILL = (lambda m: 690-m*.03), (lambda m: 690+m*.03), (lambda m: 690+.1*(m % 3))


class ReadTests(unittest.TestCase):
    def state(self, *args, **kwargs):
        result = point(*args, **kwargs)
        json.dumps(result, allow_nan=False)
        return result['read']['state'], result

    def test_buying_either_side_lowers_gex_and_selling_raises_it(self):
        for trades, sign in ((fx.buying('put'), -1), (fx.buying('call'), -1), (fx.selling, 1)):
            story = point(40, STILL, trades)['story']
            self.assertGreater(sign*story['by_trades'], 0)
            self.assertAlmostEqual(story['now'], story['start']+story['by_trades']+story['by_price_time'], delta=1)

    def test_direction_needs_price_and_flow_to_agree(self):
        state, down = self.state(60, FALL, fx.buying('put', 6000))
        self.assertEqual(state, 'DOWN_FAST')
        self.assertLess(down['gex'], 0)
        self.assertIn('put buying', ' '.join(down['read']['why']))
        self.assertEqual(self.state(60, RISE, fx.buying('call', 6000))[0], 'UP_FAST')
        self.assertEqual(self.state(60, RISE, fx.buying('put', 6000))[0], 'AGAINST')
        self.assertEqual(self.state(60, FALL, fx.quiet)[0], 'PRICE_ONLY')
        self.assertEqual(self.state(60, STILL, fx.buying('put', 6000))[0], 'UNCONFIRMED')
        for name in ('AGAINST', 'PRICE_ONLY', 'UNCONFIRMED', 'MIXED', 'NO_DATA', 'WARMUP'):
            self.assertNotIn(name, flow.DIRECTION)

    def test_positive_gamma_slows_a_move_and_holds_a_flat_market(self):
        self.assertEqual(self.state(60, FALL, fx.buying('put', 300), fx.chain(120000, 5000, call_wall=689))[0], 'DOWN_SLOW')
        self.assertEqual(self.state(60, STILL, fx.selling)[0], 'RANGE')

    def test_no_read_without_side_coverage_history_or_chain(self):
        self.assertEqual(self.state(20, FALL, fx.buying('put'))[0], 'WARMUP')
        state, result = self.state(60, FALL, fx.buying('put'), share=.3)
        self.assertEqual(state, 'NO_DATA')
        self.assertIsNone(result['read']['direction'])
        self.assertEqual(self.state(60, FALL, fx.buying('put'), [])[0], 'NO_DATA')

    def test_walls_hold_break_and_name_the_trades_there(self):
        rejected = lambda m: 692.8 if m == 45 else 691.6 if m >= 40 else 691.5
        state, result = self.state(60, rejected, fx.selling, fx.chain(60000, 5000))
        self.assertEqual((state, result['walls']['call']['status'], result['walls']['call']['flow']), ('CALL_WALL_HELD', 'HELD', 'BUILDING'))
        self.assertGreater(result['walls']['call']['change_pct'], 0)
        state, result = self.state(90, lambda m: 690+m*.05, lambda m, p: [*fx.quiet(m, p), (693, 'call', 5000, 300)])
        self.assertEqual((state, result['walls']['call']['status'], result['walls']['call']['flow']), ('UP_FAST', 'BROKEN', 'DRAINING'))
        self.assertIn('through the call wall at 693', result['read']['headline'])
        # One print beyond the wall is a test, not a break.
        spike = point(60, lambda m: 693.4 if m == 59 else 692.5, fx.quiet)
        self.assertEqual(spike['walls']['call']['status'], 'TESTING')

    def test_wall_stays_at_its_morning_strike(self):
        first = point(5, STILL, fx.quiet)
        later = point(90, lambda m: 690+m*.05, fx.quiet, fx.chain(call_wall=697), [first])
        self.assertEqual(later['walls']['call']['strike'], 693)

    def test_day_starts_at_930_from_last_nights_open_interest_and_stays_fixed(self):
        first = point(5, STILL, fx.quiet)
        self.assertEqual((first['base']['kind'], first['base']['start']['at'], first['story']['late']), ('overnight', fx.OPEN, False))
        self.assertAlmostEqual(first['base']['start']['gex'], flow.exposure(fx.chain(), {}, 690, '2026-12-28', fx.OPEN)['gex_oi'], places=1)
        later = point(60, STILL, fx.quiet, fx.chain(call_oi=90000), [first])
        self.assertIsNone(later['base'], 'a second capture does not move the start')
        self.assertAlmostEqual(later['gex_oi'], point(60, STILL, fx.quiet)['gex_oi'], places=1)
        self.assertTrue(point(120, STILL, fx.quiet, start=60)['story']['late'])

    def test_older_open_interest_is_replaced_once_last_nights_is_found(self):
        first = point(5, STILL, fx.quiet, kind=None)
        self.assertEqual(first['base']['kind'], 'older')
        self.assertIsNone(point(10, STILL, fx.quiet, earlier=[first], kind=None)['base'])
        self.assertEqual(point(10, STILL, fx.quiet, earlier=[first])['base']['kind'], 'overnight')


class CommentaryTests(unittest.TestCase):
    def test_every_read_has_two_paths_and_trades_that_match_its_direction(self):
        down = point(90, FALL, fx.buying('put', 6000))['commentary']
        self.assertEqual([p['name'] for p in down['paths']], ['Higher', 'Lower'])
        self.assertEqual({t['name'] for t in down['trades']}, {'Put debit spread'})
        self.assertIn('dip', down['avoid'])
        calm = point(90, STILL, fx.selling, fx.chain(call_wall=692, put_wall=688))['commentary']
        self.assertEqual({t['name'] for t in calm['trades']}, {'Call credit spread', 'Put credit spread'})
        self.assertEqual({t['status'] for t in calm['trades']}, {'FITS'})
        waiting = point(90, STILL, fx.buying('put', 6000))['commentary']['trades']
        self.assertEqual([(t['name'], t['status']) for t in waiting], [('Put debit spread', 'WAIT')])
        self.assertTrue(all(t['status'] == 'WAIT' for t in point(90, FALL, fx.quiet)['commentary']['trades']))

    def test_no_entries_before_1030_or_near_the_close_and_none_without_a_read(self):
        for minutes in (45, 360):
            trades = point(minutes, STILL, fx.selling)['commentary']['trades']
            self.assertFalse([t for t in trades if t['status'] == 'FITS'], minutes)
        self.assertIsNone(point(20, STILL, fx.selling)['commentary'])

    def test_debit_strikes_run_toward_the_target_and_exit_is_behind_price(self):
        for path, kind, sign in ((FALL, 'put', -1), (RISE, 'call', 1)):
            trade = point(75, path, fx.buying(kind, 6000))['commentary']['trades'][0]
            buy, sell = (int(leg.split()[1]) for leg in trade['legs'].split(', '))
            self.assertGreater(sign*(sell-buy), 0)
            self.assertIn('above' if kind == 'put' else 'below', trade['exit'])


    def test_spoken_commentary_names_the_trade_or_says_no_trade(self):
        say = point(90, FALL, fx.buying('put', 6000))['commentary']['say']
        self.assertIn('Downside is favoured', say['situation'])
        self.assertIn('puts are being bought at', say['situation'])
        self.assertIn('Put debit spread', say['trade'])
        self.assertIn('above', say['wrong'])
        say = point(90, RISE, fx.buying('put', 6000))['commentary']['say']
        self.assertTrue(say['trade'].startswith('No trade.'))
        self.assertIsNone(say['wrong'])


class RecorderTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = str(Path(self.folder.name)/'t.db')
        self.live = datetime.fromtimestamp(fx.OPEN+1, flow.ET)
        self.started = []
        fake = SimpleNamespace(ACTIVE={}, HELD=set(), LOCK=threading.RLock(), start=lambda s, w: self.started.append(s), stop=lambda s: None)
        for change in (patch.object(services, 'delta_flow_live', fake, create=True), patch.dict(sys.modules, {'oiapp.services.delta_flow_live': fake}), patch.dict(recorder._tried, clear=True)):
            change.start()
            self.addCleanup(change.stop)
        self.fake = fake

    def test_on_by_default_only_in_session_and_not_restarted_every_tick(self):
        recorder.install(self.path, start_worker=False)
        self.assertTrue(recorder.enabled(self.path))
        for when in (self.live-timedelta(minutes=1), self.live+timedelta(hours=7), self.live-timedelta(days=1)):
            recorder.tick(self.path, when)
        self.assertEqual(self.started, [])
        recorder.tick(self.path, self.live)
        recorder.tick(self.path, self.live)
        self.assertEqual(self.started, ['SPY', 'QQQ', 'IWM'])

    def test_off_switch_survives_restart_and_a_manual_stop_is_respected(self):
        self.fake.HELD.add((('SPY', 'today', 'today'), '2026-12-28'))
        recorder.install(self.path, start_worker=False)
        recorder.tick(self.path, self.live)
        self.assertEqual(self.started, ['QQQ', 'IWM'])
        recorder.switch(self.path, False)
        recorder.install(self.path, start_worker=False)
        self.assertFalse(recorder.enabled(self.path))
        recorder._tried.clear()
        recorder.tick(self.path, self.live)
        self.assertEqual(self.started, ['QQQ', 'IWM'])


class NightOpenInterestTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = str(Path(self.folder.name)/'t.db')
        self.opened = datetime.fromtimestamp(fx.OPEN, flow.ET)

    def save(self, stamp, oi):
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute('CREATE TABLE IF NOT EXISTS options (symbol TEXT, expiration TEXT, fetch_ts TEXT, strike REAL, type TEXT, oi INTEGER)')
            con.executemany('INSERT INTO options VALUES(?,?,?,?,?,?)', [('SPY', '2026-12-28', stamp, r['strike'], r['type'], oi) for r in fx.chain()])

    def night(self):
        return flow.night_oi(self.path, 'SPY', '2026-12-28', 690, self.opened)

    def test_uses_this_mornings_capture_and_not_yesterdays_or_a_later_one(self):
        self.assertIsNone(self.night())
        self.save('2026-12-24T12:00:00-05:00', 1)
        self.assertIsNone(self.night(), 'one report behind')
        self.save('2026-12-28T07:30:00-05:00', 2)
        self.save('2026-12-28T11:00:00-05:00', 3)
        found = self.night()
        self.assertEqual((found['kind'], set(found['oi'].values())), ('overnight', {2}))

    def test_falls_back_to_the_first_capture_of_the_session(self):
        with closing(sqlite3.connect(self.path)) as con, con:
            con.execute('CREATE TABLE strike_snapshots (symbol TEXT, slot TEXT, day TEXT, payload TEXT)')
            con.execute('INSERT INTO strike_snapshots VALUES(?,?,?,?)', ('SPY', 'a', '2026-12-28', json.dumps(dict(expiry='2026-12-28', captured_at='2026-12-28T09:31:00-05:00', rows=fx.chain()))))
        found = self.night()
        self.assertEqual((found['kind'], found['oi']['693|call']), ('session', 30000))


class JournalTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = str(Path(self.folder.name)/'t.db')

    def run_day(self, path, trades, last=150):
        for m in range(1, last+1):
            flow.record(self.path, 'SPY', fx.collector(m, path, trades), lambda known: given(fx.chain(), None if known else 'overnight'), fx.OPEN+60*m+20)

    def test_readings_are_saved_once_graded_and_not_double_counted(self):
        self.run_day(FALL, fx.buying('put', 6000))
        with closing(sqlite3.connect(self.path)) as con:
            rows = con.execute('SELECT slot,state,counted,payload,outcome FROM gex_flow_readings ORDER BY slot').fetchall()
        self.assertEqual(len(rows), len({r[0] for r in rows}))
        self.assertGreaterEqual(len(rows), 30)
        counted = [json.loads(r[3])['at'] for r in rows if r[2] and r[1] == 'DOWN_FAST']
        self.assertTrue(all(b-a >= 1800 for a, b in zip(counted, counted[1:])))
        for at, body in ((json.loads(r[3])['at'], r[4]) for r in rows):
            self.assertEqual(body is None, at > fx.OPEN+60*120)
            if body:
                self.assertEqual(json.loads(body)['result'], 'DOWN')
        result = flow.read(self.path, datetime.fromtimestamp(fx.OPEN+9000, flow.ET), {'SPY': 'collecting'})
        json.dumps(result, allow_nan=False)
        spy = result['results'][0]
        self.assertTrue(result['live'])
        self.assertEqual(spy['walls'], dict(call=693, put=687))
        self.assertTrue(spy['start']['time'].endswith('T09:30'))
        self.assertEqual(len(spy['prices']), 150)
        self.assertIsNone(next(s for s in spy['score'] if s['state'] == 'DOWN_FAST')['rate'], 'one day is not a rate')
        self.assertIsNone(result['results'][1]['latest'])

    def test_missing_prices_are_not_graded(self):
        reading = point(60, FALL, fx.buying('put', 6000))
        self.assertIsNone(flow.grade(reading, fx.collector(75, FALL, fx.quiet)['bars']))

    def test_reader_survives_a_database_without_readings(self):
        result = flow.read(self.path, datetime.fromtimestamp(fx.OPEN-3600, flow.ET), {})
        self.assertFalse(result['live'])
        self.assertEqual([r['status'] for r in result['results']], ['off']*3)

    def test_rate_needs_enough_readings_on_enough_days_and_shows_the_usual_rate(self):
        day = lambda i: str(datetime(2026, 1, 1).date()+timedelta(days=i))
        body = lambda result: json.dumps(dict(result=result, move=1, held=False))
        rows = [(day(i % 12), 'DOWN_FAST', body('DOWN' if i % 3 else 'UP')) for i in range(36)]+[(day(i), 'MIXED', body('UP')) for i in range(12)]
        item = flow.scorecard(rows)[0]
        self.assertEqual((item['n'], item['rate'], item['usual']), (36, 67, 50))
        self.assertTrue(item['range'][0] < 67 < item['range'][1])
        self.assertIsNone(flow.scorecard([(day(0), s, b) for _, s, b in rows])[0]['rate'])


if __name__ == '__main__':
    unittest.main()
