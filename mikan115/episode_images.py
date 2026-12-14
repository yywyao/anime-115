"""Exact episode image references from AniZip, with provider identity checks."""
import datetime
import hashlib
import json
import re
import urllib.parse

from .errors import AppError,ProviderError
from .http_client import HTTP
from .metadata import Metadata
from .media_index import MediaIndex


def episode_image_url(value):
    if not isinstance(value, str) or len(value) > 2048:
        return ''
    try:
        tmdb = Metadata.artwork_url(value, 'w780')
        if tmdb:
            return tmdb
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except ValueError:
        return ''
    if (parsed.scheme != 'https' or parsed.hostname != 'artworks.thetvdb.com' or port is not None
            or parsed.username or parsed.password or parsed.query or parsed.fragment):
        return ''
    if not re.fullmatch(r'/banners/(?:v4/episode/\d+/screencap/|episodes/\d+/)[A-Za-z0-9_/-]+\.(?:jpg|jpeg|png|webp)', parsed.path):
        return ''
    return value


class EpisodeImages:
    def __init__(self, store, http=None):
        self.store = store
        self.http = http or HTTP(timeout=8)
        self.media_index = MediaIndex(http)

    @staticmethod
    def identifier(work):
        value = (work.get('provider_ids') or {}).get('anilist')
        return str(value) if str(value or '').isdigit() and int(value) > 0 else ''

    @classmethod
    def cache_key(cls,work):
        ident=cls.identifier(work)
        if not ident:return ''
        ids=work.get('provider_ids') or {}
        mapping=work.get('tmdb_mapping') or {}
        identity=[str(ids.get(key) or '') for key in ('bangumi','mal','tvdb','tmdb')]
        identity.extend(str(mapping.get(key) or '') for key in ('status','type','id','season','episode','episode_start','episode_end'))
        identity.extend(str(work.get(key) or '') for key in ('tmdb_season','id'))
        scope=hashlib.sha256(json.dumps(identity,separators=(',',':')).encode()).hexdigest()[:24]
        return f'anizip:episodes:v2:{ident}:{scope}'

    def cached(self, work):
        ident = self.identifier(work)
        if not ident:
            return {}
        result = self.store.cache_get(self.cache_key(work), stale=True)
        return result if isinstance(result, dict) and result.get('anilist_id') == ident else {}

    def fresh(self, work):
        key = self.cache_key(work)
        return bool(key and (self.store.cache_get(key) is not None or self.store.cache_get(key+':retry') is not None))

    def fetch(self, work):
        try:return self._fetch(work)
        except AppError as error:
            key=self.cache_key(work)
            if key:self.store.cache_set(key+':retry',{'code':error.code},300)
            raise

    def _fetch(self, work):
        ident = self.identifier(work)
        if not ident:
            return {}
        supplemental = []
        try:
            indexed = self.media_index.fetch(work)
        except AppError:
            indexed = {}
        mapping = work.get('tmdb_mapping') or {}
        start = mapping.get('episode_start') or (mapping.get('episode') if mapping.get('status') == 'episode_scope' else None)
        for row in indexed.get('episodes', []):
            number = row.get('number')
            image = episode_image_url((row.get('still') or {}).get('url'))
            if type(number) is int and number > 0 and image:
                numbers = [number + start - 1] if type(start) is int else [number]
                supplemental.append({'numbers': numbers, 'air_date': str(row.get('airDate') or '')[:10], 'image': image,'source':'media-index'})
        try:
            payload = self.http.json('GET', 'https://api.ani.zip/mappings?anilist_id=' + ident)
        except AppError:
            if not supplemental:raise
            payload = {'mappings': {'anilist_id': ident}, 'episodes': {}}
        mapping = payload.get('mappings') or {}
        ids = work.get('provider_ids') or {}
        if (str(mapping.get('anilist_id')) != ident
                or (ids.get('mal') and mapping.get('mal_id') and str(ids['mal']) != str(mapping['mal_id']))
                or (ids.get('tvdb') and mapping.get('thetvdb_id') and str(ids['tvdb']) != str(mapping['thetvdb_id']))):
            raise ProviderError('ANIZIP_ID_MISMATCH', 'AniZip 作品关联不一致')
        rows = payload.get('episodes')
        if not isinstance(rows, dict):
            raise ProviderError('ANIZIP_INVALID', 'AniZip 剧集格式无效')
        episodes = list(supplemental)
        for key, row in rows.items():
            if not str(key).isdigit() or not isinstance(row, dict):
                continue
            image = episode_image_url(row.get('image'))
            try:
                date = datetime.date.fromisoformat(str(row.get('airDate') or row.get('airdate'))[:10]).isoformat()
            except ValueError:
                continue
            numbers = [int(n) for n in (key, row.get('episode'), row.get('absoluteEpisodeNumber'))
                       if str(n or '').isdigit() and int(n) > 0]
            if image and numbers:
                episodes.append({'numbers': sorted(set(numbers)), 'air_date': date, 'image': image,'source':'anizip'})
        result = {'anilist_id': ident, 'sources': sorted({row['source'] for row in episodes}), 'episodes': episodes}
        self.store.cache_set(self.cache_key(work),result,86400 if episodes else 1800)
        return result

    def attach(self, work, episodes):
        """Require both exact subject identity and matching number/date."""
        cached = self.cached(work)
        result = []
        for episode in episodes:
            if episode.get('still_url') or episode.get('still_state') == 'MAPPING_AMBIGUOUS':
                result.append(episode)
                continue
            date = str(episode.get('air_date') or '')[:10]
            numbers={value for value in (episode.get('bangumi_episode_number'),episode.get('episode_number')) if type(value) is int and value>0}
            matches = {row['image'] for row in cached.get('episodes', [])
                       if date and date == row['air_date'] and numbers.intersection(row['numbers'])}
            tmdb = {url for url in matches if Metadata.artwork_url(url)}
            if tmdb:matches=tmdb
            if len(matches) == 1:
                image=matches.pop()
                sources=sorted({row.get('source','anizip') for row in cached.get('episodes',[]) if row['image']==image and date==row['air_date'] and numbers.intersection(row['numbers'])})
                result.append({**episode, 'still_url': image, 'still_source': 'anizip',
                               'still_provider_sources':sources,'still_anilist_id': cached['anilist_id']})
            else:
                result.append(episode)
        return result
