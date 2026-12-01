"""Monthly airings from dated public episodes and established film premieres."""
from datetime import date, datetime, timedelta, timezone
import json
import re
import time

from .errors import AppError, ProviderError
from .follow_calendar import get_timezone

SEASONS = ('冬', '春', '夏', '秋')


class ReleaseCalendar:
    def __init__(self, store, catalogue, collections):
        self.store, self.catalogue, self.collections = store, catalogue, collections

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
        chosen, covered = self.works_for(first,last,view,user)
        events=[]
        dated=[]
        for work in chosen:
            for episode in self.episodes(work,covered):
                day, instant = self.date_in_zone(episode,zone)
                if day is None or not first<=day<last:
                    continue
                dated.append((work,episode,day,instant))
        # Artwork/title projection is expensive; most seasonal candidates have no
        # dated episode in this month. Never project their unused cards.
        event_works={work['id']:work for work,_,_,_ in dated}
        cards={row['id']:row for row in self.catalogue.browse_presentations(event_works.values())}
        for work,episode,day,instant in dated:
            card = cards.get(work['id'],{})
            events.append({'work_id':work['id'],'title':card.get('title') or work.get('title'),'date':day.isoformat(),
                'time':instant.strftime('%H:%M') if instant else None,'episode':episode.get('episode_number'),
                'background':next(iter(card.get('backdrop_candidates') or []),card.get('textlessBackdrop') or ''),
                **{key:card.get(key) or [] for key in ('poster_candidates','backdrop_candidates','logo_candidates')},
                'upcoming':instant>datetime.now(timezone.utc) if instant else day>=today})
        self.refresh_episodes(chosen)
        return {'month':month,'today':today.isoformat(),'timezone':zone_name,'events':sorted(events,key=lambda item:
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
                    AND substr(json_extract(j.value,'$.air_datetime'),1,10)<?)))
            SELECT c.key,c.payload FROM catalog_cache c WHERE
            (c.key LIKE 'bangumi:episode-index:v1:%' OR c.key LIKE 'bangumi:detail:v2:%')
            AND substr(c.key,CASE WHEN c.key LIKE 'bangumi:detail:v2:%' THEN 19 ELSE 26 END)
                IN (SELECT subject FROM matching)
            ORDER BY c.expires_at,c.key''',((first-timedelta(days=1)).isoformat(),(last+timedelta(days=1)).isoformat())*2)
        for row in rows:
            subject=row['key'].rsplit(':',1)[-1]
            if catalogue.public_overview.valid_id(subject):
                payload=json.loads(row['payload'])
                if row['key'].startswith('bangumi:detail:'):
                    if str(payload.get('id'))!=subject:continue
                    payload=payload.get('episodes') or []
                covered.setdefault(subject,[]).extend(ep for ep in payload if isinstance(ep,dict))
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
        if view=='all':
            rows=catalogue.seed_rows('WHERE '+' OR '.join(terms),args,1500)
            subjects=list(covered)
            for offset in range(0,len(subjects),400):
                batch=subjects[offset:offset+400]
                rows+=catalogue.seed_rows("WHERE CAST(json_extract(payload,'$.provider_ids.bangumi') AS TEXT) IN ("
                    +','.join('?' for _ in batch)+')',batch,1000)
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
        verified=catalogue.browse_unique(row for row in {r['id']:r for r in rows}.values() if not catalogue.demonstrably_live_action(row))
        return verified,covered

    def refresh_episodes(self, works):
        """Refresh a bounded public batch after responding with available dates.

        One catalogue-owned worker coalesces all months/accounts; public cache
        keys contain no account state. Failed fetches retain dates and back off.
        The next request reads the newly persisted dates without a month cache.
        """
        catalogue=self.catalogue
        if not catalogue.config.catalog_auto_update or catalogue._closed:return
        subjects=list(dict.fromkeys(catalogue.browse_subject(work) for work in works if work.get('media_type')!='movie'))
        subjects=[subject for subject in subjects if subject]
        keys={f'bangumi:episode-index:v1:{subject}' for subject in subjects}
        keys.update(f'calendar:episode-retry:{subject}' for subject in subjects)
        fresh=set()
        names=list(keys)
        for offset in range(0,len(names),400):
            batch=names[offset:offset+400]
            fresh.update(row['key'] for row in self.store.all('SELECT key FROM catalog_cache WHERE expires_at>? AND key IN ('
                         +','.join('?' for _ in batch)+')',(time.time(),*batch)))
        pending=[subject for subject in subjects if f'bangumi:episode-index:v1:{subject}' not in fresh
                 and f'calendar:episode-retry:{subject}' not in fresh][:4]
        if not pending:return
        def refresh():
            for subject in pending:
                if catalogue._closed:return
                key='bangumi:episode-index:v1:'+subject
                try:
                    catalogue.public_overview.fetch_episode_index(subject)
                except ProviderError:
                    pass
                finally:
                    if self.store.cache_get(key) is None:
                        self.store.cache_set('calendar:episode-retry:'+subject,True,900)
        catalogue.background('calendar-episodes',refresh)

    def episodes(self, work, covered):
        catalogue=self.catalogue
        subject=catalogue.browse_subject(work)
        scope=catalogue.tmdb_scope(work)
        if work.get('media_type')=='movie' or (scope and scope[0]=='movie'):
            bgm=catalogue.public_bangumi_data(subject)
            tmdb=catalogue.public_tmdb_data(*scope[:2]) if scope else {}
            premiered=next((day for value in (bgm.get('date'),bgm.get('air_date'),tmdb.get('release_date'))
                            if (day:=catalogue._verified_date(value))),None)
            return [{'air_date':premiered}] if premiered else []
        if subject:
            known={ep['episode_number']:ep for ep in covered.get(subject,[])
                   if type(ep.get('episode_number')) is int and ep['episode_number']>0
                   and (ep.get('air_date') or ep.get('air_datetime'))}
            if known:
                return list(known.values())
        if not scope or scope[0]!='tv':
            return []
        source = catalogue.public_tmdb_data(*scope[:2])
        # A series-wide row without a season cannot label a particular airing.
        dated=[row for row in source.get('episodes') or [] if row.get('season_number')==scope[2]]
        if (work.get('tmdb_mapping') or {}).get('status')=='linked':
            dated.extend(row for row in work.get('episodes') or [] if row.get('season_number')==scope[2])
        return list({row['episode_number']:row for row in dated
                     if type(row.get('episode_number')) is int and row['episode_number']>0
                     and scope[3] in (None,row['episode_number'])}.values())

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
