"""Ten hand-shaped patterns, deterministic risk lifecycle and durable alerts."""
from contextlib import closing
from copy import deepcopy
from datetime import timedelta
import importlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import numpy as np
import pandas as pd

ROOT=Path(__file__).resolve().parents[1];sys.path.insert(0,str(ROOT/'tests'))
from pa10_fixtures import fixtures,frame
PKG='_pa10_test'
for name,path in [('',ROOT/'oiapp'),('.services',ROOT/'oiapp/services'),('.scanners',ROOT/'oiapp/scanners')]:
    m=types.ModuleType(PKG+name);m.__path__=[str(path)];sys.modules[m.__name__]=m
config=types.ModuleType(PKG+'.config');config.DB_PATH='unused';sys.modules[config.__name__]=config
engine=importlib.import_module(PKG+'.services.price_action10.engine')
service=importlib.import_module(PKG+'.services.price_action10.service')
outbox=importlib.import_module(PKG+'.services.alert_outbox')
clock=importlib.import_module(PKG+'.services.market_clock')
DATA=fixtures();NOW=DATA[3].index[-1]+pd.Timedelta(seconds=10)


def pending():
    c=engine.config(dict(setups=[3],gex_mode='off'));f=DATA[3];patterns,context=engine.detect(f,c)
    p=engine.plan(patterns[0],f,c,context);p.update(status='Pending',entry=100.,stop=98.,target1=102.,target2=106.,risk_per_unit=2.,rr=3.,blended_rr=2.,risk_pct=.5)
    return p,c


class PatternTests(unittest.TestCase):
    def test_extra_strong_candle_breaks_latest_swing_bull_and_bear(self):
        f=DATA[10].copy();f['Volume']=100.;f.iloc[-1,f.columns.get_loc('Volume')]=300.
        f.iloc[-1,f.columns.get_loc('Close')]=116.;f.iloc[-1,f.columns.get_loc('High')]=116.5
        c=engine.config(dict(setups=[11]));found,ctx=engine.detect(f,c)
        self.assertEqual(found[0]['setup'],11);self.assertEqual(found[0]['broken_level'],115.5);self.assertTrue(ctx['strong_candle']['strong'])
        mirrored=f.copy();mirrored.Open=250-f.Open;mirrored.Close=250-f.Close;mirrored.High=250-f.Low;mirrored.Low=250-f.High
        found,_=engine.detect(mirrored,c);self.assertEqual(found[0]['side'],'bear');self.assertEqual(found[0]['broken_level'],134.5)
        no_volume=f.drop(columns='Volume');self.assertEqual(engine.detect(no_volume,c)[0],[])
        flat_volume=f.copy();flat_volume.Volume=100.;self.assertEqual(engine.detect(flat_volume,c)[0],[])
        not_past=f.copy();not_past.iloc[-2]=[109,109.5,108.5,109,100];not_past.iloc[-1]=[110.7,113.5,108.8,113,300]
        self.assertTrue(importlib.import_module(PKG+'.services.strong_signal').current(not_past)['strong'])
        self.assertEqual(engine.detect(not_past,c)[0],[])  # older level is not substituted
    def test_swing_window_is_calendar_days_and_does_not_mean_bars(self):
        f=DATA[10].copy();f['Volume']=100.;f.iloc[-1,f.columns.get_loc('Volume')]=300.
        f.iloc[-1,f.columns.get_loc('Close')]=116.;f.iloc[-1,f.columns.get_loc('High')]=116.5
        f.index=pd.date_range(end=NOW,periods=len(f),freq='D')
        c=engine.config(dict(setups=[11],timeframe='1d',level_lookback_days=5));self.assertEqual(engine.detect(f,c)[0],[])
        c['level_lookback_days']=20;self.assertEqual(engine.detect(f,c)[0][0]['setup'],11)
        with self.assertRaises(ValueError):engine.config(dict(level_lookback_days=31))
    def test_builder_and_scanner_share_identical_strong_candle_series(self):
        import ast
        f=DATA[10].copy();f['Volume']=np.linspace(100,200,len(f))
        tree=ast.parse((ROOT/'oiapp/scanners/scanner_builder.py').read_text())
        node=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_strong_signal_frames')
        scope=dict(__package__=PKG+'.scanners',_normalize_tf=lambda x:x)
        exec(compile(ast.fix_missing_locations(ast.Module(body=[ast.ImportFrom(module='__future__',names=[ast.alias(name='annotations')],level=0),node],type_ignores=[])),'builder.py','exec'),scope)
        ctx=dict(timeframes={'1d':dict(series={col.lower():f[col] for col in f})})
        result=scope['_strong_signal_frames'](ctx)
        shared=importlib.import_module(PKG+'.services.strong_signal').frames(f.Close,f.High,f.Low,f.Volume)
        for name,series in shared.items():pd.testing.assert_series_equal(result[name],series)
        pd.testing.assert_series_equal(shared['abs_change_ema'],f.Close.pct_change().abs().mul(100).ewm(span=60,adjust=False).mean(),check_names=False)

    def test_all_ten_real_ohlc_patterns_and_weak_signal_rejection(self):
        for k,f in DATA.items():
            c=engine.config(dict(setups=[k]));external=dict(prior_high=103.,prior_low=95.)
            found,_=engine.detect(f,c,external);self.assertEqual([p['setup'] for p in found],[k],k)
            weak=f.copy();weak.iloc[-1,0]=weak.iloc[-1,3]
            self.assertEqual(engine.detect(weak,c,external)[0],[],k)
    def test_low_two_is_exact_bearish_mirror(self):
        f=DATA[4];mirror=f.copy();mirror.Open=250-f.Open;mirror.Close=250-f.Close;mirror.High=250-f.Low;mirror.Low=250-f.High
        p,_=engine.detect(mirror,engine.config(dict(setups=[4])))
        self.assertEqual(p[0]['side'],'bear');self.assertEqual(p[0]['variant'],'Low 2')
    def test_opening_requires_intraday_regular_window_and_prior_day(self):
        f=DATA[9]
        for cfg,ext in [(dict(timeframe='1h'),dict(prior_high=103)),(dict(session='extended'),dict(prior_high=103)),({},{} )]:
            self.assertEqual(engine.detect(f,engine.config(dict(setups=[9],**cfg)),ext)[0],[])
        late=f.copy();late.index+=pd.Timedelta(hours=2)
        self.assertEqual(engine.detect(late,engine.config(dict(setups=[9])),dict(prior_high=103))[0],[])
    def test_confirmed_pivots_need_two_right_bars_and_strict_extreme(self):
        f=frame([100,101,105,102,101,100]);self.assertEqual(engine.pivots(f,'high'),[(2,105.5)])
        self.assertEqual(engine.pivots(f.iloc[:4],'high'),[])
        f.iloc[3,1]=105.5;self.assertEqual(engine.pivots(f,'high'),[])
    def test_regime_and_climax_are_quantified_not_probability(self):
        trend=frame(np.arange(80)*.5+100);self.assertEqual(engine.stats(trend)['regime'],'uptrend')
        mirror=frame(200-np.arange(80)*.5);self.assertEqual(engine.stats(mirror)['regime'],'downtrend')
        context=engine.stats(DATA[8].iloc[:-1]);self.assertLessEqual(context['efficiency'],.35);self.assertGreaterEqual(context['overlap'],.45)
    def test_invalid_config_history_and_missing_volume_fail_closed(self):
        for cfg in [dict(risk_pct=2),dict(min_rr=1),dict(setups=[]),dict(setups=[True]),dict(timeframe='8h'),dict(htf='2m'),dict(account=float('nan')),dict(telegram=1),dict(extra=True)]:
            with self.subTest(cfg=cfg),self.assertRaises(ValueError):engine.config(cfg)
        f=DATA[3].copy();f.iloc[-1,1]=float('nan')
        with self.assertRaises(ValueError):engine.detect(f,engine.config())
        c=engine.config(dict(setups=[3],volume_ratio=1.2));p,context=engine.detect(DATA[3],c)
        plan=engine.plan(p[0],DATA[3],c,context,volume=None);self.assertEqual(plan['status'],'Blocked')
        self.assertIn('volume',' '.join(plan['blocked']))
    def test_all_timeframe_parameters_and_prefix_causality(self):
        for tf in engine.TFS:
            c=engine.config(dict(timeframe=tf,setups=[3]));p,_=engine.detect(DATA[3],c);self.assertTrue(p)
        f=DATA[3];future=pd.concat([f,frame([70,150,60],end=f.index[-1]+pd.Timedelta(minutes=15))]);past=future.loc[future.index<=f.index[-1]]
        self.assertEqual(engine.detect(past,engine.config())[0],engine.detect(f,engine.config())[0])


class RiskAndGammaTests(unittest.TestCase):
    def test_gamma_refresh_uses_next_unexpired_chain_after_expiry_close(self):
        now=pd.Timestamp('2026-12-30 16:01',tz='America/New_York')
        raw=dict(signature=dict(expiry='2026-12-31',gex_quality='OK'),fetched_at=now.isoformat(),fetched_epoch=now.timestamp(),spot=100,rows=[dict(type='call',strike=101,oi=100),dict(type='put',strike=99,oi=100)])
        called=[]
        fake=types.ModuleType(PKG+'.scanners.spy_strategies');fake._GEX_INPUT_CACHE={}
        fake._future_exps=lambda symbol:['2026-12-30','2026-12-31'];fake.equity_days_remaining=lambda expiry,*a:0 if expiry=='2026-12-30' else 1
        fake._canonical_gex_input=lambda symbol,expiry,spot:(called.append(expiry) or raw)
        fake._compute_gex=lambda *a:dict(model_quality='OK',total_gex=20,gross_gex=100,gamma_flip=100)
        with patch.dict(sys.modules,{fake.__name__:fake}):
            value=service.data.gamma('SPY',100,engine.config(dict(refresh_gex=True)),now)
        self.assertEqual(called,['2026-12-31']);self.assertTrue(value['qualified'])

    def test_real_signal_arms_then_next_bar_fires_with_frozen_levels(self):
        c=engine.config(dict(setups=[1],gex_mode='off'));f=DATA[1];row=engine.analyze(f,c)
        self.assertEqual(row['plan']['status'],'Pending');self.assertEqual([e['stage'] for e in row['events']],['Setup'])
        p=row['plan'];at=f.index[-1]+pd.Timedelta(minutes=5)
        nextbar=pd.DataFrame([[p['entry']-.1,p['entry']+.4,p['entry']-.5,p['entry']+.2]],columns=f.columns,index=pd.DatetimeIndex([at]))
        following=engine.analyze(pd.concat([f,nextbar]),c,row)
        self.assertEqual(following['plan']['status'],'Active');self.assertEqual(following['plan']['entry'],p['entry']);self.assertEqual(following['plan']['stop'],p['stop'])
        self.assertEqual([e['stage'] for e in following['events']],['Entry'])
        with self.assertRaisesRegex(ValueError,'previous candle missing'):
            engine.analyze(pd.concat([f,nextbar]).iloc[1:],c,dict(row,bar_close=(f.index[0]-pd.Timedelta(minutes=5)).isoformat()))

    def test_gamma_unknown_is_not_neutral_and_fresh_quality_required(self):
        c=engine.config();self.assertEqual(engine.gamma_read(None,NOW,c)['regime'],'unknown')
        raw=dict(net=20,gross=100,quality='OK',asof=NOW.isoformat(),expiry='2027-01-04')
        self.assertEqual(engine.gamma_read(raw,NOW,c)['regime'],'positive')
        self.assertEqual(engine.gamma_read(dict(raw,net=-20),NOW,c)['regime'],'negative')
        self.assertEqual(engine.gamma_read(dict(raw,net=2),NOW,c)['regime'],'neutral')
        for bad in [dict(raw,quality='PARTIAL'),dict(raw,asof=(NOW-pd.Timedelta(minutes=3)).isoformat()),dict(raw,expiry='2020-01-01'),dict(raw,gross=0),dict(raw,net=200)]:
            self.assertFalse(engine.gamma_read(bad,NOW,c)['qualified'])
    def test_strict_gamma_alignment_and_target_room(self):
        p,c=pending();raw=dict(net=-30,gross=100,quality='OK',asof=NOW.isoformat(),expiry='2027-01-04')
        g=engine.gamma_read(raw,NOW,c);self.assertEqual(engine.gamma_fit(p,g,p['entry'],1),'supportive')
        c['gex_mode']='strict';pat,context=engine.detect(DATA[3],c)
        blocked=engine.plan(pat[0],DATA[3],c,context,engine.gamma_read(None,NOW,c));self.assertEqual(blocked['status'],'Blocked')
        insufficient=dict(pat[0],structural_target=DATA[3].High.iloc[-1]+.1)
        self.assertEqual(engine.plan(insufficient,DATA[3],c,context,g)['status'],'Blocked')
    def test_trigger_only_on_next_bar_never_signal_close(self):
        p,c=pending();bar=pd.Series(dict(Open=99,High=100.5,Low=98.5,Close=100))
        result,events=engine.advance(p,bar,NOW.isoformat(),c)
        self.assertEqual(result['status'],'Active');self.assertEqual(result['fill'],100)
        self.assertEqual([e['stage'] for e in events],['Entry'])
        no,ev=engine.advance(p,pd.Series(dict(Open=99,High=99.9,Low=98.5,Close=99.8)),NOW.isoformat(),c)
        self.assertEqual(no['status'],'Cancelled');self.assertEqual(ev[0]['stage'],'Cancelled')
    def test_gap_filter_and_conservative_stop_on_entry_candle(self):
        p,c=pending();gap=pd.Series(dict(Open=104,High=105,Low=103,Close=104))
        result,events=engine.advance(p,gap,NOW.isoformat(),c);self.assertEqual(result['status'],'Cancelled')
        bar=pd.Series(dict(Open=99,High=106.5,Low=97.5,Close=105))
        result,events=engine.advance(p,bar,NOW.isoformat(),c)
        self.assertEqual([e['stage'] for e in events],['Entry','Exit']);self.assertEqual(result['realized_r'],-1);self.assertTrue(events[-1]['ambiguous'])
    def test_scale_then_structural_stop_and_gap_loss(self):
        p,c=pending();p.update(status='Active',fill=100,entry_time=NOW.isoformat())
        one,events=engine.advance(p,pd.Series(dict(Open=100,High=102.5,Low=99,Close=102)),NOW.isoformat(),c)
        self.assertEqual(one['remaining'],.5);self.assertEqual(one['stop'],98);self.assertEqual(one['realized_r'],.5)
        two,events=engine.advance(one,pd.Series(dict(Open=97,High=99,Low=96,Close=98)),(NOW+pd.Timedelta(minutes=5)).isoformat(),c)
        self.assertEqual(two['realized_r'],-.25);self.assertEqual(events[0]['exit_price'],97)
    def test_second_target_time_exit_and_bearish_mirror(self):
        p,c=pending();p.update(status='Active',fill=100)
        result,e=engine.advance(p,pd.Series(dict(Open=100,High=106,Low=99,Close=105)),NOW.isoformat(),c)
        self.assertEqual(result['realized_r'],2);self.assertEqual([x['stage'] for x in e],['Scale out','Exit'])
        p['held']=c['max_hold']-1
        result,e=engine.advance(p,pd.Series(dict(Open=100,High=101,Low=99,Close=100.5)),NOW.isoformat(),c)
        self.assertEqual(result['status'],'Exited');self.assertEqual(e[0]['exit_reason'],'Maximum holding bars')
        p,c=pending();p.update(sign=-1,side='bear',entry=100,stop=102,target1=98,target2=94)
        result,e=engine.advance(p,pd.Series(dict(Open=101,High=101.5,Low=99.5,Close=100)),NOW.isoformat(),c)
        self.assertEqual(result['status'],'Active');self.assertEqual(result['fill'],100)
    def test_reference_size_never_exceeds_cash_or_risk(self):
        p,c=pending();c['account']=10000
        result,e=engine.advance(p,pd.Series(dict(Open=99,High=100.5,Low=98.5,Close=100)),NOW.isoformat(),c)
        self.assertEqual(result['units'],25);self.assertLessEqual(result['units']*result['risk_per_unit'],50)


class PersistenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();config.DB_PATH=Path(self.tmp.name)/'pa.db';outbox.DB_PATH=config.DB_PATH;outbox._table_ready=False
        service.install();self.p,self.cfg=pending();self.cfg.update(telegram=True)
        self.src=dict(id=7,kind='pa10',enabled=True,watchlist_id='',refresh_before_run=1,query_text=json.dumps(self.cfg))
        self.sn=types.SimpleNamespace(get_config=lambda:dict(enabled=True,ai_gate_enabled=False),get_source=lambda sid:deepcopy(self.src),_apply_ai_gate=lambda *a:dict(allow=True))
        self.patch=patch.object(service,'notifier',return_value=self.sn);self.patch.start()
        self.now=NOW;self.policy=service.policy(self.src,self.cfg)
    def tearDown(self):self.patch.stop();self.tmp.cleanup()
    def read(self,table):
        with closing(service.connection()) as c:return [dict(r) for r in c.execute('SELECT * FROM '+table)]
    def row(self,symbol='SPY',stage='Setup'):
        e=dict(self.p,stage=stage,event_time=self.now.isoformat());p=deepcopy(self.p)
        return dict(symbol=symbol,policy=self.policy,bar_close=self.now.isoformat(),plan=p,events=[e],matches=[deepcopy(p)],data_error=None)
    def test_persistent_dedup_atomic_outbox_and_no_global_daily_symbol_dedupe(self):
        r=self.row();self.assertEqual(service.persist(self.src,self.cfg,'SPY',r,{},self.now),1)
        self.assertEqual(service.persist(self.src,self.cfg,'SPY',r,{},self.now),0)
        self.assertEqual(len(self.read('pa10_events')),1);self.assertEqual(len(self.read('alert_outbox')),1)
        r2=self.row('QQQ');self.assertEqual(service.persist(self.src,self.cfg,'QQQ',r2,{},self.now),1)
    def test_portfolio_cap_reserves_pending_risk(self):
        cfg=dict(self.cfg,portfolio_risk_pct=.5);src=dict(self.src,query_text=json.dumps(cfg));self.src=src;self.policy=service.policy(src,cfg)
        self.assertEqual(service.persist(src,cfg,'SPY',self.row(),{},self.now),1)
        row=self.row('QQQ');self.assertEqual(service.persist(src,cfg,'QQQ',row,{},self.now),0)
        self.assertIsNone(row['plan']);self.assertIn('risk',row['risk_note'])
    def test_daily_loss_cap_and_active_plan_edit_guard(self):
        row=self.row();service.persist(self.src,self.cfg,'SPY',row,{},self.now)
        with self.assertRaisesRegex(ValueError,'active paper plans'):
            service.validate_update(self.src,dict(query_text=json.dumps(dict(self.cfg,timeframe='1h'))))
        service.validate_update(self.src,dict(enabled=False))
        with closing(service.connection()) as c:
            c.execute('INSERT INTO pa10_events VALUES(?,?,?,?,?,?,?,?,?)',('loss',7,'LOSS','Exit',str(self.now.date()),self.now.isoformat(),json.dumps(dict(realized_r=-3)),None,self.now.isoformat()));c.commit()
        new=self.row('IWM');self.assertEqual(service.persist(self.src,self.cfg,'IWM',new,{},self.now),0);self.assertIsNone(new['plan'])
    def test_missing_volume_remains_unknown_when_aggregating_provider_bars(self):
        candles=service.data.candles
        start=pd.Timestamp('2026-12-30 09:30',tz='America/New_York');end=start+pd.Timedelta(hours=1)
        cal=pd.DataFrame(dict(market_open=[start],market_close=[start+pd.Timedelta(hours=6,minutes=30)]),index=pd.DatetimeIndex(['2026-12-30']))
        raw=pd.DataFrame(dict(Volume=[10.,20.]),index=pd.DatetimeIndex([start,start+pd.Timedelta(minutes=30)]));bars=pd.DataFrame(index=pd.DatetimeIndex([end]))
        self.assertEqual(candles.aligned_volume(raw,bars,cal,'1h',30).iloc[0],30)
        raw.iloc[-1,0]=None;self.assertTrue(pd.isna(candles.aligned_volume(raw,bars,cal,'1h',30).iloc[0]))
    def test_failed_transaction_never_consumes_event(self):
        row=self.row()
        with patch.object(outbox,'enqueue_in_transaction',side_effect=sqlite3.OperationalError('locked')):
            with self.assertRaises(sqlite3.OperationalError):service.persist(self.src,self.cfg,'SPY',row,{},self.now)
        self.assertEqual(self.read('pa10_events'),[]);self.assertEqual(self.read('pa10_rows'),[])
        self.assertEqual(service.persist(self.src,self.cfg,'SPY',self.row(),{},self.now),1)
    def test_delivery_rechecks_settings_freshness_and_current_plan(self):
        row=self.row();service.persist(self.src,self.cfg,'SPY',row,{},self.now);payload=json.loads(self.read('alert_outbox')[0]['payload_json'])
        with patch.object(service,'market_now',return_value=self.now.to_pydatetime()):self.assertTrue(service.delivery_allowed(payload))
        self.src['enabled']=False
        with patch.object(service,'market_now',return_value=self.now.to_pydatetime()):self.assertFalse(service.delivery_allowed(payload))
        self.src['enabled']=True
        with patch.object(service,'market_now',return_value=(self.now+pd.Timedelta(hours=1)).to_pydatetime()):self.assertFalse(service.delivery_allowed(payload))
    def test_real_outbox_dispatch_is_claimed_once(self):
        service.persist(self.src,self.cfg,'SPY',self.row(),{},self.now)
        with patch.object(service,'market_now',return_value=self.now.to_pydatetime()),patch.object(outbox,'_dispatch',return_value=(True,None)) as send:
            self.assertEqual(outbox.process_due_alerts()['sent'],1)
            self.assertEqual(outbox.process_due_alerts()['sent'],0);self.assertEqual(send.call_count,1)
    def test_exit_notification_is_not_vetoed_by_new_entry_ai_gate(self):
        self.sn.get_config=lambda:dict(enabled=True,ai_gate_enabled=True)
        self.sn._apply_ai_gate=lambda *a:dict(allow=False)
        row=self.row();self.assertEqual(service.persist(self.src,self.cfg,'SPY',row,{},self.now),0)
        following=self.row(stage='Exit');following['bar_close']=(self.now+pd.Timedelta(minutes=5)).isoformat();following['plan']['status']='Exited'
        following['events'][0].update(status='Exited',fill=100,exit_price=98,realized_r=-1)
        self.assertEqual(service.persist(self.src,self.cfg,'SPY',following,row,self.now),1)
    def test_flask_page_and_state_do_not_fetch_and_preview_cannot_publish(self):
        try:
            from flask import Flask
        except ImportError:self.skipTest('Flask routes verified in CI')
        telegram=types.ModuleType(PKG+'.services.telegram_alerts');telegram.telegram_configured=lambda:True
        with patch.dict(sys.modules,{telegram.__name__:telegram}):
            module=importlib.import_module(PKG+'.scanners.price_action10')
            app=Flask('pa10-fixture',template_folder=str(ROOT/'templates'));app.register_blueprint(module.bp)
            self.sn.list_sources=lambda:[]
            with closing(service.connection()) as c:c.execute('CREATE TABLE watchlists(id INTEGER,name TEXT)');c.commit()
            with app.test_client() as client,patch.object(service.data,'load') as load:
                self.assertEqual(client.get('/price-action-10/').status_code,200)
                self.assertEqual(client.get('/price-action-10/api/state?source_id=new').status_code,200);load.assert_not_called()
                self.assertEqual(len(client.get('/price-action-10/api/playbook').json['setups']),11)
                with patch.object(service,'run',return_value=dict(ok=True,preview=True)) as run:
                    self.assertEqual(client.post('/price-action-10/api/preview',json=dict(config=self.cfg)).status_code,200)
                    self.assertTrue(run.call_args.kwargs['dry_run'])
                self.assertEqual(client.post('/price-action-10/api/preview',json=dict(config=dict(risk_pct=10))).status_code,400)
    def test_preview_never_arms_writes_or_sends_and_baseline_is_passive(self):
        f=DATA[3];c=engine.config(dict(setups=[3]));row=engine.analyze(f,c,can_arm=False)
        self.assertTrue(row['matches']);self.assertIsNone(row['plan']);self.assertEqual(row['events'],[])
        with patch.object(service.data,'expected',return_value=f.index[-1]),patch.object(service.data,'external',return_value={}),patch.object(service.data,'gamma',return_value=engine.gamma_read(None,self.now,c)):
            result=service.run(self.src,dry_run=True,loader=lambda *a,**k:f,clock=lambda:self.now)
        self.assertTrue(result['preview']);self.assertEqual(self.read('pa10_events'),[]);self.assertEqual(self.read('pa10_rows'),[])
    def test_optional_gamma_failure_does_not_discard_price_matches(self):
        f=DATA[3]
        with patch.object(service.data,'expected',return_value=f.index[-1]),patch.object(service.data,'external',return_value={}):
            result=service.run(self.src,dry_run=True,loader=lambda *a,**k:f,clock=lambda:self.now,gamma_loader=lambda *a:(_ for _ in ()).throw(ValueError('options offline')))
        self.assertEqual(result['errors'],[]);self.assertTrue(result['rows'][0]['matches']);self.assertEqual(result['rows'][0]['gamma']['regime'],'unknown')
    def test_classic_monitor_policy_survives_addition_of_extra_swing_setting(self):
        import hashlib
        original={k:v for k,v in self.cfg.items() if k not in ('telegram','setup_alerts','refresh_gex','level_lookback_days')}
        legacy=hashlib.sha256(json.dumps([engine.VERSION,'',original],sort_keys=True).encode()).hexdigest()
        self.assertEqual(service.policy(self.src,self.cfg),legacy)
    def test_shared_notifier_session_normalizes_native_config(self):
        value=service.normalize_payload(dict(query_text=json.dumps(self.cfg),candle_session='extended',refresh_before_run=False))
        self.assertEqual(json.loads(value['query_text'])['session'],'extended');self.assertEqual(value['candle_session'],'extended')
        self.assertFalse(value['refresh_before_run'])
    def test_scanner_save_preserves_shared_schedule_and_refresh_controls(self):
        self.src.update(interval_sec=3600,schedule_kind='time',schedule_times=['10:30'],refresh_before_run=0,run_session='extended')
        saved=[];self.sn.update_source=lambda sid,payload:(saved.append(payload) or dict(self.src,**payload))
        with patch.object(service,'view',return_value={}):service.save(dict(source_id=7,config=self.cfg,enabled=True,label='Keep source policy'))
        p=saved[0];self.assertEqual((p['interval_sec'],p['schedule_kind'],p['schedule_times']),(3600,'time',['10:30']))
        self.assertEqual(p['refresh_before_run'],0);self.assertEqual(p['run_session'],'extended')
    def test_refresh_off_uses_cache_only_and_does_not_force_gamma_fetch(self):
        self.src.update(refresh_before_run=False);self.cfg['refresh_gex']=True;self.src['query_text']=json.dumps(self.cfg);f=DATA[3]
        seen=[];gex=[]
        def loader(*args,**kwargs):seen.append(kwargs['cache_only']);return f
        def gamma(symbol,spot,c,now):gex.append(c['refresh_gex']);return engine.gamma_read(None,now,c)
        with patch.object(service.data,'expected',return_value=f.index[-1]),patch.object(service.data,'external',return_value={}):
            result=service.run(self.src,dry_run=True,loader=loader,clock=lambda:self.now,gamma_loader=gamma)
        self.assertEqual(result['errors'],[]);self.assertTrue(all(seen));self.assertEqual(gex,[False,False,False])
    def test_regular_window_allows_only_brief_final_close_grace(self):
        policy=importlib.import_module(PKG+'.services.alert_source_policy')
        opened=pd.Timestamp('2026-11-27 09:30',tz='America/New_York');closed=opened.replace(hour=13,minute=0)
        with patch.object(policy,'windows',return_value=[(opened,closed)]):
            self.assertTrue(policy.session_open(dict(kind='pa10',run_session='regular'),closed+pd.Timedelta(minutes=3)))
            self.assertFalse(policy.session_open(dict(kind='pa10',run_session='regular'),closed+pd.Timedelta(minutes=6)))
            self.assertFalse(policy.session_open(dict(kind='scanner_query',run_session='regular'),closed+pd.Timedelta(minutes=3)))
    def test_scheduled_first_read_baseline_then_cached_no_provider(self):
        f=DATA[3]
        with patch.object(service.data,'expected',return_value=f.index[-1]),patch.object(service.data,'external',return_value={}),patch.object(service.data,'gamma',return_value=engine.gamma_read(None,self.now,self.cfg)),patch.object(service.data,'load',return_value=f) as load:
            result=service.run(self.src,scheduled=True,clock=lambda:self.now);self.assertEqual(result['queued'],0)
            self.assertTrue(result['rows'][0]['baseline'])
            result=service.run(self.src,scheduled=True,clock=lambda:self.now);self.assertEqual(result['cached'],3);self.assertEqual(load.call_count,3)
    def test_stale_data_is_error_not_signal_and_manual_run_cannot_publish(self):
        f=DATA[3]
        with patch.object(service.data,'expected',return_value=f.index[-1]+pd.Timedelta(minutes=5)):
            result=service.run(self.src,dry_run=True,loader=lambda *a,**k:f,clock=lambda:self.now)
        self.assertEqual(len(result['errors']),3);self.assertEqual(self.read('alert_outbox'),[])
        self.assertTrue(service.run(self.src,scheduled=False)['paused'])

if __name__=='__main__':unittest.main()

