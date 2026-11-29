"""Opt-in, credential-free events and durable notification delivery."""
import hashlib
import http.client
import ipaddress
import json
import re
import secrets
import socket
import ssl
import threading
import time
from urllib.parse import urlsplit

from .errors import AppError


MESSAGES = {
    'release_found': '发现新资源',
    'cloud_ready': '115 转存完成',
    'vps_ready': 'VPS 入库完成',
    'strm_ready': 'STRM 入库完成',
    'episodes_missing': '缺集或合集不完整',
    'naming_failed': '文件整理需要核对',
    'cookie_expired': '115 CK 已失效',
    'rss_failed': 'RSS 连续读取失败',
    'alist_failed': 'AList 连接异常',
    'sonarr_failed': 'Sonarr 连接异常',
    'media_refresh_failed': '媒体库刷新失败',
    'update_applied': '系统更新完成',
    'update_failed': '系统更新失败',
    'update_rolled_back': '系统已恢复旧版本',
    'service_recovered': '服务已恢复',
    'test': '通知测试',
}
CHANNELS = ('inbox', 'telegram', 'webhook')
KEY = 'notification_configuration'
SCHEMA = '''
CREATE TABLE IF NOT EXISTS notification_events (
 id TEXT PRIMARY KEY, event TEXT NOT NULL, dedupe TEXT NOT NULL UNIQUE,
 created_at REAL NOT NULL, inbox INTEGER NOT NULL, read_at REAL);
CREATE TABLE IF NOT EXISTS notification_delivery (
 event_id TEXT NOT NULL REFERENCES notification_events(id) ON DELETE CASCADE,
 channel TEXT NOT NULL, revision TEXT NOT NULL, state TEXT NOT NULL,
 due_at REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, lease TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(event_id,channel));
CREATE INDEX IF NOT EXISTS notification_due ON notification_delivery(state,due_at);
CREATE TABLE IF NOT EXISTS notification_health (
 key TEXT PRIMARY KEY, failures INTEGER NOT NULL, incident TEXT NOT NULL, updated_at REAL NOT NULL);
'''


def configuration(store, db=None):
    if db is None:
        value = store.setting(KEY)
    else:
        row = db.execute('SELECT value FROM settings WHERE key=?', (KEY,)).fetchone()
        value = row['value'] if row else None
    if not value:
        return {}
    try:
        return json.loads(store.decrypt(value))
    except (AppError, ValueError):
        return {}


def enqueue(store, db, event, subject, *, channels=None, now=None, config=None):
    if event not in MESSAGES:
        return
    config = configuration(store, db) if config is None else config
    selected = [kind for kind in (channels or CHANNELS) if config.get(kind, {}).get('enabled')
                and (event == 'test' or event in config[kind]['events'])]
    if not selected:
        return
    now = time.time() if now is None else now
    # Subjects are never stored or sent: they can identify a source or user task.
    dedupe = hashlib.sha256(f'{event}:{subject}'.encode()).hexdigest()
    event_id = secrets.token_hex(16)
    created = db.execute('INSERT OR IGNORE INTO notification_events VALUES(?,?,?,?,?,NULL)',
                         (event_id, event, dedupe, now, int('inbox' in selected)))
    if not created.rowcount:
        return
    for kind in selected:
        if kind != 'inbox':
            db.execute('INSERT INTO notification_delivery(event_id,channel,revision,state,due_at) VALUES(?,?,?,?,?)',
                       (event_id, kind, config[kind]['revision'], 'pending', now))
    db.execute('DELETE FROM notification_events WHERE created_at<?', (now - 14 * 86400,))
    db.execute('DELETE FROM notification_events WHERE id IN (SELECT id FROM notification_events ORDER BY created_at DESC,id LIMIT -1 OFFSET 5000)')


def emit(store, event, subject):
    import sqlite3
    try:
        with store.transaction() as db:
            enqueue(store, db, event, subject)
    except sqlite3.Error:
        pass  # A notification cannot invalidate a completed media operation.


def report_health(store, event, subject, healthy, threshold=2):
    """Emit once per incident and on recovery; keep counters across restarts."""
    now = time.time()
    with store.transaction() as db:
        config = configuration(store, db)
        if not any(c.get('enabled') and ({event, 'service_recovered'} & set(c['events'])) for c in config.values()):
            return
        key = hashlib.sha256(f'{event}:{subject}'.encode()).hexdigest()
        row = db.execute('SELECT failures,incident FROM notification_health WHERE key=?', (key,)).fetchone()
        if healthy:
            if row and row['incident']:
                enqueue(store, db, 'service_recovered', row['incident'], now=now, config=config)
            if row:
                db.execute('DELETE FROM notification_health WHERE key=?', (key,))
            return
        failures = min((row['failures'] if row else 0) + 1, threshold)
        incident = row['incident'] if row else ''
        if failures == threshold and not incident:
            incident = secrets.token_hex(16)
            enqueue(store, db, event, incident, now=now, config=config)
        db.execute('INSERT OR REPLACE INTO notification_health VALUES(?,?,?,?)', (key, failures, incident, now))
        db.execute('DELETE FROM notification_health WHERE updated_at<?', (now-14*86400,))


def webhook_parts(value):
    if (not isinstance(value, str) or len(value) > 2048 or not value.isascii()
            or any(c.isspace() or ord(c) < 32 for c in value) or '\\' in value):
        raise AppError('INVALID_WEBHOOK', '请输入公网 HTTPS Webhook')
    try:
        url = urlsplit(value)
        if (url.scheme == 'https' and url.hostname and url.port in (None, 443)
                and url.username is None and url.password is None and not url.fragment
                and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9.-]*', url.hostname)
                and '.' in url.hostname and not url.hostname.endswith('.')):
            return url
    except ValueError:
        pass
    raise AppError('INVALID_WEBHOOK', '请输入公网 HTTPS Webhook')


class PublicHTTPS(http.client.HTTPSConnection):
    """Pin each connection to a checked public address; keep normal TLS hostname checks."""
    def connect(self):
        addresses = socket.getaddrinfo(self.host, self.port, type=socket.SOCK_STREAM)
        if not addresses or any(not ipaddress.ip_address(item[4][0]).is_global
                                or ipaddress.ip_address(item[4][0]).is_multicast
                                or getattr(ipaddress.ip_address(item[4][0]), 'ipv4_mapped', None)
                                for item in addresses):
            raise OSError('Non-public notification endpoint')
        for family, kind, proto, _, address in addresses[:4]:
            raw = None
            try:
                raw = socket.socket(family, kind, proto)
                raw.settimeout(self.timeout)
                raw.connect(address)
                self.sock = self._context.wrap_socket(raw, server_hostname=self.host)
                return
            except OSError:
                if raw is not None:
                    raw.close()
        raise OSError('Notification endpoint unavailable')


def send(kind, config, event_id, event):
    if kind == 'telegram':
        host, path = 'api.telegram.org', '/bot'+config['secret']+'/sendMessage'
        body = {'chat_id': config['chat_id'], 'text': MESSAGES[event]}
    else:
        url = webhook_parts(config['secret'])
        host, path = url.hostname, (url.path or '/')+('?' + url.query if url.query else '')
        body = {'id': event_id, 'event': event, 'message': MESSAGES[event]}
    conn = PublicHTTPS(host, timeout=4, context=ssl.create_default_context())
    try:
        conn.request('POST', path, json.dumps(body, ensure_ascii=False).encode(),
                     {'Content-Type': 'application/json', 'Idempotency-Key': event_id})
        with conn.getresponse() as response:
            if not 200 <= response.status < 300:
                return False
            if kind == 'telegram':
                result = json.loads(response.read(16385))
                return isinstance(result, dict) and result.get('ok') is True
            return True
    finally:
        conn.close()


class Notifications:
    def __init__(self, store, *, sender=send):
        self.store, self.sender = store, sender
        self.lock = threading.Lock()

    def status(self):
        config = configuration(self.store)
        return {'events': {key: value for key, value in MESSAGES.items() if key != 'test'},
                'channels': {kind: {'enabled': config.get(kind, {}).get('enabled', False),
                                    'configured': bool(config.get(kind, {}).get('secret') or (kind == 'inbox' and kind in config)),
                                    'events': config.get(kind, {}).get('events', [])} for kind in CHANNELS},
                'deliveries': self.store.all("SELECT d.event_id id,d.channel,d.state,d.attempts,e.event,e.created_at FROM notification_delivery d JOIN notification_events e ON e.id=d.event_id ORDER BY e.created_at DESC LIMIT 20")}

    def configure(self, body):
        kind = body.get('channel')
        events = body.get('events')
        enabled = body.get('enabled')
        secret = body.get('secret', '')
        chat_id = body.get('chat_id', '')
        if (not isinstance(kind, str) or kind not in CHANNELS or type(enabled) is not bool
                or not isinstance(events, list) or len(events) > len(MESSAGES)
                or any(not isinstance(event, str) or event not in MESSAGES or event == 'test' for event in events)
                or not isinstance(secret, str) or not isinstance(chat_id, str)):
            raise AppError('INVALID_NOTIFICATION', '通知设置无效')
        with self.lock, self.store.transaction() as db:
            config = configuration(self.store, db)
            prior = config.get(kind, {})
            secret = secret.strip() or prior.get('secret', '')
            chat_id = chat_id.strip() or prior.get('chat_id', '')
            if kind == 'telegram' and (enabled or secret or chat_id):
                if not re.fullmatch(r'\d{3,20}:[A-Za-z0-9_-]{20,100}', secret) or not re.fullmatch(r'-?\d{1,20}|@[A-Za-z0-9_]{5,32}', chat_id):
                    raise AppError('INVALID_TELEGRAM', '请填写 Bot Token 和聊天 ID')
            elif kind == 'webhook' and (enabled or secret):
                webhook_parts(secret)
            if kind != 'telegram':
                chat_id = ''
            if kind == 'inbox':
                secret = ''
            item = {'enabled': enabled, 'events': sorted(set(events)), 'secret': secret, 'chat_id': chat_id}
            if all(prior.get(k) == v for k, v in item.items()):
                return {'success': True}
            config[kind] = {**item, 'revision': secrets.token_hex(12)}
            db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',
                       (KEY, self.store.encrypt(json.dumps(config))))
            db.execute("UPDATE notification_delivery SET state='canceled' WHERE channel=? AND state IN ('pending','sending')", (kind,))
        return {'success': True}

    def inbox(self):
        rows = self.store.all('SELECT id,event,created_at,read_at FROM notification_events WHERE inbox=1 AND created_at>? ORDER BY created_at DESC LIMIT 100', (time.time()-14*86400,))
        return {'items': [{**row, 'message': MESSAGES[row['event']]} for row in rows]}

    def mark_read(self, ident):
        if not isinstance(ident, str) or (ident and not re.fullmatch(r'[a-f0-9]{32}',ident)):
            raise AppError('INVALID_NOTIFICATION', '通知编号无效')
        with self.store.transaction() as db:
            if ident:
                db.execute('UPDATE notification_events SET read_at=? WHERE id=? AND inbox=1 AND read_at IS NULL', (time.time(), ident))
            else:
                db.execute('UPDATE notification_events SET read_at=? WHERE inbox=1 AND read_at IS NULL', (time.time(),))
        return {'success': True}

    def retry(self, ident, kind):
        if not isinstance(ident,str) or not re.fullmatch(r'[a-f0-9]{32}',ident) or kind not in CHANNELS[1:]:
            raise AppError('INVALID_NOTIFICATION','通知编号无效')
        with self.lock,self.store.transaction() as db:
            current=configuration(self.store,db).get(kind,{})
            result=db.execute("""UPDATE notification_delivery SET state='pending',attempts=0,due_at=?,lease=''
                WHERE event_id=? AND channel=? AND state='failed' AND revision=?""",
                              (time.time(),ident,kind,current.get('revision','') if current.get('enabled') else ''))
            if not result.rowcount:
                raise AppError('NOTIFICATION_NOT_RETRYABLE','该通知无法重试',409)
        return {'success':True}

    def test(self, kind):
        if not isinstance(kind, str) or kind not in CHANNELS:
            raise AppError('INVALID_NOTIFICATION', '通知渠道无效')
        now = time.time()
        with self.store.transaction() as db:
            config = configuration(self.store, db)
            if not config.get(kind, {}).get('enabled'):
                raise AppError('NOTIFICATION_DISABLED', '请先保存并启用渠道', 409)
            enqueue(self.store, db, 'test', f'{kind}:{int(now)//30}', channels=(kind,), now=now, config=config)
        return {'success': True}

    def tick(self, now=None):
        if self.store.setting('update_maintenance') == '1':
            return
        now = time.time() if now is None else now
        with self.lock:
            config = configuration(self.store)
            if not any(config.get(kind, {}).get('enabled') for kind in CHANNELS[1:]):
                return
            with self.store.transaction() as db:
                row = db.execute("""SELECT d.*,e.event FROM notification_delivery d JOIN notification_events e ON e.id=d.event_id
                    WHERE d.state IN ('pending','sending') AND d.due_at<=? ORDER BY d.due_at LIMIT 1""", (now,)).fetchone()
                if not row:
                    return
                key = (row['event_id'], row['channel'])
                channel = config.get(row['channel'], {})
                if not channel.get('enabled') or row['revision'] != channel['revision']:
                    db.execute("UPDATE notification_delivery SET state='canceled' WHERE event_id=? AND channel=?", key)
                    return
                if row['attempts'] >= 6:
                    db.execute("UPDATE notification_delivery SET state='failed' WHERE event_id=? AND channel=?", key)
                    return
                rate_key = 'notification_next_'+row['channel']
                limit = db.execute('SELECT value FROM settings WHERE key=?', (rate_key,)).fetchone()
                if limit and float(limit['value']) > now:
                    db.execute('UPDATE notification_delivery SET due_at=? WHERE event_id=? AND channel=?', (float(limit['value']), *key))
                    return
                lease = secrets.token_hex(12)
                db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (rate_key, str(now+15)))
                db.execute("UPDATE notification_delivery SET state='sending',attempts=attempts+1,due_at=?,lease=? WHERE event_id=? AND channel=?",
                           (now+120, lease, *key))
            try:
                delivered = self.sender(row['channel'], channel, row['event_id'], row['event'])
            except (OSError, ValueError, AppError, http.client.HTTPException):
                delivered = False
            state = 'sent' if delivered else 'failed' if row['attempts'] >= 5 else 'pending'
            with self.store.transaction() as db:
                db.execute("UPDATE notification_delivery SET state=?,due_at=?,lease='' WHERE event_id=? AND channel=? AND lease=?",
                           (state, now+min(3600, 30*2**row['attempts']), *key, lease))

    def check_services(self, alist, sonarr):
        config = configuration(self.store)
        events = {event for channel in config.values() if channel['enabled'] for event in channel['events']}
        if not events or self.store.setting('update_maintenance') == '1':
            return
        for service, event in ((alist, 'alist_failed'), (sonarr, 'sonarr_failed')):
            if (event in events or 'service_recovered' in events) and service.status().get('configured'):
                try:
                    ready = service.status(check=True).get('ready', False)
                except AppError:
                    ready = False
                report_health(self.store, event, event, ready)
        if 'cookie_expired' in events or 'service_recovered' in events:
            error = self.store.setting('cookie_error_code') or self.store.setting('connection_error_code')
            report_health(self.store, 'cookie_expired', 'binding', error not in {'COOKIE_EXPIRED', 'LOGIN_REQUIRED'}, threshold=1)
