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
from .presentation import chinese, without_first_season
from .public_presentation import PublicOverview
from . import search as fuzzy
from .releases import parse as parse_release


class Catalog:
    def __init__(self,store,config,http=None,metadata=None):
        self.store,self.config,self.http=store,config,http or HTTP(timeout=4)
        self.seed=config.root/'seed'/'catalog.sqlite'
        self.metadata=metadata or Metadata(store)
        self.public_overview=PublicOverview(store,http)
        self._lock=threading.RLock();self._inflight={};self._fail_until={};self._closed=False
        self._search_index=None;self._updater=None;self._update_stop=threading.Event();self._references=None
        self._public_tmdb=None;self._public_bangumi=None;self._original_titles={};self._live_titles=None
        self._public_logos=None;self._public_season_posters=None
        self._logo_scopes=None;self._logo_seasons={}
        self._home_names=None;self._home_posters=None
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
        with self._lock:threads=list(self._inflight.values())
        for thread in threads:thread.join(timeout=9)

    def background(self,key,callback):
        with self._lock:
            if self._closed or key in self._inflight or len(self._inflight)>=4 or self._fail_until.get(key,0)>time.time():return False
            def run():
                try:callback()
                except Exception:
                    with self._lock:self._fail_until[key]=time.time()+30
                finally:
                    with self._lock:self._inflight.pop(key,None)
            thread=threading.Thread(target=run,name='catalog-refresh',daemon=True)
            self._inflight[key]=thread;thread.start();return True

    def pending_refresh(self,key,callback):
        if self.background(key,callback):return True
        with self._lock:
            return key in self._inflight or (not self._closed and len(self._inflight)>=4
                                            and self._fail_until.get(key,0)<=time.time())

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
                bid=str(work.get('mikan_id') or work.get('bangumiId') or '')
                ident=str(work.get('id') or work.get('canonical_id') or ('mikan:'+bid if bid else ''))
                if not ident:continue
                value={**work,'id':ident,'canonical_id':work.get('canonical_id') or ident}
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

    def local_work(self,ident):
        """Resolve an exact ID from the local catalog without a provider request."""
        ident=str(ident)
        rows=self.seed_rows('WHERE id=?',(ident,),1)
        if rows:return self.decorate(rows[0],lookup=False)
        if ident.startswith('mikan:'):ident=ident.split(':',1)[1]
        if ident.isdigit():
            known=self.mikan_work(self.seed_rows('WHERE mikan_id=?',(ident,)))
            if known:return self.decorate(known,lookup=False)
        return None

    def work(self,ident,*,include_episodes=True):
        known=self.local_work(ident)
        if known:return self.present_detail(known,include_episodes=include_episodes)
        ident=str(ident)
        if ident.startswith('mikan:'):ident=ident.split(':',1)[1]
        if ident.isdigit():
            work=self.mikan_detail(ident)
            if self._references:work=self._references.enrich(work)
            return self.present_detail(work,include_episodes=include_episodes)
        raise AppError('WORK_NOT_FOUND','作品不在当前目录中',404)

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
        local_rows=self.detail_episodes(detail.get('episodes') or public.get('episodes') or [],selected,episode_scope)
        known_total=self.browse_facts(detail).get('total_episodes')
        refreshing=False
        source='tmdb' if scope and local_rows else 'catalog'
        total=len(local_rows)
        rows=local_rows[offset:offset+page_size]
        if bangumi_id and episode_scope is None and (not local_rows or not known_total or len(local_rows)<known_total):
            cached=self.public_overview.cached_episode_page(bangumi_id,offset,page_size)
            if cached:
                # Keep TMDB stills only when episode number and air date both agree.
                exact={(row['episode_number'],row['air_date']):row for row in local_rows if row.get('air_date')}
                rows=[{**exact.get((row['episode_number'],row.get('air_date')),{}),**{
                          key:value for key,value in row.items() if value or key=='episode_number'}}
                      for row in self.detail_episodes(cached['episodes'])]
                total=cached['total']
                source='bangumi'
            if not self.public_overview.cached_episode_page(bangumi_id,offset,page_size,stale=False):
                key=f'bangumi:episode-page:{bangumi_id}:{offset}:{page_size}'
                refreshing=self.pending_refresh(key,lambda:self.public_overview.fetch_episode_page(bangumi_id,offset,page_size))
        return {'episodes':rows,'page':page,'page_size':page_size,'total':total,
                'has_more':offset+page_size<total,'season':selected,
                'source':source,'refreshing':refreshing}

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
        return self.public_overview.valid_id((work.get('provider_ids') or {}).get('bangumi'))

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

        total=None
        for candidate in (work.get('total_episodes'),work.get('season_episode_count'),
                          season_data.get('episode_count'),
                          tmdb.get('episode_count') if season is None else None,
                          bangumi.get('total_episodes'),bangumi.get('episode_count')):
            total=self._positive_int(candidate)
            if total is not None:break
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
            # history from episode one can establish an aired total.
            if actual_numbers:
                end=1
                while end in actual_numbers:end+=1
                if end-1==max(actual_numbers):aired_count=end-1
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
        tmdb_status=str(tmdb.get('status') or '').lower()
        provider_status={'ended':'FINISHED','released':'FINISHED','canceled':'CANCELLED',
                         'cancelled':'CANCELLED','returning series':'RELEASING'}.get(tmdb_status)
        mapped_status=provider_status if season is None else None
        if mapped_status and status in (None,'UNKNOWN','','NOT_YET_RELEASED'):
            status=mapped_status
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

    def browse_backdrop(self,work,artwork_cache=None):
        scope=self.tmdb_scope(work)
        if not scope:return ''
        kind,number,season,episode=scope
        key=self.browse_artwork_key(scope)
        artwork=(self.store.cache_get(key,stale=True) if artwork_cache is None else artwork_cache.get(key)) or {}
        public=self.public_tmdb_data(kind,number)
        normalize=lambda value:self.metadata.artwork_url(value,'w1280')
        blocked={normalize(url) for url in artwork.get('excluded_backdrops') or []}
        gallery=[normalize(url) for url in artwork.get('backdrops') or []]
        parent=normalize(public.get('backdrop_url'))
        own=normalize(work.get('backdrop_url'))
        if kind=='tv' and (season!=1 or episode is not None):
            # Series artwork is not a match for an explicitly different season or a special.
            return own if episode is None and own and own!=parent and own not in gallery and own not in blocked else ''
        return next((url for url in [own,*gallery,parent] if url and url not in blocked),'')

    def browse_presentations(self,works):
        rows=list(works)
        bids={self.browse_subject(row) for row in rows}-{''}
        same_scope={self.browse_artwork_key(scope) for row in rows if (scope:=self.tmdb_scope(row))}
        keys=[*same_scope,*(self.public_overview.cache_key(bid) for bid in bids),
              *(self.public_overview.facts_key(bid) for bid in bids)]
        values={}
        for start in range(0,len(keys),400):
            batch=keys[start:start+400]
            values.update({row['key']:json.loads(row['payload']) for row in self.store.all(
                'SELECT key,payload FROM catalog_cache WHERE key IN ('+','.join('?' for _ in batch)+')',batch)})
        posters=self.public_overview.cached_posters(bids)
        return [self.browse_card(row,posters,values) for row in rows]

    def browse_card(self,work,posters,values):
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
        data=self.home_presentation(work,posters)
        facts=self.browse_facts(work,values)
        return {'id':work['id'],'title':data['homeTitle'],'title_zh':chinese(data['homeTitle']),
                'homePoster':data['homePoster'],'homePosterFallback':data['homePosterFallback'],
                'backdrop_url':self.browse_backdrop(work,values),'overviewZh':overview,
                'ratings':self.catalogue_ratings(work),'status':facts.get('status',work.get('status')),'genres':work.get('genres'),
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

    def home_presentation(self,work,public_covers=None):
        title=self.home_title(work)
        scope=self.tmdb_scope(work)
        poster=''
        if scope:
            key=self.tmdb_cache_key('tmdb:poster-ja:v1',scope[:3])
            with self._lock:
                cached=self._home_posters.get(key,('',0))[0]
            url=cached or self._public_posters.get(self.tmdb_cache_key('',scope[:3]).lstrip(':'),'')
            poster=self.metadata.artwork_url(url,'w500')
        # These are existing poster fields, never a banner, backdrop, still or title logo.
        candidates=[poster]
        mikan_poster=work.get('mikan_poster_url')
        original=work.get('poster_url') or work.get('image')
        if original and original!=mikan_poster and not work.get('tmdb_link_conflict') and original!=work.get('backdrop_url'):
            candidates.append(original)
        if scope:
            kind,ident,season,_=scope
            public=self.public_tmdb_data(kind,ident)
            if season is not None:
                candidates.append(self.metadata.artwork_url(self._public_season_posters.get(f'{ident}:{season}'),'w500'))
            if kind=='movie' or season==1:
                candidates.append(self.metadata.artwork_url(public.get('poster_url') or public.get('poster_path'),'w500'))
        if len({url for url in candidates if url})<2:
            bid=self.public_overview.valid_id((work.get('provider_ids') or {}).get('bangumi'))
            if bid:
                candidates.append(self.public_overview.cached_poster(bid) if public_covers is None else public_covers.get(bid))
        candidates.append(mikan_poster)
        candidates=list(dict.fromkeys(url for url in candidates if url))
        poster,backup=(candidates+['',''])[:2]
        return {'homeTitle':title,'homePoster':poster,'homePosterFallback':backup}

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
        fields={'id','canonical_id','bangumiId','mikan_id','mikanBangumiId','title','year','image','poster_url','portrait_url',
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
        key='bangumi:presentation:'+bid
        if self.public_overview.should_refresh(bid,need_overview=need_overview,need_poster=need_poster):
            return self.pending_refresh(key,lambda:self.public_overview.refresh(
                bid,need_overview=need_overview,need_poster=need_poster))
        with self._lock:return key in self._inflight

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
        if not overview and bid:
            pending=self.queue_public_presentation(bid,need_overview=True,need_poster=False)
            overview=chinese(self.public_overview.cached(bid),overview=True)
            out['metadata_pending']=bool(out.get('metadata_pending') or pending)
        out['overviewZh']=overview
        detail=self.detail_metadata(out,work,scope=scope,bangumi_id=bid,include_episodes=include_episodes)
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
            episodes=self.detail_episodes(rows,season,episode_scope)
            result['episodes']=episodes

        credits=work.get('credits') or {}
        if not any(credits.values()):credits=public.get('credits') or {}
        result['credits']=self.detail_credits(credits)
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
                    result['episodes']=self.detail_episodes(cached.get('episodes') or [],season,episode_scope)
                if type(cached.get('eps_count')) is int and cached['eps_count']>0:
                    result['bangumi_episode_count']=cached['eps_count']
                if not result['relations']:
                    result['relations']=self.detail_related(cached.get('relations') or [],'relation',namespace='bangumi')
                if not result['characters']:
                    result['characters']=self.bangumi_characters(cached.get('characters') or [])
                if self.public_overview.should_refresh_detail(bangumi_id):
                    result['metadata_pending']=True
                    self.queue_public_detail(bangumi_id)
            elif self.public_overview.should_refresh_detail(bangumi_id):
                result['metadata_pending']=True
                self.queue_public_detail(bangumi_id)
        return result

    @staticmethod
    def detail_episodes(rows,season=None,episode=None):
        result=[]
        for row in rows:
            if not isinstance(row,dict):continue
            number=row.get('episode_number')
            if type(number) is not int or number<=0:continue
            row_season=row.get('season_number')
            if season is not None and row_season not in (None,season):continue
            if episode is not None and number!=episode:continue
            value={k:row.get(k) for k in ('id','season_number','episode_number','air_date','runtime','duration') if row.get(k) is not None}
            value['title_zh']=row.get('title_zh') or row.get('name') or row.get('title') or ''
            value['title']=row.get('title') or row.get('name') or ''
            value['overviewZh']=chinese(row.get('overviewZh'),overview=True) or Catalog.local_overview(row)
            still=row.get('still_url') or row.get('still') or row.get('still_path')
            value['still_url']=Metadata.artwork_url(still,'w780')
            result.append(value)
        result.sort(key=lambda item:item.get('episode_number',0))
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
                           'profile_url':'','voice_actors':row.get('voice_actors') or []})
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
            image=row.get('poster_url') or row.get('poster_path')
            if namespace=='bangumi':
                image=self.public_overview.poster_url(image or (row.get('images') or {}).get('medium') or (row.get('images') or {}).get('large'))
            else:image=Metadata.artwork_url(image,'w500')
            if local and self.demonstrably_live_action(local):continue
            if kind=='recommendation' and namespace=='tmdb' and not local and 16 not in (row.get('genre_ids') or []):continue
            released=self._verified_date(row.get('first_air_date') or row.get('release_date') or row.get('date'))
            result.append({'id':local.get('id','') if local else '','provider_id':str(provider_id),'title':title,
                           'relation':row.get('relation') or row.get('type_name') or kind,
                           'poster_url':image,'year':(local or {}).get('year') or (int(released[:4]) if released else None)})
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
        key='bangumi:detail:'+str(bangumi_id)
        return self.pending_refresh(key,lambda:self.public_overview.refresh_detail(bangumi_id))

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
        if self.store.cache_get(key) is not None:return False
        if cached is None:cached=self.store.cache_get(key,stale=True)
        def refresh():
            try:result=self.metadata.title(kind,ident,season,episode=episode) if episode is not None else self.metadata.title(kind,ident,season)
            except AppError:
                if not self._closed:self.store.cache_set(key,cached or {},300)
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
            ttl=86400 if result.get('overview_zh') else 3600
            self.store.cache_set(key,result,ttl)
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
        cached=self.store.cache_get(key,stale=True)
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
                      'production_companies','relations','recommendations','known_seasons']:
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
        if not logos:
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
        blocked=set(cached.get('excluded_backdrops') or [])
        backdrops=[url for url in cached.get('backdrops',[]) if url not in blocked]
        if not backdrops:
            legacy=[self.metadata.artwork_url(url,'w1280') for url in (work.get('backdrop_url'),public.get('backdrop_url'))]
            backdrops=list(dict.fromkeys(url for url in legacy if url and url not in blocked))
        logos=self.scoped_logos(work,identity,logos,public)
        out['detail_artwork']={'backdrops':backdrops,'logos':logos,'logo_language':'ja' if logos else None,
                               'tmdb_id':int(ident),'media_type':kind}
        out['metadata_pending']=bool(work.get('metadata_pending') or pending)
        return out

    def scoped_logos(self,work,identity,candidates,public=None):
        """A series-wide TV logo gallery cannot confirm a season or story arc."""
        kind,ident=identity
        if kind!='tv':return candidates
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
        if season is None:return []
        known={n for n in work.get('known_seasons') or [] if type(n) is int and n>0}
        with self._lock:cached=self._logo_seasons.get(ident)
        if cached is None:
            rows=self.seed_query("SELECT payload FROM works WHERE CAST(json_extract(payload,'$.tmdb_id') AS TEXT)=?",(ident,))
            rows+=self.store.all("SELECT payload FROM catalog_works WHERE CAST(json_extract(payload,'$.tmdb_id') AS TEXT)=?",(ident,))
            cached=set()
            for row in rows:
                linked=self.tmdb_scope(json.loads(row['payload']))
                if linked and linked[:2]==identity and linked[2]>0:cached.add(linked[2])
            with self._lock:self._logo_seasons[ident]=cached
        known.update(cached);known.add(season)
        public=public or {}
        if any(n>1 for n in known) or len(known)>1 or int(public.get('number_of_seasons') or 0)>1:return []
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

    def search(self,term):
        term=str(term).strip()[:200]
        if not term:return {'query':'','results':[],'count':0}
        with self._lock:
            if self._search_index is None:
                self._search_index=fuzzy.build_index(({**row,'tmdbTitle':self.tmdb_display(row)} for row in self.all_works()))
            index=self._search_index
        items=fuzzy.search(index,term)
        def refresh():
            page=self.fetch('/Home/Search?'+urllib.parse.urlencode({'searchstr':term}),300)
            pattern=r'<a[^>]*href=["\']/Home/Bangumi/(\d+)["\'][^>]*>[\s\S]*?<span[^>]*data-src=["\']([^"\']+)["\'][\s\S]*?<div[^>]*class=["\']an-text["\'][^>]*title=["\']([^"\']+)["\']'
            found=set()
            for match in re.finditer(pattern,page):
                bid,image,title=match.groups()
                if bid in found:continue
                found.add(bid);image=urllib.parse.urljoin(self.config.mikan_url,image)
                self.save_works([self.decorate({'bangumiId':bid,'mikan_id':bid,'title':html.unescape(title),'image':image,'poster_url':image})])
        key='search:'+term
        if self.store.cache_get(key) is None:
            def update():refresh();self.store.cache_set(key,True,600)
            self.background(key,update)
        unique={}
        posters=self.public_overview.cached_posters({self.browse_subject(row) for row in items}-{''})
        for row in items:
            ident=str(row.get('canonical_id') or row.get('id') or row.get('mikan_id'))
            if ident not in unique:unique[ident]={**self.summary(row),**self.home_presentation(row,posters)}
        return {'query':term,'results':list(unique.values()),'count':len(unique),'refreshing':key in self._inflight}

    def mikan_detail(self,bid,subgroup_id=None,expanded=False):
        if not str(bid).isdigit():raise AppError('INVALID_MIKAN_ID','蜜柑作品标识不正确')
        page=self.fetch('/Home/Bangumi/'+str(bid),600)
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
            if expanded and (not subgroup_id or str(subgroup_id)==sg) and 'js-expand-episode' in chunk:
                source=self.fetch('/Home/ExpandEpisodeTable?'+urllib.parse.urlencode({'bangumiId':bid,'subtitleGroupId':sg,'take':500}),600)
            resources=parser.parse_mikan_table_rows(source)
            for r in resources:
                if r.get('torrentUrl'):r['torrentUrl']=self.config.mikan_url+urllib.parse.urlsplit(r['torrentUrl']).path
                r['subgroupId']=sg;r['subgroupName']=name
                r['release']=parse_release(r['title'],sg,name)
            groups.append({'subgroupId':sg,'subgroupName':name,'publisherId':publisher[1] if publisher else '', 'resources':resources,'resourceCount':len(resources),'status':'normal'})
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
