"""Manually requested, persisted historical wall studies; no scheduled work."""
import json,threading,uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from flask import Blueprint,jsonify,request,render_template
from ..services.market_clock import market_now
from ..services.oi_reliability.engine import run
bp=Blueprint('oi_reliability',__name__,url_prefix='/oi-reliability')
_pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='oi-research')
_gate=threading.Lock();_active=set()

def write():
 from ..db import _connect
 return _connect()

def read():
 from ..services.market_data_access import connection
 return connection()

def migrate():
 from ..db import _db_write_lock
 with _db_write_lock,closing(write()) as con:
  con.execute('CREATE TABLE IF NOT EXISTS oi_wall_research_runs(id TEXT PRIMARY KEY,created_at TEXT,status TEXT,settings_json TEXT,result_json TEXT,error TEXT)')
  con.commit()

@bp.get('/')
def page():return render_template('oi_reliability.html')

@bp.get('/api/context')
def context():
 from datetime import timedelta
 with closing(read()) as con:
  lists=[dict(id=r[0],name=r[1],is_default=bool(r[2])) for r in con.execute('SELECT id,name,is_default FROM watchlists ORDER BY name')]
  wid=request.args.get('watchlist',type=int)
  if wid not in {x['id'] for x in lists}:wid=next((x['id'] for x in lists if x['is_default']),lists[0]['id'] if lists else None)
  symbols=[r[0] for r in con.execute('SELECT DISTINCT symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol',(wid,))]
 now=market_now().date();start=now-timedelta(days=182);start-=timedelta(days=start.weekday())
 return jsonify(watchlists=lists,watchlist=wid,symbols=symbols,start=str(start),end=str(now))

def save_state(ident,status,result=None,error=None):
 from ..db import _db_write_lock
 with _db_write_lock,closing(write()) as con:
  con.execute('UPDATE oi_wall_research_runs SET status=?,result_json=?,error=? WHERE id=?',(status,json.dumps(result,allow_nan=False) if result is not None else None,error,ident));con.commit()

def work(ident,settings):
 try:
  save_state(ident,'running')
  with closing(read()) as con:
   con.execute('BEGIN')  # consistent read snapshot; never hold a write lock while computing
   result=run(con,settings,market_now())
  save_state(ident,'complete',result)
 except Exception as exc:save_state(ident,'failed',error=str(exc)[:500])
 finally:_active.discard(ident);_gate.release()

@bp.post('/api/runs')
def create():
 data=request.get_json(silent=True) or {}
 try:
  from datetime import date,time
  start=date.fromisoformat(data['start']);end=date.fromisoformat(data['end']);symbols=data['symbols']
  if not isinstance(symbols,list) or not 1<=len(symbols)<=50 or any(not isinstance(s,str) or not s.strip() or len(s)>24 for s in symbols):raise ValueError('Provide 1–50 symbols')
  if start>end or (end-start).days>731:raise ValueError('Range must be ordered and at most two years')
  if (((end-start).days//7)+1)*len(symbols)>1000:raise ValueError('Limit each study to 1,000 symbol/weeks; reduce symbols or duration')
  cutoff=data.get('cutoff','09:25');parsed=time.fromisoformat(cutoff)
  if not time(4)<=parsed<=time(9,30):raise ValueError('Cutoff must be 04:00–09:30 ET')
  age=int(data.get('max_age',96))
  if not 1<=age<=120:raise ValueError('Maximum snapshot age is 1–120 hours')
  settings=dict(start=str(start),end=str(end),symbols=symbols,cutoff=cutoff,max_age=age,legacy=False)
 except (ValueError,KeyError,TypeError) as exc:return jsonify(error=str(exc)),400
 if not _gate.acquire(False):return jsonify(error='A study is already running. Wait for it to finish.'),409
 ident=uuid.uuid4().hex
 try:
  migrate()
  from ..db import _db_write_lock
  with _db_write_lock,closing(write()) as con:
   con.execute('INSERT INTO oi_wall_research_runs VALUES(?,?,?,?,?,?)',(ident,market_now().isoformat(),'queued',json.dumps(settings),None,None));con.commit()
  _active.add(ident);_pool.submit(work,ident,settings)
 except Exception:
  _active.discard(ident);_gate.release();raise
 return jsonify(id=ident,status='queued'),202

@bp.get('/api/runs')
def history():
 migrate()
 with closing(read()) as con:
  rows=[dict(id=r[0],created_at=r[1],status=('interrupted' if r[2] in ('queued','running') and r[0] not in _active else r[2])) for r in con.execute('SELECT id,created_at,status FROM oi_wall_research_runs ORDER BY created_at DESC LIMIT 50')]
 return jsonify(runs=rows)

@bp.get('/api/runs/<ident>')
def result(ident):
 migrate()
 with closing(read()) as con:r=con.execute('SELECT status,settings_json,result_json,error FROM oi_wall_research_runs WHERE id=?',(ident,)).fetchone()
 if not r:return jsonify(error='Run not found'),404
 status='interrupted' if r[0] in ('queued','running') and ident not in _active else r[0]
 return jsonify(id=ident,status=status,settings=json.loads(r[1]),result=json.loads(r[2]) if r[2] else None,error=r[3])
