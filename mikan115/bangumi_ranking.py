"""Small, exact Bangumi ranking reader used by the catalogue browse endpoint.

The public web filter ``/anime/browser/日本`` currently redirects unauthenticated
requests to a login page. Fallback uses the documented public subjects rank
order with the exact ``日本`` tag. It is a separate ranking scope.
"""

import re
import threading
import time
import urllib.parse

from .errors import ProviderError
from .http_client import HTTP
from .public_presentation import PublicOverview


class BangumiJapaneseRanking:
    """Cache and normalize Bangumi's canonical anime rank order.

    ``snapshot()`` returns source subjects only.  ``entries()`` optionally
    overlays exact local rows and creates a public-subject fallback for rows
    absent from the local catalogue.  The fallback keeps the Bangumi subject
    ID as its canonical identity and never tries to match by title.
    """

    endpoint = 'https://api.bgm.tv/v0/subjects'
    cache_key = 'bangumi:ranking:japanese:v1'
    page_size = 100
    max_pages = 6
    default_limit = 100
    fresh_ttl = 6 * 3600
    retry_ttl = 10 * 60

    def __init__(self, store, http=None, *, fresh_ttl=None, retry_ttl=None, sync_result=None, configured_ttl=None):
        self.store = store
        self.http = http or HTTP(timeout=12)
        self.fresh_ttl = self.fresh_ttl if fresh_ttl is None else int(fresh_ttl)
        self.retry_ttl = self.retry_ttl if retry_ttl is None else int(retry_ttl)
        self._lock = threading.Lock()
        self._fetch_lock = threading.Lock()
        self._snapshot = None
        self._refresh_error = ''
        self.sync_result = sync_result
        self.configured_ttl = configured_ttl

    def _fresh_snapshot(self):
        if self.configured_ttl is None:return self.store.cache_get(self.cache_key)
        value=self.store.cache_get(self.cache_key,stale=True)
        updated=value.get('updated_at') if isinstance(value,dict) else None
        return value if type(updated) in (int,float) and updated+self.configured_ttl()>time.time() else None

    @staticmethod
    def _id(value):
        text = str(value or '').strip()
        return text if text.isdigit() and int(text) > 0 else ''

    @staticmethod
    def _is_japanese(subject):
        return isinstance(subject, dict) and any(
            isinstance(tag, dict) and tag.get('name') == '日本'
            for tag in subject.get('tags') or []
        )

    @classmethod
    def _subject(cls, value, source_position):
        """Project only fields needed by the public browse contract."""
        if not isinstance(value, dict):
            return None
        ident = cls._id(value.get('id'))
        if not ident or not cls._is_japanese(value):
            return None
        rating = value.get('rating') if isinstance(value.get('rating'), dict) else {}
        score = rating.get('score')
        if not isinstance(score, (int, float)) or isinstance(score, bool) or not 0 < score <= 10:
            score = None
        date = value.get('date') if isinstance(value.get('date'), str) else ''
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', date):
            date = ''
        images = value.get('images') if isinstance(value.get('images'), dict) else {}
        poster = next((PublicOverview.poster_url(images.get(key)) for key in ('medium', 'common', 'large', 'small')
                       if PublicOverview.poster_url(images.get(key))), '')
        tags = []
        for tag in value.get('tags') or []:
            name = tag.get('name') if isinstance(tag, dict) else None
            if isinstance(name, str) and name.strip() and name not in tags:
                tags.append(name.strip())
        return {
            'bangumiId': ident,
            'source_position': int(source_position),
            'bangumi_rank': int(rating['rank']) if isinstance(rating.get('rank'), int) and rating['rank'] > 0 else None,
            'title': value.get('name_cn') or value.get('name') or '',
            'title_original': value.get('name') or '',
            'overviewZh': value.get('summary') if isinstance(value.get('summary'), str) else '',
            'poster_url': poster,
            'bangumi_cover': PublicOverview.subject_cover(value),
            'year': int(date[:4]) if date else None,
            'air_date': date,
            'platform': value.get('platform') if isinstance(value.get('platform'), str) else '',
            'genres': tags,
            'ratings': {'bangumi': float(score)} if score is not None else {},
            'provider_ids': {'bangumi': ident},
        }

    def _fetch_page(self, offset):
        query = urllib.parse.urlencode({
            'type': 2, 'sort': 'rank', 'limit': self.page_size, 'offset': int(offset),
        })
        data = self.http.json('GET', self.endpoint + '?' + query)
        if not isinstance(data, dict) or not isinstance(data.get('data'), list):
            raise ProviderError('BANGUMI_SCHEMA_CHANGED', 'Bangumi 榜单格式已变化', uncertain=False)
        return data

    def _fetch_snapshot(self):
        rows = []
        seen = set()
        total = None
        offset = 0
        pages = 0
        while len(rows) < self.default_limit and pages < self.max_pages:
            data = self._fetch_page(offset)
            pages += 1
            if total is None and isinstance(data.get('total'), int):
                total = data['total']
            page = data['data']
            for index, subject in enumerate(page):
                item = self._subject(subject, offset + index + 1)
                if item and item['bangumiId'] not in seen:
                    seen.add(item['bangumiId'])
                    rows.append(item)
                    if len(rows) >= self.default_limit:
                        break
            if len(page) < self.page_size or (total is not None and offset + len(page) >= total):
                break
            offset += len(page)
        if not rows:
            raise ProviderError('BANGUMI_RANKING_EMPTY', 'Bangumi 榜单暂无可用作品', uncertain=False)
        return {
            'version': 1,
            'mode': 'bangumi-japanese',
            'source': 'bangumi',
            'updated_at': time.time(),
            'complete': len(rows) >= self.default_limit,
            'total_source_subjects': total,
            'results': rows[:self.default_limit],
        }

    def snapshot(self, *, force=False, background=None, cold_fallback=None):
        """Return fresh or stale data; keep the previous snapshot on outage."""
        with self._lock:
            memory = self._snapshot
        cached = self._fresh_snapshot() if not force else None
        stale = cached or self.store.cache_get(self.cache_key, stale=True) or memory
        if cached and not force:
            with self._lock:
                self._snapshot = cached
            return cached
        if stale and background and not force:
            if not self.store.cache_get(self.cache_key + ':retry'):
                background(self.cache_key,lambda:self.snapshot(force=True))
            return stale
        if cold_fallback is not None and background and not force:
            queued = not self.store.cache_get(self.cache_key + ':retry') and background(
                self.cache_key, lambda: self.snapshot(force=True))
            return cold_fallback(bool(queued))
        with self._fetch_lock:
            cached=self._fresh_snapshot()
            if cached and not force:return cached
            retry=self.store.cache_get(self.cache_key + ':retry')
            if retry and not force:
                if stale:return stale
                raise ProviderError('BANGUMI_RANKING_UNAVAILABLE','Bangumi 排行暂不可用，请稍后重试')
            try:
                value = self._fetch_snapshot()
                ttl=self.configured_ttl() if self.configured_ttl else self.fresh_ttl
                self.store.cache_set(self.cache_key, value, ttl)
                self.store.cache_set(self.cache_key + ':retry', False, self.retry_ttl)
                if self.sync_result:self.sync_result('bangumi:ranking',{'status':'ready'},ttl)
                with self._lock:
                    self._snapshot = value
                    self._refresh_error = ''
                return value
            except ProviderError as error:
                ttl=self.sync_result('bangumi:ranking',{'status':'retry'},self.retry_ttl,True,backoff=True) if self.sync_result else self.retry_ttl
                self.store.cache_set(self.cache_key + ':retry', True, ttl)
                with self._lock:
                    self._refresh_error = error.code
                if stale:return stale
                raise

    @classmethod
    def _local_bangumi_id(cls, work):
        if not isinstance(work, dict):
            return ''
        provider = work.get('provider_ids') if isinstance(work.get('provider_ids'), dict) else {}
        return cls._id(provider.get('bangumi') or work.get('bangumiId') or work.get('bangumi_id'))

    @classmethod
    def _fallback(cls, subject):
        """Create a canonical public row from the verified ranking payload."""
        return {
            'id': 'public:bangumi:' + subject['bangumiId'],
            'canonical_id': 'public:bangumi:' + subject['bangumiId'],
            **subject,
        }

    def entries(self, local_works=(), *, limit=100, offset=0, snapshot=None):
        """Return exact-ID local rows plus verified public fallbacks."""
        limit = max(1, min(int(limit), self.default_limit))
        offset = max(0, int(offset))
        snapshot = snapshot or self.snapshot()
        by_id = {}
        for work in local_works or ():
            ident = self._local_bangumi_id(work)
            if ident and ident not in by_id:
                by_id[ident] = work
        results = []
        for subject in snapshot.get('results') or []:
            ident = self._id(subject.get('bangumiId'))
            if not ident:
                continue
            result = dict(by_id[ident]) if ident in by_id else self._fallback(subject)
            result.setdefault('provider_ids', {'bangumi': ident})
            if subject.get('bangumi_cover') and not result.get('bangumi_cover'):
                result['bangumi_cover'] = subject['bangumi_cover']
            result['bangumiId'] = ident
            result['source_position'] = subject.get('source_position')
            result['bangumi_rank'] = subject.get('bangumi_rank')
            if ident not in by_id:
                result.update({key: value for key, value in subject.items() if key not in {'provider_ids'}})
            results.append(result)
        return {
            'query': '',
            'mode': 'bangumi-japanese',
            'ranking_scope': 'japan-tag',
            'source': 'bangumi',
            'count': len(results),
            'complete': bool(snapshot.get('complete')),
            'updated_at': snapshot.get('updated_at'),
            'refreshing': False,
            'refresh_error': self._refresh_error or None,
            'results': results[offset:offset + limit],
            'next_offset': offset + limit if offset + limit < len(results) else None,
        }
