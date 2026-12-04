"""Entry-score sensitivity research; does not change live weights."""
import json
import math
import uuid
import datetime as dt

def replay(c,patch):
    from ..services.scoring_params import DEFAULT_PARAMS
    from .trade_opportunity_scanner import _entry_score
    allowed={k for k,v in DEFAULT_PARAMS.items() if type(v) in (int,float) and not any(t in k for t in ("threshold","floor","ceiling","scale","factor","base_score")) and ("bonus" in k or "penalty" in k or k.startswith(("confluence_","rs_bull_","wall_","pcr_","iv_rank_")))}
    if not isinstance(patch,dict) or not patch or any(k not in allowed or type(v) not in (int,float) or not math.isfinite(v) or abs(v)>50 for k,v in patch.items()):
        raise ValueError("Choose supported numeric scoring weights between -50 and 50")
    rows=[];mismatch=0;missing=0
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='advisor_scan_attempts'").fetchone():
        for rec in c.execute("SELECT id,payload FROM advisor_scan_attempts ORDER BY id DESC LIMIT 5000"):
            p=json.loads(rec[1])
            for call in p.get("scores",[]):
                args=dict(call.get("inputs") or {});params=args.get("params")
                if not isinstance(params,dict):missing+=1;continue
                try:
                    base=_entry_score(**args)
                    if base.get("score")!=call.get("output",{}).get("score"):mismatch+=1;continue
                    args["params"]={**params,**patch}
                    candidate=_entry_score(**args)
                    rows.append({"attempt":rec[0],"symbol":args.get("symbol"),"strategy":args.get("trade_type"),"before":base["score"],"after":candidate["score"],"grade_before":base.get("grade"),"grade_after":candidate.get("grade")})
                except (TypeError,ValueError,KeyError):missing+=1
    return {"patch":patch,"matched_calls":len(rows),"mismatch":mismatch,"missing":missing,"mean_score_change":sum(x["after"]-x["before"] for x in rows)/len(rows) if rows else None,"rows":rows,"note":"Entry-score sensitivity only; final score adjustments, strategy selection and profitability not replayed. Not eligible for activation."}

def register(app):
    from flask import request,jsonify
    from .alert_intelligence import connection
    @app.post("/alert-intelligence/weight-replay")
    def advisor_weight_replay():
        c=connection()
        try:
            result=replay(c,(request.get_json() or {}).get("patch"))
            ident=uuid.uuid4().hex
            c.execute("CREATE TABLE IF NOT EXISTS advisor_weight_experiments(id TEXT PRIMARY KEY, created TEXT, payload TEXT)")
            c.execute("INSERT INTO advisor_weight_experiments VALUES(?,?,?)",(ident,dt.datetime.now(dt.timezone.utc).isoformat(),json.dumps(result)));c.commit()
            return jsonify(id=ident,**result)
        except ValueError as e:return jsonify(error=str(e)),400
        finally:c.close()
