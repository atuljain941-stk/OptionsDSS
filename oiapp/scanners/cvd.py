"""Explicit provider validation and opt-in aggregated capture; no page-load fetch."""
import json
from flask import Blueprint,jsonify,render_template,request
from ..services import cvd as service
bp=Blueprint('cvd',__name__,url_prefix='/cvd')
@bp.get('')
@bp.get('/')
def page():return render_template('cvd.html')
@bp.get('/api/state')
def state():return jsonify(service.view(request.args.get('source_id')))
@bp.post('/api/settings')
def settings():
    try:return jsonify(service.save(request.get_json(silent=True)))
    except (ValueError,TypeError) as exc:return jsonify(error=str(exc)),400
@bp.post('/api/validate')
def validate():
    try:
        body=request.get_json(silent=True)
        if not isinstance(body,dict):raise ValueError('Expected CVD validation settings')
        cfg=service.config(body.get('config'));sid=body.get('source_id') or 0
        if sid:
            from .signal_notifier import get_source
            src=get_source(int(sid))
            if not src or src['kind']!='cvd_capture':raise ValueError('CVD source not found')
        return jsonify(service.run(dict(id=sid,query_text=json.dumps(cfg)),manual=True))
    except (ValueError,TypeError) as exc:return jsonify(error=str(exc)),400
