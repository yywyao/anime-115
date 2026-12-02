import datetime
import contextlib
import html
import hashlib
from itertools import islice
import json
from pathlib import Path
import re
import sqlite3
import threading
import time
import urllib.parse
from zoneinfo import ZoneInfo

from .errors import AppError,ProviderError
from .http_client import HTTP
from . import mikan_parser as parser
from .torrent import torrent_magnet
from .metadata import Metadata
from .planning_cache import PlanningCache
from .artwork_cache import ArtworkCache
from .presentation import chinese, without_first_season
from .public_presentation import PublicOverview
from .public_episode_index import episode_mappings as public_episode_mappings
from . import search as fuzzy
from .releases import parse as parse_release
from .episode_mapping import can_join as can_join_episode, mapping_record as episode_mapping_record, normalize as normalize_episode


class Catalog:
    def __init__(self,store,config,http=None,metadata=None):
        self.store,self.config,self.http=store,config,http or HTTP(timeout=4)
        self.seed=config.root/'seed'/'catalog.sqlite'
        self.metadata=metadata or Metadata(store)
        self.public_overview=PublicOverview(store,http)
        self._lock=threading.RLock();self._inflight={};self._fail_until={};self._closed=False
        self._subject_backlog={}
        self._search_index=None;self._updater=None;self._update_stop=threading.Event();self._references=None
        self._public_tmdb=None;self._public_bangumi=None;self._original_titles={};self._live_titles=None
        self._public_logos=None;self._public_season_posters=None
        self._logo_scopes=None;self._logo_seasons={};self._seed_logo_seasons=None
        self._home_names=None;self._home_posters=None
        self._artwork_cache=None
        self._release_cache=PlanningCache(limit=48)
        self._release_slots=threading.BoundedSemaphore(3)
        self._presentation_updater=None
        self._presentation_archive_cursor=0
        self.reconcile_public_seed()

    def reconcile_public_seed(self):
        if not self.seed.is_file():return
        with self.seed.open('rb') as source:version=hashlib.file_digest(source,'sha256').hexdigest()
        if self.store.setting('public_seed_version')==version:return
        ids=[r['id'] for r in self.seed_query('SELECT id FROM works')]
        with self.store.transaction() as db:
            # Only replace derived public rows now supplied by the newer seed.
            # Private accounts/tasks/favorites and runtime-only works are untouched.
            for start in range(0,len(ids),800):
                chunk=ids[start:start+800]
                db.execute('DELETE FROM catalog_works WHERE id IN ('+','.join('?' for _ in chunk)+')',chunk)
            db.execute('INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',('public_seed_version',version))

    def close(self):
        self._closed=True;self._update_stop.set()
        if self._updater:self._updater.join(timeout=40)
        if self._presentation_updater:self._presentation_updater.join(timeout=9)
        with self._lock:
            self._subject_backlog.clear()
            threads=list(self._inflight.values())
        for thread in threads:thread.join(timeout=9)
        if self._artwork_cache is not None:self._artwork_cache.close()

    def background(self,key,callback):
        with self._lock:
            if self._closed or key in self._inflight or len(self._inflight)>=4 or self._fail_until.get(key,0)>time.time():return False
            def run():
                try:callback()
                except Exception:
                    with self._lock:self._fail_until[key]=time.time()+30
                finally:
                    with self._lock:
                        self._inflight.pop(key,None)
                        while not self._closed and self._subject_backlog:
                            next_key=next(iter(self._subject_backlog))
                            if self.background(next_key,self._subject_backlog.pop(next_key)):break
            thread=threading.Thread(target=run,name='catalog-refresh',daemon=True)
            self._inflight[key]=thread;thread.start();return True

    def pending_refresh(self,key,callback,*,queue_subject=False):
        with self._lock:
            if key in self._subject_backlog or self.background(key,callback) or key in self._inflight:return True
            busy=not self._closed and len(self._inflight)>=4 and self._fail_until.get(key,0)<=time.time()
            if not busy or not queue_subject:return busy
            if len(self._subject_backlog)>=64:return False
            self._subject_backlog[key]=callback
            return True

    def seed_query(self,sql,args=()):
        if not self.seed.exists():return []
        with contextlib.closing(sqlite3.connect('file:'+str(self.seed.resolve()).replace('\\','/')+'?mode=ro&immutable=1',uri=True)) as c:
            c.row_factory=sqlite3.Row
            try:return [dict(r) for r in c.execute(sql,args)]
            except sqlite3.OperationalError:return []

    def fetch(self,path,ttl=300,*,binary=False):
        if not path.startswith('/') or path.startswith('//'):raise AppError('INVALID_SOURCE','资源来源不正确')
        key='mikan:'+path
        if not binary:
            cached=self.store.cache_get(key)
            if cached is not None:return cached
        data=self.http.bytes('GET',self.config.mikan_url+path,limit=4*1024*1024,headers={'Accept':'*/*'})
        if binary:return data
        page=data.decode('utf-8','replace')
        if not self._closed:self.store.cache_set(key,page,ttl)
        return page

    @staticmethod
    def current():
        now=datetime.datetime.now(ZoneInfo('Asia/Tokyo'))
        return {'year':now.year,'season':['冬','春','夏','秋'][(now.month-1)//3]}

    def seed_rows(self,where='',args=(),limit=1000):
        rows=self.store.all('SELECT id,payload,year,season,weekday FROM catalog_works '+where+' LIMIT ?',(*args,limit))
        if self.seed.exists():rows+=self.seed_query('SELECT id,payload,year,season,weekday FROM works '+where+' LIMIT ?',(*args,limit))
        result={}
        for row in rows:
            value=json.loads(row['payload']);value.setdefault('id',row['id'])
            if row['season']:value.setdefault('release_season',row['season'])
            if row['year']:value.setdefault('year',row['year'])
            result.setdefault(row['id'],value)
        return list(result.values())[:limit]

    def all_works(self):return self.seed_rows(limit=100000)

    def save_works(self,works):
        with self.store.transaction() as db:
            for work in works:
                bid=str(work.get('mikan_id') or work.get('mikanBangumiId') or
                        ('' if str(work.get('id') or '').startswith('public:bangumi:') else work.get('bangumiId')) or '')
                ident=str(work.get('id') or work.get('canonical_id') or ('mikan:'+bid if bid else ''))
                if not ident:continue
                value={**work,'id':ident,'canonical_id':work.get('canonical_id') or ident}
                value=self.apply_metadata_override(value)
                value.pop('subgroups',None);value.pop('subgroupsCount',None)
                db.execute('INSERT INTO catalog_works VALUES(?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET mikan_id=excluded.mikan_id,title=excluded.title,year=excluded.year,season=excluded.season,weekday=excluded.weekday,payload=excluded.payload,updated_at=excluded.updated_at',
                    (ident,bid,value.get('title') or '',value.get('year'),value.get('release_season'),value.get('air_weekday'),json.dumps(value,ensure_ascii=False),time.time()))
        with self._lock:self._search_index=None;self._logo_seasons={}

    def sync_result(self,key,details,ttl,failed=False):
        old=self.store.one('SELECT * FROM catalog_sync WHERE key=?',(key,)) or {}
        now=time.time();failures=int(old.get('failures',0))+1 if failed else 0
        with self.store.transaction() as db:
            db.execute('INSERT INTO catalog_sync VALUES(?,?,?,?,?) ON CONFLICT(key) DO UPDATE SET last_success=excluded.last_success,next_due=excluded.next_due,failures=excluded.failures,details=excluded.details',
                (key,old.get('last_success',0) if failed else now,now+ttl,failures,json.dumps(details,ensure_ascii=False)))

    def start_updates(self):
        if not getattr(self.config,'catalog_auto_update',False) or self._updater:return
        self.start_presentation_updates()
        from .catalog_sync import PublicFeeds,update_cross_references
        def run():
            while not self._update_stop.is_set():
                refs=self.store.one('SELECT * FROM catalog_sync WHERE key=?',('references',))
                if not refs or refs['next_due']<=time.time():
                    try:update_cross_references(self,PublicFeeds(self.config.data/'public-feeds'))
                    except Exception:self.sync_result('references',{'status':'retry'},3600,True)
                self.update_next_quarter()
                self.complete_pending_details()
                self._update_stop.wait(60)
        self._updater=threading.Thread(target=run,name='catalog-updates',daemon=True);self._updater.start()

    def start_presentation_updates(self):
        if self._presentation_updater:return
        def run():
            while not self._update_stop.is_set():
                try:self.update_presentation_batch()
                except (AppError,sqlite3.Error):pass
                self._update_stop.wait(45)
        self._presentation_updater=threading.Thread(target=run,name='catalog-presentation',daemon=True)
        self._presentation_updater.start()

    def update_presentation_batch(self,limit=4):
        """Warm release material without requiring a visit to each detail page."""
        if self._closed:return 0
        now=time.time()
        current=self.current()
        quarters=('冬','春','夏','秋')
        current_order=current['year']*4+quarters.index(current['season'])
        def priority(work):
            year=work.get('year')
            season=work.get('release_season')
            order=(int(year)*4+quarters.index(season)) if str(year).isdigit() and season in quarters else 0
            return (0 if order in (current_order,current_order+1) else 1,-order)
        fresh={row['key'] for row in self.store.all(
            "SELECT key FROM catalog_cache WHERE expires_at>? AND (key LIKE 'tmdb:%' OR (key LIKE 'bangumi:%' AND payload<>'\"\"'))",(now,))}
        tmdb=self.metadata.status()['tmdb_configured']
        ordered=sorted(self.all_works(),key=priority)
        recent=[work for work in ordered if priority(work)[0]==0]
        archive=[work for work in ordered if priority(work)[0]==1]
        cursor=self._presentation_archive_cursor%len(archive) if archive else 0
        rotated=archive[cursor:]+archive[:cursor]
        posters=[]
        selected=0
        recent_selected=0
        for index,work in enumerate(recent+rotated):
            if self._closed or selected>=limit:break
            is_recent=index<len(recent)
            if archive and is_recent and recent_selected>=(limit+1)//2:continue
            if not is_recent:self._presentation_archive_cursor=(cursor+index-len(recent)+1)%len(archive)
            identity=self.tmdb_artwork_identity(work) if tmdb else None
            scope=self.tmdb_scope(work) if tmdb else None
            bid=self.public_overview.valid_id((work.get('provider_ids') or {}).get('bangumi'))
            work_overview=self.local_overview(work)
            known_posters={url for url in (work.get('mikan_poster_url'),work.get('poster_url') or work.get('image')) if url}
            want_poster=len(known_posters)<2
            queue_public=bid and (not work_overview or want_poster) and self.public_overview.retry_key(bid) not in fresh
            if queue_public:
                queue_public=((not work_overview and self.public_overview.cache_key(bid) not in fresh)
                              or (want_poster and self.public_overview.poster_key(bid) not in fresh))
            queue_title=scope and self.tmdb_cache_key('tmdb:v3',scope) not in fresh
            queue_art=identity and self.tmdb_cache_key('tmdb:artwork:v1',identity) not in fresh
            queue_poster=scope and self.tmdb_cache_key('tmdb:poster-ja:v1',scope[:3]) not in fresh
            if not (queue_public or queue_title or queue_art or queue_poster):continue
            selected+=1
            if is_recent:recent_selected+=1
            if queue_art:self.queue_tmdb_artwork(identity)
            if queue_title:self.queue_tmdb_title(scope)
            if queue_public:self.queue_public_presentation(bid,need_overview=not work_overview,need_poster=want_poster)
            if queue_poster:posters.append(work)
        if posters:self.refresh_home_posters(posters,'background','all')
        return selected

    def complete_pending_details(self,limit=5):
        rows=self.store.all("SELECT mikan_id,payload FROM catalog_works WHERE mikan_id!='' AND (json_extract(payload,'$.provider_ids.bangumi') IS NULL OR json_extract(payload,'$.provider_ids.bangumi')='') ORDER BY updated_at DESC")
        checked=0
        for row in rows:
            if self._update_stop.is_set() or checked>=limit:break
            bid=str(row['mikan_id'])
            if not bid.isdigit():continue
            work=json.loads(row['payload']);key='detail:'+bid
            prior=self.store.one('SELECT * FROM catalog_sync WHERE key=?',(key,))
            if prior and prior['next_due']>time.time():continue
            checked+=1
            try:
                detail=self.mikan_detail(bid);value={**work,**detail,'id':work['id'],'canonical_id':work.get('canonical_id') or work['id']}
                if self._references:value=self._references.enrich(value)
                self.save_works([value]);self.sync_result(key,{'status':'updated'},86400)
            except Exception:self.sync_result(key,{'status':'retry'},3600,True)
        return checked

    def update_next_quarter(self):
        current=self.current();seasons=['冬','春','夏','秋'];pos=seasons.index(current['season'])
        first=(current['year'],current['season']);upcoming=(current['year']+(pos==3),seasons[(pos+1)%4])
        quarters=[first,upcoming]+[(y,s) for y in range(current['year'],2011,-1) for s in reversed(seasons)
                                   if (y,s) not in {first,upcoming}]
        for year,season in quarters:
            if self._update_stop.is_set():return None
            key=f'quarter:{year}:{season}';row=self.store.one('SELECT * FROM catalog_sync WHERE key=?',(key,))
            if row and row['next_due']>time.time():continue
            try:
                data=self.load_schedule(year,season);self.store.cache_set(f'schedule:v2:{year}:{season}',data,3600 if (year,season) in {first,upcoming} else 86400)
                self.sync_result(key,{'works':len(data['bangumis'])},3600 if (year,season) in {first,upcoming} else 7*86400)
            except Exception:self.sync_result(key,{'status':'retry'},3600,True)
            return year,season

    @staticmethod
    def _metadata_provider_ids(value):
        """Validate provider IDs without accepting names or fuzzy lookups."""
        if not isinstance(value,dict):value={}
        result={}
        for name in ('bangumi','tmdb','mal','anilist'):
            item=value.get(name)
            if item in (None,''):continue
            text=str(item)
            if text.isdigit() and 0<int(text):result[name]=text
        return result

    def metadata_override(self,work_id):
        row=self.store.one('SELECT payload FROM catalog_metadata_overrides WHERE work_id=?',(str(work_id),))
        if not row:return {}
        try:value=json.loads(row['payload'])
        except (TypeError,ValueError):return {}
        return value if isinstance(value,dict) else {}

    def apply_metadata_override(self,work):
        """Apply only explicitly saved IDs after seed/live data is loaded."""
        if not isinstance(work,dict):return work
        override=self.metadata_override(work.get('id') or work.get('canonical_id'))
        if not override:return work
        result=dict(work)
        previous=work.get('provider_ids') or {}
        ids={**previous,**self._metadata_provider_ids(override.get('provider_ids'))}
        if ids:result['provider_ids']=ids
        mapping=override.get('tmdb_mapping')
        changed={provider for provider in ('tmdb','bangumi','mal') if str(previous.get(provider) or '')!=str(ids.get(provider) or '')}
        if isinstance(mapping,dict) and mapping.get('id'):
            result.update(tmdb_mapping=dict(mapping),tmdb_id=mapping['id'],
                tmdb_season=mapping.get('season'),media_type='movie' if mapping.get('type')=='movie' else 'series')
            result.pop('tmdb_link_conflict',None)
            if self.tmdb_scope(result)!=self.tmdb_scope(work):
                changed.add('tmdb')
                for field in ('episodes','seasons','poster_url','image','portrait_url','backdrop_url','logo_url','detail_artwork',
                              'credits','production_companies','recommendations','series_title','seriesTitle','tmdbTitle'):
                    result.pop(field,None)
        if 'bangumi' in changed:
            for field in ('characters','relations','overviewZh','overview_zh','overview'):
                result.pop(field,None)
        for field in ('ratings','rating_details'):
            if changed and isinstance(result.get(field),dict):
                result[field]={key:value for key,value in result[field].items() if key not in changed}
        return result

    def metadata_mapping(self,ident):
        """Return an admin-safe mapping view; no credentials or fuzzy matches."""
        work=self.local_work(ident)
        if not work:raise AppError('WORK_NOT_FOUND','作品不在当前目录中',404)
        work=self.apply_metadata_override(work)
        ids=self._metadata_provider_ids(work.get('provider_ids'))
        override=self.metadata_override(work.get('id'))
        rows=self.store.all('''SELECT bangumi_subject_id,bangumi_episode_id,bangumi_episode_number,
            tmdb_id,tmdb_season_number,tmdb_episode_number,source,confidence,manual,updated_at
            FROM episode_mappings WHERE work_id=? ORDER BY tmdb_season_number,tmdb_episode_number''',(work.get('id'),))
        return {'work_id':work.get('id'),'provider_ids':ids,
                'tmdb_mapping':work.get('tmdb_mapping') or {},'override':override,
                'episodes':rows,'provenance':override.get('provenance') or 'catalog'}

    def update_metadata_mapping(self,ident,payload):
        """Save an exact admin correction for later refreshes to preserve.

        The caller must perform the admin/CSRF check.  This method validates
        IDs and episode coordinates but never searches providers by title.
        """
        if not isinstance(payload,dict) or set(payload)-{'provider_ids','tmdb_mapping','episodes'}:
            raise AppError('INVALID_METADATA_MAPPING','映射格式无效')
        work=self.local_work(ident)
        if not work:raise AppError('WORK_NOT_FOUND','作品不在当前目录中',404)
        work=self.apply_metadata_override(work)
        current=self.metadata_override(work['id'])
        incoming=payload.get('provider_ids',{})
        updates=self._metadata_provider_ids(incoming)
        if not isinstance(incoming,dict) or set(incoming)!=set(updates):
            raise AppError('INVALID_METADATA_MAPPING','作品 ID 无效')
        ids={**self._metadata_provider_ids(work.get('provider_ids')),**updates}
        if 'tmdb' not in ids and self._positive_int(work.get('tmdb_id')):ids['tmdb']=str(work['tmdb_id'])
        mapping=payload.get('tmdb_mapping')
        if mapping is not None:
            if not isinstance(mapping,dict) or set(mapping)-{'type','id','season','episode','status'}:
                raise AppError('INVALID_METADATA_MAPPING','TMDB 映射格式无效')
            mapping=dict(mapping)
            if mapping.get('type') not in {'tv','movie'} or str(mapping.get('id'))!=ids.get('tmdb'):
                raise AppError('INVALID_METADATA_MAPPING','TMDB 作品 ID 不一致')
            season=mapping.get('season')
            episode=mapping.get('episode')
            if mapping['type']=='tv' and (type(season) is not int or not 0<=season<=10000):
                raise AppError('INVALID_METADATA_MAPPING','请填写有效的 TMDB 季号')
            if episode is not None and (mapping['type']!='tv' or type(episode) is not int or not 1<=episode<=9999):
                raise AppError('INVALID_METADATA_MAPPING','TMDB 集号无效')
            mapping={'type':mapping['type'],'id':int(ids['tmdb']),'status':'episode_scope' if episode is not None else 'linked'}
            if season is not None and mapping['type']=='tv':mapping['season']=season
            if episode is not None:mapping['episode']=episode
        elif 'tmdb' in updates and str(work.get('tmdb_id') or (work.get('provider_ids') or {}).get('tmdb'))!=updates['tmdb']:
            raise AppError('INVALID_METADATA_MAPPING','请同时填写 TMDB 类型和季号')
        override={'provider_ids':{**self._metadata_provider_ids(current.get('provider_ids')),**updates},
            'tmdb_mapping':mapping if mapping is not None else current.get('tmdb_mapping'),
            'provenance':'manual','updated_at':time.time()}
        episodes=payload.get('episodes',[])
        if not isinstance(episodes,list) or len(episodes)>100:raise AppError('INVALID_METADATA_MAPPING','剧集映射格式无效')
        source_seen=set();target_seen=set()
        with self.store.transaction() as db:
            db.execute('''INSERT INTO catalog_metadata_overrides(work_id,payload,provenance,updated_at)
                VALUES(?,?,?,?) ON CONFLICT(work_id) DO UPDATE SET payload=excluded.payload,
                provenance=excluded.provenance,updated_at=excluded.updated_at''',
                (work.get('id'),json.dumps(override,ensure_ascii=False),'manual',override['updated_at']))
            for item in episodes:
                if not isinstance(item,dict):raise AppError('INVALID_METADATA_MAPPING','剧集映射格式无效')
                bnum=self._positive_int(item.get('bangumi_episode_number'))
                tnum=self._positive_int(item.get('tmdb_episode_number'))
                tseason=self._positive_int(item.get('tmdb_season_number'))
                # Season zero is valid for specials; episode numbers are not.
                if item.get('tmdb_season_number')==0:tseason=0
                if not bnum or not tnum or tseason is None or max(bnum,tnum,tseason)>9999:
                    raise AppError('INVALID_METADATA_MAPPING','剧集映射格式无效')
                b_id=str(item.get('bangumi_episode_id') or '')
                t_id=str(item.get('tmdb_id') or ids.get('tmdb') or '')
                if not re.fullmatch(r'[1-9]\d{0,12}',b_id) or not ids.get('bangumi'):
                    raise AppError('INVALID_METADATA_MAPPING','请填写 Bangumi 作品和剧集 ID')
                if t_id!=ids.get('tmdb'):raise AppError('INVALID_METADATA_MAPPING','TMDB 作品 ID 不一致')
                target=(tseason,tnum)
                if b_id in source_seen or target in target_seen:raise AppError('INVALID_METADATA_MAPPING','剧集映射重复')
                source_seen.add(b_id);target_seen.add(target)
                db.execute('''DELETE FROM episode_mappings WHERE work_id=? AND bangumi_subject_id=? AND tmdb_id=? AND
                    (bangumi_episode_id=? OR (tmdb_season_number=? AND tmdb_episode_number=?))''',
                    (work['id'],ids['bangumi'],t_id,b_id,tseason,tnum))
                db.execute('''INSERT INTO episode_mappings
                    (work_id,bangumi_subject_id,bangumi_episode_id,bangumi_episode_number,
                     tmdb_id,tmdb_season_number,tmdb_episode_number,source,confidence,manual,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(work_id,bangumi_episode_id,tmdb_id,tmdb_season_number,tmdb_episode_number)
                    DO UPDATE SET bangumi_subject_id=excluded.bangumi_subject_id,
                      bangumi_episode_number=excluded.bangumi_episode_number,source=excluded.source,
                      confidence=excluded.confidence,manual=1,updated_at=excluded.updated_at''',
                    (work.get('id'),ids.get('bangumi',''),b_id,bnum,t_id,tseason,tnum,'manual','manual',1,time.time()))
        if getattr(self,'_lock',None):
            with self._lock:self._search_index=None
        return self.metadata_mapping(work.get('id'))

    def local_work(self,ident):
        """Resolve an exact ID from the local catalog without a provider request."""
        ident=str(ident)
        rows=self.seed_rows('WHERE id=?',(ident,),1)
        if rows:return self.apply_metadata_override(self.decorate(rows[0],lookup=False))
        if ident.startswith('mikan:'):ident=ident.split(':',1)[1]
        if ident.isdigit():
            known=self.mikan_work(self.seed_rows('WHERE mikan_id=?',(ident,)))
            if known:return self.apply_metadata_override(self.decorate(known,lookup=False))
        return None

    def work(self,ident,*,include_episodes=True):
        known=self.local_work(ident)
        if known:return self.present_detail(known,include_episodes=include_episodes)
        ident=str(ident)
        if ident.startswith('mikan:'):ident=ident.split(':',1)[1]
        if ident.isdigit():
            work=self.mikan_detail(ident)
            if self._references:work=self._references.enrich(work)
            work=self.apply_metadata_override(work)
            return self.present_detail(work,include_episodes=include_episodes)
        raise AppError('WORK_NOT_FOUND','作品不在当前目录中',404)

    @staticmethod
    def _merge_episode_page(primary, page_rows, season=None, mappings=None):
        """Overlay a paged public episode list with exact TMDB rows.

        The page controls ordering and pagination.  Only a deterministic
        season/episode/date relation can copy a TMDB still or other field into
        it; a title resemblance is never enough.
        """
        result=[]
        for item in page_rows:
            candidate=normalize_episode(item,season=season)
            if not candidate:continue
            match=None
            matched_by=''
            manual=[mapping for mapping in mappings or [] if mapping.get('manual') and
                ((str(mapping.get('bangumi_episode_id') or '') and str(mapping.get('bangumi_episode_id'))==str(candidate.get('id')))
                 or mapping.get('bangumi_episode_number')==candidate['episode_number'])]
            for mapping in manual or mappings or []:
                episode_id=str(candidate.get('id') or '')
                mapping_id=str(mapping.get('bangumi_episode_id') or '')
                if (mapping_id and episode_id and mapping_id!=episode_id) or (
                    int(mapping.get('bangumi_episode_number') or 0)!=candidate['episode_number']):continue
                match=next((row for row in primary if row.get('season_number',season)==mapping.get('tmdb_season_number')
                    and row.get('episode_number')==mapping.get('tmdb_episode_number')
                    and (not row.get('tmdb_id') or str(row['tmdb_id'])==str(mapping.get('tmdb_id')))),None)
                if match:
                    matched_by='manual' if mapping.get('manual') else mapping.get('source') or 'exact'
                    break
            if match is None and not manual:
                match=next((row for row in primary if can_join_episode(row,candidate,season=season)),None)
                if match:matched_by='dated'
            if match:
                result.append({**candidate,**{key:value for key,value in match.items() if value not in (None,'')},
                    'bangumi_episode_id':candidate.get('bangumi_episode_id') or candidate.get('id'),
                    'bangumi_episode_number':candidate['episode_number'],'mapping_source':matched_by})
            else:
                result.append({**candidate,'bangumi_episode_id':candidate.get('bangumi_episode_id') or candidate.get('id'),
                    'bangumi_episode_number':candidate['episode_number'],'still_url':'','still_state':'MAPPING_AMBIGUOUS'})
        return result

    def indexed_episode_targets(self,subject,scope,rows,primary):
        if not scope or scope[0]!='tv':return [],[]
        valid={str(row['id']):row for row in rows if str(row.get('id') or '').isdigit()}
        data=public_episode_mappings(self.store,subject,list(valid))
        targets=[];metadata=[]
        seasons={scope[2]:primary}
        requests=set()
        for indexed in data.get('episodes',[]):
            if indexed['status'] not in {'verified','unverified'}:continue
            target,=indexed['targets']
            if target['type']!='tv' or str(target['id'])!=scope[1]:continue
            season=target['season']
            if season not in seasons:
                cache_scope=('tv',scope[1],season,None)
                cached=self.matching_tmdb_metadata(cache_scope,self.store.cache_get(
                    self.tmdb_cache_key('tmdb:v3',cache_scope),stale=True)) or {}
                seasons[season]=self.detail_episodes(cached.get('episodes') or [],season)
                if not seasons[season] and indexed['verified'] and len(requests)<2 and self.metadata.status()['tmdb_configured']:
                    requests.add(season);self.queue_tmdb_title(cache_scope,cached)
            row=next((row for row in seasons[season] if row['episode_number']==target['episode']),None)
            candidate=valid[indexed['bangumi_episode_id']]
            date=self._verified_date(candidate.get('air_date'))
            if not row or (not indexed['verified'] and (not date or date!=self._verified_date(row.get('air_date')))):continue
            targets.append({**row,'tmdb_id':scope[1]})
            metadata.append({'bangumi_episode_id':indexed['bangumi_episode_id'],'bangumi_episode_number':candidate['episode_number'],
                'tmdb_id':scope[1],'tmdb_season_number':season,'tmdb_episode_number':target['episode'],'source':'open-ani'})
        return targets,metadata

    def save_indexed_episode_mappings(self,work_id,subject,rows):
        if not work_id or not subject or not rows:return
        with self.store.transaction() as db:
            for row in rows:
                # An explicit user correction suppresses every automatic target
                # for this subject episode, including a different season target.
                manual=db.execute("SELECT 1 FROM episode_mappings WHERE work_id=? AND manual=1 AND (bangumi_episode_id=? OR (bangumi_subject_id=? AND bangumi_episode_number=?))",
                    (work_id,str(row['bangumi_episode_id']),subject,row['bangumi_episode_number'])).fetchone()
                if manual:continue
                db.execute("""INSERT INTO episode_mappings
                    (work_id,bangumi_subject_id,bangumi_episode_id,bangumi_episode_number,
                     tmdb_id,tmdb_season_number,tmdb_episode_number,source,confidence,manual,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,0,?)
                    ON CONFLICT(work_id,bangumi_episode_id,tmdb_id,tmdb_season_number,tmdb_episode_number)
                    DO UPDATE SET source=excluded.source,confidence=excluded.confidence,updated_at=excluded.updated_at
                    WHERE episode_mappings.manual=0""",
                    (work_id,subject,str(row['bangumi_episode_id']),row['bangumi_episode_number'],str(row['tmdb_id']),
                     row['tmdb_season_number'],row['tmdb_episode_number'],row['source'],'verified',time.time()))

    def _save_episode_mappings(self,work_id,bangumi_id,tmdb_rows,bangumi_rows,season=None):
        """Persist only exact, non-fuzzy provider episode relations.

        Manual mappings are intentionally left untouched.  This table is an
        index and audit trail, not a source of truth that can overwrite a
        user's correction.
        """
        if not work_id or not bangumi_id:return 0
        records=[]
        for bangumi in bangumi_rows or []:
            candidate=normalize_episode(bangumi,season=season)
            if not candidate:continue
            tmdb=next((row for row in tmdb_rows or [] if can_join_episode(row,candidate,season=season)),None)
            if not tmdb:continue
            record=episode_mapping_record(work_id,str(bangumi_id),candidate,tmdb)
            if record:records.append(record)
        if not records:return 0
        now=time.time()
        with self.store.transaction() as db:
            for record in records:
                db.execute('''INSERT INTO episode_mappings
                    (work_id,bangumi_subject_id,bangumi_episode_id,bangumi_episode_number,
                     tmdb_id,tmdb_season_number,tmdb_episode_number,source,confidence,manual,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(work_id,bangumi_episode_id,tmdb_id,tmdb_season_number,tmdb_episode_number)
                    DO UPDATE SET bangumi_subject_id=excluded.bangumi_subject_id,
                      bangumi_episode_number=excluded.bangumi_episode_number,source=excluded.source,
                      confidence=excluded.confidence,updated_at=excluded.updated_at
                    WHERE episode_mappings.manual=0''',
                    (record['work_id'],record['bangumi_subject_id'],record['bangumi_episode_id'],record['bangumi_episode_number'],
                     record['tmdb_id'],record['tmdb_season_number'],record['tmdb_episode_number'],record['source'],
                     record['confidence'],record['manual'],now))
        return len(records)

    def manual_episode_mappings(self,work_id,season=None):
        args=[str(work_id)]
        sql='''SELECT bangumi_subject_id,bangumi_episode_id,bangumi_episode_number,
            tmdb_id,tmdb_season_number,tmdb_episode_number,source,confidence,manual,updated_at
            FROM episode_mappings WHERE work_id=? AND manual=1'''
        if season is not None:
            sql+=' AND tmdb_season_number=?';args.append(int(season))
        return self.store.all(sql,args)

    def apply_manual_episode_mappings(self,work_id,rows,season=None):
        """Attach canonical Bangumi coordinates without renumbering TMDB rows."""
        mappings=self.manual_episode_mappings(work_id,season)
        if not mappings:return rows
        result=[]
        for item in rows or []:
            value=dict(item)
            try:tmdb_number=int(value.get('episode_number'))
            except (TypeError,ValueError):result.append(value);continue
            match=next((mapping for mapping in mappings
                        if int(mapping.get('tmdb_episode_number') or 0)==tmdb_number and
                        (not value.get('tmdb_id') or mapping.get('tmdb_id') in ('',None) or
                         str(mapping.get('tmdb_id'))==str(value.get('tmdb_id')))),None)
            if match:
                value['bangumi_episode_id']=match['bangumi_episode_id']
                value['bangumi_episode_number']=match['bangumi_episode_number']
                value['mapping_source']='manual'
                value['mapping_confidence']=match.get('confidence') or 'manual'
            result.append(value)
        return result

    def refresh_work_episode_images(self,ident,*,season=None):
        """Synchronously refresh one verified TMDB season's episode stills.

        This is the backend contract for an explicit metadata refresh action;
        the normal detail endpoint remains cache-first and asynchronous.
        """
        local=self.local_work(ident)
        detail=self.enrich(local) if local else self.work(ident,include_episodes=False)
        scope=self.tmdb_scope(detail)
        if not scope or scope[0]!='tv' or scope[3] is not None:
            raise AppError('EPISODE_METADATA_UNAVAILABLE','作品没有可刷新的 TMDB 季度',409)
        kind,tmdb_id,selected,_=scope
        if season is not None:
            try:requested=int(season)
            except (TypeError,ValueError):raise AppError('INVALID_EPISODE_SEASON','季号无效')
            if requested!=selected:raise AppError('INVALID_EPISODE_SEASON','请打开对应季度查看剧集')
        result=self.metadata.title(kind,tmdb_id,selected)
        if str(result.get('tmdb_id'))!=str(tmdb_id):
            raise ProviderError('TMDB_ID_MISMATCH','TMDB 作品不一致，请重试')
        rows=[]
        for row in result.get('episodes') or []:
            normalized=normalize_episode(row,season=selected)
            if normalized and str(normalized.get('season_number'))==str(selected):
                normalized['tmdb_id']=str(tmdb_id)
                rows.append(normalized)
        if not rows:raise ProviderError('TMDB_EPISODES_EMPTY','TMDB 未返回该季度剧集')
        key=self.tmdb_cache_key('tmdb:v3',scope)
        old=self.matching_tmdb_metadata(scope,self.store.cache_get(key,stale=True)) or {}
        merged={**old,**result,'tmdb_id':int(tmdb_id),'defaultSeason':selected,
                'episodes':rows,'season_episode_count':result.get('season_episode_count') or len(rows)}
        self.store.cache_set(key,merged,86400 if any(row.get('still_url') for row in rows) else 1800)
        bangumi_id=self.public_overview.valid_id((detail.get('provider_ids') or {}).get('bangumi'))
        mapped=0
        if bangumi_id:
            cached=self.public_overview.cached_episode_page(bangumi_id,0,500,stale=True)
            if cached:mapped=self._save_episode_mappings(detail.get('id') or str(ident),bangumi_id,rows,cached.get('episodes') or [],selected)
        return {'work_id':detail.get('id') or str(ident),'tmdb_id':str(tmdb_id),'season':selected,
                'episodes':len(rows),'stills':sum(bool(row.get('still_url')) for row in rows),
                'mappings':mapped,'updated_at':time.time(),'source':'tmdb'}

    def work_episodes(self,ident,*,page=1,page_size=24,season=None):
        """Page through an exact subject or the verified TMDB season."""
        if not re.fullmatch(r'[1-9]\d{0,3}',str(page)) or not re.fullmatch(r'[1-9]\d?',str(page_size)):
            raise AppError('INVALID_EPISODE_PAGE','剧集页码无效')
        page,page_size=int(page),min(48,int(page_size))
        offset=(page-1)*page_size
        if offset>=10_000:raise AppError('INVALID_EPISODE_PAGE','剧集页码无效')
        local=self.local_work(ident)
        detail=self.enrich(local) if local else self.work(ident,include_episodes=False)
        scope=self.tmdb_scope(detail)
        selected=scope[2] if scope and scope[0]=='tv' else None
        episode_scope=scope[3] if selected is not None else None
        if season is not None and str(season)!=str(selected):
            raise AppError('INVALID_EPISODE_SEASON','请打开对应季度查看剧集')
        bangumi_id=self.public_overview.valid_id((detail.get('provider_ids') or {}).get('bangumi'))
        public=self.public_tmdb_data(scope[0],scope[1]) if scope else {}
        tmdb_source_rows=detail.get('episodes') or public.get('episodes') or []
        local_rows=self.detail_episodes(tmdb_source_rows,selected,episode_scope)
        manual_mappings=[row for row in self.manual_episode_mappings(detail.get('id') or str(ident)) if
            scope and str(row['tmdb_id'])==scope[1] and str(row['bangumi_subject_id'])==bangumi_id]
        local_rows=self.apply_manual_episode_mappings(detail.get('id') or str(ident),local_rows,selected)
        known_total=self.browse_facts(detail).get('total_episodes')
        refreshing=False
        source='tmdb' if scope and local_rows else 'catalog'
        total=len(local_rows)
        has_more=offset+page_size<total
        rows=local_rows[offset:offset+page_size]
        indexed_episodes=public_episode_mappings(self.store,bangumi_id).get('episodes',[]) if bangumi_id else []
        provider_total=self.public_overview.episode_total(bangumi_id) if bangumi_id else None
        allow_bangumi_pages=(episode_scope is None or len(indexed_episodes)>1
                             or (provider_total or 0)>1 or (detail.get('bangumi_episode_count') or 0)>1)
        if bangumi_id and allow_bangumi_pages and (not local_rows or not known_total or len(local_rows)<known_total or len(indexed_episodes)>1):
            cached=self.public_overview.cached_episode_page(bangumi_id,offset,page_size)
            if cached:
                # Keep TMDB stills only when the selected season and episode
                # relation is exact.  The Bangumi page still controls order.
                public_rows=cached.get('episodes') or []
                cross_season,indexed=self.indexed_episode_targets(bangumi_id,scope,public_rows,local_rows)
                self.save_indexed_episode_mappings(detail.get('id') or str(ident),bangumi_id,indexed)
                page_rows=self._merge_episode_page([*local_rows,*cross_season],public_rows,selected,[*manual_mappings,*indexed])
                rows=self.detail_episodes(page_rows)
                if any(isinstance(item,dict) and (item.get('tmdb_id') or item.get('provider')=='TMDB' or
                                                  item.get('still_url') or item.get('still') or item.get('still_path'))
                       for item in tmdb_source_rows):
                    self._save_episode_mappings(detail.get('id') or str(ident),bangumi_id,tmdb_source_rows,cached.get('episodes') or [],selected)
                total=cached['total']
                source='bangumi'
            if provider_total is not None:total=provider_total
            elif cached and cached.get('total')==1000 and cached.get('source')!='v0':
                # The legacy subject index is capped at 1000 regular episodes.
                total=None
            has_more=(offset+page_size<total) if total is not None else offset+page_size<=1000+page_size
            if self.public_overview.should_fetch_episode_page(bangumi_id,offset,page_size,minimum=provider_total or 0):
                key=f'bangumi:episode-page:{bangumi_id}:{offset}:{page_size}'
                validation={'minimum':provider_total} if provider_total else {}
                refreshing=self.pending_refresh(key,lambda:self.public_overview.fetch_episode_page(bangumi_id,offset,page_size,**validation))
        if total is not None:
            rows=rows[:max(0,min(page_size,total-offset))]
        rows=self.episode_artwork_projection(detail,rows)
        incomplete=total is None or (offset<total and len(rows)<min(page_size,total-offset))
        return {'episodes':rows,'page':page,'page_size':page_size,'total':total,
                'has_more':has_more,'season':selected,
                'source':source,'refreshing':refreshing,'incomplete':incomplete}

    def seasons(self):
        current=self.current()
        years=list(range(current['year']+(1 if current['season']=='秋' else 0),2011,-1))
        return {'years':years,'seasons':[{'season':s,'label':s+'季'} for s in ('冬','春','夏','秋')],
                'current':current,'source':'mikan115','defaultYear':current['year'],'defaultSeason':current['season']}

    def schedule(self,year=None,season=None,*,present=True):
        current=self.current();year=int(year or current['year']);season=season or current['season']
        if not 1990<=year<=current['year']+2 or season not in {'冬','春','夏','秋'}:raise AppError('INVALID_SEASON','季度参数不正确')
        key=f'schedule:v2:{year}:{season}'
        cached=self.store.cache_get(key)
        if cached is not None:
            result={**cached,'refreshing':False}
            return self.schedule_titles(result) if present else result
        stale=self.store.cache_get(key,stale=True)
        archived=self.seed_query('SELECT payload FROM catalog_seasons WHERE year=? AND season=?',(year,season))
        if not stale and archived:stale={**json.loads(archived[0]['payload']),'source':'snapshot_fallback'}
        items=self.seed_rows('WHERE year=? AND season=?',(year,season),1500)
        def refresh():
            result=self.load_schedule(year,season)
            if not self._closed:self.store.cache_set(key,result,600 if {'year':year,'season':season}==current else 86400)
        if stale or items:
            self.background(key,refresh)
            if stale:
                result={**stale,'refreshing':key in self._inflight}
                return self.schedule_titles(result) if present else result
            compact=[self.summary(self.decorate(x,lookup=False)) for x in items]
            result={'days':[{'day':i,'label':['星期日','星期一','星期二','星期三','星期四','星期五','星期六'][i],
                    'items':[x for x in compact if x.get('air_weekday') is not None and str(x['air_weekday'])==str(i)]} for i in range(7)],
                    'bangumis':compact,'unknownItems':[x for x in compact if x.get('air_weekday') is None],
                    'year':year,'season':season,'source':'snapshot_fallback','source_notice':'缓存',
                    'refreshing':key in self._inflight}
            return self.schedule_titles(result,items) if present else result
        try:
            result=self.load_schedule(year,season)
            self.store.cache_set(key,result,600 if {'year':year,'season':season}==current else 86400)
            result={**result,'refreshing':False}
            return self.schedule_titles(result) if present else result
        except AppError:
            raise ProviderError('SCHEDULE_UNAVAILABLE','加载失败，请重试')

    def load_schedule(self,year,season):
        query=urllib.parse.urlencode({'year':year,'seasonStr':season})
        current=self.current();days=[]
        paths=['/Home/MobileBangumiCoverFlowByDayOfWeek?'+query,
               '/' if {'year':year,'season':season}==current else '/Home/BangumiCoverFlowByDayOfWeek?'+query]
        for path in paths:
            try:
                page=self.fetch(path,600 if {'year':year,'season':season}==current else 86400)
                days=parser._parse_mikan_weekday_schedule(page,self.config.mikan_url)
                if any(g['items'] for g in days):break
            except AppError:continue
        if not any(g['items'] for g in days):raise ProviderError('MIKAN_EMPTY_SCHEDULE','加载失败，请重试')
        ids=list({str(w.get('bangumiId')) for g in days for w in g['items']})
        by_source={}
        if ids:
            for row in self.seed_rows('WHERE mikan_id IN ('+','.join('?' for _ in ids)+')',ids,3000):
                by_source.setdefault(str(row.get('mikan_id')),[]).append(row)
        known={bid:self.mikan_work(rows) for bid,rows in by_source.items()}
        full=[]
        for group in days:
            values=[self.decorate({**x,'air_weekday':group['day']},known=known.get(str(x.get('bangumiId')),{}),lookup=False) for x in group['items']]
            full.extend(values);group['items']=[self.summary(x) for x in values]
        self.save_works(full)
        return {'days':days,'bangumis':[x for g in days for x in g['items']], 'unknownItems':[],
                'year':year,'season':season,'source':'live','source_notice':''}

    def schedule_titles(self,data,works=None):
        compact=[*data.get('bangumis',[]),*data.get('unknownItems',[])]
        compact.extend(item for group in data.get('days',[]) for item in group['items'])
        ids=list(dict.fromkeys(item['id'] for item in compact if item.get('id')))
        if works is None:
            works=[]
            for i in range(0,len(ids),500):
                batch=ids[i:i+500]
                works.extend(self.seed_rows('WHERE id IN ('+','.join('?' for _ in batch)+')',batch,len(batch)))
        bids={self.public_overview.valid_id((work.get('provider_ids') or {}).get('bangumi')) for work in works}
        public_covers=self.public_overview.cached_posters(bids)
        titles={work['id']:{**self.home_presentation(work,public_covers),'tmdbTitle':self.tmdb_display(work)} for work in works}
        pending=self.refresh_home_posters(works,data.get('year'),data.get('season'))
        requested=set()
        for work in works:
            if len(requested)>=2:break
            if titles[work['id']]['homePosterFallback']:continue
            bid=self.public_overview.valid_id((work.get('provider_ids') or {}).get('bangumi'))
            if bid and bid not in requested:
                if self.queue_public_presentation(bid,need_overview=False,need_poster=True):
                    requested.add(bid)
                    pending=True
        def overlay(item):
            fields=titles.get(item.get('id'))
            return {**item,**(fields if fields is not None else self.home_presentation(item,public_covers))}
        return {**data,'refreshing':bool(data.get('refreshing') or pending),
                'days':[{**group,'items':[overlay(item) for item in group['items']]} for group in data.get('days',[])],
                'bangumis':[overlay(item) for item in data.get('bangumis',[])],
                'unknownItems':[overlay(item) for item in data.get('unknownItems',[])]}

    def browse_season(self,year=None,season=None):
        """Return the public catalogue without making resource feeds a prerequisite.

        The legacy ``schedule`` endpoint still owns the Mikan weekday feed.  Browse
        data is deliberately read from the versioned local catalogue instead: a
        missing/slow RSS directory must not make an otherwise known work disappear
        from Discover or Home.  The normal presentation refresher can still fill
        missing artwork in the background.
        """
        current=self.current();year=int(year or current['year']);season=season or current['season']
        if not 1990<=year<=current['year']+2 or season not in {'冬','春','夏','秋'}:
            raise AppError('INVALID_SEASON','季度参数不正确')
        rows=[row for row in self.seed_rows('WHERE year=? AND season=?',(year,season),1500)
              if not self.demonstrably_live_action(row)]
        works=self.browse_unique({**row,'year':year,'release_season':season} for row in rows)
        refreshing=self.refresh_home_posters(works,year,season)
        if self.config.catalog_auto_update and {'year':year,'season':season}==current:
            refreshing=self.refresh_browse_popularity(works,year,season) or refreshing
        return {'works':self.browse_presentations(works),
                'refreshing':bool(refreshing),'source':'catalog'}

    def refresh_browse_popularity(self,works,year,season):
        key=f'browse-popularity:v1:{year}:{season}'
        if self.store.cache_get(key) is not None:return False
        # A small background sample is sufficient for the source-labelled rail.
        # Cache empty/unavailable markers separately so outages do not evict counts.
        ranked=sorted(works,key=lambda work:(
            not bool(work.get('backdrop_url')), -(self.catalogue_ratings(work).get('bangumi') or 0)))
        ids=list(dict.fromkeys(self.browse_subject(work) for work in ranked))
        candidates=list(islice((ident for ident in ids
             if ident and self.store.cache_get(self.public_overview.facts_key(ident)) is None),8))
        if not candidates:return False
        def refresh():
            for ident in candidates:
                if self._closed:return
                try:self.public_overview.fetch(ident)
                except ProviderError:continue
            self.store.cache_set(key,True,1800)
        return self.pending_refresh(key,refresh)

    def browse_cards(self,ids):
        """Project exact local records without initiating per-card provider requests."""
        if not ids or len(ids)>50 or any(not re.fullmatch(r'[\w:~.-]{1,100}',ident) for ident in ids):
            raise AppError('INVALID_CATALOG_IDS','作品编号无效，一次最多查询 50 部')
        ids=list(dict.fromkeys(ids))
        rows=self.seed_rows('WHERE id IN ('+','.join('?' for _ in ids)+')',ids,len(ids))
        by_id={str(row['id']):row for row in rows}
        unmatched=[ident for ident in ids if ident not in by_id and ident.removeprefix('mikan:').isdigit()]
        sources=list(dict.fromkeys(ident.removeprefix('mikan:') for ident in unmatched))
        if sources:
            candidates={}
            for row in self.seed_rows('WHERE mikan_id IN ('+','.join('?' for _ in sources)+')',sources,250):
                candidates.setdefault(str(row.get('mikan_id') or row.get('bangumiId') or ''),[]).append(row)
            for ident in unmatched:
                known=self.mikan_work(candidates.get(ident.removeprefix('mikan:'),[]))
                if known:by_id[ident]={**known,'id':ident}
        return {'works':self.browse_presentations(by_id[ident] for ident in ids if ident in by_id)}

    def browse_unique(self,works):
        """Join only equal Bangumi subjects with compatible exact TMDB scope."""
        works=list(works)
        subjects={}
        for work in works:
            if (work.get('tmdb_mapping') or {}).get('status')=='multiple_works':continue
            subject=self.public_overview.valid_id((work.get('provider_ids') or {}).get('bangumi'))
            if subject:subjects.setdefault(subject,[]).append(work)
        aliases={}
        for rows in subjects.values():
            scopes={scope for row in rows if (scope:=self.tmdb_scope(row))}
            if len(rows)<2:continue
            verified=[row for row in rows if (row.get('tmdb_mapping') or {}).get('status')=='linked'
                      and self.tmdb_scope(row)]
            if len(scopes)>1 or any(row.get('tmdb_link_conflict') for row in rows):
                # A fallback TMDB ID can disagree with a corroborated seasonal mapping.
                # Require a second exact catalogue ID across all records before choosing between them.
                shared_ids=({str((row.get('provider_ids') or {}).get(provider) or '') for row in rows}
                            for provider in ('anilist','mal'))
                same_work=any(len(ids)==1 and '' not in ids for ids in shared_ids)
                if not same_work or len({self.tmdb_scope(row) for row in verified})!=1:continue
            best=max(verified or rows,key=lambda row:(not str(row['id']).startswith('mikan:'),
                     sum(bool(row.get(field)) for field in ('backdrop_url','overview','genres','ratings','poster_url'))))
            for row in rows:
                aliases[row['id']]=best
        return list({(chosen:=aliases.get(row['id'],row))['id']:chosen for row in works}.values())

    def browse_subject(self,work):
        if work.get('tmdb_link_conflict') or (work.get('tmdb_mapping') or {}).get('status')=='multiple_works':
            return ''
        return PublicOverview.valid_id((work.get('provider_ids') or {}).get('bangumi'))

    def catalogue_ratings(self,work):
        ids=work.get('provider_ids') or {}
        details=work.get('rating_details') or {}
        scope=self.tmdb_scope(work)
        result={}
        for source,value in (work.get('ratings') or {}).items():
            if source not in ('bangumi','tmdb','mal') or type(value) not in (int,float) or not 0<value<=10:continue
            recorded=details.get(source) or {}
            if ids.get(source) and recorded.get('provider_id') and str(ids[source])!=str(recorded['provider_id']):continue
            if source=='tmdb':
                if work.get('tmdb_link_conflict'):continue
                if scope and scope[0]=='tv' and (scope[3] is not None or scope[2]!=1):
                    if recorded.get('season_number')!=scope[2] or recorded.get('episode_number')!=scope[3]:continue
            result[source]=value
        return result

    @staticmethod
    def _positive_int(value):
        if isinstance(value,bool):return None
        try:value=int(value)
        except (TypeError,ValueError):return None
        return value if value>0 else None

    @staticmethod
    def _verified_date(value):
        if not isinstance(value,str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}',value):return None
        try:datetime.date.fromisoformat(value)
        except ValueError:return None
        return value

    def public_bangumi_data(self,ident,cache=None):
        """Read exact Bangumi snapshots; never use title matching for browse facts."""
        ident=self.public_overview.valid_id(ident)
        if not ident:return {}
        with self._lock:
            if self._public_bangumi is None:
                self._public_bangumi={}
                for row in self.seed_query("SELECT external_id,payload FROM provider_metadata WHERE provider='BANGUMI'"):
                    self._public_bangumi[str(row['external_id'])]=json.loads(row['payload'])
            bundled=self._public_bangumi.get(str(ident),{})
        key=self.public_overview.facts_key(ident)
        current=self.store.cache_get(key,stale=True) if cache is None else cache.get(key)
        return {**bundled,**(current or {})}

    @staticmethod
    def demonstrably_live_action(work):
        """Reject only records carrying an explicit live-action marker.

        Missing animation metadata is not evidence of live action: older public
        snapshots often contain only a title and artwork.  This intentionally
        avoids guessing from generic genres such as Drama or Adventure.
        """
        if work.get('live_action') is True or work.get('is_anime') is False:return True
        value=str(work.get('format') or work.get('media_kind') or '').upper()
        return value in {'LIVE_ACTION','LIVE-ACTION','TV_DRAMA','DRAMA_SERIES','真人','真人剧'}

    def browse_facts(self,work,cache=None):
        """Project trusted airing/count/popularity facts for Home and Discover.

        A count is returned only when a provider explicitly supplies it (or the
        work already has a persisted count).  The number of cached resources is
        never treated as the number of aired episodes or the total episode count.
        """
        scope=self.tmdb_scope(work)
        tmdb={}
        if scope:
            tmdb=self.public_tmdb_data(scope[0],scope[1])
        season=scope[2] if scope and scope[0]=='tv' else None
        season_data=next((item for item in tmdb.get('seasons') or []
                          if item.get('season_number')==season),{}) if season is not None else {}
        bangumi=self.public_bangumi_data((work.get('provider_ids') or {}).get('bangumi'),cache)
        bid=self.public_overview.valid_id((work.get('provider_ids') or {}).get('bangumi'))
        work_seasons=next((item for item in (work.get('seasons') or []) if isinstance(item,dict) and item.get('season_number')==season),{}) if season is not None else {}
        bgm_detail=self.public_overview.cached_detail(bid,cache=cache) if bid and hasattr(self,'store') else {}
        bgm_total=self.public_overview.episode_total(bid,cache=cache) if bid and hasattr(self,'store') else None

        total=None
        for candidate in (work.get('total_episodes'),work.get('season_episode_count'),
                          work_seasons.get('episode_count'),
                          season_data.get('episode_count'),
                          tmdb.get('episode_count') if season is None else None,
                          work.get('bangumi_episode_count'),bgm_detail.get('eps_count'),
                          bangumi.get('total_episodes'),bangumi.get('episode_count'),bgm_total):
            total=self._positive_int(candidate)
            if total is not None:break
        if (work.get('tmdb_mapping') or {}).get('episode_start') and (work.get('tmdb_mapping') or {}).get('episode_end'):
            start_ep=self._positive_int(work['tmdb_mapping'].get('episode_start'))
            end_ep=self._positive_int(work['tmdb_mapping'].get('episode_end'))
            if start_ep and end_ep and end_ep>=start_ep:
                total=end_ep-start_ep+1
        if bgm_total and total and bgm_total>total and season==1 and (work.get('tmdb_mapping') or {}).get('status')=='linked':
            if not tmdb.get('number_of_seasons') or int(tmdb.get('number_of_seasons') or 0)>1:
                if bgm_total>total*2:total=bgm_total
        if work.get('media_type')=='movie' or (scope and scope[0]=='movie'):
            total=1

        episode_rows=[]
        for source in (work.get('episodes'),tmdb.get('episodes')):
            if not isinstance(source,list):continue
            episode_rows.extend(source)
        dated_numbers=set();actual_dates=[]
        for item in episode_rows:
            if not isinstance(item,dict):continue
            if season is not None and item.get('season_number') not in (None,season):continue
            number=self._positive_int(item.get('episode_number'))
            aired=self._verified_date(item.get('air_date') or item.get('aired'))
            if number is not None and aired:
                dated_numbers.add((number, aired))
        today=datetime.datetime.now(ZoneInfo('Asia/Tokyo')).date()
        aired_count=None
        explicit=self._positive_int(work.get('aired_episodes'))
        if explicit is not None:
            aired_count=explicit
        elif dated_numbers:
            actual_numbers={number for number,date in dated_numbers if datetime.date.fromisoformat(date)<=today}
            actual_dates=[date for _,date in dated_numbers if datetime.date.fromisoformat(date)<=today]
            # A sparse snapshot is not a count.  Only a contiguous confirmed
            # history from episode one (or the mapped cour start) can establish an aired total.
            if actual_numbers:
                cour_start=self._positive_int((work.get('tmdb_mapping') or {}).get('episode_start')) or 1
                start=cour_start if cour_start in actual_numbers else 1
                if start in actual_numbers:
                    end=start
                    while end in actual_numbers:end+=1
                    if end-1==max(actual_numbers):aired_count=end-start
        if bgm_total and aired_count and total and total==bgm_total and bgm_total>aired_count*2:
            aired_count=bgm_total
        if aired_count is None:
            last=tmdb.get('last_episode_to_air')
            last_date=self._verified_date(last.get('air_date')) if isinstance(last,dict) else None
            if isinstance(last,dict) and (season is None or last.get('season_number') in (None,season)):
                if not last_date or datetime.date.fromisoformat(last_date)<=today:
                    aired_count=self._positive_int(last.get('episode_number'))
                    if last_date:actual_dates.append(last_date)
        latest=max(actual_dates) if actual_dates else ''

        popularity={}
        raw=(work.get('popularity') or {}).get('bangumi_collections') if isinstance(work.get('popularity'),dict) else work.get('bangumi_collections')
        if self._positive_int(raw) is not None:popularity['bangumi_collections']=self._positive_int(raw)
        collection=bangumi.get('collection')
        if 'bangumi_collections' not in popularity and isinstance(collection,dict):
            count=self._positive_int(collection.get('collect'))
            if count is not None:popularity['bangumi_collections']=count
        raw=(work.get('popularity') or {}).get('tmdb') if isinstance(work.get('popularity'),dict) else None
        if raw is None and (not scope or (scope[2] in (None,1) and scope[3] is None)):raw=tmdb.get('popularity')
        if isinstance(raw,(int,float)) and not isinstance(raw,bool) and raw>0:popularity['tmdb']=float(raw)

        status=work.get('status')
        tmdb_status=str(work.get('series_status') or tmdb.get('status') or '').lower()
        provider_status={'ended':'FINISHED','released':'FINISHED','canceled':'CANCELLED',
                         'cancelled':'CANCELLED','returning series':'RELEASING'}.get(tmdb_status)
        mapped_status=provider_status if season is None else None
        if mapped_status and status in (None,'UNKNOWN','','NOT_YET_RELEASED'):
            status=mapped_status
        elif aired_count and total and aired_count>=total and status in (None,'UNKNOWN','','NOT_YET_RELEASED') and (provider_status=='FINISHED' or latest):
            status='FINISHED' if provider_status=='FINISHED' else 'RELEASING' if provider_status=='RELEASING' else 'FINISHED'
        # A prior first-air date alone is not proof that a planned work aired;
        # keep the uncertainty visible instead of manufacturing RELEASING.
        first=self._verified_date(work.get('air_date') or tmdb.get('first_air_date'))
        if first and datetime.date.fromisoformat(first)<=today and status=='NOT_YET_RELEASED' and not mapped_status:
            status='UNKNOWN'
        result={}
        if aired_count is not None:result['aired_episodes']=aired_count
        if total is not None:result['total_episodes']=total
        if latest:result['latest_air_date']=latest
        if popularity:result['popularity']=popularity
        if status:result['status']=status
        return result

    @staticmethod
    def browse_artwork_key(scope):
        return f'tmdb:artwork:v1:{scope[0]}:{scope[1]}'

    @staticmethod
    def matching_tmdb_metadata(scope, value):
        if not isinstance(value,dict):return None
        _,ident,season,_=scope
        recorded_id=value.get('tmdb_id')
        recorded_season=value.get('defaultSeason')
        if recorded_id is not None and str(recorded_id)!=ident:return None
        if recorded_season is not None and str(recorded_season)!=str(season):return None
        return value

    @property
    def artwork_cache(self):
        """Lazily open the bounded cache used by public image projections."""
        if self._artwork_cache is None:
            with self._lock:
                if self._artwork_cache is None:
                    self._artwork_cache=ArtworkCache(self.store,http=self.http)
        return self._artwork_cache

    @staticmethod
    def _artwork_scope_string(scope):
        if not scope:return ''
        value=f'{scope[0]}:{scope[1]}'
        if scope[2] is not None:value+=f':s{scope[2]}'
        if scope[3] is not None:value+=f':e{scope[3]}'
        return value

    def artwork_review_candidates(self,*,scope=None,kind=None):
        """Return reviewed-candidate metadata for an admin-only route."""
        return self.artwork_cache.review_candidates(scope=scope,kind=kind)

    def register_artwork_candidate(self,ident,kind,source_url):
        work=self.local_work(ident)
        scope=self._artwork_scope_string(self.tmdb_scope(work or {}))
        if not scope:raise AppError('ARTWORK_MAPPING_REQUIRED','作品没有已确认的 TMDB 关联',409)
        return self.artwork_cache.register_candidate(scope,kind,source_url)

    def discover_artwork_candidates(self,ident,kind):
        """Create review rows only from the work's confirmed TMDB metadata."""
        if kind not in {'poster','backdrop'}:raise AppError('INVALID_ARTWORK_KIND','图片类型无效')
        work=self.local_work(ident)
        scope=self.tmdb_scope(work or {})
        if not scope:raise AppError('ARTWORK_MAPPING_REQUIRED','作品没有已确认的 TMDB 关联',409)
        tmdb_kind,tmdb_id,season,episode=scope
        if episode is not None:
            raise AppError('ARTWORK_MAPPING_REQUIRED','该特别篇没有独立海报或背景',409)
        public=self.public_tmdb_data(tmdb_kind,tmdb_id)
        if not public:
            # Older offline TMDB rows may omit ``media_type``.  The local
            # confirmed mapping already supplies the type, so use only the
            # exact external ID as a safe metadata fallback.
            for row in self.seed_query("SELECT payload FROM provider_metadata WHERE provider IN ('TMDB','TMDB_DETAIL') AND external_id=? ORDER BY provider", (str(tmdb_id),)):
                try:public={**public,**json.loads(row['payload'])}
                except (TypeError,ValueError):continue
        values=[]
        if kind=='backdrop':
            values=self.browse_backdrop_candidates(work)
        else:
            if tmdb_kind=='movie':
                values.extend([public.get('poster_url'),public.get('poster_path')])
            else:
                values.extend(row.get('poster_path') for row in public.get('seasons') or [] if row.get('season_number')==season)
                values.append(self._public_season_posters.get(f'{tmdb_id}:{season}'))
            if self.metadata.status()['tmdb_configured']:
                path=f'/{tmdb_kind}/{tmdb_id}'
                if tmdb_kind=='tv':path+=f'/season/{season}'
                try:
                    images=self.metadata.call(path+'/images',{'include_image_language':'null'})
                    values[:0]=[row.get('file_path') for row in images.get('posters') or [] if isinstance(row,dict)
                        and row.get('iso_639_1') in (None,'','null') and type(row.get('width')) is int
                        and type(row.get('height')) is int and 0<row['width']<row['height']][:16]
                except AppError:
                    if not any(values):raise
            self.presentation_data()
            cached=self._home_posters.get(self.tmdb_cache_key('tmdb:poster-ja:v1',scope[:3]),('',0))[0]
            values.append(cached)
        size='w1280' if kind=='backdrop' else 'w500'
        seen=set();result=[]
        scope_string=self._artwork_scope_string(scope)
        for value in values:
            url=Metadata.artwork_url(value,size)
            safe=self.artwork_cache.allowed_url(url)
            if not safe or safe in seen:continue
            seen.add(safe)
            result.append(self.artwork_cache.register_candidate(scope_string,kind,safe))
        return {'scope':scope_string,'kind':kind,'candidates':self.artwork_cache.review_candidates(scope=scope_string,kind=kind)}

    def approve_artwork_candidate(self,ident,kind,source_url=None):
        work=self.local_work(ident)
        scope=self._artwork_scope_string(self.tmdb_scope(work or {}))
        if not scope:raise AppError('ARTWORK_MAPPING_REQUIRED','作品没有已确认的 TMDB 关联',409)
        return self.artwork_cache.public_entry(
            self.artwork_cache.approve_candidate(scope,kind,source_url=source_url))

    def approve_artwork_candidate_id(self,candidate_id):
        return self.artwork_cache.public_entry(self.artwork_cache.approve_candidate_id(candidate_id))

    def artwork_cache_entry(self,cache_key):
        """Route-safe JSON projection for an exact cache key."""
        if not isinstance(cache_key,str):return None
        row=self.store.one('SELECT * FROM artwork_cache WHERE cache_key=?',(cache_key,))
        return self.artwork_cache.public_entry(row) if row else None

    def artwork_cache_file(self,cache_key):
        """Return a validated ready file for a binary image route."""
        return self.artwork_cache.open_binary(cache_key)

    def artwork_cache_stats(self):
        return self.artwork_cache.stats()

    def artwork_ocr_capability(self):
        return self.artwork_cache.ocr_capability()

    def configure_artwork_cache_budget(self,kind,byte_limit):
        return self.artwork_cache.configure_budget(kind,byte_limit)

    def clear_artwork_cache(self,kind=None):
        return self.artwork_cache.clear(kind)

    def textless_artwork(self,work,kind,*,touch=True):
        """Project only an explicitly reviewed, exact-scope artwork item.

        The public catalog never treats a TMDB ``language=null`` marker as
        proof that pixels contain no text.  A cache item becomes visible only
        after an administrator-approved candidate has been fetched with the
        ``verified_textless`` flag.  The returned route contains a cache key,
        never a filesystem path or provider credential.
        """
        if kind not in {'poster','backdrop'}:raise AppError('INVALID_ARTWORK_KIND','图片类型无效')
        scope=self.tmdb_scope(work)
        if not scope:return {'url':'','cache_key':'','verified':False,'placeholder':True,'reason':'ARTWORK_MAPPING_REQUIRED'}
        cache_scope=self._artwork_scope_string(scope)
        row=self.artwork_cache.get(cache_scope,kind,touch=touch)
        if row and scope[0]=='tv' and scope[2]!=1:
            # Older builds allowed series artwork to be approved for a sequel.
            public=self.public_tmdb_data(scope[0],scope[1])
            size='w500' if kind=='poster' else 'w1280'
            other_seasons=[season for season in public.get('seasons') or []
                           if isinstance(season,dict) and season.get('season_number')!=scope[2]]
            source=Metadata.artwork_url(row.get('source_url'),size)
            if source and any(source==Metadata.artwork_url(item.get(kind+'_'+field),size)
                              for item in [public,*other_seasons] for field in ('path','url')):
                row=None
        if not row or not row.get('verified_textless'):
            return {'url':'','cache_key':self.artwork_cache.key(cache_scope,kind),
                    'verified':False,'placeholder':True,'reason':'ARTWORK_REVIEW_REQUIRED'}
        cache_key=row['cache_key']
        return {'url':'/api/artwork/'+urllib.parse.quote(cache_key,safe=''),
                'cache_key':cache_key,'verified':True,'placeholder':False,
                'mime_type':row.get('mime_type'),'size':row.get('size')}

    @staticmethod
    def series_artwork_matches(scope,work):
        if scope[0]=='movie':return True
        if scope[0]!='tv' or scope[3] is not None or work.get('tmdb_link_conflict'):return False
        # The default series image often depicts season one. Subsequent seasons
        # must have their own image or use the existing placeholder.
        if scope[2]!=1:return False
        mapping=work.get('tmdb_mapping') or {}
        # Series-level artwork is safe only after the work-to-series identity
        # was explicitly linked.  A raw provider ID or an episode-only mapping
        # does not establish that shared imagery belongs to this work.
        if mapping.get('status') not in {'linked','episode_scope'}:return False
        identity=str(scope[1])
        associated={str(value) for value in (
            work.get('tmdb_id'),(work.get('provider_ids') or {}).get('tmdb'),mapping.get('id')
        ) if value is not None}
        return associated=={identity}

    def browse_backdrop_candidates(self,work,artwork_cache=None):
        scope=self.tmdb_scope(work)
        if not scope:return []
        kind,number,season,episode=scope
        key=self.browse_artwork_key(scope)
        artwork=(self.store.cache_get(key,stale=True) if artwork_cache is None else artwork_cache.get(key)) or {}
        public=self.public_tmdb_data(kind,number)
        normalize=lambda value:Metadata.artwork_url(value,'w1280')
        blocked={normalize(url) for url in (artwork.get('excluded_backdrops') or []) if normalize(url)}
        exact_key=self.tmdb_cache_key('tmdb:v3',scope)
        exact=self.matching_tmdb_metadata(scope,self.store.cache_get(exact_key,stale=True)
                                         if artwork_cache is None else artwork_cache.get(exact_key)) or {}
        series_textless=artwork.get('backdrops') or []
        series_normal=[*(artwork.get('normal_backdrops') or []),public.get('backdrop_url'),public.get('backdrop_path')]
        allowed_series=self.series_artwork_matches(scope,work)
        season_artwork=exact.get('season_artwork') or {}
        season_rows=[row for row in public.get('seasons') or [] if isinstance(row,dict)]
        candidates=[*(season_artwork.get('backdrops') or []),
                    *(season_artwork.get('normal_backdrops') or []),exact.get('backdrop_url'),exact.get('backdrop_path')]
        if kind=='tv' and episode is None:
            candidates.extend(row.get('backdrop_url') or row.get('backdrop_path') for row in season_rows
                              if row.get('season_number')==season)
        if allowed_series:
            candidates.extend(series_textless)
            if public.get('number_of_seasons')==1:
                candidates.append(work.get('backdrop_url'))
                candidates.extend((work.get('detail_artwork') or {}).get('backdrops') or [])
            candidates.extend(series_normal)
        poster=normalize(work.get('poster_url'))
        return list(dict.fromkeys(url for value in candidates if (url:=normalize(value)) and url not in blocked and url!=poster))

    def browse_backdrop(self,work,artwork_cache=None):
        return next(iter(self.browse_backdrop_candidates(work,artwork_cache)),'')

    def browse_cache_values(self,rows):
        bids={self.browse_subject(row) for row in rows}-{''}
        scopes=[scope for row in rows if (scope:=self.tmdb_scope(row))]
        same_scope={self.browse_artwork_key(scope) for scope in scopes}
        same_tmdb={self.tmdb_cache_key('tmdb:v3',scope) for scope in scopes}
        keys=[*same_scope,*same_tmdb,
              *(self.public_overview.cache_key(bid) for bid in bids),
              *(self.public_overview.facts_key(bid) for bid in bids),
              *(self.public_overview.detail_key(bid) for bid in bids),
              *(self.public_overview.episode_total_key(bid) for bid in bids)]
        return self.store.cache_many(keys,stale=True)

    def browse_presentations(self,works):
        rows=list(works)
        values=self.browse_cache_values(rows)
        bids={self.browse_subject(row) for row in rows}-{''}
        missing_totals={bid for bid in bids if self.public_overview.episode_total_key(bid) not in values}
        legacy_totals={}
        if missing_totals:
            for row in self.store.all(
                "SELECT key,CAST(json_extract(payload,'$.total') AS INTEGER) AS n "
                "FROM catalog_cache WHERE key LIKE 'bangumi:episodes:%' AND json_extract(payload,'$.total')>1000"):
                parts=row['key'].split(':')
                if len(parts)>=4 and parts[2] in missing_totals and type(row['n']) is int:
                    legacy_totals[parts[2]]=max(legacy_totals.get(parts[2],0),row['n'])
        values['__legacy_episode_totals__']=legacy_totals
        return [self.browse_card(row,None,values) for row in rows]

    def browse_card(self,work,posters=None,values=None):
        values=values or {}
        bid=self.browse_subject(work)
        overview=chinese(values.get(self.public_overview.cache_key(bid)),overview=True) or self.local_overview(work)
        scope=self.tmdb_scope(work)
        if scope and not overview:
            kind,number,season,episode=scope
            public=self.public_tmdb_data(kind,number)
            if episode is None:
                matches=[row for row in public.get('seasons') or [] if row.get('season_number')==season]
                if len(matches)==1:overview=self.local_overview(matches[0])
                if not overview and (kind=='movie' or season==1):overview=self.local_overview(public)
        backdrops=self.browse_backdrop_candidates(work,values)
        data=self.home_presentation(work,posters,cache_values=values,touch=False,backdrops=backdrops)
        facts=self.browse_facts(work,values)
        return {'id':work['id'],'title':data['homeTitle'],'title_zh':chinese(data['homeTitle']),
                'homePoster':data['homePoster'],'homePosterFallback':data['homePosterFallback'],
                **{key:data[key] for key in ('textlessPoster','textlessPosterState','textlessBackdrop','textlessBackdropState','poster_candidates','backdrop_candidates','logo_candidates')},
                'backdrop_url':next(iter(backdrops),''),'overviewZh':overview,
                'ratings':self.catalogue_ratings(work),'status':facts.get('status',work.get('status')),'genres':work.get('genres'),
                'bangumi_id':bid or None,
                'air_date':work.get('air_date'),'air_weekday':work.get('air_weekday'),
                'year':work.get('year'),'release_season':work.get('release_season'),
                **{key:value for key,value in facts.items() if key!='status'}}

    def presentation_data(self):
        with self._lock:
            if self._home_names is None:
                names=self.seed.with_name('bangumi-zh-hans.json')
                self._home_names=json.loads(names.read_text(encoding='utf-8')) if names.is_file() else {}
                for row in self.seed_query("SELECT external_id,payload FROM provider_metadata WHERE provider='BANGUMI'"):
                    text=json.loads(row['payload']).get('name_cn')
                    if text:self._home_names.setdefault(row['external_id'],text)
            if self._home_posters is None:
                rows=self.store.all("SELECT key,payload,expires_at FROM catalog_cache WHERE key LIKE 'tmdb:poster-ja:v1:%'")
                self._home_posters={row['key']:(json.loads(row['payload']),row['expires_at']) for row in rows}
                seed_posters=self.seed.with_name('tmdb-japanese-posters.json')
                self._public_posters=json.loads(seed_posters.read_text(encoding='utf-8')) if seed_posters.is_file() else {}

    def home_title(self,work):
        self.presentation_data()
        bangumi=str((work.get('provider_ids') or {}).get('bangumi') or '')
        raw=work.get('title') or ''
        aliases=work.get('aliases') or []
        names=(work.get('title_zh_cn'),self._home_names.get(bangumi),work.get('title_zh'),raw,
               *(aliases if isinstance(aliases,list) else []))
        title=next((value for name in names if (value:=chinese(name))),raw)
        scope=self.tmdb_scope(work)
        season=scope[2] if scope else None
        if work.get('media_type')!='movie' and season in (None,1):
            title=without_first_season(title)
        elif type(season) is int and season>1 and title and not re.search(
                rf'第\s*[一二三四五六七八九十\d]+\s*[季期]|\b(?:season|s)\s*\d+|\b\d+(?:st|nd|rd|th)\s+season|\s{season}$',title,re.I):
            title=self.metadata.display_title(title,season)
        return title

    def image_candidates(self,scope,kind,urls):
        """Keep exact provider URLs after local cache URLs for browser fallback."""
        result=[]
        for url in urls:
            if not url:continue
            cached=self.artwork_cache.candidate_url(scope,kind,url) if hasattr(self,'store') else ''
            for candidate in (cached,url):
                if candidate and candidate not in result:result.append(candidate)
        return result

    def home_presentation(self,work,public_covers=None,cache_values=None,touch=True,*,backdrops=None):
        title=self.home_title(work)
        scope=self.tmdb_scope(work)
        textless_poster=self.textless_artwork(work,'poster',touch=touch)
        textless_backdrop=self.textless_artwork(work,'backdrop',touch=touch)
        reviewed_poster=[textless_poster['url']] if textless_poster['url'] else []
        tmdb_urls=[]
        art={}
        public={}
        if scope:
            kind,ident,season,episode=scope
            public=self.public_tmdb_data(kind,ident)  # initializes exact offline artwork indexes
            art_key=self.browse_artwork_key(scope)
            art=(self.store.cache_get(art_key,stale=True) if cache_values is None else cache_values.get(art_key)) or {}
            tmdb_key=self.tmdb_cache_key('tmdb:v3',scope)
            exact=self.matching_tmdb_metadata(scope,self.store.cache_get(tmdb_key,stale=True)
                                             if cache_values is None else cache_values.get(tmdb_key)) or {}
            allowed_series=self.series_artwork_matches(scope,work)
            season_artwork=exact.get('season_artwork') or {}
            candidates=list(season_artwork.get('textless_posters') or [])
            if episode is None:
                key=self.tmdb_cache_key('tmdb:poster-ja:v1',scope[:3])
                with self._lock:cached=self._home_posters.get(key,('',0))[0]
                candidates.extend([cached,self._public_posters.get(self.tmdb_cache_key('',scope[:3]).lstrip(':'))])
            candidates.extend(season_artwork.get('ja_posters') or [])
            candidates.extend([exact.get('poster_url'),exact.get('poster_path')])
            season_rows=[row for row in public.get('seasons') or [] if isinstance(row,dict)]
            if kind=='tv' and episode is None:
                candidates.append(self._public_season_posters.get(f'{ident}:{season}') or self._public_season_posters.get(f'{kind}:{ident}:{season}'))
                candidates.extend(row.get('poster_url') or row.get('poster_path') for row in season_rows
                                  if row.get('season_number')==season)
            if allowed_series:
                candidates.extend(art.get('textless_posters') or [])
                candidates.extend(art.get('ja_posters') or [])
                candidates.extend([public.get('poster_url'),public.get('poster_path')])
                if public.get('number_of_seasons')==1:candidates.append(work.get('poster_url'))
            backdrop=Metadata.artwork_url(work.get('backdrop_url'),'w500')
            tmdb_urls=list(dict.fromkeys(url for value in candidates
                                        if (url:=Metadata.artwork_url(value,'w500')) and url!=backdrop))
        candidates=list(dict.fromkeys([
            *reviewed_poster,
            *(self.image_candidates(self._artwork_scope_string(scope),'poster',tmdb_urls) if scope else []),
        ]))
        poster,backup=(candidates+['',''])[:2]
        if backdrops is None:backdrops=self.browse_backdrop_candidates(work,cache_values)
        backdrops=list(dict.fromkeys(url for url in (textless_backdrop['url'],*backdrops) if url))
        logos=[]
        if scope:
            values=art.get('logos',[]) if art.get('logo_language')=='ja' else []
            values=[*values,*(self._public_logos.get(f'{scope[0]}:{scope[1]}') or [])]
            legacy=work.get('detail_artwork') or {}
            if legacy.get('logo_language')=='ja':values.extend(legacy.get('logos') or [])
            if work.get('logo_language')=='ja':values.append(work.get('logo_url'))
            values.extend(Metadata.select_artwork({'logos':work.get('logos') or []})['logos'])
            logos=self.scoped_logos(work,scope[:2],values,public)
            logos=list(dict.fromkeys(url for value in logos if (url:=Metadata.artwork_url(value))))
        if scope:
            reviewed=[textless_backdrop['url']] if textless_backdrop['url'] else []
            backdrops=list(dict.fromkeys([*reviewed,*self.image_candidates(self._artwork_scope_string(scope),'backdrop',[url for url in backdrops if Metadata.artwork_url(url,'w1280')])]))
            logos=self.image_candidates(self._artwork_scope_string(scope),'other',logos)
        return {'homeTitle':title,'homePoster':poster,'homePosterFallback':backup,
                'poster_candidates':candidates,'backdrop_candidates':backdrops,'logo_candidates':logos,
                'textlessPoster':textless_poster['url'],'textlessPosterState':textless_poster,
                'textlessBackdrop':textless_backdrop['url'],'textlessBackdropState':textless_backdrop}

    def refresh_home_posters(self,works,year,season):
        if not works or not self.metadata.status()['tmdb_configured']:return False
        self.presentation_data()
        scopes={}
        for work in works:
            scope=self.tmdb_scope(work)
            if not scope:continue
            key=self.tmdb_cache_key('tmdb:poster-ja:v1',scope[:3])
            if self._home_posters.get(key,('',0))[1]<=time.time():scopes.setdefault(key,scope[:3])
            if len(scopes)>=6:break
        if not scopes:return False
        refresh_key=f'home-posters:{year}:{season}'
        def refresh():
            for key,scope in scopes.items():
                if self._closed:return
                previous=self._home_posters.get(key,('',0))[0]
                try:url=self.metadata.poster(*scope) or previous
                except AppError:
                    # Keep a previously verified image when TMDB is unavailable.
                    url=previous
                    ttl=120
                else:ttl=86400 if url else 1800
                self.store.cache_set(key,url,ttl)
                with self._lock:self._home_posters[key]=(url,time.time()+ttl)
        self.background(refresh_key,refresh)
        return refresh_key in self._inflight

    def summary(self,work):
        fields={'id','canonical_id','bangumiId','mikan_id','mikanBangumiId','title','year','release_season','image','poster_url','portrait_url',
                'air_weekday','updateDate','ratings','defaultSeason','display_season','genres','media_type','mikan_poster_url'}
        out={k:v for k,v in work.items() if k in fields}
        if work.get('tmdb_link_conflict'):
            for field in ('image','poster_url','portrait_url'):
                out.pop(field,None)
        if 'ratings' in out:out['ratings']=self.catalogue_ratings(work)
        title=self.tmdb_display(work)
        if title:out['tmdbTitle']=title
        return out

    @staticmethod
    def local_overview(work):
        return next((value for text in (work.get('overview_zh'),work.get('overview'))
                     if (value:=chinese(text,overview=True))),'')

    def queue_public_presentation(self,bid,*,need_overview,need_poster):
        key='bangumi:subject:'+bid
        if self.public_overview.should_refresh(bid,need_overview=need_overview,need_poster=need_poster):
            return self.pending_refresh(key,lambda:self.public_overview.refresh(
                bid,need_overview=need_overview,need_poster=need_poster),queue_subject=True)
        with self._lock:return key in self._inflight or key in self._subject_backlog

    def present_detail(self,work,*,include_episodes=True):
        out=self.detail_artwork(self.enrich(work))
        out.update(self.home_presentation(out))
        overview=chinese(out.get('overview_zh'),overview=True) or self.local_overview(work) or self.local_overview(out)
        scope=self.tmdb_scope(work)
        if not overview and scope:
            kind,ident,season,episode=scope
            public=self.public_tmdb_data(kind,ident)
            if kind=='movie' or (season==1 and episode is None):
                overview=self.local_overview(public)
            if episode is None and season is not None:
                for row in public.get('seasons') or []:
                    if row.get('season_number')==season:
                        overview=self.local_overview(row) or overview
                        break
        bid=self.public_overview.valid_id((work.get('provider_ids') or {}).get('bangumi'))
        detail=self.detail_metadata(out,work,scope=scope,bangumi_id=bid,include_episodes=include_episodes)
        pending=bool(detail.pop('metadata_pending',False))
        if not overview and bid:
            overview=chinese(self.public_overview.cached(bid),overview=True)
            # A subject detail refresh fills the synopsis cache too.
            if not overview and not pending:
                pending=self.queue_public_presentation(bid,need_overview=True,need_poster=False)
        out['overviewZh']=overview
        out['metadata_pending']=bool(out.get('metadata_pending') or pending)
        out.update(detail)
        out.update(self.browse_facts(out))
        if not include_episodes:
            out.pop('episodes',None)
        ratings=getattr(self,'catalogue_ratings',None)
        if callable(ratings):out['ratings']=ratings(out)
        return out

    def detail_metadata(self,work,source=None,*,scope=None,bangumi_id='',include_episodes=True):
        """Project only exact provider metadata into the Seanime detail model.

        TMDB's season endpoint is scoped by ``scope``; the series response is
        used only for credits, production companies and explicitly related IDs.
        Bangumi relations are kept in their own ID namespace and are resolved to
        a local catalog ID only when that exact provider ID is present locally.
        """
        source=source or work
        scope=scope or self.tmdb_scope(work)
        public={}
        if scope:public=self.public_tmdb_data(scope[0],scope[1])
        season=scope[2] if scope and scope[0]=='tv' else None
        episode_scope=scope[3] if scope and scope[0]=='tv' else None
        result={}
        if include_episodes:
            rows=work.get('episodes') or []
            if not rows:rows=public.get('episodes') or []
            if scope and scope[0]=='tv' and scope[3] is None:
                # Prefer the exact season cache, including still paths, over
                # a stale catalogue payload that may only contain titles.
                cached_season=self.matching_tmdb_metadata(scope,self.store.cache_get(
                    self.tmdb_cache_key('tmdb:v3',scope),stale=True)) or {}
                if cached_season.get('episodes'):
                    rows=cached_season['episodes']
                if self.metadata.status()['tmdb_configured']:
                    result['metadata_pending']=self.queue_tmdb_title(scope,cached_season)
            episodes=self.episode_artwork_projection(work, self.detail_episodes(rows,season,episode_scope))
            episodes=self.apply_manual_episode_mappings(work.get('id') or work.get('canonical_id') or '',episodes,season)
            result['episodes']=episodes

        credits=work.get('credits') or {}
        if not any(credits.values()):credits=public.get('credits') or {}
        result['credits']=self.detail_credits(credits)
        for group in result['credits'].values():
            for person in group:
                person['profile_candidates']=self.image_candidates(self._artwork_scope_string(scope),'person',person.get('profile_candidates') or []) if scope else person.get('profile_candidates') or []
                for actor in person.get('voice_actors') or []:
                    actor['profile_candidates']=self.image_candidates(self._artwork_scope_string(scope),'person',actor.get('profile_candidates') or []) if scope else actor.get('profile_candidates') or []
        companies=work.get('production_companies') or public.get('production_companies') or []
        result['production_companies']=self.detail_companies(companies)

        # These are accepted only from an exact provider response.  No title
        # similarity or fuzzy matching is used to invent a relation.
        result['relations']=self.detail_related(work.get('relations') or public.get('relations') or [],'relation')
        result['recommendations']=self.detail_related(work.get('recommendations') or public.get('recommendations') or [],'recommendation')
        result['characters']=self.detail_characters(result['credits'],bangumi_id)

        if bangumi_id:
            cached=self.public_overview.cached_detail(bangumi_id)
            if cached:
                if include_episodes and not result.get('episodes') and cached.get('episodes') and (season is None or any(
                        row.get('season_number')==season for row in cached.get('episodes') if isinstance(row,dict))):
                    result['episodes']=self.episode_artwork_projection(work, self.detail_episodes(cached.get('episodes') or [],season,episode_scope))
                if type(cached.get('eps_count')) is int and cached['eps_count']>0:
                    result['bangumi_episode_count']=cached['eps_count']
                if not result['relations']:
                    result['relations']=self.detail_related(cached.get('relations') or [],'relation',namespace='bangumi')
                exact_characters=self.bangumi_characters(cached.get('characters') or [])
                if exact_characters:result['characters']=exact_characters
            if self.public_overview.should_refresh_detail(bangumi_id):
                pending=self.queue_public_detail(bangumi_id)
                result['metadata_pending']=bool(result.get('metadata_pending') or pending)
        return result

    @staticmethod
    def detail_episodes(rows,season=None,episode=None):
        result=[]
        for row in rows:
            normalized=normalize_episode(row,season=season)
            if not normalized:continue
            number=normalized['episode_number']
            row_season=normalized.get('season_number')
            if episode is not None and number!=episode:continue
            value={k:normalized.get(k) for k in ('id','season_number','episode_number','air_date','runtime','duration',
                'bangumi_episode_number','bangumi_episode_id','mapping_source','still_state','tmdb_id') if normalized.get(k) is not None}
            value['title_zh']=normalized.get('title_zh') or normalized.get('name') or normalized.get('title') or ''
            value['title']=normalized.get('title') or normalized.get('name') or ''
            value['overviewZh']=chinese(normalized.get('overviewZh'),overview=True) or Catalog.local_overview(normalized)
            still=normalized.get('still_url') or normalized.get('still') or normalized.get('still_path')
            value['still_url']=Metadata.artwork_url(still,'w780')
            result.append(value)
        result.sort(key=lambda item:item.get('bangumi_episode_number') or item.get('episode_number',0))
        return result

    def queue_episode_artwork(self,scope,source_url):
        """Warm one exact TMDB still without the poster textless gate."""
        if not scope or scope[0] != 'tv' or not source_url:
            return False
        cache_scope=self._artwork_scope_string(scope)
        key='artwork:episode:'+cache_scope
        cache=self.artwork_cache
        if cache.get(cache_scope,'episode'):
            return False
        safe=cache.allowed_url(source_url)
        if not safe or not cache.retry_due(cache_scope,'episode',safe):
            return False
        generation=cache.generation('episode')
        return self.pending_refresh(key,lambda:cache.put(cache_scope,'episode',safe,generation=generation))

    def episode_artwork_projection(self,work,episodes):
        """Return cached local still URLs while retaining exact remote fallback.

        The scope is always the confirmed TMDB series/season/episode mapping.
        A still URL is never associated by title resemblance, and a missing
        cache item is allowed to use its exact public TMDB URL until the
        bounded background cache warm completes.
        """
        base=self.tmdb_scope(work or {})
        if not base or base[0] != 'tv':
            return [{**item,'still_url':'','still_candidates':[],'still_state':'MAPPING_AMBIGUOUS'} for item in (episodes or [])]
        result=[]
        for item in episodes or []:
            if item.get('still_state')=='MAPPING_AMBIGUOUS':
                result.append({**item,'still_url':'','still_candidates':[]});continue
            number=item.get('episode_number')
            season=item.get('season_number') if isinstance(item.get('season_number'),int) else base[2]
            if (type(number) is not int or number<1 or type(season) is not int or (season!=base[2] and not (item.get('bangumi_episode_id') and item.get('mapping_source') in {'open-ani','manual'}))
                    or (base[3] is not None and number!=base[3])
                    or (item.get('tmdb_id') is not None and str(item['tmdb_id'])!=base[1])):
                result.append({**item,'still_url':'','still_candidates':[],'still_state':'MAPPING_AMBIGUOUS'});continue
            scope=(base[0],base[1],season,number)
            cache_scope=self._artwork_scope_string(scope)
            cached=self.artwork_cache.get(cache_scope,'episode')
            value=dict(item)
            raw=Metadata.artwork_url(value.get('still_url'),'w780')
            value['still_url']=raw
            if cached:
                value['still_url']='/api/artwork/'+urllib.parse.quote(cached['cache_key'],safe='')
                value['still_cache_key']=cached['cache_key']
                value['still_cached']=True
                value['still_state']='CACHED'
            else:
                value['still_cached']=False
                cache_row=self.store.one('SELECT state,error_code FROM artwork_cache WHERE cache_key=?', (self.artwork_cache.key(cache_scope,'episode'),))
                if not raw:
                    value['still_state']='NO_STILL'
                elif cache_row and cache_row.get('state') in {'error','stale'} and cache_row.get('error_code'):
                    value['still_state']='UPSTREAM_ERROR'
                    value['still_error']=cache_row['error_code']
                else:
                    value['still_state']='UNFETCHED'
                self.queue_episode_artwork(scope,raw)
            value['still_candidates']=list(dict.fromkeys(url for url in (value.get('still_url'),raw) if url))
            result.append(value)
        return result

    @staticmethod
    def detail_companies(rows):
        result=[]
        for row in rows:
            if isinstance(row,str):name=row.strip();item={'name':name}
            elif isinstance(row,dict):
                name=str(row.get('name') or '').strip();item={'id':row.get('id'),'name':name,'logo_url':Metadata.artwork_url(row.get('logo_url') or row.get('logo_path'),'w185')}
            else:continue
            if name and name not in {item.get('name') for item in result}:result.append(item)
        return result[:12]

    @staticmethod
    def detail_credits(credits):
        result={'cast':[],'crew':[]}
        for group in ('cast','crew'):
            for row in credits.get(group) or []:
                if not isinstance(row,dict):continue
                name=str(row.get('name') or row.get('original_name') or '').strip()
                if not name:continue
                item={'id':row.get('id'),'name':name,'character':row.get('character') or row.get('job') or '',
                      'profile_url':Metadata.artwork_url(row.get('profile_url') or row.get('profile_path'),'w185')}
                voices=row.get('voice_actors') or row.get('voices') or row.get('voice') or []
                if isinstance(voices,dict):voices=[voices]
                item['voice_actors']=[{'id':v.get('id'),'name':v.get('name') or v.get('original_name') or '',
                                       'profile_url':Metadata.artwork_url(v.get('profile_url') or v.get('profile_path'),'w185')}
                                      for v in voices if isinstance(v,dict) and (v.get('name') or v.get('original_name'))]
                item['profile_candidates']=[item['profile_url']] if item['profile_url'] else []
                for actor in item['voice_actors']:
                    actor['profile_candidates']=[actor['profile_url']] if actor['profile_url'] else []
                result[group].append(item)
        return result

    def detail_characters(self,credits,bangumi_id=''):
        result=[]
        for row in credits.get('cast') or []:
            if not row.get('character') and not row.get('voice_actors'):continue
            # TMDB cast photos are actor portraits, not character artwork.  Keep
            # them in the cast section and only attach a character image when the
            # exact Bangumi character endpoint supplies one.
            result.append({'id':row.get('id'),'name':row.get('character') or row.get('name') or '',
                           'profile_url':'','profile_candidates':[],'voice_actors':row.get('voice_actors') or []})
        return result[:24]

    def bangumi_characters(self,rows):
        result=[]
        roles={'主角':1,'配角':2,'客串':3,'闲角':4}
        for row in rows:
            if not isinstance(row,dict):continue
            name=(row.get('name_cn') or row.get('name') or '').strip()
            if not name:continue
            image=(row.get('images') or {}).get('large') or (row.get('images') or {}).get('medium')
            voices=[]
            for actor in row.get('actors') or row.get('voice_actors') or []:
                if isinstance(actor,dict) and (actor.get('name') or actor.get('name_cn')):
                    actor_image=(actor.get('images') or {}).get('large') or (actor.get('images') or {}).get('medium')
                    voices.append({'id':actor.get('id'),'name':actor.get('name_cn') or actor.get('name'),
                                   'profile_url':self.public_overview.image_url(actor_image)})
            role=str(row.get('relation') or '')
            result.append({'id':row.get('id'),'name':name,'role':role if role in roles else '',
                           'profile_url':self.public_overview.image_url(image),'voice_actors':voices})
        for item in result:
            item['profile_candidates']=[item['profile_url']] if item['profile_url'] else []
            for actor in item['voice_actors']:
                actor['profile_candidates']=[actor['profile_url']] if actor['profile_url'] else []
        for item in result:
            if str(item.get('id') or '').isdigit():
                item['profile_candidates']=self.image_candidates('bgm:character:'+str(item['id']),'person',item['profile_candidates'])
            for actor in item['voice_actors']:
                if str(actor.get('id') or '').isdigit():
                    actor['profile_candidates']=self.image_candidates('bgm:person:'+str(actor['id']),'person',actor['profile_candidates'])
        result.sort(key=lambda item:roles.get(item['role'],5))
        return result[:24]

    def detail_related(self,rows,kind,namespace='tmdb'):
        candidates=[]
        for row in rows[:48]:
            if not isinstance(row,dict):continue
            ident=str(row.get('id') or row.get('tmdb_id') or row.get('subject_id') or '')
            if ident.isdigit():candidates.append((ident,row))
        matches=self.resolve_related(namespace,{ident for ident,_ in candidates})
        result=[]
        for provider_id,row in candidates:
            local=matches.get(provider_id)
            title=str(row.get('title_zh') or row.get('name_cn') or row.get('title') or row.get('name') or '').strip()
            if not title and local:title=str(local.get('homeTitle') or local.get('title') or '')
            if not title:continue
            image=''
            if namespace!='bangumi':
                image=Metadata.artwork_url(row.get('poster_url') or row.get('poster_path'),'w500')
            if local and self.demonstrably_live_action(local):continue
            if kind=='recommendation' and namespace=='tmdb' and not local and 16 not in (row.get('genre_ids') or []):continue
            released=self._verified_date(row.get('first_air_date') or row.get('release_date') or row.get('date'))
            strict=self.textless_artwork(local,'poster') if local else {
                'url':'','cache_key':'','verified':False,'placeholder':True,
                'reason':'ARTWORK_MAPPING_REQUIRED'}
            presentation=self.home_presentation(local) if local and hasattr(self,'store') else {}
            facts=self.browse_facts(local) if local and hasattr(self,'store') else {}
            rel_scope=f"{'movie' if row.get('media_type')=='movie' else 'tv'}:{provider_id}"
            external_posters=self.image_candidates(rel_scope,'poster',[image]) if image else []
            local_posters=presentation.get('poster_candidates') or []
            result.append({'id':local.get('id','') if local else '','provider_id':str(provider_id),'title':title,
                           'relation':row.get('relation') or row.get('type_name') or kind,
                           'poster_url':local_posters[0] if local_posters else image,'textlessPoster':strict['url'],
                           'poster_candidates':local_posters or external_posters,
                           'backdrop_candidates':presentation.get('backdrop_candidates') or [],
                           'logo_candidates':presentation.get('logo_candidates') or [],
                           'textlessPosterState':strict,
                           'bangumi_id':self.browse_subject(local) or None if local else None,
                           'ratings':self.catalogue_ratings(local) if local else {},
                           'genres':local.get('genres') if local else [],
                           'status':facts.get('status',local.get('status')) if local else None,
                           'release_season':local.get('release_season') if local else None,
                           'year':(local or {}).get('year') or (int(released[:4]) if released else None)})
            if len(result)>=18:break
        return result

    def resolve_related(self,namespace,provider_ids):
        if not provider_ids:return {}
        source='bangumi' if namespace=='bangumi' else 'tmdb'
        args=tuple(provider_ids)
        marks=','.join('?' for _ in args)
        if not hasattr(self,'store'):
            rows=self.all_works()
        elif source=='bangumi':
            rows=self.seed_rows(f"WHERE CAST(json_extract(payload,'$.provider_ids.bangumi') AS TEXT) IN ({marks})",args,500)
        else:
            rows=self.seed_rows(f"""WHERE CAST(json_extract(payload,'$.provider_ids.tmdb') AS TEXT) IN ({marks})
                OR CAST(json_extract(payload,'$.tmdb_id') AS TEXT) IN ({marks})""",args+args,500)
        matches={}
        for row in rows:
            if row.get('tmdb_link_conflict'):continue
            ident=str((row.get('provider_ids') or {}).get(source) or (row.get('tmdb_id') if source=='tmdb' else '') or '')
            if ident in provider_ids:matches.setdefault(ident,{})[row['id']]=row
        # Expose navigation only if the exact identity has one local work.
        return {ident:next(iter(values.values())) for ident,values in matches.items() if len(values)==1}

    def queue_public_detail(self,bangumi_id):
        key='bangumi:subject:'+str(bangumi_id)
        return self.pending_refresh(key,lambda:self.public_overview.refresh_detail(bangumi_id),queue_subject=True)

    def decorate(self,item,*,known=None,lookup=True):
        bid=str(item.get('bangumiId') or item.get('mikan_id') or '')
        if known is None:
            rows=self.seed_rows('WHERE mikan_id=?',(bid,)) if lookup and bid.isdigit() else []
            known=self.mikan_work(rows)
        out={**known,**{k:v for k,v in item.items() if v is not None and v!='' and not (k in {'episodes','seasons'} and not v)}}
        if urllib.parse.urlsplit(str(known.get('poster_url') or '')).hostname=='image.tmdb.org':out['poster_url']=out['image']=known['poster_url']
        out.setdefault('image',out.get('poster_url',''));out.setdefault('poster_url',out.get('image',''))
        if bid.isdigit():
            out.setdefault('mikan_id',bid);out.setdefault('id','mikan:'+bid)
        for value in [item.get('image'),item.get('poster_url'),out.get('image'),out.get('poster_url')]:
            if isinstance(value,str) and urllib.parse.urlsplit(value).path.lower().startswith('/images/bangumi/'):
                out['mikan_poster_url']=value;break
        # Mikan's square thumbnails crop portrait artwork. Preserve the source
        # aspect ratio while retaining its width/format optimization.
        origin=urllib.parse.urlsplit(self.config.mikan_url)
        for key in ('image','poster_url','mikan_poster_url'):
            value=out.get(key)
            if not isinstance(value,str):continue
            url=urllib.parse.urlsplit(html.unescape(value))
            if (not url.netloc or url.netloc==origin.netloc) and url.path.lower().startswith('/images/bangumi/'):
                if not url.netloc:url=urllib.parse.urlsplit(urllib.parse.urljoin(self.config.mikan_url,value))
                query=[(k,v) for k,v in urllib.parse.parse_qsl(url.query,keep_blank_values=True) if k.lower()!='height']
                out[key]=urllib.parse.urlunsplit(url._replace(query=urllib.parse.urlencode(query)))
        out.setdefault('canonical_id',out.get('id',''));out['inLibrary']=False;out['playable']=False
        return out

    @staticmethod
    def tmdb_scope(work):
        provider_id=(work.get('provider_ids') or {}).get('tmdb')
        ident=work.get('tmdb_id') or provider_id
        mapping=work.get('tmdb_mapping') or {}
        status=mapping.get('status')
        if not str(ident or '').isdigit() or work.get('tmdb_link_conflict'):return None
        if any(value is not None and str(value)!=str(ident) for value in (mapping.get('id'),provider_id)):return None
        if status not in {None,'linked','episode_scope'}:return None
        kind=mapping.get('type') or ('movie' if work.get('media_type')=='movie' else 'tv')
        if kind=='movie' and status!='episode_scope':return kind,str(ident),None,None
        if kind!='tv':return None
        season=mapping.get('season',work.get('tmdb_season'))
        if type(season) is not int or season<0:return None
        episode=mapping.get('episode') if status=='episode_scope' else None
        if status=='episode_scope' and (type(episode) is not int or episode<1):return None
        if episode is not None and season>0 and str(work.get('format') or '').upper() in {'TV','TV_SHORT','ONA'}:
            episode=None
        return kind,str(ident),season,episode

    def mikan_work(self,rows,bangumi_id=None):
        if bangumi_id:
            rows=[row for row in rows if str((row.get('provider_ids') or {}).get('bangumi'))==bangumi_id]
        if len(rows)==1:return rows[0]
        # A shared Mikan ID does not identify a season or a film.
        scopes={(self.tmdb_scope(row),row.get('tmdb_id'),row.get('tmdb_season')) for row in rows}
        subjects={str((row.get('provider_ids') or {}).get('bangumi') or '') for row in rows}
        if len(scopes)==len(subjects)==1 and '' not in subjects:
            return rows[0]
        return {}

    @staticmethod
    def tmdb_cache_key(prefix,scope):
        return prefix+':'+':'.join(str(part) for part in scope if part is not None)

    def tmdb_work(self,kind,ident,season):
        rows=self.seed_rows("WHERE CAST(json_extract(payload,'$.tmdb_id') AS TEXT)=?",(str(ident),))
        works={}
        for row in rows:
            scope=self.tmdb_scope(row)
            if scope and scope[:2]==(kind,str(ident)) and scope[3] is None and (season is None or scope[2]==season):
                works.setdefault(scope,row)
        return self.enrich(next(iter(works.values()))) if len(works)==1 else None

    def public_tmdb_data(self,kind,ident):
        with self._lock:
            if self._public_tmdb is None:
                self._public_tmdb={}
                original_titles=self.seed.with_name('tmdb-original-titles.json')
                if original_titles.is_file():
                    self._original_titles=json.loads(original_titles.read_text(encoding='utf-8'))
                for row in self.seed_query("SELECT external_id,payload FROM provider_metadata WHERE provider IN ('TMDB','TMDB_DETAIL') ORDER BY provider"):
                    data=json.loads(row['payload'])
                    if str(data.get('tmdb_id') or data.get('id'))!=row['external_id']:continue
                    media=data.get('media_type') or ('tv' if data.get('name') or data.get('first_air_date') else 'movie' if data.get('release_date') else '')
                    if media=='series':media='tv'
                    if media in {'tv','movie'}:
                        self._public_tmdb.setdefault((media,row['external_id']),{}).update(data)
                logos=self.seed.with_name('tmdb-japanese-logos.json')
                self._public_logos=json.loads(logos.read_text(encoding='utf-8')) if logos.is_file() else {}
                self._public_season_posters={}
                for row in self.seed_query('SELECT cache_key,payload FROM season_artwork'):
                    data=json.loads(row['payload'])
                    if data.get('status')=='RESOLVED' and row['cache_key'].endswith(':'+str(data.get('season_number'))):
                        self._public_season_posters[row['cache_key']]=data.get('season_poster_url')
            return self._public_tmdb.get((kind,ident),{})

    def tmdb_display(self,work):
        scope=self.tmdb_scope(work)
        if not scope:return ''
        kind,ident,season,episode=scope
        data=self.public_tmdb_data(kind,ident)
        with self._lock:
            if self._live_titles is None:
                rows=self.store.all("SELECT key,payload FROM catalog_cache WHERE key LIKE 'tmdb:display:v1:%'")
                self._live_titles={row['key']:json.loads(row['payload']) for row in rows}
            live=self._live_titles.get(self.tmdb_cache_key('tmdb:display:v1',scope))
        if live:return without_first_season(live) if season==1 else live
        series=(data.get('name') or data.get('title') or data.get('original_name') or data.get('original_title')
                or self._original_titles.get(kind,{}).get(ident,''))
        if not series:return ''
        if episode is not None:
            item=next((item for item in data.get('episodes') or [] if item.get('season_number')==season and
                       item.get('episode_number')==episode),{})
            return Metadata.episode_display_title(series,season,episode,item.get('name') or item.get('title'))
        season_title=next((s.get('name') for s in data.get('seasons') or [] if s.get('season_number')==season),'')
        return Metadata.display_title(series,season,season_title)

    def queue_tmdb_title(self,scope,cached=None):
        kind,ident,season,episode=scope
        key=self.tmdb_cache_key('tmdb:v3',scope)
        fresh=self.matching_tmdb_metadata(scope,self.store.cache_get(key))
        # A successful title refresh from an older build may have no episode
        # stills.  Treat that as incomplete metadata and refresh the exact
        # season instead of considering the cache permanently complete.
        if fresh is not None:
            rows=fresh.get('episodes') or [] if isinstance(fresh,dict) else []
            needs_stills=(kind=='tv' and episode is None and isinstance(fresh,dict) and not fresh.get('episode_artwork_checked') and
                          (not rows or any(not Metadata.artwork_url(row.get('still_url') or row.get('still') or row.get('still_path'),'w780')
                                           for row in rows if isinstance(row,dict))))
            needs_season_artwork=(kind=='tv' and episode is None and isinstance(fresh,dict)
                                  and not fresh.get('episode_artwork_checked') and 'season_artwork' not in fresh)
            if not needs_stills and not needs_season_artwork:return False
            if cached is None:cached=fresh
        if cached is None:cached=self.matching_tmdb_metadata(scope,self.store.cache_get(key,stale=True))
        def refresh():
            try:result=self.metadata.title(kind,ident,season,episode=episode) if episode is not None else self.metadata.title(kind,ident,season)
            except AppError:
                if not self._closed:self.store.cache_set(key,{**(cached or {}),'episode_artwork_checked':True},300)
                return
            if self._closed:return
            if not result.get('overview_zh') and cached and cached.get('overview_zh'):
                result['overview_zh']=cached['overview_zh']
            if result.get('tmdbTitle'):
                label_key=self.tmdb_cache_key('tmdb:display:v1',scope)
                self.store.cache_set(label_key,result['tmdbTitle'],86400)
                with self._lock:
                    if self._live_titles is not None:self._live_titles[label_key]=result['tmdbTitle']
                    self._search_index=None
            rows=result.get('episodes') or []
            complete_stills=bool(rows) and all(Metadata.artwork_url(row.get('still_url') or row.get('still') or row.get('still_path'),'w780')
                                               for row in rows if isinstance(row,dict))
            ttl=86400 if result.get('overview_zh') and (kind!='tv' or complete_stills) else 3600
            self.store.cache_set(key,{**result,'episode_artwork_checked':True},ttl)
        return self.pending_refresh(key,refresh)

    def enrich(self,work):
        scope=self.tmdb_scope(work)
        out={k:v for k,v in work.items() if k!='tmdbTitle'}
        if not scope:return out
        kind,ident,season,episode=scope
        key=self.tmdb_cache_key('tmdb:v3',scope)
        title=self.tmdb_display(work)
        if title:out['tmdbTitle']=title
        if season is not None:
            out['defaultSeason']=season
            out['tmdb_season']=season
            out['seasons']=[item for item in work.get('seasons') or [] if item.get('season_number')==season and episode is None]
            out['episodes']=[item for item in work.get('episodes') or [] if item.get('season_number')==season and
                             (episode is None or item.get('episode_number')==episode)]
        cached=self.matching_tmdb_metadata(scope,self.store.cache_get(key,stale=True))
        if cached is None and episode is None:
            old=self.store.cache_get(f'tmdb:v2:{kind}:{ident}:{season if season is not None else 1}',stale=True)
            if old and str(old.get('tmdb_id'))==ident and (kind=='movie' or old.get('defaultSeason')==season):
                name=next((s.get('name') for s in old.get('seasons') or [] if s.get('season_number')==season),'')
                cached={**old,'tmdbTitle':Metadata.display_title(old.get('title'),season,name)}
                if kind=='tv':cached.pop('ratings',None)
        pending=self.metadata.status()['tmdb_configured'] and self.queue_tmdb_title(scope,cached)
        if not cached:return {**out,'metadata_pending':pending}
        if cached.get('title'):out['series_title']=cached['title']
        if cached.get('tmdbTitle'):out['tmdbTitle']=cached['tmdbTitle']
        for field in ['poster_url','backdrop_url','overview','overview_zh','genres','episodes','seasons','credits',
                      'production_companies','relations','recommendations','known_seasons','season_episode_count','series_status']:
            if field=='credits' and not any((cached.get('credits') or {}).values()):continue
            if cached.get(field):out[field]=cached[field]
        if out.get('poster_url'):out['image']=out['poster_url']
        out['ratings']={**(work.get('ratings') or {}),**(cached.get('ratings') or {})}
        out['metadata_pending']=pending
        return out

    @staticmethod
    def tmdb_artwork_identity(work):
        provider=(work.get('provider_ids') or {}).get('tmdb')
        ident=work.get('tmdb_id') or provider
        mapping=work.get('tmdb_mapping') or {}
        if not str(ident or '').isdigit() or work.get('tmdb_link_conflict') or mapping.get('status')=='multiple_works':return None
        if any(value is not None and str(value)!=str(ident) for value in (provider,mapping.get('id'))):return None
        kind=mapping.get('type') or ('movie' if work.get('media_type')=='movie' else 'tv')
        return (kind,str(ident)) if kind in {'movie','tv'} else None

    def queue_tmdb_artwork(self,identity,cached=None):
        kind,ident=identity
        key=self.tmdb_cache_key('tmdb:artwork:v1',identity)
        if self.store.cache_get(key) is not None:return False
        if cached is None:cached=self.store.cache_get(key,stale=True) or {}
        def refresh():
            try:result=self.metadata.artwork(kind,ident)
            except AppError:
                if not self._closed:self.store.cache_set(key,cached,300)
                return
            if self._closed:return
            if not result.get('backdrops'):result['backdrops']=cached.get('backdrops',[])
            if not result.get('textless_posters'):result['textless_posters']=cached.get('textless_posters',[])
            if not result.get('ja_posters'):result['ja_posters']=cached.get('ja_posters',[])
            if not result.get('logos') and cached.get('logo_language')=='ja':
                result['logos']=cached.get('logos',[])
                result['logo_language']='ja' if result['logos'] else None
            ttl=86400 if result.get('logos') and result.get('backdrops') else 1800
            self.store.cache_set(key,result,ttl)
        return self.pending_refresh(key,refresh)

    def detail_artwork(self,work):
        out={**work,'detail_artwork':{'backdrops':[],'logos':[],'logo_language':None}}
        identity=self.tmdb_artwork_identity(work)
        if not identity:return out
        kind,ident=identity
        public=self.public_tmdb_data(kind,ident)
        key=f'tmdb:artwork:v1:{kind}:{ident}'
        cached=self.store.cache_get(key,stale=True) or {}
        pending=self.metadata.status()['tmdb_configured'] and self.queue_tmdb_artwork(identity,cached)
        logos=cached.get('logos',[]) if cached.get('logo_language')=='ja' else []
        reviewed=self.reviewed_logos(work,identity)
        if reviewed is not None:
            logos=reviewed
        elif not logos:
            seed_key=f'tmdb:artwork:seed:v2:{kind}:{ident}'
            seed=self.store.cache_get(seed_key)
            if seed is None:
                candidates=[{'language':'ja','url':url} for url in self._public_logos.get(f'{kind}:{ident}',[])]
                sources=[work]
                sources.extend(json.loads(r['payload']) for r in self.seed_query("SELECT payload FROM works WHERE CAST(json_extract(payload,'$.tmdb_id') AS TEXT)=? AND json_type(payload,'$.logos')='array' LIMIT 20",(str(ident),)))
                sources.extend(json.loads(r['payload']) for r in self.seed_query("SELECT payload FROM provider_metadata WHERE provider='TMDB_DETAIL' AND external_id=?",(str(ident),)))
                for source in sources:
                    source_kind='movie' if (source.get('tmdb_mapping') or {}).get('type')=='movie' or source.get('media_type')=='movie' else 'tv'
                    if source_kind!=kind or source.get('tmdb_link_conflict'):continue
                    candidates.extend((source.get('images') or source).get('logos') or [])
                seed=self.metadata.select_artwork({'logos':candidates})
                self.store.cache_set(seed_key,seed,86400)
            logos=seed.get('logos',[]) if seed.get('logo_language')=='ja' else []
        backdrops=self.browse_backdrop_candidates(work)
        if reviewed is None:logos=self.scoped_logos(work,identity,logos,public)
        out['detail_artwork']={'backdrops':backdrops,'logos':logos,'logo_language':'ja' if logos else None,
                               'tmdb_id':int(ident),'media_type':kind}
        # Keep the legacy gallery for compatibility, but expose the strict
        # cache-backed projections for the new UI.  A missing reviewed item is
        # represented as a placeholder state rather than a text-bearing URL.
        out['textlessPosterState']=self.textless_artwork(work,'poster')
        out['textlessBackdropState']=self.textless_artwork(work,'backdrop')
        out['textlessPoster']=out['textlessPosterState']['url']
        out['textlessBackdrop']=out['textlessBackdropState']['url']
        out['metadata_pending']=bool(work.get('metadata_pending') or pending)
        return out

    def reviewed_logos(self,work,identity):
        kind,ident=identity
        if kind!='tv':return None
        scope=self.tmdb_scope(work)
        season=scope[2] if scope and scope[:2]==identity else None
        with self._lock:
            if self._logo_scopes is None:
                path=self.seed.with_name('tmdb-logo-scopes.json')
                self._logo_scopes=(json.loads(path.read_text(encoding='utf-8')).get('series') or {}) if path.is_file() else {}
            entry=self._logo_scopes.get('tv:'+ident)
        if entry is not None:
            generic=entry.get('generic') or []
            specific=(entry.get('seasons') or {}).get(str(season),[]) if season is not None else []
            return list(dict.fromkeys(url for value in [*specific,*generic] if (url:=self.metadata.artwork_url(value))))
        return None

    def scoped_logos(self,work,identity,candidates,public=None):
        """A series-wide TV logo gallery cannot confirm a season or story arc."""
        kind,ident=identity
        if kind!='tv':return candidates
        reviewed=self.reviewed_logos(work,identity)
        if reviewed is not None:return reviewed
        scope=self.tmdb_scope(work)
        season=scope[2] if scope and scope[:2]==identity else None
        if season is None or not candidates:return []
        known={n for n in work.get('known_seasons') or [] if type(n) is int and n>0}
        known.add(season)
        public=public or {}
        if any(n>1 for n in known) or len(known)>1 or int(public.get('number_of_seasons') or 0)>1:return []
        with self._lock:
            if self._seed_logo_seasons is None:
                index={}
                # Scope selection only needs identity fields, even when the
                # seed row contains hundreds of episodes or credit entries.
                for row in self.seed_query("""SELECT json_object(
                    'tmdb_id',json_extract(payload,'$.tmdb_id'),
                    'provider_ids',json_object('tmdb',json_extract(payload,'$.provider_ids.tmdb')),
                    'tmdb_mapping',json_extract(payload,'$.tmdb_mapping'),
                    'tmdb_season',json_extract(payload,'$.tmdb_season'),
                    'tmdb_link_conflict',json_extract(payload,'$.tmdb_link_conflict'),
                    'media_type',json_extract(payload,'$.media_type'),
                    'format',json_extract(payload,'$.format')) AS payload
                    FROM works WHERE json_extract(payload,'$.tmdb_id') IS NOT NULL"""):
                    item=json.loads(row['payload'])
                    linked=self.tmdb_scope(item)
                    if linked and linked[0]=='tv' and linked[2]>0:
                        index.setdefault(linked[1],set()).add(linked[2])
                self._seed_logo_seasons=index
            seed_cached=self._seed_logo_seasons.get(ident) or set()
            cached=self._logo_seasons.get(ident)
        if cached is None:
            rows=self.store.all("SELECT payload FROM catalog_works WHERE CAST(json_extract(payload,'$.tmdb_id') AS TEXT)=?",(ident,))
            cached=set(seed_cached)
            for row in rows:
                linked=self.tmdb_scope(json.loads(row['payload']))
                if linked and linked[:2]==identity and linked[2]>0:cached.add(linked[2])
            with self._lock:self._logo_seasons[ident]=cached
        known.update(cached)
        if any(n>1 for n in known) or len(known)>1:return []
        return candidates

    def person(self,ident):
        if not str(ident).isdigit():raise AppError('NOT_FOUND','人物不存在',404)
        key='person:catalog:'+str(ident);cached=self.store.cache_get(key)
        if cached is not None:return cached
        result={}
        for group in ['cast','crew']:
            rows=self.seed_query("SELECT j.value FROM works w, json_each(w.payload,'$.credits."+group+"') j WHERE CAST(json_extract(j.value,'$.id') AS TEXT)=? LIMIT 1",(str(ident),))
            if not rows:continue
            value=json.loads(rows[0]['value'])
            result={'id':int(ident),'name':value.get('name') or value.get('original_name') or '',
                    'profile_url':value.get('profile_url') or self.metadata.image(value.get('profile_path'),'w185'),
                    'known_for_department':value.get('department') or ('Acting' if group=='cast' else ''),'biography':''}
            break
        self.store.cache_set(key,result,86400 if result else 600);return result

    def search(self,term,*,limit=100,offset=0,**options):
        term=str(term).strip()[:200]
        options={key:value for key,value in options.items() if value not in (None,'')}
        if not term and not options:return {'query':'','results':[],'count':0}
        with self._lock:
            if self._search_index is None:
                self._search_index=fuzzy.build_index(({**row,'tmdbTitle':self.tmdb_display(row)} for row in self.all_works()))
            index=self._search_index
        items=fuzzy.search(index,term,limit=offset+limit+1,options=options)
        identities={}
        for row in items:
            ident=str(row.get('canonical_id') or row.get('id') or row.get('mikan_id'))
            if ident not in identities:identities[ident]=row
        items=list(identities.values())[offset:offset+limit]
        values=self.browse_cache_values(items)
        results=[{**self.summary(row),**self.home_presentation(row,cache_values=values,touch=False),
                  'bangumi_id':self.browse_subject(row) or None} for row in items]
        return {'query':term,'results':results,'count':len(results),'refreshing':False,
                'next_offset':offset+limit if len(identities)>offset+limit else None}

    def mikan_detail(self,bid,subgroup_id=None,expanded=False,*,recheck=False):
        if not str(bid).isdigit():raise AppError('INVALID_MIKAN_ID','蜜柑作品标识不正确')
        path='/Home/Bangumi/'+str(bid)
        page=self.fetch(path,binary=True).decode('utf-8','replace') if recheck else self.fetch(path,600)
        title_match=re.search(r'<p[^>]*class=["\']bangumi-title["\'][^>]*>([\s\S]*?)</p>',page)
        title=parser._mikan_plain_text(title_match.group(1)) if title_match else ''
        if not title:raise ProviderError('MIKAN_DETAIL_UNAVAILABLE','作品加载失败，请重试')
        poster=''
        for tag in re.findall(r'<[a-z][^>]*>',page,re.I):
            attributes=parser._mikan_tag_attributes(tag)
            if 'bangumi-poster' not in attributes.get('class','').split():continue
            match=re.search(r'url\(\s*[\"\']?([^\)\"\']+)',attributes.get('style',''),re.I)
            poster=urllib.parse.urljoin(self.config.mikan_url,(match.group(1) if match else attributes.get('data-src') or attributes.get('src') or '').strip())
            if poster:break
        matches=list(re.finditer(r'<div[^>]*class=["\']subgroup-text["\'][^>]*id=["\'](\d+)["\'][^>]*>',page));groups=[]
        for i,m in enumerate(matches):
            sg=m.group(1)
            chunk=page[m.end():matches[i+1].start() if i+1<len(matches) else len(page)]
            header=chunk.split('class="mikan-rss"',1)[0][:1500]
            publisher=re.search(r'<a[^>]*href=["\']/Home/PublishGroup/(\d+)["\'][^>]*>([\s\S]*?)</a>',header)
            group_name=re.search(r'<a[^>]*class=["\'][^"\']*text-muted[^"\']*["\'][^>]*>([^<]+)</a>',header)
            leading=parser._mikan_plain_text(re.split(r'<(?:a|span|div)\b',header,1,flags=re.I)[0]).strip()
            name=parser._mikan_plain_text(publisher[2]) if publisher else leading or (html.unescape(group_name[1]).strip() if group_name else '字幕组 '+sg)
            source=chunk
            expandable='js-expand-episode' in chunk
            if expanded and (not subgroup_id or str(subgroup_id)==sg) and expandable:
                endpoint='/Home/ExpandEpisodeTable?'+urllib.parse.urlencode({'bangumiId':bid,'subtitleGroupId':sg,'take':500})
                source=self.fetch(endpoint,binary=True).decode('utf-8','replace') if recheck else self.fetch(endpoint,600)
            resources=parser.parse_mikan_table_rows(source)
            for r in resources:
                if r.get('torrentUrl'):r['torrentUrl']=self.config.mikan_url+urllib.parse.urlsplit(r['torrentUrl']).path
                r['subgroupId']=sg;r['subgroupName']=name
                r['release']=parse_release(r['title'],sg,name)
            groups.append({'subgroupId':sg,'subgroupName':name,'publisherId':publisher[1] if publisher else '', 'resources':resources,'resourceCount':len(resources),'status':'normal','expandable':expandable})
        with self.store.transaction() as db:
            for group in groups:
                db.execute('INSERT INTO work_groups VALUES(?,?,?,?) ON CONFLICT(bangumi_id,group_id) DO UPDATE SET name=excluded.name,seen_at=excluded.seen_at',(str(bid),group['subgroupId'],group['subgroupName'],time.time()))
                db.execute('DELETE FROM group_publishers WHERE bangumi_id=? AND group_id=?',(str(bid),group['subgroupId']))
                if group['publisherId']:db.execute('INSERT INTO group_publishers VALUES(?,?,?)',(str(bid),group['subgroupId'],group['publisherId']))
                for resource in group['resources']:
                    resource_hash=str(resource.get('resourceHash') or '').lower()
                    if re.fullmatch(r'[a-f0-9]{40}',resource_hash):db.execute('INSERT INTO release_sources VALUES(?,?,?,?) ON CONFLICT(resource_hash,bangumi_id,group_id) DO UPDATE SET seen_at=excluded.seen_at',(resource_hash,str(bid),group['subgroupId'],time.time()))
        provider_ids={}
        match=re.search(r'https?://(?:bgm\.tv|bangumi\.tv|chii\.in)/subject/(\d+)',page)
        if match:provider_ids['bangumi']=match[1]
        known=self.mikan_work(self.seed_rows('WHERE mikan_id=?',(str(bid),)),provider_ids.get('bangumi'))
        result=self.decorate({'bangumiId':str(bid),'mikan_id':str(bid),'mikanBangumiId':str(bid),
                              'title':title,'image':poster,'poster_url':poster,'subgroups':groups,'subgroupsCount':len(groups),'episodes':[],
                              'source':'MIKAN'},known=known)
        result['provider_ids']={**result.get('provider_ids',{}),**provider_ids}
        result.setdefault('media_type','series')
        return result

    def mikan_resource_snapshot(self,bid,subgroup='',*,recheck=False):
        """Initial rows are available from one page; expand only a selected subtitle group."""
        if not re.fullmatch(r'[1-9]\d{0,11}',str(bid)) or (subgroup and not re.fullmatch(r'\d{1,12}',str(subgroup))):
            raise AppError('INVALID_SOURCE','蜜柑作品或字幕组标识无效')
        def load():
            if not self._release_slots.acquire(timeout=4):
                raise ProviderError('MIKAN_BUSY','蜜柑请求较多，请稍后重试')
            try:
                if recheck:return self.mikan_detail(bid,subgroup or None,expanded=bool(subgroup),recheck=True)
                return self.mikan_detail(bid,subgroup or None,expanded=bool(subgroup))
            finally:self._release_slots.release()
        detail,state=self._release_cache.get((str(bid),str(subgroup)),load,ttl=90,stale=300,refresh=recheck)
        groups=detail.get('subgroups') or []
        return [group for group in groups if not subgroup or str(group['subgroupId'])==str(subgroup)],groups,state

    def resources(self,ident,bid=None,subgroup=None):
        work=self.work(ident) if ident else {}
        source_id=str(bid or work.get('mikan_id') or work.get('mikanBangumiId') or '')
        if not source_id and str(ident).isdigit():source_id=str(ident)
        if not source_id:
            return {'work_id':ident,'source_required':True,'title':work.get('title',''),'groups':[]}
        detail=self.mikan_detail(source_id,subgroup,True)
        groups=[g for g in detail['subgroups'] if not subgroup or g['subgroupId']==str(subgroup)]
        return {'work_id':ident or source_id,'bangumi_id':source_id,'title':detail['title'],'source_required':False,'groups':groups}

    def resolve_resource(self,body):
        ident=str(body.get('work_id') or body.get('bangumi_id') or '')
        result=self.resources(ident,body.get('bangumi_id'),body.get('subgroup_id'))
        wanted=str(body.get('resource_hash') or '').lower()
        matches=[r for g in result['groups'] for r in g['resources'] if str(r.get('resourceHash','')).lower()==wanted]
        if len(matches)!=1:raise AppError('RESOURCE_NOT_FOUND','请选择资源',409)
        r=matches[0]
        magnet=r.get('magnetUrl')
        if not magnet:
            url=urllib.parse.urlsplit(r.get('torrentUrl') or '')
            if not url.path.startswith('/Download/') or not url.path.endswith('.torrent'):
                raise AppError('MAGNET_UNAVAILABLE','资源缺少磁力链接',409)
            magnet=torrent_magnet(self.fetch(url.path,binary=True),r['title'])
        return magnet,r['title'],ident

    def rss_bytes(self,bid,sg):
        if not str(bid).isdigit() or not str(sg).isdigit():raise AppError('INVALID_FEED','RSS 来源标识不正确')
        return self.fetch('/RSS/Bangumi?'+urllib.parse.urlencode({'bangumiId':bid,**({'subgroupid':sg} if str(sg)!='0' else {})}),binary=True)
