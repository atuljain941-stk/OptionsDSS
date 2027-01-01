"""Explicit saved monitors, bounded scans, durable paper lifecycle and Telegram."""
from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED
from contextlib import closing
from contextvars import copy_context
from copy import deepcopy
import hashlib
import json
import sqlite3
from time import monotonic
import uuid
import pandas as pd
from . import engine, data
from ..market_clock import market_now
from .. import alert_source_policy

_pool=ThreadPoolExecutor(max_workers=4,thread_name_prefix='pa10')


def connection():
    from ...config import DB_PATH
    c=sqlite3.connect(DB_PATH,timeout=10);c.row_factory=sqlite3.Row;c.execute('PRAGMA busy_timeout=10000');return c


def install():
    from ..alert_outbox import _ensure_table
    _ensure_table()
    with closing(connection()) as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS pa10_rows(source_id INTEGER,symbol TEXT,body TEXT,PRIMARY KEY(source_id,symbol));
        CREATE TABLE IF NOT EXISTS pa10_events(event_id TEXT PRIMARY KEY,source_id INTEGER,symbol TEXT,stage TEXT,day TEXT,bar TEXT,body TEXT,outbox INTEGER,created TEXT);
        CREATE INDEX IF NOT EXISTS pa10_event_source ON pa10_events(source_id,day);
        CREATE TABLE IF NOT EXISTS pa10_runtime(source_id INTEGER PRIMARY KEY,cursor INTEGER DEFAULT 0,lease REAL DEFAULT 0,owner TEXT,result TEXT);''');c.commit()


def notifier():
    from ...scanners import signal_notifier
    return signal_notifier


def policy(src,cfg):
    logical={k:v for k,v in cfg.items() if k not in ('telegram','setup_alerts','refresh_gex')}
    if 11 not in cfg['setups']:logical.pop('level_lookback_days',None)
    return hashlib.sha256(json.dumps([engine.VERSION,src.get('watchlist_id') or '',logical],sort_keys=True).encode()).hexdigest()


def symbols(src,cfg):
    if src.get('watchlist_id'):
        with closing(connection()) as c:names=[r[0] for r in c.execute('SELECT DISTINCT symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol',(int(src['watchlist_id']),))]
        names=engine.config(dict(cfg,symbols=names))['symbols']
    else:names=cfg['symbols']
    if not names:raise ValueError('Choose a populated watchlist or symbols')
    return names


def source(sid=None):
    sn=notifier()
    if sid in (0,'0','new'):return None
    src=sn.get_source(int(sid)) if sid else next((s for s in sn.list_sources() if s['kind']=='pa10'),None)
    if sid and (not src or src['kind']!='pa10'):raise ValueError('Price Action 10 monitor not found')
    return src


def view(sid=None):
    install();src=source(sid);sn=notifier();key=(src or {}).get('id',0)
    with closing(connection()) as c:
        watches=[dict(r) for r in c.execute('SELECT id,name FROM watchlists ORDER BY name')]
        rows=[json.loads(r[0]) for r in c.execute('SELECT body FROM pa10_rows WHERE source_id=? ORDER BY symbol',(key,))]
        events=[dict(r) for r in c.execute('SELECT e.*,o.status AS delivery,o.error FROM pa10_events e LEFT JOIN alert_outbox o ON o.id=e.outbox WHERE e.source_id=? ORDER BY e.created DESC,e.rowid DESC LIMIT 150',(key,))]
        run=c.execute('SELECT result FROM pa10_runtime WHERE source_id=?',(key,)).fetchone()
    for e in events:e['details']=json.loads(e.pop('body'));e['delivery']=e['delivery'] or 'screen_only'
    return dict(source=src,config=engine.config(json.loads(src['query_text'])) if src else engine.config(),
        monitors=[dict(id=s['id'],label=s['label']) for s in sn.list_sources() if s['kind']=='pa10'],watchlists=watches,rows=rows,events=events,
        runtime=json.loads(run[0]) if run and run[0] else {},notifier_enabled=bool(sn.get_config().get('enabled')),
        setups=engine.NAMES,telegram_connected=__import__('importlib').import_module('..telegram_alerts',__package__).telegram_configured())


def save(body):
    if not isinstance(body,dict):raise ValueError('Expected monitor settings')
    cfg=engine.config(body.get('config'));watch=str(body.get('watchlist_id') or '');old=source(body['source_id']) if body.get('source_id') else None
    if type(body.get('enabled',False)) is not bool:raise ValueError('Invalid monitor switch')
    symbols(dict(watchlist_id=watch),cfg);label=str(body.get('label') or 'Price Action 10 · '+cfg['timeframe']).strip()
    if not 1<=len(label)<=100:raise ValueError('Use a monitor name of 1–100 characters')
    if old:
        validate_update(old,dict(watchlist_id=watch,query_text=json.dumps(cfg)))
    shared=old or {}
    payload=dict(kind='pa10',label=label,enabled=body.get('enabled',False),
        interval_sec=shared.get('interval_sec',60),schedule_kind=shared.get('schedule_kind','interval'),schedule_times=shared.get('schedule_times',[]),
        watchlist_id=watch,query_text=json.dumps(cfg),refresh_before_run=shared.get('refresh_before_run',1),run_session=shared.get('run_session','always'),candle_session=cfg['session'])
    result=notifier().update_source(old['id'],payload) if old else notifier().create_source(payload)
    return view(result['id'])


def validate_update(old,payload):
    if not {'query_text','watchlist_id','candle_session'}.intersection(payload):return
    cfg=engine.config(json.loads(payload.get('query_text',old['query_text'])))
    proposed=dict(old,**payload)
    if policy(old,engine.config(json.loads(old['query_text'])))!=policy(proposed,cfg):
        install()
        with closing(connection()) as c:rows=[json.loads(r[0]) for r in c.execute('SELECT body FROM pa10_rows WHERE source_id=?',(old['id'],))]
        if any((r.get('plan') or {}).get('status') in ('Pending','Active') for r in rows):raise ValueError('This monitor has pending/active paper plans. Create a new monitor to change trading rules; retain this one for exits.')


def normalize_payload(payload,existing=None):
    """Keep native scanner settings and the shared Notifier session in sync."""
    if existing and not {'query_text','watchlist_id','candle_session'}.intersection(payload):return dict(payload)
    out=dict(payload);base=existing or {}
    cfg=engine.config(json.loads(out.get('query_text',base.get('query_text','{}')) or '{}'))
    cfg['session']=out.get('candle_session',cfg['session'])
    cfg=engine.config(cfg)
    symbols(dict(watchlist_id=out.get('watchlist_id',base.get('watchlist_id',''))),cfg)
    out.update(query_text=json.dumps(cfg),candle_session=cfg['session'])
    if existing:validate_update(existing,out)
    return out


def message(symbol,e):
    at=pd.Timestamp(e['event_time']).tz_convert('America/New_York').strftime('%Y-%m-%d %H:%M ET')
    text=f"Price Action 10 · {e['stage']} · {symbol} · {e['name']} · {e['side'].upper()} · {e['timeframe']}\n{at}\n"
    text+=f"Trigger {e['entry']:.4f} | Structural stop {e['stop']:.4f}\nT1 {e['target1']:.4f} (50%) | T2 {e['target2']:.4f} | Planned blended {e['blended_rr']:.2f}R\n"
    if e.get('fill') is not None:text+=f"Observed paper entry {e['fill']:.4f} | "
    if e.get('exit_price') is not None:text+=f"Paper exit {e['exit_price']:.4f} | cumulative {e['realized_r']:.2f}R\n"
    text+=f"{e.get('exit_reason') or e['reason']}\nPrice regime: {e['regime']} | GEX: {e['gamma']['regime']} / {e['gamma_fit']}\n"
    text+=f"Risk budget {e.get('risk_pct',0):.2f}% | "+(f"{e['units']} underlying reference shares" if e.get('units') else 'Size manually; no option/contract quantity inferred')
    if e.get('ambiguous'):text+='\nAmbiguous intrabar order: conservative stop-first outcome.'
    return text+'\nCompleted-bar paper observation; underlying levels, no orders or option P&L.'


def persist(src,cfg,symbol,row,previous,now,member=True):
    from ..alert_outbox import enqueue_in_transaction
    sn=notifier();master=sn.get_config();live=sn.get_source(src['id'])
    if not live or live['kind']!='pa10' or not live.get('enabled') or not master.get('enabled') or policy(live,engine.config(json.loads(live['query_text'])))!=row['policy']:return 0
    gate=sn._apply_ai_gate(symbol,'SCAN','BULLISH' if (row.get('plan') or {}).get('side')=='bull' else 'BEARISH') if cfg['telegram'] and any(e['stage'] in ('Setup','Entry') for e in row['events']) and master.get('ai_gate_enabled') else dict(allow=True)
    queued=0;sid=src['id'];day=str(pd.Timestamp(now).tz_convert('America/New_York').date())
    with closing(connection()) as c:
        c.execute('BEGIN IMMEDIATE')
        existing=c.execute('SELECT body FROM pa10_rows WHERE source_id=? AND symbol=?',(sid,symbol)).fetchone()
        current=json.loads(existing[0]) if existing else {}
        if (current.get('bar_close'),current.get('policy'))!=(previous.get('bar_close'),previous.get('policy')):return 0
        # Reserve risk for pending and active plans; closed plans are paper-only.
        plan=row.get('plan') or {};new_setup=any(e['stage']=='Setup' for e in row['events'])
        if new_setup:
            positions=[json.loads(r[0]).get('plan') or {} for r in c.execute('SELECT body FROM pa10_rows WHERE source_id=? AND symbol<>?',(sid,symbol))]
            exposure=sum(float(p.get('risk_pct',cfg['risk_pct'])) for p in positions if p.get('status') in ('Pending','Active'))
            realized=sum(float(json.loads(r[0]).get('realized_r') or 0) for r in c.execute("SELECT body FROM pa10_events WHERE source_id=? AND day=? AND stage='Exit'",(sid,day)))
            # Include an exit observed immediately before a replacement signal.
            realized+=sum(float(e.get('realized_r') or 0) for e in row['events'] if e['stage']=='Exit' and str(pd.Timestamp(e['event_time']).tz_convert('America/New_York').date())==day)
            if not member or exposure+cfg['risk_pct']>cfg['portfolio_risk_pct']+1e-9 or realized<=-cfg['daily_loss_r']:
                row['events']=[e for e in row['events'] if e['stage']!='Setup'];row['plan']=None
                row['risk_note']='New paper plan withheld: universe, aggregate-risk cap or daily paper-loss limit'
        for e in row['events']:
            e['risk_pct']=e.get('risk_pct',cfg['risk_pct'])
            identity=[sid,symbol,row['policy'],e['id'],e['stage'],e['event_time']]
            eid=hashlib.sha256(json.dumps(identity).encode()).hexdigest();event_day=str(pd.Timestamp(e['event_time']).tz_convert('America/New_York').date())
            inserted=c.execute('INSERT OR IGNORE INTO pa10_events VALUES(?,?,?,?,?,?,?,?,?)',(eid,sid,symbol,e['stage'],event_day,e['event_time'],json.dumps(e,allow_nan=False),None,now.isoformat())).rowcount
            ttl=min(1800, max(300,data.candles.MINUTES[cfg['timeframe']]*60));expires=pd.Timestamp(e['event_time']).timestamp()+ttl
            publish=e['stage'] not in ('Setup','Cancelled') or cfg['setup_alerts']
            allowed=gate['allow'] if e['stage'] in ('Setup','Entry') else True
            if inserted and publish and cfg['telegram'] and master.get('enabled') and allowed and now.timestamp()<expires:
                payload=dict(source_id=sid,event_id=eid,symbol=symbol,policy=row['policy'],stage=e['stage'],expires=expires,telegram=cfg['telegram'],ai_gate_enabled=bool(master.get('ai_gate_enabled')))
                oid=enqueue_in_transaction(c,message(symbol,e),'pa10',payload)
                c.execute('UPDATE pa10_events SET outbox=? WHERE event_id=?',(oid,eid));queued+=1
        if row.get('plan'):row['plan']['risk_pct']=row['plan'].get('risk_pct',cfg['risk_pct'])
        c.execute('INSERT OR REPLACE INTO pa10_rows VALUES(?,?,?)',(sid,symbol,json.dumps(row,allow_nan=False)));c.commit()
    return queued


def delivery_allowed(payload):
    sn=notifier();src=sn.get_source(int(payload['source_id']));master=sn.get_config()
    if not src or src['kind']!='pa10' or not src.get('enabled') or not master.get('enabled'):return False
    if payload['stage'] in ('Setup','Entry') and bool(master.get('ai_gate_enabled'))!=bool(payload.get('ai_gate_enabled')):return False
    cfg=engine.config(json.loads(src['query_text']))
    if not cfg['telegram'] or policy(src,cfg)!=payload['policy'] or market_now().timestamp()>=payload['expires']:return False
    from ..alert_source_policy import session_open
    if not session_open(src,market_now()):return False
    with closing(connection()) as c:
        event=c.execute('SELECT body FROM pa10_events WHERE event_id=?',(payload['event_id'],)).fetchone()
        r=c.execute('SELECT body FROM pa10_rows WHERE source_id=? AND symbol=?',(src['id'],payload['symbol'])).fetchone()
    if not event or not r:return False
    current=json.loads(r[0]);e=json.loads(event[0]);p=current.get('plan') or {}
    if current.get('data_error') and e['stage'] in ('Setup','Entry'):return False
    if e['stage']=='Setup':return p.get('id')==e['id'] and p.get('status')=='Pending' and payload['symbol'] in symbols(src,cfg)
    # Entry must remain an active plan. Later scale/exit may supersede it.
    if e['stage']=='Entry':return p.get('id')==e['id'] and p.get('status')=='Active'
    return True


@alert_source_policy.scoped
def run(src,dry_run=False,scheduled=False,loader=None,clock=None,gamma_loader=None):
    cfg=engine.config(json.loads(src.get('query_text') or '{}'));sn=notifier()
    if not dry_run and (not scheduled or not src.get('enabled') or not sn.get_config().get('enabled')):return dict(ok=True,paused=True,sent=0)
    install();now=pd.Timestamp((clock or market_now)());sid=int(src.get('id') or 0);token=uuid.uuid4().hex;pol=policy(src,cfg)
    with closing(connection()) as c:
        rows={r['symbol']:json.loads(r['body']) for r in c.execute('SELECT symbol,body FROM pa10_rows WHERE source_id=?',(sid,))}
        if not dry_run:
            c.execute('INSERT OR IGNORE INTO pa10_runtime(source_id) VALUES(?)',(sid,));claimed=c.execute('UPDATE pa10_runtime SET lease=?,owner=? WHERE source_id=? AND lease<=?',(now.timestamp()+150,token,sid,now.timestamp())).rowcount;c.commit()
            if not claimed:return dict(ok=True,busy=True,sent=0)
        r=c.execute('SELECT cursor FROM pa10_runtime WHERE source_id=?',(sid,)).fetchone();cursor=r[0] if r else 0
    result=dict(ok=True,preview=dry_run,rows=[],errors=[],scanned=0,cached=0,queued=0,sent=0)
    consumed=0;pending={}
    try:
        members=set(symbols(src,cfg));names=sorted(members|{s for s,r in rows.items() if (r.get('plan') or {}).get('status') in ('Pending','Active')})
        ordered=names[cursor%len(names):]+names[:cursor%len(names)];load=loader or data.load;start=monotonic();index=0
        def evaluate(symbol):
            prior=rows.get(symbol,{})
            expected=data.expected(symbol,cfg,now)
            if expected is None:raise ValueError('No completed exchange candle')
            if not dry_run and prior.get('policy')==pol and prior.get('bar_close')==pd.Timestamp(expected).isoformat() and not prior.get('data_error'):return dict(prior,_cached=True)
            frames={}
            def frame(tf):
                if tf not in frames:frames[tf]=load(symbol,cfg,now,tf,volume=bool((cfg['volume_ratio'] or 11 in cfg['setups']) and tf==cfg['timeframe']),cache_only=not src.get('refresh_before_run',True))
                return frames[tf]
            bars=frame(cfg['timeframe'])
            if bars.index[-1]!=expected:raise ValueError('Latest completed candle is stale')
            context_errors=[]
            try:ext=data.external(symbol,cfg,now,frame)
            except Exception as exc:
                ext={};context_errors.append('Magnet context unavailable: '+str(exc)[:120])
            patterns,precontext=engine.detect(bars,cfg,ext)
            if cfg['setups']==[11] and 'unavailable' in precontext.get('strong_candle',{}).get('state','').lower():
                context_errors.append(precontext['strong_candle']['state'])
            gex_cfg=cfg if src.get('refresh_before_run',True) else dict(cfg,refresh_gex=False)
            try:gamma=(gamma_loader or data.gamma)(symbol,float(bars.Close.iloc[-1]),gex_cfg,now) if patterns else engine.gamma_read(None,now,cfg)
            except Exception as exc:gamma=dict(engine.gamma_read(None,now,cfg),note='GEX unavailable: '+type(exc).__name__)
            htf=None
            if patterns and cfg['htf']!='off':
                try:htf=engine.stats(frame(cfg['htf']))['regime']
                except Exception as exc:context_errors.append('Higher timeframe unavailable: '+str(exc)[:120])
            volume=None
            if cfg['volume_ratio'] and 'Volume' in bars:
                history=bars.Volume.iloc[-21:-1]
                if history.notna().all() and len(history)==20 and history.mean()>0 and pd.notna(bars.Volume.iloc[-1]):volume=float(bars.Volume.iloc[-1]/history.mean())
            baseline=not prior or prior.get('policy')!=pol
            changed=not prior.get('bar_close') or pd.Timestamp(prior['bar_close'])<bars.index[-1]
            row=engine.analyze(bars,cfg,prior if not baseline else None,gamma,htf,ext,volume,can_arm=not dry_run and not baseline and changed and symbol in members and not context_errors)
            if context_errors:
                for match in row['matches']:match['status']='Blocked';match['blocked'].extend(context_errors)
                row['risk_note']='New setups withheld: '+'; '.join(context_errors)
            row.update(symbol=symbol,policy=pol,baseline=baseline,checked_at=now.isoformat(),gamma=gamma,external=ext,data_error=None,context_errors=context_errors)
            if symbol.startswith('/'):
                if row.get('plan'):row['plan']['units']=None
                for e in row['events']:e['units']=None
            return row
        def submit_one():
            nonlocal index
            if index<len(ordered) and index<40 and monotonic()-start<40:
                symbol=ordered[index];index+=1;pending[_pool.submit(copy_context().run,evaluate,symbol)]=symbol
        for _ in range(min(4,len(ordered))):submit_one()
        while pending:
            done,_=wait(pending,timeout=max(.01,45-(monotonic()-start)),return_when=FIRST_COMPLETED)
            if not done:break
            for future in done:
                symbol=pending.pop(future);consumed+=1;prior=rows.get(symbol,{})
                try:
                    row=future.result();cached=row.pop('_cached',False)
                    result['cached']+=cached;result['rows'].append(row);result['scanned']+=1
                    if row.get('data_error'):result['errors'].append(dict(symbol=symbol,error=row['data_error']))
                    if row.get('context_errors'):result['errors'].append(dict(symbol=symbol,error='; '.join(row['context_errors'])))
                    if not dry_run and not cached:result['queued']+=persist(src,cfg,symbol,row,prior,now,symbol in members)
                except Exception as exc:
                    error=dict(symbol=symbol,error=str(exc)[:300]);result['errors'].append(error)
                    if not dry_run:
                        failed=dict(prior,symbol=symbol,data_error=error['error'],checked_at=now.isoformat())
                        with closing(connection()) as c:
                            with c:c.execute('INSERT OR REPLACE INTO pa10_rows VALUES(?,?,?)',(sid,symbol,json.dumps(failed)))
                submit_one()
        for future,symbol in pending.items():
            future.cancel();result['errors'].append(dict(symbol=symbol,error='Bounded scan budget exceeded; retry on next pass'))
        result.update(total=len(names),coverage_partial=consumed<len(names),partial=bool(result['errors']),candidates=sum(len(r['matches']) for r in result['rows']),checked_at=now.isoformat(),cursor=(cursor+consumed)%len(names))
        return result
    except Exception as exc:
        result.update(ok=False,error=str(exc)[:300],checked_at=now.isoformat())
        raise
    finally:
        if not dry_run:
            with closing(connection()) as c:
                with c:c.execute('UPDATE pa10_runtime SET cursor=?,lease=0,result=? WHERE source_id=? AND owner=?',(cursor+consumed,json.dumps({k:v for k,v in result.items() if k!='rows'}),sid,token))

