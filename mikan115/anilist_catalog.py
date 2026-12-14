"""Bounded, short-lived AniList rankings for public browse surfaces.

AniList responses are fetched only for an explicit browse request and cached for
five minutes. This module never seeds, bulk imports, or persists AniList data as
catalogue records.
"""
import json
import threading
import time
import urllib.parse
from collections import OrderedDict

from .errors import ProviderError
from .http_client import HTTP


class AniListCatalog:
    endpoint = 'https://graphql.anilist.co'
    ttl = 300
    per_page = 24
    max_page = 5
    max_cache_entries = 48
    categories = {'now', 'current', 'upcoming', 'all-time'}
    formats = {'TV', 'TV_SHORT', 'MOVIE', 'SPECIAL', 'OVA', 'ONA', 'MUSIC'}
    genres = {
        'Action', 'Adventure', 'Comedy', 'Drama', 'Ecchi', 'Fantasy', 'Horror',
        'Mahou Shoujo', 'Mecha', 'Music', 'Mystery', 'Psychological', 'Romance',
        'Sci-Fi', 'Slice of Life', 'Sports', 'Supernatural', 'Thriller',
    }

    query = '''query Anime115Ranking(__DECLARATIONS__) {
      Page(page: $page, perPage: $perPage) {
        pageInfo { currentPage hasNextPage total }
        media(type: ANIME, countryOfOrigin: "JP", sort: $sort, isAdult: false__FILTERS__) {
          id idMal title { romaji english native } format status seasonYear
          episodes averageScore popularity trending
          genres coverImage { extraLarge large } bannerImage nextAiringEpisode { episode airingAt }
        }
      }
    }'''

    @classmethod
    def request_body(cls, variables):
        declarations = ['$page: Int!', '$perPage: Int!', '$sort: [MediaSort!]']
        filters = []
        bound = {name: variables[name] for name in ('page', 'perPage', 'sort')}
        for name, schema, arg in (('season', 'MediaSeason', 'season'), ('seasonYear', 'Int', 'seasonYear'),
                                  ('formats', '[MediaFormat]', 'format_in'), ('genres', '[String]', 'genre_in')):
            if variables.get(name) is not None:
                declarations.append(f'${name}: {schema}')
                filters.append(f', {arg}: ${name}')
                bound[name] = variables[name]
        query = cls.query.replace('__DECLARATIONS__', ', '.join(declarations)).replace('__FILTERS__', ''.join(filters))
        return {'query': query, 'variables': bound}

    def __init__(self, store, http=None):
        self.http = http or HTTP(timeout=8)
        self._lock = threading.RLock()
        self._cache_entries = OrderedDict()
        self._inflight = {}
        self._retry_after = 0

    def _request(self, read, **params):
        with self._lock:
            if self._retry_after > time.monotonic():
                raise ProviderError('ANILIST_RATE_LIMIT', 'AniList 请求暂受限制，请稍后重试')
        try:
            return read('POST',self.endpoint,**params)
        except ProviderError as error:
            if getattr(error,'provider_status',None)==429:
                with self._lock:self._retry_after=time.monotonic()+60
                raise ProviderError('ANILIST_RATE_LIMIT','AniList 请求暂受限制，请稍后重试') from None
            raise

    def _cached(self, key):
        with self._lock:
            entry = self._cache_entries.get(key)
            if not entry:
                return None
            expires, value = entry
            if expires <= time.monotonic():
                self._cache_entries.pop(key, None)
                return None
            self._cache_entries.move_to_end(key)
            return value

    def _store_cache(self, key, value):
        with self._lock:
            self._cache_entries[key] = (time.monotonic() + self.ttl, value)
            self._cache_entries.move_to_end(key)
            while len(self._cache_entries) > self.max_cache_entries:
                self._cache_entries.popitem(last=False)

    @staticmethod
    def _season(year, quarter):
        return {'winter': (year, 'WINTER'), 'spring': (year, 'SPRING'),
                'summer': (year, 'SUMMER'), 'fall': (year, 'FALL')}[quarter]

    @classmethod
    def current_season(cls, date=None):
        import datetime
        # Japan does not observe daylight saving; a fixed UTC+09 clock avoids
        # requiring a system timezone database in minimal/Windows installs.
        date = date or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
        quarter = ('winter', 'spring', 'summer', 'fall')[(date.month - 1) // 3]
        return cls._season(date.year, quarter)

    @classmethod
    def variables(cls, category, page, media_format=None, genre=None, *, date=None):
        category = str(category or 'now').lower()
        if category not in cls.categories:
            raise ProviderError('INVALID_ANILIST_CATEGORY', 'AniList 分类无效')
        try:
            page = max(1, min(cls.max_page, int(page or 1)))
        except (TypeError, ValueError):
            page = 1
        media_format = str(media_format or '').upper()
        if media_format and media_format not in cls.formats:
            raise ProviderError('INVALID_ANILIST_FORMAT', 'AniList 类型无效')
        genre = str(genre or '').strip()
        if genre and genre not in cls.genres:
            raise ProviderError('INVALID_ANILIST_GENRE', 'AniList 分类无效')
        year, season = cls.current_season(date)
        variables = {'page': page, 'perPage': cls.per_page,
                     'sort': ['TRENDING_DESC'], 'season': None,
                     'seasonYear': None, 'format': media_format or None,
                     'genre': genre or None, 'formats': [media_format] if media_format else None,
                     'genres': [genre] if genre else None}
        if category == 'now':
            variables['sort'] = ['TRENDING_DESC']
        elif category == 'current':
            variables.update(season=season, seasonYear=year)
            variables['sort'] = ['TRENDING_DESC']
        elif category == 'upcoming':
            # AniList's seasonal catalogue includes future entries; use the
            # following anime season and its popularity order.
            import datetime
            quarters = ('winter', 'spring', 'summer', 'fall')
            current_date = date or datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=9)))
            current = quarters[(current_date.month - 1) // 3]
            index = quarters.index(current) + 1
            next_year = year + int(index == 4)
            next_name = quarters[index % 4]
            _, next_season = cls._season(next_year, next_name)
            variables.update(season=next_season, seasonYear=next_year)
            variables['sort'] = ['POPULARITY_DESC']
        else:
            variables['sort'] = ['POPULARITY_DESC']
        return variables

    @staticmethod
    def image_url(value, kind):
        if not isinstance(value, str) or len(value)>2048:
            return ''
        try:
            parsed = urllib.parse.urlsplit(value)
            path, port = parsed.path, parsed.port
        except ValueError:
            return ''
        if (parsed.scheme != 'https' or parsed.hostname != 's4.anilist.co' or
                parsed.username or parsed.password or parsed.query or parsed.fragment or
                port is not None or not path.startswith('/file/anilistcdn/media/anime/')):
            return ''
        required = '/cover/' if kind == 'poster' else '/banner/'
        return value if required in path else ''

    def ranking(self, category='now', page=1, media_format=None, genre=None):
        variables = self.variables(category, page, media_format, genre)
        normalized_category = str(category or 'now').lower()
        key = 'anilist:ranking:v1:' + urllib.parse.urlencode({
            'category': normalized_category, 'page': variables['page'],
            'format': variables['format'] or '', 'genre': variables['genre'] or '',
            'season': variables['season'] or '', 'year': variables['seasonYear'] or '',
        })
        cached = self._cached(key)
        if isinstance(cached, dict):
            return cached
        with self._lock:
            cached = self._cache_entries.get(key)
            if cached and cached[0] > time.monotonic():
                self._cache_entries.move_to_end(key)
                return cached[1]
            event = self._inflight.get(key)
            if event is None:
                event = threading.Event()
                self._inflight[key] = event
                leader = True
            else:
                leader = False
        if not leader:
            event.wait(timeout=max(1, getattr(self.http, 'timeout', 8) + 1))
            cached = self._cached(key)
            if cached is not None:
                return cached
            raise ProviderError('ANILIST_QUERY_FAILED', 'AniList 暂时无法提供排行')
        try:
            return self._fetch_and_cache(key, normalized_category, variables)
        finally:
            with self._lock:
                self._inflight.pop(key, None)
                event.set()

    def artwork(self, ident):
        """Read one explicitly identified work, retaining a short process cache."""
        if not str(ident).isdigit() or not 0 < int(ident) < 100000000:
            return {}
        key = 'anilist:artwork:' + str(ident)
        cached = self._cached(key)
        if cached is not None:
            return cached
        query = '''query Anime115Artwork($id: Int!) {
          Media(id: $id, type: ANIME) { id coverImage { extraLarge large } bannerImage }
        }'''
        payload = self._request(self.http.json,body={'query': query, 'variables': {'id': int(ident)}})
        row = (payload.get('data') or {}).get('Media') or {}
        if payload.get('errors') or row.get('id') != int(ident):
            raise ProviderError('ANILIST_ID_MISMATCH', 'AniList 作品资料不一致')
        cover = row.get('coverImage') or {}
        result = {'anilist_id': str(ident),
                  'poster': self.image_url(cover.get('extraLarge') or cover.get('large'), 'poster'),
                  'backdrop': self.image_url(row.get('bannerImage'), 'backdrop')}
        self._store_cache(key, result)
        return result

    def cached_artwork(self, ident):
        return self._cached('anilist:artwork:' + str(ident))

    def _fetch_and_cache(self, key, normalized_category, variables):
        body = self._request(self.http.bytes,
            body=self.request_body(variables), limit=1024 * 1024,
            headers={'Accept': 'application/json', 'User-Agent': 'Anime115/1.0 (public catalogue)'})
        try:
            payload = json.loads(body)
        except (ValueError, UnicodeError):
            raise ProviderError('ANILIST_INVALID_RESPONSE', 'AniList 返回资料格式异常') from None
        if not isinstance(payload, dict) or payload.get('errors'):
            raise ProviderError('ANILIST_QUERY_FAILED', 'AniList 暂时无法提供排行')
        page_data = (payload.get('data') or {}).get('Page')
        if not isinstance(page_data, dict) or not isinstance(page_data.get('media'), list):
            raise ProviderError('ANILIST_INVALID_RESPONSE', 'AniList 返回资料格式异常')
        items = []
        seen = set()
        for media in page_data['media'][:self.per_page]:
            if not isinstance(media, dict) or type(media.get('id')) is not int or media['id'] <= 0:
                continue
            ident = str(media['id'])
            if ident in seen:
                continue
            seen.add(ident)
            title = media.get('title') if isinstance(media.get('title'), dict) else {}
            cover = media.get('coverImage') if isinstance(media.get('coverImage'), dict) else {}
            poster=self.image_url(cover.get('extraLarge') or cover.get('large'),'poster')
            backdrop=self.image_url(media.get('bannerImage'),'banner')
            if poster or backdrop:
                self._store_cache('anilist:artwork:'+ident,{'anilist_id':ident,'poster':poster,'backdrop':backdrop})
            next_airing = media.get('nextAiringEpisode') if isinstance(media.get('nextAiringEpisode'), dict) else {}
            average = media.get('averageScore')
            items.append({
                'id': f'anilist:{ident}', 'canonical_id': f'anilist:{ident}',
                'title': title.get('english') or title.get('romaji') or title.get('native') or f'AniList {ident}',
                'title_original': title.get('native') or title.get('romaji') or '',
                'provider_ids': {'anilist': ident}, 'external_url': f'https://anilist.co/anime/{ident}/',
                'format': media.get('format'), 'status': media.get('status'),
                'year': media.get('seasonYear'), 'genres': [g for g in media.get('genres', []) if isinstance(g, str)][:20],
                'total_episodes': media.get('episodes') if type(media.get('episodes')) is int else None,
                'ratings': {'anilist': average / 10} if type(average) is int and 0 < average <= 100 else {},
                'popularity': {'anilist': media.get('popularity')} if type(media.get('popularity')) is int and media['popularity'] > 0 else {},
                'trending': media.get('trending') if type(media.get('trending')) is int and media['trending'] > 0 else None,
                'poster_url': poster, 'backdrop_url': backdrop,
                'next_airing_episode': next_airing.get('episode'),
            })
        info = page_data.get('pageInfo') if isinstance(page_data.get('pageInfo'), dict) else {}
        result = {'category': normalized_category, 'page': variables['page'],
                  'per_page': self.per_page, 'has_more': bool(info.get('hasNextPage')) and variables['page'] < self.max_page,
                  'total': info.get('total') if type(info.get('total')) is int else None,
                  'items': items, 'source': 'anilist'}
        self._store_cache(key, result)
        return result
