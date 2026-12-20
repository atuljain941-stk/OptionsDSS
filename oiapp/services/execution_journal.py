"""Persist intent BEFORE broker submission and preserve uncertain/partial exposure.

No blind flattening: pending orders can fill after a timeout. Recovery requires
broker reconciliation; new live openings stay blocked until it is recorded.
"""
from contextvars import ContextVar
from functools import wraps
from inspect import signature
import json
from uuid import uuid4
from datetime import datetime,timezone
from . import broker_policy

CURRENT=ContextVar('broker_execution',default=None)


def initialize(path=None):
    with broker_policy.connection(path) as c:
        c.execute('''CREATE TABLE IF NOT EXISTS execution_batches(id TEXT PRIMARY KEY,broker TEXT NOT NULL,
            status TEXT NOT NULL,created TEXT NOT NULL,updated TEXT NOT NULL,position_table TEXT,position_id INTEGER,note TEXT)''')
        c.execute('''CREATE TABLE IF NOT EXISTS execution_submissions(id TEXT PRIMARY KEY,batch_id TEXT NOT NULL,
            broker TEXT NOT NULL,request_json TEXT NOT NULL,order_id TEXT,response_json TEXT,status TEXT NOT NULL,updated TEXT NOT NULL)''')


def scope(broker,closing=False):
    def decorate(fn):
        sig=signature(fn)
        @wraps(fn)
        def run(*args,**kwargs):
            bound=sig.bind(*args,**kwargs);bound.apply_defaults()
            if closing:
                with broker_policy.connection() as c:
                    row=c.execute('SELECT dry_run FROM '+broker+'_auto_positions WHERE id=?',(bound.arguments.get('position_id'),)).fetchone()
                if row and row[0]:
                    return fn(*args,**kwargs)
            if bound.arguments.get('dry_run') is True:
                return fn(*args,**kwargs)
            broker_policy.require(broker,live=True)
            if CURRENT.get():
                return fn(*args,**kwargs)
            initialize()
            ident=uuid4().hex;now=datetime.now(timezone.utc).isoformat()
            with broker_policy.connection() as c:
                c.execute('BEGIN IMMEDIATE')
                active=c.execute("SELECT id FROM execution_batches WHERE broker=? AND status IN ('IN_PROGRESS','RECOVERY_REQUIRED') LIMIT 1",(broker,)).fetchone()
                if active and not closing:
                    return dict(ok=False,error='Unresolved broker execution requires reconciliation before another opening',execution_id=active[0])
                c.execute('INSERT INTO execution_batches(id,broker,status,created,updated) VALUES(?,?,?,?,?)',(ident,broker,'IN_PROGRESS',now,now))
            context=dict(id=ident,broker=broker,position=None)
            token=CURRENT.set(context)
            if closing:
                attach_position(broker+'_auto_positions',bound.arguments.get('position_id'))
            result=None
            try:
                result=fn(*args,**kwargs)
                if isinstance(result,dict):
                    result.setdefault('execution_id',ident)
                    if context.get('position'):
                        result.setdefault('position_id',context['position'][1])
                return result
            finally:
                now=datetime.now(timezone.utc).isoformat()
                try:
                    with broker_policy.connection() as c:
                        count=c.execute('SELECT count(*) FROM execution_submissions WHERE batch_id=?',(ident,)).fetchone()[0]
                        complete=bool(result and result.get('ok') and not result.get('oco_error') and all(x.get('fill_confirmed') for x in result.get('leg_results',[])))
                        status='COMPLETE' if complete else 'RECOVERY_REQUIRED' if count else 'ABORTED'
                        c.execute('UPDATE execution_batches SET status=?,updated=?,note=? WHERE id=?',
                                  (status,now,'Reconcile broker orders and fills before retrying' if status=='RECOVERY_REQUIRED' else None,ident))
                        if context.get('position') and status in ('RECOVERY_REQUIRED','ABORTED'):
                            table,position=context['position']
                            c.execute('UPDATE '+table+' SET status=?,updated_at=? WHERE id=?',('RECOVERY_REQUIRED' if status=='RECOVERY_REQUIRED' else 'ERROR',now,position))
                finally:
                    CURRENT.reset(token)
        return run
    return decorate


def attach_position(table,ident):
    context=CURRENT.get()
    if context:
        if table not in ('schwab_auto_positions','icici_auto_positions'):
            raise ValueError('Invalid position table')
        context['position']=(table,ident)
        with broker_policy.connection() as c:
            c.execute('UPDATE execution_batches SET position_table=?,position_id=? WHERE id=?',(table,ident,context['id']))


def submission(broker):
    def decorate(fn):
        sig=signature(fn)
        @wraps(fn)
        def run(*args,**kwargs):
            broker_policy.require(broker,live=True)
            context=CURRENT.get()
            if not context:
                raise PermissionError('Live submissions require the tracked position workflow')
            ident=uuid4().hex
            bound=sig.bind(*args,**kwargs)
            now=datetime.now(timezone.utc).isoformat()
            # If this write fails, the broker is never called.
            with broker_policy.connection() as c:
                c.execute('INSERT INTO execution_submissions(id,batch_id,broker,request_json,status,updated) VALUES(?,?,?,?,?,?)',
                          (ident,context['id'],broker,json.dumps(bound.arguments,default=str),'SUBMISSION_PENDING',now))
            try:
                result=fn(*args,**kwargs)
            except BaseException:
                with broker_policy.connection() as c:
                    c.execute("UPDATE execution_submissions SET status='SUBMISSION_UNKNOWN',updated=? WHERE id=?",(datetime.now(timezone.utc).isoformat(),ident))
                raise
            safe={k:result.get(k) for k in ('ok','order_id','error','fill_confirmed','status')}
            with broker_policy.connection() as c:
                c.execute('UPDATE execution_submissions SET order_id=?,response_json=?,status=?,updated=? WHERE id=?',
                    (result.get('order_id'),json.dumps(safe,default=str),'ACCEPTED' if result.get('ok') else 'REJECTED',datetime.now(timezone.utc).isoformat(),ident))
            return result
        return run
    return decorate


def record_fill(broker,order_id,fill):
    context=CURRENT.get()
    if context:
        with broker_policy.connection() as c:
            c.execute('UPDATE execution_submissions SET response_json=?,status=?,updated=? WHERE batch_id=? AND order_id=?',
                (json.dumps(fill,default=str),'FILLED' if fill.get('filled') else 'FILL_UNCONFIRMED',datetime.now(timezone.utc).isoformat(),context['id'],order_id))


def reserve_position(broker,values):
    table=broker+'_auto_positions'
    now=datetime.now(timezone.utc).isoformat()
    common=dict(strategy_name=values.get('strategy_name'),stock_code=values['stock_code'],
        legs_json=json.dumps(values['legs']),status='OPENING',execution_mode=values.get('execution_mode','safe_sequential'),
        dry_run=int(values.get('dry_run',False)),created_at=now,updated_at=now)
    if broker=='schwab':
        common.update(target_pnl=abs(values['target_pnl']),stop_loss_pnl=abs(values['stop_loss_pnl']),current_pnl=0.)
    else:
        common.update(expiry_date=values['expiry_date'],lot_size=values.get('lot_size',1),
            target_pnl_rupees=abs(values['target_pnl_rupees']),stop_loss_pnl_rupees=abs(values['stop_loss_pnl_rupees']),current_pnl_rupees=0.)
    with broker_policy.connection() as c:
        cur=c.execute('INSERT INTO '+table+'('+','.join(common)+') VALUES('+','.join('?' for _ in common)+')',tuple(common.values()))
        ident=cur.lastrowid
    attach_position(table,ident)
    return ident


def reconcile(ident,note,path=None):
    """Owner-attested flat account recovery; MFA is enforced by the endpoint."""
    if not isinstance(note,str) or not 10<=len(note)<=500:
        raise ValueError('Describe the broker orders/fills you reconciled (10–500 characters)')
    with broker_policy.connection(path) as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT * FROM execution_batches WHERE id=?',(ident,)).fetchone()
        if not row or row['status'] not in ('IN_PROGRESS','RECOVERY_REQUIRED'):
            raise ValueError('No unresolved execution with that ID')
        if broker_policy.enabled(row['broker'],path=path):
            raise PermissionError('Disable broker access before attesting that orders are cancelled and the account is flat')
        stamp=datetime.now(timezone.utc).isoformat()
        c.execute("UPDATE execution_batches SET status='RECONCILED',updated=?,note=? WHERE id=?",(stamp,'Owner-confirmed flat: '+note,ident))
        if row['position_table'] in ('schwab_auto_positions','icici_auto_positions') and row['position_id']:
            c.execute('UPDATE '+row['position_table']+" SET status='CLOSED',closed_at=?,updated_at=?,close_reason='OWNER_CONFIRMED_FLAT' WHERE id=?",(stamp,stamp,row['position_id']))
        c.execute('INSERT INTO broker_access_audit(stamp,broker,action) VALUES(?,?,?)',(stamp,row['broker'],'execution_reconciled:'+ident))
    return dict(ok=True,execution_id=ident,status='RECONCILED')
