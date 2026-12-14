"""Queue, verify and repair links to files in the managed 115 library."""
import hashlib
import json
from pathlib import Path
import re
import time

from .errors import AppError
from .library import _is_video
from .notifications import enqueue


class StrmLibrary:
    def __init__(self, store, workflow, library, links, media):
        self.store, self.workflow, self.library = store, workflow, library
        self.links, self.media = links, media
        self.root = library.root / '.strm'
        with store.transaction() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS strm_queue (
                    transfer_id TEXT NOT NULL REFERENCES transfers(id),
                    user_id INTEGER NOT NULL REFERENCES users(id),
                    subscription_id TEXT NOT NULL DEFAULT '',
                    revision INTEGER NOT NULL DEFAULT 0,
                    episodes TEXT NOT NULL DEFAULT '[]',
                    next_retry REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
                    state TEXT NOT NULL DEFAULT 'WAITING', error TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (transfer_id,user_id,subscription_id)
                );
                CREATE INDEX IF NOT EXISTS strm_queue_due ON strm_queue(state,next_retry);
                CREATE TABLE IF NOT EXISTS strm_checks (
                    item_id TEXT PRIMARY KEY REFERENCES strm_items(id),
                    state TEXT NOT NULL, checked_at REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS strm_postprocess (
                    id TEXT PRIMARY KEY, transfer_id TEXT NOT NULL REFERENCES transfers(id),
                    item_ids TEXT NOT NULL, due REAL NOT NULL, attempts INTEGER NOT NULL DEFAULT 0,
                    done INTEGER NOT NULL DEFAULT 0
                );
            """)

    def require_enabled(self):
        origin = self.store.setting('strm_origin','')
        if not origin:
            raise AppError('STRM_DISABLED','请在设置中填写 STRM 播放地址',409)
        if self.store.setting('update_maintenance')=='1':
            raise AppError('UPDATE_IN_PROGRESS','更新中，请稍后再试',503)
        return origin

    def put(self, db, user, tid, episodes=(), following=None, *, retry=False):
        sid, revision = following or ('',0)
        if sid and not db.execute("SELECT 1 FROM subscriptions WHERE id=? AND user_id=? AND source_kind!='automatic'",
                                  (sid,user['id'])).fetchone():
            raise AppError('INVALID_DESTINATION','此规则不支持 STRM',409)
        previous=db.execute('SELECT episodes,state FROM strm_queue WHERE transfer_id=? AND user_id=? AND subscription_id=?',
                            (tid,user['id'],sid)).fetchone()
        values=sorted(set(episodes)|set(json.loads(previous['episodes']) if previous else []))
        if previous and previous['state']=='DONE' and values==json.loads(previous['episodes']) and not retry:
            return
        db.execute("""INSERT INTO strm_queue(transfer_id,user_id,subscription_id,revision,episodes)
            VALUES(?,?,?,?,?) ON CONFLICT(transfer_id,user_id,subscription_id) DO UPDATE SET
            episodes=excluded.episodes, revision=excluded.revision, state='WAITING', error='', next_retry=0, attempts=0""",
                   (tid,user['id'],sid,revision,json.dumps(values)))

    def request(self, user, tid, episodes=()):
        self.require_enabled()
        self.workflow.authorize(user,tid)
        with self.store.transaction() as db:
            self.put(db,user,tid,episodes)
        return {'transfer_id':tid,'destination':'strm'}

    @staticmethod
    def ids(values, limit):
        if not isinstance(values,list) or not 1<=len(values)<=limit or any(
                not isinstance(ident,str) or not re.fullmatch('[a-f0-9]{32}',ident) for ident in values):
            raise AppError('INVALID_STRM_REQUEST','请选择有效项目')
        return list(dict.fromkeys(values))

    def requests(self,user,values):
        ids=self.ids(values,25)
        self.require_enabled()
        with self.workflow.connection_lock:
            for tid in ids:self.workflow.authorize(user,tid)
            with self.store.transaction() as db:
                for tid in ids:self.put(db,user,tid,retry=True)
        return {'queued':ids}

    def create(self,user,tid,data,*,episodes=()):
        if not isinstance(data,dict) or set(data)-{'file_ids'}:
            raise AppError('INVALID_STRM_REQUEST','STRM 请求无效')
        wanted=set(self.ids(data['file_ids'],100)) if 'file_ids' in data else None
        with self.workflow.connection_lock:
            origin=self.require_enabled()
            task=self.workflow.authorize(user,tid)
            if task['state']!='FILES_READY':
                raise AppError('FILES_NOT_READY','转存完成后可生成 STRM',409)
            layout=self.workflow.layout.row(tid)
            if not layout or layout['status']!='PUBLISHED' or not layout['series_name']:
                raise AppError('STRM_LAYOUT_NOT_READY','请先完成云端整理后生成 STRM',409)
            _,pan=self.workflow.scope(task)
            relative=self.library._safe_name(layout.get('target_path') or layout['series_name'])
            base=self.root/relative
            if not base.resolve().is_relative_to(self.root) or self.root.is_symlink():
                raise AppError('UNSAFE_MEDIA_PATH','STRM 目录不安全',409)
            rows=[item for item in self.store.all('SELECT * FROM transfer_files WHERE transfer_id=? ORDER BY name',(tid,))
                  if _is_video(item['name']) and (wanted is None or item['id'] in wanted)]
            if wanted is not None and wanted!={item['id'] for item in rows}:
                raise AppError('INVALID_STRM_REQUEST','所选视频已变化，请刷新')
            if episodes:
                coverage={item['id']:{n for _,n in self.library.episodes_for(item['id'],item['name'])} for item in rows}
                rows=[item for item in rows if coverage[item['id']].intersection(episodes)]
                if not set(episodes)<=set().union(*(coverage[item['id']] for item in rows)):
                    raise AppError('STRM_EPISODES_MISSING','所选剧集尚未确认',409)
            if not rows or len(rows)>100:
                raise AppError('STRM_FILES_NOT_FOUND','请选择 1 至 100 个视频',409)
            # Check the complete selection before any local writes.
            for item in rows:self.workflow.layout.check_file(task,pan,item,layout)
            result=[]
            for item in rows:
                name=Path(item['name']).name
                existing=self.store.one("""SELECT target_path FROM strm_items WHERE transfer_id=? AND file_id=?
                    AND owner_user_id=? AND status IN ('ACTIVE','WRITING')""",(tid,item['id'],user['id']))
                if existing and not Path(existing['target_path']).resolve().is_relative_to(self.root):
                    raise AppError('STRM_CONFLICT','STRM 路径已变化',409)
                result.append(self.links.create_cloud(tid,item['id'],user['id'],base/name,item['name'],item['size'],base_url=origin))
            ids=sorted(item['id'] for item in result)
            fingerprint=hashlib.sha256('|'.join(ids).encode()).hexdigest()
            postprocess=self.store.setting('nfo_enabled')=='1' or bool(self.media.list())
            with self.store.transaction() as db:
                for item in result:
                    db.execute("INSERT OR REPLACE INTO strm_checks VALUES(?,'OK',?)",(item['id'],time.time()))
                    enqueue(self.store,db,'strm_ready',item['id'])
                if postprocess:
                    db.execute("INSERT OR IGNORE INTO strm_postprocess(id,transfer_id,item_ids,due) VALUES(?,?,?,?)",
                               (fingerprint,tid,json.dumps(ids),time.time()))
            return {'transfer_id':tid,'items':result,'mode':'cloud'}

    def finish_media(self,task,layout,outputs,fingerprint):
        if self.store.setting('nfo_enabled')=='1' and task['work_id']:
            if not layout or layout['status']!='PUBLISHED':
                raise AppError('STRM_LAYOUT_NOT_READY','等待云端整理',409)
            items=[{'file_id':row['file_id'],'name':row['source_name'],'target_path':row['target_path']} for row in outputs]
            self.library.write_nfo(task|{'transfer_id':task['id']},items,series_path=self.root/layout['series_name'],strm=True)
        self.media.enqueue_paths('strm:'+fingerprint,[row['target_path'] for row in outputs])

    def postprocess(self):
        rows=self.store.all("""SELECT p.*,t.work_id FROM strm_postprocess p JOIN transfers t ON t.id=p.transfer_id
            WHERE p.done=0 AND p.due<=? ORDER BY p.due LIMIT 2""",(time.time(),))
        origin=self.store.setting('strm_origin','')
        if not origin:return
        for row in rows:
            try:
                with self.workflow.connection_lock:
                    outputs=[]
                    pending=False
                    for ident in json.loads(row['item_ids']):
                        item=self.store.one("SELECT * FROM strm_items WHERE id=?",(ident,))
                        if not item or item['status']!='ACTIVE':
                            # A revoked item is already settled; an absent row
                            # can only be a stale postprocess record.
                            continue
                        state=self.local_state(item,origin)
                        if state=='OK':outputs.append(item)
                        elif state in {'MISSING_LINK','UNAVAILABLE'}:pending=True
                    # Do not mark the postprocess complete while a temporary
                    # missing/invalid link prevents NFO generation or media
                    # refresh.  The durable retry is what makes a restart or
                    # a transient Alist outage recover without manual repair.
                    if pending:
                        raise AppError('STRM_POSTPROCESS_PENDING','等待 STRM 文件可用',503)
                    if outputs:
                        self.finish_media({'id':row['transfer_id'],'work_id':row['work_id']},
                                          self.workflow.layout.row(row['transfer_id']),outputs,row['id'])
                with self.store.transaction() as db:db.execute('UPDATE strm_postprocess SET done=1 WHERE id=?',(row['id'],))
            except (AppError,OSError):
                with self.store.transaction() as db:
                    db.execute('UPDATE strm_postprocess SET due=?,attempts=attempts+1 WHERE id=?',
                               (time.time()+min(3600,60*2**min(row['attempts'],6)),row['id']))

    def local_state(self,row,origin):
        path=Path(row['target_path'])
        try:
            if not path.resolve().is_relative_to(self.root) or self.root.is_symlink() or path.is_symlink():
                return 'ALTERED'
            if not path.is_file():return 'MISSING_LINK'
            url=self.play_url(row)
            if url and path.stat().st_size<=8192 and path.read_text(encoding='utf-8')==origin+url+'\n':
                return 'OK'
        except (OSError,UnicodeError,RuntimeError):
            return 'UNAVAILABLE'
        return 'ALTERED'

    def play_url(self,row):
        expires=int(row['expires_at'])
        if expires and expires<time.time():return ''
        token=self.links._token({'id':row['id'],'exp':expires})
        if hashlib.sha256(token.encode()).hexdigest()==row['token_hash']:
            return self.links.endpoint+'/'+token
        return ''

    def status(self,user,tid=''):
        origin=self.store.setting('strm_origin','')
        rows=self.store.all("""SELECT s.*,c.state health FROM strm_items s LEFT JOIN strm_checks c ON c.item_id=s.id
            WHERE s.owner_user_id=? AND (?='' OR s.transfer_id=?) AND s.status IN ('ACTIVE','REVOKED')
            ORDER BY s.created_at DESC LIMIT 100""",(user['id'],tid,tid))
        items=[]
        for row in rows:
            value={key:row[key] for key in ('id','transfer_id','status','health')}
            value['name']=Path(row['target_path']).name
            if row['status']=='ACTIVE':
                local=self.local_state(row,origin) if origin else 'DISABLED'
                if local!='OK':value['health']=local
                elif row['health']=='OK':value['url']=self.play_url(row)
            items.append(value)
        return {'enabled':bool(origin),'items':items,'queue':self.queue_status(user,tid)}

    def inventory(self,user,cloud):
        origin=self.store.setting('strm_origin','')
        if not origin or not cloud:return []
        files={(file['transfer_id'],file['file_id']):file for file in cloud}
        items=[]
        for tid in set(file['transfer_id'] for file in cloud):
            rows=self.store.all("SELECT * FROM strm_items WHERE transfer_id=? AND owner_user_id=? AND status='ACTIVE'",(tid,user['id']))
            for row in rows:
                file=files.get((tid,row['file_id']))
                if file and self.local_state(row,origin)=='OK':
                    items.append({**file,'strm_id':row['id']})
        return items

    def pending(self,user,tasks):
        rows=self.store.all("SELECT transfer_id,episodes,subscription_id,revision FROM strm_queue WHERE user_id=? AND state='WAITING'",(user['id'],))
        result=set()
        for row in rows:
            if row['transfer_id'] in tasks and self.current(row):
                values=json.loads(row['episodes'])
                result.update(values or tasks[row['transfer_id']])
        return sorted(result)

    def queue_status(self,user,tid=''):
        return self.store.all("""SELECT transfer_id,state,error FROM strm_queue
            WHERE user_id=? AND (?='' OR transfer_id=?) ORDER BY transfer_id LIMIT 100""",(user['id'],tid,tid))

    def current(self,row):
        sid=row['subscription_id']
        if not sid:return True
        sub=self.store.one("SELECT revision,enabled,removed,lifecycle FROM subscriptions WHERE id=? AND source_kind!='automatic'",(sid,))
        return bool(sub and sub['revision']==row['revision'] and sub['enabled'] and not sub['removed']
                    and sub['lifecycle']=='following' and self.store.setting('rss_paused','0')!='1')

    def tick(self):
        if not self.store.setting('strm_origin','') or self.store.setting('update_maintenance')=='1':return
        rows=self.store.all("""SELECT q.*,u.id,u.is_admin FROM strm_queue q
            JOIN users u ON u.id=q.user_id JOIN transfers t ON t.id=q.transfer_id
            JOIN cloud_layouts l ON l.transfer_id=t.id LEFT JOIN subscriptions s ON s.id=q.subscription_id
            WHERE q.state='WAITING'
            AND q.next_retry<=? AND t.state='FILES_READY' AND l.status='PUBLISHED' AND u.disabled=0
            AND (q.subscription_id='' OR (?=0 AND s.enabled=1 AND s.removed=0 AND s.lifecycle='following'
                 AND s.revision=q.revision AND s.user_id=q.user_id AND s.source_kind!='automatic'))
            ORDER BY q.next_retry LIMIT 5""",(time.time(),int(self.store.setting('rss_paused','0')=='1')))
        for row in rows:
            key=(row['transfer_id'],row['user_id'],row['subscription_id'])
            try:
                with self.workflow.connection_lock:
                    if not self.current(row):continue
                    self.create({'id':row['id'],'is_admin':row['is_admin']},row['transfer_id'],{},episodes=json.loads(row['episodes']))
                    with self.store.transaction() as db:
                        db.execute("""UPDATE strm_queue SET state='DONE',error='' WHERE transfer_id=? AND user_id=?
                            AND subscription_id=? AND revision=? AND episodes=?""",(*key,row['revision'],row['episodes']))
            except (AppError,OSError) as error:
                self.delay(row,getattr(error,'code','STRM_WRITE_FAILED'))

    def delay(self,row,code):
        with self.store.transaction() as db:
            db.execute("""UPDATE strm_queue SET next_retry=?,attempts=attempts+1,error=? WHERE
                transfer_id=? AND user_id=? AND subscription_id=? AND revision=?""",
                       (time.time()+min(1800,30*2**min(row['attempts'],6)),code,row['transfer_id'],
                        row['user_id'],row['subscription_id'],row['revision']))

    def inspect(self,user,item_id,*,repair=False):
        row=self.store.one("SELECT * FROM strm_items WHERE id=? AND owner_user_id=? AND status='ACTIVE'",(item_id,user['id']))
        if not row:raise AppError('STRM_NOT_FOUND','STRM 文件不存在',404)
        origin=self.store.setting('strm_origin','')
        state=self.local_state(row,origin) if origin else 'DISABLED'
        if state in {'OK','MISSING_LINK'}:
            try:
                with self.workflow.connection_lock:
                    task=self.workflow.authorize(user,row['transfer_id'])
                    _,pan=self.workflow.scope(task)
                    layout=self.workflow.layout.row(task['id'])
                    file=self.store.one('SELECT * FROM transfer_files WHERE transfer_id=? AND id=?',(task['id'],row['file_id']))
                    if not file or file['size']!=row['size'] or not layout or layout['status']!='PUBLISHED':
                        raise AppError('STRM_SOURCE_MISSING','云端文件已变化',409)
                    self.workflow.layout.check_file(task,pan,file,layout)
                    if repair and state=='MISSING_LINK':
                        self.create(user,task['id'],{'file_ids':[file['id']]})
                        state='OK'
                    if state=='OK':
                        # Re-resolve AList's URL and verify the origin accepts ranges.
                        _,stream=self.workflow.download(user,task['id'],file['id'],'bytes=0-0')
                        try:
                            if stream.status!=206 or stream.headers.get('Content-Range')!=f"bytes 0-0/{file['size']}":
                                state='UNAVAILABLE'
                        finally:stream.close()
            except AppError as error:
                state='SOURCE_CHANGED' if error.code in {'FILE_SCOPE_CHANGED','STRM_SOURCE_MISSING','TASK_NOT_FOUND'} else 'UNAVAILABLE'
        with self.store.transaction() as db:
            db.execute('INSERT OR REPLACE INTO strm_checks VALUES(?,?,?)',(item_id,state,time.time()))
        return {'id':item_id,'health':state}

    def check_due(self):
        if not self.store.setting('strm_origin','') or self.store.setting('update_maintenance')=='1':return
        rows=self.store.all("""SELECT a.id,u.id user_id,u.is_admin FROM strm_items a
            JOIN users u ON u.id=a.owner_user_id LEFT JOIN strm_checks c ON c.item_id=a.id
            WHERE a.status='ACTIVE' AND u.disabled=0 AND coalesce(c.checked_at,0)<?
            ORDER BY coalesce(c.checked_at,0) LIMIT 1""",(time.time()-86400,))
        for row in rows:self.inspect({'id':row['user_id'],'is_admin':row['is_admin']},row['id'])
