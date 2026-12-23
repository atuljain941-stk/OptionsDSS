"""Authoritative broker access, independent of old UI toggles and credentials.

Fresh installs/migrations keep Schwab and ICICI disabled. Only a local CLI can
set/reset the owner password; HTTP can never claim an unconfigured install.
"""
from contextlib import closing, contextmanager
from datetime import datetime, timezone, timedelta
import sqlite3
from urllib.parse import urlsplit

BROKERS = ('schwab','icici')


@contextmanager
def connection(path=None):
    if path is None:
        from ..config import DB_PATH
        path = DB_PATH
    with closing(sqlite3.connect(path,timeout=3)) as c:
        c.row_factory = sqlite3.Row
        with c:
            yield c


def initialize(path=None):
    with connection(path) as c:
        c.execute('CREATE TABLE IF NOT EXISTS broker_security_migrations(version INTEGER PRIMARY KEY,applied TEXT NOT NULL)')
        c.execute('''CREATE TABLE IF NOT EXISTS broker_owner_security (
            id INTEGER PRIMARY KEY CHECK(id=1), password_hash TEXT, failed_attempts INTEGER NOT NULL DEFAULT 0,
            locked_until TEXT, mfa_destination_hash TEXT, updated TEXT NOT NULL)''')
        c.execute('''CREATE TABLE IF NOT EXISTS broker_access (
            broker TEXT PRIMARY KEY, enabled INTEGER NOT NULL DEFAULT 0,
            live_enabled INTEGER NOT NULL DEFAULT 0, updated TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0)''')
        c.execute('''CREATE TABLE IF NOT EXISTS broker_access_audit (
            id INTEGER PRIMARY KEY, stamp TEXT NOT NULL, broker TEXT, action TEXT NOT NULL)''')
        now = datetime.now(timezone.utc).isoformat()
        c.execute('INSERT OR IGNORE INTO broker_security_migrations VALUES(1,?)',(now,))
        c.execute('INSERT OR IGNORE INTO broker_owner_security(id,updated) VALUES(1,?)',(now,))
        for name in BROKERS:
            created=c.execute('INSERT OR IGNORE INTO broker_access(broker,enabled,live_enabled,updated) VALUES(?,0,0,?)',(name,now)).rowcount
            if created:
                table='schwab_auto_trading_config' if name=='schwab' else 'icici_config'
                columns={x[1] for x in c.execute('PRAGMA table_info('+table+')')}
                if 'live_trading_enabled' in columns:
                    c.execute('UPDATE '+table+' SET live_trading_enabled=0')


def state(path=None):
    # Deliberately no password/hash/credentials in a status response.
    try:
        with connection(path) as c:
            row = c.execute('SELECT password_hash IS NOT NULL configured,mfa_destination_hash IS NOT NULL enrolled FROM broker_owner_security WHERE id=1').fetchone()
            brokers = {x['broker']:dict(enabled=x['enabled']==1,live_enabled=x['live_enabled']==1,revision=x['revision'])
                       for x in c.execute('SELECT broker,enabled,live_enabled,revision FROM broker_access')}
        return dict(password_configured=bool(row and row[0]),telegram_enrolled=bool(row and row[1]),provider='tastytrade',brokers=brokers)
    except sqlite3.Error:
        return dict(password_configured=False,provider='tastytrade',brokers={name:dict(enabled=False,live_enabled=False) for name in BROKERS})


def enabled(broker, live=False, path=None):
    if broker not in BROKERS:
        return False
    data = state(path)
    row = data['brokers'].get(broker,{})
    return bool(data['password_configured'] and row.get('enabled') and (not live or row.get('live_enabled')))


def require(broker, live=False, path=None):
    if not enabled(broker,live,path):
        raise PermissionError(f'{broker.upper()} {"live trading" if live else "access"} disabled; use Connections with the owner password')


def set_password(password,path=None):
    """Local-only administrative operation. A reset also disables both brokers."""
    if not isinstance(password,str) or not 12<=len(password)<=256:
        raise ValueError('Use an owner passphrase of 12–256 characters')
    from werkzeug.security import generate_password_hash
    value = generate_password_hash(password)
    initialize(path)
    now = datetime.now(timezone.utc).isoformat()
    from .security_mfa import destination_fingerprint,initialize as initialize_mfa
    initialize_mfa(path)
    fingerprint = destination_fingerprint(path)
    with connection(path) as c:
        c.execute('UPDATE broker_owner_security SET mfa_destination_hash=? WHERE id=1',(fingerprint,))
        c.execute('UPDATE broker_owner_security SET password_hash=?,failed_attempts=0,locked_until=NULL,updated=? WHERE id=1',(value,now))
        c.execute('UPDATE broker_access SET enabled=0,live_enabled=0,revision=revision+1,updated=?',(now,))
        c.execute('UPDATE security_challenges SET used_at=? WHERE used_at IS NULL',(now,))
        c.execute('INSERT INTO broker_access_audit(stamp,action) VALUES(?,?)',(now,'owner_password_set_brokers_disabled'))


def change(broker, access, live=False, password=None, path=None, challenge_id=None, code=None):
    if broker not in BROKERS or type(access) is not bool or type(live) is not bool:
        raise ValueError('Choose schwab/icici and explicit boolean switches')
    if live and not access:
        raise ValueError('Live trading requires enabled broker access')
    initialize(path)
    current=state(path)['brokers'].get(broker,{})
    if access and (not current.get('enabled') or live):
        verify_password(password,path)
        from .security_mfa import consume
        consume(challenge_id,code,'broker_permissions',dict(broker=broker,enabled=access,live_enabled=live,revision=current.get('revision',0)),path)
    now = datetime.now(timezone.utc)
    with connection(path) as c:
        c.execute('BEGIN IMMEDIATE')
        changed=c.execute('UPDATE broker_access SET enabled=?,live_enabled=?,revision=revision+1,updated=? WHERE broker=? AND revision=?',
                          (int(access),int(live),now.isoformat(),broker,current.get('revision',0))).rowcount
        if not changed:
            raise PermissionError('Permissions changed while approval was pending; request a new code')
        c.execute('INSERT INTO broker_access_audit(stamp,broker,action) VALUES(?,?,?)',
                  (now.isoformat(),broker,'disabled' if not access else 'live_enabled' if live else 'access_enabled_live_off'))
    return state(path)


def check_transport(method,url):
    """No automatic broker fallback. Tastytrade is data-only at transport level."""
    parsed = urlsplit(str(url))
    host = (parsed.hostname or '').lower()
    name = 'schwab' if host=='schwabapi.com' or host.endswith('.schwabapi.com') else 'icici' if host=='icicidirect.com' or host.endswith('.icicidirect.com') else None
    if name:
        require(name)
        if str(method).upper() not in ('GET','HEAD','OPTIONS') and ('order' in parsed.path.lower()):
            require(name,live=True)
            if str(method).upper() in ('POST','PUT','PATCH'):
                from .execution_journal import CURRENT
                if not CURRENT.get():
                    raise PermissionError('Use the tracked position workflow for live orders')
    if (host=='tastytrade.com' or host.endswith('.tastytrade.com')) and 'order' in parsed.path.lower() and str(method).upper() not in ('GET','HEAD','OPTIONS'):
        raise PermissionError('Tastytrade is configured for data only; order execution is disabled')
    if host=='yahoo.com' or host.endswith('.yahoo.com') or host=='yahooapis.com' or host.endswith('.yahooapis.com'):
        from .price_fallback import transport_allowed
        if not transport_allowed(method, host, parsed.path):
            raise PermissionError('Yahoo access is limited to the scoped price/candle fallback')


def install_transport_guards():
    """Cover direct requests, SDK sessions and legacy curl-based Yahoo clients."""
    from functools import wraps
    def wrap(cls):
        original = cls.request
        if getattr(original,'_oiapp_broker_policy',False):
            return
        @wraps(original)
        def guarded(self,method,url,*args,**kwargs):
            from urllib.parse import urljoin
            check_transport(method,urljoin(str(getattr(self,'base_url','')),str(url)))
            return original(self,method,url,*args,**kwargs)
        guarded._oiapp_broker_policy = True
        cls.request = guarded
    import requests
    wrap(requests.Session)
    try:
        import httpx
        wrap(httpx.Client)
        original = httpx.AsyncClient.request
        if not getattr(original,'_oiapp_broker_policy',False):
            @wraps(original)
            async def guarded(self,method,url,*args,**kwargs):
                from urllib.parse import urljoin
                check_transport(method,urljoin(str(getattr(self,'base_url','')),str(url)))
                return await original(self,method,url,*args,**kwargs)
            guarded._oiapp_broker_policy = True
            httpx.AsyncClient.request = guarded
    except ImportError:
        pass
    try:
        from curl_cffi.requests import Session
        wrap(Session)
    except ImportError:
        pass


def verify_password(password,path=None):
    from werkzeug.security import check_password_hash
    now=datetime.now(timezone.utc)
    failure=None
    with connection(path) as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT * FROM broker_owner_security WHERE id=1').fetchone()
        if not row or not row['password_hash']:
            failure='Owner password is not configured; run local setup first'
        elif row['locked_until'] and datetime.fromisoformat(row['locked_until'])>now:
            failure='Owner verification temporarily locked; try again in five minutes'
        elif not isinstance(password,str) or len(password)>256 or not check_password_hash(row['password_hash'],password):
            attempts=row['failed_attempts']+1
            c.execute('UPDATE broker_owner_security SET failed_attempts=?,locked_until=? WHERE id=1',
                (attempts,(now+timedelta(minutes=5)).isoformat() if attempts>=5 else None))
            failure='Incorrect owner password'
        else:
            c.execute('UPDATE broker_owner_security SET failed_attempts=0,locked_until=NULL WHERE id=1')
    if failure:
        raise PermissionError(failure)

