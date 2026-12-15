import json,sqlite3,threading
from datetime import datetime
from .delta_flow import ET
from ..config import DB_PATH
from .positional_pipeline import analyze
LOCK=threading.Lock()

def scan(symbols):
    if not LOCK.acquire(False):return {"error":"Scan already running"}
    try:
        cache={};rows=[]
        for symbol in symbols[:30]:
            try:rows.append(dict(analyze(symbol,cache),symbol=symbol))
            except Exception as e:rows.append(dict(symbol=symbol,status="Unavailable",qualification=str(e)))
        stamp=datetime.now(ET).isoformat()
        with sqlite3.connect(DB_PATH,timeout=3) as con:
            con.execute("CREATE TABLE IF NOT EXISTS positional_research_runs (captured TEXT PRIMARY KEY,payload TEXT NOT NULL)")
            con.execute("INSERT INTO positional_research_runs VALUES(?,?)",(stamp,json.dumps(rows,default=str,allow_nan=False)))
        return dict(captured=stamp,rows=rows)
    finally:LOCK.release()

def latest():
    with sqlite3.connect(DB_PATH,timeout=3) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='positional_research_runs'").fetchone():return {"rows":[]}
        r=con.execute("SELECT captured,payload FROM positional_research_runs ORDER BY captured DESC LIMIT 1").fetchone()
    return dict(captured=r[0],rows=json.loads(r[1])) if r else {"rows":[]}

PAGE=r"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Positional Intelligence</title><style>
body{background:#0b1220;color:#e2e8f0;font:14px system-ui;margin:24px}main{max-width:1400px;margin:auto}section{background:#111c2e;border:1px solid #29384f;border-radius:12px;padding:16px;margin:12px 0}input,button{padding:10px;border-radius:6px;border:1px solid #475569;background:#172554;color:white}input{width:min(600px,90%)}table{width:100%;border-collapse:collapse}td,th{text-align:left;padding:8px;border-bottom:1px solid #29384f}small,p{color:#94a3b8}a{color:#93c5fd}.scroll{overflow:auto}
</style><main><a href="/">OptionsDSS</a><h1>Positional Intelligence</h1><p>Income · Expansion · Saved data only · Research candidates, not qualified trades</p><section><input id="symbols" value="SPY,QQQ,IWM" aria-label="Symbols"><button id="run">Run analysis</button><p id="status">Loading saved run…</p></section><div id="results"></div></main><script>
const $=x=>document.getElementById(x);function el(t,s){const e=document.createElement(t);e.textContent=s??'—';return e}function show(d){$('status').textContent=d.error||('Saved run: '+(d.captured||'none'));if(d.error)return;$('results').replaceChildren();for(const r of d.rows||[]){const c=el('section','');c.append(el('h2',r.symbol+' · '+(r.state||r.status)),el('p',r.qualification||''),el('p','Sector: '+(r.sector||'unknown')+' | Price: '+(r.features?.spot??'—')+' | Strategies: '+(r.strategies||[]).join(', ')));for(const x of r.expiries||[]){c.append(el('h3',x.expiry),el('p',x.reason));const t=el('table',''),h=t.insertRow();for(const k of ['Strategy','Short','Long','Credit/debit','Max loss','Modeled POP','R:R / scenario R:R'])h.append(el('th',k));for(const v of x.trades||[]){const tr=t.insertRow();for(const k of [v.strategy,v.short,v.long,v.credit??v.debit,v.max_loss,v.pop==null?'—':(100*v.pop).toFixed(1)+'%',(v.rr??v.scenario_rr)?.toFixed(2)])tr.append(el('td',k))}c.append(t)}$('results').append(c)}}async function load(){try{show(await(await fetch('/premarket-plan/api/positional')).json())}catch(e){$('status').textContent=e.message}}$('run').onclick=async()=>{$('run').disabled=true;$('status').textContent='Analyzing saved data…';try{show(await(await fetch('/premarket-plan/api/positional',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({symbols:$('symbols').value.split(',')})})).json())}catch(e){$('status').textContent=e.message}finally{$('run').disabled=false}};load();
</script>"""
