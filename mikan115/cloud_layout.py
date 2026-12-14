"""Publish verified task files into owned series folders without overwriting.

Cloud jobs keep their exclusive staging folder until naming has completed.
Every move is journaled by 115 file ID so a timed-out response can be reconciled.
"""
import json
import posixpath
import re
import secrets
import time
import unicodedata

from .errors import AppError
from .organizer import clean,series_name_details
from . import naming_templates
from .notifications import enqueue
from . import releases


SCHEMA='''
CREATE TABLE IF NOT EXISTS cloud_series (
 series_key TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, cid TEXT, pending_name TEXT, create_started INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS cloud_media_roots (
 id TEXT PRIMARY KEY, root_cid TEXT NOT NULL, name TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS cloud_layouts (
 transfer_id TEXT PRIMARY KEY REFERENCES transfers(id), series_key TEXT NOT NULL REFERENCES cloud_series(series_key),
 stage_cid TEXT NOT NULL, stage_path TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'WAITING',
 error TEXT, cleaned INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL,
 directory_mode TEXT NOT NULL DEFAULT 'series', target_name TEXT NOT NULL DEFAULT '',
 target_cid TEXT, target_path TEXT, target_pending_name TEXT, target_create_started INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS cloud_outputs (
 transfer_id TEXT NOT NULL REFERENCES transfers(id), file_id TEXT NOT NULL REFERENCES transfer_files(id),
 remote_id TEXT NOT NULL, source_cid TEXT NOT NULL, old_path TEXT NOT NULL, new_path TEXT NOT NULL,
 name TEXT NOT NULL, size INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'PREPARED',
 PRIMARY KEY(transfer_id,file_id));
'''


def normalized(name):return unicodedata.normalize('NFKC',name).casefold()


def content_digest(remote):
    digest=str(remote.get('sha') or remote.get('sha1') or '').lower()
    return digest if re.fullmatch(r'[a-f0-9]{40}',digest) and digest!='0'*40 else ''


def root_name(value):
    if not isinstance(value,str):raise AppError('INVALID_FOLDER_NAME','请输入目录名称')
    value=unicodedata.normalize('NFKC',value.strip()) or 'anime'
    if len(value)>100 or value in {'.','..'} or value.endswith('.') or any(ord(c)<32 or ord(c)==127 or c in '/\\<>:"|?*' for c in value):
        raise AppError('INVALID_FOLDER_NAME','目录名称不能包含路径或特殊字符')
    return value


class CloudLayout:
    def __init__(self,store,workflow,catalog):
        self.store,self.workflow,self.catalog=store,workflow,catalog
        with store.transaction() as db:
            db.executescript(SCHEMA)
            columns={r['name'] for r in db.execute('PRAGMA table_info(cloud_series)')}
            if 'pending_name' not in columns:db.execute('ALTER TABLE cloud_series ADD COLUMN pending_name TEXT')
            if 'create_started' not in columns:db.execute('ALTER TABLE cloud_series ADD COLUMN create_started INTEGER NOT NULL DEFAULT 0')
            if 'parent_cid' not in columns:db.execute('ALTER TABLE cloud_series ADD COLUMN parent_cid TEXT')
            if 'parent_path' not in columns:db.execute('ALTER TABLE cloud_series ADD COLUMN parent_path TEXT')
            if 'canonical_name' not in columns:db.execute('ALTER TABLE cloud_series ADD COLUMN canonical_name TEXT')
            if 'name_source' not in columns:db.execute('ALTER TABLE cloud_series ADD COLUMN name_source TEXT')
            columns={r['name'] for r in db.execute('PRAGMA table_info(cloud_layouts)')}
            for name,definition in [('directory_mode',"TEXT NOT NULL DEFAULT 'series'"),('target_name',"TEXT NOT NULL DEFAULT ''"),('target_cid','TEXT'),('target_path','TEXT'),('target_pending_name','TEXT'),('target_create_started','INTEGER NOT NULL DEFAULT 0')]:
                if name not in columns:db.execute('ALTER TABLE cloud_layouts ADD COLUMN '+name+' '+definition)
            columns={r['name'] for r in db.execute('PRAGMA table_info(cloud_outputs)')}
            if 'digest' not in columns:db.execute("ALTER TABLE cloud_outputs ADD COLUMN digest TEXT NOT NULL DEFAULT ''")
            if 'reused' not in columns:db.execute('ALTER TABLE cloud_outputs ADD COLUMN reused INTEGER NOT NULL DEFAULT 0')

    def root(self,pan,binding,*,target=None,allow_current=False):
        """Rename only the bound directory ID; explicit edits may confirm its current name."""
        target=root_name(target if target is not None else self.store.setting('cloud_root_name','anime'))
        if binding['root_name']==target and not allow_current:
            pan.verify_child('0',binding['root_cid'],target);return binding
        old='Mikan115-Transfers-'+self.store.instance_id[:8]
        if not allow_current and binding['root_name'] not in {old,'mikan',target} and not self.store.setting('cloud_root_name'):
            raise AppError('FOLDER_SCOPE_MISMATCH','转存目录未确认，请保存目录设置',409)
        rows=pan.list_files('0')
        same=[r for r in rows if not r.get('fid') and str(r.get('cid'))==binding['root_cid']]
        if len(same)!=1:raise AppError('FOLDER_SCOPE_MISMATCH','转存目录已变化',409)
        name=str(same[0].get('n') or same[0].get('name'))
        if any(normalized(str(r.get('n') or r.get('name') or ''))==normalized(target) and str(r.get('cid'))!=binding['root_cid'] for r in rows):
            raise AppError('CLOUD_ROOT_CONFLICT','目录名称已被使用，请换一个名称',409)
        # The persisted intent distinguishes a completed rename from external changes.
        intent=self.store.setting('cloud_root_rename')
        if not allow_current and name!=binding['root_name'] and not (intent==binding['root_cid'] and name==target):
            raise AppError('FOLDER_SCOPE_MISMATCH','转存目录已变化，请保存目录设置',409)
        with self.store.transaction() as db:
            for key,value in [('cloud_root_rename',binding['root_cid']),('cloud_root_name',target)]:
                db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',(key,value))
        if name!=target:pan.rename_file(binding['root_cid'],target)
        pan.verify_child('0',binding['root_cid'],target)
        with self.store.transaction() as db:
            db.execute('UPDATE binding SET root_name=?,updated_at=? WHERE id=1 AND root_cid=?',(target,time.time(),binding['root_cid']))
            db.execute("DELETE FROM settings WHERE key='cloud_root_rename'")
            db.execute("INSERT INTO settings VALUES('cloud_directory_version','2') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        return self.store.binding(False)

    def identity(self,task):
        row=self.store.one('SELECT metadata FROM transfer_naming WHERE transfer_id=?',(task['id'],))
        meta=json.loads(row['metadata']) if row else {}
        ident=meta.get('work_id') or task['work_id']
        if not ident:return None
        work=self.catalog.work(ident)
        scope=self.catalog.tmdb_scope(work)
        if not scope:
            raise AppError('TMDB_CHINESE_TITLE_REQUIRED','请确认作品的 TMDB 系列身份后再整理',409)
        details=series_name_details(self.catalog,work)
        return 'tmdb:'+scope[0]+':'+str(scope[1]),details

    def row(self,tid):
        return self.store.one('''SELECT l.*,s.name AS series_name,s.cid AS series_cid,s.parent_cid,s.parent_path FROM cloud_layouts l
            JOIN cloud_series s ON s.series_key=l.series_key WHERE l.transfer_id=?''',(tid,))

    def approve_directory(self,directory_id):
        with self.workflow.connection_lock:
            initial=self.store.binding(False)
            if not initial or not initial['ready']:
                raise AppError('CONNECTION_REQUIRED','请先配置 115 根目录',409)
            binding,pan=self.workflow.scope({'account_uid':initial['account_uid']})
            directory=self.workflow.target_directory(pan,binding,directory_id)
            path=directory['path']
            if not path or any(part.startswith('.') or re.fullmatch(r'[a-fA-F0-9]{40}|[a-fA-F0-9]{64}',part) for part in path.split('/')):
                raise AppError('UNSAFE_PATH','请选择媒体库子目录',409)
            with self.store.transaction() as db:
                db.execute('INSERT OR REPLACE INTO cloud_media_roots VALUES(?,?,?)',(directory['id'],binding['root_cid'],path))
            return {'id':directory['id'],'name':path}

    def _media_root(self,pan,binding,series):
        cid=series.get('parent_cid')
        if not cid:return binding
        directory=self.workflow.target_directory(pan,binding,cid)
        if directory['path']!=series['parent_path']:
            raise AppError('DIRECTORY_SCOPE_CHANGED','115 媒体库目录已移动，请核对目录设置',409)
        return {**binding,'root_cid':cid,'mount_path':self.workflow.alist.safe_path(binding['mount_path'],directory['path'])}

    def _directory_config(self,task):
        row=self.store.one('SELECT metadata FROM transfer_naming WHERE transfer_id=?',(task['id'],))
        try:meta=json.loads(row['metadata'] or '{}') if row else {}
        except (TypeError,ValueError):meta={}
        try:global_config=json.loads(self.store.setting('naming_template','{}') or '{}')
        except (TypeError,ValueError):global_config={}
        config=naming_templates.validate({**global_config,**(meta.get('naming_template') or {})})
        release=meta.get('release') or releases.parse(task.get('title',''))
        rules=meta.get('rules') or {}
        numbers=self.store.all('''SELECT DISTINCT e.season FROM transfer_episode_numbers e
            JOIN transfer_files f ON f.id=e.file_id WHERE f.transfer_id=?''',(task['id'],))
        if len(numbers)>1:raise AppError('DIRECTORY_SEASON_REQUIRED','任务包含多个季度，需要分别整理',409)
        confirmed=numbers[0]['season'] if numbers else None
        season=confirmed if confirmed is not None else rules.get('season')
        if season is None:season=release.get('season')
        if season is None and task.get('work_id'):
            try:
                work=self.catalog.work(task['work_id']) or {}
                if config['directory_mode']=='season' and (self.catalog.tmdb_scope(work) or (None,))[0]=='movie':
                    return {**config,'directory_mode':'series'},None
                season=work.get('tmdb_season')
            except Exception:season=None
        if season is not None:
            try:season=int(season)
            except (TypeError,ValueError):season=None
        if season==0 and confirmed!=0:season=None
        if config['directory_mode']=='season' and season is None:
            raise AppError('DIRECTORY_SEASON_REQUIRED','季目录需要已确认的季号',409)
        if config['directory_mode']=='custom' and season is None and any(token in config['directory_template'] for token in ('{season}','{season_number}')):
            raise AppError('DIRECTORY_SEASON_REQUIRED','目录模板需要已确认的季号',409)
        return config,season

    def ready(self,tid):
        row=self.row(tid)
        if row:return row['status']=='PUBLISHED'
        task=self.store.one('''SELECT t.work_id,n.status,n.auto_rename FROM transfers t
            LEFT JOIN transfer_naming n ON n.transfer_id=t.id WHERE t.id=?''',(tid,))
        # Unassociated, manually entered magnets retain the legacy isolated layout.
        return not task or not task['work_id'] or (task['auto_rename']==0 and task['status']=='SKIPPED_UNLINKED')

    def prepare(self,task,pan,binding):
        row=self.row(task['id'])
        if row:
            if not row['target_path']:self.ensure_target(pan,self._media_root(pan,binding,row),row)
            return self.row(task['id'])
        try:identity=self.identity(task)
        except AppError as error:
            naming=self.store.one('SELECT auto_rename FROM transfer_naming WHERE transfer_id=?',(task['id'],))
            if error.code!='TMDB_CHINESE_TITLE_REQUIRED' or not naming or naming['auto_rename']!=0:raise
            with self.store.transaction() as db:
                db.execute("UPDATE transfer_naming SET status='SKIPPED_UNLINKED',error=NULL,updated_at=? WHERE transfer_id=?",(time.time(),task['id']))
            return None
        if not identity:return None
        key,details=identity
        title=clean(details['name'],100)
        config,season=self._directory_config(task)
        directory_mode=config['directory_mode']
        target_name=''
        meta_row=self.store.one('SELECT metadata FROM transfer_naming WHERE transfer_id=?',(task['id'],))
        try:meta=json.loads(meta_row['metadata'] or '{}') if meta_row else {}
        except (TypeError,ValueError):meta={}
        selected=meta.get('cloud_directory_id')
        destination_defaults=self.store.one('SELECT cloud_directory_id FROM transfer_destination_defaults WHERE transfer_id=?',(task['id'],))
        if not selected and destination_defaults:selected=destination_defaults['cloud_directory_id']
        legacy_root=self.store.setting('original_cloud_root')
        scoped_key=key+('@cloud:'+str(selected) if selected else
                        '@root:'+str(binding['root_cid']) if legacy_root and legacy_root!=str(binding['root_cid']) else '')
        target_binding=binding
        parent_path=None
        if selected:
            approved=self.store.one('SELECT * FROM cloud_media_roots WHERE id=? AND root_cid=?',(selected,binding['root_cid']))
            if not approved:raise AppError('CLOUD_ROOT_NOT_REGISTERED','115 目录未获管理员批准',409)
            parent_path=approved['name']
            target_binding=self._media_root(pan,binding,{'parent_cid':selected,'parent_path':parent_path})
        if directory_mode!='series':
            work=self.catalog.work(task.get('work_id') or '') if task.get('work_id') else {}
            release=meta.get('release') or releases.parse(task.get('title',''))
            values=naming_templates.values(series_zh=title,work=work,season=season,episodes=release.get('episodes') or [],parsed=release,release=release,source='Mikan')
            target_name=naming_templates.render_directory(config,values_map=values)
        pending_name='' if directory_mode=='series' else '.season-'+secrets.token_hex(16)
        # Serialize folder reservations across worker processes, not only threads.
        with self.store.transaction() as db:
            series=db.execute('SELECT * FROM cloud_series WHERE series_key=?',(scoped_key,)).fetchone()
            if series and not selected and series['parent_cid']:
                # A legacy per-rule destination may occupy the bare series key.
                # Keep that binding intact and reserve a distinct key for the mount root.
                scoped_key=key+'@root:'+str(binding['root_cid'])
                series=db.execute('SELECT * FROM cloud_series WHERE series_key=?',(scoped_key,)).fetchone()
            if not series and selected:
                legacy=db.execute('SELECT * FROM cloud_series WHERE series_key=?',(key,)).fetchone()
                if legacy and legacy['parent_cid']==selected:
                    series=legacy;scoped_key=key
            if not series:
                rows=pan.list_files(target_binding['root_cid'])
                occupied={normalized(str(r.get('n') or r.get('name') or '')) for r in rows}
                occupied.update(normalized(r['name']) for r in db.execute('SELECT name FROM cloud_series'))
                name=title
                if normalized(name) in occupied:
                    suffix=clean(key,24)+(('-'+str(selected)[-8:]) if selected else '')
                    name=clean(title,70)+' ['+suffix+']'
                if normalized(name) in occupied:raise AppError('SERIES_FOLDER_CONFLICT','系列目录重名，请核对后重试',409)
                pending='.anime-'+secrets.token_hex(16)
                db.execute('INSERT INTO cloud_series(series_key,name,pending_name,parent_cid,parent_path,canonical_name,name_source) VALUES(?,?,?,?,?,?,?)',
                           (scoped_key,name,pending,selected,parent_path,details['name'],details['source']))
            elif selected and selected!=series['parent_cid']:
                raise AppError('SERIES_ROOT_CONFLICT','该系列已关联另一 115 媒体库根目录，请核对规则',409)
        if series:target_binding=self._media_root(pan,binding,dict(series))
        self.ensure_series(pan,target_binding,scoped_key)
        # AList resolves a new path through its cached parent listing. Refresh
        # that listing first after direct 115 directory creation/rename.
        self.workflow.alist.list_files(target_binding['mount_path'])
        with self.store.transaction() as db:
            db.execute('INSERT OR IGNORE INTO cloud_layouts(transfer_id,series_key,stage_cid,stage_path,updated_at,directory_mode,target_name,target_pending_name) VALUES(?,?,?,?,?,?,?,?)',
                       (task['id'],scoped_key,task['task_cid'],task['task_path'],time.time(),directory_mode,target_name,pending_name))
        row=self.row(task['id'])
        self.ensure_target(pan,target_binding,row)
        return self.row(task['id'])

    def ensure_target(self,pan,binding,row):
        """Create and verify the optional season folder under its owned series CID."""
        if row['directory_mode']=='series':
            target_cid=row['series_cid'];target_path=row['series_name']
            with self.store.transaction() as db:
                db.execute('UPDATE cloud_layouts SET target_cid=?,target_path=?,target_name=? WHERE transfer_id=?',
                           (target_cid,target_path,'',row['transfer_id']))
            return
        pan.verify_child(binding['root_cid'],row['series_cid'],row['series_name'])
        rows=pan.list_files(row['series_cid']);target=None
        if row['target_cid']:
            target=next((item for item in rows if not item.get('fid') and str(item.get('cid'))==str(row['target_cid'])),None)
            if not target or str(target.get('n') or target.get('name')) not in {row['target_name'],row['target_pending_name']}:
                raise AppError('DIRECTORY_SCOPE_CHANGED','季目录已变化，请重新核对',409)
        else:
            recorded=self.store.one("""SELECT target_cid FROM cloud_layouts WHERE series_key=? AND target_name=?
                AND target_cid IS NOT NULL AND target_pending_name IS NULL AND transfer_id!=? LIMIT 1""",
                (row['series_key'],row['target_name'],row['transfer_id']))
            if recorded:
                pan.verify_child(row['series_cid'],recorded['target_cid'],row['target_name'])
                with self.store.transaction() as db:
                    db.execute('UPDATE cloud_layouts SET target_cid=?,target_path=?,target_pending_name=NULL,target_create_started=0 WHERE transfer_id=?',
                               (recorded['target_cid'],row['series_name']+'/'+row['target_name'],row['transfer_id']))
                return
            target=next((item for item in rows if not item.get('fid') and str(item.get('n') or item.get('name'))==str(row['target_pending_name'])),None)
            if target:
                with self.store.transaction() as db:db.execute('UPDATE cloud_layouts SET target_cid=? WHERE transfer_id=?',(str(target['cid']),row['transfer_id']))
            elif row['target_create_started']:
                raise AppError('DIRECTORY_PENDING','季目录创建结果待确认，请稍后重试',409)
            else:
                with self.store.transaction() as db:db.execute('UPDATE cloud_layouts SET target_create_started=1 WHERE transfer_id=?',(row['transfer_id'],))
                try:cid=pan.create_folder(row['series_cid'],row['target_pending_name'])
                except AppError as error:
                    if not error.uncertain:
                        with self.store.transaction() as db:db.execute('UPDATE cloud_layouts SET target_create_started=0 WHERE transfer_id=?',(row['transfer_id'],))
                    raise
                with self.store.transaction() as db:db.execute('UPDATE cloud_layouts SET target_cid=? WHERE transfer_id=?',(str(cid),row['transfer_id']))
                target={'cid':str(cid),'n':row['target_pending_name']}
        current=str(target.get('n') or target.get('name'))
        if any(not item.get('fid') and str(item.get('cid'))!=str(target.get('cid') or row['target_cid']) and normalized(str(item.get('n') or item.get('name') or ''))==normalized(row['target_name']) for item in rows):
            raise AppError('DIRECTORY_CONFLICT','季目录重名，已停止整理',409)
        if current!=row['target_name']:
            pan.rename_file(str(row['target_cid'] or target['cid']),row['target_name'])
        pan.verify_child(row['series_cid'],str(row['target_cid'] or target['cid']),row['target_name'])
        target_cid=str(row['target_cid'] or target['cid']);target_path=row['series_name']+'/'+row['target_name']
        with self.store.transaction() as db:
            db.execute('UPDATE cloud_layouts SET target_cid=?,target_path=?,target_pending_name=NULL,target_create_started=0 WHERE transfer_id=?',
                       (target_cid,target_path,row['transfer_id']))

    def ensure_series(self,pan,binding,key):
        """Reserve a random marker before POST; recover the same folder after timeout."""
        rows=pan.list_files(binding['root_cid']);start=False
        with self.store.transaction() as db:
            series=dict(db.execute('SELECT * FROM cloud_series WHERE series_key=?',(key,)).fetchone())
            if not series['cid']:
                matching=[r for r in rows if not r.get('fid') and str(r.get('n') or r.get('name'))==series['pending_name']]
                if len(matching)>1:raise AppError('SERIES_FOLDER_CONFLICT','系列临时目录重复，已停止整理',409)
                if matching:
                    series['cid']=str(matching[0]['cid'])
                    db.execute('UPDATE cloud_series SET cid=? WHERE series_key=?',(series['cid'],key))
                elif series['create_started']:
                    raise AppError('SERIES_FOLDER_PENDING','系列目录创建结果待确认，请稍后重试',409)
                else:
                    db.execute('UPDATE cloud_series SET create_started=1 WHERE series_key=?',(key,));start=True
        if start:
            try:cid=pan.create_folder(binding['root_cid'],series['pending_name'])
            except AppError as error:
                if not error.uncertain and error.code in {'PAN115_REJECTED','PAN115_RATE_LIMITED','COOKIE_EXPIRED','INVALID_FOLDER_NAME'}:
                    with self.store.transaction() as db:db.execute('UPDATE cloud_series SET create_started=0 WHERE series_key=? AND cid IS NULL',(key,))
                raise
            with self.store.transaction() as db:db.execute('UPDATE cloud_series SET cid=? WHERE series_key=?',(cid,key))
            series['cid']=cid
        # Hold the write lock while renaming so concurrent tasks in this series coalesce.
        with self.store.transaction() as db:
            rows=pan.list_files(binding['root_cid'])
            same=[r for r in rows if not r.get('fid') and str(r.get('cid'))==series['cid']]
            if len(same)!=1:raise AppError('FOLDER_SCOPE_MISMATCH','系列目录已变化',409)
            current=str(same[0].get('n') or same[0].get('name'))
            if current not in {series['name'],series['pending_name']}:raise AppError('FOLDER_SCOPE_MISMATCH','系列目录已变化',409)
            if any(normalized(str(r.get('n') or r.get('name') or ''))==normalized(series['name']) and str(r.get('cid'))!=series['cid'] for r in rows):
                raise AppError('SERIES_FOLDER_CONFLICT','系列目录重名，已停止整理',409)
            if current!=series['name']:pan.rename_file(series['cid'],series['name'])
            pan.verify_child(binding['root_cid'],series['cid'],series['name'])
            db.execute('UPDATE cloud_series SET pending_name=NULL WHERE series_key=?',(key,))

    def scope(self,task,pan,binding,row):
        binding=self._media_root(pan,binding,row)
        pan.verify_child(binding['root_cid'],row['series_cid'],row['series_name'])
        target_cid=str(row['target_cid'] or row['series_cid']);target_path=str(row['target_path'] or row['series_name'])
        if target_cid!=str(row['series_cid']):pan.verify_child(row['series_cid'],target_cid,row['target_name'])
        expected=self.workflow.alist.safe_path(binding['mount_path'],target_path)
        if task['task_cid']!=target_cid or task['task_path']!=expected:
            raise AppError('TASK_SCOPE_MISMATCH','系列目录未通过校验',409)

    def check_file(self,task,pan,file,row):
        op=self.store.one("SELECT * FROM cloud_outputs WHERE transfer_id=? AND file_id=? AND status='DONE'",(task['id'],file['id']))
        if not op or file['path']!=op['new_path'] or file['size']!=op['size']:raise AppError('FILE_SCOPE_CHANGED','文件未通过任务校验',409)
        matches=[r for r in pan.list_files(str(row['target_cid'] or row['series_cid'])) if str(r.get('fid'))==op['remote_id']]
        if len(matches)!=1 or str(matches[0].get('n') or matches[0].get('name'))!=op['name'] or int(matches[0].get('s',-1))!=op['size']:
            raise AppError('FILE_SCOPE_CHANGED','文件已变化，请刷新后重试',409)
        if op['digest'] and content_digest(matches[0])!=op['digest']:
            raise AppError('FILE_SCOPE_CHANGED','文件内容标识已变化，请刷新后重试',409)

    def publish(self,task):
        with self.workflow.connection_lock:
            binding,pan=self.workflow.scope(task)
            row=self.prepare(task,pan,binding)
            if not row:return
            if row['status']=='PUBLISHED':
                self.finish_publish(binding,row)
                self.workflow.update(task['id'],error_code=None,error_message=None)
                return
            staging_binding=binding
            binding=self._media_root(pan,binding,row)
            pan.verify_child(binding['root_cid'],row['series_cid'],row['series_name'])
            target_cid=str(row['target_cid'] or row['series_cid'])
            if target_cid!=str(row['series_cid']):pan.verify_child(row['series_cid'],target_cid,row['target_name'])
            prefix=self.workflow.alist.safe_path(binding['mount_path'],str(row['target_path'] or row['series_name']))
            files=self.store.all('SELECT * FROM transfer_files WHERE transfer_id=? ORDER BY path',(task['id'],))
            if not files:return
            if not self.store.one('SELECT 1 FROM cloud_outputs WHERE transfer_id=?',(task['id'],)):
                plans=[];names=set();existing={}
                for entry in pan.list_files(target_cid):
                    existing.setdefault(normalized(str(entry.get('n') or entry.get('name') or '')),[]).append(entry)
                for file in files:
                    if not file['path'].startswith(row['stage_path']+'/'):raise AppError('UNSAFE_PATH','文件超出任务目录',403)
                    name=posixpath.basename(file['path']);key=normalized(name)
                    if key in names:raise AppError('PUBLISH_COLLISION','按规则生成的文件名重复，未覆盖',409)
                    names.add(key)
                    parent,remote=pan.locate_file(row['stage_cid'],file['path'][len(row['stage_path'])+1:])
                    if int(remote.get('s',-1))!=file['size']:raise AppError('FILE_SCOPE_CHANGED','文件大小已变化',409)
                    digest=content_digest(remote)
                    matches=existing.get(key,[])
                    reused=bool(matches)
                    if reused:
                        match=matches[0]
                        if (len(matches)!=1 or not match.get('fid') or not digest or content_digest(match)!=digest
                            or int(match.get('s',-1))!=file['size'] or str(match.get('n') or match.get('name'))!=name):
                            raise AppError('PUBLISH_COLLISION','系列中同名文件的内容未确认一致，已保留双方文件',409)
                        remote=match
                    plans.append((task['id'],file['id'],str(remote['fid']),parent,file['path'],prefix+'/'+name,name,file['size'],digest,int(reused)))
                with self.store.transaction() as db:
                    db.executemany('INSERT INTO cloud_outputs(transfer_id,file_id,remote_id,source_cid,old_path,new_path,name,size,digest,reused) VALUES(?,?,?,?,?,?,?,?,?,?)',plans)
            ops=self.store.all('SELECT * FROM cloud_outputs WHERE transfer_id=?',(task['id'],))
            if {p['file_id'] for p in ops}!={f['id'] for f in files}:raise AppError('PUBLISH_PLAN_CHANGED','文件清单已变化，请核对后重试',409)
            for op in ops:
                self.workflow.update(task['id'],lease_until=time.time()+180)
                self.move(pan,binding,row,op)
            with self.store.transaction() as db:
                for op in ops:db.execute('UPDATE transfer_files SET path=?,name=? WHERE id=? AND transfer_id=?',(op['new_path'],op['name'],op['file_id'],task['id']))
                db.execute('UPDATE transfers SET task_cid=?,task_path=?,updated_at=? WHERE id=?',(target_cid,prefix,time.time(),task['id']))
                db.execute("UPDATE cloud_layouts SET status='PUBLISHED',error=NULL,updated_at=? WHERE transfer_id=?",(time.time(),task['id']))
                db.execute('UPDATE transfers SET error_code=NULL,error_message=NULL WHERE id=?',(task['id'],))
                enqueue(self.store,db,'organize_done',task['id'])
            self.workflow.alist.list_files(binding['mount_path'])
            self.workflow.alist.list_files(prefix)
            self.store.event(task['id'],'FILES_ORGANIZED','已整理至系列目录')
            self.store.log('info','storage','FILES_PUBLISHED',task['id'],files=len(ops))
            self.finish_publish(staging_binding,self.row(task['id']))

    def move(self,pan,binding,row,op):
        pan.verify_child(binding['root_cid'],row['series_cid'],row['series_name'])
        target_cid=str(row['target_cid'] or row['series_cid'])
        if target_cid!=str(row['series_cid']):pan.verify_child(row['series_cid'],target_cid,row['target_name'])
        targets=pan.list_files(target_cid)
        same=[r for r in targets if str(r.get('fid'))==op['remote_id']]
        conflict=[r for r in targets if normalized(str(r.get('n') or r.get('name') or ''))==normalized(op['name']) and str(r.get('fid'))!=op['remote_id']]
        if conflict:raise AppError('PUBLISH_COLLISION','系列中已有同名文件，未覆盖',409)
        if not same:
            if op['reused']:raise AppError('FILE_SCOPE_CHANGED','已复用的 115 文件已变化',409)
            parent,rows=pan.file_parent(row['stage_cid'],op['old_path'][len(row['stage_path'])+1:])
            if parent!=op['source_cid']:raise AppError('FILE_SCOPE_CHANGED','原目录已变化',409)
            same=[r for r in rows if str(r.get('fid'))==op['remote_id']]
            if len(same)!=1 or str(same[0].get('n') or same[0].get('name'))!=op['name'] or int(same[0].get('s',-1))!=op['size']:
                raise AppError('FILE_SCOPE_CHANGED','原文件未通过校验',409)
            pan.move_file(op['remote_id'],target_cid)
            same=[r for r in pan.list_files(target_cid) if str(r.get('fid'))==op['remote_id']]
        if len(same)!=1 or str(same[0].get('n') or same[0].get('name'))!=op['name'] or int(same[0].get('s',-1))!=op['size']:
            raise AppError('PUBLISH_PENDING','整理结果待确认，将自动核对',409)
        if op['digest'] and content_digest(same[0])!=op['digest']:
            raise AppError('FILE_SCOPE_CHANGED','整理后的 115 文件内容标识已变化',409)
        with self.store.transaction() as db:db.execute("UPDATE cloud_outputs SET status='DONE' WHERE transfer_id=? AND file_id=?",(op['transfer_id'],op['file_id']))

    def finish_publish(self,binding,row):
        if row['cleaned']:return
        # The legacy flag tracks finalization only. Never remove staging
        # directories, including empty ones, or request recycle-bin access.
        self.workflow.alist.list_files(binding['mount_path'])
        with self.store.transaction() as db:
            db.execute('UPDATE cloud_layouts SET cleaned=1,error=NULL WHERE transfer_id=?',(row['transfer_id'],))
        if self.store.one('SELECT 1 FROM cloud_outputs WHERE transfer_id=? AND reused=1',(row['transfer_id'],)):
            self.store.event(row['transfer_id'],'FILES_REUSED','已复用内容相同的 115 文件，重复来源保留在临时目录')

    def tick(self):
        # Naming review is resolved explicitly rather than inventing episode numbers.
        tasks=self.store.all('''SELECT t.* FROM transfers t LEFT JOIN transfer_naming n ON n.transfer_id=t.id
            LEFT JOIN cloud_layouts l ON l.transfer_id=t.id WHERE t.state='FILES_READY' AND t.work_id!=''
            AND (n.status IS NULL OR n.status!='SKIPPED_UNLINKED') AND (n.auto_rename IS NOT 1 OR n.status='DONE')
             AND (l.transfer_id IS NULL OR l.status!='PUBLISHED' OR l.cleaned=0)
             AND t.lease_until<=?
             ORDER BY t.created_at LIMIT 5''',(time.time(),))
        for task in tasks:
            claimed=self.workflow.claim(task['id'],{'FILES_READY'})
            if not claimed:continue
            retry_at = 0
            try:self.publish(claimed)
            except AppError as error:
                if error.code == 'PAN115_RATE_LIMITED':
                    retry_at = time.time() + getattr(error, 'retry_after', 120)
                with self.store.transaction() as db:
                    db.execute("UPDATE cloud_layouts SET error=?,updated_at=? WHERE transfer_id=?",(error.message,time.time(),task['id']))
                    if not retry_at and not db.execute("SELECT 1 FROM cloud_layouts WHERE transfer_id=? AND status='PUBLISHED'",(task['id'],)).fetchone():
                        enqueue(self.store,db,'organize_failed',task['id'])
                self.workflow.update(task['id'],error_code=error.code,error_message=error.message)
            finally:self.workflow.update(task['id'],lease_until=retry_at,lease_owner=None)
