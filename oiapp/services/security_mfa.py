"""Single-use Telegram approval, bound to the exact requested operation."""
from datetime import datetime, timezone, timedelta
import hashlib
import json
import os
import secrets
from uuid import uuid4
from . import broker_policy as policy


def initialize(path=None):
    with policy.connection(path) as c:
        c.execute('''CREATE TABLE IF NOT EXISTS security_challenges(id TEXT PRIMARY KEY,
            operation TEXT NOT NULL,payload_hash TEXT NOT NULL,code_hash TEXT NOT NULL,
            created TEXT NOT NULL,expires TEXT NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,
            used_at TEXT,delivered INTEGER NOT NULL DEFAULT 0)''')


def payload_hash(payload):
    return hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(',',':')).encode()).hexdigest()


def destination(path=None):
    values={}
    try:
        with policy.connection(path) as c:
            values=dict(c.execute("SELECT key,value FROM app_settings WHERE key IN ('telegram_bot_token','telegram_chat_id')"))
    except Exception:
        pass
    return ((values.get('telegram_bot_token') or os.getenv('TELEGRAM_BOT_TOKEN','')).strip(),
            (values.get('telegram_chat_id') or os.getenv('TELEGRAM_CHAT_ID','')).strip())


def destination_fingerprint(path=None):
    token,chat=destination(path)
    return payload_hash([token,chat]) if token and chat else None


def deliver(token,chat,message):
    from urllib.request import Request,urlopen
    from urllib.parse import urlencode
    request=Request('https://api.telegram.org/bot'+token+'/sendMessage',
        data=urlencode(dict(chat_id=chat,text=message,disable_web_page_preview='true')).encode(),
        headers={'Content-Type':'application/x-www-form-urlencoded'})
    with urlopen(request,timeout=20) as response:
        result=json.loads(response.read())
    return result.get('ok') is True


def request_code(operation,payload,password,path=None,sender=None):
    if operation not in ('sql_delete','broker_permissions','execution_reconcile'):
        raise ValueError('Unsupported protected operation')
    policy.verify_password(password,path)
    initialize(path)
    token,chat=destination(path)
    fingerprint=payload_hash([token,chat]) if token and chat else None
    now=datetime.now(timezone.utc)
    with policy.connection(path) as c:
        enrolled=c.execute('SELECT mfa_destination_hash FROM broker_owner_security WHERE id=1').fetchone()[0]
        if not enrolled or not fingerprint or enrolled!=fingerprint:
            raise PermissionError('Trusted Telegram destination is not enrolled or has changed. Run local owner setup after configuring Telegram.')
        c.execute('BEGIN IMMEDIATE')
        last=c.execute('SELECT created FROM security_challenges ORDER BY created DESC LIMIT 1').fetchone()
        if last and (now-datetime.fromisoformat(last[0])).total_seconds()<60:
            raise PermissionError('Wait 60 seconds before requesting another Telegram code')
        code=f'{secrets.randbelow(1000000):06d}'
        from werkzeug.security import generate_password_hash
        ident=uuid4().hex
        expires=(now+timedelta(minutes=5)).isoformat()
        # One active approval per owner. Never persist the plaintext code.
        c.execute('UPDATE security_challenges SET used_at=? WHERE used_at IS NULL',(now.isoformat(),))
        c.execute('INSERT INTO security_challenges(id,operation,payload_hash,code_hash,created,expires) VALUES(?,?,?,?,?,?)',
                  (ident,operation,payload_hash(payload),generate_password_hash(code),now.isoformat(),expires))
    description=json.dumps(payload,sort_keys=True,ensure_ascii=False)
    message=f'OptionsDSS approval\nOperation: {operation}\n{description}\nCode: {code}\nExpires in 5 minutes. One use for this exact operation only. Ignore if you did not request it.'
    try:
        delivered=bool((sender or deliver)(token,chat,message))
    except Exception:
        delivered=False  # Never return URLs, bot tokens, response bodies or codes.
    with policy.connection(path) as c:
        c.execute('UPDATE security_challenges SET delivered=? WHERE id=?',(int(delivered),ident))
    if not delivered:
        raise PermissionError('Telegram delivery failed; no approval was granted')
    return dict(challenge_id=ident,expires_at=expires)


def consume(ident,code,operation,payload,path=None):
    from werkzeug.security import check_password_hash
    now=datetime.now(timezone.utc)
    failure=None
    with policy.connection(path) as c:
        c.execute('BEGIN IMMEDIATE')
        row=c.execute('SELECT * FROM security_challenges WHERE id=?',(str(ident or ''),)).fetchone()
        if not row or row['used_at'] or not row['delivered'] or datetime.fromisoformat(row['expires'])<=now or row['attempts']>=5:
            failure='Approval is missing, expired, used, or locked'
        elif row['operation']!=operation or row['payload_hash']!=payload_hash(payload):
            failure='Approval does not match this exact operation'
            c.execute('UPDATE security_challenges SET attempts=attempts+1 WHERE id=?',(ident,))
        elif not isinstance(code,str) or len(code)!=6 or not check_password_hash(row['code_hash'],code):
            failure='Incorrect Telegram code'
            c.execute('UPDATE security_challenges SET attempts=attempts+1 WHERE id=?',(ident,))
        else:
            c.execute('UPDATE security_challenges SET used_at=? WHERE id=?',(now.isoformat(),ident))
    if failure:
        raise PermissionError(failure)
