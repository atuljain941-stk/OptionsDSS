"""EMA Context child tab under Level Trades. Manual previews never publish."""
from flask import Blueprint,jsonify,render_template,request
from ..services import ema_context as service

bp=Blueprint('ema_context',__name__,url_prefix='/ema-context')


@bp.route('')
@bp.route('/')
def page():return render_template('ema_context.html')


@bp.route('/api/state')
def state():
    try:return jsonify(service.view(request.args.get('source_id')))
    except (TypeError,ValueError) as exc:return jsonify(error=str(exc)),400


@bp.route('/api/settings',methods=['POST'])
def settings():
    try:return jsonify(service.save(request.get_json(silent=True)))
    except (TypeError,ValueError) as exc:return jsonify(error=str(exc)),400


@bp.route('/api/preview',methods=['POST'])
def preview():
    try:
        body=request.get_json(silent=True)
        if not isinstance(body,dict):raise ValueError('Expected preview settings')
        cfg=service.config(body.get('config',{}))
        src=dict(id=0,kind='ema_context',watchlist_id=body.get('watchlist_id') or '',query_text=__import__('json').dumps(cfg),refresh_before_run=True)
        return jsonify(service.run(src,dry_run=True,scheduled=False))
    except (TypeError,ValueError) as exc:return jsonify(error=str(exc)),400
