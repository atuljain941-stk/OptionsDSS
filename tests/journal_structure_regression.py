"""Causal two-bar journal warnings, DTE routing, durable dedupe and dispatch."""
from contextlib import closing
from datetime import datetime, timedelta
import importlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
PKG = '_journal_structure_test'
for suffix, path in [('', ROOT/'oiapp'), ('.services', ROOT/'oiapp/services')]:
    module = types.ModuleType(PKG+suffix);module.__path__=[str(path)];sys.modules[module.__name__]=module
config = types.ModuleType(PKG+'.config');config.DB_PATH='unused';sys.modules[config.__name__]=config
service = importlib.import_module(PKG+'.services.journal_structure')
outbox = importlib.import_module(PKG+'.services.alert_outbox')
clock = importlib.import_module(PKG+'.services.market_clock')
ET = ZoneInfo('America/New_York')


def candles(highs=(102,103,110,106,104,107,105,104)):
    return pd.DataFrame([(h-2,h,h-3,h-1) for h in highs],
        columns=['Open','High','Low','Close'],index=pd.date_range('2026-12-30 08:00',periods=len(highs),freq='1h',tz=ET))


def trade(**kw):
    return dict(dict(id=1,symbol='SPY',status='OPEN',trade_type='PS',expiry='2027-01-04',entry_date='2026-12-29',entry_reason='[OTHER] test'),**kw)


class EngineTests(unittest.TestCase):
    def test_provider_forming_candles_excluded_and_contiguous_history_required(self):
        data=importlib.import_module(PKG+'.services.mrt_monitor_data')
        days=pd.date_range('2026-12-01','2026-12-30',freq='B')
        cal=pd.DataFrame(dict(market_open=(days+pd.Timedelta(hours=9,minutes=30)).tz_localize(ET),
                              market_close=(days+pd.Timedelta(hours=16)).tz_localize(ET)),index=days)
        now=pd.Timestamp('2026-12-30 14:00',tz=ET)
        raw=pd.DataFrame([(100,102,99,101)]*13,columns=['Open','High','Low','Close'],
                         index=pd.date_range('2026-12-30 09:30',periods=13,freq='30min',tz=ET))
        f=data.complete(raw,cal.tail(1),'4h',30,now)
        self.assertEqual(list(f.index),[pd.Timestamp('2026-12-30 13:30',tz=ET)])
        ends=[r for _,r,_ in data.buckets(cal,240,30) if r <= now-pd.Timedelta(seconds=5)]
        bars=pd.DataFrame([(100,102,99,101)]*len(ends),columns=['Open','High','Low','Close'],index=pd.DatetimeIndex(ends))
        with patch.object(data,'schedule',return_value=cal),patch.object(data,'load',return_value=bars) as load:
            checked=service.load_bars(dict(symbol='SPY'),'4h',now)
            self.assertEqual(len(checked),len(ends));self.assertEqual(load.call_args.kwargs,dict(warmup=False,history_bars=80))
        with patch.object(data,'schedule',return_value=cal),patch.object(data,'load',return_value=bars.drop(bars.index[-5])):
            with self.assertRaisesRegex(ValueError,'Missing completed history'):
                service.load_bars(dict(symbol='SPY'),'4h',now)

    def test_explicit_direction_and_all_dte_boundaries_in_et(self):
        now=datetime(2026,12,30,23,30,tzinfo=ET)
        for dte,tf in [(30,'1d'),(16,'1d'),(15,'4h'),(8,'4h'),(7,'1h'),(5,'1h'),(0,'1h')]:
            for tt,side in [('PS','bull'),('CB','bull'),('CS','bear'),('PB','bear')]:
                p=service.trade_plan(trade(trade_type=tt,expiry=str(now.date()+timedelta(days=dte))),now.astimezone(ZoneInfo('UTC')))
                self.assertEqual((p['timeframe'],p['side'],p['dte']),(tf,side,dte))
        self.assertIsNone(service.trade_plan(trade(expiry='2026-12-29'),now))
        self.assertIsNone(service.trade_plan(trade(status='CLOSED'),now))
        self.assertIsNone(service.trade_plan(trade(trade_type='IC'),now))
        with self.assertRaises(ValueError):service.trade_plan(trade(expiry=''),now)
    def test_lower_high_requires_two_closed_right_candles_and_mirrors(self):
        f=candles();self.assertIsNone(service.swing_event(f.iloc[:-1],'bull'))
        r=service.swing_event(f,'bull');self.assertEqual((r['pattern'],r['previous_swing'],r['swing']),("LH",110,107))
        self.assertEqual(r['confirmed_at'],f.index[-1].isoformat());self.assertEqual(r['swing_at'],f.index[-3].isoformat())
        mirrored=f.copy();mirrored['Open']=220-f.Open;mirrored['Close']=220-f.Close
        mirrored['High']=220-f.Low;mirrored['Low']=220-f.High
        r=service.swing_event(mirrored,'bear');self.assertEqual((r['pattern'],r['previous_swing'],r['swing']),("HL",110,113))
        self.assertIsNone(service.swing_event(f,'bear'))
    def test_equal_highs_or_forming_swing_do_not_confirm_and_old_event_does_not_repeat(self):
        for highs in [(102,103,110,106,104,110,105,104),(102,103,110,106,104,107,107,104),
                      (102,103,110,106,104,107,105,108)]:
            self.assertIsNone(service.swing_event(candles(highs),'bull'))
        later=candles((102,103,110,106,104,107,105,104,103))
        self.assertIsNone(service.swing_event(later,'bull'))
    def test_invalid_ohlc_and_timestamps_fail_closed(self):
        f=candles();f.iloc[-1,1]=float('nan')
        with self.assertRaises(ValueError):service.swing_event(f,'bull')
        f=candles();f.index=f.index.tz_localize(None)
        with self.assertRaises(ValueError):service.swing_event(f,'bull')
        with self.assertRaises(ValueError):service.swing_event(candles(),'neutral')


class MonitorTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.db=Path(self.tmp.name)/'test.db'
        config.DB_PATH=self.db;outbox.DB_PATH=self.db;outbox._table_ready=False;service._observed.clear()
        self.on=patch.object(service,'enabled',return_value=True);self.on.start()
        service.install()
        with closing(service.connection()) as c:
            c.execute('CREATE TABLE trades(id INTEGER PRIMARY KEY,symbol TEXT,status TEXT,trade_type TEXT,expiry TEXT,entry_date TEXT,entry_reason TEXT)')
            t=trade();c.execute('INSERT INTO trades VALUES(:id,:symbol,:status,:trade_type,:expiry,:entry_date,:entry_reason)',t);c.commit()
        self.bars=candles().iloc[:-1]
        self.item=patch.object(service,'item_for',return_value={});self.item.start()
        self.expected=patch.object(service,'expected',side_effect=lambda *a:self.bars.index[-1]);self.expected.start()
        self.loader=patch.object(service,'load_bars',side_effect=lambda *a:self.bars);self.load=self.loader.start()
    def tearDown(self):
        self.loader.stop();self.expected.stop();self.item.stop();self.on.stop();self.tmp.cleanup()
    def now(self):return (self.bars.index[-1]+pd.Timedelta(seconds=10)).to_pydatetime()
    def run_pass(self):return service.run_once(self.now())
    def rows(self,table):
        with closing(service.connection()) as c:return [dict(r) for r in c.execute('SELECT * FROM '+table)]
    def execute(self,sql):
        with closing(service.connection()) as c:c.execute(sql);c.commit()
    def new_event(self):
        self.run_pass();self.bars=candles();return self.run_pass()
    def test_first_observation_is_baseline_then_one_warning_without_reason_filter(self):
        r=self.run_pass();self.assertEqual(r['queued'],0)
        self.bars=candles();r=self.run_pass();self.assertEqual((r['checked'],r['queued']),(1,1),r)
        event=self.rows('journal_structure_events')[0];payload=json.loads(event['body'])
        self.assertEqual((payload['timeframe'],payload['pattern']),('1h','LH'))
        row=self.rows('alert_outbox')[0];self.assertEqual(row['source'],'journal_structure')
        self.assertIn('2 completed candles',row['message']);self.assertIn('trade #1',row['message'])
        self.assertEqual(self.run_pass()['queued'],0);self.assertEqual(len(self.rows('alert_outbox')),1)
        service._observed.clear()  # process restart must not repeat the event
        self.assertEqual(self.run_pass()['queued'],0)
    def test_each_trade_alerts_independently_and_reads_shared(self):
        self.execute("INSERT INTO trades VALUES(2,'SPY','OPEN','CB','2027-01-04','2026-12-29','[EMA13] test')")
        r=self.new_event();self.assertEqual(r['queued'],2);self.assertEqual(self.load.call_count,2)
        self.assertEqual(len(self.rows('journal_structure_events')),2)
    def test_timeframe_change_records_baseline_without_historical_alert(self):
        self.run_pass();self.execute("UPDATE trades SET expiry='2027-01-12'")
        self.bars=candles();r=self.run_pass();self.assertEqual(r['queued'],0)
        self.assertEqual(self.rows('journal_structure_state')[0]['timeframe'],'4h')
        # The automatic 16 -> 15 DTE transition changes only the timeframe.
        t=trade(expiry='2027-01-15');a=datetime(2026,12,30,12,tzinfo=ET);b=a+timedelta(days=1)
        p1=service.trade_plan(t,a);p2=service.trade_plan(t,b)
        self.assertEqual(p1['signature'],p2['signature']);self.assertEqual((p1['timeframe'],p2['timeframe']),('1d','4h'))
    def test_first_observation_of_already_confirmed_pattern_never_alerts(self):
        self.bars=candles();self.assertEqual(self.run_pass()['queued'],0)
    def test_expired_closed_neutral_and_master_off_do_not_read_prices(self):
        for sql in ["UPDATE trades SET status='CLOSED'","UPDATE trades SET status='OPEN',expiry='2026-12-29'","UPDATE trades SET expiry='2027-01-04',trade_type='IC'"]:
            self.execute(sql);self.assertEqual(self.run_pass()['checked'],0)
        self.assertEqual(self.load.call_count,0)
        with patch.object(service,'enabled',return_value=False):self.assertFalse(self.run_pass()['enabled'])
    def test_failed_data_retries_without_advancing_watermark(self):
        self.run_pass();before=self.rows('journal_structure_state')[0]['last_close'];self.bars=candles()
        with patch.object(service,'load_bars',side_effect=ValueError('Incomplete 1h provider candles')):
            r=self.run_pass();self.assertFalse(r['ok']);self.assertIn('Incomplete 1h',r['errors'][0])
        self.assertEqual(self.rows('journal_structure_state')[0]['last_close'],before)
        self.assertEqual(self.run_pass()['queued'],1)
    def test_stale_candle_is_rejected_and_older_signal_is_not_sent(self):
        self.run_pass();self.bars=candles()
        with patch.object(service,'load_bars',return_value=self.bars.iloc[:-1]):self.assertFalse(self.run_pass()['ok'])
        self.assertEqual(len(self.rows('alert_outbox')),0)
        now=self.now()+timedelta(hours=1)
        self.assertEqual(service.run_once(now)['queued'],0)
    def test_changed_or_closed_trade_rechecked_in_atomic_write(self):
        self.run_pass();plan=service.trade_plan(trade(),self.now());self.bars=candles()
        event=service.swing_event(self.bars,'bull');self.execute("UPDATE trades SET status='CLOSED'")
        self.assertEqual(service.persist(plan,event['confirmed_at'],event,self.now()),'Position changed')
        self.assertEqual(len(self.rows('alert_outbox')),0)
    def test_delivery_checks_master_position_expiry_and_timeframe(self):
        self.new_event();payload=json.loads(self.rows('alert_outbox')[0]['payload_json']);now=self.now()
        self.assertTrue(service.delivery_allowed(payload,now))
        self.assertFalse(service.delivery_allowed(payload,now+timedelta(minutes=11)))
        with patch.object(service,'enabled',return_value=False):self.assertFalse(service.delivery_allowed(payload,now))
        self.execute("UPDATE trades SET status='CLOSED'");self.assertFalse(service.delivery_allowed(payload,now))
        self.execute("UPDATE trades SET status='OPEN',expiry='2027-01-12'");self.assertFalse(service.delivery_allowed(payload,now))
    def test_outbox_dispatch_claims_once_and_logs_delivery(self):
        self.new_event()
        with patch.object(clock,'market_now',return_value=self.now()),patch.object(outbox,'_dispatch',return_value=(True,None)) as send:
            self.assertEqual(outbox.process_due_alerts()['sent'],1)
            self.assertEqual(outbox.process_due_alerts()['sent'],0);self.assertEqual(send.call_count,1)
        self.assertEqual(self.rows('alert_outbox')[0]['status'],'sent')
    def test_closed_before_delivery_suppressed_and_visible(self):
        self.new_event();self.execute("UPDATE trades SET status='CLOSED'")
        with patch.object(clock,'market_now',return_value=self.now()),patch.object(outbox,'_dispatch') as send:
            self.assertEqual(outbox.process_due_alerts()['failed'],1);send.assert_not_called()
        self.assertEqual(service.status()['events'][0]['delivery'],'failed')
    def test_atomic_rollback_keeps_event_and_watermark_retryable(self):
        self.run_pass();before=self.rows('journal_structure_state')[0]['last_close'];self.bars=candles()
        with patch.object(outbox,'enqueue_in_transaction',side_effect=sqlite3.OperationalError('database locked')):
            self.assertFalse(self.run_pass()['ok'])
        self.assertEqual(self.rows('journal_structure_events'),[])
        self.assertEqual(self.rows('journal_structure_state')[0]['last_close'],before)
        self.assertEqual(self.run_pass()['queued'],1)
    def test_lease_and_bounded_rotation(self):
        for i in range(2,11):
            self.execute(f"INSERT INTO trades VALUES({i},'SYM{i}','OPEN','PS','2027-01-04','2026-12-29','')")
        r=self.run_pass();self.assertEqual(r['checked'],8)
        r=self.run_pass();self.assertEqual(r['checked'],8)
        self.assertEqual(len(self.rows('journal_structure_state')),10)
        self.execute('UPDATE journal_structure_runtime SET lease_until=9999999999')
        self.assertIn('Another worker',self.run_pass()['skipped'])


if __name__ == '__main__':unittest.main()
