"""Bounded resource lookup for the two current interactive providers."""
from datetime import datetime
from collections import OrderedDict
from concurrent.futures import Future, ThreadPoolExecutor, TimeoutError as FutureTimeout
from dataclasses import dataclass
import copy
import hashlib
import re
import threading
import time
from urllib.parse import urlencode

from . import releases
from .errors import AppError, ProviderError
from .http_client import HTTP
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
        try:return future.result(timeout=12)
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

    def garden(self, subject, page, query, *, recheck=False, refresh=False, page_size=PAGE_SIZE):
        if not subject:
            return [],False,'尚未关联 Bangumi'
        params={'subject':subject,'type':'动画','page':page,'pageSize':page_size}
        if query:params['search']=query
        target=GARDEN+'/resources?'+urlencode(params)
        key='anime-garden:v1:'+hashlib.sha256(target.encode()).hexdigest()
        cached=self.store.cache_get(key)
        if cached is not None and not (recheck or refresh):return cached['items'],cached['more'],''
        previous=self.store.cache_get(key,stale=True)
        if self.store.cache_get(key+':backoff') is not None and not (recheck or refresh):
            return (previous['items'],previous['more'],'使用缓存') if previous else ([],False,'Anime Garden 暂不可用')
        def load(_sequence):
            try:
                data=self._upstream(lambda:self.http.json('GET',target,limit=2*1024*1024))
                rows=data.get('resources'); info=data.get('pagination')
                if data.get('status')!='OK' or not isinstance(rows,list) or not isinstance(info,dict) or info.get('page')!=page:
                    raise ProviderError('GARDEN_INVALID','Anime Garden 响应格式无效')
            except ProviderError:
                self.store.cache_set(key+':backoff',True,90)
                raise
            items=[]
            for row in rows[:page_size]:
                if item:=self.garden_item(row,subject):items.append(item)
            more=info.get('complete') is False and bool(rows)
            with self._state_lock:
                if _sequence>=self._garden_versions.get(key,0):
                    self.store.cache_set(key,{'items':items,'more':more},900)
                    self._garden_versions[key]=_sequence
            return items,more,''
        try:
            # Forced validation never joins a background/stale read. Concurrent
            # validations share their own request and propagate any failure.
            result=self._shared(('garden',key,bool(recheck),bool(refresh)),load,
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

    def workset(self, work, bid, source, page, query, *, group='', recheck=False, refresh=False, selection=None):
        page,query=self.params(source,page,query)
        known=work.get('mikan_id') or work.get('mikanBangumiId')
        if bid and known and str(bid)!=str(known):
            raise AppError('WORK_SOURCE_MISMATCH','资源来源与作品不一致',409)
        if type(recheck) is not bool or type(refresh) is not bool:
            raise AppError('INVALID_RESOURCE_SEARCH','刷新参数无效')
        if group and not re.fullmatch(r'\d{1,12}',str(group)):
            raise AppError('INVALID_SOURCE','字幕组标识无效')
        subject=self.catalogue.browse_subject(work)
        key=(str(bid or ''),subject,source,page,query,str(group),selection)
        with self._state_lock:
            cached=self._pages.get(key)
            if cached and not (recheck or refresh) and time.monotonic()<cached[0]:
                self._pages.move_to_end(key)
                return copy.deepcopy(cached[2])
        def load(sequence):
            result=self._workset(work,bid,source,page,query,group=group,recheck=recheck,refresh=refresh,selection=selection)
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

    def _workset(self, work, bid, source, page, query, *, group='', recheck=False, refresh=False, selection=None):
        subject=self.catalogue.browse_subject(work)
        items=[]; more=False; status={};group_list=[]
        # Start independent provider reads together. The fixed pool and upstream
        # semaphore bound concurrent network activity across all pages.
        garden_future=(self._providers.submit(self.garden,subject,page,query,recheck=recheck,refresh=refresh,
                        page_size=self.SCOPED_GARDEN_PAGE_SIZE if selection else self.PAGE_SIZE)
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
            except (ProviderError,FutureTimeout):
                if recheck:raise ProviderError('RESOURCE_RECHECK_FAILED','资源尚未核验，请重试') from None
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

    def search(self, work_id, bid, source, page, query, *, group='', refresh=False, episode=None, season=None, episode_id=None):
        started=time.perf_counter()
        page,query=self.params(source,page,query)
        work=self.catalogue.local_work(work_id) or self.catalogue.work(work_id,include_episodes=False)
        known=work.get('mikan_id') or work.get('mikanBangumiId')
        if bid and str(known or '')!=str(bid):
            raise AppError('WORK_SOURCE_MISMATCH','资源来源与作品不一致',409)
        if group and not re.fullmatch(r'\d{1,12}',group):raise AppError('INVALID_SOURCE','字幕组标识无效')
        selection=self.episode_selection(work,episode,season,episode_id)
        resolved=time.perf_counter()
        _,items,more,status,groups=self.workset(work,known,source,page,query,group=group,refresh=refresh,selection=selection)
        visible=[{**row['resource'],'release':row['release'],'quality_score':releases.quality_score(row['release'])} for row in items]
        for item in visible:
            # A click submits the server-issued release ID and plan digest.
            item.pop('magnetUrl',None);item.pop('torrentUrl',None)
        return {'items':visible,'page':page,'more':more,'status':status,'source':source,'groups':groups,
                'timing_ms':{'work':round((resolved-started)*1000,2),'resources':round((time.perf_counter()-resolved)*1000,2)}}
