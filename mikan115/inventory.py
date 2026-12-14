"""Destination-specific inventory from verified managed files, never release counts."""
import hashlib
import json
import posixpath
import re
import time
import datetime
from pathlib import Path

from . import releases
from .errors import AppError
from .library import _is_video


def work_scope(catalog,work):
    scope=catalog.tmdb_scope(work)
    if scope:
        kind,ident,season,_=scope
        if kind=='movie':return 'tmdb:movie:'+str(ident)
        return f'tmdb:tv:{ident}:s{season}'
    bid=str(work.get('mikan_id') or work.get('mikanBangumiId') or '')
    if bid.isdigit():return 'mikan:'+bid
    subject=catalog.browse_subject(work)
    return 'bangumi:'+subject if subject else ''


class Inventory:
    def __init__(self,store,catalog,workflow,library):
        self.store,self.catalog,self.workflow,self.library=store,catalog,workflow,library
        self.reconcile=None

    @staticmethod
    def _metadata(row):
        """Treat damaged optional naming metadata as an unlinked task.

        Inventory is a read path and must remain usable when an interrupted
        migration or an old task contains malformed JSON.  It must not turn a
        single corrupt row into a 500 for the whole work page.
        """
        try:
            value=json.loads(row.get('metadata') or '{}')
        except (TypeError, ValueError):
            return {}
        return value if isinstance(value,dict) else {}

    def context(self,ident,*,cached_only=False,work=None):
        getter=getattr(self.catalog,'local_work',self.catalog.work) if cached_only else self.catalog.work
        work=work or getter(str(ident))
        if not work:raise AppError('WORK_NOT_FOUND','作品不在当前目录中',404)
        scope=self.catalog.tmdb_scope(work)
        if scope and scope[0]=='tv' and hasattr(self.catalog,'public_tmdb_data'):
            parent=self.catalog.public_tmdb_data('tv',scope[1])
            seasons=[entry for entry in parent.get('seasons',[]) if entry.get('season_number')==scope[2]]
            if len(seasons)==1 and type(seasons[0].get('episode_count')) is int:
                work={**work,'season_episode_count':seasons[0]['episode_count'],'series_status':parent.get('status')}
        bid=str(work.get('mikan_id') or work.get('mikanBangumiId') or (str(ident) if str(ident).isdigit() else ''))
        key=work_scope(self.catalog,work)
        if not key:raise AppError('WORK_REQUIRED','请先选择作品',409)
        return {'work':work,'scope_key':key,'season':scope[2] if scope and scope[0]=='tv' else None,
                'work_id':str(work.get('canonical_id') or work.get('id') or ident),'mikan_id':bid,
                'title':work.get('series_title') or work.get('homeTitle') or work.get('title') or ''}

    def season_context(self,context,season):
        """Project an independently verified episode's season for inventory."""
        if season is None or season==context['season']:
            return context
        original=context['work']
        scope=self.catalog.tmdb_scope(original)
        if not scope or scope[0]!='tv':
            raise AppError('INVALID_RESOURCE_EPISODE','剧集季度尚未确认',409)
        work={**original,'tmdb_season':season,
              'tmdb_mapping':{'id':scope[1],'type':'tv','status':'linked','season':season},
              'episodes':[row for row in original.get('episodes') or [] if row.get('season_number')==season]}
        return {**context,'work':work,'season':season,'scope_key':work_scope(self.catalog,work),
                'source_scope_key':context['scope_key']}

    def _tasks(self,user,context,*,cached_only=False):
        rows=self.store.all('''SELECT t.*,n.metadata,n.auto_rename,n.status naming_status FROM transfers t
            LEFT JOIN transfer_naming n ON n.transfer_id=t.id WHERE '''+
            ('1=1' if user.get('is_admin') else 'EXISTS(SELECT 1 FROM transfer_owners o WHERE o.transfer_id=t.id AND o.user_id=?)'),
            () if user.get('is_admin') else (user['id'],))
        original_scope=context.get('source_scope_key',context['scope_key'])
        result=[];scopes={context['work_id']:original_scope,context['mikan_id']:original_scope}
        for row in rows:
            meta=self._metadata(row);ident=str(meta.get('work_id') or row.get('work_id') or '')
            if not ident:continue
            key=meta.get('scope_key')
            if not key:
                if ident not in scopes:
                    try:
                        getter=getattr(self.catalog,'local_work',self.catalog.work) if cached_only else self.catalog.work
                        scopes[ident]=work_scope(self.catalog,getter(ident) or {})
                    except AppError:scopes[ident]=''
                key=scopes.get(ident)
            if key==context['scope_key']:result.append((row,meta))
        return result

    @staticmethod
    def _release(file,meta):
        parsed=releases.parse(posixpath.basename(file['name']));original=meta.get('release') or {}
        for field in ('group','group_id','version','resolution','subtitle_mode','codec','profile'):
            if parsed.get(field) in (None,'','unknown'):parsed[field]=original.get(field,parsed.get(field))
        parsed['revision']=max(parsed['revision'],original.get('revision',1))
        return parsed

    def snapshot(self,user,ident,*,refresh=False,cached_only=False,context=None):
        if not cached_only:self.library.migrate_root()
        context=context or self.context(ident,cached_only=cached_only)
        tasks=self._tasks(user,context,cached_only=cached_only);binding=self.store.binding(False)
        account=str(binding['account_uid']) if binding else 'unbound'
        cache_key=f'inventory:v1:{user["id"]}:{account}:{context["scope_key"]}'
        signature=hashlib.sha256(json.dumps([(t['id'],t['state'],t['updated_at']) for t,_ in tasks],sort_keys=True).encode()).hexdigest()
        cached=self.store.cache_get(cache_key,stale=True) or {}
        cloud=[];error=None;verified=False
        if not refresh and cached.get('signature')==signature and cached.get('verified_at',0)>time.time()-30:
            cloud=cached.get('files',[]);verified=True
        elif binding and binding['ready'] and not cached_only:
            try:
                with self.workflow.connection_lock:
                    b,pan=self.workflow.scope();folders={}
                    for task,meta in tasks:
                        if task['account_uid']!=account or task['state']!='FILES_READY':continue
                        layout=self.workflow.layout.row(task['id']) if self.workflow.layout else None
                        if not layout or layout['status']!='PUBLISHED':continue
                        cid=layout.get('target_cid') or layout['series_cid']
                        if cid not in folders:
                            pan.verify_child(b['root_cid'],layout['series_cid'],layout['series_name'])
                            if cid!=layout['series_cid']:pan.verify_child(layout['series_cid'],cid,layout['target_name'])
                            folders[cid]={str(r.get('fid')):r for r in pan.list_files(cid) if r.get('fid')}
                        files=self.store.all('''SELECT f.*,o.remote_id,o.new_path FROM transfer_files f
                            JOIN cloud_outputs o ON o.file_id=f.id AND o.transfer_id=f.transfer_id
                            WHERE f.transfer_id=? AND o.status='DONE' ''',(task['id'],))
                        for file in files:
                            if not _is_video(file['name']):continue
                            remote=folders[cid].get(file['remote_id'])
                            if not remote or int(remote.get('s',-1))!=file['size'] or str(remote.get('n') or remote.get('name'))!=posixpath.basename(file['name']):continue
                            eps=sorted(ep for _,ep in self.library.episodes_for(file['id'],file['name'],context['season']))
                            if not eps:continue
                            cloud.append({'transfer_id':task['id'],'file_id':file['id'],'remote_id':file['remote_id'],
                                          'infohash':task['infohash'],'resource_hash':meta.get('resource_hash',''),'episodes':eps,'release':self._release(file,meta),'title':task['title']})
                    verified=True
                self.store.cache_set(cache_key,{'files':cloud,'signature':signature,'verified_at':time.time()},60)
            except AppError as failure:
                error=failure.message;cloud=cached.get('files',[])
        elif not cached_only:
            error='请先连接 115';cloud=cached.get('files',[])
        else:
            cloud=cached.get('files',[])
        local=[];pending_cloud=set();pending_vps=set();pending_tasks=[];task_map={t['id']:(t,m) for t,m in tasks}
        task_episodes={};pending_hashes={target:set() for target in releases.STORAGE_TARGETS}
        for task,meta in tasks:
            hashes={value for value in (task['infohash'],meta.get('resource_hash')) if value}
            rule=releases.rules(meta.get('rules') or {})
            release=meta.get('release') or releases.parse(task['title'])
            eps={e for e in releases.normalized_episodes(release,rule) if 0<e<=9999}
            if task['state'] not in {'FAILED','CANCELED'}:task_episodes[task['id']]=eps
            if task['state'] not in {'FILES_READY','FAILED','CANCELED'}:
                pending_cloud.update(eps);pending_hashes['cloud'].update(hashes)
            elif task['state']=='FILES_READY' and not any(f['transfer_id']==task['id'] for f in cloud):
                layout=self.workflow.layout.row(task['id']) if self.workflow.layout else None
                if not layout or layout['status']!='PUBLISHED':
                    pending_cloud.update(eps);pending_tasks.append(task['id']);pending_hashes['cloud'].update(hashes)
            requests=self.store.one("SELECT 1 FROM library_requests WHERE transfer_id=? AND user_id=? AND status='WAITING'",(task['id'],user['id']))
            if requests and task['state'] not in {'FAILED','CANCELED'}:
                pending_vps.update(eps);pending_hashes['vps'].update(hashes)
        for row in self.store.all('SELECT * FROM library_tasks'):
            pair=task_map.get(row['transfer_id'])
            if not pair or (not user.get('is_admin') and row['owner_user_id']!=user['id']):continue
            task,meta=pair
            for file in self.store.all('SELECT * FROM library_items WHERE library_task_id=?',(row['id'],)):
                if not _is_video(file['name']):continue
                eps=sorted(e for _,e in self.library.episodes_for(file['file_id'],file['name'],context['season']))
                if file['status']=='COMPLETE':
                    path=Path(file['target_path'])
                    try:exists=path.resolve().is_relative_to(self.library.root.resolve()) and not path.is_symlink() and path.is_file() and path.stat().st_size==file['size']
                    except OSError:exists=False
                    if exists and eps:local.append({'transfer_id':task['id'],'file_id':file['file_id'],'infohash':task['infohash'],
                                                   'resource_hash':meta.get('resource_hash',''),'episodes':eps,'release':self._release(file,meta),'title':task['title']})
                elif row['status'] in {'QUEUED','DOWNLOADING'}:
                    pending_vps.update(eps)
                    pending_hashes['vps'].update(value for value in (task['infohash'],meta.get('resource_hash')) if value)
        _,expected,aired=self.library._catalog_episodes(context['mikan_id']) if not cached_only and 'source_scope_key' not in context and context['mikan_id'].isdigit() else (None,[],[])
        if not expected:
            selected=context['season']
            episodes=context['work'].get('episodes') or []
            expected=sorted({e['episode_number'] for e in episodes if type(e.get('episode_number')) is int and e['episode_number']>0 and e.get('season_number')==selected})
            aired=sorted({e['episode_number'] for e in episodes if e.get('episode_number') in expected and e.get('season_number')==selected and
                isinstance(e.get('air_date'),str) and len(e['air_date'])>=10 and e['air_date'][:10]<=datetime.date.today().isoformat()})
        data={'cloud':cloud,'vps':local,'pending':{'cloud':sorted(pending_cloud),'vps':sorted(pending_vps)},
              'pending_tasks':pending_tasks,
              'expected_episodes':expected,'aired_episodes':aired,'cloud_verified':verified,'error':error,'scope_key':context['scope_key']}
        strm=getattr(self,'strm',None)
        data['strm']=strm.inventory(user,cloud) if strm else []
        data['pending']['strm']=strm.pending(user,task_episodes) if strm else []
        if strm:
            for row in self.store.all("SELECT * FROM strm_queue WHERE user_id=? AND state='WAITING'",(user['id'],)):
                if row['transfer_id'] not in task_episodes or not strm.current(row):continue
                task,meta=task_map[row['transfer_id']]
                pending_hashes['strm'].update(value for value in (task['infohash'],meta.get('resource_hash')) if value)
        data['pending_hashes']={target:sorted(values) for target,values in pending_hashes.items()}
        imported=self.reconcile.confirmed(user,context) if self.reconcile and hasattr(self.reconcile,'confirmed') else []
        data['imported']=imported
        if cached_only:data['cloud_last_verified']=cached.get('verified_at')
        data['digest']=hashlib.sha256(json.dumps(data,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        return context,data

    @staticmethod
    def owned(snapshot,destination):
        owned={ep for file in snapshot.get(destination,[]) for ep in file.get('episodes',[])}
        # Imported media has no transfer ID by design. It contributes to
        # episode inventory but never becomes a reusable transfer candidate.
        for file in snapshot.get('imported',[]):
            if file.get('scope')==destination:
                owned.update(ep[1] if isinstance(ep,list) and len(ep)==2 else ep for ep in file.get('episodes',[]))
        return owned

    def presentation(self,user,ident):
        _,snapshot=self.snapshot(user,ident,cached_only=True)
        return {'work_id':ident,'verified':bool(snapshot['cloud_verified']),
                'expected_episodes':snapshot['expected_episodes'],'aired_episodes':snapshot['aired_episodes'],
                'owned':{target:sorted(self.owned(snapshot,target)) for target in ('cloud','vps','strm')},
                'pending':snapshot['pending']}

    def presentations(self,user,ids):
        if not ids or len(ids)>50 or any(not re.fullmatch(r'[\w:~.-]{1,100}',ident) for ident in ids):
            raise AppError('INVALID_CATALOG_IDS','作品编号无效，一次最多查询 50 部')
        result=[]
        for ident in dict.fromkeys(ids):
            try:result.append(self.presentation(user,ident))
            except AppError as error:
                if error.code not in {'WORK_NOT_FOUND','WORK_REQUIRED'}:raise
        return {'items':result}

    @staticmethod
    def reusable(snapshot,episodes,rule):
        for file in snapshot['cloud']:
            if set(episodes)<=set(file['episodes']) and not releases.admit({'title':file['title'],'release':file['release']},{**rule,'allow_batches':True}):return file
        return None
