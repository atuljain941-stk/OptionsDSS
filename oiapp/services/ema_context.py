"""EMA Context page service, using Signal Notifier and its durable Telegram outbox."""
from contextlib import closing
from dataclasses import asdict
from datetime import datetime
import hashlib
import json
import re
import sqlite3
import threading
from time import monotonic
import pandas as pd

from ..config import DB_PATH
from . import ema_context_engine as engine
from . import mrt_monitor_data as data
from .market_clock import market_now

_locks={};_lock=threading.Lock()


def connection():
    c=sqlite3.connect(DB_PATH,timeout=10);c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=10000')
    return c


def install():
    from .alert_outbox import _ensure_table
    _ensure_table()
    with closing(connection()) as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS ema_context_rows (
            source_id INTEGER NOT NULL,symbol TEXT NOT NULL,body TEXT NOT NULL,
            PRIMARY KEY(source_id,symbol));
        CREATE TABLE IF NOT EXISTS ema_context_events (
            event_id TEXT PRIMARY KEY,source_id INTEGER NOT NULL,symbol TEXT NOT NULL,
            bar TEXT NOT NULL,body TEXT NOT NULL,outbox INTEGER,created TEXT NOT NULL);
        CREATE INDEX IF NOT EXISTS ema_context_events_source ON ema_context_events(source_id,created);
        CREATE TABLE IF NOT EXISTS ema_context_runtime(source_id INTEGER PRIMARY KEY,cursor INTEGER NOT NULL DEFAULT 0,last_result TEXT);
        ''')
        if 'last_result' not in {r[1] for r in c.execute('PRAGMA table_info(ema_context_runtime)')}:
            c.execute('ALTER TABLE ema_context_runtime ADD COLUMN last_result TEXT')
        c.commit()


def notifier():
    from ..scanners import signal_notifier
    return signal_notifier


def normalize(symbol):
    s=str(symbol).upper().strip();root=s.lstrip('/').removesuffix('=F').removesuffix('1!').removesuffix('!')
    if root in data.ROOTS:return '/'+root
    if not re.fullmatch(r'[A-Z][A-Z0-9.\-]{0,19}',s):raise ValueError('Unsupported symbol: '+s)
    return s


def config(body):
    if not isinstance(body,dict):raise ValueError('Expected strategy settings')
    c=asdict(engine.settings(body))
    for key in ('telegram',):
        value=body.get(key,False)
        if type(value) is not bool:raise ValueError('Invalid '+key+' switch')
        c[key]=value
    symbols=body.get('symbols',['SPY','QQQ','IWM'])
    if isinstance(symbols,str):symbols=symbols.split(',')
    if not isinstance(symbols,list) or len(symbols)>60:raise ValueError('Use up to 60 symbols')
    c['symbols']=list(dict.fromkeys(normalize(s) for s in symbols if str(s).strip()))
    return c


def policy(cfg):return hashlib.sha256(json.dumps(asdict(engine.settings(cfg)),sort_keys=True).encode()).hexdigest()[:20]


def source(sid=None):
    sn=notifier()
    if sid in ('new',0,'0'):return None
    if sid is not None:
        found=sn.get_source(int(sid))
        if not found or found['kind']!='ema_context':raise ValueError('EMA Context source not found')
        return found
    return next((s for s in sn.list_sources() if s['kind']=='ema_context'),None)


def symbols_for(src,cfg):
    if src.get('watchlist_id'):
        with closing(connection()) as c:
            values=[normalize(r[0]) for r in c.execute('SELECT DISTINCT symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol',(int(src['watchlist_id']),))]
    else:values=cfg['symbols']
    if not values or len(values)>60:raise ValueError('Select a populated watchlist or 1–60 symbols; larger universes need a separate source')
    return list(dict.fromkeys(values))


def view(sid=None):
    install();src=source(sid);sn=notifier()
    monitors=[dict(id=s['id'],label=s['label']) for s in sn.list_sources() if s['kind']=='ema_context']
    with closing(connection()) as c:
        watches=[dict(r) for r in c.execute('SELECT id,name FROM watchlists ORDER BY name')]
        rows=[json.loads(r[0]) for r in c.execute('SELECT body FROM ema_context_rows WHERE source_id=? ORDER BY symbol',((src or {}).get('id',0),))]
        events=[dict(r) for r in c.execute('''SELECT e.event_id,e.symbol,e.bar,e.body,e.created,o.status,o.error,o.sent_at
            FROM ema_context_events e LEFT JOIN alert_outbox o ON e.outbox=o.id
            WHERE e.source_id=? ORDER BY e.created DESC,e.rowid DESC LIMIT 200''',((src or {}).get('id',0),))]
        runtime=c.execute('SELECT last_result FROM ema_context_runtime WHERE source_id=?',((src or {}).get('id',0),)).fetchone()
    for event in events:
        event['signal']=json.loads(event.pop('body'));event['status']=event['status'] or 'screen_only'
    if src:
        active=set(symbols_for(src,config(json.loads(src['query_text']))))
        rows=[row for row in rows if row.get('symbol') in active]
    return dict(source=src,monitors=monitors,config=config(json.loads(src['query_text'])) if src else config({}),watchlists=watches,
                rows=rows,events=events,runtime=json.loads(runtime[0]) if runtime and runtime[0] else {},notifier_enabled=bool(sn.get_config().get('enabled')),
                telegram_connected=__import__('importlib').import_module(__package__+'.telegram_alerts').telegram_configured())


def save(body):
    if not isinstance(body,dict):raise ValueError('Expected settings')
    cfg=config(body.get('config',{}));enabled=body.get('enabled',False)
    if type(enabled) is not bool:raise ValueError('Invalid monitoring switch')
    watch=body.get('watchlist_id') or ''
    src=source(body['source_id']) if body.get('source_id') else None
    symbols_for(dict(watchlist_id=watch),cfg)
    label=str(body.get('label') or 'EMA Context · '+cfg['timeframe']).strip()
    if not 1<=len(label)<=100:raise ValueError('Use a monitor name of 1–100 characters')
    payload=dict(kind='ema_context',label=label,enabled=enabled,
                 interval_sec=60,schedule_kind='interval',watchlist_id=str(watch),
                 query_text=json.dumps(cfg),refresh_before_run=1,run_session='always',candle_session=cfg['session'])
    sn=notifier()
    saved=sn.update_source(src['id'],payload) if src else sn.create_source(payload)
    return view(saved['id'])


def message(symbol,row):
    from .ema_market_context import line
    side='BULLISH' if row['side']=='bull' else 'BEARISH'
    at=pd.Timestamp(row['signal_time']).tz_convert('America/New_York').strftime('%Y-%m-%d %H:%M ET')
    level=f" | Next observed level {row['next_level']:.2f}" if row['next_level'] is not None else ''
    setup_note=f" · {row['setup_timeframe']} setup" if row.get('setup_timeframe') else ''
    return (f"{row.get('monitor','EMA Context')} · {symbol} · {side} · {row['timeframe']} close{setup_note}\n"
            f"{at} | Underlying {row['entry']:.2f}{level}\n{row['commentary']}\n{line(row)}")


def event_identity(sid,symbol,row):
    key=[sid,symbol,row.get('contract'),row['timeframe'],row['session'],row['side'],row['signal_time']]
    return hashlib.sha256(json.dumps(key).encode()).hexdigest()


def verify_grid(bars,item,tf,now):
    """Supply calendar evidence before calling an observed touch the first."""
    days=max(10,(pd.Timestamp(now).date()-bars.index[0].date()).days+10)
    cal=data.schedule(item,now,days=days,tf=tf);cut=pd.Timestamp(now)-pd.Timedelta(seconds=5)
    if tf=='1d':grid=cal.market_close.loc[cal.market_close<=cut]
    elif tf=='1w':
        grid=cal.groupby(cal.index.to_period('W-FRI')).market_close.max();grid=grid.loc[grid<=cut]
    else:grid=[right for _,right,_ in data.buckets(cal,engine.MINUTES[tf],engine.MINUTES[data.base_interval(tf)]) if right<=cut]
    bars=bars.copy();bars.attrs['expected_closes']=[pd.Timestamp(t).tz_convert('UTC').isoformat() for t in grid]
    return bars


def delivery_allowed(payload):
    sn=notifier();src=sn.get_source(int(payload['source_id']))
    master=sn.get_config()
    if not master.get('enabled') or not src or not src.get('enabled') or src.get('kind')!='ema_context':return False
    if bool(master.get('ai_gate_enabled'))!=bool(payload.get('ai_gate_enabled')):return False
    cfg=config(json.loads(src['query_text']))
    if not cfg['telegram'] or not src.get('refresh_before_run',True) or policy(cfg)!=payload['policy']:return False
    if payload['symbol'] not in symbols_for(src,cfg):return False
    if pd.Timestamp(market_now()).timestamp()>=payload['expires']:return False
    with closing(connection()) as c:
        r=c.execute('SELECT body FROM ema_context_rows WHERE source_id=? AND symbol=?',(src['id'],payload['symbol'])).fetchone()
        event=c.execute('SELECT 1 FROM ema_context_events WHERE event_id=?',(payload['event_id'],)).fetchone()
    current=json.loads(r[0]) if r else {}
    return bool(event and current.get('match') and current.get('signal_time')==payload['signal_time'] and current.get('contract')==payload['contract'])


def _persist(src,cfg,symbol,row,previous,now):
    """Atomically commit reading, event identity and outbox insertion."""
    from .alert_outbox import enqueue_in_transaction
    sid=src['id'];row['policy']=policy(cfg);row['checked_at']=now.isoformat()
    # First read/config/session/contract change establishes a baseline. Never
    # replay an old historical signal merely because a monitor was enabled.
    baseline=not previous or previous.get('policy')!=row['policy'] or previous.get('contract')!=row.get('contract')
    changed=previous.get('bar_close')!=row['bar_close'] if previous else False
    ttl=min(3600,engine.MINUTES[cfg['timeframe']]*60)
    fresh=row.get('signal_time') and 0<=(pd.Timestamp(now)-pd.Timestamp(row['signal_time'])).total_seconds()<ttl
    candidate=bool(row['match'] and changed and not baseline and fresh)
    row['baseline']=baseline
    master=notifier().get_config();gate=dict(allow=True,note=None)
    if candidate and cfg['telegram'] and master.get('enabled'):
        gate=notifier()._apply_ai_gate(symbol,'SCAN','BULLISH' if row['side']=='bull' else 'BEARISH')
        row['alert_note']=gate.get('note') or ('AI risk gate blocked delivery' if not gate['allow'] else '')
    queued=False
    with closing(connection()) as c:
        with c:
            c.execute('INSERT OR REPLACE INTO ema_context_rows VALUES (?,?,?)',(sid,symbol,json.dumps(row,allow_nan=False)))
            if candidate:
                ident=event_identity(sid,symbol,row)
                inserted=c.execute('INSERT OR IGNORE INTO ema_context_events VALUES (?,?,?,?,?,?,?)',
                    (ident,sid,symbol,row['signal_time'],json.dumps(row,allow_nan=False),None,now.isoformat())).rowcount
                if inserted and cfg['telegram'] and master.get('enabled') and gate['allow']:
                    payload=dict(source_id=sid,symbol=symbol,event_id=ident,signal_time=row['signal_time'],contract=row['contract'],policy=row['policy'],
                                 expires=pd.Timestamp(row['signal_time']).timestamp()+ttl,ai_gate_enabled=bool(master.get('ai_gate_enabled')))
                    outbox=enqueue_in_transaction(c,message(symbol,row),'ema_context',payload)
                    c.execute('UPDATE ema_context_events SET outbox=? WHERE event_id=?',(outbox,ident));queued=True
    return queued


def run(src,dry_run=False,scheduled=False,loader=None,clock=None):
    cfg=config(json.loads(src.get('query_text') or '{}'));c=engine.settings(cfg)
    if not dry_run and (not scheduled or not src.get('enabled') or not notifier().get_config().get('enabled')):
        return dict(ok=True,sent=0,queued=0,paused=True,reason='Signal Notifier or source disabled')
    if not src.get('refresh_before_run',True):return dict(ok=True,sent=0,queued=0,paused=True,reason='Live price refresh disabled')
    install();names=symbols_for(src,cfg);sid=int(src.get('id') or 0)
    with _lock:
        if sid not in _locks:
            if len(_locks)>=128:raise ValueError('Too many EMA Context sources')
            _locks[sid]=threading.Lock()
        lock=_locks[sid]
    if not lock.acquire(False):return dict(ok=True,sent=0,queued=0,busy=True)
    try:
        now=pd.Timestamp((clock or market_now)());load=loader or data.load;start=monotonic()
        with closing(connection()) as db:
            stored={r['symbol']:json.loads(r['body']) for r in db.execute('SELECT symbol,body FROM ema_context_rows WHERE source_id=?',(sid,))}
            r=db.execute('SELECT cursor FROM ema_context_runtime WHERE source_id=?',(sid,)).fetchone();cursor=int(r[0]) if r else 0
        ordered=names[cursor%len(names):]+names[:cursor%len(names)]
        from . import ema_market_context as market
        rows=[];errors=[];checked=0;queued=0;skipped=0;frames={}
        def load_frame(symbol,tf=c.timeframe):
            key=(symbol,tf)
            if key not in frames:
                if monotonic()-start>45:raise TimeoutError('Scan time budget reached')
                item=dict(symbol=symbol,calendar=data.ROOTS.get(symbol.lstrip('/'),'NYSE'),session=c.session,refresh=60)
                try:frames[key]=load(item,tf,now)
                except Exception as exc:frames[key]=exc
            if isinstance(frames[key],Exception):raise frames[key]
            return frames[key]
        for symbol in ordered:
            if monotonic()-start>45:break
            checked+=1;previous=stored.get(symbol,{})
            item=dict(symbol=symbol,calendar=data.ROOTS.get(symbol.lstrip('/'),'NYSE'),session=c.session,refresh=60)
            try:
                evaluation_tf=c.confirmation_tf if c.mode=='stretch_cisd' else c.timeframe
                cal=data.schedule(item,now,tf=evaluation_tf)
                expected=data.expected_close(cal,evaluation_tf,engine.MINUTES[data.base_interval(evaluation_tf)],now-pd.Timedelta(seconds=5))
                if expected is None:raise ValueError('No completed exchange candle')
                if not dry_run and previous.get('policy')==policy(cfg) and previous.get('bar_close')==expected.isoformat():
                    skipped+=1;rows.append(previous);continue
                if c.mode=='stretch_cisd':
                    from .stretch_cisd import evaluate
                    row=evaluate(symbol,c,previous,now,load_frame,verify_grid,item,policy(cfg))
                else:
                    bars=verify_grid(load_frame(symbol),item,c.timeframe,now)
                    row=engine.analyze(bars,c,now)
                    row.update(contract=bars.attrs.get('contract',symbol),provider=bars.attrs.get('source','configured provider'))
                if pd.Timestamp(row['bar_close'])!=expected:raise ValueError('Latest completed candle missing; alerts withheld')
                row.update(symbol=symbol,session=data.session_mode(item,evaluation_tf),checked_at=now.isoformat())
                row['monitor']=src.get('label') or 'EMA Context'
                market.enrich(symbol,row,lambda name:load_frame(name,'1d'))
                rows.append(row)
                if not dry_run:queued+=int(_persist(src,cfg,symbol,row,previous,now))
            except Exception as exc:
                error=dict(symbol=symbol,error=str(exc)[:250],checked_at=now.isoformat());errors.append(error)
                if not dry_run:
                    # A failed refresh must revoke the previous reading's
                    # delivery eligibility, rather than leave an old match live.
                    failed=dict(previous,**error,match=False,status='Data unavailable',idea='Data unavailable',commentary='',setup={},entry=None)
                    with closing(connection()) as db:
                        with db:db.execute('INSERT OR REPLACE INTO ema_context_rows VALUES (?,?,?)',(sid,symbol,json.dumps(failed)))
        if not dry_run:
            summary=dict(scanned=checked,total=len(names),cached=skipped,queued=queued,partial=checked<len(names) or bool(errors),errors=errors,checked_at=now.isoformat())
            with closing(connection()) as db:
                with db:db.execute('INSERT OR REPLACE INTO ema_context_runtime(source_id,cursor,last_result) VALUES (?,?,?)',(sid,(cursor+checked)%len(names),json.dumps(summary)))
        return dict(ok=True,preview=dry_run,rows=rows,errors=errors,scanned=checked,total=len(names),cached=skipped,partial=checked<len(names) or bool(errors),
                    queued=queued,sent=0,candidates=sum(bool(r.get('match')) for r in rows),
                    note='First scheduled reading establishes a baseline. Only new completed candles can alert. Telegram delivery uses the shared outbox.')
    finally:lock.release()
