"""Dedicated Price Action 10 page; previews cannot publish notifications."""
import json
from flask import Blueprint,jsonify,render_template,request
from ..services.price_action10 import service,engine,playbook
bp=Blueprint('price_action10',__name__,url_prefix='/price-action-10')

@bp.route('')
@bp.route('/')
def page():return render_template('price_action10.html')

@bp.route('/api/state')
def state():
    try:return jsonify(service.view(request.args.get('source_id')))
    except (ValueError,TypeError) as exc:return jsonify(error=str(exc)),400

@bp.route('/api/playbook')
def rules():return jsonify(playbook.document())

@bp.route('/api/settings',methods=['POST'])
def settings():
    try:return jsonify(service.save(request.get_json(silent=True)))
    except (ValueError,TypeError) as exc:return jsonify(error=str(exc)),400

@bp.route('/api/preview',methods=['POST'])
def preview():
    try:
        body=request.get_json(silent=True)
        if not isinstance(body,dict):raise ValueError('Expected settings')
        cfg=engine.config(body.get('config'));saved=service.source(body['source_id']) if body.get('source_id') else None
        src=dict(id=0,kind='pa10',watchlist_id=str(body.get('watchlist_id') or ''),query_text=json.dumps(cfg),refresh_before_run=(saved or {}).get('refresh_before_run',True))
        return jsonify(service.run(src,dry_run=True))
    except (ValueError,TypeError) as exc:return jsonify(error=str(exc)),400

