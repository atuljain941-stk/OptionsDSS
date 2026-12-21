"""Historical OI replay tests: synthetic captures, exchange calendar, temp DB."""
import importlib,sys,types,sqlite3,unittest,tempfile,json,re,subprocess
from pathlib import Path
from datetime import date,datetime
from zoneinfo import ZoneInfo
ROOT=Path(__file__).resolve().parents[1];pkg=types.ModuleType('_oi_research');pkg.__path__=[str(ROOT/'oiapp')];sys.modules[pkg.__name__]=pkg
engine=importlib.import_module('_oi_research.services.oi_reliability.engine');route=importlib.import_module('_oi_research.scanners.oi_reliability')
ET=ZoneInfo('America/New_York');NOW=datetime(2026,1,12,17,tzinfo=ET)
SETTINGS=dict(start='2026-01-05',end='2026-01-05',symbols=['ABC'],cutoff='09:25',max_age=96)
def db():
 c=sqlite3.connect(':memory:');c.executescript('CREATE TABLE options(symbol TEXT,expiration TEXT,type TEXT,strike REAL,oi REAL,fetch_ts TEXT,data_source TEXT);CREATE TABLE price_cache(symbol TEXT,date TEXT,open REAL,high REAL,low REAL,close REAL);')
 for kind,strike,oi in [('put',95,1000),('put',90,100),('call',105,1000),('call',110,100)]:c.execute('INSERT INTO options VALUES(?,?,?,?,?,?,?)',('ABC','2026-01-09',kind,strike,oi,'2026-01-05T09:20:00-05:00','tastytrade'))
 for day in ['2026-01-02','2026-01-05','2026-01-06','2026-01-07','2026-01-08','2026-01-09']:c.execute('INSERT INTO price_cache VALUES(?,?,?,?,?,?)',('ABC',day,100,104,96,101 if day.endswith('09') else 100))
 return c
class EngineTests(unittest.TestCase):
 def evaluate(self,c=None,now=NOW,**kwargs):return engine.run(c or db(),{**SETTINGS,**kwargs},now)
 def test_basic_saved_evidence(self):
  r=self.evaluate();x=r['rows'][0];self.assertEqual(x['status'],'Evaluated');self.assertTrue(x['range_held']);self.assertEqual(len(x['evidence_bars']),5);self.assertFalse(r['summary']['trusted_for_trading'])
 def test_future_capture_cannot_replace_monday(self):
  c=db();c.execute("INSERT INTO options VALUES('ABC','2026-01-09','put',102,99999,'2026-01-05T10:00:00-05:00','tastytrade')")
  self.assertEqual(self.evaluate(c)['rows'][0]['put_wall'],95)
 def test_duplicate_contracts_not_summed(self):
  c=db();c.execute("INSERT INTO options SELECT * FROM options")
  self.assertEqual(self.evaluate(c)['rows'][0]['put_oi'],1000)
 def test_path_breach_and_expiry_hold_differ(self):
  c=db();c.execute("UPDATE price_cache SET low=94 WHERE date='2026-01-06'")
  r=self.evaluate(c)['rows'][0];self.assertFalse(r['put_held']);self.assertTrue(r['put_close_held']);self.assertTrue(r['put_reclaimed']);self.assertEqual(r['put_first_breach'],'2026-01-06')
 def test_exact_touch_holds_and_is_reported(self):
  c=db();c.execute("UPDATE price_cache SET low=95 WHERE date='2026-01-06'");r=self.evaluate(c)['rows'][0];self.assertTrue(r['put_touched']);self.assertTrue(r['put_held'])
 def test_incoherent_capture_is_not_stitched(self):
  c=db();c.execute("UPDATE options SET fetch_ts='2026-01-05T09:10:00-05:00' WHERE type='call'")
  self.assertEqual(self.evaluate(c)['rows'][0]['status'],'Excluded')
 def test_saved_capture_evidence_is_preserved(self):
  self.assertEqual(len(self.evaluate()['rows'][0]['oi_evidence']),4)
 def test_missing_session_excluded(self):
  c=db();c.execute("DELETE FROM price_cache WHERE date='2026-01-07'");self.assertEqual(self.evaluate(c)['rows'][0]['status'],'Excluded')
 def test_stale_snapshot_and_date_only_excluded(self):
  for stamp in ('2025-12-20T09:00:00-05:00','2026-01-05'):
   c=db();c.execute('UPDATE options SET fetch_ts=?',(stamp,));self.assertEqual(self.evaluate(c)['rows'][0]['status'],'Excluded')
 def test_pending_not_scored(self):
  r=self.evaluate(now=datetime(2026,1,7,17,tzinfo=ET));self.assertEqual(r['summary']['pending'],1);self.assertEqual(r['summary']['evaluated'],0)
 def test_tied_walls_excluded(self):
  c=db();c.execute("UPDATE options SET oi=1000 WHERE strike=90");self.assertIn('Tied',self.evaluate(c)['rows'][0]['reason'])
 def test_non_bracketing_excluded(self):
  c=db();c.execute("UPDATE options SET strike=102 WHERE strike=95");self.assertIn('bracket',self.evaluate(c)['rows'][0]['reason'])
 def test_legacy_disabled(self):
  c=db();c.execute("UPDATE options SET data_source='legacy'");self.assertEqual(self.evaluate(c)['summary']['evaluated'],0)
 def test_week_rows_and_range_validation(self):
  self.assertEqual(len(self.evaluate(end='2026-01-12')['rows']),2)
  with self.assertRaises(ValueError):self.evaluate(end='2030-01-01')
  with self.assertRaises(ValueError):self.evaluate(cutoff='12:00')
 def test_holiday_first_session(self):
  r=self.evaluate(start='2026-01-19',end='2026-01-19');self.assertEqual(r['rows'][0]['first_session'],'2026-01-20')
 def test_summary_week_clusters_not_symbol_count(self):
  row=self.evaluate()['rows'][0];rows=[dict(row,symbol=str(i)) for i in range(100)];s=engine.summary(rows);self.assertEqual(s['independent_weeks'],1);self.assertEqual(s['trust'],'Insufficient evidence')
class RouteTests(unittest.TestCase):
 def test_persistence_readback_and_validation(self):
  from unittest.mock import patch
  from flask import Flask
  with tempfile.TemporaryDirectory() as tmp:
   file=Path(tmp)/'db.sqlite';sqlite3.connect(file).close()
   mod=types.ModuleType('_oi_research.db');mod._db_write_lock=__import__('threading').RLock();sys.modules[mod.__name__]=mod
   with patch.object(route,'write',side_effect=lambda:sqlite3.connect(file)),patch.object(route,'read',side_effect=lambda:sqlite3.connect(file)):
    route.migrate();c=sqlite3.connect(file);c.execute('INSERT INTO oi_wall_research_runs VALUES(?,?,?,?,?,?)',('saved','now','queued',json.dumps(SETTINGS),None,None));c.commit();c.close();route.save_state('saved','complete',{'summary':{'evaluated':1}})
    app=Flask(__name__);app.register_blueprint(route.bp);client=app.test_client()
    self.assertEqual(client.get('/oi-reliability/api/runs/saved').json['result']['summary']['evaluated'],1)
    self.assertEqual(client.get('/oi-reliability/api/runs/missing').status_code,404)
    self.assertEqual(client.post('/oi-reliability/api/runs',json={}).status_code,400)
    with patch.object(route,'run',return_value={'summary':{'evaluated':1}}),patch.object(route._pool,'submit',side_effect=lambda fn,*args:fn(*args)):
     response=client.post('/oi-reliability/api/runs',json=SETTINGS)
     self.assertEqual(response.status_code,202)
     self.assertEqual(client.get('/oi-reliability/api/runs/'+response.json['id']).json['status'],'complete')

 def test_template_js(self):
  from jinja2 import Environment,FileSystemLoader
  html=Environment(loader=FileSystemLoader(ROOT/'templates')).get_template('oi_reliability.html').render()
  self.assertIn('trusted',html)
  with tempfile.TemporaryDirectory() as tmp:
   p=Path(tmp)/'test.js';p.write_text(re.search('<script>(.*?)</script>',html,re.S)[1]);r=subprocess.run(['node','--check',str(p)],capture_output=True,text=True);self.assertEqual(r.returncode,0,r.stderr)
if __name__=='__main__':unittest.main(verbosity=2)
