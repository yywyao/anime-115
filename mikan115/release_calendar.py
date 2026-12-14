"""Monthly airings from dated public episodes and established film premieres."""
from datetime import date, datetime, timedelta, timezone
from http.client import HTTPException
import json
import re
import threading
import time

from .errors import AppError, ProviderError
from .http_client import BANGUMI_COOLDOWN, retry_after_seconds
from . import calendar_archive
from .follow_calendar import get_timezone
from .public_search import PublicSearch

SEASONS = ('冬', '春', '夏', '秋')


class ReleaseCalendar:
    def __init__(self, store, catalogue, collections):
        self.store, self.catalogue, self.collections = store, catalogue, collections
        # AniList schedules stay in a bounded process cache, never in the seed
        # or persistent catalogue. Access is guarded by the catalogue lock.
        self._airing_months={}
        # Scheduled and request-triggered Bangumi work share one network lane.
        # Never hold the catalogue lock while sleeping or talking to upstream.
        self._bangumi_lock=threading.Lock()

    def _bangumi_cooldown(self):
        until=self.store.cache_get(BANGUMI_COOLDOWN) or 0
        return max(0,until-time.time())

    def _bangumi_request(self, url, **kwargs):
        if self._bangumi_cooldown():
            error=ProviderError()
            error.provider_status=429
            raise error
        next_request=self.store.cache_get('calendar:bangumi-next-request:v1') or 0
        delay=max(0,min(1,next_request-time.time()))
        if delay:time.sleep(delay)
        try:
            return self.catalogue.public_overview.http.json('GET',url,
                headers={'User-Agent':'Anime115/1.0 (public catalog)'},**kwargs)
        except ProviderError as error:
            if getattr(error,'provider_status',0)==429:
                seconds=retry_after_seconds(getattr(error,'retry_after',None))
                self.store.cache_set(BANGUMI_COOLDOWN,time.time()+seconds,seconds)
            raise
        finally:
            self.store.cache_set('calendar:bangumi-next-request:v1',time.time()+1,2)

    def refresh_scheduled(self):
        """One slow, resumable exact-subject update, independent of page visits.

        Discovery is weekly and is never an episode schedule. No archive is
        downloaded here: locally verified imports remain readable offline.
        """
        if not self.catalogue.config.catalog_auto_update or self.catalogue._closed:
            return {'state':'disabled'}
        cooldown=self._bangumi_cooldown()
        if cooldown:return {'state':'cooldown','retry_after':int(cooldown)+1}
        today=datetime.now(timezone(timedelta(hours=8))).date()
        first=today.replace(day=1)
        quarter=(today.month-1)//3
        next_year=today.year+(quarter==3)
        next_quarter=(quarter+1)%4
        end_month=next_quarter*3+4
        last=date(next_year+int(end_month>12),(end_month-1)%12+1,1)
        # Weekly discovery also finds ongoing series whose premiere is years old.
        self.refresh_current_subjects(first,last,today,synchronous=True)
        if self._bangumi_cooldown():return {'state':'cooldown'}
        works,covered=self.works_for(first-timedelta(days=7),last+timedelta(days=7),'all',None)
        ongoing=set(self.store.cache_get('calendar:current-subjects:v1',stale=True) or [])
        targets={(today.year,SEASONS[quarter]),(next_year,SEASONS[next_quarter])}
        candidates=[]
        for work in works:
            subject=self.catalogue.browse_subject(work)
            if not subject or work.get('media_type')=='movie':continue
            active=any((row.get('air_date') or '')>=first.isoformat() for row in covered.get(subject,[]))
            if subject in ongoing or active or (work.get('year'),work.get('release_season')) in targets:
                candidates.append(work)
        subjects=list(dict.fromkeys(self.catalogue.browse_subject(work) for work in candidates))
        # Coverage/retry are durable cursors: successes and failures both allow
        # the next subject forward; unfinished pages continue on the next tick.
        pending=[subject for subject in subjects
            if self.store.cache_get('calendar:episode-coverage:'+subject) is None
            and self.store.cache_get('calendar:episode-retry:'+subject) is None]
        if not pending:return {'state':'idle','subjects':len(subjects)}
        subject=pending[0]
        try:
            outcome=self.fetch_episode_index(subject,max_pages=2)
        except (ProviderError,HTTPException,OSError):
            outcome='failed'
        if outcome=='busy':return {'state':'busy'}
        if outcome!='partial' and self.store.cache_get('calendar:episode-coverage:'+subject) is None and self.store.cache_get('calendar:episode-retry:'+subject) is None:
            self.store.cache_set('calendar:episode-retry:'+subject,True,max(900,self._bangumi_cooldown()))
        progress={'state':outcome or 'updated','subject':subject,'observed_at':time.time()}
        self.store.cache_set('calendar:scheduled-progress:v1',progress,366*86400)
        return progress

    def list(self, month='', view='all', user=None):
        if view not in {'all','collection','following'}:
            raise AppError('INVALID_CALENDAR_VIEW','日历筛选无效')
        if view!='all' and user is None:
            raise AppError('AUTH_REQUIRED','请先登录',401)
        zone_name = self.store.setting('calendar_timezone:'+str(user['id']),'UTC+08:00') if user else 'UTC+08:00'
        zone = get_timezone(zone_name)
        today = datetime.now(zone).date()
        month = month or today.isoformat()[:7]
        if not re.fullmatch(r'(?:19[5-9][0-9]|20[0-9]{2})-(?:0[1-9]|1[0-2])',month):
            raise AppError('INVALID_MONTH','月份无效')
        start = date.fromisoformat(month+'-01')
        stop = date(start.year+int(start.month==12),start.month%12+1,1)
        first, last = start-timedelta(days=7), stop+timedelta(days=7)
        archive = calendar_archive.bounds(self.store,start,stop)
        chosen, covered = self.works_for(first,last,view,user)
        events=[]
        dated=[]
        bangumi_seen=set()
        for work in chosen:
            subject=self.catalogue.browse_subject(work)
            for episode in self.episodes(work,covered):
                day, instant = self.date_in_zone(episode,zone)
                if day is None or not first<=day<last:
                    continue
                if subject and episode.get('bangumi_episode_id') is not None:
                    identity=(subject,str(episode['bangumi_episode_id']))
                    if identity in bangumi_seen:continue
                    bangumi_seen.add(identity)
                dated.append((work,episode,day,instant))
        airing, airing_state = self.anilist_airings(first,last,zone,chosen,view)
        seen={(work['id'],episode.get('episode_number')) for work,episode,_,_ in dated}
        for work,episode in airing:
            if (work['id'],episode['episode_number']) in seen:continue
            day,instant=self.date_in_zone(episode,zone)
            if day is not None and first<=day<last:
                dated.append((work,episode,day,instant))
                seen.add((work['id'],episode['episode_number']))
        # Artwork/title projection is expensive; most seasonal candidates have no
        # dated episode in this month. Never project their unused cards.
        event_works={work['id']:work for work,_,_,_ in dated}
        cards={row['id']:row for row in self.catalogue.browse_presentations(event_works.values())}
        # Exact local review and neutral season metadata remain readable without
        # a live key. Candidate language metadata never becomes pixel review.
        backgrounds={}
        for ident,work in event_works.items():
            state=cards.get(ident,{}).get('textlessBackdropState') or {}
            if not state or state.get('reason')=='ARTWORK_MAPPING_REQUIRED':
                state=self.catalogue.textless_artwork(work,'backdrop',touch=False)
            urls=[state['url']] if state.get('verified') else []
            allowed_sources={'TMDB_NEUTRAL_EXACT_SCOPE','ANILIST_BANNER_EXACT_SCOPE',
                             'first_season_fallback'}
            candidates=state.get('candidate_urls') or []
            if 'candidate_sources' in state:
                sources=state.get('candidate_sources') or {}
                urls.extend(url for url in candidates if sources.get(url) in allowed_sources)
            elif state.get('candidate_reason') in allowed_sources:
                # Older cached cards predate per-URL provenance.  Keep their
                # existing reason-based contract without trusting new cards.
                urls.extend(candidates)
            backgrounds[ident]=list(dict.fromkeys(urls))
        for work,episode,day,instant in dated:
            card = cards.get(work['id'],{})
            candidates=backgrounds[work['id']]
            background=next(iter(candidates),'')
            events.append({'work_id':work['id'],'title':card.get('title') or work.get('title'),'date':day.isoformat(),
                'time':instant.strftime('%H:%M') if instant else None,'episode':episode.get('episode_number'),
                'event_type':'episode' if episode.get('episode_number') else 'premiere',
                'episode_id':episode.get('bangumi_episode_id'),
                'date_source':episode.get('date_source'), 'date_precision':'minute' if instant else 'day',
                'source_url':episode.get('source_url'), 'season':episode.get('season'),
                'source_updated_at':datetime.fromtimestamp(episode['observed_at'],timezone.utc).isoformat()
                    if episode.get('observed_at') else None,
                'background':background,'backdrop_candidates':candidates,
                'first_season_fallback':bool(background and 'backdrop' in (card.get('first_season_fallback') or [])),
                'poster_candidates':card.get('poster_candidates') or [],'logo_candidates':[],
                'upcoming':instant>datetime.now(timezone.utc) if instant else day>=today})
        refresh_works=chosen
        if archive and view=='all':
            ongoing=set(self.store.cache_get('calendar:current-subjects:v1',stale=True) or [])
            exact={self.catalogue.browse_subject(work) for work,_,day,_ in dated if start<=day<stop}
            refresh_works=[]
            for work in chosen:
                subject=self.catalogue.browse_subject(work)
                day=self.catalogue._verified_date(work.get('air_date') or work.get('bangumi_air_date'))
                if subject in ongoing or subject in exact or (day and first.isoformat()<=day<last.isoformat()):
                    refresh_works.append(work)
            # Check missing schedules first, then look for reschedules among ongoing series.
            # A snapshot of an already finished month does not trigger a bulk API walk.
            refresh_works.sort(key=lambda work:self.catalogue.browse_subject(work) in exact)
            if stop<=today-timedelta(days=14):refresh_works=[]
        states=[self.refresh_episodes(refresh_works),airing_state,self.refresh_current_subjects(start,stop,today)]
        # Refresh an open month as soon as the atomic archive import becomes visible.
        if self.catalogue.config.catalog_auto_update and not self.catalogue._closed:
            job=self.store.one('SELECT details,next_due FROM catalog_sync WHERE key=?',(calendar_archive.JOB,))
            if job and job['next_due']>self.catalogue.clock() and json.loads(job['details']).get('status')=='refreshing':
                states.append({'complete':False,'refreshing':True,'retry_after':2})
            elif job:
                # An already open tab can predate the next scheduled job.
                states.append({'complete':True,'refreshing':False,'retry_after':max(15,min(900,int(job['next_due']-self.catalogue.clock())+5))})
            elif not (chosen or airing):
                # An empty first request may precede registration of the archive job.
                states.append({'complete':True,'refreshing':False,'retry_after':15})
        # An empty cold catalogue gives no evidence about coverage of a month.
        complete=bool(chosen or airing) and all(state['complete'] for state in states) and not (archive and view=='all')
        refreshing=any(state['refreshing'] for state in states)
        retry_after=min((state['retry_after'] for state in states if state.get('retry_after')),default=None)
        return {'month':month,'today':today.isoformat(),'timezone':zone_name,
                'complete':complete,'refreshing':refreshing,'retry_after':retry_after,
                'archive':{'name':archive['name'],'captured_at':datetime.fromtimestamp(archive['observed_at'],timezone.utc).isoformat(),
                           'first_day':archive['first_day'],'last_day_exclusive':archive['last_day']} if archive else None,
                'events':sorted(events,key=lambda item:
                (item['date'],item['time'] or '',item['title'] or '',item['episode'] or 0))}

    def works_for(self, first, last, view, user):
        catalogue=self.catalogue
        covered={}
        # Retain the date-covered slice of already fetched long-running subjects too.
        rows=self.store.all('''WITH matching AS (SELECT DISTINCT substr(c.key,
                CASE WHEN c.key LIKE 'bangumi:detail:v2:%' THEN 19 ELSE 26 END) subject
            FROM catalog_cache c,
            json_each(CASE WHEN c.key LIKE 'bangumi:detail:v2:%'
                THEN json_extract(c.payload,'$.episodes') ELSE c.payload END) j
            WHERE (c.key LIKE 'bangumi:episode-index:v1:%' OR c.key LIKE 'bangumi:detail:v2:%')
            AND ((json_extract(j.value,'$.air_date')>=? AND json_extract(j.value,'$.air_date')<?)
                OR (substr(json_extract(j.value,'$.air_datetime'),1,10)>=?
                    AND substr(json_extract(j.value,'$.air_datetime'),1,10)<?))
            UNION SELECT CAST(subject_id AS TEXT) FROM calendar_bangumi_dates WHERE air_date>=? AND air_date<?)
            SELECT c.key,c.payload,c.expires_at FROM catalog_cache c WHERE
            (c.key LIKE 'bangumi:episode-index:v1:%' OR c.key LIKE 'bangumi:detail:v2:%')
            AND substr(c.key,CASE WHEN c.key LIKE 'bangumi:detail:v2:%' THEN 19 ELSE 26 END)
                IN (SELECT subject FROM matching)
            ORDER BY c.expires_at,c.key''',((first-timedelta(days=1)).isoformat(),(last+timedelta(days=1)).isoformat())*2
            +(first.isoformat(),last.isoformat()))
        for row in rows:
            subject=row['key'].rsplit(':',1)[-1]
            if catalogue.public_overview.valid_id(subject) and subject not in calendar_archive.SANDBOX_SUBJECT_IDS:
                payload=json.loads(row['payload'])
                if row['key'].startswith('bangumi:detail:'):
                    if str(payload.get('id'))!=subject:continue
                    payload=payload.get('episodes') or []
                source='bangumi-cache'
                if row['key'].startswith('bangumi:episode-index:'):
                    proof=self.store.one('SELECT expires_at FROM catalog_cache WHERE key=?',('calendar:episode-coverage:'+subject,))
                    if proof and abs(proof['expires_at']-row['expires_at'])<10:source=calendar_archive.LIVE
                covered.setdefault(subject,[]).extend({**ep,'date_source':source,
                    'observed_at':row['expires_at']-86400 if source==calendar_archive.LIVE else 0,
                    'date_order':row['expires_at']-86400}
                    for ep in payload if isinstance(ep,dict))
        structured=calendar_archive.dated_rows(self.store,first,last,covered)
        for subject, dates in structured.items():
            covered.setdefault(subject,[]).extend({**row,'date_source':row['source']} for row in dates)
        terms, args = [], []
        for edge in (first-timedelta(days=150),first,last):
            terms.append('(year=? AND season=?)')
            args.extend((edge.year,SEASONS[(edge.month-1)//3]))
        # Include the intervening seasonal worksets across calendar year boundaries.
        cursor = first-timedelta(days=150)
        while cursor<last:
            terms.append('(year=? AND season=?)')
            args.extend((cursor.year,SEASONS[(cursor.month-1)//3]))
            cursor+=timedelta(days=60)
        current=datetime.now(timezone(timedelta(hours=8))).date()
        ongoing=self.store.cache_get('calendar:current-subjects:v1',stale=True) or []
        ongoing=ongoing if first+timedelta(days=7)<=current<last-timedelta(days=7) else []
        if view=='all':
            archive_works=calendar_archive.local_works(self.store,structured,first,last)
            rows=catalogue.seed_rows('WHERE '+' OR '.join(terms),args,1500)
            # The current official weekday list identifies ongoing old series.
            # Its subject premiere date is NEVER an episode event.
            subjects=list(dict.fromkeys([*ongoing,*covered,*archive_works]))
            for offset in range(0,len(subjects),400):
                batch=subjects[offset:offset+400]
                rows+=catalogue.seed_rows("WHERE CAST(json_extract(payload,'$.provider_ids.bangumi') AS TEXT) IN ("
                    +','.join('?' for _ in batch)+')',batch,1000)
            present={catalogue.browse_subject(work) for work in rows}
            for subject, row in archive_works.items():
                if subject in present:continue
                rows.append({'id':'public:bangumi:'+subject,'title':row['title'],'provider_ids':{'bangumi':subject},
                             'bangumi_air_date':row['premiere_date']})
        else:
            if view=='collection':
                ids=[row['work_id'] for row in self.collections.list(user['id'])]
            else:
                states=self.store.all('''SELECT DISTINCT work_id FROM subscriptions WHERE user_id=? AND enabled=1
                    AND removed=0 AND lifecycle='following' AND work_id!='' ''',(user['id'],))
                ids=[row['work_id'] for row in states]
            rows=[]
            for offset in range(0,len(ids),400):
                batch=ids[offset:offset+400]
                rows+=catalogue.seed_rows('WHERE id IN ('+','.join('?' for _ in batch)+')',batch,len(batch))
        verified=catalogue.browse_unique(row for row in {r['id']:r for r in rows}.values()
            if catalogue.browse_subject(row) not in calendar_archive.SANDBOX_SUBJECT_IDS
            and not catalogue.demonstrably_live_action(row))
        ongoing=set(ongoing)
        # Hydrate current broadcasts before old seasonal candidates so a cold
        # December view does not wait for the whole spring/summer workset.
        verified.sort(key=lambda work:(catalogue.browse_subject(work) not in ongoing,
            -work['year'] if type(work.get('year')) is int else 0,
            -SEASONS.index(work.get('release_season')) if work.get('release_season') in SEASONS else 0))
        return verified,covered

    def refresh_episodes(self, works):
        """Refresh a bounded public batch after responding with available dates.

        One catalogue-owned worker coalesces all months/accounts; public cache
        keys contain no account state. Failed fetches retain dates and back off.
        The next request reads the newly persisted dates without a month cache.
        """
        catalogue=self.catalogue
        enabled=catalogue.config.catalog_auto_update and not catalogue._closed
        subjects=list(dict.fromkeys(catalogue.browse_subject(work) for work in works if work.get('media_type')!='movie'))
        subjects=[subject for subject in subjects if subject]
        keys={f'bangumi:episode-index:v1:{subject}' for subject in subjects}
        keys.update(f'calendar:episode-retry:{subject}' for subject in subjects)
        keys.update(f'calendar:episode-coverage:{subject}' for subject in subjects)
        fresh=set()
        names=list(keys)
        for offset in range(0,len(names),400):
            batch=names[offset:offset+400]
            fresh.update(row['key'] for row in self.store.all('SELECT key FROM catalog_cache WHERE expires_at>? AND key IN ('
                         +','.join('?' for _ in batch)+')',(time.time(),*batch)))
        missing=[subject for subject in subjects if f'bangumi:episode-index:v1:{subject}' not in fresh
                 or f'calendar:episode-coverage:{subject}' not in fresh]
        cooldown=self._bangumi_cooldown()
        pending=[subject for subject in missing if f'calendar:episode-retry:{subject}' not in fresh][:4] if not cooldown else []
        state={'complete':not missing,'refreshing':bool(pending and enabled),
               'retry_after':int(cooldown)+1 if cooldown and missing and enabled else
                   2 if pending and enabled else 900 if missing and enabled else None}
        if not pending or not enabled:return state
        def refresh():
            for subject in pending:
                if catalogue._closed or self._bangumi_cooldown():return
                outcome=None
                try:
                    outcome=self.fetch_episode_index(subject)
                except (ProviderError,HTTPException,OSError):
                    pass
                finally:
                    if outcome not in {'partial','busy'} and self.store.cache_get('calendar:episode-coverage:'+subject) is None and self.store.cache_get('calendar:episode-retry:'+subject) is None:
                        self.store.cache_set('calendar:episode-retry:'+subject,True,900)
        catalogue.background('calendar-episodes',refresh)
        return state

    def fetch_episode_index(self, subject, *, max_pages=10):
        """Persist exact pages and dates; never erase a valid date with a blank.

        A scheduled pass requests at most two pages for one subject. The durable
        offset resumes long-running series after restart; malformed pagination
        restarts that subject after backoff without discarding existing dates.
        """
        if not self._bangumi_lock.acquire(blocking=False):return 'busy'
        try:
            if self._bangumi_cooldown():return 'cooldown'
            return self._fetch_episode_index(subject,max_pages=max_pages)
        finally:
            self._bangumi_lock.release()

    @staticmethod
    def _merge_episode_dates(previous, rows):
        merged={row['episode_number']:row for row in previous if isinstance(row,dict) and row.get('episode_number')}
        for row in rows:
            number=row['episode_number']
            old=merged.get(number,{})
            # Missing upstream dates (including an entirely empty index) are
            # absence of evidence, never a cancellation of a verified schedule.
            partial=calendar_archive.partial_date(row.get('air_date'))
            conflict=(partial and old.get('bangumi_episode_id')==row.get('bangumi_episode_id')
                      and row.get('bangumi_episode_id') and not str(old.get('air_date')).startswith(partial))
            if old.get('air_date') and not calendar_archive.verified_date(row.get('air_date')) and not conflict:
                continue
            merged[number]=row
        return list(merged.values())

    def _fetch_episode_index(self, subject, *, max_pages):
        overview=self.catalogue.public_overview
        key='bangumi:episode-index:v1:'+subject
        checkpoint_key='calendar:episode-pages:v1:'+subject
        checkpoint=self.store.cache_get(checkpoint_key) or {}
        rows=checkpoint.get('rows',[])
        seen_ids=set(checkpoint.get('seen_ids',[]))
        total=checkpoint.get('total')
        offset=checkpoint.get('offset',0)
        previous=self.store.cache_get(key,stale=True) or []
        try:
            for page in range(max(1,min(10,max_pages))):
                if self.catalogue._closed:return 'closed'
                url='https://api.bgm.tv/v0/episodes?'+f'subject_id={subject}&type=0&limit=200&offset={offset}'
                for attempt in range(2):
                    try:
                        value=self._bangumi_request(url)
                        break
                    except ProviderError as error:
                        status=getattr(error,'provider_status',0) or 0
                        transient=error.code=='UPSTREAM_UNAVAILABLE' or 500<=status<600
                        if status==429 or attempt or not transient:raise
                        time.sleep(0.25)
                if not isinstance(value,dict):raise ProviderError('BANGUMI_EPISODES_INVALID')
                items=value.get('data')
                count=value.get('total')
                if not isinstance(items,list) or type(count) is not int or count<0:
                    raise ProviderError('BANGUMI_EPISODES_INVALID')
                if total is not None and count!=total:
                    self.store.cache_set(checkpoint_key,{},1)
                    raise ProviderError('BANGUMI_EPISODES_INVALID')
                total=count
                if value.get('offset',offset)!=offset:raise ProviderError('BANGUMI_EPISODES_INVALID')
                if len(items)>200 or offset+len(items)>total or (offset<total and not items):raise ProviderError('BANGUMI_EPISODES_INVALID')
                if any(not isinstance(row,dict) or row.get('subject_id')!=int(subject) for row in items):
                    raise ProviderError('BANGUMI_EPISODES_INVALID')
                for row in items:
                    ident=row.get('id')
                    if ident is None:continue
                    if type(ident) is not int or ident<1 or ident in seen_ids:raise ProviderError('BANGUMI_EPISODES_INVALID')
                    seen_ids.add(ident)
                rows.extend(overview.episode_rows(items))
                offset+=len(items)
                if offset>=total:
                    merged=self._merge_episode_dates(previous,rows)
                    calendar_archive.write_live(self.store,subject,rows)
                    self.store.cache_set(key,merged,86400)
                    complete=bool(rows) and all(calendar_archive.verified_date(row.get('air_date')) for row in rows)
                    if complete:self.store.cache_set('calendar:episode-coverage:'+subject,True,86400)
                    else:self.store.cache_set('calendar:episode-retry:'+subject,True,6*3600)
                    self.store.cache_set(checkpoint_key,{},1)
                    return 'updated' if complete else 'undated'
                # Only validated pages advance the checkpoint. No account data.
                self.store.cache_set(checkpoint_key,{'offset':offset,'total':total,
                    'rows':rows,'seen_ids':sorted(seen_ids)},7*86400)
            calendar_archive.write_live(self.store,subject,rows)
            self.store.cache_set(key,self._merge_episode_dates(previous,rows),86400)
            return 'partial'
        except (ProviderError,HTTPException,OSError) as error:
            calendar_archive.write_live(self.store,subject,rows)
            # A rate-limit response applies to the source, not an endpoint.
            # Never bypass it via the legacy API.
            if getattr(error,'provider_status',0)==429:return 'cooldown'
            if getattr(error,'code',None)=='BANGUMI_EPISODES_INVALID':
                self.store.cache_set(checkpoint_key,{},1)
            # A valid prefix is useful on a cold install even if a later page
            # times out. It remains uncertified and resumes from its cursor.
            if rows and not previous:
                self.store.cache_set(key,rows,86400)
            if self.store.cache_get(key,stale=True) is None and not self.store.one(
                    'SELECT 1 FROM calendar_bangumi_dates WHERE subject_id=? LIMIT 1',(subject,)):
                overview.fetch_episode_index(subject)
            return 'failed'

    def refresh_current_subjects(self, first, last, today, *, synchronous=False):
        """Discover long-running current subjects without guessing recurrences."""
        catalogue=self.catalogue
        key='calendar:current-subjects:v1'
        if not first<=today<last or self.store.cache_get(key) is not None:
            return {'complete':True,'refreshing':False}
        enabled=catalogue.config.catalog_auto_update and not catalogue._closed
        cooldown=self._bangumi_cooldown()
        retry=self.store.cache_get('calendar:current-subjects-retry') is not None or bool(cooldown)
        def refresh():
            if not self._bangumi_lock.acquire(blocking=False):return
            try:
                value=self._bangumi_request('https://api.bgm.tv/calendar',allow_list=True)
                if not isinstance(value,list) or len(value)!=7:raise ProviderError()
                subjects=[]
                works=[]
                for day in value:
                    if not isinstance(day,dict) or not isinstance(day.get('items'),list):raise ProviderError()
                    for row in day['items']:
                        if not isinstance(row,dict) or row.get('type')!=2:continue
                        ident=catalogue.public_overview.valid_id(row.get('id'))
                        if not ident:continue
                        subjects.append(ident)
                        work=PublicSearch.work({**row,'date':row.get('air_date')})
                        if work:works.append(work)
                existing=set()
                for offset in range(0,len(subjects),400):
                    batch=subjects[offset:offset+400]
                    existing.update(catalogue.browse_subject(work) for work in catalogue.seed_rows(
                        "WHERE CAST(json_extract(payload,'$.provider_ids.bangumi') AS TEXT) IN ("
                        +','.join('?' for _ in batch)+')',batch,1000))
                catalogue.save_works([work for work in works if catalogue.browse_subject(work) not in existing],overwrite=False)
                self.store.cache_set(key,list(dict.fromkeys(subjects)),7*86400)
            except (ProviderError,HTTPException,OSError):
                self.store.cache_set('calendar:current-subjects-retry',True,max(900,self._bangumi_cooldown()))
            finally:
                self._bangumi_lock.release()
        if enabled and not retry:
            if synchronous:refresh()
            else:catalogue.background('calendar-current-subjects',refresh)
        return {'complete':False,'refreshing':enabled and not retry,
                'retry_after':int(cooldown)+1 if cooldown else 900 if retry and enabled else 2 if enabled else None}

    def anilist_airings(self, first, last, zone, chosen, view):
        """Opt-in exact episode schedules; pageInfo, not total, proves coverage.

        At most four 50-row pages per background pass and 40 pages per window.
        A truncated/unavailable window remains incomplete. Only a unique exact
        local AniList ID is linked; no title matching or catalogue import.
        """
        catalogue=self.catalogue
        if not catalogue.config.anilist_catalog_enabled:
            return [],{'complete':True,'refreshing':False}
        start=int(datetime.combine(first,datetime.min.time(),zone).timestamp())
        stop=int(datetime.combine(last,datetime.min.time(),zone).timestamp())
        key=(start,stop)
        now=time.monotonic()
        with catalogue._lock:
            state=self._airing_months.get(key)
            if state is None or state['expires']<=now:
                state={'rows':[],'stale':list(state.get('stale',[])+state['rows'])[-2000:] if state else [],'next':1,'complete':False,
                       'retry':0,'expires':now+300}
                self._airing_months[key]=state
                while len(self._airing_months)>6:
                    del self._airing_months[next(iter(self._airing_months))]
            rows=list(state['stale']+state['rows'])
            complete=state['complete']
            enabled=catalogue.config.catalog_auto_update and not catalogue._closed
            pending=enabled and not complete and state['next']<=40 and state['retry']<=now
            retry_after=2 if pending else max(1,int(state['retry']-now)+1) if enabled and state['retry']>now else None
        def refresh():
            query='''query Anime115Calendar($start:Int!,$stop:Int!,$page:Int!){
              Page(page:$page,perPage:50){pageInfo{hasNextPage}
                airingSchedules(airingAt_greater:$start,airingAt_lesser:$stop,sort:TIME){
                  id mediaId episode airingAt media{id type isAdult}}}}'''
            try:
                for _ in range(4):
                    if catalogue._closed:return
                    with catalogue._lock:page=state['next']
                    payload=catalogue.anilist_catalog._request(catalogue.anilist_catalog.http.json,
                        body={'query':query,'variables':{'start':start-1,'stop':stop,'page':page}})
                    value=(payload.get('data') or {}).get('Page') or {}
                    info=value.get('pageInfo') or {}
                    items=value.get('airingSchedules')
                    if payload.get('errors') or not isinstance(items,list) or len(items)>50 or type(info.get('hasNextPage')) is not bool:
                        raise ProviderError()
                    if info['hasNextPage'] and not items:raise ProviderError()
                    with catalogue._lock:
                        state['rows'].extend(items[:50])
                        state['next']=page+1
                        state['complete']=not info['hasNextPage']
                        if state['complete']:state['stale']=[]
                        state['expires']=time.monotonic()+300
                    if state['complete'] or page>=40:return
            except (ProviderError,HTTPException,OSError):
                with catalogue._lock:
                    state['retry']=time.monotonic()+900
                    state['expires']=state['retry']+300
        if pending:catalogue.background(f'calendar-anilist:{start}:{stop}',refresh)
        valid={}
        for row in rows:
            if not isinstance(row,dict):continue
            media=row.get('media')
            if not isinstance(media,dict) or media.get('type')!='ANIME' or media.get('isAdult') is not False:continue
            if type(row.get('mediaId')) is not int or row['mediaId']!=media.get('id'):continue
            if type(row.get('episode')) is not int or row['episode']<1:continue
            if type(row.get('airingAt')) is not int or not start<=row['airingAt']<stop:continue
            valid[(row['mediaId'],row['episode'])]=row
        valid=list(valid.values())
        works=chosen
        if view=='all':
            works=[]
            subjects=list({str(row['mediaId']) for row in valid})
            for offset in range(0,len(subjects),400):
                batch=subjects[offset:offset+400]
                works+=catalogue.seed_rows("WHERE CAST(json_extract(payload,'$.provider_ids.anilist') AS TEXT) IN ("
                    +','.join('?' for _ in batch)+')',batch,1000)
        by_id={}
        for work in works:
            if catalogue.demonstrably_live_action(work):continue
            ident=str((work.get('provider_ids') or {}).get('anilist') or '')
            by_id.setdefault(ident,{})[work['id']]=work
        result=[]
        seen=set()
        for row in valid:
            matches=by_id.get(str(row['mediaId']),{})
            unique=(row['mediaId'],row['episode'])
            if len(matches)!=1 or unique in seen:continue
            seen.add(unique)
            result.append((next(iter(matches.values())),{'episode_number':row['episode'],
                'date_source':'anilist',
                'air_datetime':datetime.fromtimestamp(row['airingAt'],timezone.utc).isoformat()}))
        return result,{'complete':complete,'refreshing':bool(pending),'retry_after':retry_after}

    def episodes(self, work, covered):
        catalogue=self.catalogue
        subject=catalogue.browse_subject(work)
        scope=catalogue.tmdb_scope(work)
        known=self.deduplicate_dates(covered.get(subject,[]))
        movie=work.get('media_type')=='movie' or (scope and scope[0]=='movie')
        if movie and not any(ep.get('date_source') in {calendar_archive.ARCHIVE,calendar_archive.LIVE,calendar_archive.ANNOUNCED} for ep in known):
            bgm=catalogue.public_bangumi_data(subject)
            tmdb=catalogue.public_tmdb_data(*scope[:2]) if scope else {}
            premiered=next((day for value in (work.get('bangumi_air_date'),bgm.get('date'),bgm.get('air_date'),tmdb.get('release_date'))
                            if (day:=catalogue._verified_date(value))),None)
            return [{'air_date':premiered,'date_source':'catalogue-premiere'}] if premiered else []
        if known:return known
        if not scope or scope[0]!='tv':
            return []
        source = catalogue.public_tmdb_data(*scope[:2])
        # A series-wide row without a season cannot label a particular airing.
        dated=[row for row in source.get('episodes') or [] if row.get('season_number')==scope[2]]
        if (work.get('tmdb_mapping') or {}).get('status')=='linked':
            dated.extend(row for row in work.get('episodes') or [] if row.get('season_number')==scope[2])
        return list({row['episode_number']:{**row,'date_source':'tmdb'} for row in dated
                     if type(row.get('episode_number')) is int and row['episode_number']>0
                     and scope[3] in (None,row['episode_number'])}.values())

    @staticmethod
    def deduplicate_dates(rows):
        def order(row):return row.get('date_order',row.get('observed_at',0))
        by_id={}
        for row in rows:
            number=row.get('episode_number')
            if type(number) is not int or number<1 or not (row.get('air_date') or row.get('air_datetime') or row.get('withdrawn_day')):continue
            ident=row.get('bangumi_episode_id') or row.get('id')
            key=('id',str(ident)) if ident is not None else ('number',number)
            if key not in by_id or order(row)>=order(by_id[key]):by_id[key]=row
        # Different Bangumi records can describe the same normal episode number.
        # Choose its latest verified record to preserve stable calendar keys.
        return list({row['episode_number']:row for row in sorted(by_id.values(),key=order)
                     if not row.get('withdrawn_day')}.values())

    @staticmethod
    def date_in_zone(episode, zone):
        raw=episode.get('air_datetime')
        if isinstance(raw,str):
            try:
                instant=datetime.fromisoformat(raw.replace('Z','+00:00'))
                if instant.tzinfo:
                    local=instant.astimezone(zone)
                    return local.date(),local
            except (ValueError,OverflowError):
                pass
        try:
            return date.fromisoformat(episode.get('air_date') or ''),None
        except (ValueError,TypeError):
            return None,None
