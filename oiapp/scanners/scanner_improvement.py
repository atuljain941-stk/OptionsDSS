"""Candidate filters on logged alerts; never silently change production."""
import json
import uuid
import datetime as dt
from collections import defaultdict
from .alert_diagnostics import stats

def match(row,rule):
    for k,v in rule.items():
        actual=row.get("regime",{}).get("market_daily") if k=="market" else row.get(k)
        if actual!=v:return False
    return True

def recommendations(results):
    groups=defaultdict(list)
    for r in results:
        if r.get("horizon")=="expiry" and "estimated_pnl" in r:groups[r["source"]].append(r)
    out=[]
    for source,rows in groups.items():
        rows.sort(key=lambda r:(r["alert_date"],r["alert_id"]))
        if len(rows)<40:continue
        split=rows[int(len(rows)*.7)]["alert_date"]
        train=[r for r in rows if r["alert_date"]<split and r.get("target","")<split]
        test=[r for r in rows if r["alert_date"]>=split]
        for strategy in sorted({r["trade_type"] for r in train}):
            a=[r for r in train if r["trade_type"]==strategy];b=[r for r in test if r["trade_type"]==strategy]
            if len(a)<20 or len(b)<10:continue
            rules=[]
            for r in a:
                for fields in (("grade",),("setup",),("market",),("grade","setup"),("market","setup"),("market","grade")):
                    rule={k:r.get("regime",{}).get("market_daily") if k=="market" else r.get(k) for k in fields}
                    if any(v in (None,"","Unknown") for v in rule.values()):continue
                    if "market" in rule and r.get("regime",{}).get("market_coverage",0)<2:continue
                    if rule not in rules:rules.append(rule)
            candidates=[]
            for rule in rules:
                x=[r for r in a if match(r,rule)]
                if 15<=len(x)<len(a):
                    m=stats(x)
                    if m["expectancy"]>stats(a)["expectancy"] and m["pnl"]>stats(a)["pnl"]:candidates.append((m["pnl"],rule,m))
            if not candidates:continue
            _,rule,training=max(candidates,key=lambda x:x[0])
            x=[r for r in b if match(r,rule)]
            if len(x)<10 or len(x)==len(b):continue
            baseline=stats(b);filtered=stats(x)
            out.append({"source":source,"strategy":strategy,"rule":rule,"split":split,"training":training,"baseline":baseline,"filtered":filtered,"improved":filtered["expectancy"]>baseline["expectancy"] and filtered["expectancy"]>0 and filtered["pnl"]>baseline["pnl"] and (filtered["profit_factor"] is None or filtered["profit_factor"]>1),"alert_ids":[r["alert_id"] for r in x],"pnl_delta":round(filtered["pnl"]-baseline["pnl"],2),"retained_pct":round(100*len(x)/len(b),1),"wins_removed":sum(r["option_win"] for r in b)-sum(r["option_win"] for r in x),"nonwins_removed":sum(not r["option_win"] for r in b)-sum(not r["option_win"] for r in x),"note":"Retrospective logged-alert filter; test period is not prospective validation."})
    return sorted(out,key=lambda x:(x["improved"],x["pnl_delta"]),reverse=True)

def ensure(c):
    c.execute("""CREATE TABLE IF NOT EXISTS scanner_improvement_versions(
      id TEXT PRIMARY KEY, created_at TEXT NOT NULL, status TEXT NOT NULL, payload TEXT NOT NULL)""")
    c.execute("""CREATE TABLE IF NOT EXISTS scanner_change_audit(id INTEGER PRIMARY KEY AUTOINCREMENT, version_id TEXT NOT NULL, event TEXT NOT NULL, payload TEXT NOT NULL, created_at TEXT NOT NULL)""")
    c.commit()

def register(app):
    from flask import request,jsonify
    from .alert_intelligence import connection
    @app.get("/alert-intelligence/versions")
    def scanner_versions():
        c=connection()
        try:
            ensure(c)
            return jsonify([{"id":r["id"],"created_at":r["created_at"],"status":r["status"],"candidate":json.loads(r["payload"])} for r in c.execute("SELECT * FROM scanner_improvement_versions ORDER BY created_at DESC")])
        finally:c.close()
    @app.post("/alert-intelligence/versions")
    def scanner_version_save():
        p=request.get_json() or {};run_id=p.get("run_id");index=p.get("index")
        c=connection()
        try:
            ensure(c)
            r=c.execute("SELECT payload FROM alert_intelligence_runs WHERE id=?",(run_id,)).fetchone()
            if not r:return jsonify(error="Run a fresh saved analysis first"),400
            candidates=json.loads(r[0]).get("improvements",[])
            if not isinstance(index,int) or not 0<=index<len(candidates):return jsonify(error="Invalid candidate"),400
            candidate=candidates[index];candidate["run_id"]=run_id
            ident=uuid.uuid4().hex
            c.execute("INSERT INTO scanner_improvement_versions VALUES(?,?,?,?)",(ident,dt.datetime.now(dt.timezone.utc).isoformat(),"draft",json.dumps(candidate)));c.commit()
            c.execute("INSERT INTO scanner_change_audit(version_id,event,payload,created_at) VALUES(?,?,?,?)",(ident,"draft_created",json.dumps(candidate),dt.datetime.now(dt.timezone.utc).isoformat()));c.commit()
            return jsonify(id=ident)
        finally:c.close()
    @app.post("/alert-intelligence/versions/<ident>/status")
    def scanner_version_status(ident):
        status=(request.get_json() or {}).get("status")
        if status not in ("draft","reviewed","archived"):return jsonify(error="Invalid review status"),400
        c=connection()
        try:
            ensure(c)
            old=c.execute("SELECT status FROM scanner_improvement_versions WHERE id=?",(ident,)).fetchone()
            if not old:return jsonify(error="Not found"),404
            cur=c.execute("UPDATE scanner_improvement_versions SET status=? WHERE id=?",(status,ident))
            c.execute("INSERT INTO scanner_change_audit(version_id,event,payload,created_at) VALUES(?,?,?,?)",(ident,"review_status",json.dumps({"before":old[0],"after":status}),dt.datetime.now(dt.timezone.utc).isoformat()));c.commit()
            return jsonify(ok=True) if cur.rowcount else (jsonify(error="Not found"),404)
        finally:c.close()
