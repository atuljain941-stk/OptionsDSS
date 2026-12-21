"""Sandboxed SQL inspection: actual read-only SQLite plus an allowlist authorizer."""
import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path

TABLES=frozenset(('signal_events','options','options_daily_latest','options_capture_latest','weekly_option_history','price_cache','market_bars',
    'symbols','watchlists','watchlist_symbols','futures_oi_daily','es_events','es_market_snapshots',
    'es_evaluations','es_lifecycle','es_outcomes','es_rejected_outcomes'))
FUNCTIONS=frozenset(('abs','avg','coalesce','count','date','datetime','ifnull','instr','julianday','length',
    'like','likelihood','likely','lower','ltrim','max','min','nullif','printf','replace','round','rtrim',
    'strftime','substr','substring','sum','time','total','trim','typeof','unicode','unixepoch','upper',
    'json_extract','json_array_length','json_valid','row_number','first_value','rank','dense_rank','lag','lead'))


def authorize(action,arg1,arg2,database,source):
    if action==sqlite3.SQLITE_SELECT or action==getattr(sqlite3,'SQLITE_RECURSIVE',-1):
        return sqlite3.SQLITE_OK
    if action==sqlite3.SQLITE_READ:
        return sqlite3.SQLITE_OK if database=='main' and (arg1 or '').lower() in TABLES else sqlite3.SQLITE_DENY
    if action==sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_OK if (arg2 or arg1 or '').lower() in FUNCTIONS else sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_DENY


def query(sql,path=None,limit=1000):
    if path is None:
        from ..config import DB_PATH
        path=DB_PATH
    if not isinstance(sql,str) or not sql.strip() or len(sql)>20000:
        return {'error':'Provide a single read-only query (maximum 20,000 characters)'}
    try:
        with closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=.25)) as c:
            c.execute('PRAGMA query_only=ON')
            if hasattr(c,'setlimit'):
                c.setlimit(sqlite3.SQLITE_LIMIT_LENGTH,1_000_000)
                c.setlimit(sqlite3.SQLITE_LIMIT_COLUMN,100)
                c.setlimit(sqlite3.SQLITE_LIMIT_EXPR_DEPTH,50)
            deadline=time.monotonic()+2
            c.set_progress_handler(lambda: int(time.monotonic()>deadline),1000)
            c.set_authorizer(authorize)
            cursor=c.execute(sql)
            if cursor.description is None:
                return {'error':'Only read-only market-data queries are allowed'}
            columns=[x[0] for x in cursor.description]
            rows=[];size=0;truncated=False
            for row in cursor:
                size+=len(json.dumps(row,default=str))
                if len(rows)>=limit or size>1_000_000:
                    truncated=True
                    break
                rows.append(list(row))
            return dict(columns=columns,rows=rows,truncated=truncated)
    except sqlite3.Error:
        return {'error':'Query denied or exceeded inspection limits. Only approved market-data tables and read-only functions are available.'}


def delete_payload(sql,confirm_all=False):
    import re
    if not isinstance(sql,str) or len(sql)>2000:
        raise ValueError('DELETE statements must be at most 2,000 characters')
    sql=sql.strip().rstrip(';').strip()
    # Deliberately restricted grammar for destructive operations. Predicates
    # are still checked by SQLite's authorizer, not trusted to this regex.
    match=re.match(r'^DELETE\s+FROM\s+([A-Za-z_][A-Za-z0-9_]*)(?:\s+WHERE\s+(.+))?$',sql,re.I|re.S)
    if not match or match[1].lower() not in TABLES or ';' in sql or '--' in sql or '/*' in sql:
        raise ValueError('Use one DELETE FROM approved_table [WHERE ...] statement')
    if match[2] is None and confirm_all is not True:
        raise ValueError('Explicitly confirm clearing the entire table')
    return dict(query=sql,confirm_all=confirm_all is True)


def delete(sql,password,challenge_id,code,path=None,confirm_all=False):
    from . import broker_policy,security_mfa
    payload=delete_payload(sql,confirm_all)
    broker_policy.verify_password(password,path)
    security_mfa.consume(challenge_id,code,'sql_delete',payload,path)
    if path is None:
        from ..config import DB_PATH
        path=DB_PATH
    table=payload['query'].split()[2].lower()
    def delete_authorizer(action,arg1,arg2,database,source):
        if action==sqlite3.SQLITE_DELETE:
            # Never permit implicit deletions through triggers/cascades.
            return sqlite3.SQLITE_OK if database=='main' and (arg1 or '').lower()==table and source is None else sqlite3.SQLITE_DENY
        if action==sqlite3.SQLITE_TRANSACTION:
            return sqlite3.SQLITE_OK
        return authorize(action,arg1,arg2,database,source)
    with closing(sqlite3.connect(Path(path).resolve().as_uri()+'?mode=rw',uri=True,timeout=3)) as c:
        c.execute('PRAGMA foreign_keys=ON')
        c.set_authorizer(delete_authorizer)
        deadline=time.monotonic()+2
        c.set_progress_handler(lambda: int(time.monotonic()>deadline),1000)
        try:
            c.execute('BEGIN IMMEDIATE')
            cursor=c.execute(payload['query'])
            count=cursor.rowcount
            c.set_authorizer(None)  # User SQL has completed; trusted audit only.
            from datetime import datetime,timezone
            c.execute('INSERT INTO broker_access_audit(stamp,action) VALUES(?,?)',
                      (datetime.now(timezone.utc).isoformat(),f'approved_delete:{table}:{count}'))
            c.commit()
        except BaseException:
            c.rollback()
            raise
    return dict(ok=True,deleted_rows=count)
