"""Additive canonical views. Raw observations are never deleted or rewritten."""

def initialize(path=None):
    from .broker_policy import connection
    with connection(path) as c:
        columns=[r[1] for r in c.execute('PRAGMA table_info(options)')]
        if not columns:
            return
        quote=lambda s:'"'+s.replace('"','""')+'"'
        kind="CASE WHEN lower(type) LIKE 'c%' THEN 'call' WHEN lower(type) LIKE 'p%' THEN 'put' ELSE lower(type) END"
        selected=','.join((kind+' AS type') if name=='type' else quote(name) for name in columns)
        capture='fetch_ts' if 'fetch_ts' in columns else 'date'
        order='julianday(fetch_ts) DESC,rowid DESC' if 'fetch_ts' in columns else 'rowid DESC'
        for view,time_key in [('options_daily_latest','date'),('options_capture_latest',capture)]:
            sql=f'''CREATE VIEW IF NOT EXISTS {view} AS SELECT {selected} FROM
              (SELECT options.*,ROW_NUMBER() OVER(PARTITION BY symbol,expiration,{kind},strike,{time_key}
               ORDER BY {order}) AS _observation_rank FROM options)
              WHERE _observation_rank=1'''
            c.execute(sql)
