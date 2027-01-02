"""Independent saved monitors, observations and atomic transition notifications."""
from concurrent.futures import ThreadPoolExecutor,wait,FIRST_COMPLETED
from contextvars import copy_context
from contextlib import closing
from copy import deepcopy
import hashlib
import json
import sqlite3
import threading
from time import monotonic
import uuid
import pandas as pd
from . import engine,data,verticals
from .. import alert_source_policy
from ..market_clock import market_now

_pool=ThreadPoolExecutor(max_workers=4,thread_name_prefix='leaders')
OPTION_KEYS={'profile','telegram','alert_stages','option_check','option_refresh','option_entry','min_dte','max_dte','min_oi','max_delta',
    'min_delta','max_quote_spread','max_width','min_credit_risk','strike_buffer_atr','risk_budget','quote_age_sec','earnings_age_days','market_gate'}


def path():
    from ...config import DB_PATH
    return str(DB_PATH)


def connect():
    c=sqlite3.connect(path(),timeout=5);c.row_factory=sqlite3.Row;return c


def install():
    from ..alert_outbox import _ensure_table
    _ensure_table()
    with closing(connect()) as c:
        c.executescript('''CREATE TABLE IF NOT EXISTS lb_rows(source_id INTEGER,symbol TEXT,body TEXT,PRIMARY KEY(source_id,symbol));
        CREATE TABLE IF NOT EXISTS lb_observations(source_id INTEGER,symbol TEXT,bar_close TEXT,policy TEXT,body TEXT,PRIMARY KEY(source_id,symbol,bar_close,policy));
        CREATE TABLE IF NOT EXISTS lb_events(id TEXT PRIMARY KEY,source_id INTEGER,symbol TEXT,stage TEXT,bar_close TEXT,created TEXT,body TEXT,outbox INTEGER);
        CREATE INDEX IF NOT EXISTS lb_event_source ON lb_events(source_id,created);
        CREATE TABLE IF NOT EXISTS lb_runtime(source_id INTEGER PRIMARY KEY,cursor INTEGER DEFAULT 0,result TEXT);
        CREATE TABLE IF NOT EXISTS lb_lock(id INTEGER PRIMARY KEY,owner TEXT,lease REAL DEFAULT 0);
        INSERT OR IGNORE INTO lb_lock VALUES(1,'',0);
        CREATE TABLE IF NOT EXISTS lb_chains(symbol TEXT PRIMARY KEY,body TEXT);
        CREATE TABLE IF NOT EXISTS lb_notes(symbol TEXT PRIMARY KEY,thesis TEXT,source_url TEXT,reviewed_at TEXT);''');c.commit()


def notifier():
    from ...scanners import signal_notifier
    return signal_notifier


def policy(src,cfg,price=False):
    values={k:v for k,v in cfg.items() if k not in (OPTION_KEYS if price else {'telegram','alert_stages','option_refresh'})}
    return hashlib.sha256(json.dumps([engine.VERSION,str(src.get('watchlist_id') or ''),values],sort_keys=True).encode()).hexdigest()


def symbols(src,cfg):
    if src.get('watchlist_id'):
        with closing(connect()) as c:names=[r[0] for r in c.execute('SELECT DISTINCT symbol FROM watchlist_symbols WHERE watchlist_id=? ORDER BY symbol',(int(src['watchlist_id']),))]
        names=engine.config(dict(cfg,symbols=names))['symbols']
    else:names=cfg['symbols']
    if not names:raise ValueError('Select a populated watchlist or enter stock/ETF symbols')
    return names


def normalize(payload,old=None):
    if old and not {'query_text','watchlist_id','candle_session'}.intersection(payload):return dict(payload)
    out=dict(payload);base=old or {};cfg=engine.config(json.loads(out.get('query_text',base.get('query_text','{}')) or '{}'))
    cfg=engine.config(dict(cfg,session=out.get('candle_session',cfg['session'])))
    symbols(dict(watchlist_id=out.get('watchlist_id',base.get('watchlist_id',''))),cfg)
    out.update(query_text=json.dumps(cfg),candle_session=cfg['session']);return out


def source(sid=None):
    if sid in ('new',0,'0'):return None
    src=notifier().get_source(int(sid)) if sid else next((s for s in notifier().list_sources() if s['kind']=='leadership_bases'),None)
    if src and src['kind']!='leadership_bases':raise ValueError('This source belongs to a different scanner')
    if sid and not src:raise ValueError('Monitor not found')
    return src


def view(sid=None):
    install();src=source(sid);sid=(src or {}).get('id',0)
    with closing(connect()) as c:
        watches=[dict(r) for r in c.execute('SELECT id,name FROM watchlists ORDER BY name')]
        rows=[json.loads(r[0]) for r in c.execute('SELECT body FROM lb_rows WHERE source_id=? ORDER BY symbol',(sid,))]
        events=[dict(r) for r in c.execute('SELECT e.id,e.symbol,e.stage,e.bar_close,e.created,e.body,o.status AS delivery,o.error FROM lb_events e LEFT JOIN alert_outbox o ON o.id=e.outbox WHERE e.source_id=? ORDER BY e.created DESC,e.rowid DESC LIMIT 100',(sid,))]
        run=c.execute('SELECT result FROM lb_runtime WHERE source_id=?',(sid,)).fetchone()
    for e in events:e['details']=json.loads(e.pop('body'));e['delivery']=e['delivery'] or 'screen_only'
    cfg=engine.config(json.loads(src['query_text'])) if src else engine.config()
    members=set(symbols(src,cfg)) if src else set()
    for r in rows:r['member']=r['symbol'] in members
    return dict(config=cfg,source=src,monitors=[dict(id=s['id'],label=s['label']) for s in notifier().list_sources() if s['kind']=='leadership_bases'],
        watchlists=watches,rows=rows,events=events,runtime=json.loads(run[0]) if run and run[0] else {},
        notifier_enabled=bool(notifier().get_config().get('enabled')),version=engine.VERSION)


def save(body):
    if not isinstance(body,dict):raise ValueError('Expected monitor settings')
    cfg=engine.config(body.get('config'));old=source(body['source_id']) if body.get('source_id') else None
    if type(body.get('enabled',False)) is not bool or type(body.get('refresh_before_run',True)) is not bool:raise ValueError('Switches must be booleans')
    label=str(body.get('label') or 'Leadership & Bases · '+cfg['timeframe']).strip()
    if not 1<=len(label)<=100:raise ValueError('Use a monitor name of 1–100 characters')
    interval=body.get('interval_sec',60)
    if type(interval) is not int or not 60<=interval<=86400:raise ValueError('Check interval must be 60–86400 seconds')
    shared=old or {};payload=dict(kind='leadership_bases',label=label,enabled=body.get('enabled',False),
        watchlist_id=str(body.get('watchlist_id') or ''),query_text=json.dumps(cfg),interval_sec=interval,
        schedule_kind=shared.get('schedule_kind','interval'),schedule_times=shared.get('schedule_times',[]),
        refresh_before_run=body.get('refresh_before_run',True),run_session=body.get('run_session','always'),candle_session=cfg['session'])
    payload=normalize(payload,old)
    result=notifier().update_source(old['id'],payload) if old else notifier().create_source(payload)
    return view(result['id'])


class Frames:
    def __init__(self,c,now,loader):self.c,self.now,self.loader=c,now,loader;self.cache={};self.locks={};self.guard=threading.Lock()
    def get(self,symbol,tf=None):
        key=(symbol,tf or self.c['timeframe'])
        with self.guard:lock=self.locks.setdefault(key,threading.Lock())
        with lock:
            if key not in self.cache:
                try:self.cache[key]=self.loader(symbol,self.c,self.now,key[1])
                except Exception as exc:self.cache[key]=exc
            if isinstance(self.cache[key],Exception):raise self.cache[key]
            return self.cache[key]


def message(row,stage):
    base=row.get('base') or {};v=row.get('vertical') or {};candidate=v.get('candidate')
    m=row.get('market_regime') or {};sec=row.get('sector') or {};s=row.get('sector_regime') or {}
    lines=[f"Leadership & Bases · {stage} · {row['symbol']} · {row['side'].upper()} · {row['timeframe']}",
        f"Completed {row['bar_close']} | Close {row['close']:.2f} | Rank score {row['score']:.0f}/100 (heuristic)",row['commentary'],
        f"SPY daily: {m.get('state','Unavailable')} ({m.get('bar_close','unknown')}) | Sector {sec.get('etf') or sec.get('name','Unknown')}: {s.get('state','Unavailable')}"]
    if base:lines.append(f"Frozen trigger {base['trigger']:.2f} | Underlying invalidation {base['invalidation']:.2f} | Measured-move reference {base['target']:.2f}")
    if row.get('profile')=='credit_vertical':
        lines.append(f"{v.get('strategy','Credit vertical')} · {v.get('status','Review pending')} · {v.get('dte','30–45 days')}")
        if candidate:lines.append(f"{candidate['expiration']} | Sell {candidate['short_strike']:g} / buy {candidate['long_strike']:g} | Bid/ask credit {candidate['credit']:.2f} | Max profit/loss ${candidate['max_profit']:.0f}/${candidate['max_loss']:.0f} per spread, fees excluded | Quotes {candidate['quote_time']}")
        else:lines.append(('; '.join(v.get('reasons',[])) or v.get('note',''))[:450])
    if row.get('story'):lines.append('Research note: '+row['story']['note'][:250])
    lines.append('Research observation / indicative quote candidate; no order or fill. Volume is a pressure proxy, not proof of institutional ownership.')
    return '\n'.join(lines)


def persist(src,cfg,row,previous,now,stages,member):
    from ..alert_outbox import enqueue_in_transaction
    sn=notifier();master=sn.get_config();fresh=sn.get_source(src['id'])
    if not fresh or fresh['kind']!='leadership_bases' or policy(fresh,engine.config(json.loads(fresh['query_text'])))!=row['policy']:return 0
    may_send=bool(fresh.get('enabled') and master.get('enabled') and cfg['telegram'])
    gate=sn._apply_ai_gate(row['symbol'],'SCAN','BULLISH' if row['side']=='bull' else 'BEARISH') if may_send and stages and master.get('ai_gate_enabled') else dict(allow=True)
    queued=0
    with closing(connect()) as c:
        c.execute('BEGIN IMMEDIATE')
        saved=c.execute('SELECT body FROM lb_rows WHERE source_id=? AND symbol=?',(src['id'],row['symbol'])).fetchone();existing=json.loads(saved[0]) if saved else {}
        if (existing.get('bar_close'),existing.get('checked_at'))!=(previous.get('bar_close'),previous.get('checked_at')):return 0
        for stage in stages:
            event=dict(stage=stage,symbol=row['symbol'],side=row['side'],bar_close=row['bar_close'],base=row.get('base'),metrics=row['metrics'],
                policy=row['policy'],score=row['score'],vertical=row.get('vertical'),market_regime=row['market_regime'],sector_regime=row['sector_regime'])
            quote=(row.get('vertical') or {}).get('candidate') or {}
            # One option-candidate notice per frozen base; refreshing a quote
            # does not generate a message every minute.
            identity=[src['id'],row['symbol'],row['policy'],(row.get('base') or {}).get('id'),stage]
            eid=hashlib.sha256(json.dumps(identity).encode()).hexdigest()
            inserted=c.execute('INSERT OR IGNORE INTO lb_events VALUES(?,?,?,?,?,?,?,NULL)',(eid,src['id'],row['symbol'],stage,row['bar_close'],now.isoformat(),json.dumps(event,allow_nan=False))).rowcount
            is_entry=stage not in ('Invalidated','Expired')
            expires=(now.timestamp()+120) if stage=='Option candidate' else pd.Timestamp(row['bar_close']).timestamp()+3600
            if inserted and may_send and (member or not is_entry) and gate['allow'] and now.timestamp()<expires:
                payload=dict(source_id=src['id'],symbol=row['symbol'],event_id=eid,policy=row['policy'],stage=stage,expires=expires,
                    quote_time=quote.get('quote_time'),ai_gate_enabled=bool(master.get('ai_gate_enabled')))
                oid=enqueue_in_transaction(c,message(row,stage),'leadership_bases',payload)
                c.execute('UPDATE lb_events SET outbox=? WHERE id=?',(oid,eid));queued+=1
        c.execute('INSERT OR REPLACE INTO lb_rows VALUES(?,?,?)',(src['id'],row['symbol'],json.dumps(row,allow_nan=False)))
        compact={k:v for k,v in row.items() if k not in ('chart','story')}
        c.execute('INSERT OR IGNORE INTO lb_observations VALUES(?,?,?,?,?)',(src['id'],row['symbol'],row['bar_close'],row['policy'],json.dumps(compact,allow_nan=False)));c.commit()
    return queued


def delivery_allowed(payload):
    src=notifier().get_source(int(payload['source_id']));master=notifier().get_config();now=pd.Timestamp(market_now())
    if not src or src['kind']!='leadership_bases' or not src.get('enabled') or not master.get('enabled') or now.timestamp()>=payload['expires']:return False
    cfg=engine.config(json.loads(src['query_text']))
    if not cfg['telegram'] or policy(src,cfg)!=payload['policy'] or not alert_source_policy.session_open(src,now):return False
    if bool(master.get('ai_gate_enabled'))!=payload.get('ai_gate_enabled'):return False
    with closing(connect()) as c:
        r=c.execute('SELECT body FROM lb_rows WHERE source_id=? AND symbol=?',(src['id'],payload['symbol'])).fetchone()
        event=c.execute('SELECT body FROM lb_events WHERE id=?',(payload['event_id'],)).fetchone()
    if not r or not event:return False
    row=json.loads(r[0]);e=json.loads(event[0]);stage=payload['stage']
    if stage!='Option candidate' and stage not in cfg['alert_stages']:return False
    if row.get('data_error') or row.get('policy')!=payload['policy']:return False
    if (row.get('base') or {}).get('id')!=(e.get('base') or {}).get('id'):return False
    if stage not in ('Invalidated','Expired') and payload['symbol'] not in symbols(src,cfg):return False
    if stage=='Option candidate':
        v=row.get('vertical') or {};q=v.get('candidate') or {}
        return cfg['option_check'] and v.get('status')=='Qualified quote candidate' and row['state'] in ('Triggered','Retest') and data.market_open(now) and all(0<=verticals.age(q.get(k),now)<=cfg['quote_age_sec'] for k in ('quote_time','underlying_quote_time'))
    return row['state']==stage


@alert_source_policy.scoped
def run(src,dry_run=False,scheduled=False,loader=None,metadata_loader=None,option_loader=None,clock=None,open_check=None):
    cfg=engine.config(json.loads(src.get('query_text') or '{}'));sn=notifier()
    if not dry_run and (not scheduled or not src.get('enabled') or not sn.get_config().get('enabled')):return dict(ok=True,paused=True,sent=0)
    install();now=pd.Timestamp((clock or market_now)());token=uuid.uuid4().hex;sid=int(src.get('id') or 0)
    with closing(connect()) as c:
        claimed=c.execute('UPDATE lb_lock SET owner=?,lease=? WHERE id=1 AND lease<=?',(token,now.timestamp()+120,now.timestamp())).rowcount;c.commit()
        if not claimed:return dict(ok=True,busy=True,sent=0)
        previous={r['symbol']:json.loads(r['body']) for r in c.execute('SELECT symbol,body FROM lb_rows WHERE source_id=?',(sid,))}
        r=c.execute('SELECT cursor FROM lb_runtime WHERE source_id=?',(sid,)).fetchone();cursor=r[0] if r else 0
    result=dict(ok=True,preview=dry_run,rows=[],errors=[],scanned=0,cached=0,queued=0,sent=0);pending={};consumed=0
    try:
        members=set(symbols(src,cfg));names=sorted(members|{s for s,r in previous.items() if r.get('state') in ('Triggered','Retest')})
        ordered=names[cursor%len(names):]+names[:cursor%len(names)];frames=Frames(cfg,now,loader or data.load)
        pol=policy(src,cfg);ppol=policy(src,cfg,True);start=monotonic();index=0;option_calls=0
        is_open=(open_check or data.market_open)(now) if cfg['profile']=='credit_vertical' and cfg['option_check'] else False
        def evaluate(symbol):
            old=previous.get(symbol,{})
            expected=data.expected(symbol,cfg,now)
            if expected is None:raise ValueError('No completed exchange candle')
            if not dry_run and old.get('price_policy')==ppol and old.get('bar_close')==pd.Timestamp(expected).isoformat() and not old.get('data_error'):
                return dict(deepcopy(old),_cached=True,policy=pol)
            bars=frames.get(symbol)
            if bars.index[-1]!=expected:raise ValueError('Latest completed candle unavailable')
            meta=(metadata_loader or data.metadata)(symbol,cfg,now,path())
            sector=meta['sector'].get('etf');sector_frame=frames.get(sector) if sector else None
            daily=frames.get(symbol,'1d');meta['dollar_volume']=float((daily.Close*daily.Volume).tail(20).mean())
            meta['market_regime']=engine.regime(frames.get('SPY','1d'))
            meta['sector_regime']=engine.regime(frames.get(sector,'1d')) if sector else dict(state='Not applicable' if not meta.get('sector_applicable') else 'Unavailable')
            prior=old if old.get('price_policy')==ppol else None
            row=engine.analyze(bars,frames.get('SPY'),sector_frame,cfg,prior,meta)
            row.update(symbol=symbol,profile=cfg['profile'],timeframe=cfg['timeframe'],policy=pol,price_policy=ppol,checked_at=now.isoformat(),
                earnings=meta.get('earnings',{}),member=symbol in members)
            return row
        def submit():
            nonlocal index
            enabled=dry_run or bool((sn.get_source(sid) or {}).get('enabled') and sn.get_config().get('enabled'))
            if enabled and index<len(ordered) and index<40 and monotonic()-start<35:
                symbol=ordered[index];index+=1;pending[_pool.submit(copy_context().run,evaluate,symbol)]=symbol
        for _ in range(min(4,len(ordered))):submit()
        while pending:
            done,_=wait(pending,timeout=max(.01,45-(monotonic()-start)),return_when=FIRST_COMPLETED)
            if not done:break
            for future in done:
                symbol=pending.pop(future);consumed+=1;old=previous.get(symbol,{})
                try:
                    row=future.result();cached=row.pop('_cached',False);result['cached']+=int(cached)
                    row.update(profile=cfg['profile'],checked_at=now.isoformat(),member=symbol in members)
                    stages=[]
                    if not cached and not row['baseline'] and row.get('event') in cfg['alert_stages']:stages.append(row['event'])
                    needs_write=not cached or old.get('policy')!=pol
                    if cfg['profile']=='credit_vertical':
                        snapshot=None
                        may_review=cfg['option_check'] and symbol in members and row['state'] in (('Retest',) if cfg['option_entry']=='retest' else ('Triggered','Retest'))
                        refresh=bool(may_review and is_open and cfg['option_refresh'] and alert_source_policy.current()['refresh_before_run'] and option_calls<2 and monotonic()-start<35)
                        row.pop('option_error',None)
                        try:
                            if refresh:option_calls+=1
                            if may_review:
                                row['earnings']=(metadata_loader or data.metadata)(symbol,cfg,now,path()).get('earnings',{})
                                snapshot=(option_loader or data.option_snapshot)(symbol,cfg,now,path(),refresh=refresh)
                                needs_write=True
                        except Exception as exc:
                            row['option_error']=str(exc)[:250]
                            if refresh:result['errors'].append(dict(symbol=symbol,stage='option quote refresh',error=row['option_error']))
                        quote_now=pd.Timestamp((clock or market_now)())
                        row['vertical']=verticals.select(row,cfg,snapshot,row.get('earnings',{}),quote_now,is_open)
                        if row['vertical']['status']=='Qualified quote candidate' and may_review and not row['baseline']:stages.append('Option candidate')
                    else:row.pop('vertical',None)
                    result['rows'].append(row);result['scanned']+=1
                    if not dry_run and needs_write:result['queued']+=persist(src,cfg,row,old,now,stages,symbol in members)
                except Exception as exc:
                    error=dict(symbol=symbol,error=str(exc)[:300]);result['errors'].append(error)
                    if not dry_run:
                        failed=dict(old,symbol=symbol,policy=pol,price_policy=ppol,data_error=error['error'],checked_at=now.isoformat(),member=symbol in members)
                        failed.pop('vertical',None)
                        with closing(connect()) as c:
                            with c:c.execute('INSERT OR REPLACE INTO lb_rows VALUES(?,?,?)',(sid,symbol,json.dumps(failed,allow_nan=False)))
                submit()
        for future in pending:future.cancel()
        result.update(total=len(names),coverage_complete=consumed>=len(names),remaining=max(0,len(names)-consumed),option_calls=option_calls,
            checked_at=now.isoformat(),partial=bool(result['errors']),ok=not result['errors'])
        if result['errors']:result['error']=f"{len(result['errors'])} symbol(s) could not be evaluated; see errors"
        return result
    finally:
        with closing(connect()) as c:
            with c:
                if not dry_run:c.execute('INSERT OR REPLACE INTO lb_runtime VALUES(?,?,?)',(sid,cursor+consumed,json.dumps({k:v for k,v in result.items() if k!='rows'},allow_nan=False)))
                c.execute('UPDATE lb_lock SET lease=0,owner=\'\' WHERE id=1 AND owner=?',(token,))


def note(body):
    symbol=engine.config(dict(symbols=[body.get('symbol','')]))['symbols'][0]
    text=str(body.get('note') or '').strip();url=str(body.get('source_url') or '').strip()
    if len(text)>1500 or len(url)>500 or url and not url.startswith('https://'):raise ValueError('Use a note up to 1,500 characters and an optional HTTPS source URL')
    install()
    with closing(connect()) as c:
        with c:c.execute('INSERT OR REPLACE INTO lb_notes VALUES(?,?,?,?)',(symbol,text,url,pd.Timestamp(market_now()).isoformat()))
    return dict(ok=True)


def observations(sid,limit=500):
    install();src=source(sid)
    if not src:raise ValueError('Save a monitor first')
    with closing(connect()) as c:
        return [json.loads(r[0]) for r in c.execute('SELECT body FROM lb_observations WHERE source_id=? ORDER BY bar_close DESC,symbol LIMIT ?',(src['id'],max(1,min(5000,int(limit)))))]
