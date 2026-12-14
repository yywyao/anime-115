import base64
import hashlib
import json
import posixpath
import re
import secrets
import threading
import time
import urllib.parse

from .errors import AppError,ProviderError
from .pan115 import Pan115,normalize_cookie
from .cloud_layout import root_name


ACTIVE={'NEW','SUBMITTING','SUBMIT_UNKNOWN','CLOUD_DOWNLOADING','WAITING_FILES','AUTH_REQUIRED'}
POLLABLE={'SUBMIT_UNKNOWN','CLOUD_DOWNLOADING','WAITING_FILES'}
# github.com/xhofe/tache v0.1.5: validated against the pinned AList source.
# Filled from the dependency's state contract (also checked by protocol tests).
ALIST_SUCCEEDED=2
ALIST_FAILED={4,7}


def normalize_magnet(value):
    if not isinstance(value,str) or len(value)>16000 or any(ord(x)<32 for x in value):
        raise AppError('INVALID_MAGNET','磁力链接格式不正确')
    p=urllib.parse.urlsplit(value.strip())
    if p.scheme.lower()!='magnet' or p.netloc or p.path or p.fragment:
        raise AppError('INVALID_MAGNET','请使用包含 BTIH 的 magnet 磁力链接')
    args=urllib.parse.parse_qs(p.query,keep_blank_values=True)
    ids=[x[9:] for x in args.get('xt',[]) if x.lower().startswith('urn:btih:')]
    if len(ids)!=1:raise AppError('INVALID_MAGNET','磁力链接必须包含唯一的 BTIH 标识')
    ident=ids[0]
    if re.fullmatch('[a-fA-F0-9]{40}',ident):ident=ident.lower()
    elif re.fullmatch('[a-zA-Z2-7]{32}',ident):ident=base64.b32decode(ident.upper()).hex()
    else:raise AppError('INVALID_MAGNET','磁力链接的 BTIH 标识无效')
    query=[('xt','urn:btih:'+ident)]
    if args.get('dn'):query.append(('dn',args['dn'][0][:300]))
    for tracker in args.get('tr',[])[:16]:
        t=urllib.parse.urlsplit(tracker)
        if t.scheme in {'https','http','udp'} and t.netloc and len(tracker)<1024:query.append(('tr',tracker))
    return ident,'magnet:?'+urllib.parse.urlencode(query)


class Workflow:
    def __init__(self,store,config,alist,pan_factory=Pan115):
        self.store,self.config,self.alist,self.pan_factory=store,config,alist,pan_factory
        self.connection_lock=threading.RLock()
        self.worker_id=secrets.token_hex(12)
        self.next_connection_check=0.
        self.layout=None
        with store.transaction() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS transfer_destination_defaults (
                transfer_id TEXT PRIMARY KEY REFERENCES transfers(id) ON DELETE CASCADE,
                cloud_directory_id TEXT, vps_root_id TEXT)''')
            migrated=db.execute("SELECT value FROM settings WHERE key='destination_defaults_migrated'").fetchone()
            if not migrated:
                cloud_id=store.setting('cloud_default_directory_id','') or None
                vps_id=store.setting('library_selected_root','') or None
                old_tasks=[row['id'] for row in db.execute('SELECT id FROM transfers').fetchall()]
                db.executemany('INSERT OR IGNORE INTO transfer_destination_defaults VALUES(?,?,?)',
                               [(tid,cloud_id,vps_id) for tid in old_tasks])
                db.execute("INSERT INTO settings VALUES('destination_defaults_migration_pending',?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                           ('1' if old_tasks and vps_id is None else '0',))
                db.execute("INSERT INTO settings VALUES('destination_defaults_migrated','1') ON CONFLICT(key) DO UPDATE SET value='1'")

    def get_default_directory(self):
        binding=self.store.binding(False)
        if not binding:return {'id':None,'name':None,'is_root':True}
        selected=self.store.setting('cloud_default_directory_id','')
        if not selected:return {'id':str(binding['root_cid']),'name':binding['root_name'],'is_root':True}
        row=self.store.one('SELECT id,name FROM cloud_media_roots WHERE id=? AND root_cid=?',
                           (str(selected),str(binding['root_cid'])))
        if not row:raise AppError('CLOUD_ROOT_NOT_REGISTERED','默认 115 目录未获管理员批准或已失效',409)
        return {'id':row['id'],'name':row['name'],'is_root':False}

    def set_default_directory(self,directory_id=None):
        with self.connection_lock:
            binding=self.store.binding()
            if directory_id in (None,'',str(binding['root_cid'])):
                self.store.set_setting('cloud_default_directory_id','')
                return self.get_default_directory()
            cid=Pan115.folder_id(directory_id)
            approved=self.store.one('SELECT id,name FROM cloud_media_roots WHERE id=? AND root_cid=?',
                                    (cid,str(binding['root_cid'])))
            if not approved:raise AppError('CLOUD_ROOT_NOT_REGISTERED','请选择已批准的 115 媒体库目录',409)
            _,pan=self.scope()
            target=self.target_directory(pan,binding,cid)
            if target['path']!=approved['name']:
                raise AppError('DIRECTORY_SCOPE_CHANGED','115 媒体库目录已变化，请重新批准',409)
            self.store.set_setting('cloud_default_directory_id',cid)
            return self.get_default_directory()

    def _destination_snapshot(self,naming):
        naming=naming or {}
        binding=self.store.binding()
        cloud_id=naming.get('cloud_directory_id')
        if cloud_id in (None,''):
            cloud_id=self.store.setting('cloud_default_directory_id','') or None
        if cloud_id:
            cloud_id=Pan115.folder_id(cloud_id)
            approved=self.store.one('SELECT id FROM cloud_media_roots WHERE id=? AND root_cid=?',
                                    (cloud_id,str(binding['root_cid'])))
            if not approved:raise AppError('CLOUD_ROOT_NOT_REGISTERED','所选 115 目录未获批准或已失效',409)
            pan=self.pan_factory(self.store.decrypt(binding['cookie_encrypted']))
            self.target_directory(pan,binding,cloud_id)
        library=getattr(self,'library',None)
        explicit_vps=naming.get('vps_root_id')
        if library is not None:
            vps_id=library.snapshot_root_id(explicit_vps)
        else:
            vps_id=explicit_vps or self.store.setting('library_selected_root') or None
        return cloud_id,vps_id

    def task_cloud_destination(self,task,binding,pan):
        """Resolve a task's pinned 115 destination within the owned mount root."""
        # Older tasks staged under the mount even when a naming rule specified
        # a publish subfolder. Only the creation snapshot pins staging.
        defaults=self.store.one('SELECT cloud_directory_id FROM transfer_destination_defaults WHERE transfer_id=?',(task['id'],))
        selected=defaults['cloud_directory_id'] if defaults else None
        if not selected:return str(binding['root_cid']),''
        cid=Pan115.folder_id(selected)
        approved=self.store.one('SELECT name FROM cloud_media_roots WHERE id=? AND root_cid=?',
                                (cid,str(binding['root_cid'])))
        if not approved:raise AppError('CLOUD_ROOT_NOT_REGISTERED','任务的 115 目标目录未获批准或已失效',409)
        target=self.target_directory(pan,binding,cid)
        if target['path']!=approved['name']:
            raise AppError('DIRECTORY_SCOPE_CHANGED','115 目标目录已变化，请重新批准',409)
        return cid,target['path']

    def marker(self,uid):return f'mikan115:{self.store.instance_id}:{uid}'

    def connection_status(self):
        b=self.store.binding(False)
        pending=bool(self.store.setting('pending_115_cookie'))
        identity=json.loads(self.store.decrypt(self.store.setting('verified_115_identity'))) if self.store.setting('verified_115_identity') else {}
        alist=self.alist.status()
        return {'configured':bool(b or pending),'ready':bool(b and b['ready']),
                'storage_backend':getattr(self.alist,'backend','alist'),
                'storage_configured':alist['configured'],'storage_managed':alist['managed'],
                'account_uid':identity.get('uid') or (b['account_uid'] if b else None),
                'account_name':identity.get('name') or (b['account_name'] if b else None),
                'transfer_folder':b['root_name'] if b else None,
                'directory_name':self.store.setting('cloud_root_name','anime'),
                'directory_id':b['root_cid'] if b else None,
                'directory_mode':'existing' if self.store.setting('cloud_root_selection') else 'managed',
                'cookie_verified':self.cookie_verified(),
                'cookie_error':self.store.setting('cookie_error') or None,
                'alist_mount':b['mount_path'] if b else None,
                'cookie_source':self.store.setting('cookie_source','third_party'),
                'cookie_configured':bool(b or pending),'auto_relogin':False,'qr_login_enabled':False,
                'alist_configured':alist['configured'],'alist_managed':alist['managed'],
                'connection_error':self.store.setting('connection_error') or None,
                'connection_error_code':self.store.setting('connection_error_code') or None,
                'alist_url':alist['url']}

    def cookie_verified(self):
        b=self.store.binding(False);saved=self.store.setting('pending_115_cookie') or (b and b['cookie_encrypted'])
        if not saved or self.store.setting('cookie_error') or self.store.setting('connection_error_code')=='COOKIE_EXPIRED':return False
        return hashlib.sha256(self.store.decrypt(saved).encode()).hexdigest()==self.store.setting('verified_115_fingerprint')

    def _verify_cookie(self,cookie,cookie_source):
        prior=self.store.binding(False)
        saved=self.store.setting('pending_115_cookie') or (prior and prior['cookie_encrypted'])
        if not cookie and not saved:raise AppError('COOKIE_REQUIRED','请输入 115 CK')
        cookie=normalize_cookie(cookie or self.store.decrypt(saved));pan=self.pan_factory(cookie);identity=pan.identity()
        if prior and prior['account_uid']!=identity['uid']:
            if self.store.one("SELECT 1 FROM transfers WHERE state NOT IN ('FILES_READY','FAILED','CANCELED') LIMIT 1"):
                raise AppError('ACCOUNT_HAS_ACTIVE_TASKS','仍有未结束的任务，不能切换 115 账号',409)
            raise AppError('ACCOUNT_SWITCH_REQUIRES_NEW_INSTANCE','请为其他 115 账号使用新的数据目录',409)
        with self.store.transaction() as db:
            for key,value in [('pending_115_cookie',self.store.encrypt(cookie)),('cookie_source',cookie_source),
                              ('verified_115_identity',self.store.encrypt(json.dumps(identity))),
                              ('verified_115_fingerprint',hashlib.sha256(cookie.encode()).hexdigest())]:
                db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,value))
            expired=db.execute("SELECT value FROM settings WHERE key='connection_error_code'").fetchone()
            db.execute("DELETE FROM settings WHERE key IN ('cookie_error','cookie_error_code')")
            if expired and expired['value']=='COOKIE_EXPIRED':db.execute("DELETE FROM settings WHERE key IN ('connection_error','connection_error_code')")
        return prior,pan,identity,cookie

    def verify_cookie(self,cookie='',*,cookie_source='third_party'):
        if not isinstance(cookie,str) or cookie_source not in {'third_party','existing_session'}:raise AppError('INVALID_CONNECTION_FIELDS','CK 格式不正确')
        if self.store.setting('update_maintenance')=='1':raise AppError('UPDATE_IN_PROGRESS','更新中，请稍后再试',503)
        with self.connection_lock:
            try:self._verify_cookie(cookie,cookie_source)
            except AppError as error:
                self.store.set_setting('cookie_error',error.message);self.store.set_setting('cookie_error_code',error.code);raise
            self.store.set_setting('connection_directory_pending','1')
            with self.store.transaction() as db:db.execute('UPDATE binding SET ready=0 WHERE id=1')
            return self.connection_status()

    def _verified_pan(self):
        if not self.cookie_verified():raise AppError('COOKIE_VERIFICATION_REQUIRED','请先验证 CK',409)
        binding=self.store.binding(False)
        encrypted=self.store.setting('pending_115_cookie') or (binding and binding['cookie_encrypted'])
        pan=self.pan_factory(self.store.decrypt(encrypted))
        identity=pan.identity()
        if binding and identity['uid']!=binding['account_uid']:
            raise AppError('TASK_ACCOUNT_MISMATCH','115 账号与现有任务不一致',409)
        return pan,identity

    def browse_directories(self,parent_cid='0'):
        parent=Pan115.folder_id(parent_cid,allow_root=True)
        with self.connection_lock:
            pan,_=self._verified_pan()
            if parent!='0':pan.directory_info(parent)
            items=[]
            seen=set()
            for row in pan.list_files(parent):
                if not isinstance(row,dict):raise ProviderError('PAN115_INVALID_FILES','115 文件列表格式异常')
                if row.get('fid'):continue
                cid=Pan115.folder_id(row.get('cid'))
                if cid in seen:raise ProviderError('PAN115_INVALID_FILES','115 返回了重复目录标识')
                seen.add(cid)
                name=str(row.get('n') or row.get('name') or '')
                if not name or any(ord(c)<32 or ord(c)==127 or c in '/\\' for c in name):
                    raise ProviderError('PAN115_INVALID_FILES','115 返回了无效目录名称')
                items.append({'id':cid,'name':name})
            return {'items':items,'parent_id':parent}

    def target_directory(self,pan,binding,directory_id):
        """Return a verified descendant path relative to the selected cloud root."""
        cid=Pan115.folder_id(directory_id)
        info=pan.directory_info(cid)
        ancestors=info['ancestors']
        root=str(binding['root_cid'])
        matches=[index for index,row in enumerate(ancestors) if row['id']==root]
        if len(matches)!=1:raise AppError('TARGET_OUTSIDE_ROOT','目标目录不属于当前 115 保存目录',409)
        if ancestors[matches[0]]['name']!=binding['root_name']:
            raise AppError('FOLDER_SCOPE_MISMATCH','保存目录已变化，请重新选择',409)
        relative=ancestors[matches[0]+1:]
        if any(not row['name'] or row['name'] in {'.','..'} or any(c in row['name'] for c in ('/','\\','\0')) for row in relative):
            raise AppError('UNSAFE_PATH','目标目录路径无效',409)
        self.alist.safe_path(binding['mount_path'],'/'.join(row['name'] for row in relative))
        return {'id':cid,'path':'/'.join(row['name'] for row in relative)}

    def configure_directory(self,name='',*,directory_id=None,create=False):
        selected=None
        name=root_name(name)
        if type(create) is not bool or (create and directory_id is not None):
            raise AppError('INVALID_FOLDER','请选择目录或创建目录')
        if self.store.setting('update_maintenance')=='1':raise AppError('UPDATE_IN_PROGRESS','更新中，请稍后再试',503)
        with self.connection_lock:
            if not self.cookie_verified():raise AppError('COOKIE_VERIFICATION_REQUIRED','请先验证 CK',409)
            if directory_id is not None or create:
                pan,identity=self._verified_pan()
                prior=self.store.binding(False)
                if create:
                    from .cloud_layout import normalized
                    matches=[row for row in pan.list_files('0') if not row.get('fid') and normalized(str(row.get('n') or row.get('name') or ''))==normalized(name)]
                    cid=Pan115.folder_id(matches[0].get('cid')) if len(matches)==1 else None
                    if matches and (not prior or cid!=str(prior['root_cid'])):
                        raise AppError('DEDICATED_FOLDER_ALREADY_EXISTS','已存在同名目录，请从列表中明确选择',409)
                    if cid is None:cid=pan.create_folder('0',name)
                else:cid=Pan115.folder_id(directory_id)
                info=pan.directory_info(cid)
                root_name(info['name']);name=info['name']
                selected={**info,'account_uid':identity['uid']}
            try:return self._bind('',self.store.setting('cookie_source','third_party'),'','',directory=name,selected_directory=selected)
            except AppError as error:
                if not selected:
                    with self.store.transaction() as db:db.execute('UPDATE binding SET ready=0 WHERE id=1')
                self.store.set_setting('connection_error',error.message);self.store.set_setting('connection_error_code',error.code);raise

    def configure_alist(self,body):
        with self.connection_lock:
            service=getattr(self.alist,'label','AList')
            if self.store.one("SELECT 1 FROM transfers WHERE state IN ('SUBMITTING','SUBMIT_UNKNOWN','CLOUD_DOWNLOADING','WAITING_FILES') LIMIT 1"):
                if body.get('check') is not True:
                    raise AppError('ACTIVE_TRANSFERS',f'转存处理中，请完成后修改 {service} 连接',409)
            if body.get('check') is True:
                if set(body)!={'check'}:raise AppError('INVALID_ALIST_SETTINGS',f'{service} 设置无效')
                return self.alist.status(check=True)
            previous_url=self.alist.status()['url']
            result=self.alist.configure(body)
            binding=self.store.binding(False)
            pending=self.store.setting('pending_115_cookie')
            changed=self.alist.base_url!=previous_url and bool(binding or pending)
            with self.store.transaction() as db:
                if binding:db.execute('UPDATE binding SET ready=0 WHERE id=1')
                if changed:
                    db.executemany('INSERT OR REPLACE INTO settings VALUES(?,?)',[
                        ('connection_directory_pending','1'),
                        ('storage_endpoint_pending','1'),
                        ('connection_error','文件服务地址已更改，请保存转存目录以授权新服务'),
                        ('connection_error_code','STORAGE_REBIND_REQUIRED'),
                    ])
            if (binding or pending) and self.store.setting('connection_directory_pending')!='1':
                try:self.bind()
                except AppError:return {**result,'connection':self.connection_status()}
            return {**result,'connection':self.connection_status()}

    def bind(self,cookie='',*,cookie_source=None,alist_password='',alist_token=''):
        cookie_source=cookie_source or self.store.setting('cookie_source','third_party')
        if cookie_source not in {'third_party','existing_session'}:raise AppError('INVALID_COOKIE_SOURCE','请选择已有的第三方或其他已有会话 CK')
        if not all(isinstance(value,str) for value in (cookie,alist_password,alist_token)):
            raise AppError('INVALID_CONNECTION_FIELDS','连接设置格式不正确')
        with self.connection_lock:
            if (alist_password or alist_token) and getattr(self.alist,'backend','alist')!='alist':
                raise AppError('INVALID_CONNECTION_FIELDS','请在文件服务设置中配置 OpenList 凭据')
            try:
                return self._bind(cookie,cookie_source,alist_password,alist_token)
            except AppError as error:
                with self.store.transaction() as db:db.execute('UPDATE binding SET ready=0 WHERE id=1')
                self.store.set_setting('connection_error',error.message)
                self.store.set_setting('connection_error_code',error.code)
                raise

    def _bind(self,cookie,cookie_source,alist_password,alist_token,*,directory=None,selected_directory=None):
        url=self.alist.base_url
        approved=self.store.setting('storage_binding_url')
        new_service=self.store.setting('storage_endpoint_pending')=='1' or bool(approved and approved!=url)
        if new_service and directory is None:
            raise AppError('STORAGE_REBIND_REQUIRED','文件服务地址已更改，请保存转存目录以授权新服务',409)
        prior,pan,identity,cookie=self._verify_cookie(cookie,cookie_source)
        uid=identity['uid']
        encrypted=self.store.encrypt(cookie)
        if alist_password or alist_token:
            self.store.set_setting('alist_credentials',self.store.encrypt(json.dumps({'password':alist_password,'token':alist_token})))
            self.alist.reset_auth_cache()
        self.alist.preflight()
        name=root_name(directory if directory is not None else self.store.setting('cloud_root_name','anime'))
        saved_selection=self.store.setting('cloud_root_selection')
        selected=selected_directory or (json.loads(saved_selection) if saved_selection else None)
        service=hashlib.sha256((getattr(self.alist,'backend','alist')+':'+url).encode()).hexdigest()
        mount=prior['mount_path'] if prior else '/mikan115-'+self.store.instance_id[:8]
        known_mount=None
        if not prior and getattr(self.alist,'backend','alist')=='openlist':
            suffix=getattr(self.config,'openlist_mount_suffix','')
            if suffix:
                if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,31}',suffix):
                    raise AppError('INVALID_OPENLIST_MOUNT','OpenList 挂载后缀须为 1–32 个字母、数字、横线或下划线')
                mount+='-'+suffix
        if selected:
            if selected['account_uid']!=uid:raise AppError('TASK_ACCOUNT_MISMATCH','115 账号与所选目录不一致',409)
            info=pan.directory_info(selected['id'])
            if selected_directory is None and (info['name']!=selected['name'] or info['parent_id']!=selected['parent_id']):
                raise ProviderError('FOLDER_SCOPE_MISMATCH','保存目录已变化，请重新选择目录')
            if directory is not None and name!=root_name(info['name']):
                raise AppError('EXISTING_FOLDER_RESELECT','已选目录请通过目录列表重新选择',409)
            root_name(info['name'])
            cid=info['id'];name=info['name']
            selected={**info,'account_uid':uid}
            if prior and str(prior['root_cid'])!=cid:
                if not new_service:
                    with self.store.transaction() as db:
                        db.execute('INSERT OR IGNORE INTO cloud_mounts VALUES(?,?,?,?,?)',
                                   (service,uid,prior['root_cid'],prior['mount_path'],prior['storage_id']))
                known_mount=self.store.one('SELECT mount_path,storage_id FROM cloud_mounts WHERE service=? AND account_uid=? AND cid=?',(service,uid,cid))
                mount=known_mount['mount_path'] if known_mount else '/mikan115-'+self.store.instance_id[:8]+'-'+hashlib.sha256(cid.encode()).hexdigest()[:12]
        elif prior:
            cid=prior['root_cid']
            if self.layout:
                prior=self.layout.root(pan,prior,target=name,allow_current=directory is not None);name=prior['root_name']
            else:pan.verify_child('0',cid,name)
        else:
            from .cloud_layout import normalized
            matches=[f for f in pan.list_files('0') if normalized(str(f.get('n') or f.get('name') or ''))==normalized(name)]
            if matches:raise AppError('DEDICATED_FOLDER_ALREADY_EXISTS','目录名称已被使用，请换一个名称',409)
            cid=pan.create_folder('0',name)
            self.store.set_setting('cloud_root_name',name)
        if not selected:
            with self.store.transaction() as c:
                c.execute('''INSERT INTO binding VALUES(1,?,?,?,?,?,?,?,0,?)
                    ON CONFLICT(id) DO UPDATE SET account_name=excluded.account_name,root_cid=excluded.root_cid,
                    root_name=excluded.root_name,mount_path=excluded.mount_path,
                    cookie_encrypted=excluded.cookie_encrypted,ready=0,updated_at=excluded.updated_at''',
                    (uid,identity['name'],encrypted,cid,name,mount,prior['storage_id'] if prior else 0,time.time()))
                c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('cloud_root_name',name))
        pan.verify_child(selected['parent_id'] if selected else '0',cid,name)
        current_id=known_mount['storage_id'] if known_mount else prior['storage_id'] if prior and prior['mount_path']==mount and not new_service else None
        sid=self.alist.provision(cookie,uid,cid,mount,self.marker(uid),current_id)
        self.alist.list_files(mount)
        mount_meta=self.alist.mount_metadata_id(mount)
        with self.store.transaction() as c:
            c.execute('''INSERT INTO binding VALUES(1,?,?,?,?,?,?,?,1,?)
                ON CONFLICT(id) DO UPDATE SET account_name=excluded.account_name,root_cid=excluded.root_cid,
                root_name=excluded.root_name,mount_path=excluded.mount_path,cookie_encrypted=excluded.cookie_encrypted,
                storage_id=excluded.storage_id,ready=1,updated_at=excluded.updated_at''',
                (uid,identity['name'],encrypted,cid,name,mount,sid,time.time()))
            if selected and prior and str(prior['root_cid'])!=cid:
                if new_service and c.execute('SELECT 1 FROM transfers LIMIT 1').fetchone():
                    raise AppError('STORAGE_REBIND_REQUIRED','请单独确认原存储服务后再更换目录',409)
                old={k:prior[k] for k in ('root_cid','root_name','mount_path','storage_id','account_uid')}
                old.update(service=service,selection=json.loads(saved_selection) if saved_selection else None)
                c.execute("INSERT OR IGNORE INTO settings SELECT 'transfer_root:'||id,? FROM transfers WHERE account_uid=?",
                          (json.dumps(old),uid))
                c.execute("INSERT OR IGNORE INTO settings VALUES('original_cloud_root',?)",(str(prior['root_cid']),))
                c.execute("DELETE FROM settings WHERE key='cloud_default_directory_id'")
            if selected:c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('cloud_root_selection',json.dumps(selected)))
            if selected:c.execute('INSERT OR REPLACE INTO cloud_mounts VALUES(?,?,?,?,?)',(service,uid,cid,mount,sid))
            if mount_meta:c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',(getattr(self.alist,'backend','alist')+'_meta_id',mount_meta))
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('cloud_root_name',name))
            c.execute('INSERT OR REPLACE INTO settings VALUES(?,?)',('storage_binding_url',url))
            c.execute("DELETE FROM settings WHERE key IN ('pending_115_cookie','connection_error','connection_error_code','connection_directory_pending','storage_endpoint_pending','cookie_error','cookie_error_code')")
            c.execute("INSERT INTO settings VALUES('cloud_directory_version','2') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        return self.connection_status()

    def reconcile_connection(self):
        if not self.alist.status()['managed'] or not any(self.alist.credentials()):return
        now=time.monotonic()
        if now<self.next_connection_check:return
        self.next_connection_check=now+60
        with self.connection_lock:
            if self.store.setting('connection_directory_pending')=='1':return
            pending=self.store.setting('pending_115_cookie')
            b=self.store.binding(False)
            if not b and not pending:return
            if self.store.setting('connection_error_code') in {'COOKIE_EXPIRED','DEDICATED_FOLDER_ALREADY_EXISTS','ALIST_MOUNT_CONFLICT','ALIST_META_CONFLICT','ALIST_STORAGE_CHANGED'}:return
            try:
                if pending or not b['ready']:
                    self.bind()
                else:
                    marker=self.marker(b['account_uid'])
                    status=self.alist.inspect_reserved_mount(b['mount_path'],marker,b['storage_id'])
                    if status['state']=='missing':self.bind()
                    elif status['state']!='managed':
                        with self.store.transaction() as c:c.execute('UPDATE binding SET ready=0 WHERE id=1')
                        raise AppError('ALIST_MOUNT_CONFLICT','Alist 专用存储已改变，请核对后修复连接',409)
            except AppError as error:
                self.store.set_setting('connection_error',error.message)
                self.store.set_setting('connection_error_code',error.code)

    def scope(self,task=None):
        b=self.store.binding()
        approved=self.store.setting('storage_binding_url')
        if approved and approved!=self.alist.base_url:
            raise AppError('STORAGE_REBIND_REQUIRED','文件服务地址已更改，请保存转存目录以授权新服务',409)
        if task and task['account_uid']!=b['account_uid']:
            raise AppError('TASK_ACCOUNT_MISMATCH','任务所属账号与当前连接不一致',409)
        cookie=self.store.decrypt(b['cookie_encrypted'])
        pan=self.pan_factory(cookie)
        selected=self.store.setting('cloud_root_selection')
        selected=json.loads(selected) if selected else None
        snapshot=self.store.setting('transfer_root:'+task['id']) if task and task.get('id') else None
        if snapshot:
            old=json.loads(snapshot)
            service=hashlib.sha256((getattr(self.alist,'backend','alist')+':'+self.alist.base_url).encode()).hexdigest()
            if old['account_uid']!=b['account_uid'] or old['service']!=service:
                raise AppError('STORAGE_REBIND_REQUIRED','原任务的存储服务或账号已变化',409)
            b={**b,**{k:old[k] for k in ('root_cid','root_name','mount_path','storage_id')}}
            selected=old['selection']
        if selected:
            if selected['id']!=b['root_cid'] or selected['account_uid']!=b['account_uid']:
                raise AppError('FOLDER_SCOPE_MISMATCH','保存目录身份不一致',409)
            info=pan.directory_info(b['root_cid'])
            if info['parent_id']!=selected['parent_id'] or info['name']!=b['root_name']:
                raise AppError('FOLDER_SCOPE_MISMATCH','保存目录已变化，请重新选择',409)
            pan.verify_child(selected['parent_id'],b['root_cid'],b['root_name'])
        else:
            if not snapshot and self.layout and b['root_name']!=self.store.setting('cloud_root_name','anime'):b=self.layout.root(pan,b)
            pan.verify_child('0',b['root_cid'],b['root_name'])
        self.alist.assert_scope(b['storage_id'],b['root_cid'],b['mount_path'],self.marker(b['account_uid']),b['account_uid'],cookie)
        if task and task.get('task_cid'):
            layout=self.layout.row(task['id']) if self.layout else None
            if layout and layout['status']=='PUBLISHED':self.layout.scope(task,pan,b,layout)
            else:
                parent_cid,parent_path=self.task_cloud_destination(task,b,pan)
                pan.verify_child(parent_cid,task['task_cid'],task['infohash'])
                expected=self.alist.safe_path(b['mount_path'],posixpath.join(parent_path,task['infohash']) if parent_path else task['infohash'])
                if task['task_path']!=expected:raise AppError('TASK_SCOPE_MISMATCH','任务目录不匹配，已停止操作',409)
        return b,pan

    def create(self,user,magnet,title='',work_id='',*,subscription_id=None,subscription_revision=None,enqueue_only=False,naming=None):
        infohash,magnet=normalize_magnet(magnet)
        acquisition=(naming or {}).get('acquisition') or {}
        if naming and not naming.get('scope_key') and self.layout and work_id:
            from .inventory import work_scope
            naming={**naming,'scope_key':work_scope(self.layout.catalog,self.layout.catalog.work(work_id))}
        if naming and naming.get('scope_key') and not acquisition:
            from . import releases
            rule=releases.rules(naming.get('rules') or {})
            acquisition={'scope_key':naming['scope_key'],'episodes':releases.normalized_episodes(naming.get('release') or releases.parse(title),rule),
                         'destination':'cloud','dedupe':rule['dedupe'],'version':(naming.get('release') or {}).get('version','unknown')}
        eps=sorted({e for e in acquisition.get('episodes',[]) if type(e) is int and 0<e<=9999})
        variant=('hash:'+infohash if acquisition.get('upgrade') or acquisition.get('dedupe')=='hash' else
                 'version:'+str(acquisition.get('version','unknown')) if acquisition.get('dedupe')=='episode_version' else '')
        destination=acquisition.get('destination','cloud')
        if destination not in {'cloud','vps','strm'}:raise AppError('INVALID_DESTINATION','请选择保存位置')
        with self.connection_lock:
            b=self.store.binding();now=time.time()
            existing=self.store.one('SELECT t.*,n.metadata FROM transfers t LEFT JOIN transfer_naming n ON n.transfer_id=t.id WHERE t.account_uid=? AND t.infohash=?',(b['account_uid'],infohash))
            if existing and naming and naming.get('scope_key'):
                from .inventory import work_scope
                old_scope=json.loads(existing.get('metadata') or '{}').get('scope_key')
                if not old_scope and existing['work_id'] and self.layout:
                    old_scope=work_scope(self.layout.catalog,self.layout.catalog.work(existing['work_id']))
                if old_scope and old_scope!=naming['scope_key']:raise AppError('RESOURCE_WORK_CONFLICT','相同资源已关联其他作品，请核对作品与季度',409)
            snapshot=None if existing else self._destination_snapshot(naming)
            with self.store.transaction() as c:
                maintenance=c.execute("SELECT value FROM settings WHERE key='update_maintenance'").fetchone()
                if maintenance and maintenance['value']=='1':raise AppError('UPDATE_IN_PROGRESS','更新中，请稍后再试',503)
                if subscription_id:
                    sub=c.execute('SELECT enabled,user_id,revision,removed FROM subscriptions WHERE id=?',(subscription_id,)).fetchone()
                    paused=c.execute("SELECT value FROM settings WHERE key='rss_paused'").fetchone()
                    if not sub or not sub['enabled'] or sub['removed'] or sub['user_id']!=user['id'] or (subscription_revision is not None and sub['revision']!=subscription_revision) or (paused and paused['value']=='1'):return None
                reuse=None
                if eps and acquisition.get('scope_key'):
                    candidates=[]
                    for episode in eps:
                        claims=c.execute('''SELECT a.transfer_id,t.state,n.metadata FROM acquisition_claims a
                            JOIN transfers t ON t.id=a.transfer_id LEFT JOIN transfer_naming n ON n.transfer_id=t.id
                            WHERE a.user_id=? AND a.scope_key=? AND a.episode=? AND a.variant=?
                            ORDER BY a.destination=? DESC''',(user['id'],acquisition['scope_key'],episode,variant,destination)).fetchall()
                        valid=[]
                        for claim in claims:
                            if claim['state'] in {'FAILED','CANCELED'}:continue
                            if claim['state']=='FILES_READY' and 'verified_tasks' in acquisition and claim['transfer_id'] not in acquisition['verified_tasks']:continue
                            meta=json.loads(claim['metadata'] or '{}')
                            from . import releases
                            if meta.get('release') and releases.admit({'title':title,'release':meta['release']},{**releases.rules((naming or {}).get('rules') or {}),'allow_batches':True}):continue
                            valid.append(claim['transfer_id'])
                        candidates.append(set(valid))
                    common=set.intersection(*candidates) if candidates and all(candidates) else set()
                    if common:reuse=sorted(common)[0]
                    elif any(candidates):raise AppError('EPISODES_ALREADY_QUEUED','部分剧集已在处理中，请刷新清单',409)
                row=c.execute('SELECT id FROM transfers WHERE id=?',(reuse,)).fetchone() if reuse else c.execute('SELECT id FROM transfers WHERE account_uid=? AND infohash=?',(b['account_uid'],infohash)).fetchone()
                tid=row['id'] if row else secrets.token_hex(16)
                if not row:c.execute('INSERT INTO transfers(id,account_uid,infohash,magnet,title,work_id,state,created_at,updated_at) VALUES(?,?,?,?,?,?,\'NEW\',?,?)',
                    (tid,b['account_uid'],infohash,magnet,str(title or infohash)[:300],str(work_id)[:150],now,now))
                if not row and snapshot is not None:
                    c.execute('INSERT INTO transfer_destination_defaults VALUES(?,?,?)',(tid,snapshot[0],snapshot[1]))
                elif naming and not c.execute('SELECT work_id FROM transfers WHERE id=?',(tid,)).fetchone()['work_id']:
                    c.execute('UPDATE transfers SET work_id=? WHERE id=?',(str(work_id),tid))
                c.execute('INSERT OR IGNORE INTO transfer_owners VALUES(?,?)',(tid,user['id']))
                if eps and acquisition.get('scope_key'):
                    for episode in eps:
                        c.execute('''INSERT INTO acquisition_claims VALUES(?,?,?,?,?,?)
                            ON CONFLICT(user_id,scope_key,episode,variant,destination) DO UPDATE SET transfer_id=excluded.transfer_id''',
                            (user['id'],acquisition['scope_key'],episode,variant,destination,tid))
                if naming and (not row or c.execute('SELECT work_id FROM transfers WHERE id=?',(tid,)).fetchone()['work_id']==str(work_id)):
                    c.execute('INSERT OR IGNORE INTO transfer_naming VALUES(?,?,?,?,?,?)',
                              (tid,json.dumps(naming,ensure_ascii=False),int(naming['rules'].get('rename',True)),'PENDING',None,now))
            if not row:
                self.store.event(tid,'CREATED','直接创建转存任务，无审批环节')
                if not enqueue_only:self.submit(tid)
            return self.get(user,tid)

    def claim(self,tid,states):
        with self.store.transaction() as c:
            row=c.execute('SELECT * FROM transfers WHERE id=?',(tid,)).fetchone()
            if not row or row['state'] not in states or row['lease_until']>time.time():return None
            c.execute('UPDATE transfers SET lease_until=?,lease_owner=? WHERE id=?',(time.time()+180,self.worker_id,tid))
            return dict(row)

    def update(self,tid,**values):
        allowed={'state','task_cid','task_path','alist_task_id','cloud_file_id','progress','error_code','error_message','lease_until','lease_owner','attempts','next_poll_at'}
        if not set(values)<=allowed:raise RuntimeError('Unknown transfer column')
        values['updated_at']=time.time()
        with self.store.transaction() as c:
            updated=c.execute('UPDATE transfers SET '+','.join(k+'=?' for k in values)+' WHERE id=?',(*values.values(),tid))
            if updated.rowcount and values.get('error_code')=='COOKIE_EXPIRED':
                c.executemany('INSERT OR REPLACE INTO settings VALUES(?,?)', (
                    ('cookie_error_code','COOKIE_EXPIRED'),
                    ('cookie_error','115 CK 已失效，请更新 CK'),
                ))
        if values.get('error_code'):self.store.log('warning','transfer','TASK_ERROR',tid,code=values['error_code'])
        if values.get('state'):self.store.log('info','transfer','TASK_STATE',tid,stage=values['state'])

    def submit(self,tid):
        with self.connection_lock:
            task=self.claim(tid,{'NEW'})
            if not task:return
            self.update(tid,state='SUBMITTING',error_code=None,error_message=None)
            cloud_post_started=False
            try:
                b,pan=self.scope(task)
                parent_cid,parent_path=self.task_cloud_destination(task,b,pan)
                parent_mount=self.alist.safe_path(b['mount_path'],parent_path)
                path=self.alist.safe_path(parent_mount,task['infohash'])
                if task['task_cid']:
                    cid=task['task_cid']
                elif self.store.setting('cloud_root_selection') or parent_cid!=str(b['root_cid']):
                    if any(not row.get('fid') and str(row.get('n') or row.get('name') or '')==task['infohash']
                           for row in pan.list_files(parent_cid)):
                        raise AppError('TASK_FOLDER_CONFLICT','所选目录已有同名任务目录，请核对后重试',409)
                    cid=pan.create_folder(parent_cid,task['infohash'])
                    # A successful create owns this CID. Journal it even if the
                    # following read is throttled, then verify it before submission.
                    self.update(tid,task_cid=cid,task_path=path)
                    pan.verify_child(parent_cid,cid,task['infohash'])
                else:
                    cid=pan.ensure_task_folder(parent_cid,task['infohash'])
                self.update(tid,task_cid=cid,task_path=path)
                task.update(task_cid=cid,task_path=path)
                # Do not resubmit a hash which already exists in a different daily folder.
                existing=pan.find_offline_task(task['infohash'],cid)
                if existing:
                    self.update(tid,state='CLOUD_DOWNLOADING',progress=float(existing.get('percentDone') or 0),next_poll_at=0)
                    self.store.event(tid,'RECOVERED','已关联专用目录内的同一磁力任务')
                else:
                    self.alist.list_files(parent_mount) # refresh a newly created child folder
                    cloud_post_started=True
                    upstream_id=self.alist.submit_cloud(path,task['magnet'])
                    self.update(tid,state='CLOUD_DOWNLOADING',alist_task_id=upstream_id,next_poll_at=0)
                    self.store.event(tid,'CLOUD_SUBMITTED','已发送至 115 专用目录，等待云下载完成')
            except AppError as e:
                deferred=e.code=='PAN115_RATE_LIMITED' and not cloud_post_started and not e.uncertain
                state='NEW' if deferred else ('SUBMIT_UNKNOWN' if e.uncertain and cloud_post_started else
                    ('AUTH_REQUIRED' if e.code=='COOKIE_EXPIRED' else 'FAILED'))
                delay=max(60,getattr(e,'retry_after',0)) if deferred else 15
                self.update(tid,state=state,error_code=e.code,error_message=e.message,next_poll_at=time.time()+delay)
                self.store.event(tid,state,e.message)
            finally:self.update(tid,lease_until=0,lease_owner=None)

    def authorize(self,user,tid):
        task=self.store.one('SELECT * FROM transfers WHERE id=?',(tid,))
        allowed=task and (user['is_admin'] or self.store.one('SELECT 1 AS yes FROM transfer_owners WHERE transfer_id=? AND user_id=?',(tid,user['id'])))
        if not allowed:raise AppError('TASK_NOT_FOUND','任务不存在',404)
        return task

    @staticmethod
    def public(task):
        return {k:task[k] for k in ('id','title','work_id','infohash','state','progress','error_code','error_message','created_at','updated_at')}

    def get(self,user,tid):
        task=self.authorize(user,tid);out=self.public(task)
        out['files']=self.store.all('SELECT id,name,size,downloads FROM transfer_files WHERE transfer_id=? ORDER BY name',(tid,))
        out['events']=self.store.all('SELECT kind,message,created_at FROM transfer_events WHERE transfer_id=? ORDER BY id DESC LIMIT 15',(tid,))
        out['naming']=self.store.one('SELECT status,error FROM transfer_naming WHERE transfer_id=?',(tid,))
        if self.layout:
            row=self.layout.row(tid)
            out['organization']={key:row[key] for key in ('status','series_name','error')} if row else None
        for f in out['files']:f['download_url']=f'/api/transfers/{tid}/download/{f["id"]}'
        return out

    def list(self,user):
        if user['is_admin']:rows=self.store.all('SELECT * FROM transfers ORDER BY created_at DESC LIMIT 300')
        else:rows=self.store.all('SELECT t.* FROM transfers t JOIN transfer_owners o ON o.transfer_id=t.id WHERE o.user_id=? ORDER BY t.created_at DESC LIMIT 300',(user['id'],))
        return [self.public(x) for x in rows]

    def page(self,user,page,*,ready=False,mine=False,published=False,work_id=None):
        if not re.fullmatch(r'[0-9]{1,6}',str(page)) or not 1<=int(page):
            raise AppError('INVALID_PAGE','页码无效')
        page=int(page);limit=50
        all_owners=user['is_admin'] and not mine
        owner='' if all_owners else ' JOIN transfer_owners o ON o.transfer_id=t.id AND o.user_id=?'
        clauses=["t.state='FILES_READY'"] if ready or published else []
        order='t.created_at'
        if published:
            clauses.append("EXISTS(SELECT 1 FROM cloud_layouts l WHERE l.transfer_id=t.id AND l.status='PUBLISHED')")
            order='t.updated_at'
        args=() if all_owners else (user['id'],)
        if work_id is not None:
            if not re.fullmatch(r'[\w:~.-]{1,100}',str(work_id)):raise AppError('WORK_REQUIRED','作品编号无效')
            clauses.append('t.work_id=?')
            args+=(work_id,)
        state=' WHERE '+' AND '.join(clauses) if clauses else ''
        rows=self.store.all('SELECT t.* FROM transfers t'+owner+state+' ORDER BY '+order+' DESC,t.id DESC LIMIT ? OFFSET ?',
                            (*args,limit+1,(page-1)*limit))
        return {'tasks':[self.public(row) for row in rows[:limit]],'page':page,'has_more':len(rows)>limit}

    def poll(self,tid,force=False):
        with self.connection_lock:
            task=self.claim(tid,POLLABLE)
            if not task:return
            try:
                b,pan=self.scope(task)
                if not task['task_cid']:
                    raise AppError('SUBMIT_REQUIRES_REVIEW','提交结果不确定，需管理员核实专用目录后处理',409)
                cloud_done=task['state']=='WAITING_FILES'
                upstream=None
                if task['alist_task_id'] and not cloud_done:
                    try:upstream=self.alist.task_info(task['alist_task_id'])
                    except ProviderError as error:
                        if error.code!='ALIST_NOT_FOUND':raise
                        self.update(tid,alist_task_id=None)
                if upstream:
                    state=int(upstream.get('state',-1));self.update(tid,progress=min(100,max(0,float(upstream.get('progress') or 0))))
                    if state in ALIST_FAILED:raise AppError('CLOUD_TASK_FAILED','115 云下载未完成，请检查账号配额、资源可用性后重试',409)
                    cloud_done=state==ALIST_SUCCEEDED
                elif not cloud_done:
                    remote=pan.find_offline_task(task['infohash'],task['task_cid'])
                    if remote:
                        if int(remote.get('status',0))==-1:raise AppError('CLOUD_TASK_FAILED','115 云下载失败，请检查资源可用性',409)
                        cloud_done=int(remote.get('status',0))==2
                        self.update(tid,state='CLOUD_DOWNLOADING',progress=float(remote.get('percentDone') or 0))
                    elif task['state']=='SUBMIT_UNKNOWN':
                        # A successful empty lookup is not permission to retry an ambiguous POST.
                        self.update(tid,error_code='SUBMIT_RESULT_UNKNOWN',error_message='尚未确认提交结果，系统不会自动重复提交')
                if cloud_done:
                    self.update(tid,state='WAITING_FILES')
                    files=self.collect_files(task['task_path'])
                    if files:
                        with self.store.transaction() as c:
                            for f in files:c.execute('INSERT INTO transfer_files(id,transfer_id,path,name,size) VALUES(?,?,?,?,?) ON CONFLICT(transfer_id,path) DO UPDATE SET size=excluded.size',
                                (secrets.token_hex(16),tid,f['path'],f['name'],f['size']))
                        self.update(tid,state='FILES_READY',progress=100,error_code=None,error_message=None,attempts=0)
                        self.store.event(tid,'FILES_READY','115 转存完成，已通过 Alist 核对文件，可直接下载')
                    else:self.update(tid,state='WAITING_FILES',error_code=None,error_message='云下载完成，等待 Alist 刷新文件')
                self.update(tid,next_poll_at=time.time()+max(5,self.config.worker_interval),attempts=0)
            except AppError as e:
                attempts=task['attempts']+1
                if e.code in {'CLOUD_TASK_FAILED','TASK_SCOPE_MISMATCH','TASK_ACCOUNT_MISMATCH'}:self.update(tid,state='FAILED')
                if e.code=='COOKIE_EXPIRED':self.update(tid,state='AUTH_REQUIRED')
                self.update(tid,error_code=e.code,error_message=e.message,attempts=attempts,next_poll_at=time.time()+min(900,10*(2**min(attempts,6))))
            finally:self.update(tid,lease_until=0,lease_owner=None)

    def collect_files(self,task_path):
        results=[];queue=[(task_path,0)];seen=set()
        while queue:
            path,depth=queue.pop()
            if path in seen:continue
            seen.add(path)
            if depth>8:raise AppError('DIRECTORY_TOO_DEEP','任务目录层级过深，无法自动确认所有文件',409)
            for row in self.alist.list_files(path):
                name=str(row.get('name') or '')
                decoded=urllib.parse.unquote(name)
                if not name or decoded in {'.','..'} or any(x in decoded for x in ('/','\\','\0','\r','\n')):
                    raise AppError('UNSAFE_FILE_NAME','上游返回不安全的文件名',409)
                child=path+'/'+name
                if not child.startswith(task_path+'/'):raise AppError('UNSAFE_PATH','文件超出任务目录',403)
                if row.get('is_dir'):queue.append((child,depth+1))
                else:results.append({'path':child,'name':child[len(task_path)+1:],'size':int(row.get('size') or 0)})
                if len(results)+len(queue)>10000:raise AppError('TOO_MANY_FILES','任务文件数量超过自动校验上限',409)
        return results

    def download(self,user,tid,file_id,range_header=None):
        task=self.authorize(user,tid)
        if task['state']!='FILES_READY':raise AppError('FILES_NOT_READY','云下载尚未完成',409)
        f=self.store.one('SELECT * FROM transfer_files WHERE id=? AND transfer_id=?',(file_id,tid))
        if not f:raise AppError('FILE_NOT_FOUND','文件不存在',404)
        with self.connection_lock:
            _,pan=self.scope(task)
            layout=self.layout.row(tid) if self.layout else None
            if layout:
                if layout['status']!='PUBLISHED':raise AppError('FILES_ORGANIZING','文件整理中，请稍后再试',409)
                self.layout.check_file(task,pan,f,layout)
            if not f['path'].startswith(task['task_path']+'/') or '..' in f['path'].split('/'):
                raise AppError('UNSAFE_PATH','文件超出专用任务目录',403)
            stream=self.alist.proxy_stream(f['path'],range_header)
        return f,stream

    def retry(self,user,tid):
        task=self.authorize(user,tid)
        if task['state']=='SUBMIT_UNKNOWN':raise AppError('AMBIGUOUS_SUBMISSION','提交结果尚未确认，请刷新核查；不会自动重复提交',409)
        if task['state'] not in {'FAILED','AUTH_REQUIRED'}:raise AppError('NOT_RETRYABLE','此任务当前不需要重新提交',409)
        with self.connection_lock:
            self.scope(task)
            self.update(tid,state='NEW',attempts=0,next_poll_at=0,lease_until=0)
            self.submit(tid)
        return self.get(user,tid)

    def tick(self):
        self.reconcile_connection()
        if self.store.setting('update_maintenance')=='1':return
        binding=self.store.binding(False)
        if binding and binding['ready'] and self.layout and binding['root_name']!=self.store.setting('cloud_root_name','anime'):
            if self.store.setting('connection_error_code')=='COOKIE_EXPIRED':return
            try:
                with self.connection_lock:self.scope()
                with self.store.transaction() as db:db.execute("DELETE FROM settings WHERE key IN ('connection_error','connection_error_code')")
            except AppError as error:
                self.store.set_setting('connection_error',error.message);self.store.set_setting('connection_error_code',error.code);return
        # Persisted NEW tasks are safe to claim after a restart. An interrupted
        # SUBMITTING task is ambiguous and must never be silently sent again.
        with self.store.transaction() as c:
            c.execute("UPDATE transfers SET state=CASE WHEN task_cid IS NULL THEN 'NEW' ELSE 'SUBMIT_UNKNOWN' END,lease_until=0,error_code='WORKER_RESTARTED',error_message='提交过程中工作进程中断，正在核实上游结果' WHERE state='SUBMITTING' AND lease_until<?",(time.time(),))
        if not self.store.binding(False) or not self.store.binding(False)['ready']:return
        for row in self.store.all("SELECT id,state FROM transfers WHERE lease_until<? AND next_poll_at<=? AND state IN ('NEW','SUBMIT_UNKNOWN','CLOUD_DOWNLOADING','WAITING_FILES') ORDER BY created_at LIMIT 10",(time.time(),time.time())):
            if row['state']=='NEW':self.submit(row['id'])
            else:self.poll(row['id'])
