"""Bounded resource lookup for the two current interactive providers."""
from datetime import datetime
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass
import copy
import hashlib
import json
import math
import re
import threading
import time
from urllib.parse import urlencode

from . import releases
from .errors import AppError, ProviderError
from .http_client import HTTP
from .resource_preview import PublicPreviewCache
from .workflow import normalize_magnet

GARDEN = 'https://api.animes.garden'
SOURCES = {'mikan','garden','all'}


@dataclass(frozen=True)
class EpisodeSelection:
    number: int
    season: int | None
    local_number: int
    known_numbers: tuple[int, ...] = ()


class ResourceFinder:
    PAGE_SIZE = 25
    SCOPED_GARDEN_PAGE_SIZE = 100
    SCOPED_MIKAN_GROUPS = 2

    def __init__(self, store, catalogue, batch, http=None):
        self.store, self.catalogue, self.batch = store, catalogue, batch
        self.http = http or HTTP(timeout=4)
        self._state_lock=threading.Lock()
        self._inflight={};self._pages=OrderedDict();self._garden_versions={};self._sequence=0;self._closed=False
        self._provider_slots=threading.BoundedSemaphore(4)
        self._providers=ThreadPoolExecutor(max_workers=4,thread_name_prefix='resource-provider')
        self.preview_cache=PublicPreviewCache(self.store.data/'resource-previews.sqlite')
        self._preview_candidates={};self._preview_reconciled=0
        self._preview_reconcile_lock=threading.Lock()

    def available_subjects(self):
        # Public feed IDs only. Never expose personal transfer or subscription lists.
        key='discover:garden:subjects:v1'
        def load(_):
            prior=self.store.cache_get(key,stale=True) or {}
            if self.store.cache_get(key+':retry') or self.preview_cache.retry_delay('garden')>0:return prior
            try:
                response=self._upstream(lambda:self.http.json('GET',GARDEN+'/resources?'+
                    urlencode({'type':'动画','page':1,'pageSize':500}),limit=4*1024*1024))
                if not isinstance(response,dict) or response.get('status')!='OK' or not isinstance(response.get('resources'),list):
                    raise ProviderError('GARDEN_INVALID','资源目录暂不可用')
                now=int(time.time())
                confirmed={k:v for k,v in prior.items() if now-v<90*86400}
                observed={}
                for row in response['resources'][:500]:
                    if not isinstance(row,dict) or row.get('type')!='动画':continue
                    subject=str(row.get('subjectId') or '')
                    if not re.fullmatch(r'[1-9]\d{0,11}',subject):continue
                    try:infohash,_=normalize_magnet(row.get('magnet'))
                    except (AppError,ValueError):continue
                    confirmed[subject]=now
                    observed.setdefault(subject,[]).append(infohash)
                for subject,hashes in observed.items():self.observe_public_releases('garden',subject,hashes)
                self.store.cache_set(key,confirmed,1800)
                return confirmed
            except AppError as exc:
                if getattr(exc,'provider_status',None)==429:
                    self.preview_cache.failed('garden',None,exc)
                self.store.cache_set(key+':retry',True,180)
                return prior
        saved=self.store.cache_get(key)
        if saved is None:saved=self._shared(('availability',key),load)
        mikan=[r['bangumi_id'] for r in self.store.all(
            'SELECT DISTINCT bangumi_id FROM release_sources WHERE seen_at>?',(time.time()-90*86400,)) if r['bangumi_id'].isdigit()]
        if not saved and not mikan and self.store.cache_get(key+':retry'):
            raise AppError('RESOURCE_INDEX_UNAVAILABLE','资源目录暂时无法读取，请稍后重试',503)
        return {'garden':sorted(saved),'mikan':mikan}

    def mark_dirty(self, source, source_id):
        self.preview_cache.mark_dirty(source,str(source_id))

    def observe_public_releases(self, source, source_id, hashes):
        return self.preview_cache.observe(source,str(source_id),hashes)

    def reconcile_public_previews(self, *, force=True):
        """Local verified identities only; no upstream scan and no private state."""
        with self._preview_reconcile_lock:
            if not force and time.monotonic()-self._preview_reconciled<300:
                return {'candidates':len(self._preview_candidates),'reconciled':False}
            works=self.catalogue.all_works()
            current=self.catalogue.current()
            mikan={}
            for row in self.store.all('SELECT DISTINCT bangumi_id,resource_hash FROM release_sources WHERE seen_at>?',
                                      (time.time()-90*86400,)):
                mikan.setdefault(str(row['bangumi_id']),[]).append(row['resource_hash'])
            for source_id,hashes in mikan.items():
                if re.fullmatch(r'[1-9]\d{0,11}',source_id):self.observe_public_releases('mikan',source_id,hashes)
            candidates={}
            seasons=('冬','春','夏','秋');current_year=current['year']
            season_index=seasons.index(current['season']) if current['season'] in seasons else 0
            next_scope=(current_year+(season_index==3),seasons[(season_index+1)%4])
            def popularity_score(work):
                value=work.get('popularity') or work.get('anilist_popularity') or 0
                return min(999999,max(0,int(value))) if type(value) in (int,float) and math.isfinite(value) else 0
            hot={str(work.get('id') or work.get('canonical_id') or '') for work in sorted(works,key=popularity_score,reverse=True)[:100] if popularity_score(work)>0}
            for work in works:
                work_id=str(work.get('id') or work.get('canonical_id') or '')
                if not work_id:continue
                source_ids={'mikan':str(work.get('mikan_id') or work.get('mikanBangumiId') or ''),
                            'garden':str(self.catalogue.browse_subject(work) or '')}
                year=work.get('year');year=year if type(year) is int and 1900<=year<=current_year+2 else 0
                is_new=(year,work.get('release_season')) in {(current_year,current['season']),next_scope}
                priority=(3000000 if work_id in hot else 2000000 if is_new else 0)+year*100+min(99,popularity_score(work))
                for source,source_id in source_ids.items():
                    if not re.fullmatch(r'[1-9]\d{0,11}',source_id):continue
                    key=self.preview_cache.key(source,source_id)
                    entry={'source':source,'source_id':source_id,'work_id':work_id,'priority':priority,'work':work}
                    if key not in candidates or candidates[key]['priority']<priority:candidates[key]=entry
            self.preview_cache.reconcile(candidates.values())
            self.preview_cache.promote_mikan_rss_refresh()
            self._preview_candidates=candidates
            self._preview_reconciled=time.monotonic()
            return {'candidates':len(candidates),'reconciled':True}

    def warm_public_previews(self, limit=4, *, stop_event=None, source=None):
        """One short, resumable batch. Never sleeps or touches transfer queues."""
        if source is not None and source not in ('mikan','garden'):
            raise AppError('INVALID_RESOURCE_SEARCH','资源来源无效')
        if self._closed or self.preview_cache.is_paused():
            return {'checked':0,'ready':0,'empty':0,'failed':0,'paused':True}
        self.reconcile_public_previews(force=False)
        checked=ready=empty=failed=0
        # Interactive episode requests outrank the remaining full-library scan.
        # One persisted page per source per tick, within the same rate gate.
        for target in self.preview_cache.episode_due(source):
            if self._closed or (stop_event and stop_event.is_set()):break
            work=self.catalogue.local_work(target['work_id'])
            if not work:continue
            identity=str(work.get('mikan_id') or work.get('mikanBangumiId') or '') if target['source']=='mikan' else str(self.catalogue.browse_subject(work) or '')
            if identity!=target['source_id']:
                self.preview_cache.episode_progress(target,complete=True,outcome='unmapped')
                continue
            values=json.loads(target['scope'])
            selection=EpisodeSelection(values[1],values[2],values[3],tuple(values[4]))
            self._episode_preview(work,work.get('mikan_id') or work.get('mikanBangumiId'),target['source'],selection)
            return {'checked':0,'ready':0,'empty':0,'failed':0,'episode_pending':True,
                    'candidates':len(self._preview_candidates),'paused':False}
        # Fetch a wider candidate window so one provider's cooldown does not
        # prevent the other provider making progress in the same tick.
        targets=[]
        for provider in ((source,) if source else ('mikan','garden')):
            pending=self.preview_cache.due(limit=1,source=provider,include_expired=provider=='mikan' and self._rss_enabled())
            targets.extend(pending or self.preview_cache.audit_due(provider))
        targets.sort(key=lambda row:(-row['priority'],-row['dirty'],row['due']))
        for target in targets:
            if checked>=max(1,min(int(limit),100)) or self._closed or (stop_event and stop_event.is_set()):break
            if self.preview_cache.is_paused():break
            candidate=self._preview_candidates.get(target['key'])
            if not candidate:continue
            work=candidate['work'];known=work.get('mikan_id') or work.get('mikanBangumiId')
            result=self._public_preview(work,known,target['source'],prefer_preview=False)
            if result.get('preview_deferred'):continue
            checked+=1
            outcome=result.get('preview_outcome')
            if outcome=='ready':self.preview_cache.promote_mikan_rss_refresh(bid=target['source_id'])
            ready+=outcome=='ready';empty+=outcome=='empty';failed+=outcome=='fetch_failed'
        return {'checked':checked,'ready':ready,'empty':empty,'failed':failed,
                'candidates':len(self._preview_candidates),'paused':self.preview_cache.is_paused()}

    def close(self):
        with self._state_lock:self._closed=True
        self._providers.shutdown(wait=True,cancel_futures=True)
        with self._state_lock:pending=[row[1] for row in self._inflight.values()]
        for future in pending:
            try:future.result(timeout=5)
            except Exception:pass

    def _shared(self,key,load,*,background=False):
        """Coalesce one exact request without unbounded queues or duplicate fallback."""
        with self._state_lock:
            if self._closed:raise ProviderError('RESOURCE_CLOSED','资源查询已停止')
            entry=self._inflight.get(key)
            owner=entry is None
            if owner:
                if len(self._inflight)>=12:raise ProviderError('RESOURCE_BUSY','资源请求较多，请稍后重试')
                self._sequence+=1
                entry=(self._sequence,Future());self._inflight[key]=entry
        sequence,future=entry
        def complete():
            try:future.set_result(load(sequence))
            except Exception as error:future.set_exception(error)
            finally:
                with self._state_lock:
                    self._inflight.pop(key,None)
                    # Versions are needed only while an older same-page fetch
                    # can still finish after a forced refresh.
                    active={entry[1] for entry in self._inflight if entry[0]=='garden'}
                    for garden_key in list(self._garden_versions):
                        if garden_key not in active:self._garden_versions.pop(garden_key,None)
        if owner:
            if background:threading.Thread(target=complete,name='resource-refresh',daemon=True).start()
            else:complete()
        if background:return None
        try:return future.result(timeout=34 if key[0]=='preview' else 12)
        except FutureTimeout:raise ProviderError('RESOURCE_BUSY','资源查询尚未完成，请稍后重试') from None

    def _upstream(self,load):
        if not self._provider_slots.acquire(timeout=1):
            raise ProviderError('RESOURCE_BUSY','资源请求较多，请稍后重试')
        try:
            if self._closed:raise ProviderError('RESOURCE_CLOSED','资源查询已停止')
            return load()
        finally:self._provider_slots.release()

    @staticmethod
    def params(source, page, query):
        if not isinstance(source,str) or source not in SOURCES or not re.fullmatch(r'[1-9]\d{0,2}',str(page)):
            raise AppError('INVALID_RESOURCE_SEARCH','资源来源或页码无效')
        if not isinstance(query,str) or len(query)>120 or any(ord(char)<32 for char in query):
            raise AppError('INVALID_RESOURCE_QUERY','搜索关键词无效')
        return int(page),query.strip()

    def episode_selection(self, work, episode=None, season=None, episode_id=None):
        if episode is None and season is None and episode_id is None:
            return None
        if (not re.fullmatch(r'[1-9][0-9]{0,3}', str(episode)) or
                (season is not None and not re.fullmatch(r'(?:0|[1-9][0-9]?)', str(season))) or
                (episode_id is not None and not re.fullmatch(r'[1-9][0-9]{0,15}', str(episode_id)))):
            raise AppError('INVALID_RESOURCE_EPISODE','剧集范围无效')
        number = int(episode)
        requested_season = int(season) if season is not None else None
        scope = self.catalogue.tmdb_scope(work)
        base_season = scope[2] if scope and scope[0] == 'tv' else None
        subject = self.catalogue.browse_subject(work)
        targets = []
        if base_season is not None and episode_id is not None and subject:
            args = (str(work.get('id') or work.get('canonical_id') or ''), subject, str(episode_id), scope[1])
            targets = self.store.all('''SELECT bangumi_episode_number,tmdb_season_number,tmdb_episode_number,manual
                FROM episode_mappings WHERE work_id=? AND bangumi_subject_id=? AND bangumi_episode_id=? AND tmdb_id=?
                AND (manual=1 OR confidence='verified')''', args)
        if any(row['manual'] for row in targets):
            targets = [row for row in targets if row['manual']]
        coordinates = {(row['tmdb_season_number'], row['tmdb_episode_number']) for row in targets
                       if row['bangumi_episode_number'] == number}
        if len(coordinates) > 1 or (targets and not coordinates):
            raise AppError('INVALID_RESOURCE_EPISODE','剧集关联已变化，请刷新详情',409)
        if coordinates:
            target_season, local = coordinates.pop()
            if requested_season is not None and requested_season != target_season:
                raise AppError('INVALID_RESOURCE_EPISODE','剧集季度已变化，请刷新详情',409)
            known_numbers = ()
            if local != number:
                rows = self.store.all('''SELECT bangumi_episode_number,tmdb_season_number,tmdb_episode_number,manual
                    FROM episode_mappings WHERE work_id=? AND bangumi_subject_id=? AND tmdb_id=?
                    AND (manual=1 OR confidence='verified')''', (args[0],subject,scope[1]))
                by_number = {}
                for row in rows:
                    by_number.setdefault(row['bangumi_episode_number'], []).append(row)
                verified = []
                for value, mappings in by_number.items():
                    strongest = [row for row in mappings if row['manual']] or mappings
                    if {(row['tmdb_season_number'],row['tmdb_episode_number']) for row in strongest} == {(target_season,value+local-number)}:
                        verified.append(value)
                known_numbers = tuple(sorted(verified))
            return EpisodeSelection(number,target_season,local,known_numbers)
        if requested_season is not None and requested_season != base_season:
            raise AppError('INVALID_RESOURCE_EPISODE','剧集季度尚未确认',409)
        if scope and scope[0] == 'tv' and scope[3] is not None and scope[3] != number:
            raise AppError('INVALID_RESOURCE_EPISODE','剧集与当前作品不一致',409)
        return EpisodeSelection(number,base_season,number)

    @staticmethod
    def episode_items(items, selection):
        if selection is None:
            return items
        visible = []
        known = set(selection.known_numbers)
        for item in items:
            release = item['release']
            episodes = release.get('episodes') or []
            if release.get('explicit_season'):
                if selection.season is None or release.get('season') != selection.season or selection.local_number not in episodes:
                    continue
            elif selection.number not in episodes:
                continue
            elif selection.local_number != selection.number:
                if len(episodes) > 1 and not set(episodes) <= known:
                    visible.append({**item,'resource':{**item['resource'],'episode_review_required':True}})
                    continue
                offset = selection.local_number - selection.number
                release = {**release,'alignment':{'state':'confirmed','offset':offset,'season':selection.season,'source_season':None}}
            visible.append({**item,'release':release,'resource':{**item['resource'],
                'inventory_episodes':releases.normalized_episodes(release,releases.DEFAULT_RULES)}})
        return visible

    def garden(self, subject, page, query, *, recheck=False, refresh=False, page_size=PAGE_SIZE, persist=True):
        if not subject:
            return [],False,'尚未关联 Bangumi'
        params={'subject':subject,'type':'动画','page':page,'pageSize':page_size}
        if query:params['search']=query
        target=GARDEN+'/resources?'+urlencode(params)
        key='anime-garden:v1:'+hashlib.sha256(target.encode()).hexdigest()
        cached=self.store.cache_get(key) if persist else None
        if cached is not None and not (recheck or refresh):return cached['items'],cached['more'],''
        previous=self.store.cache_get(key,stale=True) if persist else None
        if persist and self.store.cache_get(key+':backoff') is not None and not (recheck or refresh):
            return (previous['items'],previous['more'],'使用缓存') if previous else ([],False,'Anime Garden 暂不可用')
        def load(_sequence):
            try:
                data=self._upstream(lambda:self.http.json('GET',target,limit=2*1024*1024))
                if not isinstance(data,dict):raise ProviderError('GARDEN_INVALID','Anime Garden 响应格式无效')
                rows=data.get('resources'); info=data.get('pagination')
                if (data.get('status')!='OK' or not isinstance(rows,list) or not isinstance(info,dict) or info.get('page')!=page
                        or type(info.get('complete')) is not bool or len(rows)>page_size
                        or (not rows and info.get('complete') is False)):
                    raise ProviderError('GARDEN_INVALID','Anime Garden 响应格式无效')
            except ProviderError:
                if persist:self.store.cache_set(key+':backoff',True,90)
                raise
            items=[]
            for row in rows[:page_size]:
                if item:=self.garden_item(row,subject):items.append(item)
            if (recheck or refresh) and len(items)!=len(rows[:page_size]):
                raise ProviderError('GARDEN_INVALID','Anime Garden 资源页尚未完整核验')
            more=info.get('complete') is False and bool(rows)
            with self._state_lock:
                if persist and _sequence>=self._garden_versions.get(key,0):
                    self.store.cache_set(key,{'items':items,'more':more},900)
                    self._garden_versions[key]=_sequence
            return items,more,''
        try:
            # Forced validation never joins a background/stale read. Concurrent
            # validations share their own request and propagate any failure.
            result=self._shared(('garden' if persist else 'garden-preview',key,bool(recheck),bool(refresh)),load,
                                background=bool(previous is not None and not (recheck or refresh)))
        except ProviderError:
            if recheck:raise
            return (previous['items'],previous['more'],'使用缓存') if previous else ([],False,'Anime Garden 暂不可用')
        return result if result is not None else (previous['items'],previous['more'],'使用缓存')

    @staticmethod
    def garden_item(row, subject):
        if (not isinstance(row,dict) or str(row.get('subjectId'))!=subject or not isinstance(row.get('title'),str)
                or row.get('type') not in (None,'动画')):
            return None
        title=row['title'].strip()[:500]
        if not title:return None
        try:infohash,magnet=normalize_magnet(row.get('magnet'))
        except AppError:return None
        fansub=row.get('fansub')
        group=(fansub.get('name') or '')[:120] if isinstance(fansub,dict) and isinstance(fansub.get('name'),str) else ''
        release=releases.parse(title)
        group=release['group'] or group
        release.update(group=group,group_id='garden:'+hashlib.sha256(group.casefold().encode()).hexdigest()[:16] if group else '')
        stamp=row.get('createdAt')
        try:
            parsed=datetime.fromisoformat(stamp.replace('Z','+00:00'))
            stamp=parsed.isoformat() if parsed.tzinfo else ''
        except (AttributeError,ValueError):stamp=''
        resource={'resourceHash':infohash,'infohash':infohash,'title':title,'magnetUrl':magnet,
                  'size_bytes':row.get('size') if type(row.get('size')) is int and row['size']>0 else None,'pubDate':stamp,
                  'provider':'garden','sources':['garden']}
        # The public resource list supplies size and date. Peer counts are optional.
        if type(row.get('seeders')) is int and row['seeders']>=0:resource['seeders']=row['seeders']
        return {'key':infohash,'title':title,'resource':resource,'release':release}

    def workset(self, work, bid, source, page, query, *, group='', recheck=False, refresh=False, selection=None, preview=False):
        page,query=self.params(source,page,query)
        known=work.get('mikan_id') or work.get('mikanBangumiId')
        if bid and known and str(bid)!=str(known):
            raise AppError('WORK_SOURCE_MISMATCH','资源来源与作品不一致',409)
        if type(recheck) is not bool or type(refresh) is not bool:
            raise AppError('INVALID_RESOURCE_SEARCH','刷新参数无效')
        if group and not re.fullmatch(r'\d{1,12}',str(group)):
            raise AppError('INVALID_SOURCE','字幕组标识无效')
        subject=self.catalogue.browse_subject(work)
        key=(str(bid or ''),subject,source,page,query,str(group),selection,preview)
        with self._state_lock:
            cached=self._pages.get(key)
            if cached and not (recheck or refresh) and time.monotonic()<cached[0]:
                self._pages.move_to_end(key)
                return copy.deepcopy(cached[2])
        def load(sequence):
            result=self._workset(work,bid,source,page,query,group=group,recheck=recheck,refresh=refresh,selection=selection,preview=preview)
            if refresh and not recheck and cached and any('暂不可用' in notice for notice in result[3].values()):
                previous=copy.deepcopy(cached[2])
                previous[3].update({provider:'使用缓存' for provider in result[3]})
                result=previous
            with self._state_lock:
                current=self._pages.get(key)
                if not current or sequence>=current[1]:
                    lifetime=0 if result[3] else 20
                    self._pages[key]=(time.monotonic()+lifetime,sequence,copy.deepcopy(result))
                    self._pages.move_to_end(key)
                    while len(self._pages)>72:self._pages.popitem(last=False)
            return result
        return copy.deepcopy(self._shared(('page',key,recheck,refresh),load))

    def _mikan_snapshot(self, bid, group, recheck, refresh):
        subset, groups, cache_state = self._upstream(lambda:self.catalogue.mikan_resource_snapshot(
            str(bid),group or '',recheck=recheck or refresh))
        if recheck and cache_state == 'stale':
            raise ProviderError('RESOURCE_STALE','资源尚未核验，请重试')
        return list(self.batch.candidates_from_groups(subset)), groups, cache_state

    def _mikan_scoped_page(self, bid, rows, groups, page, selection, *, recheck, refresh):
        initial = self.episode_items(rows,selection)
        found_groups = {row['release']['group_id'] for row in initial}
        expandable = [str(group['subgroupId']) for group in groups
                      if group.get('expandable') and str(group['subgroupId']) not in found_groups]
        if page == 1 and initial:
            return initial,bool(expandable),''
        start = (page - 1 - bool(initial)) * self.SCOPED_MIKAN_GROUPS
        # Return recent matches first. Historical queries expand a bounded
        # slice, with the same slice used for submit checks.
        futures = [self._providers.submit(self._mikan_snapshot,bid,group,recheck,refresh)
                   for group in expandable[start:start + self.SCOPED_MIKAN_GROUPS]]
        results = []
        seen = set()
        notice = ''
        deadline = time.monotonic() + 8
        for future in futures:
            try:
                extra, _, state = future.result(timeout=max(0,deadline-time.monotonic()))
                if state == 'stale':notice = '使用缓存'
            except (AppError,FutureTimeout):
                if recheck:raise ProviderError('RESOURCE_RECHECK_FAILED','资源尚未核验，请重试') from None
                notice = '部分字幕组暂不可用'
                continue
            for row in self.episode_items(extra,selection):
                key = (row['key'],row['release']['group_id'])
                if key not in seen:
                    results.append(row)
                    seen.add(key)
        return results, start + self.SCOPED_MIKAN_GROUPS < len(expandable), notice

    def _workset(self, work, bid, source, page, query, *, group='', recheck=False, refresh=False, selection=None, preview=False):
        if preview and self._rss_enabled() and source=='mikan' and page==1 and not group and not query and selection is None:
            from .rss_preview_local import warm
            return warm(self,work,bid)
        subject=self.catalogue.browse_subject(work)
        if preview and self._rss_enabled() and source=='garden' and page==1 and not group and not query and selection is None:
            from .rss_preview_local import warm_garden
            retry_key='garden:rss-fallback:'+str(subject)
            if not self.store.cache_get(retry_key):
                try:
                    result=warm_garden(self,work,subject)
                    if result:return result
                except ProviderError as error:
                    if getattr(error,'provider_status',None)==429:raise
                    self.store.cache_set(retry_key,True,600)
                    raise
                self.store.cache_set(retry_key,True,600)
                if not self.preview_cache.permit('garden'):
                    raise ProviderError('RSS_PARTIAL_EMPTY','RSS 未覆盖作品，按来源间隔回查')
        items=[]; more=False; status={};group_list=[]
        # Start independent provider reads together. The fixed pool and upstream
        # semaphore bound concurrent network activity across all pages.
        garden_future=(self._providers.submit(self.garden,subject,page,query,recheck=recheck,refresh=refresh,
                        page_size=self.SCOPED_GARDEN_PAGE_SIZE if selection else self.PAGE_SIZE,persist=not preview)
                       if source in {'all','garden'} and not group else None)
        if source in {'all','mikan'}:
            if not re.fullmatch(r'[1-9]\d{0,11}',str(bid or '')):
                status['mikan']='尚未关联蜜柑'
            else:
                try:
                    mikan,groups,cache_state=self._mikan_snapshot(bid,group,recheck,refresh)
                    group_list=[{'id':entry['subgroupId'],'name':entry['subgroupName'],'more':entry.get('expandable',False)} for entry in groups]
                    if cache_state=='stale':status['mikan']='使用缓存'
                except AppError:
                    if recheck:raise
                    mikan=[];status['mikan']='蜜柑暂不可用'
                    groups=[]
                if selection and not group:
                    mikan,more,notice=self._mikan_scoped_page(bid,mikan,groups,page,selection,recheck=recheck,refresh=refresh)
                    if notice:status['mikan']=notice
                else:
                    mikan=self.episode_items(mikan,selection)
                if query:mikan=[row for row in mikan if query.casefold() in row['title'].casefold()]
                if not selection or group:
                    start=(page-1)*self.PAGE_SIZE
                    more=len(mikan)>start+self.PAGE_SIZE
                    mikan=mikan[start:start+self.PAGE_SIZE]
                for row in mikan:
                    original=row['resource']
                    if original.get('magnetUrl'):
                        try:infohash,_=normalize_magnet(original['magnetUrl'])
                        except AppError:continue
                    else:infohash=None
                    key=infohash or hashlib.sha1(('mikan-ref:'+row['key']).encode()).hexdigest()
                    items.append({**row,'key':key,'resource':{**original,'resourceHash':key,'provider':'mikan',
                                 'sources':['mikan'],'infohash':infohash,'mikan_reference':row['key']}})
        if garden_future is not None:
            try:garden,has_more,notice=garden_future.result(timeout=12)
            except (ProviderError,FutureTimeout) as error:
                if recheck:
                    if isinstance(error,ProviderError):raise
                    raise ProviderError('RESOURCE_RECHECK_FAILED','资源尚未核验，请重试') from None
                garden,has_more,notice=[],False,'Anime Garden 暂不可用'
            if notice:status['garden']=notice
            items.extend(self.episode_items(garden,selection));more=more or has_more
        displayed={}
        for item in items:
            data = item['resource']
            key = ('hash',data['infohash']) if data.get('infohash') else ('provider',data['provider'],item['key'])
            if key in displayed:
                previous=displayed[key]['resource']
                displayed[key]={**displayed[key],'resource':{**previous,'sources':list(dict.fromkeys(previous['sources']+data['sources']))}}
            else:displayed[key]=item
        return items,list(displayed.values()),more,status,group_list

    @staticmethod
    def _combined_preview_outcome(parts, has_items):
        outcomes={part.get('preview_outcome') for part in parts}
        if outcomes=={'unmapped'}:return 'unmapped'
        if has_items and 'ready' in outcomes:return 'ready'
        for outcome in ('paused','backoff','fetch_failed','pending'):
            if outcome in outcomes:return outcome
        return 'ready' if has_items else 'empty'

    @staticmethod
    def _combined_preview_cached(parts):
        mapped=[part for part in parts if part.get('preview_outcome')!='unmapped']
        return bool(mapped) and all(part.get('preview_cached',False) for part in mapped)

    def _public_preview(self, work, known, source, *, prefer_preview=True, refresh=False):
        if source=='all':
            parts=[self._public_preview(work,known,provider,prefer_preview=prefer_preview,refresh=refresh)
                   for provider in ('mikan','garden')]
            displayed={};status={};groups=[]
            for part in parts:
                status.update(part.get('status') or {})
                groups.extend(part.get('groups') or [])
                for item in part['items']:
                    identity=item.get('infohash') or (item.get('provider'),item['resourceHash'])
                    if identity in displayed:
                        previous=displayed[identity]
                        previous['sources']=list(dict.fromkeys(previous.get('sources',[])+item.get('sources',[])))
                    else:displayed[identity]=copy.deepcopy(item)
            return {'items':list(displayed.values()),'page':1,'more':any(p['more'] for p in parts),
                    'status':status,'source':'all','groups':groups,
                    'preview_cached':self._combined_preview_cached(parts),
                    'preview_outcome':self._combined_preview_outcome(parts,bool(displayed)),
                    'preview_sources':{provider:{k:p[k] for k in ('preview_verified_at','preview_outcome','preview_cached','preview_stale','preview_rss','preview_incomplete') if k in p}
                                       for provider,p in zip(('mikan','garden'),parts)}}
        source_id=str(known or '') if source=='mikan' else str(self.catalogue.browse_subject(work) or '')
        if not re.fullmatch(r'[1-9]\d{0,11}',source_id):
            return {'items':[],'page':1,'more':False,'status':{source:'尚未关联蜜柑' if source=='mikan' else '尚未关联 Bangumi'},
                    'source':source,'groups':[],'preview_outcome':'unmapped'}
        rss_saved=rss_previous=None
        if source in ('garden','mikan') and self._rss_enabled():
            from .rss_preview_local import visible
            rss_previous=visible(self,self._rss_key(source,source_id))
            if prefer_preview and not refresh:rss_saved=rss_previous
            if rss_saved and self.preview_cache.clock()-rss_saved['preview_verified_at']<900:return rss_saved
        saved=self.preview_cache.get(source,source_id)
        if rss_saved:saved=rss_saved
        if saved is not None and prefer_preview and not refresh and not rss_saved:return saved
        key=self.preview_cache.key(source,source_id)
        def load(_):
            # Read after taking ownership: a concurrent completed owner may have
            # already produced a snapshot while this request was resolving work.
            fresh=self.preview_cache.get(source,source_id)
            if fresh is not None and prefer_preview and not refresh and not rss_saved:return fresh
            previous=rss_previous or self.preview_cache.get(source,source_id,stale=True)
            if not self.preview_cache.permit(source):
                result=previous or {'items':[],'page':1,'more':False,'source':source,'groups':[]}
                return {**result,'status':{source:'使用缓存' if previous else '资源请求退避中，请稍后重试'},
                        'preview_outcome':'fetch_failed','preview_deferred':True}
            generation=self.preview_cache.generation(source,source_id)
            try:
                # Strict validation detects provider failures/stale pages; it
                # does not create tasks or bypass the later submit-time check.
                _,items,more,status,groups=self.workset(work,known,source,1,'',recheck=True,preview=True)
                if status:raise ProviderError('RESOURCE_PREVIEW_UNVERIFIED','资源首屏尚未核验')
                visible=[{**row['resource'],'release':row['release'],
                          'quality_score':releases.quality_score(row['release'])} for row in items]
                for item in visible:
                    item.pop('magnetUrl',None);item.pop('torrentUrl',None)
                result={'items':visible,'page':1,'more':more,'status':{},'source':source,'groups':groups}
                if self._rss_enabled() and (source=='mikan' or (source=='garden' and not self.store.cache_get('garden:rss-fallback:'+source_id))):
                    result.update(preview_rss=True,preview_incomplete=True)
                if source=='garden' and rss_previous and not visible:
                    raise ProviderError('RSS_PARTIAL_EMPTY','保留已核实的历史资源')
                hashes=[row.get('mikan_reference') or row.get('infohash') or row.get('resourceHash') for row in visible]
                if source=='mikan':
                    # A detail page may expose more than the visible 25 rows.
                    # Record its public index writes as baseline, so our own
                    # read cannot dirty this page at the next reconciliation.
                    hashes.extend(row['resource_hash'] for row in self.store.all(
                        'SELECT DISTINCT resource_hash FROM release_sources WHERE bangumi_id=? AND seen_at>?',
                        (source_id,time.time()-90*86400)))
                self.preview_cache.observe(source,source_id,hashes,dirty=False)
                stored=self.preview_cache.put(source,source_id,result,generation=generation)
                if not stored:self.preview_cache.budget_skipped(source,source_id,generation=generation)
                return {**result,'preview_verified_at':int(time.time()),'preview_cached':False,
                        'preview_stored':stored,'preview_outcome':'ready' if visible else 'empty'}
            except (AppError,ValueError) as error:
                self.preview_cache.failed(source,source_id,error)
                result=previous or {'items':[],'page':1,'more':False,'source':source,'groups':[]}
                return {**result,'status':{source:'使用缓存' if previous else '资源暂不可用'},
                        'preview_outcome':'fetch_failed'}
        if rss_saved:
            try:self._shared(('preview',key),load,background=True)
            except ProviderError:pass
            return rss_saved
        return copy.deepcopy(self._shared(('preview',key),load))

    @staticmethod
    def _rss_key(source,ident):
        return 'garden:'+str(ident) if source=='garden' else ident

    def _rss_enabled(self):
        return isinstance(getattr(getattr(self.catalogue,'config',None),'mikan_url',None),str)

    @staticmethod
    def _strict_episode_preview(items, selection):
        """A batch containing an episode is not an exact single-episode release."""
        rows=[]
        for item in items:
            release=item.get('release') or {}
            episodes=release.get('episodes') or []
            if release.get('batch') or item.get('isBatch') or len(episodes)!=1:continue
            wrapped={'release':release,'resource':item}
            if matched:=ResourceFinder.episode_items([wrapped],selection):
                if not matched[0]['resource'].get('episode_review_required'):
                    rows.append({**matched[0]['resource'],'release':matched[0]['release']})
        return rows

    def _episode_page(self, work, known, source, selection, target, previous):
        if source!='mikan':
            offset=int(self._rss_enabled())
            if offset and target['cursor']==1:
                from .rss_preview_local import warm_garden,load
                subject=str(self.catalogue.browse_subject(work))
                key=self._rss_key(source,subject)
                rows,stamp=load(self,key)
                if (not rows or self.preview_cache.clock()-stamp>=900) and not self.store.cache_get('garden:rss-fallback:'+subject):
                    warm_garden(self,work,subject)
                    rows,_=load(self,key)
                matches=self._strict_episode_preview([{**r['resource'],'release':r['release']} for r in rows],selection)
                return matches,not bool(matches),[]
            page=target['cursor']-offset
            _,rows,more,status,groups=self.workset(work,known,source,page,'',
                recheck=True,selection=selection,preview=True)
            if status:raise ProviderError('RESOURCE_PREVIEW_UNVERIFIED','单集资源页尚未核验')
            return [{**r['resource'],'release':r['release'],'preview_page':page,
                     'quality_score':releases.quality_score(r['release'])} for r in rows],more,groups
        # One public HTML page per step; never expand multiple subtitle groups
        # in parallel, and never resolve/download a torrent in preview mode.
        rss_offset=int(self._rss_enabled())
        if rss_offset and target['cursor']==1:
            from .rss_preview_local import warm,load
            rows,stamp=load(self,known)
            if not rows or self.preview_cache.clock()-stamp>=900:
                warm(self,work,known)
                rows,_=load(self,known)
            visible=self._strict_episode_preview([{**row['resource'],'release':row['release']} for row in rows],selection)
            # RSS is a positive update stream, not a complete historical list.
            # Keep it immediately visible while the bounded detail scan fills
            # older releases and resolves uncertain subtitle groups.
            return visible,True,[]
        cursor=target['cursor']-rss_offset
        groups=(previous or {}).get('groups',[])
        group=''
        if cursor>1:
            expandable=[g for g in groups if g.get('more') and re.fullmatch(r'[1-9]\d{0,11}',str(g.get('id','')))]
            index=cursor-2
            if index>=len(expandable):return [],False,groups
            group=str(expandable[index]['id'])
        rows,raw_groups,_=self._mikan_snapshot(known,group,True,False)
        if not group:
            groups=[{'id':str(g['subgroupId']),'name':g['subgroupName'],'more':g.get('expandable',False)}
                    for g in raw_groups]
        visible=[];positions={}
        for row in self.episode_items(rows,selection):
            release=row['release'];gid=str(release.get('group_id') or '')
            if release.get('batch') or row['resource'].get('episode_review_required') or len(release.get('episodes') or [])!=1:
                continue
            position=positions.get(gid,0);positions[gid]=position+1
            original=row['resource']
            infohash=None
            if original.get('magnetUrl'):
                try:infohash,_=normalize_magnet(original['magnetUrl'])
                except AppError:continue
            identity=infohash or hashlib.sha1(('mikan-ref:'+row['key']).encode()).hexdigest()
            visible.append({**original,'resourceHash':identity,'infohash':infohash,'provider':'mikan',
                'sources':['mikan'],'mikan_reference':row['key'],'release':release,
                'quality_score':releases.quality_score(release),'preview_group':gid,'preview_page':position//self.PAGE_SIZE+1})
        count=sum(bool(g.get('more')) for g in groups)
        return visible,cursor<=count,groups

    def _episode_preview(self, work, known, source, selection, *, refresh=False):
        if source=='all':
            parts={provider:self._episode_preview(work,known,provider,selection,refresh=refresh)
                   for provider in ('mikan','garden')}
            displayed={}
            for part in parts.values():
                for item in part['items']:
                    key=(item.get('infohash') or item['resourceHash']).lower()
                    if key in displayed:
                        prior=displayed[key]
                        prior['sources']=list(dict.fromkeys(prior.get('sources',[])+item.get('sources',[])))
                    else:displayed[key]=copy.deepcopy(item)
            complete=all(p.get('preview_complete') or p.get('preview_outcome')=='unmapped' for p in parts.values())
            pending=any(p.get('preview_pending') for p in parts.values())
            outcomes={p.get('preview_outcome') for p in parts.values()}
            outcome=self._combined_preview_outcome(parts.values(),bool(displayed))
            if outcomes=={'unmapped'}:complete=False
            return {'items':list(displayed.values()),'page':1,'more':any(p['more'] for p in parts.values()),
                    'status':{k:v for p in parts.values() for k,v in p.get('status',{}).items()},'source':'all',
                    'groups':[g for p in parts.values() for g in p.get('groups',[])],
                    'preview_scope':'episode','preview_complete':complete,'preview_pending':pending,
                    'preview_outcome':outcome,
                    'preview_cached':self._combined_preview_cached(list(parts.values())),
                    'preview_retry_after':max(p.get('preview_retry_after',2) for p in parts.values()),
                    'preview_sources':{provider:{k:v for k,v in p.items() if k.startswith('preview_')}
                                       for provider,p in parts.items()}}
        source_id=str(known or '') if source=='mikan' else str(self.catalogue.browse_subject(work) or '')
        base={'items':[],'page':1,'more':False,'status':{},'groups':[],'source':source,
              'preview_scope':'episode','preview_complete':False,'preview_cached':False}
        if not re.fullmatch(r'[1-9]\d{0,11}',source_id):
            return {**base,'preview_outcome':'unmapped','preview_pending':False,
                    'status':{source:'尚未关联蜜柑' if source=='mikan' else '尚未关联 Bangumi'}}
        if source=='garden' and self._rss_enabled() and not refresh:
            from .rss_preview_local import visible as rss_visible
            hits=rss_visible(self,self._rss_key(source,source_id),selection)
            if hits and self.preview_cache.clock()-hits['preview_verified_at']<900:
                return {**hits,'preview_scope':'episode','preview_complete':False,'preview_pending':False}
        scope=['episode-v1',selection.number,selection.season,selection.local_number,list(selection.known_numbers)]
        target=self.preview_cache.episode_target(source,source_id,work.get('id') or work.get('canonical_id'),scope)
        saved=self.preview_cache.get(source,source_id,scope=scope)
        if saved and saved.get('preview_complete') and target['complete'] and not refresh:
            if self._rss_enabled():
                from .rss_preview_local import visible
                page=visible(self,self._rss_key(source,source_id),selection)
                if page and page['more']:
                    return {**page,'preview_scope':'episode','preview_complete':False,'preview_pending':False}
            return {**{k:v for k,v in saved.items() if k not in ('episode_current_items','episode_previous_items','episode_scope')},
                    'preview_scope':'episode','preview_pending':False,'preview_retry_after':2}
        previous=saved or self.preview_cache.get(source,source_id,scope=scope,stale=True)
        if not previous:
            whole=self.preview_cache.get(source,source_id,stale=True)
            if whole:
                previous={**whole,'items':self._strict_episode_preview(whole['items'],selection),
                          'preview_complete':False,'episode_scope':scope}
        if source in ('garden','mikan') and self._rss_enabled():
            from .rss_preview_local import visible
            rss=visible(self,self._rss_key(source,source_id),selection)
            if rss:
                scan_groups=(previous or {}).get('groups',rss['groups'])
                by_identity={(r.get('infohash') or r['resourceHash']).lower():r for r in rss['items']}
                for row in (previous or {}).get('items',[]):by_identity.setdefault((row.get('infohash') or row['resourceHash']).lower(),row)
                previous={**(previous or {}),**rss,'items':list(by_identity.values())[:self.PAGE_SIZE],
                          'preview_complete':False,'episode_scope':scope,'groups':scan_groups}
        if target['complete']:
            # Expiration or an explicit refresh starts a new bounded scan. Keep
            # prior success visible until its replacement is fully verified.
            self.preview_cache.episode_restart(target)
            target=self.preview_cache.episode_target(source,source_id,target['work_id'],scope)
        retry=max(2,math.ceil(self.preview_cache.retry_delay(source)),math.ceil(target['due']-self.preview_cache.clock()))
        paused=self.preview_cache.is_paused()
        outcome=target['last_outcome']
        if paused:outcome='paused'
        elif self.preview_cache.retry_delay(source)>0 and outcome=='fetch_failed':outcome='backoff'
        elif outcome not in ('fetch_failed','backoff'):outcome='ready' if previous and previous['items'] else 'pending'
        result={**base,**(previous or {}),'preview_scope':'episode','preview_complete':False,
                'preview_pending':not paused,'preview_outcome':outcome,'preview_retry_after':retry,'more':bool((previous or {}).get('preview_rss') and previous.get('more'))}
        for internal in ('episode_current_items','episode_previous_items','episode_scope'):result.pop(internal,None)
        if outcome in ('fetch_failed','backoff'):
            result['status']={source:'资源请求退避中，保留已缓存资源' if outcome=='backoff' else '资源暂不可用，保留已缓存资源'}
        def load(_):
            current_target=self.preview_cache.episode_target(source,source_id,target['work_id'],scope)
            if (current_target['cursor'],current_target['generation'],current_target['complete']) != (target['cursor'],target['generation'],False):return
            if not self.preview_cache.permit(source):return
            try:
                # Each invocation checks one bounded page. No download, private
                # inventory or directory binding is read along this path.
                visible,more,groups=self._episode_page(work,known,source,selection,target,previous)
                visible=self._strict_episode_preview(visible,selection)
                prior=previous or {}
                fallback=(prior.get('items',[]) if prior.get('preview_complete') else
                          prior.get('episode_previous_items',prior.get('items',[])))
                current=prior.get('episode_current_items',[]) if target['cursor']>1 else []
                accumulated={}
                for item in (current+visible):
                    accumulated.setdefault((item.get('infohash') or item['resourceHash']).lower(),item)
                items=list(accumulated.values())
                complete=not more or len(items)>=self.PAGE_SIZE
                shown=dict(accumulated)
                if not complete:
                    for item in fallback:shown.setdefault((item.get('infohash') or item['resourceHash']).lower(),item)
                page={'items':list(shown.values())[:self.PAGE_SIZE],'page':1,'more':False,
                      'status':{},'source':source,'groups':groups,'episode_scope':scope,'preview_complete':complete,
                      'episode_current_items':items[:self.PAGE_SIZE],'episode_previous_items':[] if complete else fallback}
                if self._rss_enabled() and target['cursor']==1:
                    page.update(preview_rss=True,preview_incomplete=True)
                if self.preview_cache.put(source,source_id,page,scope=scope,generation=target['generation']):
                    self.preview_cache.episode_progress(target,complete=complete,advance=not complete,
                        outcome=('ready' if items else 'empty') if complete else 'pending',
                        delay=self.preview_cache.interval if not complete else self.preview_cache.TTL)
                else:self.preview_cache.episode_progress(target,outcome='fetch_failed',delay=3600)
            except (AppError,ValueError) as error:
                self.preview_cache.failed(source,None,error)
                self.preview_cache.episode_progress(target,outcome='fetch_failed',
                    advance=self._rss_enabled() and target['cursor']==1,
                    delay=self.preview_cache.retry_delay(source))
        if not paused and target['due']<=self.preview_cache.clock() and self.preview_cache.retry_delay(source)<=0:
            try:self._shared(('episode-preview',target['key']),load,background=True)
            except ProviderError:result['preview_retry_after']=max(5,retry)
        return result

    def search(self, work_id, bid, source, page, query, *, group='', refresh=False, episode=None, season=None, episode_id=None,
               prefer_preview=True):
        started=time.perf_counter()
        page,query=self.params(source,page,query)
        work=self.catalogue.local_work(work_id) or self.catalogue.work(work_id,include_episodes=False)
        known=work.get('mikan_id') or work.get('mikanBangumiId')
        if bid and str(known or '')!=str(bid):
            raise AppError('WORK_SOURCE_MISMATCH','资源来源与作品不一致',409)
        if group and not re.fullmatch(r'\d{1,12}',group):raise AppError('INVALID_SOURCE','字幕组标识无效')
        if type(refresh) is not bool or type(prefer_preview) is not bool:
            raise AppError('INVALID_RESOURCE_SEARCH','刷新参数无效')
        selection=self.episode_selection(work,episode,season,episode_id)
        resolved=time.perf_counter()
        if page==1 and not query and not group:
            result=(self._episode_preview(work,known,source,selection,refresh=refresh) if selection else
                    self._public_preview(work,known,source,prefer_preview=prefer_preview,refresh=refresh))
            if selection:
                # Public snapshots contain source labels only. Rebuild local episode
                # numbers using the current verified mapping on every cache read.
                result={**result,'items':self._strict_episode_preview(result['items'],selection)}
            return {**result,'timing_ms':{'work':round((resolved-started)*1000,2),
                    'resources':round((time.perf_counter()-resolved)*1000,2)}}
        if source in ('mikan','garden') and self._rss_enabled() and page>1 and not query and not group and not refresh:
            from .rss_preview_local import visible
            cached=visible(self,self._rss_key(source,known if source=='mikan' else self.catalogue.browse_subject(work)),selection,page=page)
            if cached:
                return {**cached,'preview_complete':False,'preview_pending':False,
                        'timing_ms':{'work':round((resolved-started)*1000,2),
                                     'resources':round((time.perf_counter()-resolved)*1000,2)}}
        _,items,more,status,groups=self.workset(work,known,source,page,query,group=group,refresh=refresh,selection=selection)
        visible=[{**row['resource'],'release':row['release'],'quality_score':releases.quality_score(row['release'])} for row in items]
        for item in visible:
            # A click submits the server-issued release ID and plan digest.
            item.pop('magnetUrl',None);item.pop('torrentUrl',None)
        return {'items':visible,'page':page,'more':more,'status':status,'source':source,'groups':groups,
                'timing_ms':{'work':round((resolved-started)*1000,2),'resources':round((time.perf_counter()-resolved)*1000,2)}}
