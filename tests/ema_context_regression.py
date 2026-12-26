"""Price-context causality, daily-only entries, durable dedupe and dispatch guards."""
from dataclasses import asdict
import importlib
import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock,patch
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[1];PKG='_ema_context_tests'
pkg=types.ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg
cfg=types.ModuleType(PKG+'.config');cfg.DB_PATH=':memory:';sys.modules[cfg.__name__]=cfg
engine=importlib.import_module(PKG+'.services.ema_context_engine')
service=importlib.import_module(PKG+'.services.ema_context')
outbox=importlib.import_module(PKG+'.services.alert_outbox')
market=importlib.import_module(PKG+'.services.ema_market_context')
ET='America/New_York'


def frame(closes):
    closes=np.asarray(closes,dtype=float);opens=np.r_[closes[0],closes[:-1]]
    idx=(pd.bdate_range(end='2026-12-23',periods=len(closes)).tz_localize(ET)+pd.Timedelta(hours=16)).tz_convert('UTC')
    f=pd.DataFrame(dict(Open=opens,High=np.maximum(opens,closes)+.5,Low=np.minimum(opens,closes)-.5,Close=closes),index=idx)
    f.attrs['expected_closes']=[t.isoformat() for t in idx];return f


def breakout():return frame(np.r_[np.linspace(80,110,360),110+.25*np.sin(np.arange(40)),112])


def mirror(f):
    x=f.copy();x.Open=250-f.Open;x.Close=250-f.Close;x.High=250-f.Low;x.Low=250-f.High
    return x


class EngineTests(unittest.TestCase):
    def test_defaults_are_daily_only(self):
        c=engine.settings();self.assertEqual(c.timeframe,'1d');self.assertNotIn('entry_tf',asdict(c))
        self.assertEqual(engine.settings({'timeframe':'2m'}).timeframe,'2m')
        with self.assertRaises(ValueError):engine.settings({'timeframe':'nonsense'})
        for values in ({'lookback':0},{'max_stretch':float('nan')},{'contexts':[]},{'side':'sideways'}):
            with self.assertRaises(ValueError):engine.settings(values)

    def test_minimum_gap_validation_and_legacy_default(self):
        self.assertEqual(engine.settings({}).min_ema_gap_pct,0)
        self.assertEqual(engine.settings({'min_ema_gap_pct':'0.25'}).min_ema_gap_pct,.25)
        for value in (-.1,101,float('nan'),float('inf'),True,'bad',None):
            with self.assertRaises(ValueError):engine.settings({'min_ema_gap_pct':value})

    def test_gap_filter_is_symmetric_inclusive_and_preserves_context(self):
        bull=breakout()
        continuation=frame(np.r_[np.linspace(80,112,380),111.5,111,110.5,112])
        reversal=frame(np.r_[np.full(400,150.),np.linspace(150,90,30),np.linspace(90,135,25)])
        recovery=None
        for end in range(431,len(reversal)+1):
            f=reversal.iloc[:end]
            r=engine.analyze(f,{'max_stretch':4},now=f.index[-1])
            if r['match'] and r['context']=='reversal':recovery=f;break
        self.assertIsNotNone(recovery)
        for original,options in ((bull,{}),(continuation,{'first_touch_only':False}),(recovery,{'max_stretch':4})):
            for f in (original,mirror(original)):
                a=engine.analyze(f,options,now=f.index[-1]);self.assertTrue(a['match'],a)
                gap=abs(a['setup']['ema13']-a['setup']['ema50'])/a['setup']['ema50']*100
                self.assertAlmostEqual(gap,a['setup']['ema_gap_pct'])
                blocked=engine.analyze(f,dict(options,min_ema_gap_pct=gap+.1),now=f.index[-1])
                self.assertFalse(blocked['match']);self.assertIsNone(blocked['entry']);self.assertIsNone(blocked['signal_time'])
                self.assertEqual(blocked['context'],a['context']);self.assertEqual(blocked['setup']['subtype'],a['setup']['subtype'])
                self.assertIn('below minimum',blocked['status']);self.assertIn('EMA gap',blocked['commentary'])
                self.assertTrue(engine.analyze(f,dict(options,min_ema_gap_pct=gap),now=f.index[-1])['match'])

    def test_prior_consolidation_breakout_on_daily_close(self):
        f=breakout();r=engine.analyze(f,now=f.index[-1])
        self.assertTrue(r['match'],r);self.assertEqual(r['context'],'consolidation');self.assertEqual(r['side'],'bull')
        self.assertEqual(r['entry'],112);self.assertEqual(r['signal_time'],f.index[-1].isoformat())
        self.assertIn('Prior 20 bars',r['commentary']);self.assertIn('RSI',r['commentary']);self.assertIn('MACD',r['commentary'])

    def test_bearish_is_price_mirror_of_bullish(self):
        f=breakout();a=engine.analyze(f,now=f.index[-1]);b=engine.analyze(mirror(f),now=f.index[-1])
        self.assertTrue(b['match'],b);self.assertEqual(b['side'],'bear');self.assertEqual(b['context'],a['context'])
        self.assertAlmostEqual(b['entry'],250-a['entry']);self.assertAlmostEqual(b['setup']['extension'],-a['setup']['extension'])

    def test_overstretched_is_watch_only_not_a_short(self):
        f=breakout();r=engine.analyze(f,{'max_stretch':.25},now=f.index[-1])
        self.assertFalse(r['match']);self.assertEqual(r['context'],'overstretched');self.assertEqual(r['side'],'bull')

    def test_chop_blocks_repeated_crossover_noise(self):
        f=frame(np.r_[np.full(340,100.),100+np.tile([-3,3],30)])
        r=engine.analyze(f,now=f.index[-1]);self.assertFalse(r['match']);self.assertEqual(r['context'],'choppy')

    def test_continuation_waits_for_a_pullback_recovery(self):
        f=frame(np.r_[np.linspace(80,112,380),111.5,111,110.5,112])
        r=engine.analyze(f,{'first_touch_only':False},now=f.index[-1]);self.assertTrue(r['match'],r);self.assertEqual(r['context'],'continuation')
        self.assertIn('pullback',r['setup']['subtype'].lower())

    def test_reversal_watch_then_ema_confirmed_reversal(self):
        f=frame(np.r_[np.full(400,150.),np.linspace(150,90,30),np.linspace(90,135,25)])
        watches=[];confirmed=[]
        for end in range(431,len(f)+1):
            r=engine.analyze(f.iloc[:end],{'max_stretch':4},now=f.index[end-1])
            if r['context']=='reversal' and not r['setup']['aligned']:watches.append(r)
            if r['context']=='reversal' and r['match']:confirmed.append(r)
        self.assertTrue(watches);self.assertTrue(confirmed)
        self.assertTrue(all(not r['match'] for r in watches))

    def test_forming_and_future_candles_cannot_change_a_past_signal(self):
        f=breakout();a=engine.analyze(f,now=f.index[-1]);later=f.copy()
        later.loc[f.index[-1]+pd.Timedelta(days=1)]=[112,999,1,900]
        self.assertEqual(a,engine.analyze(later,now=f.index[-1]))

    def test_unchanged_aligned_trend_is_not_a_new_daily_signal(self):
        f=frame(np.linspace(80,140,420));r=engine.analyze(f,now=f.index[-1])
        self.assertFalse(r['match']);self.assertTrue(r['setup']['aligned'])

    def test_missing_warmup_duplicate_and_invalid_data_are_unavailable(self):
        f=breakout()
        for bad in (f.tail(100),pd.concat([f,f.tail(1)]),f.assign(Low=999)):
            with self.assertRaises(ValueError):engine.analyze(bad,now=f.index[-1])

    def test_first_ema13_touch_is_distinct_from_a_second_touch(self):
        raw=frame(np.r_[np.full(400,150.),np.linspace(150,90,30),np.linspace(90,135,25)])
        base=raw.Close.iloc[:451].to_numpy();pre=frame(np.r_[base,np.full(5,base[-1])])
        avg=float(engine.features(pre).ema13.iloc[-1]);f=frame(np.r_[pre.Close,avg+.7])
        fast=float(engine.features(f).ema13.iloc[-1]);f.iloc[-1,f.columns.get_loc('Open')]=fast+.05
        f.iloc[-1,f.columns.get_loc('Low')]=fast-.1;f.iloc[-1,f.columns.get_loc('High')]=f.Close.iloc[-1]+.2
        a=engine.analyze(f,now=f.index[-1]);self.assertTrue(a['match'],a)
        blocked=engine.analyze(f,{'min_ema_gap_pct':100},now=f.index[-1])
        self.assertFalse(blocked['match']);self.assertIn('EMA13',blocked['setup']['first_touch']['confirmed'])
        self.assertIn('EMA13',a['setup']['first_touch']['confirmed']);self.assertIn('First EMA13',a['setup']['subtype'])
        mirrored=engine.analyze(mirror(f),now=f.index[-1]);self.assertTrue(mirrored['match']);self.assertEqual(mirrored['side'],'bear')
        later=f.copy();at=f.index[-1]+pd.Timedelta(days=1)
        close=fast+.7;next_fast=fast+(close-fast)/7
        later.loc[at]=[next_fast+.05,close+.2,next_fast-.1,close]
        later.attrs['expected_closes']=[t.isoformat() for t in later.index]
        b=engine.analyze(later,now=at)
        self.assertFalse(b['setup']['first_touch']['ema13']);self.assertFalse(b['match'],b)
        self.assertFalse(engine.analyze(later,{'min_ema_gap_pct':100},now=at)['setup']['first_touch']['ema13'])

    def test_ema50_has_its_own_first_touch_after_an_earlier_ema13_touch(self):
        idx=pd.date_range('2026-01-01',periods=6,tz='UTC')
        x=pd.DataFrame(dict(Open=[10,13,14,13,13.1,12.5],High=[11,14,15,14,14,14],Low=[9,12,13,12.5,12.8,12],Close=[10,13,14,13.5,13.2,13],
                            ema13=[11,11,12,12.5,13,13.2],ema50=[12,10.5,11,11.5,12,12],aligned=[-1,1,1,1,1,1],cross=[False,True,False,False,False,False]),index=idx)
        x.attrs['expected_closes']=[t.isoformat() for t in idx]
        self.assertEqual(engine.first_touches(x,1,1)['confirmed'],[])
        self.assertEqual(engine.first_touches(x,3,1)['confirmed'],['EMA13'])
        self.assertEqual(engine.first_touches(x,5,1)['confirmed'],['EMA50'])
        missing=x.drop(x.index[2])
        self.assertFalse(engine.first_touches(missing,4,1)['history_verified'])
        self.assertEqual(engine.first_touches(missing,4,1)['confirmed'],[])


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.db=str(Path(self.tmp.name)/'test.db')
        self.patches=[patch.object(service,'DB_PATH',self.db),patch.object(market,'DB_PATH',self.db),patch.object(outbox,'DB_PATH',self.db),patch.object(outbox,'_table_ready',False)]
        for p in self.patches:p.start();self.addCleanup(p.stop)
        self.sn=Mock();self.master={'enabled':True,'ai_gate_enabled':False};self.sn.get_config.side_effect=lambda:self.master.copy()
        self.sn._apply_ai_gate.return_value={'allow':True,'note':None}
        self.cfg=service.config({});self.cfg['telegram']=True
        self.src=dict(id=7,kind='ema_context',enabled=True,query_text=json.dumps(self.cfg),watchlist_id='',refresh_before_run=True)
        self.sn.get_source.side_effect=lambda sid:self.src.copy() if sid==7 else None
        self.p=patch.object(service,'notifier',return_value=self.sn);self.p.start();self.addCleanup(self.p.stop)
        service.install()
        with sqlite3.connect(self.db) as c:
            c.execute('CREATE TABLE watchlists(id INTEGER PRIMARY KEY,name TEXT)')
            c.execute('CREATE TABLE watchlist_symbols(watchlist_id INTEGER,symbol TEXT)')
        self.f=breakout();self.now=self.f.index[-1]+pd.Timedelta(seconds=30)
        self.row=dict(engine.analyze(self.f,now=self.now),symbol='SPY',contract='SPY')

    def counts(self):
        with sqlite3.connect(self.db) as c:return tuple(c.execute('SELECT COUNT(*) FROM '+t).fetchone()[0] for t in ('ema_context_events','alert_outbox'))

    def test_save_creates_independent_monitors_and_only_explicit_id_updates(self):
        self.sn.create_source.side_effect=[dict(id=8),dict(id=9)]
        self.sn.update_source.return_value=dict(id=7)
        with patch.object(service,'view',side_effect=lambda sid:dict(id=sid)):
            for tf,gap in (('1d',.5),('4h',.25)):
                service.save(dict(label=tf,enabled=True,config=dict(timeframe=tf,min_ema_gap_pct=gap,symbols=['SPY'])))
            self.assertEqual(self.sn.create_source.call_count,2)
            self.sn.update_source.assert_not_called()
            self.assertEqual([json.loads(c.args[0]['query_text'])['timeframe'] for c in self.sn.create_source.call_args_list],['1d','4h'])
            self.assertEqual([json.loads(c.args[0]['query_text'])['min_ema_gap_pct'] for c in self.sn.create_source.call_args_list],[.5,.25])
            service.save(dict(source_id=7,label='Updated',config=dict(symbols=['QQQ'])))
            self.assertEqual(self.sn.update_source.call_args.args[0],7)

    def previous(self):
        with sqlite3.connect(self.db) as c:
            r=c.execute('SELECT body FROM ema_context_rows WHERE source_id=7 AND symbol="SPY"').fetchone()
        return json.loads(r[0]) if r else {}

    def queue(self):
        before=dict(self.row,bar_close=(self.f.index[-1]-pd.Timedelta(days=1)).isoformat(),policy=service.policy(self.cfg))
        return service._persist(self.src,self.cfg,'SPY',dict(self.row),before,self.now)

    def test_first_read_is_baseline_and_no_telegram_is_queued(self):
        self.assertFalse(service._persist(self.src,self.cfg,'SPY',dict(self.row),{},self.now))
        self.assertEqual(self.counts(),(0,0));self.assertTrue(self.previous()['baseline'])

    def test_one_event_per_signal_candle_survives_repeated_checks(self):
        self.assertTrue(self.queue());self.assertFalse(self.queue());self.assertEqual(self.counts(),(1,1))
        prior=self.previous();later=dict(self.row,bar_close=(self.f.index[-1]+pd.Timedelta(days=1)).isoformat(),signal_time=(self.f.index[-1]+pd.Timedelta(days=1)).isoformat())
        self.assertTrue(service._persist(self.src,self.cfg,'SPY',later,prior,self.now+pd.Timedelta(days=1)))
        self.assertEqual(self.counts(),(2,2))

    def test_atomic_outbox_failure_rolls_back_signal_and_reading(self):
        with patch.object(outbox,'enqueue_in_transaction',side_effect=RuntimeError('DB busy')):
            with self.assertRaises(RuntimeError):self.queue()
        self.assertEqual(self.counts(),(0,0));self.assertFalse(self.previous())

    def test_telegram_off_records_screen_signal_without_dispatch(self):
        self.cfg['telegram']=False;self.assertFalse(self.queue());self.assertEqual(self.counts(),(1,0))

    def test_ai_gate_is_honored(self):
        self.master['ai_gate_enabled']=True;self.sn._apply_ai_gate.return_value={'allow':False,'note':'blocked fixture'}
        self.assertFalse(self.queue());self.assertEqual(self.counts(),(1,0))

    def test_dispatch_checks_switches_expiry_policy_and_current_signal(self):
        self.queue()
        with sqlite3.connect(self.db) as c:payload=json.loads(c.execute('SELECT payload_json FROM alert_outbox').fetchone()[0])
        with patch.object(service,'market_now',return_value=self.now):
            self.assertTrue(service.delivery_allowed(payload))
            self.src['enabled']=False;self.assertFalse(service.delivery_allowed(payload));self.src['enabled']=True
            self.master['enabled']=False;self.assertFalse(service.delivery_allowed(payload));self.master['enabled']=True
            changed=dict(self.cfg,max_stretch=3);self.src['query_text']=json.dumps(changed);self.assertFalse(service.delivery_allowed(payload));self.src['query_text']=json.dumps(self.cfg)
            self.src['query_text']=json.dumps(dict(self.cfg,min_ema_gap_pct=.5));self.assertFalse(service.delivery_allowed(payload));self.src['query_text']=json.dumps(self.cfg)
        with patch.object(service,'market_now',return_value=self.now+pd.Timedelta(hours=2)):self.assertFalse(service.delivery_allowed(payload))

    def test_outbox_dispatches_once_and_uses_existing_telegram_adapter(self):
        self.queue()
        with patch.object(service,'market_now',return_value=self.now),patch.object(outbox,'_dispatch',return_value=(True,None)) as send:
            first=outbox.process_due_alerts(source='ema_context');outbox.process_due_alerts(source='ema_context')
            self.assertEqual(send.call_count,1);self.assertEqual(first['sent'],1)

    def test_preview_never_consumes_events_and_only_loads_daily(self):
        cal=pd.DataFrame(dict(market_open=[self.f.index[-1]-pd.Timedelta(hours=6.5)],market_close=[self.f.index[-1]]),index=pd.DatetimeIndex([self.f.index[-1].tz_convert(ET).date()]))
        def load(item,tf,now):self.assertEqual(tf,'1d');return self.f
        with patch.object(service.data,'schedule',return_value=cal):
            r=service.run(self.src,dry_run=True,loader=load,clock=lambda:self.now)
        self.assertFalse(r['errors'],r);self.assertTrue(r['rows'][0]['match']);self.assertEqual(self.counts(),(0,0));self.assertFalse(self.previous())

    def test_scheduled_same_closed_candle_reuses_cached_reading(self):
        cal=pd.DataFrame(dict(market_open=[self.f.index[-1]-pd.Timedelta(hours=6.5)],market_close=[self.f.index[-1]]),index=pd.DatetimeIndex([self.f.index[-1].tz_convert(ET).date()]))
        load=Mock(return_value=self.f)
        with patch.object(service.data,'schedule',return_value=cal):
            service.run(self.src,scheduled=True,loader=load,clock=lambda:self.now)
            r=service.run(self.src,scheduled=True,loader=load,clock=lambda:self.now+pd.Timedelta(minutes=1))
        self.assertFalse(r['errors'],r);self.assertEqual(load.call_count,3) # three configured ETFs, once each
        self.assertEqual(r['cached'],3);self.assertEqual(self.counts(),(0,0))

    def test_source_or_master_disabled_never_fetches_prices(self):
        load=Mock();self.master['enabled']=False
        r=service.run(self.src,scheduled=True,loader=load);self.assertTrue(r['paused']);load.assert_not_called()

    def test_sector_and_spy_snapshots_are_stored_and_reused_asof_signal(self):
        cal=pd.DataFrame(dict(market_open=self.f.index-pd.Timedelta(hours=6.5),market_close=self.f.index),index=pd.DatetimeIndex(self.f.index.tz_convert(ET).date))
        with sqlite3.connect(self.db) as db:
            db.execute('CREATE TABLE sector_cache(symbol TEXT PRIMARY KEY,sector TEXT)')
            db.execute("INSERT INTO sector_cache VALUES('AMZN','Consumer Cyclical')")
        load=Mock(return_value=self.f)
        with patch.object(market.data,'schedule',return_value=cal):
            row=dict(self.row);market.enrich('AMZN',row,load)
            self.assertEqual(row['sector']['etf'],'XLY');self.assertEqual(row['market_regime']['state'],'Bullish')
            self.assertEqual(load.call_count,2)
            market.enrich('AMZN',dict(self.row),load);self.assertEqual(load.call_count,2)
            future=self.f.copy();future.loc[self.f.index[-1]+pd.Timedelta(days=1)]=[112,999,1,900]
            value=market.snapshot('SPY',self.now,lambda s:future,True)
            self.assertEqual(value['bar_close'],self.f.index[-1].isoformat());self.assertEqual(value['close'],112)
        with sqlite3.connect(self.db) as db:self.assertEqual(db.execute('SELECT COUNT(*) FROM ema_market_regimes').fetchone()[0],2)

    def test_unknown_sector_is_explicit_not_invented(self):
        self.assertIsNone(market.sector('UNKNOWN')['etf'])

    def test_multiple_sources_and_timeframes_have_independent_identities(self):
        a=service.event_identity(7,'SPY',self.row)
        self.assertNotEqual(a,service.event_identity(8,'SPY',dict(self.row,timeframe='4h')))
        self.assertNotEqual(a,service.event_identity(7,'SPY',dict(self.row,timeframe='1h')))

    def test_cisd_checks_new_lower_closes_without_refetching_unchanged_setup(self):
        cisd=importlib.import_module(PKG+'.services.stretch_cisd')
        cfg=service.config(dict(mode='stretch_cisd',symbols=['SPY'],telegram=True))
        src=dict(self.src,query_text=json.dumps(cfg))
        end=self.f.index[-1];idx=pd.date_range(end-pd.Timedelta(hours=49),periods=54,freq='h')
        close=np.r_[np.full(50,10.),11,12,9.8,9.5];op=np.r_[10,close[:-1]]
        lower=pd.DataFrame(dict(Open=op,Close=close,High=np.maximum(op,close)+.2,Low=np.minimum(op,close)-.2),index=idx)
        seed=dict(sign=-1,bar=end.isoformat(),diff=25,extension=2,ema13=95,ema50=90,ema_gap_pct=5.5,min_ema_gap_pct=0,close=100)
        highcal=pd.DataFrame(dict(market_open=self.f.index-pd.Timedelta(hours=6.5),market_close=self.f.index),index=pd.DatetimeIndex(self.f.index.date))
        lowcal=pd.DataFrame(dict(market_open=[idx[0]-pd.Timedelta(hours=1)],market_close=[idx[-1]]),index=pd.DatetimeIndex([idx[0].date()]))
        def schedule(item,now,days=10,tf=None):return highcal if tf=='1d' else lowcal
        load=Mock(side_effect=lambda item,tf,now:self.f if tf=='1d' else lower.loc[lower.index<=now])
        clock=idx[-2]+pd.Timedelta(seconds=30)
        with patch.object(cisd,'setup',return_value=seed),patch.object(service.data,'schedule',side_effect=schedule):
            first=service.run(src,scheduled=True,loader=load,clock=lambda:clock)
            self.assertFalse(first['errors'],first);self.assertTrue(first['rows'][0]['match']);self.assertTrue(first['rows'][0]['baseline'])
            self.assertEqual(first['rows'][0]['timeframe'],'1h');self.assertEqual(first['rows'][0]['setup_timeframe'],'1d')
            before=len([c for c in load.call_args_list if c.args[1]=='1d'])
            second=service.run(src,scheduled=True,loader=load,clock=lambda:idx[-1]+pd.Timedelta(seconds=30))
            self.assertFalse(second['errors'],second);self.assertFalse(second['rows'][0]['match'])
            self.assertEqual(len([c for c in load.call_args_list if c.args[1]=='1d']),before)
            self.assertEqual(self.counts(),(0,0))

    def test_queued_alert_is_revoked_when_symbol_removed_from_universe(self):
        self.queue()
        with sqlite3.connect(self.db) as db:payload=json.loads(db.execute('SELECT payload_json FROM alert_outbox').fetchone()[0])
        self.src['query_text']=json.dumps(dict(self.cfg,symbols=['QQQ']))
        with patch.object(service,'market_now',return_value=self.now):self.assertFalse(service.delivery_allowed(payload))


    def test_morning_brief_uses_prior_close_and_reuses_stored_snapshot(self):
        cal=pd.DataFrame(dict(market_open=self.f.index-pd.Timedelta(hours=6.5),market_close=self.f.index),index=pd.DatetimeIndex(self.f.index.tz_convert(ET).date))
        load=Mock(return_value=self.f)
        with patch.object(market.data,'schedule',return_value=cal),patch.object(market,'watch_universe',return_value=['SPY']):
            brief=market.build_brief('2026-12-24',refresh=True,loader=load,clock=lambda:self.now+pd.Timedelta(days=1))
            self.assertEqual(brief['market']['bar_close'],self.f.index[-1].isoformat())
            self.assertEqual(len(brief['sectors']),11)
            prior_calls=load.call_count
            again=market.build_brief('2026-12-24',refresh=False,loader=load)
            self.assertEqual(brief,again);self.assertEqual(load.call_count,prior_calls)
            self.assertIn('Prior-close', '\n'.join(market.brief_lines(brief)))


@unittest.skipUnless(importlib.util.find_spec('flask'),'Flask integration runs in CI')
class RouteTests(unittest.TestCase):
    def test_routes_render_and_preview_is_always_dry_run(self):
        from flask import Flask,Blueprint
        mod=importlib.import_module(PKG+'.scanners.ema_context')
        app=Flask(__name__,template_folder=str(ROOT/'templates'))
        parent=Blueprint('mrt_scanner',__name__,url_prefix='/mrt-scanner')
        parent.register_blueprint(mod.bp);app.register_blueprint(parent)
        client=app.test_client()
        self.assertEqual(client.get('/mrt-scanner/ema-context').status_code,200)
        with patch.object(service,'run',return_value=dict(ok=True)) as run:
            response=client.post('/mrt-scanner/ema-context/api/preview',json=dict(config=dict(timeframe='4h')))
            self.assertEqual(response.status_code,200)
            self.assertTrue(run.call_args.kwargs['dry_run']);self.assertFalse(run.call_args.kwargs['scheduled'])
            self.assertEqual(run.call_args.args[0]['id'],0)
        self.assertEqual(client.post('/mrt-scanner/ema-context/api/settings',json=None).status_code,400)


if __name__=='__main__':unittest.main()
