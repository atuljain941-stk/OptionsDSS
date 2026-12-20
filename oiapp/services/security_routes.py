"""Owner action approval endpoints. No HTTP password bootstrap or credential reveal."""
from flask import Blueprint,jsonify,request
from urllib.parse import urlsplit
from . import broker_policy,security_mfa,safe_sql

security_bp=Blueprint('owner_security',__name__,url_prefix='/connections/api/security')


@security_bp.get('/status')
def status():
    return jsonify(broker_policy.state())


def action(body):
    operation=body.get('operation')
    if operation=='sql_delete':
        payload=safe_sql.delete_payload(body.get('query'),body.get('confirm_all',False))
    elif operation=='execution_reconcile':
        import re
        ident=body.get('execution_id','');note=body.get('note','')
        if not isinstance(ident,str) or not re.fullmatch('[0-9a-f]{32}',ident) or not isinstance(note,str) or not 10<=len(note)<=500 or body.get('confirmed_flat') is not True:
            raise ValueError('Execution ID, reconciliation note and explicit flat-account confirmation required')
        payload=dict(execution_id=ident,note=note,confirmed_flat=True)
    elif operation=='broker_permissions':
        broker=body.get('broker');access=body.get('enabled');live=body.get('live_enabled',False)
        if broker not in broker_policy.BROKERS or type(access) is not bool or type(live) is not bool or (live and not access):
            raise ValueError('Invalid broker permissions')
        payload=dict(broker=broker,enabled=access,live_enabled=live,revision=broker_policy.state()['brokers'].get(broker,{}).get('revision',0))
    else:
        raise ValueError('Unsupported protected operation')
    return operation,payload


@security_bp.post('/challenge')
def challenge():
    body=request.get_json() or {}
    operation,payload=action(body)
    return jsonify(security_mfa.request_code(operation,payload,body.get('password')))


@security_bp.post('/execute')
def execute():
    body=request.get_json() or {}
    operation,payload=action(body)
    if operation=='sql_delete':
        result=safe_sql.delete(payload['query'],body.get('password'),body.get('challenge_id'),body.get('code'),confirm_all=payload['confirm_all'])
    elif operation=='execution_reconcile':
        broker_policy.verify_password(body.get('password'))
        security_mfa.consume(body.get('challenge_id'),body.get('code'),operation,payload)
        from .execution_journal import reconcile
        result=reconcile(payload['execution_id'],payload['note'])
    else:
        result=broker_policy.change(payload['broker'],payload['enabled'],payload['live_enabled'],
            password=body.get('password'),challenge_id=body.get('challenge_id'),code=body.get('code'))
    return jsonify(result)


def install_request_guards(app):
    @app.before_request
    def protect():
        path=request.path.lower()
        if request.method not in ('GET','HEAD','OPTIONS'):
            origin=request.headers.get('Origin')
            if origin and urlsplit(origin).netloc!=request.host:
                return jsonify(error='Cross-origin state changes are not allowed'),403
        if any(x in path for x in ('access_token_reveal','secret_reveal','token_reveal')):
            return jsonify(error='Credential reveal endpoints are disabled'),403
        broker='schwab' if path.startswith(('/schwab','/api/schwab','/auto-trading/schwab')) else 'icici' if path.startswith(('/icici','/api/icici')) else None
        if broker:
            # Local status and disabling remain reachable without broker I/O.
            if path.endswith(('/live_trading/status','/connection_status','/live_trading/toggle')):
                return None
            if not broker_policy.enabled(broker):
                return jsonify(error=f'{broker.upper()} disabled; enable through Connections with password and Telegram approval'),403

    @app.errorhandler(PermissionError)
    def denied(exc):
        return jsonify(error=str(exc)),403



@security_bp.errorhandler(ValueError)
@security_bp.errorhandler(TypeError)
def invalid(exc):
    return jsonify(error=str(exc)),400


@security_bp.get('/executions')
def executions():
    from .execution_journal import initialize
    initialize()
    with broker_policy.connection() as c:
        batches=[dict(x) for x in c.execute('SELECT * FROM execution_batches ORDER BY created DESC LIMIT 50')]
        submissions=[dict(x) for x in c.execute('SELECT * FROM execution_submissions ORDER BY updated DESC LIMIT 100')]
    return jsonify(batches=batches,submissions=submissions)
