from .safe_sql import TABLES, query


def get_table_view(table: str,limit: int=100,symbol=None,expiration=None):
    if not isinstance(table,str) or table.lower() not in TABLES:
        return {"error":"Table is not available for market-data inspection"}
    table=table.lower()
    try:
        limit=max(1,min(1000,int(limit)))
    except (ValueError,TypeError):
        return {"error":"Invalid row limit"}
    # Filter values become escaped SQL string literals; table is allowlisted.
    literal=lambda x:"'"+str(x).replace("'","''")+"'"
    clauses=[]
    if table in ("options","options_daily_latest"):
        if symbol:clauses.append("symbol="+literal(symbol))
        if expiration:clauses.append("expiration="+literal(expiration))
    return query('SELECT * FROM "'+table+'"'+(' WHERE '+' AND '.join(clauses) if clauses else '')+' LIMIT '+str(limit))
