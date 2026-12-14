"""Preview and scoped 115 file renaming, with durable reconciliation."""
import hashlib,json,posixpath,re,secrets,time,unicodedata,urllib.parse
from .errors import AppError
from . import releases
from . import naming_templates
from . import episode_alignment
from . import subtitles

MEDIA={'.mkv','.mp4','.avi','.m4v','.ts','.webm','.mov'}
def clean(text,limit=100,byte_limit=220):
    text=unicodedata.normalize('NFKC',str(text));text=re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f]','_',text).strip(' .')
    text=text[:limit].encode('utf-8')[:byte_limit].decode('utf-8','ignore').strip(' .') or '未命名'
    if re.fullmatch(r'(?:CON|PRN|AUX|NUL|COM[0-9]|LPT[0-9])(?:\..*)?',text,re.I):text='_'+text
    return text


def save_episode_identifiers(db,file_id,record):
    db.execute('''INSERT INTO transfer_episode_numbers(file_id,season,episodes) VALUES(?,?,?)
        ON CONFLICT(file_id) DO UPDATE SET season=excluded.season,episodes=excluded.episodes''',
        (file_id,record['season'],json.dumps(record['episodes'])))
    if record['source_episodes']:
        db.execute('INSERT OR IGNORE INTO transfer_source_episode_numbers VALUES(?,?,?)',
                   (file_id,record['source_season'],json.dumps(record['source_episodes'])))

def series_name_details(catalog,work):
    """Return an identity-confirmed series name and its provenance."""
    from .presentation import chinese
    scope=catalog.tmdb_scope(work)
    if not scope:raise AppError('TMDB_CHINESE_TITLE_REQUIRED','请先核对 TMDB 作品、类型及适用季集，再预览改名',409)
    kind,ident=scope[:2];key=f'tmdb:naming-title:v1:{kind}:{ident}'
    if catalog.store.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='cloud_series'"):
        binding=catalog.store.one('SELECT canonical_name,name_source FROM cloud_series WHERE series_key=?',(f'tmdb:{kind}:{ident}',))
        if binding and binding['canonical_name'] and binding['name_source'] in {'tmdb','bangumi'}:
            return {'name':binding['canonical_name'],'source':binding['name_source'],'tmdb_id':str(ident),'type':kind}
    public=catalog.public_tmdb_data(kind,ident) if hasattr(catalog,'public_tmdb_data') else {}
    cached=catalog.store.cache_get(key,stale=True) or {}
    if (str(cached.get('id'))!=str(ident) or cached.get('type')!=kind
            or cached.get('source') not in (None,'tmdb')):cached={}
    def official(record):
        for field in ('id','tmdb_id'):
            if record.get(field) is not None and str(record[field])!=str(ident):
                raise AppError('TMDB_SCOPE_CHANGED','TMDB 作品编号不一致',409)
        media=record.get('media_type') or record.get('type')
        if media and ('tv' if media=='series' else media)!=kind:
            raise AppError('TMDB_SCOPE_CHANGED','TMDB 作品类型不一致',409)
        values=[record.get(k) for k in ('series_title','name','title','original_name','original_title','title_original')]
        names=[v.strip() for v in values if isinstance(v,str) and any(c.isalnum() for c in v)
               and v.strip().casefold() not in {'unknown','untitled','n/a','未命名','未知'}]
        return next((chinese(v) for v in names if chinese(v)),None) or next(iter(names),None)

    name=official(public) or official(cached) or official({'series_title':work.get('series_title')})
    if not name and kind=='movie' and hasattr(catalog,'tmdb_display'):
        name=official({'title':catalog.tmdb_display(work)})
    metadata=getattr(catalog,'metadata',None)
    if not name and metadata and metadata.status()['tmdb_configured']:
        parent=metadata.title(kind,ident)
        if str(parent.get('tmdb_id'))!=str(ident):raise AppError('TMDB_SCOPE_CHANGED','TMDB 作品未通过核对',409)
        name=official(parent)
    source='tmdb' if name else ''
    if not name:
        mapping=work.get('tmdb_mapping') or {};ids=work.get('provider_ids') or {}
        bgm_id=str(ids.get('bangumi') or '')
        linked=(mapping.get('status') in {'linked','episode_scope'} and mapping.get('type')==kind
                and str(mapping.get('id'))==str(ident) and bgm_id.isdigit())
        if linked and hasattr(catalog,'public_bangumi_data'):
            bgm=catalog.public_bangumi_data(bgm_id)
            name=chinese(bgm.get('name_cn') or bgm.get('title_zh') or bgm.get('title') or bgm.get('name'))
            if name:source='bangumi'
    if not name:raise AppError('TMDB_CHINESE_TITLE_REQUIRED','缺少可靠的 TMDB 正式片名，请更新作品资料后重新预览改名',409)
    identity={'type':kind,'id':str(ident),'title':name,'source':source}
    catalog.store.cache_set(key,identity,30*86400)
    return {'name':name,'source':source,'tmdb_id':str(ident),'type':kind}


def series_title(catalog,work):
    """Compatibility wrapper returning the confirmed canonical name."""
    return series_name_details(catalog,work)['name']

class Organizer:
    def __init__(self,store,workflow,catalog,sonarr):self.store=store;self.workflow=workflow;self.catalog=catalog;self.sonarr=sonarr
    def refresh_incomplete_pack(self,task):
        """Re-read only the owned staging folder, preserving every existing file ID."""
        with self.workflow.connection_lock:
            layout=self.workflow.layout.row(task['id']) if self.workflow.layout else None
            if layout and layout['status']=='PUBLISHED':return
            self.workflow.scope(task)
            listed={row['path']:row for row in self.workflow.collect_files(task['task_path'])}
            known=self.store.all('SELECT * FROM transfer_files WHERE transfer_id=?',(task['id'],))
            if any(row['path'] not in listed or listed[row['path']]['size']!=row['size'] for row in known):
                raise AppError('RENAME_SOURCE_CHANGED','任务文件已变化，请重新核对',409)
            paths={row['path'] for row in known};added=[row for path,row in listed.items() if path not in paths]
            if added:
                with self.store.transaction() as db:
                    db.executemany('INSERT INTO transfer_files(id,transfer_id,path,name,size) VALUES(?,?,?,?,?) ON CONFLICT(transfer_id,path) DO NOTHING',
                        [(secrets.token_hex(16),task['id'],f['path'],f['name'],f['size']) for f in added])
                self.store.log('info','naming','NAMING_READY',task['id'],files=len(listed),stage='FILES_REFRESHED')
    @staticmethod
    def tmdb_episode_confirmed(work,season,episode):
        mapping=work.get('tmdb_mapping') or {};ids=work.get('provider_ids') or {}
        ident=work.get('tmdb_id') or ids.get('tmdb')
        if mapping.get('status') not in {'linked','episode_scope'} or mapping.get('type')!='tv':return False
        if not str(ident or '').isdigit() or str(mapping.get('id'))!=str(ident):return False
        if mapping.get('season') is not None and int(mapping['season'])!=int(season):return False
        matches=[item for item in work.get('episodes') or []
                 if str(item.get('season_number'))==str(season) and str(item.get('episode_number'))==str(episode)]
        return len(matches)==1
    def authorize(self,user,tid):
        task=self.workflow.authorize(user,tid)
        if not user['is_admin'] and self.store.one('SELECT count(*) n FROM transfer_owners WHERE transfer_id=?',(tid,))['n']>1:raise AppError('SHARED_TASK','共享任务请由管理员改名',403)
        if task['state']!='FILES_READY':raise AppError('FILES_NOT_READY','转存完成后可改名',409)
        return task
    def preview(self,user,tid,override=None):
        task=self.authorize(user,tid);naming=self.store.one('SELECT * FROM transfer_naming WHERE transfer_id=?',(tid,));meta=json.loads(naming['metadata']) if naming else {}
        if naming and naming['status']=='REVIEW' and naming['error']=='合集缺少已标注的集数，请核对文件清单':self.refresh_incomplete_pack(task)
        work=self.catalog.work(meta.get('work_id') or task['work_id']) if (meta.get('work_id') or task['work_id']) else {}
        if not work.get('title'):raise AppError('WORK_REQUIRED','请先关联作品',409)
        if override and (not isinstance(override,dict) or set(override)-{'season','episode_offset','episode_title','naming_template'}):raise AppError('INVALID_RULES','改名规则无效')
        rule_overrides={k:v for k,v in (override or {}).items() if k!='naming_template'}
        rule=releases.rules({**(meta.get('rules') or {}),**rule_overrides});release=meta.get('release') or releases.parse(task['title'])
        alignment=release.get('alignment') or {}
        if alignment.get('state')=='review':raise AppError('EPISODE_ALIGNMENT_REVIEW',alignment.get('reason') or '集号映射需要复核',409)
        try:global_template=json.loads(self.store.setting('naming_template','{}') or '{}')
        except (TypeError,ValueError):global_template={}
        template_config=naming_templates.validate({**global_template,**(meta.get('naming_template') or {}),**((override or {}).get('naming_template') or {})})
        mapping=work.get('tmdb_mapping') or {}
        if mapping.get('status')=='episode_scope':
            # A Mikan series may be linked through its first episode. Keep its
            # identity unchanged and fetch the exact parent season only for naming.
            scope=self.catalog.tmdb_scope(work)
            metadata=getattr(self.catalog,'metadata',None)
            if scope and scope[0]=='tv' and metadata and metadata.status()['tmdb_configured']:
                key=f'cloud-naming-season:{scope[1]}:{scope[2]}'
                season_data=self.store.cache_get(key)
                if not season_data:
                    season_data=metadata.title('tv',scope[1],scope[2])
                    if str(season_data.get('tmdb_id'))!=str(scope[1]) or season_data.get('defaultSeason')!=scope[2]:raise AppError('TMDB_SCOPE_CHANGED','TMDB 季度未通过核对',409)
                    self.store.cache_set(key,season_data,21600)
                work={**work,'tmdb_season':scope[2],'episodes':season_data.get('episodes') or [],
                      'series_title':season_data.get('title') or work.get('series_title') or work['title']}
        identity=series_name_details(self.catalog,work)
        canonical_title=identity['name']
        scope=self.catalog.tmdb_scope(work)
        movie=bool(scope and scope[0]=='movie')
        if not getattr(self.catalog,'metadata',None) or not self.catalog.metadata.status()['tmdb_configured']:
            self.store.log('info','naming','NAMING_PUBLIC_METADATA',tid,source='public')
        rows=self.store.all('SELECT * FROM transfer_files WHERE transfer_id=? ORDER BY path',(tid,));media=[f for f in rows if posixpath.splitext(f['name'])[1].casefold() in MEDIA]
        plans=[];skipped=[];videos={};observed=set();episode_records={}
        originals={row['file_id']:row for row in self.store.all("SELECT file_id,old_path,new_path FROM rename_operations WHERE transfer_id=? AND status='DONE'",(tid,))}
        for f in media:
            name=posixpath.basename(f['name']);parsed=releases.parse(name)
            source=parsed.copy()
            candidates=[f['path']];old=originals.get(f['id'])
            if old and name==posixpath.basename(old['new_path']):
                candidates.append(posixpath.join(posixpath.dirname(f['path']),posixpath.basename(old['old_path'])))
                source=releases.parse(posixpath.basename(old['old_path']))
            videos[f['id']]=(candidates,None)
            prior=self.store.one('SELECT season,episodes FROM transfer_episode_numbers WHERE file_id=?',(f['id'],))
            if prior and not parsed['episodes']:
                parsed.update(season=prior['season'],episodes=json.loads(prior['episodes']),explicit_season=True)
            if re.search(r'(?i)(?:\b(?:sample|trailer|ncop|nced|op|ed)\b|特典|预告|預告)',name):skipped.append({'name':f['name'],'reason':'附加内容'});continue
            if movie and len(media)!=1:
                skipped.append({'name':f['name'],'reason':'剧场版主文件未确认'});continue
            episodes,parsed_season=episode_alignment.for_file(parsed,release,rule)
            release_episodes=releases.normalized_episodes(release,rule)
            if not movie and alignment.get('state')!='confirmed':
                if len(media)==1 and parsed['episodes'] and len(release_episodes)==1:
                    if parsed['episodes']==release_episodes:episodes=parsed['episodes']
                    elif episodes!=release_episodes:skipped.append({'name':f['name'],'reason':'文件与资源集号不一致'});continue
                if len(release_episodes)>1 and parsed['episodes']:
                    if release.get('explicit_season') and set(parsed['episodes'])<=set(release_episodes):episodes=parsed['episodes']
                    elif not set(episodes)<=set(release_episodes):skipped.append({'name':f['name'],'reason':'文件与资源集号不一致'});continue
            if not parsed['episodes'] and len(media)==1 and not release.get('batch'):episodes=release_episodes
            if movie:episodes=[]
            if not movie and (not episodes or len(episodes)>500):skipped.append({'name':f['name'],'reason':'集号未确认'});continue
            if len(episodes)>1 and (not parsed['episodes'] or episodes!=list(range(min(episodes),max(episodes)+1))):
                skipped.append({'name':f['name'],'reason':'文件集号范围未确认'});continue
            season=rule['season'] if rule['season'] is not None else work.get('tmdb_season') if (work.get('tmdb_mapping') or {}).get('status') in {'linked','episode_scope'} else parsed_season
            if movie:season=None
            if not movie and season is None:skipped.append({'name':f['name'],'reason':'请在追新规则中指定季号'});continue
            if not movie and season==0 and not (scope and scope[2]==0 and mapping.get('status') in {'linked','episode_scope'} and (
                    parsed.get('season')==0 or release.get('season')==0 or
                    (alignment.get('state')=='confirmed' and alignment.get('evidence') in {'special_catalog','manual'}))):
                skipped.append({'name':f['name'],'reason':'特别篇季度映射未确认'});continue
            if not movie and parsed_season is not None and parsed_season!=season:skipped.append({'name':f['name'],'reason':'季号不一致'});continue
            ep=episodes[0] if episodes else None
            if any(not 1<=number<=9999 for number in episodes):skipped.append({'name':f['name'],'reason':'集号偏移无效'});continue
            for number in episodes:
                try:self.sonarr.verify(f'{work.get("title_original") or work["title"]} S{season:02d}E{number:02d}',work,season,number)
                except AppError as error:
                    if error.code in {'SONARR_WORK_MISMATCH','SONARR_EPISODE_MISMATCH'}:raise
                    self.store.log('warning','naming','SONARR_CHECK_UNAVAILABLE',tid,code=error.code)
            observed.update(episodes)
            if not movie:
                origin=source if source.get('episodes') else release if len(media)==1 and not release.get('batch') else {}
                episode_records[f['id']]={'season':season,'episodes':episodes,'source_season':origin.get('season'),
                                          'source_episodes':origin.get('episodes') or []}
            version=next((r.get('version') for r in (parsed,release) if r.get('version') not in (None,'unknown')),'unknown')
            resolution=next((r.get('resolution') for r in (parsed,release) if r.get('resolution') not in (None,'unknown')),'')
            tokens=[release.get('group') or parsed.get('group'),naming_templates.subtitle_code(version),resolution]
            if meta.get('action')=='upgrade':tokens.append('版本 '+task['infohash'][:8])
            titles=[e.get('title') for e in work.get('episodes',[]) if e.get('season_number')==season and e.get('episode_number')==ep and e.get('title')]
            episode_title=titles[0] if len(titles)==1 else ''
            parsed['version_label']=releases.VERSIONS.get(version,'未标注')
            values=naming_templates.values(series_zh=canonical_title,work=work,season=season,episodes=episodes,
                episode_title=episode_title if len(episodes)==1 else '',
                parsed=parsed,release=release,extension=posixpath.splitext(name)[1],source=meta.get('provider') or 'Mikan')
            base=naming_templates.render(template_config,original_name=name,values_map=values)
            extension=posixpath.splitext(name)[1]
            if template_config['mode']=='default':
                suffix='' if movie else f' - S{season:02d}E{ep:02d}'
                if len(episodes)>1:suffix+=f'-E{episodes[-1]:02d}'
                if rule['episode_title'] and len(episodes)==1 and episode_title:suffix+=' - '+clean(episode_title,40,54)
                suffix+=''.join(' ['+clean(v,40,60)+']' for v in tokens if v)
                base=clean(canonical_title,byte_limit=245-len((suffix+extension).encode('utf-8')))+suffix
            elif template_config['mode']!='original':
                base=clean(base,180)
            new=posixpath.join(posixpath.dirname(f['path']),base+extension)
            videos[f['id']]=(candidates,new)
            if new!=f['path']:plans.append({'file_id':f['id'],'old_path':f['path'],'new_path':new,'old_name':f['name'],'new_name':new[len(task['task_path'])+1:],'size':f['size']})
        sidecars=subtitles.rename_targets(videos,{f['id']:f['path'] for f in rows}) if template_config['mode']!='original' else {}
        for f in rows:
            target=sidecars.get(f['id'],f['path'])
            if target!=f['path']:plans.append({'file_id':f['id'],'old_path':f['path'],'new_path':target,'old_name':f['name'],'new_name':target[len(task['task_path'])+1:],'size':f['size']})
            elif template_config['mode']!='original' and f['id'] not in sidecars and posixpath.splitext(f['name'])[1].lower() in subtitles.EXTENSIONS:
                skipped.append({'name':f['name'],'reason':'字幕未匹配视频'})
        targets=set();existing={unicodedata.normalize('NFKC',f['path']).casefold():f['id'] for f in rows}
        for p in plans:
            key=unicodedata.normalize('NFKC',p['new_path']).casefold()
            if key in targets or (key in existing and existing[key]!=p['file_id']):raise AppError('RENAME_COLLISION','目标文件名重复，已保留原名',409)
            targets.add(key)
        expected=set(releases.normalized_episodes(release,rule)) if release.get('batch') and not movie else set()
        coverage={'expected':sorted(expected),'recognized':sorted(observed),'missing':sorted(expected-observed),
                  'complete':not bool(expected-observed) if expected else None}
        digest=hashlib.sha256(json.dumps({'files':plans,'coverage':coverage,'episode_records':episode_records,
            'series_identity':identity},sort_keys=True,ensure_ascii=False).encode()).hexdigest()
        self.store.log('info','naming','NAMING_READY',tid,files=len(plans),skipped=len(skipped),episodes=len(observed))
        return {'files':[{k:v for k,v in p.items() if k not in {'old_path','new_path'}} for p in plans],
                'series_identity':identity,'skipped':skipped,'coverage':coverage,'digest':digest,
                '_plans':plans,'_episode_records':episode_records,'_naming_identity':identity}
    @staticmethod
    def public(plan):return {k:v for k,v in plan.items() if not k.startswith('_')}
    def reconcile(self,task):
        pending=self.store.all("SELECT * FROM rename_operations WHERE transfer_id=? AND status!='DONE'",(task['id'],))
        for op in pending:self.execute(task,op)
        return pending

    def apply(self,user,tid,digest,override=None):
        with self.workflow.connection_lock:
            task=self.authorize(user,tid)
            # Reconcile interrupted operations before making a fresh preview.
            pending=self.reconcile(task)
            plan=self.preview(user,tid,override)
            if plan['coverage']['missing']:raise AppError('BATCH_EPISODES_MISSING','合集缺少已标注的集数，请核对文件清单',409)
            if digest!=plan['digest'] and not (pending and not plan['files']):raise AppError('RENAME_PLAN_CHANGED','文件或规则已变化，请重新预览',409)
            layout=self.workflow.layout.row(tid) if self.workflow.layout else None
            for p in plan['_plans']:
                relative=p['old_path'][len(task['task_path'])+1:]
                _,pan=self.workflow.scope(task)
                if layout and layout['status']=='PUBLISHED':
                    self.workflow.layout.check_file(task,pan,{'id':p['file_id'],'path':p['old_path'],'size':p['size']},layout)
                parent,item=pan.locate_file(task['task_cid'],relative)
                remote_id=str(item['fid'])
                with self.store.transaction() as db:
                    db.execute('INSERT OR REPLACE INTO rename_operations VALUES(?,?,?,?,?,?,?,?,?)',(tid,p['file_id'],p['old_path'],p['new_path'],p['size'],'PREPARED',time.time(),remote_id,parent))
                    record=plan['_episode_records'].get(p['file_id'])
                    if record:save_episode_identifiers(db,p['file_id'],record)
                self.execute(task,{**p,'remote_id':remote_id,'parent_cid':parent,'transfer_id':tid})
            with self.store.transaction() as db:
                for fid,record in plan['_episode_records'].items():save_episode_identifiers(db,fid,record)
                db.execute("UPDATE transfer_naming SET status='DONE',error=NULL,updated_at=? WHERE transfer_id=?",(time.time(),tid))
                db.execute("UPDATE transfers SET error_code=NULL,error_message=NULL WHERE id=? AND error_code IN ('TMDB_CHINESE_TITLE_REQUIRED','TMDB_SCOPE_CHANGED')",(tid,))
                row=db.execute('SELECT metadata FROM transfer_naming WHERE transfer_id=?',(tid,)).fetchone()
                if row:
                    metadata=json.loads(row['metadata'] or '{}')
                    metadata['naming_identity']=plan['_naming_identity']
                    db.execute('UPDATE transfer_naming SET metadata=? WHERE transfer_id=?',
                               (json.dumps(metadata,ensure_ascii=False,separators=(',',':')),tid))
            self.store.log('info','naming','NAMING_DONE',tid,files=len(plan['_plans'])+len(pending))
            return {'renamed':len(plan['_plans'])+len(pending),'task':self.workflow.get(user,tid)}
    def execute(self,task,op):
        old,new=op['old_path'],op['new_path']
        for path in [old,new]:
            decoded=urllib.parse.unquote(path)
            if not path.startswith(task['task_path']+'/') or '..' in decoded.split('/') or '\\' in decoded or '\0' in decoded:raise AppError('UNSAFE_PATH','文件超出专用任务目录',403)
        if posixpath.dirname(old)!=posixpath.dirname(new):raise AppError('UNSAFE_PATH','改名不能移动文件',403)
        _,pan=self.workflow.scope(task);parent,rows=pan.file_parent(task['task_cid'],old[len(task['task_path'])+1:])
        if str(parent)!=str(op['parent_cid']):raise AppError('RENAME_SCOPE_CHANGED','文件目录已变化',409)
        names={str(r.get('n') or r.get('name')):r for r in rows};old_name=posixpath.basename(old);new_name=posixpath.basename(new)
        source=next((r for r in rows if str(r.get('fid'))==str(op['remote_id'])),None)
        if not source or int(source.get('s',source.get('size',-1)))!=op['size']:raise AppError('RENAME_SOURCE_CHANGED','文件已变化，请重新核对',409)
        current=str(source.get('n') or source.get('name'))
        collision=[r for r in rows if unicodedata.normalize('NFKC',str(r.get('n') or r.get('name'))).casefold()==unicodedata.normalize('NFKC',new_name).casefold() and str(r.get('fid'))!=str(op['remote_id'])]
        if collision:raise AppError('RENAME_COLLISION','目标文件已存在，未覆盖',409)
        if current==old_name:
            pan.rename_file(op['remote_id'],new_name)
            rows=pan.list_files(parent);source=next((r for r in rows if str(r.get('fid'))==str(op['remote_id'])),None)
            if not source or str(source.get('n') or source.get('name'))!=new_name:raise AppError('RENAME_PENDING','改名结果待确认，请重试核对',409)
        elif current!=new_name:raise AppError('RENAME_SOURCE_CHANGED','原文件名已变化，已停止改名',409)
        with self.store.transaction() as db:
            db.execute('UPDATE transfer_files SET path=?,name=? WHERE id=? AND transfer_id=?',(new,new[len(task['task_path'])+1:],op['file_id'],task['id']))
            if self.workflow.layout:
                db.execute('UPDATE cloud_outputs SET new_path=?,name=? WHERE transfer_id=? AND file_id=? AND status=\'DONE\'',(new,posixpath.basename(new),task['id'],op['file_id']))
            db.execute("UPDATE rename_operations SET status='DONE',updated_at=? WHERE transfer_id=? AND file_id=? AND old_path=?",(time.time(),task['id'],op['file_id'],old))
        self.workflow.alist.list_files(posixpath.dirname(new))
        self.store.event(task['id'],'FILE_RENAMED','文件已改名')
    def tick(self):
        if self.store.setting('naming_rules_version')!='3':
            with self.store.transaction() as db:
                db.execute("""UPDATE transfer_naming SET status='PENDING',error=NULL WHERE auto_rename=1 AND status='REVIEW'
                    AND error IN ('部分文件集号未确认，请预览改名后核对','缺少已确认的 TMDB 集号')
                    AND transfer_id IN (SELECT id FROM transfers WHERE state='FILES_READY')
                    AND transfer_id NOT IN (SELECT transfer_id FROM cloud_layouts WHERE status='PUBLISHED')""")
                db.execute("INSERT INTO settings VALUES('naming_rules_version','3') ON CONFLICT(key) DO UPDATE SET value=excluded.value")
        rows=self.store.all("""SELECT n.* FROM transfer_naming n JOIN transfers t ON t.id=n.transfer_id WHERE n.auto_rename=1
            AND ((n.status='PENDING' AND (n.error IS NULL OR t.next_poll_at<=?))
                OR (n.status='REVIEW' AND n.error=? AND n.updated_at<?)) AND t.state='FILES_READY'
            ORDER BY CASE n.status WHEN 'PENDING' THEN 0 ELSE 1 END,n.updated_at LIMIT 5""",(time.time(),'合集缺少已标注的集数，请核对文件清单',time.time()-60))
        for row in rows:
            owner=self.store.one('SELECT u.* FROM users u JOIN transfer_owners o ON o.user_id=u.id WHERE o.transfer_id=? AND u.disabled=0 ORDER BY u.id LIMIT 1',(row['transfer_id'],))
            if not owner:continue
            try:
                if self.store.one('SELECT count(*) n FROM transfer_owners WHERE transfer_id=?',(row['transfer_id'],))['n']>1:raise AppError('SHARED_TASK','共享任务需管理员手动改名',409)
                with self.workflow.connection_lock:
                    self.reconcile(self.authorize(owner,row['transfer_id']))
                    plan=self.preview(owner,row['transfer_id'])
                    if plan['coverage']['missing']:raise AppError('BATCH_EPISODES_MISSING','合集缺少已标注的集数，请核对文件清单',409)
                    if any(p['reason'] not in {'附加内容','字幕未匹配视频'} for p in plan['skipped']):raise AppError('NAME_UNCONFIRMED','部分文件集号未确认，请预览改名后核对',409)
                    if not plan['files']:
                        media=self.store.all('SELECT name FROM transfer_files WHERE transfer_id=?',(row['transfer_id'],))
                        if not any(posixpath.splitext(f['name'])[1].casefold() in MEDIA for f in media):raise AppError('NAME_UNCONFIRMED','未找到可改名的视频文件',409)
                    self.apply(owner,row['transfer_id'],plan['digest'])
                    with self.store.transaction() as db:
                        db.execute("UPDATE transfers SET error_code=NULL,error_message=NULL WHERE id=? AND error_code IN ('PAN115_RATE_LIMITED','UPSTREAM_UNAVAILABLE','RENAME_PENDING')",(row['transfer_id'],))
            except AppError as e:
                journaled=e.code in {'UPSTREAM_UNAVAILABLE','RENAME_PENDING'} and self.store.one(
                    "SELECT 1 AS pending FROM rename_operations WHERE transfer_id=? AND status!='DONE' LIMIT 1",(row['transfer_id'],))
                deferred=e.code=='PAN115_RATE_LIMITED' or bool(journaled)
                self.store.log('warning','naming','NAMING_DEFERRED' if deferred else 'NAMING_REVIEW',row['transfer_id'],code=e.code)
                self.workflow.update(row['transfer_id'],error_code=e.code,error_message=e.message,
                    **({'next_poll_at':time.time()+max(60,getattr(e,'retry_after',0))} if deferred else {}))
                with self.store.transaction() as db:
                    db.execute('UPDATE transfer_naming SET status=?,error=?,updated_at=? WHERE transfer_id=?',
                               ('PENDING' if deferred else 'REVIEW',e.message,time.time(),row['transfer_id']))
