"""Operational alert incidents and actual registry/notifier routing; no network."""
import ast
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime,timedelta,timezone
import importlib,json,sqlite3,sys,tempfile,types,typing,unittest
from pathlib import Path
from unittest.mock import Mock,patch
ROOT=Path(__file__).resolve().parents[1];PKG='_job_failure_tests'
pkg=types.ModuleType(PKG);pkg.__path__=[str(ROOT/'oiapp')];sys.modules[PKG]=pkg
cfg=types.ModuleType(PKG+'.config');cfg.DB_PATH=':memory:';sys.modules[cfg.__name__]=cfg
fail=importlib.import_module(PKG+'.services.job_failures')
outbox=importlib.import_module(PKG+'.services.alert_outbox')
jobs=importlib.import_module(PKG+'.services.job_registry')
unified=importlib.import_module(PKG+'.services.unified_scheduler')
def extract(path,name,env):
 node=next(n for n in ast.walk(ast.parse((ROOT/path).read_text())) if isinstance(n,ast.FunctionDef) and n.name==name)
 node.decorator_list=[];env={**vars(typing),'__package__':PKG+'.scanners',**env}
 exec(compile(ast.Module(body=[node],type_ignores=[]),str(path),'exec'),env)
 return env[name]
class Tests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);db=str(Path(self.tmp.name)/'test.db');self.db=db
  for mod in (fail,outbox,jobs):
   p=patch.object(mod,'DB_PATH',db);p.start();self.addCleanup(p.stop)
  for mod in (outbox,jobs):
   p=patch.object(mod,'_table_ready',False);p.start();self.addCleanup(p.stop)
  with sqlite3.connect(db) as c:
   c.executescript("CREATE TABLE watchlists(id INTEGER PRIMARY KEY,name TEXT);INSERT INTO watchlists VALUES(7,'UltraLiquid');CREATE TABLE alert_notifications(alert_type TEXT,title TEXT,detail TEXT,source TEXT,severity TEXT);")
  self.now=datetime(2026,12,25,15,tzinfo=timezone.utc)
 def rows(self):
  return outbox.get_recent()
 def test_failure_is_durable_and_identifies_reason_and_watchlist(self):
  run=jobs.log_run_start('wl_fetch_price_7');jobs.log_run_finish(run,False,'SPY: provider timeout')
  row=self.rows()[0];self.assertIn('UltraLiquid',row['message']);self.assertIn('provider timeout',row['message']);self.assertEqual(row['source'],'job_failure')
  self.assertEqual(jobs.get_run_history()[0]['status'],'error')
  with sqlite3.connect(self.db) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM alert_notifications').fetchone()[0],1)
 def test_repeated_failure_and_both_job_hooks_queue_once(self):
  run=jobs.log_run_start('data_job');jobs.mark_run('data_job',False,'timeout');jobs.log_run_finish(run,False,'timeout')
  fail.report_job('data_job',False,'timeout');self.assertEqual(len(self.rows()),1)
 def test_independent_jobs_and_sources_each_alert(self):
  for key in ('job:wl_fetch_price_7','job:wl_fetch_oi_7','source:2','source:3'):fail.record(key,key,False,'timeout',self.now)
  self.assertEqual(len(self.rows()),4)
 def test_success_resolves_incident_and_later_failure_alerts_again(self):
  fail.record('a','A',False,'timeout',self.now);fail.record('a','A',True,now=self.now)
  fail.record('a','A',False,'timeout',self.now);self.assertEqual(len(self.rows()),2)
 def test_new_cause_has_cooldown_and_is_not_lost(self):
  fail.record('a','A',False,'timeout',self.now)
  fail.record('a','A',False,'invalid_grant',self.now+timedelta(minutes=1));self.assertEqual(len(self.rows()),1)
  fail.record('a','A',False,'invalid_grant',self.now+timedelta(minutes=16));self.assertEqual(len(self.rows()),2)
 def test_concurrent_same_incident_queues_once(self):
  outbox._ensure_table()
  with ThreadPoolExecutor(max_workers=5) as pool:list(pool.map(lambda _:fail.record('a','A',False,'timeout',self.now),range(10)))
  self.assertEqual(len(self.rows()),1)
 def test_partial_counts_and_symbol_reasons_are_failures(self):
  result=dict(ok=True,failed=2,skipped=5,sample_errors=[dict(symbol='QQQ',timeframe='1h',error='No history')])
  self.assertTrue(fail.has_failure(result));self.assertIn('QQQ 1h: No history',fail.describe(result))
  fail.report_result('a','A',result);self.assertEqual(len(self.rows()),1)
 def test_partial_price_incident_is_degraded_and_deduplicated(self):
  result=dict(ok=True,partial=True,warning='Partial price refresh: 22/24 symbols ready; 2 skipped. No stale prices used.',prices=dict(cached=0,refreshed=22,unavailable=2),total=24,scanned=22,benchmark_ready=True)
  fail.report_result('source:17','Hourly',result)
  self.assertEqual(len(self.rows()),0)
  incident=fail.list_incidents()['incidents'][0]
  self.assertEqual(incident['severity'],'degraded');self.assertAlmostEqual(incident['coverage'],22/24)
  self.assertIn('22/24',incident['reason'])
  fail.report_result('source:17','Hourly',result);fail.report_result('source:17','Hourly',result)
  self.assertEqual(len(self.rows()),1)
  result.update(warning='Partial price refresh: 21/24 symbols ready; 3 skipped. No stale prices used.',scanned=21,prices=dict(cached=0,refreshed=21,unavailable=3))
  fail.report_result('source:17','Hourly',result);self.assertEqual(len(self.rows()),1)
  fail.report_result('source:17','Hourly',dict(ok=True))
  self.assertEqual(fail.list_incidents()['counts']['resolved'],1)
 def test_recovery_telemetry_is_persisted_even_on_success(self):
  fail.report_result('source:17','Hourly',dict(ok=True,price_recovery=dict(attempted=2,recovered=2,remaining=0)))
  self.assertEqual(fail.list_incidents()['recovery'],dict(attempted=2,recovered=2));self.assertEqual(len(self.rows()),0)
 def test_changing_symbol_counts_do_not_create_new_candle_incidents(self):
  fail.record('a','A',False,'SPY: No usable session bars; 206 more unavailable',self.now)
  fail.record('a','A',False,'SPY: No usable session bars; 220 more unavailable',self.now+timedelta(hours=1))
  self.assertEqual(len(self.rows()),1)
  self.assertIn('Next action:',self.rows()[0]['message'])
 def test_partial_with_delivery_failure_is_not_degraded(self):
  result=dict(ok=True,partial=True,warning='Partial price refresh: 22/24 symbols ready',prices=dict(refreshed=22,unavailable=2),alerts=[dict(symbol='SPY',telegram_ok=False)])
  self.assertFalse(fail.price_degraded(result))
  fail.report_result('a','A',result);self.assertEqual(len(self.rows()),1)
 def test_skip_and_zero_matches_do_not_alert_or_resolve_open_incident(self):
  fail.record('a','A',False,'timeout',self.now)
  for value in ('paused','skipped','busy','cancelled'):fail.report_result('a','A',{value:True,'ok':True})
  with sqlite3.connect(self.db) as c:self.assertEqual(c.execute("SELECT active FROM job_failure_incidents WHERE job_key='a'").fetchone()[0],1)
  fail.report_result('b','B',dict(ok=True,sent=0,candidates=0));self.assertEqual(len(self.rows()),1)
 def test_secrets_redacted_before_outbox_and_bell(self):
  secret='A'*60
  value={'error':'invalid_grant','client_secret':secret,'refresh_token':'small-secret','authorization':'Bearer private-value'}
  fail.record('a','A',False,json.dumps(value),self.now)
  text=self.rows()[0]['message'];self.assertNotIn(secret,text);self.assertNotIn('small-secret',text);self.assertNotIn('private-value',text);self.assertIn('invalid_grant',text)
 def test_inline_delivery_failure_reports_reason_but_ai_block_is_not_failure(self):
  result=dict(ok=True,alerts=[dict(symbol='SPY',telegram_ok=False,telegram_error='Telegram HTTP 429')])
  self.assertTrue(fail.has_failure(result));self.assertIn('Telegram HTTP 429',fail.describe(result))
  result['alerts'][0]['ai_blocked']=True;self.assertFalse(fail.has_failure(result))
  result['alerts'][0]['ai_blocked']=False;result['preview']=True;self.assertFalse(fail.has_failure(result))
 def test_delivery_failure_does_not_recursively_alert(self):
  telegram=types.ModuleType(PKG+'.services.telegram_alerts');telegram.send_telegram_message=Mock(return_value=dict(ok=False,error='Telegram HTTP 401'))
  with patch.dict(sys.modules,{telegram.__name__:telegram}):
   fail.record('a','A',False,'timeout',self.now)
   result=outbox.process_due_alerts(source='job_failure');self.assertEqual(result['failed'],1)
   self.assertEqual(len(self.rows()),1);self.assertEqual(self.rows()[0]['status'],'failed')
 def test_failure_delivery_once_with_existing_adapter(self):
  telegram=types.ModuleType(PKG+'.services.telegram_alerts');telegram.send_telegram_message=Mock(return_value=dict(ok=True))
  with patch.dict(sys.modules,{telegram.__name__:telegram}):
   fail.record('a','A',False,'timeout',self.now);outbox.process_due_alerts(source='job_failure');outbox.process_due_alerts(source='job_failure')
  self.assertEqual(telegram.send_telegram_message.call_count,1)
 def test_reporting_failure_never_changes_successful_delivery(self):
  telegram=types.ModuleType(PKG+'.services.telegram_alerts');telegram.send_telegram_message=Mock(return_value=dict(ok=True))
  with patch.dict(sys.modules,{telegram.__name__:telegram}),patch.object(fail,'report_delivery',side_effect=RuntimeError('reporting unavailable')):
   self.assertEqual(outbox._dispatch(dict(channel='telegram',message='fixture')),(True,None))
 def test_trade_delivery_failure_queues_operational_notice(self):
  row={'id':42,'source':'ema_context','payload_json':json.dumps(dict(source_id=3))}
  fail.report_delivery(row,False,'Telegram timeout');self.assertIn('outbox #42',self.rows()[0]['message'])
 def test_notification_database_error_does_not_break_job(self):
  with patch.object(fail,'record',side_effect=sqlite3.OperationalError('locked')):self.assertIsNone(fail.report_result('a','A',dict(ok=False,error='timeout')))
 def test_unified_scheduler_honors_returned_failure_counts(self):
  with patch.object(jobs,'is_enabled',return_value=True),patch.object(unified,'_log_job_notification'):
   unified._run_job('indicators',dict(fn=lambda:dict(failed=3,errors=['Missing history']),running=True))
  self.assertEqual(jobs.get_run_history()[0]['status'],'error');self.assertIn('Missing history',self.rows()[0]['message'])
 def test_actual_notifier_source_reports_only_scheduled_failures(self):
  scanner=Mock(return_value=dict(ok=False,error='Fresh benchmark unavailable'))
  scan=Mock();scan.partial_warning.return_value=None
  run=extract('oiapp/scanners/signal_notifier.py','run_source',dict(_run_trade_scanner=scanner,_mark_source_run=Mock(),scan_prices=scan))
  src=dict(id=4,kind='trade_scanner',label='Hourly Cross',watchlist_id='7')
  run(src,dry_run=True,scheduled=True);self.assertFalse(self.rows())
  run(src,scheduled=True);self.assertIn('Hourly Cross',self.rows()[0]['message']);self.assertIn('UltraLiquid',self.rows()[0]['message'])
  self.assertIn('Fresh benchmark unavailable',self.rows()[0]['message'])
 def test_actual_watchlist_oi_run_marks_partial_failures_not_success(self):
  import datetime as dt,threading
  outcome={};progress=Mock()
  env=dict(_run=Mock(return_value=None),_last_oi_fetch_result={7:dict(fetched=1,errored=1,sample_errors=['QQQ: invalid_grant'])},
           wl_id=7,wl_name='UltraLiquid',fetch_oi=True,syms=['SPY','QQQ'],mode='Options OI',action_key='wl_fetch_oi_7',
           outcome=outcome,_set_fetch_progress=progress,_dt=dt,_fetch_in_progress_lock=threading.Lock(),_fetch_in_progress={7})
  run=extract('oiapp/scanners/watchlist_manager.py','_run_and_log',env);run()
  self.assertFalse(outcome['ok']);self.assertIn('QQQ: invalid_grant',outcome['error'])
  self.assertEqual(jobs.get_run_history()[0]['status'],'error');self.assertIn('invalid_grant',self.rows()[0]['message'])
 def test_expiry_provider_error_is_not_treated_as_no_options(self):
  ticker=Mock();ticker.options=property(lambda _:None)
  yf=Mock();yf.Ticker.side_effect=RuntimeError('Rate limit HTTP 429')
  fn=extract('oiapp/services/market.py','get_expirations',dict(yf=yf,_get=lambda _:None,_set=lambda *a:None,_EXP_TTL=300))
  with self.assertRaisesRegex(RuntimeError,'Rate limit HTTP 429'):fn('SPY',strict=True)
 def test_telegram_bot_token_in_provider_url_is_redacted(self):
  token='123456789:'+('A'*35)
  self.assertNotIn(token,fail.redact('Failed URL https://api.telegram.org/bot'+token+'/sendMessage'))
 def test_indicator_batch_captures_actual_symbol_timeframe_reason(self):
  def compute(symbol,tf,failure_details):
   failure_details.append('No local completed price history for '+tf);return False
  run=extract('oiapp/services/technical_snapshot.py','run_technical_snapshot_batch',dict(compute_and_store_for_symbol=compute,time=types.SimpleNamespace(sleep=lambda _:None),__package__=PKG+'.services'))
  result=run(['SPY'],['4h'],0)
  self.assertEqual(result['failed'],1);self.assertIn('4h',result['sample_errors'][0]['error'])
  self.assertIn('SPY 4h',fail.describe(result))
 def test_actual_scanner_query_surfaces_symbol_context_error(self):
  sb=types.ModuleType(PKG+'.scanners.scanner_builder')
  for name in ('_parse_query','_expand_scan_nodes','_explain','_required_timeframes'):setattr(sb,name,Mock(return_value=[]))
  sb._watchlist_symbols=Mock(return_value=['SPY','QQQ']);sb._scan_symbol=Mock();sb._eval=Mock(return_value=False)
  task=types.ModuleType(PKG+'.services.task_executor');task.get_background_executor=Mock()
  telegram=types.ModuleType(PKG+'.services.telegram_alerts');telegram.telegram_configured=lambda:True;telegram.send_telegram_message=Mock()
  prices=Mock();prices.prepare.return_value=['SPY','QQQ'];future=Mock();future.result.return_value=(None,'Missing 4h history')
  prices.workers.return_value=[(future,'QQQ')]
  run=extract('oiapp/scanners/signal_notifier.py','_run_scanner_query',dict(scan_prices=prices,_allowed_trade_types_for_tags=lambda _:set()))
  with patch.dict(sys.modules,{sb.__name__:sb,task.__name__:task,telegram.__name__:telegram}):
   result=run(query_text='close>ema13',watchlist_id='7',benchmark='SPY',dry_run=False,source_id=4,source_kind='scanner_query',source_label='4H Query')
  self.assertTrue(result['partial']);self.assertEqual(result['errors'],[dict(symbol='QQQ',error='Missing 4h history')])
  self.assertTrue(fail.has_failure(result));telegram.send_telegram_message.assert_not_called()
 def test_actual_notifier_loop_drains_failures_before_master_switch(self):
  tree=ast.parse((ROOT/'oiapp/scanners/signal_notifier.py').read_text())
  loop=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_watcher_loop')
  consumer=next(n for n in ast.walk(loop) if isinstance(n,ast.Call) and isinstance(n.func,ast.Name) and n.func.id=='process_due_alerts' and any(k.arg=='source' and isinstance(k.value,ast.Constant) and k.value.value=='job_failure' for k in n.keywords))
  gate=next(n for n in ast.walk(loop) if isinstance(n,ast.If) and isinstance(n.test,ast.BoolOp) and 'telegram_price_alerts_enabled' in ast.unparse(n.test))
  self.assertLess(consumer.lineno,gate.lineno)
if __name__=='__main__':unittest.main()
