import json,sqlite3,threading
from datetime import datetime
from .delta_flow import ET
from ..config import DB_PATH
from .positional_pipeline import analyze
LOCK=threading.Lock()
STATE={"running":False,"done":0,"total":0}

def visible(rows):
    out=[]
    for r in rows:
        if r.get("status")!="Ready":continue
        xs=[]
        for x in r.get("expiries",[]):
            if x.get("status")!="Ready":continue
            trades=[t for t in x.get("trades",[]) if t.get("pop") is not None and t["pop"]>=.65 and (t.get("rr") or 0)>=.6]
            if trades:xs.append(dict(x,trades=sorted(trades,key=lambda t:t["pop"]*t["rr"]-(1-t["pop"]),reverse=True)))
        if xs:out.append(dict(r,expiries=xs))
    return sorted(out,key=lambda r:max(t["pop"]*t["rr"]-(1-t["pop"]) for x in r["expiries"] for t in x["trades"]),reverse=True)

def concentration(rows):
    counts={}
    for r in rows:
        sector=r.get("sector") or "Unknown"
        direction="bullish" if "bullish" in r.get("state","") else "bearish" if "bearish" in r.get("state","") else "range"
        key=(sector,direction)
        counts[key]=counts.get(key,0)+1
        r["concentration_note"]=f"{sector} / {direction}: candidate {counts[key]}; not actual holdings exposure"
    return sorted(rows,key=lambda r:int(r["concentration_note"].split("candidate ")[1].split(";")[0]))

def watchlists():
    from ..scanners.watchlist_manager import _ensure_tables,_get_setting
    _ensure_tables()
    with sqlite3.connect(DB_PATH,timeout=3) as con:
        rows=con.execute("SELECT w.id,w.name,count(s.symbol) FROM watchlists w LEFT JOIN watchlist_symbols s ON s.watchlist_id=w.id GROUP BY w.id,w.name ORDER BY w.name").fetchall()
    return {"watchlists":[dict(id=i,name=n,count=c) for i,n,c in rows],"selected":_get_setting("positional_watchlist_id")}

def members(watchlist_id):
    with sqlite3.connect(DB_PATH,timeout=3) as con:
        if not con.execute("SELECT 1 FROM watchlists WHERE id=?",(watchlist_id,)).fetchone():raise ValueError("Selected watchlist no longer exists")
        symbols=[r[0] for r in con.execute("SELECT DISTINCT symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol",(watchlist_id,))]
    if not 1<=len(symbols)<=200:raise ValueError("Select a watchlist containing 1–200 symbols")
    return symbols

def select_watchlist(watchlist_id):
    return enqueue(members(watchlist_id),watchlist_id=watchlist_id)

def enqueue(symbols,replace_universe=True,watchlist_id=None):
    if not LOCK.acquire(False):return {"error":"Scan already running"}
    from .positional_learning import ensure
    try:
        with sqlite3.connect(DB_PATH,timeout=3) as con:
            ensure(con)
            if watchlist_id is not None:
                con.execute("INSERT INTO app_settings(key,value) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",("positional_watchlist_id",str(watchlist_id)))
            if replace_universe:
                con.execute("DELETE FROM positional_universe")
                con.executemany("INSERT INTO positional_universe VALUES(?)",[(s,) for s in symbols])
    except Exception:
        LOCK.release()
        raise
    STATE.update(running=True,done=0,total=len(symbols),error=None)
    try:threading.Thread(target=scan,args=(symbols,not replace_universe),daemon=True,name="positional-queue").start()
    except Exception:
        STATE["running"]=False;LOCK.release();raise
    return {"queued":len(symbols),"rows":[],"progress":dict(STATE)}

def scan(symbols,notify=False):
    try:
        cache={};rows=[]
        for symbol in symbols[:200]:
            try:rows.append(dict(analyze(symbol,cache),symbol=symbol))
            except Exception as e:rows.append(dict(symbol=symbol,status="Unavailable",qualification=str(e)))
            from .positional_learning import record
            with sqlite3.connect(DB_PATH,timeout=3) as con:
                record(con,datetime.now(ET).isoformat(),rows[-1])
            STATE["done"]+=1
        stamp=datetime.now(ET).isoformat()
        with sqlite3.connect(DB_PATH,timeout=3) as con:
            con.execute("CREATE TABLE IF NOT EXISTS positional_research_runs (captured TEXT PRIMARY KEY,payload TEXT NOT NULL)")
            con.execute("INSERT INTO positional_research_runs VALUES(?,?)",(stamp,json.dumps(rows,default=str,allow_nan=False)))
        if notify:
            from .positional_alerts import publish
            publish(concentration(visible(rows)))
        return dict(captured=stamp,rows=rows)
    except Exception as e:STATE["error"]=str(e)
    finally:
        STATE["running"]=False
        LOCK.release()

def scheduled_scan():
    from .positional_learning import ensure
    import pandas_market_calendars as mcal
    day=datetime.now(ET).date()
    if mcal.get_calendar("NYSE").schedule(start_date=day,end_date=day).empty:return
    if LOCK.locked():return
    from ..scanners.watchlist_manager import _get_setting
    selected=_get_setting("positional_watchlist_id")
    if not selected:return
    current=members(int(selected))
    with sqlite3.connect(DB_PATH,timeout=3) as con:
        ensure(con)
        con.execute("DELETE FROM positional_universe WHERE symbol NOT IN ("+",".join("?" for _ in current)+")",current)
        con.executemany("INSERT OR IGNORE INTO positional_universe VALUES(?)",[(s,) for s in current])
        now=datetime.now(ET)
        symbols=[]
        for symbol,state,stamp in con.execute("SELECT u.symbol,l.state,l.captured FROM positional_universe u LEFT JOIN positional_lifecycle l ON l.symbol=u.symbol ORDER BY CASE l.state WHEN 'Ready' THEN 0 WHEN 'Watch' THEN 1 ELSE 2 END,l.captured"):
            interval={"Ready":30,"Watch":60,"Unavailable":60}.get(state,1440)
            if not stamp or now.hour==8 or (now-datetime.fromisoformat(stamp)).total_seconds()>=interval*60: symbols.append(symbol)
    if symbols:enqueue(symbols,replace_universe=False)

def latest():
    with sqlite3.connect(DB_PATH,timeout=3) as con:
        if not con.execute("SELECT 1 FROM sqlite_master WHERE name='positional_research_runs'").fetchone():return {"rows":[],"progress":dict(STATE)}
        r=con.execute("SELECT captured,payload FROM positional_research_runs ORDER BY captured DESC LIMIT 1").fetchone()
        saved=con.execute("SELECT l.payload FROM positional_lifecycle l JOIN positional_universe u ON u.symbol=l.symbol").fetchall()
        universe=[x[0] for x in con.execute("SELECT symbol FROM positional_universe ORDER BY symbol")]
    from collections import Counter
    all_rows=[json.loads(x[0]) for x in saved]
    reasons=Counter()
    for x in all_rows:
        if x.get("status")!="Ready":
            reasons.update({str(e.get("reason") or "Unqualified") for e in x.get("expiries",[])} or {str(x.get("qualification") or x.get("state") or x.get("status"))})
    qualified=concentration(visible(all_rows))
    return dict(captured=r[0],rows=qualified,universe=universe,progress=dict(STATE),diagnostics={"scanned":len(all_rows),"qualified":len(qualified),"states":dict(Counter(x.get("status","Unknown") for x in all_rows)),"reasons":dict(reasons)}) if r else {"rows":[],"progress":dict(STATE)}

PAGE=r"""<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Positional Intelligence</title><style>
body{background:#0b1220;color:#e2e8f0;font:14px system-ui;margin:24px}main{max-width:1400px;margin:auto}section{background:#111c2e;border:1px solid #29384f;border-radius:12px;padding:16px;margin:12px 0}input,button{padding:10px;border-radius:6px;border:1px solid #475569;background:#172554;color:white}input{width:min(600px,90%)}table{width:100%;border-collapse:collapse}td,th{text-align:left;padding:8px;border-bottom:1px solid #29384f}small,p{color:#94a3b8}a{color:#93c5fd}.scroll{overflow:auto}
</style><main><a href="/">OptionsDSS</a> · <a href="/premarket-plan/autopilot#intelligence-lab">Intelligence Lab</a><h1>Positional Intelligence</h1><p>Income · Expansion · Saved data only · Qualified opportunities only; rejected candidates retained internally</p><section><select id="watchlist" aria-label="Watchlist" style="padding:10px;background:#172554;color:white"></select><button id="run">Run analysis</button><p id="status">Loading saved run…</p></section><section><h2>Scan summary</h2><p id="summary"></p><details><summary>Qualification diagnostics</summary><div id="reasons"></div></details></section><div id="results"></div></main><script>
const $=x=>document.getElementById(x);function el(t,s){const e=document.createElement(t);e.textContent=s??'—';return e}function show(d){$('status').textContent=d.error||('Saved run: '+(d.captured||'none'));if(d.error)return;const p=d.progress||{};if(p.running){$('status').textContent='Analyzing '+p.done+' / '+p.total;$('run').disabled=true;return}$('run').disabled=false;if(p.error)$('status').textContent=p.error;const diag=d.diagnostics||{};$('summary').textContent='Scanned: '+(diag.scanned??'—')+' | Qualified: '+(diag.qualified??'—')+' | '+Object.entries(diag.states||{}).map(([k,v])=>k+': '+v).join(' · ');$('reasons').replaceChildren();for(const [k,v] of Object.entries(diag.reasons||{}).sort((a,b)=>b[1]-a[1]))$('reasons').append(el('p',k+' — '+v+' symbols'));$('results').replaceChildren();if(!(d.rows||[]).length)$('results').append(el('p','No qualified opportunities in the latest completed run.'));for(const r of d.rows||[]){const c=el('section','');c.append(el('h2',r.symbol+' · '+(r.state||r.status)),el('p',r.qualification||''),el('p',r.concentration_note||''),el('p','Sector: '+(r.sector||'unknown')+' | Price: '+(r.features?.spot??'—')+' | Strategies: '+(r.strategies||[]).join(', ')));for(const x of r.expiries||[]){c.append(el('h3',x.expiry),el('p',x.reason));const t=el('table',''),h=t.insertRow();for(const k of ['Strategy','Short','Long','Credit/debit','Max loss','Modeled POP','R:R / scenario R:R'])h.append(el('th',k));for(const v of x.trades||[]){const tr=t.insertRow();for(const k of [v.strategy,v.short,v.long,v.credit??v.debit,v.max_loss,v.pop==null?'—':(100*v.pop).toFixed(1)+'%',(v.rr??v.scenario_rr)?.toFixed(2)])tr.append(el('td',k))}c.append(t)}$('results').append(c)}}async function load(){try{show(await(await fetch('/premarket-plan/api/positional')).json())}catch(e){$('status').textContent=e.message}}$('run').onclick=async()=>{$('run').disabled=true;$('status').textContent='Analyzing saved data…';try{show(await(await fetch('/premarket-plan/api/positional',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({watchlist_id:Number($('watchlist').value)})})).json())}catch(e){$('status').textContent=e.message}finally{$('run').disabled=false}};async function loadWatchlists(){try{const d=await(await fetch('/premarket-plan/api/positional/watchlists')).json();const sel=$('watchlist');sel.replaceChildren();for(const w of d.watchlists||[]){const o=el('option',w.name+' ('+w.count+')');o.value=w.id;o.disabled=w.count<1||w.count>200;sel.append(o)}if(d.selected)sel.value=d.selected;}catch(e){$('status').textContent=e.message}}loadWatchlists();load();setInterval(load,5000);
</script>"""
