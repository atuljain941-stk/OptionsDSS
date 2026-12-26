"""Causal stretch/CISD and provider aggregate checks. No broker or Telegram I/O."""
import importlib,importlib.util,json,sqlite3,sys,tempfile,types,unittest
from pathlib import Path
from unittest.mock import Mock,patch
import numpy as np
import pandas as pd
ROOT=Path(__file__).resolve().parents[1];PKG='_stretch_cvd_tests'
pkg=types.ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg
cfg=types.ModuleType(PKG+'.config');cfg.DB_PATH=':memory:';sys.modules[cfg.__name__]=cfg
base=importlib.import_module(PKG+'.services.ema_context_engine');cisd=importlib.import_module(PKG+'.services.stretch_cisd');cvd=importlib.import_module(PKG+'.services.cvd')
def candles():
 idx=pd.date_range('2026-12-21',periods=53,freq='h',tz='UTC');close=np.r_[np.full(50,10.),11,12,9.8];op=np.r_[10,close[:-1]]
 f=pd.DataFrame(dict(Open=op,High=np.maximum(op,close)+.2,Low=np.minimum(op,close)-.2,Close=close),index=idx)
 f.iloc[45,f.columns.get_loc('Low')]=8
 f.attrs['expected_closes']=[t.isoformat() for t in idx];return f
def mirror(f):
 x=f.copy();x.Open=40-f.Open;x.Close=40-f.Close;x.High=40-f.Low;x.Low=40-f.High;return x
class StretchTests(unittest.TestCase):
 def setUp(self):self.c=base.settings(dict(mode='stretch_cisd'));self.f=candles();self.seed=dict(sign=-1,bar=self.f.index[48].isoformat())
 def test_config_lower_timeframe_and_legacy_mode_defaults(self):
  self.assertEqual(base.settings().mode,'ema_context');self.assertEqual(self.c.confirmation_tf,'1h')
  self.assertEqual(base.settings(dict(mode='stretch_cisd',timeframe='1w',confirmation_tf='4h')).confirmation_tf,'4h')
  for b in (dict(confirmation_tf='15m'),dict(mode='stretch_cisd',timeframe='4h'),dict(stretch_atr=-1),dict(require_mss='yes')):
   with self.assertRaises(ValueError):base.settings(b)
 def test_bearish_cisd_confirms_before_ema_crossover(self):
  r=cisd.confirm(self.f,self.seed,self.c,self.f.index[-1]);self.assertTrue(r['match'],r)
  self.assertEqual(r['sequence']['cisd_level'],10);self.assertFalse(r['mss_confirmed'])
 def test_bullish_is_exact_price_mirror(self):
  r=cisd.confirm(mirror(self.f),dict(self.seed,sign=1),self.c,self.f.index[-1]);self.assertTrue(r['match']);self.assertEqual(r['sequence']['cisd_level'],30)
 def test_no_signal_from_wick_or_equal_close(self):
  f=self.f.copy();f.iloc[-1,f.columns.get_loc('Close')]=10
  self.assertFalse(cisd.confirm(f,self.seed,self.c,f.index[-1])['match'])
 def test_setup_must_be_known_before_confirmation_candle(self):
  self.assertFalse(cisd.confirm(self.f,dict(self.seed,bar=self.f.index[-1].isoformat()),self.c,self.f.index[-1])['match'])
 def test_future_and_forming_candles_do_not_change_signal(self):
  a=cisd.confirm(self.f,self.seed,self.c,self.f.index[-1]);future=self.f.copy();future.loc[self.f.index[-1]+pd.Timedelta(hours=1)]=[9.8,30,5,25]
  self.assertEqual(a,cisd.confirm(future,self.seed,self.c,self.f.index[-1]))
 def test_missing_confirmation_bar_withholds_alert(self):
  with self.assertRaisesRegex(ValueError,'Missing confirmation'):cisd.confirm(self.f.drop(self.f.index[-4]),self.seed,self.c,self.f.index[-1])
 def test_mss_option_requires_later_break_and_not_same_candle(self):
  strict=base.settings(dict(mode='stretch_cisd',require_mss=True));self.assertFalse(cisd.confirm(self.f,self.seed,strict,self.f.index[-1])['match'])
  f=self.f.copy();f.loc[f.index[-1]+pd.Timedelta(hours=1)]=[9.8,10,9.2,9.4];f.loc[f.index[-1]+pd.Timedelta(hours=1)]=[9.4,9.5,7.7,7.8]
  f.attrs['expected_closes']=[t.isoformat() for t in f.index]
  r=cisd.confirm(f,self.seed,strict,f.index[-1]);self.assertTrue(r['match'],r);self.assertEqual(r['event'],'CISD then MSS')
 def test_setup_requires_real_rsi_ema90_warmup_and_coverage(self):
  with self.assertRaisesRegex(ValueError,'501'):cisd.setup(self.f,self.c,self.f.index[-1])
  values=np.r_[np.tile([100.,101.],260),np.arange(102.,124.,2)]
  idx=pd.date_range('2024-01-01',periods=len(values),tz='UTC');op=np.r_[values[0],values[:-1]]
  f=pd.DataFrame(dict(Open=op,Close=values,High=np.maximum(values,op)+.1,Low=np.minimum(values,op)-.1),index=idx);f.attrs['expected_closes']=[t.isoformat() for t in idx]
  r=cisd.setup(f,base.settings(dict(mode='stretch_cisd',stretch_diff=10)),idx[-1]);self.assertIsNotNone(r);self.assertEqual(r['sign'],-1)
  with self.assertRaisesRegex(ValueError,'Missing setup'):cisd.setup(f.drop(idx[-3]),self.c,idx[-1])
class CVDTests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.db=str(Path(self.tmp.name)/'test.db');p=patch.object(cvd,'DB_PATH',self.db);p.start();self.addCleanup(p.stop)
  self.start=pd.Timestamp('2026-12-26T00:00Z');self.end=self.start+pd.Timedelta(hours=1);self.now=self.end+pd.Timedelta(seconds=6)
  self.grid=pd.date_range(self.start,self.end,freq='15min',inclusive='left')
  self.meta=dict(symbol='BTC/USD',contract='BTC/USD',streamer='BTC/USD:VENUE',asset='crypto',session='utc_day',unit='coin',calendar='NYSE')
  self.events=[types.SimpleNamespace(event_symbol='BTC/USD:VENUE{=15m}',time=int(t.timestamp()*1000),event_flags=0,volume='0.3',bid_volume='0.1',ask_volume='0.2',close=90000) for t in self.grid]
  self.src=dict(id=5,kind='cvd_capture',label='CVD',enabled=True,refresh_before_run=True,query_text=json.dumps(dict(symbols=['BTC/USD'],interval='15m',session='extended')))
  sn=types.ModuleType(PKG+'.scanners.signal_notifier');sn.get_config=lambda:dict(enabled=True);sn.list_sources=lambda:[self.src];p=patch.dict(sys.modules,{sn.__name__:sn});p.start();self.addCleanup(p.stop)
 def check(self,events=None):return cvd.analyze(self.events if events is None else events,self.meta,'15m',self.start,self.end,self.now,self.grid)
 def test_fractional_provider_volumes_generate_correct_delta_and_cvd(self):
  r=self.check();self.assertTrue(r['supported'],r);self.assertAlmostEqual(r['cvd'],.4);self.assertAlmostEqual(r['delta'],.1)
 def test_repeated_candles_and_corrections_replace_not_add(self):
  extra=types.SimpleNamespace(**vars(self.events[-1]));extra.ask_volume='.25';extra.bid_volume='.05'
  r=self.check(self.events+self.events+[extra]);self.assertTrue(r['supported']);self.assertAlmostEqual(r['cvd'],.5);self.assertEqual(len(r['bars']),4)
 def test_missing_fields_and_unreconciled_volume_withhold_cvd(self):
  for field,value in [('bid_volume',None),('ask_volume','0.4'),('volume','NaN'),('volume',-1)]:
   e=types.SimpleNamespace(**vars(self.events[-1]));setattr(e,field,value);r=self.check(self.events[:-1]+[e]);self.assertFalse(r['supported']);self.assertIsNone(r['cvd'])
 def test_ohlc_cannot_stand_in_for_bid_ask_volume(self):
  e=types.SimpleNamespace(**vars(self.events[-1]));del e.bid_volume;del e.ask_volume
  self.assertFalse(self.check(self.events[:-1]+[e])['supported'])
 def test_missing_bars_wrong_symbols_and_cancellations_fail_closed(self):
  self.assertFalse(self.check(self.events[:-1])['supported'])
  for field,value in [('event_symbol','OTHER{=15m}'),('event_flags',2),('event_flags',1),('event_flags',16)]:
   e=types.SimpleNamespace(**vars(self.events[-1]));setattr(e,field,value);self.assertFalse(self.check(self.events[:-1]+[e])['supported'])
 def test_forming_and_future_bars_are_excluded(self):
  e=types.SimpleNamespace(**vars(self.events[-1]));e.time=int(self.end.timestamp()*1000)
  self.assertEqual(self.check()['cvd'],self.check(self.events+[e])['cvd'])
 def test_crypto_integer_only_path_cannot_validate_precision(self):
  events=[types.SimpleNamespace(**{**vars(e),'volume':2,'bid_volume':1,'ask_volume':1}) for e in self.events]
  self.assertFalse(self.check(events)['supported'])
 def test_persistence_contains_only_aggregates_and_failure_revokes_context(self):
  loader=Mock(return_value=self.events);resolver=lambda *args:self.meta
  r=cvd.run(self.src,manual=True,loader=loader,resolver=resolver,clock=lambda:self.now);self.assertTrue(r['rows'][0]['supported'])
  with sqlite3.connect(self.db) as c:
   self.assertEqual(c.execute('SELECT COUNT(*) FROM cvd_aggregates').fetchone()[0],4)
   payload=json.loads(c.execute('SELECT body FROM cvd_aggregates LIMIT 1').fetchone()[0]);self.assertNotIn('event_flags',payload);self.assertNotIn('event_symbol',payload)
  self.assertIn('provider CVD',cvd.context('BTC/USD',self.end));self.assertIn('unavailable',cvd.context('RBLX',self.end))
  self.assertIn('unavailable',cvd.context('BTC/USD',self.end,'OTHER-CONTRACT'))
  cvd.run(self.src,manual=True,loader=Mock(side_effect=RuntimeError('feed unavailable')),resolver=resolver,clock=lambda:self.now)
  self.assertIn('unavailable',cvd.context('BTC/USD',self.end))
 def test_capture_reuses_same_closed_aggregate_and_preview_writes_no_reading(self):
  loader=Mock(return_value=self.events);kw=dict(loader=loader,resolver=lambda *a:self.meta,clock=lambda:self.now)
  cvd.run(self.src,dry_run=True,**kw)
  with sqlite3.connect(self.db) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM cvd_checks').fetchone()[0],0)
  cvd.run(self.src,scheduled=True,**kw);count=loader.call_count;cvd.run(self.src,scheduled=True,**kw);self.assertEqual(loader.call_count,count)
 def test_stale_future_or_previous_day_context_not_attached(self):
  cvd.run(self.src,manual=True,loader=lambda *a:self.events,resolver=lambda *a:self.meta,clock=lambda:self.now)
  for at in (self.start,self.end+pd.Timedelta(hours=2),self.start+pd.Timedelta(days=1)):self.assertIn('unavailable',cvd.context('BTC/USD',at))
 def test_state_read_masks_stale_values_without_fetching_or_deleting_history(self):
  cvd.run(self.src,manual=True,loader=lambda *a:self.events,resolver=lambda *a:self.meta,clock=lambda:self.now)
  with patch.object(cvd,'provider') as provider,patch.object(cvd,'resolve') as resolver:
   with patch.object(cvd,'market_now',return_value=self.now):self.assertTrue(cvd.view()['rows'][0]['supported'])
   with patch.object(cvd,'market_now',return_value=self.now+pd.Timedelta(minutes=16)):
    row=cvd.view()['rows'][0];self.assertFalse(row['supported']);self.assertIsNone(row['cvd']);self.assertIn('Stale',row['status'])
   provider.assert_not_called();resolver.assert_not_called()
  with sqlite3.connect(self.db) as c:self.assertTrue(json.loads(c.execute('SELECT body FROM cvd_checks').fetchone()[0])['supported'])
 def test_default_is_small_aggregate_and_symbol_cap_is_enforced(self):
  self.assertEqual(cvd.config()['interval'],'15m')
  for cfg in (dict(interval='1m'),dict(symbols=['X']*7),dict(symbols=['https://example.com'])):
   with self.assertRaises(ValueError):cvd.config(cfg)
@unittest.skipUnless(importlib.util.find_spec('flask'),'Flask route tests run in CI')
class Routes(unittest.TestCase):
 def test_page_load_never_fetches_and_validation_is_explicit(self):
  from flask import Flask,Blueprint
  route=importlib.import_module(PKG+'.scanners.cvd');app=Flask(__name__,template_folder=str(ROOT/'templates'));parent=Blueprint('mrt_test',__name__,url_prefix='/mrt-scanner');parent.register_blueprint(route.bp);app.register_blueprint(parent)
  with patch.object(cvd,'run',return_value=dict(ok=True)) as run:
   c=app.test_client();self.assertEqual(c.get('/mrt-scanner/cvd').status_code,200);run.assert_not_called()
   self.assertEqual(c.post('/mrt-scanner/cvd/api/validate',json=dict(config=dict(symbols=['/NQ']))).status_code,200);self.assertTrue(run.call_args.kwargs['manual'])
if __name__=='__main__':unittest.main()
