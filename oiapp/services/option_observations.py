"""Canonical, source-preferred observations; raw rows are never rewritten."""

def initialize(path=None):
    from .broker_policy import connection
    from .market_clock import sqlite_epoch
    with connection(path) as c:
        columns=[r[1] for r in c.execute('PRAGMA table_info(options)')]
        if not columns:
            return
        quote=lambda s:'"'+s.replace('"','""')+'"'
        kind="CASE WHEN lower(type) LIKE 'c%' THEN 'call' WHEN lower(type) LIKE 'p%' THEN 'put' ELSE lower(type) END"
        selected=','.join((kind+' AS type') if name=='type' else quote(name) for name in columns)
        capture='fetch_ts' if 'fetch_ts' in columns else 'date'
        time_order=sqlite_epoch()+' DESC,' if 'fetch_ts' in columns else ''
        order=time_order+'_raw_id DESC'
        source="lower(COALESCE(data_source,'legacy'))" if 'data_source' in columns else "'legacy'"
        priority=f"CASE {source} WHEN 'tastytrade' THEN 0 WHEN 'tastytrade_adapter' THEN 1 ELSE 2 END"
        c.execute('BEGIN IMMEDIATE')
        for view,time_key in [('options_daily_latest','date'),('options_capture_latest',capture)]:
            # Replace view definitions transactionally for existing installations;
            # no table or observation is dropped, deleted or rebuilt.
            sql=f'''CREATE VIEW {view} AS
              WITH sourced AS (SELECT options.*,rowid AS _raw_id,{source} AS _source,
                FIRST_VALUE({source}) OVER(PARTITION BY symbol,expiration,{time_key}
                  ORDER BY {priority}, {time_order} rowid DESC) AS _preferred
                FROM options), ranked AS (
                SELECT *,ROW_NUMBER() OVER(PARTITION BY symbol,expiration,{kind},strike,{time_key}
                  ORDER BY {order}) AS _observation_rank FROM sourced WHERE _source=_preferred)
              SELECT {selected} FROM ranked WHERE _observation_rank=1'''
            previous=c.execute("SELECT sql FROM sqlite_master WHERE type='view' AND name=?",(view,)).fetchone()
            if previous and previous[0].strip()==sql.strip():
                continue
            c.execute(f'DROP VIEW IF EXISTS {view}')
            c.execute(sql)


def latest_rows(con, symbol, expiry=None, day=None):
    """Newest daily observation per expiry/contract up to an ET date.

    Distinct expiry collection timestamps never remove other expirations.
    Returned fetch_ts/date/source fields disclose asynchronous coverage.
    """
    from .market_clock import market_today
    day=str(day or market_today())[:10]
    sql="""SELECT o.* FROM options_daily_latest o WHERE o.symbol=? AND o.date<=?
       AND o.date=(SELECT MAX(n.date) FROM options_daily_latest n
                   WHERE n.symbol=o.symbol AND n.expiration=o.expiration AND n.date<=?)"""
    params=[symbol.upper(),day,day]
    if expiry and expiry!='all':
        sql+=' AND o.expiration=?'
        params.append(expiry)
    sql+=' ORDER BY o.expiration,o.strike,o.type'
    cursor=con.execute(sql,params)
    names=[r[0] for r in cursor.description]
    return [dict(zip(names,row)) for row in cursor]
