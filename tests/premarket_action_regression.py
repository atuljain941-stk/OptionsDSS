"""Plan computation and regression for the screenshot's mismatched prior levels."""
import importlib,sys,types,unittest
from pathlib import Path
from datetime import date
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1];pkg=types.ModuleType('_pm');pkg.__path__=[str(ROOT/'oiapp')];sys.modules['_pm']=pkg
cfg=types.ModuleType('_pm.config');cfg.DB_PATH=':memory:';sys.modules[cfg.__name__]=cfg
stub=types.ModuleType('_pm.db');stub._connect=lambda:None;sys.modules[stub.__name__]=stub
plan=importlib.import_module('_pm.scanners.premarket_plan');action=importlib.import_module('_pm.services.premarket_action_plan')
def item():return dict(ticker='SPY',spot=712,prior_close=710,levels=dict(prior_day_high=715,prior_day_low=705,prior_day_close=710,prior_week_high=720,prior_week_low=700,largest_put_oi_strike=480,largest_call_oi_strike=750))
class PlanTests(unittest.TestCase):
 def test_prior_is_latest_completed_not_second_row(self):
  rows=[dict(date='2026-12-17',close=710,high=715,low=705),dict(date='2026-12-16',close=690,high=695,low=685)]
  levels=plan._price_levels(rows,'2026-12-18');self.assertEqual(levels['prior_day_close'],710);self.assertEqual(levels['prior_day_high'],715)
 def test_forming_bar_excluded(self):
  rows=[dict(date='2026-12-18',close=999,high=1000,low=1),dict(date='2026-12-17',close=710,high=715,low=705)]
  self.assertEqual(plan._price_levels(rows,'2026-12-18')['prior_day_high'],715)
 def test_live_lookup_does_not_mutate_ohlc(self):
  rows=[dict(date='2026-12-17',close=710,high=715,low=705)]
  market=types.ModuleType('_pm.services.market');market.get_spot_snapshot=lambda symbol:dict(price=720,prev_close=690,timestamp='now',source='fixture');sys.modules[market.__name__]=market
  with patch.object(plan,'_price_rows',return_value=rows),patch.object(plan,'_new_york_today',return_value=date(2026,12,18)):
   latest,prior,returned=plan._latest_price_snapshot('SPY','2026-12-18',None)
  self.assertEqual(latest['close'],720);self.assertEqual(prior['close'],710);self.assertEqual(rows[0]['close'],710)
 def test_unknown_flow_still_provides_two_price_scenarios(self):
  p=action.build(item());self.assertEqual(p['bull']['trigger'],715);self.assertEqual(p['bear']['trigger'],705);self.assertEqual(p['bull']['targets'][0]['price'],720);self.assertFalse(p['confirmed_entry'])
 def test_invalid_prior_uses_other_valid_levels(self):
  x=item();x['prior_close']=800;x['levels']['prior_day_close']=800;p=action.build(x);self.assertTrue(p['notes']);self.assertNotEqual(p['bull']['trigger'],715)
 def test_distant_oi_is_not_immediate_support(self):
  p=action.build(item());self.assertFalse(any(c['price']==480 for c in p['supports']));self.assertTrue(any('distant' in n for n in p['notes']))
 def test_telegram_is_actionable_and_has_no_blanket_wait(self):
  text=plan._telegram_summary(dict(date='2026-12-18',instruments=[item()]));self.assertIn('S:',text);self.assertIn('R:',text);self.assertIn('5m close',text);self.assertIn('invalid back',text);self.assertNotIn('WAIT:',text);self.assertIn('conditional, not an entry alert',text)
 def test_missing_data_does_not_make_up_target(self):
  p=action.build(dict(ticker='IWM'));self.assertIsNone(p['bull']);self.assertEqual(p['supports'],[])
 def test_stale_prior_levels_are_not_trade_triggers(self):
  x=item();x["levels"]["prior_session_stale"]=True;self.assertNotEqual(action.build(x)["bull"]["trigger"],715)
 def test_prior_week_is_completed_calendar_week(self):
  rows=[dict(date='2026-12-17',high=999,low=1,close=710),dict(date='2026-12-11',high=720,low=700,close=710)]
  self.assertEqual(plan._price_levels(rows,'2026-12-18')['prior_week_high'],720)
if __name__=='__main__':unittest.main(verbosity=2)
