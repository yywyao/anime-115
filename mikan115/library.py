"""Persistent, isolated downloads from confirmed Alist transfer files.

This queue deliberately accepts file IDs, never caller-supplied paths.  The
workflow remains the authority for ownership, binding scope, and the Alist
stream; this module only stages a verified stream into the local library.
"""
import json
import contextlib
import errno
import hashlib
import http.client
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import time
import datetime
import unicodedata

from .errors import AppError,ProviderError
from . import naming_templates, releases
from .download_resume import item_lock, partial_identity, response_matches, validator
from .subtitles import match_subtitles
from .library_paths import (assert_directory_identity,check_cross_device,contained_directory,hold_download_directory,
                            migrate_library,plan_root,rename_noreplace,resolve_root,snapshot_default_root_id)
from .notifications import emit, enqueue, observe_episodes
from .resource_limits import ResourceLimits


_SCHEMA = '''
CREATE TABLE IF NOT EXISTS library_tasks (
 id TEXT PRIMARY KEY, transfer_id TEXT NOT NULL, owner_user_id INTEGER NOT NULL,
 status TEXT NOT NULL, root_path TEXT NOT NULL, metadata TEXT NOT NULL,
 expected_episodes TEXT NOT NULL, aired_episodes TEXT NOT NULL DEFAULT '[]', episodes TEXT NOT NULL, missing_episodes TEXT NOT NULL,
 error TEXT NOT NULL DEFAULT '', lease_until REAL NOT NULL DEFAULT 0,
 lease_owner TEXT, created_at REAL NOT NULL, updated_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS library_roots (
 id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, device TEXT NOT NULL, inode TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS library_items (
 id TEXT PRIMARY KEY, library_task_id TEXT NOT NULL REFERENCES library_tasks(id),
 file_id TEXT NOT NULL, name TEXT NOT NULL, size INTEGER NOT NULL,
 target_path TEXT NOT NULL, status TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
 UNIQUE(library_task_id,file_id));
CREATE INDEX IF NOT EXISTS library_tasks_transfer ON library_tasks(transfer_id);
CREATE TABLE IF NOT EXISTS library_publish (
 item_id TEXT PRIMARY KEY REFERENCES library_items(id) ON DELETE CASCADE, identity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS library_verified (
 item_id TEXT PRIMARY KEY REFERENCES library_items(id) ON DELETE CASCADE, identity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS library_partial (
 item_id TEXT PRIMARY KEY REFERENCES library_items(id) ON DELETE CASCADE,
 identity TEXT NOT NULL, etag TEXT NOT NULL, committed INTEGER NOT NULL, digest TEXT NOT NULL,
 basename TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS library_requests (
 transfer_id TEXT NOT NULL REFERENCES transfers(id), user_id INTEGER NOT NULL REFERENCES users(id),
 status TEXT NOT NULL DEFAULT 'WAITING', error TEXT, next_retry REAL NOT NULL DEFAULT 0,
 file_ids TEXT,
 PRIMARY KEY(transfer_id,user_id));
CREATE TABLE IF NOT EXISTS library_postprocess (
 task_id TEXT PRIMARY KEY REFERENCES library_tasks(id), attempts INTEGER NOT NULL DEFAULT 0,
 due_at REAL NOT NULL, state TEXT NOT NULL DEFAULT 'PENDING');
CREATE INDEX IF NOT EXISTS library_postprocess_due ON library_postprocess(state,due_at);
'''
_TRANSIENT={'UPSTREAM_UNAVAILABLE','UPSTREAM_HTTP_ERROR','LIBRARY_UPSTREAM_FAILED','LIBRARY_STREAM_INTERRUPTED',
            'LIBRARY_LEASE_LOST','LIBRARY_RESUME_LIMIT','PAN115_RATE_LIMITED'}
_CHECKPOINT_BYTES=8*1024*1024


def _episodes(name, confirmed_season=None):
    """Return explicit (season, episode) pairs; never infer a season."""
    text=Path(name).name
    lowered=text.lower()
    if re.search(r'(?i)\b(?:op|ed|opening|ending|sample|preview|pv)\b',lowered):return set()
    parsed=releases.parse(text)
    if parsed['episodes']:
        season=parsed['season'] if parsed['season'] is not None else confirmed_season
        if confirmed_season is not None and season is not None and season!=confirmed_season:return set()
        return {(season,n) for n in parsed['episodes'] if type(n) is int and 0<n<=9999}
    season=None
    match=re.search(r'(?i)\bS(\d{1,2})\s*[-_. ]?E(\d{1,4})\b',text)
    if match:
        season,episode=int(match[1]),int(match[2])
    else:
        match=re.search(r'(?i)\bepisode\s*[-_. ]?(\d{1,4})\b',text)
        if match:
            episode=int(match[1]);season=confirmed_season
        else:
            match=re.search(r'(?i)\b(?:EP?|E)[ ._-]?(\d{1,4})\b',text)
            if not match:
                match=re.search(r'(?:第\s*)(\d{1,4})(?:\s*[集话話])',text)
            if not match:
                parsed=releases.parse(text)
                parsed_episodes=parsed.get('episodes') or []
                return {(confirmed_season,n) for n in parsed_episodes if isinstance(n,int) and n>0}
            episode=int(match[1]);season=confirmed_season
    if episode<1:return set()
    if confirmed_season is not None and season is not None and season!=confirmed_season:return set()
    return {(season,episode)}


def _is_video(name):
    return Path(name).suffix.lower() in {'.mkv','.mp4','.avi','.mov','.webm','.ts','.m2ts','.flv','.wmv'}


class Library:
    def __init__(self,store,workflow,root=None,catalog=None):
        self.store,self.workflow,self.catalog=store,workflow,catalog
        self.workflow.library=self
        base=Path(store.data).resolve()
        target=(base/'library' if root is None else Path(root).absolute())
        if not target.is_relative_to(base):
            raise AppError('INVALID_LIBRARY_ROOT','入库目录必须位于应用数据目录内',503)
        self.root=contained_directory(base,target)
        self.root.mkdir(parents=True,exist_ok=True)
        self.limits=ResourceLimits(store)
        with self.store.transaction() as db:
            db.executescript(_SCHEMA)
            db.execute('''CREATE TABLE IF NOT EXISTS transfer_destination_defaults (
                transfer_id TEXT PRIMARY KEY REFERENCES transfers(id) ON DELETE CASCADE,
                cloud_directory_id TEXT, vps_root_id TEXT)''')
            columns={row['name'] for row in db.execute('PRAGMA table_info(library_tasks)')}
            if 'aired_episodes' not in columns:db.execute("ALTER TABLE library_tasks ADD COLUMN aired_episodes TEXT NOT NULL DEFAULT '[]'")
            if 'retry_count' not in columns:db.execute('ALTER TABLE library_tasks ADD COLUMN retry_count INTEGER NOT NULL DEFAULT 0')
            columns={row['name'] for row in db.execute('PRAGMA table_info(library_requests)')}
            if 'file_ids' not in columns:db.execute('ALTER TABLE library_requests ADD COLUMN file_ids TEXT')
        if self.store.setting('destination_defaults_migration_pending')=='1':
            root_id=snapshot_default_root_id(self)
            with self.store.transaction() as db:
                db.execute('UPDATE transfer_destination_defaults SET vps_root_id=? WHERE vps_root_id IS NULL',(root_id,))
                db.execute("INSERT INTO settings VALUES('destination_defaults_migration_pending','0') ON CONFLICT(key) DO UPDATE SET value='0'")

    def get_default_root(self):
        selected=self.store.setting('library_selected_root','')
        if selected:
            row=self.store.one('SELECT id,path FROM library_roots WHERE id=?',(selected,))
            if not row:raise AppError('LIBRARY_ROOT_NOT_REGISTERED','默认 VPS 目录未登记',409)
            resolve_root(self,selected)
            return {'id':row['id'],'name':row['path'] or '/'}
        from .library_paths import storage_root_name
        return {'id':None,'name':self.store.setting('library_root_name') or storage_root_name(self.store)}

    def snapshot_root_id(self,root_id=None):
        return snapshot_default_root_id(self,root_id)

    @staticmethod
    def _user_id(user):
        try:value=int(user['id'])
        except (KeyError,TypeError,ValueError):raise AppError('AUTH_REQUIRED','请先登录',401)
        if value<=0:raise AppError('AUTH_REQUIRED','请先登录',401)
        return value

    @staticmethod
    def _safe_name(name):
        if not isinstance(name,str) or not name or '\0' in name or '\\' in name:
            raise AppError('UNSAFE_LIBRARY_NAME','文件名不安全，未写入本地目录',409)
        path=PurePosixPath(name)
        if path.is_absolute() or any(part in {'','.','..'} for part in path.parts):
            raise AppError('UNSAFE_LIBRARY_NAME','文件名不安全，未写入本地目录',409)
        return path

    def episodes_for(self,file_id,name,season=None):
        record=self.store.one('SELECT season,episodes FROM transfer_episode_numbers WHERE file_id=?',(file_id,))
        if not record:return _episodes(name,season)
        if season is not None and record['season']!=season:return set()
        return {(record['season'],number) for number in json.loads(record['episodes']) if type(number) is int and 0<number<=9999}

    def _destination(self,tid,task_id,subdirectory='',root_id=None):
        layout=getattr(self.workflow,'layout',None)
        series=layout.row(tid) if layout else None
        base=resolve_root(self,root_id)
        if series and series['status']=='PUBLISHED':
            name=str(series['series_name'])
            if self._safe_name(name).parts!=(name,):raise AppError('UNSAFE_LIBRARY_PATH','系列目录无效',409)
            target=base/name
            if series.get('directory_mode') in {'season','custom'}:
                season_name=str(series.get('target_name') or '')
                if self._safe_name(season_name).parts!=(season_name,):raise AppError('UNSAFE_LIBRARY_PATH','季目录无效',409)
                target=target/season_name
        else:target=base/'未分类'/task_id
        if subdirectory:
            if not series or series['status']!='PUBLISHED':
                raise AppError('FILES_ORGANIZING','请先完成系列和季集整理',409)
            target=target/naming_templates.vps_subdirectory(subdirectory)
        return contained_directory(self.root,target)

    def _reserve_targets(self,db,items):
        """Defer hashing to the worker, outside the reservation transaction."""
        existing={unicodedata.normalize('NFKC',str(Path(r['target_path']).resolve())).casefold()
                  for r in db.execute('SELECT target_path FROM library_items')}
        for item in items:
            target=Path(item[5]);key=unicodedata.normalize('NFKC',str(target.resolve())).casefold()
            if (key in existing or os.path.lexists(target)) and not (target.is_file() and not target.is_symlink() and self._source_digest(item[2],db)):
                raise AppError('LIBRARY_FILE_CONFLICT','系列中已有同名文件，未覆盖，请核对文件名',409)
            existing.add(key)

    @staticmethod
    def _source_digest(file_id,db):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='cloud_outputs'").fetchone():return ''
        row=db.execute("SELECT digest FROM cloud_outputs WHERE file_id=? AND status='DONE'",(file_id,)).fetchone()
        return row['digest'] if row else ''

    def _reuse_local_file(self,row,item,target):
        with contextlib.closing(self.store.connect()) as db:expected=self._source_digest(item['file_id'],db)
        identity=self._file_identity(target)
        if not expected or not identity or target.stat().st_size!=item['size']:return False
        def nofollow(path,flags):return os.open(path,flags|getattr(os,'O_NOFOLLOW',0))
        with open(target,'rb',opener=nofollow) as source:
            if hashlib.file_digest(source,'sha1').hexdigest()!=expected or self._file_identity(target)!=identity:return False
        with self.store.transaction() as db:
            if not self._lease_owned(row,db):raise ProviderError('LIBRARY_LEASE_LOST','入库任务已由其他工作进程接管')
            db.execute('INSERT OR REPLACE INTO library_publish VALUES(?,?)',(item['id'],identity))
        return True

    def _task_row(self,library_id):
        return self.store.one('SELECT * FROM library_tasks WHERE id=?',(library_id,))

    def _authorize(self,user,row):
        if not row:raise AppError('LIBRARY_TASK_NOT_FOUND','入库任务不存在',404)
        self.workflow.get(user,row['transfer_id'])
        return row

    @staticmethod
    def _following_valid(db,owner,following):
        if following is None:return True
        if not isinstance(following,(tuple,list)) or len(following)!=2:return False
        subscription_id,revision=str(following[0]),following[1]
        try:revision=int(revision)
        except (TypeError,ValueError):return False
        row=db.execute('''SELECT s.enabled,s.removed,s.revision,u.disabled,
                                 COALESCE((SELECT value FROM settings WHERE key='rss_paused'),'0') AS paused
                          FROM subscriptions s JOIN users u ON u.id=s.user_id
                          WHERE s.id=? AND s.user_id=?''',(subscription_id,owner)).fetchone()
        return bool(row and row['enabled'] and not row['removed'] and not row['disabled']
                    and int(row['revision'])==revision and row['paused']!='1')

    def _extend_existing(self,user,row,source_files,ids,owner,following):
        existing=self.store.all('SELECT file_id,name,size,target_path,status FROM library_items WHERE library_task_id=?',(row['id'],))
        present={str(item['file_id']) for item in existing};new_ids=[file_id for file_id in ids if file_id not in present]
        if not new_ids:
            if row['status']=='FAILED':
                with self.store.transaction() as db:
                    if not self._following_valid(db,owner,following):return None
                    db.execute("UPDATE library_items SET status='QUEUED',error='' WHERE library_task_id=? AND status='FAILED'",(row['id'],))
                    db.execute("UPDATE library_tasks SET status='QUEUED',error='',lease_until=0,lease_owner=NULL,updated_at=? WHERE id=?",(time.time(),row['id']))
            return self.task(user,row['id'])
        if row['status']=='DOWNLOADING':raise AppError('LIBRARY_TASK_BUSY','入库任务正在处理，请稍后再选择文件',409)
        root=contained_directory(self.root,Path(row['root_path']))
        taken={str(Path(item['target_path']).resolve()) for item in existing};items=[];pairs=set()
        metadata=json.loads(row['metadata'] or '{}');season=metadata.get('season')
        for file_id in new_ids:
            file=source_files[file_id];relative=self._safe_name(str(file.get('name') or ''))
            try:size=int(file.get('size'))
            except (TypeError,ValueError):raise AppError('LIBRARY_SIZE_INVALID','文件大小未确认',409)
            target=str(root/relative)
            if (root/relative).resolve()!=Path(target) or target in taken:raise AppError('LIBRARY_FILE_CONFLICT','本地入库文件路径冲突',409)
            taken.add(target)
            if _is_video(str(relative)):pairs.update(self.episodes_for(file_id,str(relative),season))
            items.append((secrets.token_hex(16),row['id'],file_id,str(relative),size,target,'QUEUED',''))
        episodes=set(json.loads(row['episodes'] or '[]'));episodes.update(ep for _,ep in pairs)
        with self.store.transaction() as db:
            if not self._following_valid(db,owner,following):return None
            current=db.execute('SELECT status,episodes,aired_episodes FROM library_tasks WHERE id=?',(row['id'],)).fetchone()
            if not current:return None
            if current['status']=='DOWNLOADING':raise AppError('LIBRARY_TASK_BUSY','入库任务正在处理，请稍后再选择文件',409)
            already={str(item['file_id']) for item in db.execute('SELECT file_id FROM library_items WHERE library_task_id=?',(row['id'],)).fetchall()}
            items=[item for item in items if str(item[2]) not in already]
            if items:
                self._reserve_targets(db,items)
                db.executemany('INSERT INTO library_items VALUES(?,?,?,?,?,?,?,?)',items)
                status='QUEUED' if current['status'] in {'COMPLETE','FAILED'} else current['status']
                missing=sorted(set(json.loads(current['aired_episodes'] or '[]'))-episodes)
                db.execute('UPDATE library_tasks SET status=?,episodes=?,missing_episodes=?,error="",lease_until=0,lease_owner=NULL,updated_at=? WHERE id=?',
                           (status,json.dumps(sorted(episodes)),json.dumps(missing),time.time(),row['id']))
        return self.task(user,row['id'])

    def enqueue(self,user,tid,data=None,*,following=None):
        self.migrate_root()
        data=data or {}
        if not isinstance(data,dict):raise AppError('LIBRARY_REQUEST_INVALID','入库参数不正确',400)
        if any(key in data for key in ('expected_episodes','target_path','name')):
            raise AppError('LIBRARY_REQUEST_INVALID','预期集数、目录和文件名由目录与资源决定',400)
        owner=self._user_id(user)
        source=self.workflow.get(user,tid)
        layout=getattr(self.workflow,'layout',None)
        if layout and not layout.ready(tid):raise AppError('FILES_ORGANIZING','文件整理完成后将开始下载',409)
        work_id=str(source.get('work_id') or '')
        naming_row=self.store.one('SELECT metadata FROM transfer_naming WHERE transfer_id=?',(str(tid),))
        naming={}
        if naming_row:
            try:naming=json.loads(naming_row['metadata'] or '{}')
            except (TypeError,ValueError):naming={}
        source_id=str(naming.get('bangumi_id') or '') if str(naming.get('bangumi_id') or '').isdigit() else ''
        if not source_id and work_id.isdigit():
            infohash=str(source.get('infohash') or '')
            linked=self.store.one('SELECT 1 AS yes FROM release_sources WHERE resource_hash=? AND bangumi_id=? LIMIT 1',(infohash,work_id)) if infohash else None
            if linked:source_id=work_id
        if not source_id and work_id and not work_id.isdigit() and self.catalog is not None:
            try:
                confirmed=self.catalog.work(work_id) or {}
                candidate=str(confirmed.get('mikan_id') or confirmed.get('bangumiId') or
                              (confirmed.get('provider_ids') or {}).get('bangumi') or '')
                infohash=str(source.get('infohash') or '')
                linked=self.store.one('SELECT 1 AS yes FROM release_sources WHERE resource_hash=? AND bangumi_id=? LIMIT 1',(infohash,candidate)) if infohash and candidate.isdigit() else None
                if linked:source_id=candidate
            except Exception:source_id=''
        mikan_id=source_id if source_id.isdigit() else ''
        if 'mikan_id' in data and str(data.get('mikan_id') or '')!=mikan_id:
            raise AppError('LIBRARY_MIKAN_ID_REQUIRED','入库必须关联已确认的蜜柑作品',409)
        source_files={str(f['id']):f for f in source.get('files') or [] if f.get('id') is not None}
        requested=data.get('file_ids')
        if requested is None:requested=list(source_files)
        if not isinstance(requested,list) or not requested:
            raise AppError('LIBRARY_FILES_REQUIRED','请选择要入库的文件',400)
        ids=[str(value) for value in requested]
        if len(set(ids))!=len(ids) or any(value not in source_files for value in ids):
            raise AppError('LIBRARY_FILE_ID_INVALID','入库文件未通过任务校验',409)
        season,expected,aired=self._catalog_episodes(mikan_id)
        media_type=self._catalog_media_type(mikan_id)
        lock=getattr(self.workflow,'connection_lock',None)
        with lock if lock is not None else contextlib.nullcontext():
            self.migrate_root()
            current=self.workflow.get(user,tid)
            source_files={str(f['id']):f for f in current.get('files') or [] if f.get('id') is not None}
            if any(value not in source_files for value in ids):raise AppError('LIBRARY_FILE_CHANGED','任务文件已变化，请刷新',409)
            if data.get('file_ids') is not None:
                paths={key:file['name'] for key,file in source_files.items()}
                videos={key:[name] for key,name in paths.items() if _is_video(name)}
                chosen=set(ids)
                ids.extend(key for key,(video,_) in match_subtitles(videos,paths).items() if video in chosen and key not in chosen)
            existing=self.store.one('SELECT * FROM library_tasks WHERE transfer_id=? ORDER BY created_at DESC LIMIT 1',(str(tid),))
            if existing:return self._extend_existing(user,existing,source_files,ids,owner,following)
            subdirectory=naming.get('vps_subdirectory') or ''
            destination_defaults=self.store.one('SELECT vps_root_id FROM transfer_destination_defaults WHERE transfer_id=?',(str(tid),))
            root_id=naming.get('vps_root_id') or (destination_defaults['vps_root_id'] if destination_defaults else None) or self.store.setting('library_selected_root')
            task_id=secrets.token_hex(16);now=time.time();root=self._destination(tid,task_id,subdirectory,root_id)
            if not root.is_relative_to(self.root):raise AppError('UNSAFE_LIBRARY_PATH','入库目录不安全',503)
            metadata={'mikan_id':mikan_id,'title':str(source.get('title') or ''),'season':season,
                      'transfer_id':str(tid),'release_hash':str(naming.get('resource_hash') or source.get('infohash') or ''),
                      'owner_is_admin':bool(user.get('is_admin'))}
            if media_type:metadata['media_type']=media_type
            if subdirectory:metadata['vps_subdirectory']=subdirectory
            if root_id:metadata['vps_root_id']=root_id
            pairs=set()
            items=[]
            for file_id in ids:
                file=source_files[file_id];relative=self._safe_name(str(file.get('name') or ''))
                try:size=int(file.get('size'))
                except (TypeError,ValueError):raise AppError('LIBRARY_SIZE_INVALID','文件大小未确认',409)
                if size<0:raise AppError('LIBRARY_SIZE_INVALID','文件大小未确认',409)
                if _is_video(str(relative)):pairs.update(self.episodes_for(file_id,str(relative),season))
                item_id=secrets.token_hex(16);items.append((item_id,task_id,file_id,str(relative),size,str(root/relative),'QUEUED',''))
            episodes=sorted({episode for item_season,episode in pairs if season is None or item_season in {None,season}})
            missing=sorted(set(aired)-set(episodes))
            with self.store.transaction() as db:
                if not self._following_valid(db,owner,following):return None
                # Manual requests and RSS dispatch have separate workers. Recheck
                # under the write lock so both cannot create a job for one transfer.
                concurrent=db.execute('SELECT * FROM library_tasks WHERE transfer_id=? ORDER BY created_at DESC LIMIT 1',(str(tid),)).fetchone()
                concurrent=dict(concurrent) if concurrent else None
                if not concurrent:
                    self._reserve_targets(db,items)
                    db.execute('INSERT INTO library_tasks (id,transfer_id,owner_user_id,status,root_path,metadata,expected_episodes,aired_episodes,episodes,missing_episodes,error,lease_until,lease_owner,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                               (task_id,str(tid),owner,'QUEUED',str(root),json.dumps(metadata,ensure_ascii=False),json.dumps(expected),json.dumps(aired),json.dumps(episodes),json.dumps(missing),'',0,None,now,now))
                    db.executemany('INSERT INTO library_items VALUES(?,?,?,?,?,?,?,?)',[(x[0],x[1],x[2],x[3],x[4],x[5],x[6],x[7]) for x in items])
            if concurrent:return self._extend_existing(user,concurrent,source_files,ids,owner,following)
            return self.task(user,task_id)

    def request(self,user,tid,data=None):
        """Durable, explicit VPS intent; a cloud-only action never creates one."""
        data=data or {}
        source=self.workflow.get(user,tid)
        owner=self._user_id(user)
        selection=None
        if data:
            if source['state']!='FILES_READY':raise AppError('FILES_NOT_READY','转存完成后可选择文件',409)
            requested=data.get('file_ids')
            if not isinstance(requested,list) or not requested:
                raise AppError('LIBRARY_FILES_REQUIRED','请选择要入库的文件',400)
            source_files={str(f['id']):f for f in source.get('files') or [] if f.get('id') is not None}
            selection=[str(value) for value in requested]
            if len(set(selection))!=len(selection) or any(value not in source_files for value in selection):
                raise AppError('LIBRARY_FILE_ID_INVALID','入库文件未通过任务校验',409)
        with self.store.transaction() as db:
            db.execute("INSERT INTO library_requests(transfer_id,user_id,file_ids) VALUES(?,?,?) ON CONFLICT(transfer_id,user_id) DO UPDATE SET status='WAITING',error=NULL,next_retry=0,file_ids=excluded.file_ids",
                       (tid,owner,json.dumps(selection) if selection is not None else None))
        self.enqueue_requests(tid,raise_errors=bool(selection))
        return self.task(user,tid)

    def _enqueue_ready(self,tid,state):
        if state!='FILES_READY':return False
        layout=getattr(self.workflow,'layout',None)
        if layout and not layout.ready(tid):return False
        naming=self.store.one('SELECT auto_rename,status FROM transfer_naming WHERE transfer_id=?',(tid,))
        return not naming or not naming['auto_rename'] or naming['status']=='DONE'

    def enqueue_requests(self,tid=None,*,raise_errors=False):
        rows=self.store.all('''SELECT r.*,u.is_admin,t.state FROM library_requests r JOIN users u ON u.id=r.user_id
            JOIN transfers t ON t.id=r.transfer_id WHERE r.status='WAITING' AND r.next_retry<=? AND u.disabled=0'''+
            (' AND r.transfer_id=?' if tid else '')+' LIMIT 10',(time.time(),tid) if tid else (time.time(),))
        for row in rows:
            if not self._enqueue_ready(row['transfer_id'],row['state']):continue
            try:selection=json.loads(row['file_ids']) if row['file_ids'] is not None else None
            except (TypeError,ValueError):
                with self.store.transaction() as db:
                    db.execute("UPDATE library_requests SET error=?,next_retry=? WHERE transfer_id=? AND user_id=?",
                               ('入库文件选择已损坏，请重新选择',time.time()+60,row['transfer_id'],row['user_id']))
                if raise_errors:raise AppError('LIBRARY_REQUEST_INVALID','入库文件选择已损坏，请重新选择',409)
                continue
            data={'file_ids':selection} if selection is not None else None
            lock=getattr(self.workflow,'connection_lock',None)
            with lock if lock is not None else contextlib.nullcontext():
                try:self.enqueue({'id':row['user_id'],'is_admin':row['is_admin']},row['transfer_id'],data)
                except AppError as error:
                    with self.store.transaction() as db:db.execute('UPDATE library_requests SET error=?,next_retry=? WHERE transfer_id=? AND user_id=?',(error.message,time.time()+60,row['transfer_id'],row['user_id']))
                    if raise_errors and error.code not in {'FILES_NOT_READY','FILES_ORGANIZING'}:
                        with self.store.transaction() as db:
                            db.execute("DELETE FROM library_requests WHERE transfer_id=? AND user_id=? AND status='WAITING'",(row['transfer_id'],row['user_id']))
                        raise
                else:
                    with self.store.transaction() as db:db.execute("UPDATE library_requests SET status='SUBMITTED',error=NULL WHERE transfer_id=? AND user_id=?",(row['transfer_id'],row['user_id']))

    def _catalog_episodes(self,mikan_id):
        """Use only an exact catalog work; no highest-number inference."""
        if not mikan_id or self.catalog is None:return None,[],[]
        try:work=self.catalog.work(mikan_id) or {}
        except Exception:return None,[],[]
        scope=self.catalog.tmdb_scope(work) if hasattr(self.catalog,'tmdb_scope') else None
        if scope and scope[0]=='tv' and scope[3] is not None:
            # An episode-level identity link does not mean the series has one
            # episode. Reuse the exact season verified by the naming pipeline.
            season_data=self.store.cache_get(f'cloud-naming-season:{scope[1]}:{scope[2]}',stale=True)
            if not season_data or str(season_data.get('tmdb_id'))!=str(scope[1]) or season_data.get('defaultSeason')!=scope[2]:return scope[2],[],[]
            work={**work,'episodes':season_data.get('episodes') or []}
        episodes=work.get('episodes') or []
        seasons=sorted({int(e.get('season_number')) for e in episodes if str(e.get('season_number','')).isdigit()})
        season=seasons[0] if len(seasons)==1 else None
        expected=sorted({int(e.get('episode_number')) for e in episodes
                         if str(e.get('episode_number','')).isdigit() and int(e.get('episode_number'))>0
                         and (season is None or int(e.get('season_number'))==season)})
        today=datetime.date.today().isoformat();aired=sorted({int(e.get('episode_number')) for e in episodes
                         if str(e.get('episode_number','')).isdigit() and int(e.get('episode_number'))>0
                         and (season is None or int(e.get('season_number'))==season)
                         and isinstance(e.get('air_date'),str) and e.get('air_date')[:10] <= today})
        return season,expected,aired

    def _catalog_media_type(self,mikan_id):
        if not mikan_id or self.catalog is None:return ''
        try:
            work=self.catalog.work(mikan_id) or {}
            has_scope=hasattr(self.catalog,'tmdb_scope')
            scope=self.catalog.tmdb_scope(work) if has_scope else None
            if has_scope and not scope:return ''
            media_type=str(scope[0] if scope else work.get('media_type') or '').lower()
            return media_type if media_type in {'tv','movie'} else ''
        except Exception:return ''

    def _claim(self,library_id=None):
        lock=getattr(self.workflow,'connection_lock',None)
        with lock if lock is not None else contextlib.nullcontext():return self._claim_locked(library_id)

    def _notify_download_limits(self, db, reasons):
        if '已达到流量配额' in reasons:
            enqueue(self.store,db,'quota_reached',self.limits.period())
        if '磁盘空间不足' in reasons:
            enqueue(self.store,db,'disk_low',int(time.time())//86400)

    def _claim_locked(self,library_id=None):
        now=time.time();owner=secrets.token_hex(8)
        if library_id:
            candidates=self.store.all('SELECT * FROM library_tasks WHERE id=?',(library_id,))
        else:
            candidates=self.store.all("SELECT * FROM library_tasks WHERE status IN ('QUEUED','PAUSED') OR (status='DOWNLOADING' AND lease_until<?) ORDER BY created_at LIMIT 100",(now,))
        for candidate in candidates:
            row=dict(candidate)
            if row['status'] not in {'QUEUED','PAUSED','DOWNLOADING'} or row['lease_until']>now:
                continue
            expected=self._pending_bytes(row['id'])
            check=self.limits.check(row['root_path'],expected)
            with self.store.transaction() as db:
                eligible=db.execute("SELECT 1 FROM library_tasks WHERE id=? AND status IN ('QUEUED','PAUSED','DOWNLOADING') AND lease_until<=?",(row['id'],now)).fetchone()
                if not eligible:continue
                if check['allowed']:
                    reserved,error=self.limits.reserve(row['id'],expected,connection=db,free_bytes=check['free_bytes'])
                else:
                    reserved,error=False,'；'.join(check['reasons'])[:240]
                if not reserved:
                    db.execute('DELETE FROM traffic_reservations WHERE task_id=?',(row['id'],))
                    db.execute("UPDATE library_tasks SET status='PAUSED',error=?,lease_until=0,lease_owner=NULL,updated_at=? WHERE id=?",(error,now,row['id']))
                    self._notify_download_limits(db,check['reasons'] if not check['allowed'] else (error,))
                    continue
                db.execute("UPDATE library_tasks SET status='DOWNLOADING',error='',lease_until=?,lease_owner=?,updated_at=? WHERE id=?",(now+180,owner,now,row['id']))
            row['status']='DOWNLOADING';row['lease_owner']=owner;return row
        return None

    def _lease_owned(self, row, connection=None):
        """Fence a worker after a lease takeover or an expired restart.

        A stale worker may still be blocked in an upstream read after its
        lease expires.  Checking the owner before each item and while renewing
        prevents that worker from completing a task that a restarted worker
        has already claimed.
        """
        query='SELECT status,lease_owner,lease_until FROM library_tasks WHERE id=?'
        current=self.store.one(query,(row['id'],)) if connection is None else connection.execute(query,(row['id'],)).fetchone()
        return bool(
            current
            and current['status'] == 'DOWNLOADING'
            and str(current['lease_owner'] or '') == str(row.get('lease_owner') or '')
            and float(current['lease_until'] or 0) > time.time()
        )

    def _local_notice(self,task_id):
        """A COMPLETE label alone is not evidence of readable physical media."""
        row=self._task_row(task_id)
        if not row:return None
        metadata=json.loads(row['metadata'] or '{}')
        season=metadata.get('season')
        scope='mikan:'+str(metadata['mikan_id']) if str(metadata.get('mikan_id') or '').isdigit() else ''
        if not scope or type(season) is not int:return None
        episodes=set()
        for item in self.store.all('''SELECT i.*,v.identity FROM library_items i
                JOIN library_verified v ON v.item_id=i.id WHERE i.library_task_id=? AND i.status='COMPLETE' ''',(task_id,)):
            if not _is_video(item['name']) or int(item['size'])<=0:continue
            path=Path(item['target_path'])
            try:
                if path.resolve()!=path or not path.is_relative_to(self.root.resolve()):continue
                if not item['identity'] or self._file_identity(path)!=item['identity']:continue
                def nofollow(name,flags):return os.open(name,flags|getattr(os,'O_NOFOLLOW',0))
                with open(path,'rb',opener=nofollow) as source:
                    if os.fstat(source.fileno()).st_size!=int(item['size']) or not source.read(1):continue
                    source.seek(-1,os.SEEK_END)
                    if not source.read(1) or self._file_identity(path)!=item['identity']:continue
                episodes.update(number for item_season,number in self.episodes_for(item['file_id'],item['name'],season)
                                if item_season in (None,season))
            except OSError:continue
        title=metadata.get('title')
        naming=self.store.one('SELECT metadata FROM transfer_naming WHERE transfer_id=?',(row['transfer_id'],))
        if naming:
            identity=(json.loads(naming['metadata'] or '{}').get('naming_identity') or {})
            title=identity.get('name') or title
        return row['owner_user_id'],scope,season,episodes,title

    def _finish(self,task_id,status,error='',owner=None):
        notice=None
        if status=='COMPLETE':
            try:notice=self._local_notice(task_id)
            except (OSError,ValueError,TypeError,AppError):pass
        with self.store.transaction() as db:
            params=[status,error,time.time(),task_id]
            guard=''
            if owner is not None:
                guard=" AND status='DOWNLOADING' AND lease_owner=?"
                params.append(owner)
            updated=db.execute('UPDATE library_tasks SET status=?,error=?,lease_until=0,lease_owner=NULL,updated_at=? WHERE id=?'+guard,params)
            if updated.rowcount and status in {'COMPLETE','FAILED'}:
                enqueue(self.store,db,'vps_ready' if status=='COMPLETE' else 'vps_failed',task_id)
                if notice:observe_episodes(self.store,db,'local_ready',*notice)
                if status=='COMPLETE' and getattr(self,'media',None):
                    nfo=db.execute("SELECT 1 FROM settings WHERE key='nfo_enabled' AND value='1'").fetchone()
                    if nfo or db.execute('SELECT 1 FROM media_servers WHERE enabled=1 LIMIT 1').fetchone():
                        db.execute("""INSERT INTO library_postprocess(task_id,due_at) VALUES(?,?) ON CONFLICT(task_id) DO UPDATE SET
                            attempts=0,due_at=excluded.due_at,state='PENDING'""",(task_id,time.time()))
        if updated.rowcount:
            self.limits.release(task_id)

    def _download_item(self,row,item):
        if not re.fullmatch('[a-f0-9]{32}',item['id']):
            raise AppError('UNSAFE_LIBRARY_PATH','下载文件标识无效',409)
        lock_dir=self.store.data.resolve()/'download-locks'
        lock_dir.mkdir(mode=0o700,exist_ok=True)
        if lock_dir.resolve()!=lock_dir:
            raise AppError('UNSAFE_LIBRARY_PATH','下载锁目录无效',409)
        # Use a bounded set of locks and release them automatically if a process exits.
        with item_lock(lock_dir/item['id'][:3]):
            self._write_download(row,item)

    @staticmethod
    def _partial_path(item,basename,directory=None):
        if not re.fullmatch(r'\.anime115-part-[a-f0-9]{32}',basename or ''):
            raise AppError('UNSAFE_LIBRARY_PATH','下载临时文件标识无效',409)
        return (directory or Path(item['target_path']).parent)/basename

    def _pending_bytes(self,task_id):
        items=self.store.all("""SELECT i.*,p.identity,p.etag,p.committed,p.digest,p.basename,j.identity AS published
            FROM library_items i LEFT JOIN library_partial p ON p.item_id=i.id
            LEFT JOIN library_publish j ON j.item_id=i.id
            WHERE i.library_task_id=? AND i.status!='COMPLETE'""",(task_id,))
        expected=0
        for item in items:
            target=Path(item['target_path'])
            if item['published'] and target.resolve()==target and self._file_identity(target)==item['published']:
                continue
            expected+=item['size']
            if item['etag'] and item['digest'] and 0<item['committed']<item['size']:
                try:
                    path=self._partial_path(item,item['basename'])
                    info=path.lstat()
                    if path.resolve()==path and partial_identity(info)==item['identity'] and info.st_size>=item['committed']:
                        expected-=item['committed']
                except (AppError,OSError):pass
        return expected

    def _checkpoint(self,row,item,output,etag,written,digest):
        identity=partial_identity(os.fstat(output.fileno()))
        if not identity:return
        output.flush();os.fsync(output.fileno())
        with self.store.transaction() as db:
            if not self._lease_owned(row,db):raise ProviderError('LIBRARY_LEASE_LOST','下载任务已由其他进程接管')
            db.execute('INSERT OR REPLACE INTO library_partial VALUES(?,?,?,?,?,?)',
                       (item['id'],identity,etag,written,digest,Path(output.name).name))

    def _clear_partial(self,item,path):
        row=self.store.one('SELECT identity FROM library_partial WHERE item_id=?',(item['id'],))
        if row and path.exists():
            info=path.lstat()
            if not path.is_symlink() and f'{info.st_dev}:{info.st_ino}'==row['identity']:
                path.unlink()
        with self.store.transaction() as db:db.execute('DELETE FROM library_partial WHERE item_id=?',(item['id'],))

    def _reserve_restart(self,row):
        expected=self._pending_bytes(row['id'])
        check=self.limits.check(row['root_path'],expected,include_concurrency=False)
        if not check['allowed']:
            with self.store.transaction() as db:
                self._notify_download_limits(db,check['reasons'])
            raise ProviderError('LIBRARY_RESUME_LIMIT','上游拒绝续传，剩余配额不足以重新下载')
        with self.store.transaction() as db:
            if not self._lease_owned(row,db):raise ProviderError('LIBRARY_LEASE_LOST','下载任务已由其他进程接管')
            reserved,error=self.limits.reserve(row['id'],expected,connection=db,free_bytes=check['free_bytes'])
            if not reserved:self._notify_download_limits(db,(error,))
        if not reserved:raise ProviderError('LIBRARY_RESUME_LIMIT','上游拒绝续传，剩余配额不足以重新下载')

    def _write_download(self,row,item):
        if not self._lease_owned(row):
            raise ProviderError('LIBRARY_LEASE_LOST','入库任务已由其他工作进程接管，请稍后重试')
        target=Path(item['target_path'])
        if target.resolve()!=target or not target.is_relative_to(self.root):raise AppError('UNSAFE_LIBRARY_PATH','入库目录不安全',503)
        root_id=json.loads(row['metadata'] or '{}').get('vps_root_id')
        approved=resolve_root(self,root_id,with_identity=True) if root_id else None
        if approved and not target.is_relative_to(approved[0]):
            raise AppError('LIBRARY_ROOT_CHANGED','下载目标超出已登记目录',409)
        with hold_download_directory(self.root,target.parent,approved) as (directory,descriptor):
            self._write_download_to(row,item,target,directory,descriptor,approved)

    def _write_download_to(self,row,item,destination,directory,descriptor,approved):
        target=directory/destination.name
        partial=self.store.one('SELECT * FROM library_partial WHERE item_id=?',(item['id'],))
        temp=self._partial_path(item,partial['basename'] if partial else '.anime115-part-'+secrets.token_hex(16),directory)
        if target.exists():
            journal=self.store.one('SELECT identity FROM library_publish WHERE item_id=?',(item['id'],))
            if (journal and self._file_identity(target)==journal['identity']) or self._reuse_local_file(row,item,target):
                self._confirm_download_directory(destination,descriptor,approved)
                self._clear_partial(item,temp)
                return
            raise AppError('LIBRARY_FILE_CONFLICT','本地文件已存在，未覆盖',409)
        stream=None;written=0;last_renew=time.time();started=time.monotonic();retain=False
        size=int(item['size'])
        digest=hashlib.sha256()
        with contextlib.closing(self.store.connect()) as db:expected_digest=self._source_digest(item['file_id'],db)
        source_digest=hashlib.sha1() if expected_digest else None
        meter=self.limits.meter('vps_download',task_id=row['id'],lease_owner=row['lease_owner'])
        def private_file(path,flags):
            return os.open(path,flags|getattr(os,'O_NOFOLLOW',0),0o600)
        try:
            owner=json.loads(row['metadata'])
            identity={'id':row['owner_user_id'],'is_admin':bool(owner.get('owner_is_admin'))}
            download=(identity,row['transfer_id'],item['file_id'])
            if temp.exists() or temp.is_symlink():
                info=temp.lstat()
                if not partial or partial_identity(info)!=partial['identity']:
                    raise AppError('UNSAFE_LIBRARY_PATH','下载临时文件身份无法确认',409)
                if partial['etag'] and 0<partial['committed']<size and info.st_size>=partial['committed']:
                    with open(temp,'rb',opener=private_file) as prefix:
                        if partial_identity(os.fstat(prefix.fileno()))!=partial['identity']:
                            raise AppError('UNSAFE_LIBRARY_PATH','断点续传临时文件已变化',409)
                        left=partial['committed']
                        while left and (block:=prefix.read(min(left,1024*1024))):
                            digest.update(block);left-=len(block)
                            if source_digest is not None:source_digest.update(block)
                    if not left and digest.hexdigest()==partial['digest']:
                        written=partial['committed']
            offset=written
            if offset:
                try:file_info,stream=self.workflow.download(*download,f'bytes={offset}-')
                except AppError as error:
                    if error.code!='UPSTREAM_HTTP_ERROR':raise
                if stream is None or not response_matches(stream,size,offset=offset,etag=partial['etag']):
                    if stream is not None:stream.close();stream=None
                    offset=written=0
            if not offset:
                self._clear_partial(item,temp)
                if partial and partial['committed']:self._reserve_restart(row)
                temp=self._partial_path(item,'.anime115-part-'+secrets.token_hex(16),directory)
                digest=hashlib.sha256()
                if source_digest is not None:source_digest=hashlib.sha1()
                file_info,stream=self.workflow.download(*download)
            if str(file_info.get('id'))!=str(item['file_id']) or int(file_info.get('size'))!=size:
                raise AppError('LIBRARY_FILE_CHANGED','任务文件已改变，未写入本地目录',409)
            if not response_matches(stream,size,offset=offset,etag=partial['etag'] if offset else ''):
                raise AppError('LIBRARY_SIZE_MISMATCH','上游文件范围或长度校验失败',409)
            etag=validator(stream)
            rate=self.limits.config()['bandwidth_limit_bps']
            chunk_size=min(1024*1024,max(1,rate//2)) if rate else 1024*1024
            with open(temp,'r+b' if offset else 'xb',opener=private_file) as output:
                if offset:
                    if partial_identity(os.fstat(output.fileno()))!=partial['identity']:
                        raise AppError('UNSAFE_LIBRARY_PATH','断点续传临时文件已变化',409)
                    output.seek(offset);output.truncate()
                else:self._checkpoint(row,item,output,etag,0,digest.hexdigest())
                last_checkpoint=offset
                while True:
                    try:chunk=stream.read(chunk_size)
                    except (OSError,http.client.HTTPException):
                        if etag and 0<written<size:self._checkpoint(row,item,output,etag,written,digest.hexdigest())
                        raise ProviderError('LIBRARY_STREAM_INTERRUPTED','下载连接中断，稍后重试') from None
                    if not chunk:break
                    written+=len(chunk);meter.add(len(chunk))
                    if written>size:raise AppError('LIBRARY_SIZE_MISMATCH','文件大小校验失败，未提交入库文件',409)
                    output.write(chunk);digest.update(chunk)
                    if source_digest is not None:source_digest.update(chunk)
                    if etag and written<size and written-last_checkpoint>=_CHECKPOINT_BYTES:
                        self._checkpoint(row,item,output,etag,written,digest.hexdigest());last_checkpoint=written
                    if rate:
                        expected_elapsed=(written-offset)/float(rate)
                        delay=expected_elapsed-(time.monotonic()-started)
                        if delay>0:time.sleep(min(delay,5))
                    if time.time()-last_renew>=30:
                        with self.store.transaction() as db:
                            updated = db.execute('UPDATE library_tasks SET lease_until=?,updated_at=? WHERE id=? AND status=\'DOWNLOADING\' AND lease_owner=?',(time.time()+180,time.time(),row['id'],row['lease_owner']))
                        if updated.rowcount != 1:
                            raise ProviderError('LIBRARY_LEASE_LOST','入库任务已由其他工作进程接管，请稍后重试')
                        last_renew=time.time()
                output.flush();os.fsync(output.fileno())
                if 0<written<size and etag:
                    self._checkpoint(row,item,output,etag,written,digest.hexdigest())
                    raise ProviderError('LIBRARY_STREAM_INTERRUPTED','下载未接收完整，稍后继续')
            if written!=size:raise AppError('LIBRARY_SIZE_MISMATCH','文件大小校验失败，未提交入库文件',409)
            if source_digest is not None and source_digest.hexdigest()!=expected_digest:
                raise AppError('LIBRARY_INTEGRITY_MISMATCH','文件内容校验失败，未提交入库文件',409)
            with open(temp,'rb',opener=private_file) as confirmed:
                state=os.fstat(confirmed.fileno())
                marker=self.store.one('SELECT identity FROM library_partial WHERE item_id=?',(item['id'],))
                if not marker or partial_identity(state)!=marker['identity'] or state.st_size!=size:
                    raise AppError('UNSAFE_LIBRARY_PATH','下载临时文件已变化，未提交入库文件',409)
                self._confirm_download_directory(destination,descriptor,approved)
                identity=f'{state.st_dev}:{state.st_ino}:{state.st_size}:{state.st_mtime_ns}'
                with self.store.transaction() as db:
                    if not self._lease_owned(row,db):raise ProviderError('LIBRARY_LEASE_LOST','入库任务已由其他工作进程接管，请稍后重试')
                    db.execute('INSERT OR REPLACE INTO library_publish VALUES(?,?)',(item['id'],identity))
                with self.store.transaction() as db:
                    if not self._lease_owned(row,db):raise ProviderError('LIBRARY_LEASE_LOST','入库任务已由其他工作进程接管，请稍后重试')
                    # Windows needs the source file closed for a native rename.
                    # The parent is pinned for the entire download on both platforms.
                    if os.name=='nt':confirmed.close()
                    if self._file_identity(temp)!=identity:
                        raise AppError('UNSAFE_LIBRARY_PATH','下载临时文件已变化，未提交入库文件',409)
                    try:
                        if descriptor is not None:
                            rename_noreplace(temp.name,destination.name,directory_fd=descriptor)
                        else:rename_noreplace(temp,target)
                    except FileExistsError:raise AppError('LIBRARY_FILE_CONFLICT','本地文件已存在且未覆盖',409) from None
                    except OSError as error:
                        check_cross_device(error)
                        raise
                    if self._file_identity(target)!=identity:
                        raise AppError('UNSAFE_LIBRARY_PATH','入库文件身份变化，请核对',409)
        except AppError as error:
            retain=error.code in _TRANSIENT or error.code=='LIBRARY_CROSS_DEVICE'
            raise
        except OSError as error:
            if error.errno==errno.ENOSPC:
                emit(self.store,'disk_low',int(time.time())//86400)
            raise AppError('LIBRARY_WRITE_FAILED','本地文件写入失败，未提交入库文件',507)
        finally:
            meter.flush()
            if stream is not None:stream.close()
            if not retain:self._clear_partial(item,temp)

    def _confirm_download_directory(self,destination,descriptor,approved):
        parent=contained_directory(self.root,destination.parent)
        if approved:assert_directory_identity(approved,approved[0].stat())
        if descriptor is not None and not os.path.samestat(parent.stat(),os.fstat(descriptor)):
            raise AppError('UNSAFE_LIBRARY_PATH','入库目录发生变化，未提交入库文件',409)

    @staticmethod
    def _file_identity(path):
        if path.is_symlink() or not path.is_file():return None
        stat=path.stat()
        if stat.st_ino:return f'{stat.st_dev}:{stat.st_ino}:{stat.st_size}:{stat.st_mtime_ns}'

    def _process(self,row):
        library_id=row['id']
        try:
            items=self.store.all('SELECT * FROM library_items WHERE library_task_id=? ORDER BY id',(library_id,))
            for item in items:
                if item['status']=='COMPLETE':continue
                if not self._lease_owned(row):
                    raise ProviderError('LIBRARY_LEASE_LOST','入库任务已由其他工作进程接管，请稍后重试')
                try:
                    self._download_item(row,item)
                    with self.store.transaction() as db:
                        if not self._lease_owned(row,db):raise ProviderError('LIBRARY_LEASE_LOST','入库任务已由其他工作进程接管，请稍后重试')
                        db.execute("UPDATE library_items SET status='COMPLETE',error='' WHERE id=?",(item['id'],))
                        db.execute('INSERT OR REPLACE INTO library_verified SELECT item_id,identity FROM library_publish WHERE item_id=? AND identity<>\'\'',(item['id'],))
                        db.execute('DELETE FROM library_publish WHERE item_id=?',(item['id'],))
                except AppError as error:
                    status = 'QUEUED' if error.code == 'PAN115_RATE_LIMITED' else 'FAILED'
                    with self.store.transaction() as db:
                        if self._lease_owned(row,db):db.execute('UPDATE library_items SET status=?,error=? WHERE id=?',(status,error.message,item['id']))
                    raise
            self._finish(library_id,'COMPLETE',owner=row.get('lease_owner'))
        except AppError as error:
            self.store.log('error','library','TASK_ERROR',row['transfer_id'],code=error.code)
            rate_limited = error.code == 'PAN115_RATE_LIMITED'
            if rate_limited or (error.code in _TRANSIENT and row['retry_count']<6):
                now=time.time()
                delay=getattr(error,'retry_after',120) if rate_limited else min(1800,30*2**row['retry_count'])
                with self.store.transaction() as db:
                    updated=db.execute("""UPDATE library_tasks SET status='QUEUED',retry_count=retry_count+?,
                        lease_until=?,lease_owner=NULL,error=?,updated_at=? WHERE id=? AND lease_owner=?""",
                                (int(not rate_limited),now+delay,error.message,now,library_id,row['lease_owner']))
                if updated.rowcount:
                    self.limits.release(library_id)
            else:self._finish(library_id,'FAILED',error.message,row.get('lease_owner'))
        except Exception:
            self.store.log('error','library','TASK_ERROR',row['transfer_id'],code='UNEXPECTED_ERROR')
            self._finish(library_id,'FAILED','入库任务处理失败，请重试',row.get('lease_owner'))
        return self.task(None,library_id)

    def tick_media(self):
        if not getattr(self,'media',None) or self.store.setting('update_maintenance')=='1':return
        rows=self.store.all("""SELECT q.*,t.transfer_id,t.root_path,x.work_id FROM library_postprocess q
            JOIN library_tasks t ON t.id=q.task_id JOIN transfers x ON x.id=t.transfer_id
            WHERE q.state='PENDING' AND q.due_at<=? AND t.status='COMPLETE' ORDER BY q.due_at LIMIT 2""",(time.time(),))
        for row in rows:
            try:
                lock=getattr(self.workflow,'connection_lock',None)
                with lock if lock is not None else contextlib.nullcontext():
                    items=[item for item in self.store.all("SELECT * FROM library_items WHERE library_task_id=? AND status='COMPLETE'",(row['task_id'],))
                           if _is_video(item['name'])]
                    if any(not (path:=Path(item['target_path'])).is_file() or not path.resolve().is_relative_to(self.root)
                           or path.stat().st_size!=int(item['size']) for item in items):
                        raise AppError('MEDIA_FILE_CHANGED','媒体文件已变化',409)
                    if self.store.setting('nfo_enabled')=='1' and row['work_id']:
                        self.write_nfo(row,items)
                    fingerprint=hashlib.sha256('|'.join(sorted(item['file_id'] for item in items)).encode()).hexdigest()
                    self.media.enqueue_paths(row['task_id']+':'+fingerprint,[item['target_path'] for item in items])
                with self.store.transaction() as db:
                    db.execute("UPDATE library_postprocess SET state='DONE' WHERE task_id=?",(row['task_id'],))
            except (AppError,OSError):
                self.store.log('warning','library','TASK_ERROR',row['transfer_id'],code='MEDIA_POSTPROCESS_FAILED')
                with self.store.transaction() as db:
                    db.execute("UPDATE library_postprocess SET attempts=attempts+1,due_at=? WHERE task_id=?",
                               (time.time()+min(3600,60*2**min(row['attempts'],6)),row['task_id']))

    def write_nfo(self,row,items,*,series_path=None,strm=False):
        from .organizer import series_title
        work=self.catalog.work(row['work_id'])
        scope=self.catalog.tmdb_scope(work)
        if not scope:return
        try:title=series_title(self.catalog,work)
        except AppError:return
        metadata={'title_zh':title,'original_title':work.get('title_original'),'tmdb_id':scope[1],
                  'year':work.get('year'),'media_type':scope[0]}
        layout=self.workflow.layout.row(row['transfer_id']) if self.workflow.layout else None
        if series_path is None:
            series_path=Path(row['root_path'])
            if layout:
                subdirectory=json.loads(row['metadata'] or '{}').get('vps_subdirectory')
                if subdirectory:series_path=series_path.parent
                if layout['directory_mode'] in {'season','custom'}:series_path=series_path.parent
            contained_directory(self.root,series_path)
        for item in items:
            numbers=self.episodes_for(item['file_id'],item['name'],scope[2])
            episode=None
            if len(numbers)==1:
                season,number=next(iter(numbers))
                known=next((episode for episode in work.get('episodes',[]) if episode.get('season_number')==season
                            and episode.get('episode_number')==number),{})
                episode={'season':season,'episode':number,'title':known.get('title'),'air_date':known.get('air_date')}
            if scope[0]=='movie' or episode:
                self.nfo.write(item['target_path'],metadata,episode,series_path=series_path,strm=strm)

    def run(self,library_id):
        self.migrate_root()
        row=self._claim(library_id)
        if not row:return self.task(None,library_id)
        return self._process(row)

    def tick(self,limit=1):
        if self.store.setting('update_maintenance')=='1':return []
        self.migrate_root()
        self.enqueue_requests()
        results=[]
        for _ in range(max(0,int(limit))):
            if self.store.setting('update_maintenance')=='1':break
            row=self._claim()
            if not row:break
            results.append(self._process(row))
        return results

    def task(self,user,tid):
        row=self._task_row(tid)
        if not row:
            row=self.store.one('SELECT * FROM library_tasks WHERE transfer_id=? ORDER BY created_at DESC LIMIT 1',(tid,))
        if not row:
            source=self.workflow.get(user,tid)
            request=self.store.one("SELECT * FROM library_requests WHERE transfer_id=? AND user_id=? AND status='WAITING'",(tid,self._user_id(user)))
            if request:
                if source['state'] in {'FAILED','AUTH_REQUIRED','CANCELED'}:status='waiting_cloud'
                elif source['state']=='FILES_READY':status='waiting_organize'
                else:status='waiting_cloud'
                return {'available':False,'state':status,'status':status,'transfer_id':tid,'task_id':None,
                        'error':request['error'] or source.get('error_message') or (source.get('naming') or {}).get('error'),'files':[]}
            layout=getattr(self.workflow,'layout',None)
            ready=source.get('state')=='FILES_READY' and bool(source.get('files')) and (not layout or layout.ready(tid))
            return {'available':ready,'state':'IDLE','status':'idle','transfer_id':str(tid),'task_id':None,
                    'episodes':[],'missing_episodes':[],'expected_episodes':[],'episode_count':0,'task_ids':[],'release_hashes':[]}
        if user is not None:self._authorize(user,row)
        items=self.store.all('SELECT file_id,name,size,status,error FROM library_items WHERE library_task_id=? ORDER BY name',(row['id'],))
        metadata=json.loads(row['metadata']);expected=json.loads(row['expected_episodes']);episodes=json.loads(row['episodes'])
        registration=self.store.one('SELECT state,updated_at FROM sonarr_library_jobs WHERE task_id=?',(row['id'],)) if self.store.one("SELECT 1 FROM sqlite_master WHERE name='sonarr_library_jobs'") else None
        registered=bool(registration and registration['state']=='DONE' and registration['updated_at']>=row['updated_at'] and row['status']=='COMPLETE')
        return {'sonarr_registered':registered,'available':True,'task_id':row['id'],'transfer_id':row['transfer_id'],'status':row['status'].lower(),'state':row['status'].lower(),'error':row['error'],
                'metadata':metadata,'episodes':episodes,'missing_episodes':json.loads(row['missing_episodes']),
                'expected_episodes':expected,'episode_count':len(expected),'aired_episodes':json.loads(row['aired_episodes'] or '[]'),'files':items}

    def retry(self,user,library_id):
        row=self._authorize(user,self._task_row(library_id))
        if row['status']!='FAILED':raise AppError('LIBRARY_NOT_RETRYABLE','入库任务当前不需要重试',409)
        with self.store.transaction() as db:
            db.execute("UPDATE library_items SET status='QUEUED',error='' WHERE library_task_id=? AND status='FAILED'",(library_id,))
            db.execute("UPDATE library_tasks SET status='QUEUED',error='',retry_count=0,lease_until=0,lease_owner=NULL,updated_at=? WHERE id=?",(time.time(),library_id))
        return self.task(user,library_id)

    def summary(self,user,ids):
        self.migrate_root()
        if not isinstance(ids,list):raise AppError('LIBRARY_IDS_INVALID','入库任务标识不正确',400)
        owner=self._user_id(user);requested=[str(value) for value in ids]
        rows=self.store.all('SELECT * FROM library_tasks ORDER BY created_at') if user.get('is_admin') else self.store.all('SELECT * FROM library_tasks WHERE owner_user_id=? ORDER BY created_at',(owner,))
        grouped={key:[] for key in requested}
        for row in rows:
            metadata=json.loads(row['metadata']);key=str(metadata.get('mikan_id') or '')
            if key in grouped:grouped[key].append(row)
        items={}
        for key in requested:
            matches=grouped[key];expected=sorted({e for row in matches for e in json.loads(row['expected_episodes'])})
            aired=sorted({e for row in matches for e in json.loads(row['aired_episodes'] or '[]')})
            episodes=set();hashes=set();movie_files=False
            for row in matches:
                metadata=json.loads(row['metadata']);hashes.update(x for x in [metadata.get('release_hash')] if x)
                for file in self.store.all('SELECT file_id,name,size,target_path,status FROM library_items WHERE library_task_id=?',(row['id'],)):
                    if file['status']!='COMPLETE' or not _is_video(file['name']):continue
                    path=Path(file['target_path'])
                    try:valid=path.is_file() and path.stat().st_size==int(file['size'])
                    except (OSError,TypeError,ValueError):valid=False
                    if valid:
                        if metadata.get('media_type')=='movie':movie_files=True
                        episodes.update(ep for _,ep in self.episodes_for(file['file_id'],file['name'],metadata.get('season')))
            episodes=sorted(episodes)
            statuses={row['status'] for row in matches}
            missing=sorted(set(aired)-set(episodes))
            if not matches:status='not_in_library'
            elif movie_files and not expected and not aired:status='complete'
            elif not episodes:status='not_in_library'
            elif expected and set(expected)<=set(episodes):status='complete'
            elif aired and set(aired)<=set(episodes):status='caught_up'
            else:status='partial'
            items[key]={'mikan_id':key,'status':status,'episodes':episodes,'missing_episodes':missing,
                        'expected_episodes':expected,'episode_count':len(expected),'aired_episodes':aired,'task_ids':[row['id'] for row in matches],
                        'release_hashes':sorted(hashes)}
        return {'items':items}

    def migrate_root(self):return migrate_library(self)

    def validate_root(self,name):
        if not self.store.setting('library_selected_root'):return plan_root(self,name)
