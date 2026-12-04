"""Best-effort research capture. Never changes scanner decisions."""
import contextvars
import datetime as dt
import functools
import inspect
import json
import logging
import sqlite3
from ..config import DB_PATH

_current=contextvars.ContextVar("advisor_attempt",default=None)
log=logging.getLogger(__name__)

def record_score(fn):
    signature=inspect.signature(fn)
    @functools.wraps(fn)
    def wrapped(*args,**kwargs):
        attempt=_current.get()
        if attempt is not None:
            bound=signature.bind(*args,**kwargs);bound.apply_defaults()
            if bound.arguments.get("params") is None:
                from ..services.scoring_params import get_params
                bound.arguments["params"]=get_params()
            args,kwargs=bound.args,bound.kwargs
        result=fn(*args,**kwargs)
        if attempt is not None:
            try:
                bound=signature.bind(*args,**kwargs);bound.apply_defaults()
                inputs=dict(bound.arguments)
                if inputs.get("params") is None:
                    from ..services.scoring_params import get_params
                    inputs["params"]=get_params()
                attempt["scores"].append({"inputs":json.loads(json.dumps(inputs,default=str)),"output":result})
            except Exception:log.exception("Advisor score capture failed")
        return result
    return wrapped

def record_attempt(fn):
    signature=inspect.signature(fn)
    @functools.wraps(fn)
    def wrapped(*args,**kwargs):
        attempt={"scores":[]}
        token=_current.set(attempt)
        started=dt.datetime.now(dt.timezone.utc).isoformat()
        result=None
        try:
            result=fn(*args,**kwargs)
            return result
        finally:
            _current.reset(token)
            try:
                bound=signature.bind(*args,**kwargs);bound.apply_defaults()
                inputs=dict(bound.arguments);inputs.pop("prefetched_df",None)
                with sqlite3.connect(DB_PATH,timeout=1) as c:
                    c.execute("CREATE TABLE IF NOT EXISTS advisor_scan_attempts(id INTEGER PRIMARY KEY, captured_at TEXT NOT NULL, symbol TEXT NOT NULL, payload TEXT NOT NULL)")
                    c.execute("INSERT INTO advisor_scan_attempts(captured_at,symbol,payload) VALUES(?,?,?)",(started,str(inputs.get("symbol","")),json.dumps({"inputs":inputs,"scores":attempt["scores"],"result":result},default=str)))
            except Exception:log.exception("Advisor attempt capture failed")
    return wrapped

def coverage(c):
    if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='advisor_scan_attempts'").fetchone():return {"attempts":0}
    out={"attempts":0,"scored":0,"filtered":0,"no_result":0,"returned":0}
    for row in c.execute("SELECT payload FROM advisor_scan_attempts"):
        p=json.loads(row[0]);out["attempts"]+=1
        if p.get("scores"):out["scored"]+=1
        r=p.get("result")
        if r is None:out["no_result"]+=1
        elif r.get("filtered"):out["filtered"]+=1
        else:out["returned"]+=1
    return out
