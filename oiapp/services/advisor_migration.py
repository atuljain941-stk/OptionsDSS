"""Read-only migration; exposure history uses saved Greeks and constant reference spot."""
from .delta_flow import number

def migration(con,symbol,expiry,spot,lookback):
    columns={r[1] for r in con.execute("PRAGMA table_info(options)")}
    fields=",".join(k if k in columns else "NULL" for k in ("gamma","delta"))
    stamps=[r[0] for r in con.execute("SELECT MAX(fetch_ts) FROM options WHERE symbol=? AND expiration=? AND fetch_ts IS NOT NULL GROUP BY substr(fetch_ts,1,10) ORDER BY MAX(fetch_ts) DESC LIMIT ?",(symbol,expiry,lookback+1))]
    history=[]
    for stamp in reversed(stamps):
        groups={"c":{},"p":{}}
        for kind,strike,oi,gamma,delta in con.execute("SELECT type,strike,oi,"+fields+" FROM options WHERE symbol=? AND expiration=? AND fetch_ts=?",(symbol,expiry,stamp)):
            kind=str(kind).lower()[:1];oi=number(oi);k=number(strike);g=number(gamma);d=number(delta)
            if kind not in groups or oi is None or oi<0 or k is None:continue
            if k in groups[kind]:raise ValueError("Ambiguous duplicate contract in migration snapshot")
            groups[kind][k]=(oi,g*oi*100*spot**2*.01 if g is not None and g>=0 else None,abs(d)*oi*100*spot if d is not None and abs(d)<=1 else None)
        row={"snapshot":stamp}
        for kind,side in (("c","call"),("p","put")):
            for i,metric in enumerate(("oi","gamma","delta")):
                valid=[(k,v[i]) for k,v in groups[kind].items() if v[i] is not None and v[i]>0]
                row[side+"_"+metric]=max(valid,key=lambda x:(x[1],-x[0]))[0] if valid else None
        history.append(row)
    changes={}
    if len(history)>1:
        for k in history[-1]:
            if k=="snapshot":continue
            a,b=history[0][k],history[-1][k]
            changes[k]=b-a if a is not None and b is not None else None
    return {"history":history,"changes":changes,"note":"Fetch-day snapshots, not verified OI publication days. Gross exposure uses constant reference spot and assumed standard multiplier."}
