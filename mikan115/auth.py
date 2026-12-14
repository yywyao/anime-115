import hashlib
import hmac
import re
import secrets
import sqlite3
import time

from .errors import AppError


def password_hash(password, *, salt=None):
    if not isinstance(password,str) or not 12 <= len(password) <= 256:
        raise AppError('WEAK_PASSWORD', '密码长度须为 12–256 个字符')
    try:encoded=password.encode()
    except UnicodeError:raise AppError('WEAK_PASSWORD','密码包含无效字符') from None
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac('sha256', encoded, bytes.fromhex(salt), 600000).hex()
    return f'pbkdf2_sha256$600000${salt}${digest}'


def password_matches(password, stored):
    try:
        kind, rounds, salt, expected = stored.split('$')
        if kind != 'pbkdf2_sha256' or int(rounds) != 600000 or len(password) > 256:
            return False
        actual=hashlib.pbkdf2_hmac('sha256',password.encode(),bytes.fromhex(salt),int(rounds)).hex()
        return hmac.compare_digest(expected,actual)
    except (ValueError,TypeError,AttributeError):
        return False


def public_user(row):
    return {'id':row['id'],'user_id':str(row['id']),'username':row['username'],
            'is_admin':bool(row['is_admin']),'user_type':'admin' if row['is_admin'] else 'user',
            'status':'DISABLED' if row['disabled'] else 'ACTIVE'}


class Auth:
    def __init__(self, store, config):
        self.store,self.config=store,config
        # Pin the original administrator once. Disabling or demoting that user
        # must not silently promote a historical second administrator.
        with store.transaction() as db:
            if not db.execute("SELECT 1 FROM settings WHERE key='single_admin_user_id'").fetchone():
                row=db.execute('SELECT id FROM users WHERE is_admin=1 ORDER BY created_at,id LIMIT 1').fetchone()
                if row:db.execute("INSERT INTO settings VALUES('single_admin_user_id',?)",(str(row['id']),))

    def _primary_id(self, db=None):
        value=self.store.setting('single_admin_user_id') if db is None else db.execute(
            "SELECT value FROM settings WHERE key='single_admin_user_id'").fetchone()
        if db is not None:value=value['value'] if value else None
        try:return int(value) if str(value).isdigit() and int(value)>0 else None
        except (TypeError,ValueError):return None

    def setup_required(self):
        return not self.store.one('SELECT id FROM users LIMIT 1')

    def create_user(self, username, password, *, admin=False, first=False, setup_token=''):
        if not first:raise AppError('REGISTRATION_DISABLED','仅支持初始化管理员账号',403)
        admin=True
        if not isinstance(username,str) or not re.fullmatch(r'[A-Za-z0-9_\-\u4e00-\u9fff]{3,40}',username):
            raise AppError('INVALID_USERNAME','用户名须为 3–40 个汉字、字母、数字、下划线或短横线')
        if first:
            if not self.setup_required():raise AppError('SETUP_COMPLETE','网站已完成初始化',409)
            expected=self.config.setup_token or self.store.setting('setup_token','')
            if not expected or not isinstance(setup_token,str) or not hmac.compare_digest(setup_token.encode(errors='surrogatepass'),expected.encode()):
                raise AppError('SETUP_TOKEN_REQUIRED','初始化口令不正确',403)
        hashed=password_hash(password)
        with self.store.transaction() as c:
            if first:
                if c.execute('SELECT id FROM users LIMIT 1').fetchone():
                    raise AppError('SETUP_COMPLETE','网站已完成初始化',409)
            try:
                cur=c.execute('INSERT INTO users(username,password_hash,is_admin,created_at) VALUES(?,?,?,?)',(username,hashed,int(admin),time.time()))
                c.execute("INSERT OR REPLACE INTO settings VALUES('single_admin_user_id',?)",(str(cur.lastrowid),))
            except sqlite3.IntegrityError as error:
                if error.sqlite_errorcode==sqlite3.SQLITE_CONSTRAINT_UNIQUE:
                    raise AppError('USERNAME_EXISTS','用户名已存在',409) from None
                raise
        return public_user(self.store.one('SELECT * FROM users WHERE id=?',(cur.lastrowid,)))

    def login(self,username,password,ip=''):
        if not isinstance(username,str) or not isinstance(password,str) or len(username)>40 or len(password)>256:
            raise AppError('INVALID_CREDENTIALS','用户名或密码不正确',401)
        try:encoded=password.encode();username.encode()
        except UnicodeError:raise AppError('INVALID_CREDENTIALS','用户名或密码不正确',401) from None
        key=hashlib.sha256((ip+'\0'+username.casefold()).encode()).hexdigest()
        now=time.time();attempt=self.store.one('SELECT * FROM login_attempts WHERE key=?',(key,))
        if attempt and attempt['reset_at']>now and attempt['failures']>=8:
            raise AppError('LOGIN_RATE_LIMIT','尝试次数过多，请 15 分钟后再试',429)
        row=self.store.one('SELECT * FROM users WHERE username=? COLLATE NOCASE',(username,))
        valid=(row and password_matches(password,row['password_hash']) and not row['disabled']
               and row['is_admin'] and row['id']==self._primary_id())
        if not row:
            hashlib.pbkdf2_hmac('sha256',encoded,b'unknown-local-user',600000)
        if not valid:
            with self.store.transaction() as c:
                c.execute('DELETE FROM login_attempts WHERE reset_at<=?',(now,))
                c.execute("""INSERT INTO login_attempts VALUES(?,1,?) ON CONFLICT(key)
                    DO UPDATE SET failures=failures+1""",(key,now+900))
            raise AppError('INVALID_CREDENTIALS','用户名或密码不正确',401)
        token=secrets.token_urlsafe(32);csrf=secrets.token_urlsafe(32)
        with self.store.transaction() as c:
            current=c.execute('SELECT * FROM users WHERE id=? AND password_hash=? AND disabled=0 AND is_admin=1 AND id=?',
                              (row['id'],row['password_hash'],self._primary_id(c))).fetchone()
            if not current:raise AppError('INVALID_CREDENTIALS','用户名或密码不正确',401)
            c.execute('DELETE FROM login_attempts WHERE key=?',(key,))
            c.execute('DELETE FROM sessions WHERE expires_at<=?',(now,))
            c.execute('INSERT INTO sessions VALUES(?,?,?,?)',(hashlib.sha256(token.encode()).hexdigest(),row['id'],csrf,now+self.config.session_hours*3600))
        return token,csrf,public_user(current)

    def session(self,token):
        if not token:return None
        row=self.store.one('SELECT u.*,s.csrf FROM sessions s JOIN users u ON u.id=s.user_id WHERE s.token_hash=? AND s.expires_at>? AND u.disabled=0 AND u.is_admin=1 AND u.id=?',(hashlib.sha256(token.encode()).hexdigest(),time.time(),self._primary_id()))
        return {'user':public_user(row),'csrf':row['csrf']} if row else None

    def logout(self,token):
        with self.store.transaction() as c:c.execute('DELETE FROM sessions WHERE token_hash=?',(hashlib.sha256(token.encode()).hexdigest(),))

    def change_password(self,uid,old,new):
        row=self.store.one('SELECT * FROM users WHERE id=?',(uid,))
        if not row or row['id']!=self._primary_id() or not row['is_admin'] or not password_matches(old,row['password_hash']):raise AppError('INVALID_PASSWORD','原密码不正确',403)
        hashed=password_hash(new)
        with self.store.transaction() as c:
            updated=c.execute('UPDATE users SET password_hash=? WHERE id=? AND password_hash=? AND disabled=0 AND is_admin=1 AND id=?',
                              (hashed,uid,row['password_hash'],self._primary_id(c)))
            if updated.rowcount!=1:raise AppError('INVALID_PASSWORD','原密码不正确',403)
            c.execute('DELETE FROM sessions WHERE user_id=?',(uid,))
