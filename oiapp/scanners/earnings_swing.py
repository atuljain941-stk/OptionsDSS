"""Read-only page loads; explicit POSTs run background previews or save inputs."""
import json
import math
from datetime import datetime, timezone
from uuid import uuid4
from flask import Blueprint, jsonify, render_template, request, Response
from ..services.earnings_swing import data, store, engine, research, service, calendar

bp = Blueprint('earnings_swing', __name__, url_prefix='/earnings-swing')


@bp.get('/')
def page():
    return render_template('earnings_swing.html')


@bp.get('/status')
def status():
    with store.connect() as c:
        lists = [dict(x) for x in c.execute('SELECT id,name FROM watchlists ORDER BY name')]
        fields = ('symbol','direction','state','earnings_age','information','rs','levels','trigger','entry','invalidation',
                  'target','instrument_summary','underlying_rr','planned_rr','evidence','freshness','execution_status',
                  'lifecycle_id','evaluated_at','entry_eligible','current_entry','current_underlying_rr')
        rows = [{k:v for k,v in json.loads(x[0]).items() if k in fields}
                for x in c.execute('SELECT body FROM es_lifecycle ORDER BY updated DESC LIMIT 200')]
        runs = [dict(x) for x in c.execute('SELECT id,source_id,started,finished,status FROM es_runs ORDER BY started DESC LIMIT 20')]
        events = [dict(x) for x in c.execute('SELECT id,symbol,event_time,available_at,received_at,source FROM es_events ORDER BY received_at DESC LIMIT 100')]
    from .signal_notifier import list_sources,get_config
    return jsonify(watchlists=lists,rows=rows,runs=runs,events=events,defaults=engine.DEFAULT,
                   schedules=[x for x in list_sources() if x['kind']=='earnings_swing'],
                   global_enabled=get_config()['enabled'],research=research.summary(),capabilities=data.CAPABILITIES)


@bp.post('/events')
def event_import():
    return jsonify(id=store.ingest_event(body(),datetime.now(timezone.utc))),201


@bp.post('/snapshots')
def snapshot_import():
    return jsonify(id=data.ingest_snapshot(body(),datetime.now(timezone.utc))),201


@bp.post('/schedule')
def schedule():
    payload = body()
    cfg = engine.policy(payload.get('config',{}))
    if not data.symbols(payload['watchlist_id']):
        raise ValueError('Select a nonempty saved watchlist')
    from .signal_notifier import create_source
    saved = create_source(dict(kind='earnings_swing',label=str(payload.get('label') or 'Earnings continuation'),
                               watchlist_id=payload['watchlist_id'],query_text=store.dumps(cfg),
                               interval_sec=max(60,int(payload.get('interval_sec',900))),enabled=False))
    return jsonify(saved),201


@bp.post('/jobs')
def jobs():
    payload = body()
    action = payload['action']
    if action not in ('preview','outcomes','learn'):
        raise ValueError('Unknown job action')
    source = None
    if action=='preview':
        cfg = engine.policy(payload.get('config',{}))
        source = dict(watchlist_id=payload['watchlist_id'],query_text=store.dumps(cfg))
    return jsonify(id=service.start_job(action,source)),202


@bp.get('/jobs/<ident>')
def job(ident):
    with store.connect() as c:
        row = c.execute('SELECT * FROM es_runs WHERE id=?',(ident,)).fetchone()
    return (jsonify(dict(row)) if row else (jsonify(error='Job not found'),404))


@bp.get('/history/<ident>')
def history(ident):
    with store.connect() as c:
        records = [dict(x) for x in c.execute('SELECT * FROM es_evaluations WHERE lifecycle_id=? ORDER BY captured DESC LIMIT 50',(ident,))]
        alerts = [dict(x) for x in c.execute('SELECT * FROM es_notifications WHERE lifecycle_id=? ORDER BY created',(ident,))]
        positions = [dict(x) for x in c.execute('SELECT * FROM es_positions WHERE lifecycle_id=? ORDER BY captured',(ident,))]
    return jsonify(evaluations=records,notifications=alerts,positions=positions,note='Latest 50 decisions; export includes complete history')


@bp.get('/export.jsonl')
def export():
    def generate():
        # A streaming read snapshot preserves point-in-time audit data without a huge response allocation.
        with store.connect() as c:
            for table in ('es_events','es_market_snapshots','es_evaluations','es_lifecycle','es_notifications','es_positions','es_position_events','es_provider_attempts','es_outcomes','es_rejected_outcomes','es_learning_runs','es_models'):
                for row in c.execute('SELECT * FROM '+table):
                    yield store.dumps(dict(table=table,record=dict(row)))+'\n'
    return Response(generate(),mimetype='application/x-ndjson',headers={'Content-Disposition':'attachment; filename=earnings_swing_history.jsonl'})


@bp.post('/positions')
def position():
    payload = body()
    kind = payload['kind']
    if kind not in ('actual','hypothetical') or payload.get('status') not in ('open','closed'):
        raise ValueError('Specify actual/hypothetical and open/closed')
    if kind=='actual' and payload.get('user_confirmed') is not True:
        raise ValueError('Actual positions require explicit user-confirmed fills')
    for key in ('entry_price','quantity','max_loss','fees'):
        value = float(payload[key])
        if not math.isfinite(value) or value<0 or (key in ('quantity','entry_price') and value==0):
            raise ValueError('Invalid '+key)
        payload[key] = value
    if not payload.get('instrument') or not payload.get('source'):
        raise ValueError('Instrument and fill source required')
    now = calendar.iso(datetime.now(timezone.utc))
    ident = str(payload.get('position_id') or uuid4().hex)
    with store.connect() as c:
        life = c.execute('SELECT body FROM es_lifecycle WHERE id=?',(payload['lifecycle_id'],)).fetchone()
        if not life:
            raise ValueError('Unknown lifecycle')
        row = json.loads(life[0])
        payload.update(symbol=row['symbol'],sector=row.get('sector'))
        existing = c.execute('SELECT lifecycle_id,kind FROM es_positions WHERE id=?',(ident,)).fetchone()
        if existing and tuple(existing)!=(payload['lifecycle_id'],kind):
            raise ValueError('Position identity belongs to another lifecycle or position kind')
        c.execute('''INSERT INTO es_positions VALUES(?,?,?,?,?) ON CONFLICT(id) DO UPDATE
          SET captured=excluded.captured,body=excluded.body''',(ident,payload['lifecycle_id'],kind,now,store.dumps(payload)))
        c.execute('INSERT INTO es_position_events VALUES(?,?,?,?)',(uuid4().hex,ident,now,store.dumps(payload)))
    if kind=='actual':
        with store.connect() as c:
            remaining = c.execute("SELECT count(*) FROM es_positions WHERE lifecycle_id=? AND kind='actual' AND json_extract(body,'$.status')='open'", (payload['lifecycle_id'],)).fetchone()[0]
        row['state'] = 'ACTIVE' if remaining else 'CLOSED'
        row['holding_status'] = 'User-confirmed actual holding' if remaining else 'User-confirmed closed holding'
        store.record('position-'+uuid4().hex,row['source_id'],row,datetime.now(timezone.utc),notify=False)
    return jsonify(position_id=ident),201


def body():
    data = request.get_json(silent=True)
    if not isinstance(data,dict):
        raise ValueError('Expected a JSON object')
    return data


@bp.errorhandler(ValueError)
@bp.errorhandler(KeyError)
@bp.errorhandler(TypeError)
def invalid(exc):
    return jsonify(error=str(exc)[:240]),400


@bp.errorhandler(RuntimeError)
def busy(exc):
    return jsonify(error=str(exc)[:240]),409
