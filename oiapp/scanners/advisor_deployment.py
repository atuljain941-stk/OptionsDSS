"""Research and opt-in output filters. No automatic activation."""
import json
import uuid
import datetime as dt
from .advisor import metrics, passes
from .alert_diagnostics import number

def now():return dt.datetime.now(dt.timezone.utc).isoformat()
def ensure(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS advisor_policy_versions(id TEXT PRIMARY KEY, source TEXT NOT NULL, created TEXT NOT NULL, payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS advisor_policy_events(id INTEGER PRIMARY KEY AUTOINCREMENT, source TEXT NOT NULL, version TEXT, event TEXT NOT NULL, created TEXT NOT NULL, payload TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS advisor_shadow_log(id INTEGER PRIMARY KEY AUTOINCREMENT, created TEXT, source TEXT, version TEXT, symbol TEXT, allowed INTEGER, payload TEXT);
    """)
    c.commit()

def active(c,source):
    r=c.execute("SELECT version FROM advisor_policy_events WHERE source=? AND event IN ('activate','rollback') ORDER BY id DESC LIMIT 1",(source,)).fetchone()
    return r[0] if r else None

def policy(c,ident):
    if not ident:return {}
    r=c.execute("SELECT payload FROM advisor_policy_versions WHERE id=?",(ident,)).fetchone()
    return json.loads(r[0]) if r else {}

def rules_pass(row,rules):
    return passes(row,rules.get(row.get("trade_type"),[]))

def proposals(c,run,diagnostics=None):
    from .alert_intelligence import sources
    known=sources(c)
    out=[]
    from .advisor import report as build_report
    for report in build_report(run.get("results",[]),deployable=True):
        source=report["source"];candidate=report.get("candidate")
        reason=None
        if not source.startswith("id:") or known.get(source,{}).get("kind")!="trade_scanner":reason="Source is not a deployable Trade Opportunity Scanner source"
        elif not candidate:reason=report.get("reason","No candidate")
        elif not candidate.get("improved"):reason="Candidate failed later-period profitability or sample-diversity checks"
        if diagnostics is not None:diagnostics.append({"source":source,"strategy":report["strategy"],"eligible":report["eligible"],"train_n":report.get("train_n"),"test_n":report.get("test_n"),"reason":reason or "Candidate available","candidate":candidate})
        if reason:continue
        rule=candidate["rule"]
        if not candidate.get("improved") or any(f not in ("grade","setup","score","pop","dte_band","market","sector","reward_risk") for f,op,v in rule):continue
        out.append({"source":source,"strategy":report["strategy"],"rule":rule,"evidence":candidate,"reason":"Training-selected filter improved later estimated P&L, expectancy and risk-weighted return. Existing alerts only."})
    return out

def compare(run,source,before,after):
    rows=[r for r in run.get("results",[]) if r.get("source")==source and r.get("horizon")=="expiry" and "estimated_pnl" in r and not r.get("option_quality")]
    return {"baseline":metrics([r for r in rows if rules_pass(r,before)]),"candidate":metrics([r for r in rows if rules_pass(r,after)]),"note":"Combined retrospective sample; not independent validation or full scanner replay."}

def register(app):
    from flask import request,jsonify
    from .alert_intelligence import connection
    @app.get("/alert-intelligence/deployment")
    def deployment_state():
        c=connection()
        try:
            ensure(c)
            versions=[{"id":r[0],"source":r[1],"created":r[2],**json.loads(r[3])} for r in c.execute("SELECT id,source,created,payload FROM advisor_policy_versions ORDER BY created DESC")]
            return jsonify(versions=versions,active={v["source"]:active(c,v["source"]) for v in versions},events=[dict(r) for r in c.execute("SELECT * FROM advisor_policy_events ORDER BY id DESC LIMIT 100")])
        finally:c.close()
    @app.post("/alert-intelligence/deployment/generate")
    def deployment_generate():
        c=connection()
        try:
            ensure(c)
            rid=(request.get_json() or {}).get("run_id")
            if not rid:
                latest=c.execute("SELECT id FROM alert_intelligence_runs ORDER BY created_at DESC LIMIT 1").fetchone()
                rid=latest[0] if latest else None
            r=c.execute("SELECT payload FROM alert_intelligence_runs WHERE id=?",(rid,)).fetchone()
            if not r:return jsonify(error="Run and save analysis first"),400
            run=json.loads(r[0]);diagnostics=[]
            candidates=proposals(c,run,diagnostics)
            return jsonify(run_id=rid,proposals=candidates,diagnostics=diagnostics,message="No expiry outcomes in saved analysis; select expiry and rerun." if not diagnostics else "Review candidate evidence or blockers below.")
        finally:c.close()
    @app.post("/alert-intelligence/deployment/save")
    def deployment_save():
        p=request.get_json() or {};c=connection()
        try:
            ensure(c)
            r=c.execute("SELECT payload FROM alert_intelligence_runs WHERE id=?",(p.get("run_id"),)).fetchone()
            if not r:return jsonify(error="Missing saved run"),400
            run=json.loads(r[0]);available=proposals(c,run);indices=p.get("indices",[])
            if not isinstance(indices,list) or not indices or any(type(i)!=int or i<0 or i>=len(available) for i in indices):return jsonify(error="Invalid selection"),400
            selected=[available[i] for i in indices];source=selected[0]["source"]
            if any(x["source"]!=source for x in selected):return jsonify(error="Select one source per version"),400
            c.execute("BEGIN IMMEDIATE")
            previous=active(c,source);before=policy(c,previous).get("after",{});after=dict(before)
            for x in selected:after[x["strategy"]]=before.get(x["strategy"],[])+x["rule"]
            ident=uuid.uuid4().hex
            payload={"previous":previous,"before":before,"after":after,"run_id":p["run_id"],"proposals":selected,"comparison":compare(run,source,before,after)}
            b,a=payload["comparison"]["baseline"],payload["comparison"]["candidate"]
            payload["eligible_for_activation"]=bool(a["option_n"]>=10 and a["pnl"] is not None and b["pnl"] is not None and a["pnl"]>b["pnl"] and a["expectancy"]>max(0,b["expectancy"]))
            c.execute("INSERT INTO advisor_policy_versions VALUES(?,?,?,?)",(ident,source,now(),json.dumps(payload)))
            c.commit();return jsonify(id=ident,**payload)
        finally:c.close()
    @app.post("/alert-intelligence/deployment/action")
    def deployment_action():
        p=request.get_json() or {};c=connection()
        try:
            ensure(c);c.execute("BEGIN IMMEDIATE")
            ident=p.get("id");r=c.execute("SELECT source,payload FROM advisor_policy_versions WHERE id=?",(ident,)).fetchone()
            if not r:return jsonify(error="Unknown version"),404
            source=r[0];v=json.loads(r[1]);event=p.get("action");current=active(c,source)
            if event not in ("shadow","activate","rollback") or p.get("confirm")!=event:return jsonify(error="Explicit confirmation required"),400
            if event=="activate" and not v.get("eligible_for_activation"):return jsonify(error="Combined comparison did not pass profitability requirements"),400
            if event=="activate" and current!=v["previous"]:return jsonify(error="Active version changed; regenerate candidate"),409
            if event=="rollback" and current!=ident:return jsonify(error="Only active version can be rolled back"),409
            target=v["previous"] if event=="rollback" else ident
            c.execute("INSERT INTO advisor_policy_events(source,version,event,created,payload) VALUES(?,?,?,?,?)",(source,target,event,now(),json.dumps({"from":current,"to":target,"approved_version":ident})))
            c.commit();return jsonify(ok=True)
        finally:c.close()

def load_policies(source_id):
    from .alert_intelligence import connection
    source="id:"+str(source_id);c=connection()
    try:
        ensure(c);ident=active(c,source)
        shadow=c.execute("SELECT version FROM advisor_policy_events WHERE source=? AND event='shadow' ORDER BY id DESC LIMIT 1",(source,)).fetchone()
        return source,ident,policy(c,ident).get("after",{}),shadow[0] if shadow else None,policy(c,shadow[0]).get("after",{}) if shadow else {}
    finally:c.close()

def evaluate_output(state,opp,bucket,dry_run):
    source,ident,rules,shadow,shadow_rules=state
    row={**opp,"setup":bucket}
    row["risk"]=100*(number(opp.get("max_loss")) or 0)
    row["credit"]=number(opp.get("est_credit"))
    fields={f for group in (rules,shadow_rules) for rule in group.values() for f,op,v in rule}
    if fields & {"market","sector"}:
        from .alert_intelligence import connection
        from .alert_regime import Regimes
        from zoneinfo import ZoneInfo
        day=dt.datetime.now(ZoneInfo("America/New_York")).date()
        c=connection()
        try:
            from .advisor_sector import sector_at
            row["regime"]=Regimes(c,day).alert(opp["symbol"],day.isoformat(),opp.get("sector_etf") or sector_at(c,opp["symbol"],day.isoformat()))
        finally:c.close()
    if shadow and not dry_run:
        from .alert_intelligence import connection
        c=connection()
        try:
            c.execute("INSERT INTO advisor_shadow_log(created,source,version,symbol,allowed,payload) VALUES(?,?,?,?,?,?)",(now(),source,shadow,opp["symbol"],int(rules_pass(row,shadow_rules)),json.dumps(row,default=str)));c.commit()
        except Exception:
            import logging
            logging.getLogger(__name__).exception("Shadow capture failed")
        finally:c.close()
    opp["advisor_policy_version"]=ident
    return rules_pass(row,rules)
