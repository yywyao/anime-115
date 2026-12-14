"""Public-source cross references. Matching titles never establishes identity."""
import datetime
import hashlib
import http.client
import json
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

from .catalog_background import catalog_refresh_intervals,next_configured_due

BANGUMI_DATA='https://raw.githubusercontent.com/bangumi-data/bangumi-data/master/dist/data.json'
FRIBB='https://raw.githubusercontent.com/Fribb/anime-lists/master/anime-list-mini.json'
MANIFEST='https://github.com/open-ani/bangumi-tmdb/releases/latest/download/manifest.json'
EXTLINKS='https://raw.githubusercontent.com/Rhilip/BangumiExtLinker/main/data/anime_map.json'

class PublicRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,req,fp,code,msg,headers,url):
        parsed=urllib.parse.urlsplit(url)
        if parsed.scheme!='https' or parsed.hostname not in {'github.com','raw.githubusercontent.com','release-assets.githubusercontent.com','objects.githubusercontent.com'}:
            raise ValueError('Public feed redirect rejected')
        return super().redirect_request(req,fp,code,msg,headers,url)

class PublicFeeds:
    max_bytes=70*1024*1024

    def __init__(self,folder):
        self.folder=Path(folder);self.folder.mkdir(parents=True,exist_ok=True)
        self._local={}

    def cached(self,name,expected=None,validate=None):
        path=self.folder/name
        try:stamp=path.stat()
        except OSError:return None
        fingerprint=(stamp.st_mtime_ns,stamp.st_size)
        cached=self._local.get(name)
        if cached and fingerprint==cached[0]:digest,value=cached[1:]
        else:
            if stamp.st_size>self.max_bytes:return None
            try:
                raw=path.read_bytes();digest=hashlib.sha256(raw).hexdigest();value=json.loads(raw)
            except (OSError,ValueError):return None
            self._local[name]=fingerprint,digest,value
        if expected and digest!=expected:return None
        if validate:
            try:validate(value)
            except ValueError:return None
        return digest,value

    def get(self,name,url,expected=None,*,validate=None):
        path=self.folder/name
        cached=self.cached(name,expected,validate)
        if expected and cached:return cached[1]
        validators=path.with_suffix('.http.json')
        try:previous=json.loads(validators.read_bytes())
        except (OSError,ValueError):previous={}
        headers={'User-Agent':'Anime115/1.0 (public catalog sync)','Accept-Encoding':'gzip'}
        if cached and isinstance(previous,dict) and previous.get('url')==url and previous.get('sha256')==cached[0]:
            for key in ('ETag','Last-Modified'):
                value=previous.get(key)
                if isinstance(value,str) and len(value)<=512 and '\r' not in value and '\n' not in value:
                    headers['If-None-Match' if key=='ETag' else 'If-Modified-Since']=value
        opener=urllib.request.build_opener(PublicRedirect())
        request=urllib.request.Request(url,headers=headers)
        try:
            with opener.open(request,timeout=35) as response:
                raw=response.read(self.max_bytes+1)
                length=response.headers.get('Content-Length')
                encoding=response.headers.get('Content-Encoding','identity').strip().lower()
                metadata={key:response.headers.get(key) for key in ('ETag','Last-Modified')}
        except http.client.IncompleteRead as error:
            raise ValueError('Incomplete public feed') from error
        except urllib.error.HTTPError as error:
            error.close()
            if error.code==304 and cached and any(key in headers for key in ('If-None-Match','If-Modified-Since')):return cached[1]
            raise
        if len(raw)>self.max_bytes:raise ValueError('Public feed too large')
        if length is not None:
            try:expected_length=int(length)
            except (TypeError,ValueError):raise ValueError('Invalid public feed length')
            if expected_length<0 or len(raw)!=expected_length:raise ValueError('Incomplete public feed')
        if encoding=='gzip':
            try:
                decoder=zlib.decompressobj(16+zlib.MAX_WBITS)
                raw=decoder.decompress(raw,self.max_bytes+1)
                if len(raw)>self.max_bytes or decoder.unconsumed_tail:raise ValueError('Public feed too large')
                if not decoder.eof or decoder.unused_data:raise ValueError('Incomplete public feed gzip')
            except zlib.error as error:raise ValueError('Invalid public feed gzip') from error
        elif encoding not in ('','identity'):raise ValueError('Unsupported public feed encoding')
        digest=hashlib.sha256(raw).hexdigest()
        if expected and digest!=expected:raise ValueError('Public feed checksum mismatch')
        value=cached[1] if cached and cached[0]==digest else json.loads(raw)
        if validate and (not cached or cached[0]!=digest):validate(value)
        if not cached or cached[0]!=digest:
            temp=path.with_suffix('.tmp');temp.write_bytes(raw);temp.replace(path)
            stamp=path.stat();self._local[name]=((stamp.st_mtime_ns,stamp.st_size),digest,value)
        if not expected:
            metadata={key:value for key,value in metadata.items() if isinstance(value,str)}
            temp=validators.with_suffix('.tmp')
            temp.write_text(json.dumps({'url':url,'sha256':digest,**metadata}),encoding='utf-8');temp.replace(validators)
        return value

    @staticmethod
    def validate_manifest(value):
        from .public_episode_index import release_metadata
        files=value.get('files') if isinstance(value,dict) else None
        if (not isinstance(files,dict) or any(not isinstance(files.get(name),dict) for name in ('subjects.json','episodes.json'))
                or not isinstance(value.get('counts'),dict)):
            raise ValueError('Invalid public release manifest')
        release_metadata(value)
        sha=files['subjects.json'].get('sha256')
        if not isinstance(sha,str) or not re.fullmatch('[a-f0-9]{64}',sha):raise ValueError('Invalid public mapping checksum')

    @staticmethod
    def validate_subjects(value):
        if not isinstance(value,dict) or value.get('schemaVersion')!=1:
            raise ValueError('Invalid public mapping schema')
        PublicFeeds.validate_rows(value.get('subjects'))

    @staticmethod
    def validate_bangumi_data(value):
        PublicFeeds.validate_rows(value.get('items') if isinstance(value,dict) else None)

    @staticmethod
    def validate_rows(value):
        if not isinstance(value,list) or not value or any(not isinstance(row,dict) for row in value):
            raise ValueError('Invalid public index schema')

    def load(self):
        manifest=self.get('mapping-manifest.json',MANIFEST,validate=self.validate_manifest)
        subjects=self.load_subjects(manifest)
        bg=self.get('bgdata.json',BANGUMI_DATA,validate=self.validate_bangumi_data)
        fribb=self.get('fribb.json',FRIBB,validate=self.validate_rows)
        return bg,fribb,subjects,manifest

    def load_subjects(self,manifest):
        expected=manifest['files']['subjects.json']['sha256']
        return self.get('mapping-subjects.json','https://github.com/open-ani/bangumi-tmdb/releases/download/data-'
                        +manifest['sourceCommit']+'/subjects.json',expected,validate=self.validate_subjects)

    def load_episodes(self,manifest):
        from .public_episode_index import release_metadata
        metadata=release_metadata(manifest)
        return self.get('mapping-episodes.json','https://github.com/open-ani/bangumi-tmdb/releases/download/data-'
                        +metadata['source_commit']+'/episodes.json',metadata['episodes_sha256'])

    def load_extlinks(self):
        return self.get('bangumi-extlinks.json',EXTLINKS,validate=self.validate_rows)

    def preserve_subject_revision(self,release):
        commit=release['sourceCommit']
        manifest_name=f'mapping-manifest-{commit}.json'
        subjects_name=f'mapping-subjects-{commit}.json'
        expected=release['files']['subjects.json']['sha256']
        saved=self.cached(manifest_name,validate=self.validate_manifest)
        if saved and saved[1]['files']['subjects.json']['sha256']!=expected:
            raise ValueError('Public subject release identity changed')
        if not self.cached(subjects_name,expected,self.validate_subjects):
            source=self.folder/'mapping-subjects.json'
            if source.stat().st_size>self.max_bytes:
                raise ValueError('Public subject feed too large')
            raw=source.read_bytes()
            if len(raw)>self.max_bytes or hashlib.sha256(raw).hexdigest()!=expected:
                raise ValueError('Public subject checksum mismatch')
            self.validate_subjects(json.loads(raw))
            temp=self.folder/(subjects_name+'.tmp');temp.write_bytes(raw);temp.replace(self.folder/subjects_name)
        if not saved or saved[1]!=release:
            temp=self.folder/(manifest_name+'.tmp')
            temp.write_text(json.dumps(release),encoding='utf-8');temp.replace(self.folder/manifest_name)

    def active_subject_revision(self,active):
        if not active:return {},None
        commit=active['source_commit']
        saved=self.cached(f'mapping-manifest-{commit}.json',validate=self.validate_manifest)
        if not saved or not matches_episode_release(saved[1],active):return {},None
        release=saved[1]
        expected=release['files']['subjects.json']['sha256']
        return release,self.cached(f'mapping-subjects-{commit}.json',expected,self.validate_subjects)

    def prune_subject_revisions(self,active):
        if not active:return
        keep={active['source_commit'],active['previous_commit']}
        for path in self.folder.glob('mapping-*.json'):
            match=re.fullmatch(r'mapping-(?:manifest|subjects)-([a-f0-9]{40})\.json',path.name)
            if match and match[1] not in keep:
                path.unlink(missing_ok=True)
                self._local.pop(path.name,None)

    def refresh(self,catalog):
        """Revalidate sources independently; apply only changed catalogue rows."""
        sources={
            'bangumi-data':('bgdata.json',BANGUMI_DATA,self.validate_bangumi_data,{'items':[]}),
            'fribb':('fribb.json',FRIBB,self.validate_rows,[]),
            'extlinker':('bangumi-extlinks.json',EXTLINKS,self.validate_rows,[]),
        }
        store=catalog.store
        now=catalog.clock()
        ttl=catalog_refresh_intervals(store)['reference_hours']*3600
        self.complete_catalogue(catalog,ttl)
        status={row['key']:row for row in store.all("SELECT * FROM catalog_sync WHERE key LIKE 'feed:%' OR key='references'")}
        due=lambda key:next_configured_due(status.get(key),ttl)<=now
        source_keys=['feed:'+name for name in (*sources,'open-ani')]
        if catalog._references is not None and not any(due(key) for key in ['references',*source_keys]):return
        latest={};versions={};failed=False
        for name,(filename,url,validate,empty) in sources.items():
            if catalog._update_stop.is_set():return
            key='feed:'+name
            if due(key):
                try:self.get(filename,url,validate=validate)
                except (OSError,ValueError):catalog.sync_result(key,{'status':'retry'},3600,True,backoff=True)
                else:catalog.sync_result(key,{'status':'ready'},ttl)
            cache=self.cached(filename,validate=validate)
            if not cache:
                latest[name]=empty;failed=True
            else:
                versions[name],latest[name]=cache

        # Catalogue browsing must not wait for unrelated cross-reference feeds.
        # Reuse the same validated cache and normal update interval, no request.
        self.complete_catalogue(catalog,ttl)

        key='feed:open-ani'
        active=active_episode_release(store)
        selected,subjects=self.active_subject_revision(active)
        migration_failed=False
        if active and not subjects:
            # Preserve installations that predate per-revision subject files.
            legacy=self.cached('mapping-manifest.json',validate=self.validate_manifest)
            if legacy and matches_episode_release(legacy[1],active):
                expected=legacy[1]['files']['subjects.json']['sha256']
                subjects=self.cached('mapping-subjects.json',expected,self.validate_subjects)
                if subjects:
                    selected=legacy[1]
                    try:self.preserve_subject_revision(selected)
                    except (OSError,ValueError):migration_failed=True
        episode_stats={}
        if due(key) and not catalog._update_stop.is_set():
            try:
                if migration_failed:raise OSError('Could not retain the active public subjects')
                release=self.get('mapping-manifest.json',MANIFEST,validate=self.validate_manifest)
                from .public_episode_index import install_episode_index,release_metadata
                metadata=release_metadata(release)
                self.load_subjects(release)
                if not active or active['source_commit']!=metadata['source_commit']:
                    episodes=self.load_episodes(release)
                elif not matches_episode_release(release,active):
                    raise ValueError('Public release identity changed')
                else:episodes=None
                # The episode transaction activates a revision only after its
                # checksum-verified subject data can be reopened by commit.
                self.preserve_subject_revision(release)
                episode_stats=(install_episode_index(store,episodes,release) if episodes is not None
                               else {**metadata,'changed':False})
            except (OSError,ValueError):catalog.sync_result(key,{'status':'retry'},3600,True,backoff=True)
            else:
                catalog.sync_result(key,{'status':'ready','source_commit':release['sourceCommit']},ttl)
                active=active_episode_release(store)
                selected,subjects=self.active_subject_revision(active)
            try:self.prune_subject_revisions(active)
            except OSError:pass
        if subjects:versions['open-ani']=subjects[0]
        else:failed=True
        if catalog._update_stop.is_set():return
        previous=json.loads(status.get('references',{}).get('details','{}'))
        previous_versions=previous.get('source_versions',{})
        if not versions or any(name not in versions for name in previous_versions):
            if due('references'):catalog.sync_result('references',previous,3600,True,backoff=True)
            return
        changed=versions!=previous_versions or selected.get('sourceCommit')!=previous.get('source_commit')
        if catalog._references is None or changed:
            index=CrossReferences(latest['bangumi-data'],latest['fribb'],subjects[1] if subjects else {},latest['extlinker'])
            if changed or not previous_versions:
                previous=_apply_references(catalog,index,selected,episode_stats,len(latest['extlinker']))
            catalog._references=index
        current=store.all("SELECT failures FROM catalog_sync WHERE key LIKE 'feed:%'")
        failed=failed or any(row['failures'] for row in current)
        catalog.sync_result('references',{**previous,'source_versions':versions,'status':'retry' if failed else 'ready'},
                            3600 if failed else ttl,failed,backoff=True)

    def complete_catalogue(self,catalog,ttl=86400):
        from .public_catalogue import JOB,apply_public_catalogue
        cached=self.cached('bgdata.json',validate=self.validate_bangumi_data)
        if not cached:return
        version,feed=cached
        previous=catalog.store.one('SELECT details FROM catalog_sync WHERE key=?',(JOB,))
        try:details=json.loads(previous['details']) if previous else {}
        except (TypeError,ValueError):details={}
        if details.get('source_version')==version:return
        stats=apply_public_catalogue(catalog,feed,source_version=version)
        catalog.sync_result(JOB,{**stats,'status':'ready'},ttl)
        return stats

def active_episode_release(store):
    if not store.one("SELECT name FROM sqlite_master WHERE name='public_episode_index_state'"):return None
    return store.one('''SELECT r.*,s.previous_commit FROM public_episode_index_state s JOIN public_episode_releases r
                        ON r.source_commit=s.active_commit WHERE s.singleton=1''')

def matches_episode_release(release,active):
    from .public_episode_index import release_metadata
    metadata=release_metadata(release)
    return (metadata['source_commit']==active['source_commit'] and metadata['episodes_sha256']==active['episodes_sha256']
            and metadata['online_verified']==bool(active['online_verified']) and metadata['count']==active['episode_count'])

def identifier(value):
    return str(value) if str(value or '').isdigit() and int(value)>0 else ''

def valid_date(value):
    try:return datetime.date.fromisoformat(str(value)[:10]).isoformat()
    except ValueError:return ''

def target(kind,ident,season=None,episode=None):
    ident=identifier(ident)
    if kind not in {'tv','movie'} or not ident:return None
    if season is not None:
        try:season=int(season)
        except (ValueError,TypeError):return None
        if season<0:return None
    if episode is not None:
        if kind!='tv':return None
        try:episode=int(episode)
        except (ValueError,TypeError):return None
        # TMDB and TVDB episode numbers are positive.  Zero is reserved for
        # specials represented by a season, not a concrete episode scope.
        if episode<1 or season is None:return None
    value={'type':kind,'id':int(ident),'season':season if kind=='tv' else None}
    if episode is not None:value['episode']=episode
    return value

def unique_targets(values):
    return list({(v['type'],v['id'],v['season'],v.get('episode')):v for v in values if v}.values())

class CrossReferences:
    def __init__(self,bg,fribb,subjects,extlinks=()):
        self.links={};self.details={};self.conflicts=[];self.bg_records=[]
        def register(provider,ident,record):
            if identifier(ident):self.links.setdefault((provider,str(ident)),[]).append(record)
        for item in bg.get('items',[]):
            ids={};targets=[]
            for site in item.get('sites',[]):
                provider={'aniList':'anilist','mal':'mal','bangumi':'bangumi'}.get(site.get('site'))
                if provider and identifier(site.get('id')):ids[provider]=str(site['id'])
                if site.get('site')=='tmdb':
                    match=re.fullmatch(r'(tv|movie)/(\d+)(?:/season/(\d+))?',str(site.get('id','')))
                    if match:targets.append(target(*match.groups()))
            aliases=[item.get('title','')]
            for v in (item.get('titleTranslate') or {}).values():aliases.extend(v if isinstance(v,list) else [v])
            record={'ids':ids,'aliases':aliases,'targets':unique_targets(targets),'date':item.get('begin') or '', 'source':'bangumi-data'}
            hans=(item.get('titleTranslate') or {}).get('zh-Hans') or []
            hans=hans if isinstance(hans,list) else [hans]
            record['title']=next(iter(hans),item.get('title',''))
            record['title_zh_cn']=next(iter(hans)) if len(set(hans))==1 else ''
            self.bg_records.append(record)
            for p,ident in ids.items():register(p,ident,record)
        for row in fribb:
            ids={p:identifier(row.get(k)) for p,k in [('anilist','anilist_id'),('mal','mal_id'),('tvdb','tvdb_id')]};ids={p:v for p,v in ids.items() if v}
            t=row.get('themoviedb_id') or {};values=[]
            if isinstance(t,dict):
                if t.get('tv'):values.append(target('tv',t['tv'],(row.get('season') or {}).get('tmdb')))
                movies=t.get('movie') or []
                for ident in movies if isinstance(movies,list) else [movies]:values.append(target('movie',ident))
            record={'ids':ids,'aliases':[],'targets':unique_targets(values),'source':'Fribb/anime-lists'}
            # TVDB is carried only when it belongs to the same exact mapping
            # record as the TMDB target. It is never inferred from a title.
            tvdb_season=(row.get('season') or {}).get('tvdb')
            try:tvdb_season=int(tvdb_season) if tvdb_season is not None else None
            except (TypeError,ValueError):tvdb_season=None
            record['tvdb_season']=tvdb_season
            for p,ident in ids.items():register(p,ident,record)
        for row in subjects.get('subjects',[]):
            bid=identifier(row.get('bangumiId'));values=[];episode_only=[];ranged=[]
            for t in row.get('targets',[]):
                # Episode-only specials cannot replace a subject's main season.
                if t.get('episode') is None:
                    value=target(t.get('type'),t.get('id'),t.get('season'))
                    if value:values.append(value)
                else:
                    end=t.get('episodeEnd')
                    if isinstance(end,int) and end>int(t.get('episode') or 0):
                        value=target(t.get('type'),t.get('id'),t.get('season'))
                        if value:ranged.append({**value,'episode_start':int(t['episode']),'episode_end':end})
                    else:
                        value=target(t.get('type'),t.get('id'),t.get('season'),t.get('episode'))
                        if value:episode_only.append(value)
            chosen=values or ranged or episode_only
            record={'ids':{'bangumi':bid},'aliases':[],'targets':unique_targets(chosen),
                    'episode_scope':not values and not ranged and bool(episode_only),
                    'episode_ranges':ranged,'source':'open-ani/bangumi-tmdb'}
            if bid:register('bangumi',bid,record)
        for row in extlinks:
            if not isinstance(row,dict):continue
            ids={provider:identifier(row.get(key)) for provider,key in (
                ('bangumi','bgm_id'),('anilist','anilist_id'),('mal','mal_id'),('tvdb','tvdb_id'))}
            ids={provider:value for provider,value in ids.items() if value}
            if 'bangumi' not in ids:continue
            match=re.fullmatch(r'(tv|movie)/(\d+)(?:/season/(\d+)(?:/episode/(\d+))?)?',str(row.get('tmdb_id') or ''))
            candidate=target(*match.groups()) if match else None
            record={'ids':ids,'aliases':[],'targets':[candidate] if candidate else [],
                    'source':'Rhilip/BangumiExtLinker'}
            for provider,value in ids.items():register(provider,value,record)
    def enrich(self,work):
        out=dict(work);ids={str(k).lower():str(v) for k,v in (work.get('provider_ids') or {}).items() if v}
        rows=[];visited=set()
        # Iterate links until no new explicit source id is discovered.
        for _ in range(3):
            proposed={}
            for pair in list(ids.items()):
                if pair in visited:continue
                visited.add(pair)
                for record in self.links.get(pair,[]):
                    # Reject a bridge that contradicts another known subject id.
                    if any(ids.get(p) and ids[p]!=ident for p,ident in record['ids'].items()):continue
                    rows.append(record)
                    for p,ident in record['ids'].items():proposed.setdefault(p,set()).add(ident)
            for p,values in proposed.items():
                if len(values)==1:ids.setdefault(p,next(iter(values)))
        original=re.fullmatch(r'catalog~(\d+)',str(work.get('id','')))
        corrected=bool(original and ids.get('anilist') and original[1]!=ids['anilist'])
        aliases=list(work.get('aliases') or []) if isinstance(work.get('aliases'),list) and not corrected else []
        for row in rows:aliases.extend(a for a in row['aliases'] if a)
        out['aliases']=list(dict.fromkeys(aliases))[:80];out['provider_ids']=ids
        hans={row.get('title_zh_cn') for row in rows if row.get('title_zh_cn')}
        if len(hans)==1:out['title_zh_cn']=next(iter(hans))
        if corrected:
            originals={r['aliases'][0] for r in rows if r['source']=='bangumi-data' and r['aliases']}
            if len(originals)==1:out['title_original']=next(iter(originals))
            out['identity_adjusted']=True
            out['ratings']={p:v for p,v in (out.get('ratings') or {}).items() if str((out.get('rating_details') or {}).get(p,{}).get('provider_id') or '')==str(ids.get(p) or '') and ids.get(p)}
        dates={valid_date(row.get('date')) for row in rows if valid_date(row.get('date'))}
        if len(dates)==1 and (not work.get('year') or corrected):
            date=next(iter(dates));out['air_date']=date;out['year']=int(date[:4]);out['release_season']=['冬','春','夏','秋'][(int(date[5:7])-1)//3]
        candidates=[]
        for row in rows:
            for t in row['targets']:candidates.append({**t,'source':row['source']})
        # A multi-film subject is not the first film in its collection.
        compound=[r for r in rows if r['source']=='open-ani/bangumi-tmdb' and len({(t['type'],t['id']) for t in r['targets']})>1]
        if compound:
            had_existing=bool(work.get('tmdb_id') or ids.get('tmdb'))
            out['tmdb_targets']=unique_targets(compound[0]['targets']);out['tmdb_mapping']={'status':'multiple_works','sources':['open-ani/bangumi-tmdb']}
            if had_existing:out['tmdb_link_conflict']=True
            else:out.pop('tmdb_link_conflict',None)
            out.pop('tmdb_season',None);return out
        types={(c['type'],c['id']) for c in candidates}
        if len(types)>1:
            votes={pair:{c['source'] for c in candidates if (c['type'],c['id'])==pair} for pair in types}
            agreed=[pair for pair,sources in votes.items() if len(sources)>=2]
            if len(agreed)==1:
                chosen=agreed[0];candidates=[c for c in candidates if (c['type'],c['id'])==chosen];types={chosen}
                out['tmdb_link_resolution']='cross_source_agreement'
        if len(types)==1:
            kind,ident=next(iter(types));existing=work.get('tmdb_id') or ids.get('tmdb')
            prior_mapping=work.get('tmdb_mapping') or {}
            prior_kind=prior_mapping.get('type') or ('movie' if work.get('media_type')=='movie' else 'tv' if work.get('media_type') in {'tv','series'} else None)
            if prior_kind=='series':prior_kind='tv'
            if existing and str(existing)!=str(ident):
                out['tmdb_link_conflict']=True;out.pop('tmdb_season',None);return out
            if existing and prior_kind and prior_kind!=kind:
                out['tmdb_link_conflict']=True;out.pop('tmdb_season',None);return out
            seasons={c['season'] for c in candidates if c['season'] is not None}
            ranges=[r for row in rows for r in (row.get('episode_ranges') or [])
                    if r.get('type')==kind and str(r.get('id'))==str(ident)]
            if len(seasons)>1 and len({r.get('season') for r in ranges if r.get('season') is not None})==1:
                seasons={ranges[0]['season']}
            season_level=any(c.get('episode') is None for c in candidates)
            episode_values={(c['type'],c['id'],c.get('season'),c.get('episode')) for c in candidates if c.get('episode') is not None}
            out.pop('tmdb_link_conflict',None)
            out['tmdb_id']=ident;out['provider_ids']={**ids,'tmdb':str(ident)}
            out['media_type']='movie' if kind=='movie' else 'series'
            out['tmdb_mapping']={'type':kind,'id':ident,'season':next(iter(seasons)) if len(seasons)==1 else None,'sources':sorted({c['source'] for c in candidates}),'status':'season_ambiguous' if len(seasons)>1 else 'work_only' if not seasons and kind=='tv' else 'linked'}
            if len(ranges)==1 and len(seasons)==1:
                out['tmdb_mapping']['episode_start']=ranges[0]['episode_start']
                out['tmdb_mapping']['episode_end']=ranges[0]['episode_end']
            if episode_values and not season_level:
                out['tmdb_mapping']['status']='episode_scope'
                if kind=='tv' and len(seasons)==1 and len(episode_values)==1:
                    episode_kind,episode_id,episode_season,episode=next(iter(episode_values))
                    if episode_kind==kind and episode_id==ident and episode_season==next(iter(seasons)):
                        out['tmdb_mapping']['episode']=episode
            if len(seasons)==1 and out['tmdb_mapping']['status'] in {'linked','episode_scope'}:out['tmdb_season']=next(iter(seasons))
            else:out.pop('tmdb_season',None)
            # A TVDB season is a separate namespace. Keep it only when the
            # exact crosswalk record gives one unambiguous value.
            tvdb_values={r.get('tvdb_season') for r in rows
                         if r.get('ids',{}).get('tvdb') and r.get('ids',{}).get('tvdb')==ids.get('tvdb')
                         and any(t.get('type')==kind and str(t.get('id'))==str(ident) for t in r.get('targets',[]))
                         and r.get('tvdb_season') is not None}
            if kind=='tv' and ids.get('tvdb') and len(tvdb_values)==1 and out['tmdb_mapping']['status'] in {'linked','episode_scope'}:
                out['tvdb_season']=next(iter(tvdb_values))
                out['tvdb_mapping']={'source':'Fribb/anime-lists','id':str(ids['tvdb']),
                                     'season':out['tvdb_season'],'tmdb_id':ident,
                                     'tmdb_season':out.get('tmdb_season')}
            else:
                out.pop('tvdb_season',None)
                if (out.get('tvdb_mapping') or {}).get('source')=='Fribb/anime-lists':out.pop('tvdb_mapping',None)
        elif len(types)>1:
            out['tmdb_link_conflict']=True;out.pop('tmdb_season',None)
        return out

    def missing_works(self,works,first=2012,last=None):
        known={(p,str(v)) for w in works for p,v in (w.get('provider_ids') or {}).items()}
        result=[];last=last or time.gmtime().tm_year+1
        for row in self.bg_records:
            date=valid_date(row.get('date'))
            if not date or not first<=int(date[:4])<=last:continue
            if not row['ids'] or any((p,v) in known for p,v in row['ids'].items()):continue
            p,ident=next(iter(row['ids'].items()));wid='public:'+p+':'+ident
            work={'id':wid,'canonical_id':wid,'title':row['title'],'title_original':row['aliases'][0],'aliases':row['aliases'],'provider_ids':row['ids'],'year':int(date[:4]),'air_date':date[:10],'release_season':['冬','春','夏','秋'][(int(date[5:7])-1)//3]}
            result.append(self.enrich(work));known.update(row['ids'].items())
        return result

def update_cross_references(catalog,feeds):
    if isinstance(feeds,PublicFeeds):return feeds.refresh(catalog)
    bg,fribb,subjects,manifest=feeds.load()
    try:extlinks=feeds.load_extlinks() if hasattr(feeds,'load_extlinks') else []
    except (OSError,ValueError):extlinks=[]
    if not isinstance(extlinks,list):extlinks=[]
    index=CrossReferences(bg,fribb,subjects,extlinks)
    from .public_episode_index import install_episode_index
    episodes=feeds.load_episodes(manifest)
    episode_stats=install_episode_index(catalog.store,episodes,manifest)
    stats=_apply_references(catalog,index,manifest,episode_stats,len(extlinks))
    catalog._references=index
    catalog.sync_result('references',stats,86400)
    return stats


def _apply_references(catalog,index,manifest,episode_stats,extlink_count):
    works=catalog.all_works()
    updated=[index.enrich(work) for work in works]
    new=index.missing_works(updated)
    changed=[after for before,after in zip(works,updated) if before!=after]
    if changed or new:catalog.save_works(changed+new)
    updated.extend(new)
    stats={'works':len(updated),'changed_works':len(changed)+len(new),'tmdb_before':sum(bool(w.get('tmdb_id')) for w in works),
           'tmdb_after':sum(bool(w.get('tmdb_id')) for w in updated),'conflicts':sum(bool(w.get('tmdb_link_conflict')) for w in updated),
           'source_commit':manifest.get('sourceCommit'),'updated_at':time.time(),'extlink_rows':extlink_count}
    if episode_stats:stats['episode_index']={key:episode_stats[key] for key in ('source_commit','count','online_verified','changed')}
    return stats
