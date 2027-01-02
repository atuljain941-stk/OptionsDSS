"""Standalone leadership/base discovery; earlier strategy pages are separate."""
import json
from flask import Blueprint,jsonify,render_template,request
from ..services.leadership_bases import engine,service

bp=Blueprint('leadership_bases',__name__,url_prefix='/leadership-bases')


@bp.route('')
@bp.route('/')
def page():return render_template('leadership_bases.html')


@bp.route('/api/state')
def state():
    try:return jsonify(service.view(request.args.get('source_id')))
    except (ValueError,TypeError) as exc:return jsonify(error=str(exc)),400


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
        src=dict(id=(saved or {}).get('id',0),kind='leadership_bases',watchlist_id=str(body.get('watchlist_id') or ''),query_text=json.dumps(cfg),
                 refresh_before_run=body.get('refresh_before_run',True),run_session=body.get('run_session','always'),candle_session=cfg['session'])
        return jsonify(service.run(src,dry_run=True))
    except (ValueError,TypeError) as exc:return jsonify(error=str(exc)),400


@bp.route('/api/note',methods=['POST'])
def note():
    try:return jsonify(service.note(request.get_json(force=True) or {}))
    except (ValueError,TypeError,IndexError) as exc:return jsonify(error=str(exc)),400


@bp.route('/api/observations')
def observations():
    try:return jsonify(observations=service.observations(request.args.get('source_id'),request.args.get('limit',500)))
    except (ValueError,TypeError) as exc:return jsonify(error=str(exc)),400
