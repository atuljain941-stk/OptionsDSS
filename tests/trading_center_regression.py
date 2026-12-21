"""Trading Center cached-data integration checks."""
import importlib.util,sys,types,sqlite3,tempfile,unittest,re,subprocess
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
pkg=types.ModuleType('_tc');pkg.__path__=[str(ROOT/'oiapp')];sys.modules['_tc']=pkg
import importlib
config=types.ModuleType('_tc.config');config.DB_PATH=':memory:';sys.modules[config.__name__]=config
quotes=types.ModuleType('_tc.services.command_quotes');quotes.MARKETS=['SPY','QQQ','IWM'];quotes.cache=types.SimpleNamespace(read=lambda:{});sys.modules[quotes.__name__]=quotes
cc=importlib.import_module('_tc.scanners.command_center')
sector=importlib.import_module('_tc.services.sector_service')
class TradingCenterTests(unittest.TestCase):
 def test_classification_boundaries(self):
  for ret,rsi,q in [(1,0,1),(-1,0,2),(1,20,3),(-1,-1,4),(1,19.99,1)]:self.assertEqual(sector.classify_rotation(ret,rsi)['quadrant'],q)
  self.assertIsNone(sector.classify_rotation(1,None)['quadrant'])
 def test_snapshot_default_and_dates(self):
  from flask import Flask
  from unittest.mock import patch
  with tempfile.TemporaryDirectory() as tmp:
   path=Path(tmp)/'test.db';con=sqlite3.connect(path)
   con.executescript('CREATE TABLE watchlists(id INTEGER,name TEXT,is_default INTEGER); INSERT INTO watchlists VALUES(1,"Alphabetical",0),(2,"Preferred",1); CREATE TABLE watchlist_symbols(watchlist_id INTEGER,symbol TEXT); INSERT INTO watchlist_symbols VALUES(2,"ABC"),(1,"OTHER"); CREATE TABLE earnings_calendar(symbol TEXT,next_earn_date TEXT,last_earn_date TEXT,last_surprise_pct REAL,earn_reaction_pct REAL,fetch_date TEXT);')
   today=cc.datetime.now(cc.ET).date();old=(today-cc.timedelta(days=6)).isoformat();future=(today+cc.timedelta(days=6)).isoformat()
   con.execute('INSERT INTO earnings_calendar VALUES(?,?,?,?,?,?)',('ABC',future,old,5,2,str(today)));con.commit();con.close()
   con=sqlite3.connect(path)
   con.executescript("CREATE TABLE price_cache(symbol TEXT,date TEXT,close REAL); CREATE TABLE sector_cache(symbol TEXT,sector TEXT); CREATE TABLE technical_snapshot(symbol TEXT,timeframe TEXT,date TEXT,close REAL,ema13 REAL,ema50 REAL,rsidiff90 REAL,rsidiff90_trusted INTEGER,macd_hist REAL);")
   for symbol,step in [('SPY',1),('XLK',2),('ABC',4)]:
    for i in range(11):con.execute('INSERT INTO price_cache VALUES(?,?,?)',(symbol,str(today-cc.timedelta(days=11-i)),100+i*step))
   con.execute('INSERT INTO sector_cache VALUES("ABC","Technology")')
   con.execute('INSERT INTO technical_snapshot VALUES(?,?,?,?,?,?,?,?,?)',('XLK','1d',str(today-cc.timedelta(days=1)),120,110,105,10,1,1))
   con.commit();con.close()
   app=Flask(__name__);app.register_blueprint(cc.bp)
   with patch.object(cc,'connection',side_effect=lambda:sqlite3.connect(path)):
    d=app.test_client().get('/command-center/api/snapshot').get_json()
    self.assertEqual(d['watchlist'],2);self.assertEqual(next(x for x in d['sectors'] if x['symbol']=='XLK')['leaders'][0]['symbol'],'ABC');self.assertEqual(d['past_earnings'][0]['event_date'],old);self.assertEqual(d['upcoming_earnings'][0]['event_date'],future)
    self.assertEqual(app.test_client().get('/command-center/api/snapshot?watchlist=1').get_json()['watchlist'],1)
    self.assertEqual(app.test_client().get('/command-center/api/snapshot?watchlist=999').get_json()['watchlist'],2)
 def test_template_and_javascript(self):
  from jinja2 import Environment,FileSystemLoader
  template=Environment(loader=FileSystemLoader(ROOT/'templates')).get_template('command_center.html')
  for embedded in ('','1'):
   html=template.render(request=types.SimpleNamespace(args={'embedded':embedded}))
   self.assertIn('pastEarnings',html);self.assertIn('drawSectorQuadrants',html)
   for script in re.findall(r'<script>(.*?)</script>',html,re.S):
    with tempfile.TemporaryDirectory() as tmp:
     p=Path(tmp)/'check.js';p.write_text(script);r=subprocess.run(['node','--check',str(p)],capture_output=True,text=True);self.assertEqual(r.returncode,0,r.stderr)
if __name__=='__main__':unittest.main(verbosity=2)
