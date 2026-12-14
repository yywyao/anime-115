"""On-demand Bangumi title search for a cold catalogue."""

from datetime import date
import threading
import time

from .errors import ProviderError
from .planning_cache import PlanningCache
from .presentation import chinese
from .public_presentation import PublicOverview


class PublicSearch:
    endpoint = 'https://api.bgm.tv/v0/search/subjects?limit=25'

    def __init__(self, http):
        self.http = http
        self.cache = PlanningCache(limit=48)
        self.lock = threading.Lock()
        self.retry_at = 0

    def find(self, term):
        return self.cache.get(term, lambda: self.fetch(term), ttl=180, stale=900)[0]

    def fetch(self, term):
        with self.lock:
            if time.monotonic() < self.retry_at:
                raise ProviderError('BANGUMI_SEARCH_RETRY', 'Bangumi 搜索暂不可用，请稍后重试')
            self.retry_at = float('inf')
        retry_delay = 1
        try:
            payload = self.http.json('POST', self.endpoint, body={'keyword': term, 'filter': {'type': [2]}},
                                     headers={'User-Agent': 'Anime115/1.0 (public search)'})
            if not isinstance(payload.get('data'), list) or len(payload['data']) > 25:
                raise ProviderError('BANGUMI_SEARCH_INVALID', 'Bangumi 搜索资料格式不正确')
            rows = [item for value in payload['data'] if (item := self.work(value))]
            return list({item['id']: item for item in rows}.values())
        except ProviderError:
            retry_delay = 30
            raise
        finally:
            with self.lock:
                self.retry_at = time.monotonic() + retry_delay

    @staticmethod
    def work(row):
        if not isinstance(row, dict) or row.get('type') != 2 or row.get('nsfw') is True:
            return None
        ident = PublicOverview.valid_id(row.get('id'))
        original = row.get('name') if isinstance(row.get('name'), str) else ''
        title_zh = chinese(row.get('name_cn'))
        if not ident or not (original or title_zh):
            return None
        work = {'id': 'public:bangumi:' + ident, 'provider_ids': {'bangumi': ident},
                'title': title_zh or original, 'title_zh_cn': title_zh, 'title_original': original}
        if cover := PublicOverview.subject_cover(row):
            work['bangumi_cover'] = cover
        try:
            release = date.fromisoformat(row.get('date') or '')
        except (TypeError, ValueError):
            pass
        else:
            work.update(year=release.year, release_season=('冬', '春', '夏', '秋')[(release.month-1)//3],
                        air_date=release.isoformat(), bangumi_air_date=release.isoformat())
        if row.get('platform') == '剧场版':
            work['media_type'] = 'movie'
        if isinstance(row.get('rating'), dict):
            score = row['rating'].get('score')
            if type(score) in (int, float) and 0 < score <= 10:
                work.update(ratings={'bangumi': score}, rating_details={'bangumi': {'provider_id': ident}})
        return work
