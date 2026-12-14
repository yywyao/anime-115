"""Read exact artwork references saved in a private Anime115 data directory."""
import re
import time

from .episode_mapping import verified_date
from .errors import ProviderError
from .metadata import Metadata


PREFIX = 'tmdb:private-paths:v1:'
MAX_AGE = 30 * 86400
SIZES = {'poster': 'w500', 'backdrop': 'w1280', 'still': 'w780'}
SOURCES = {'TMDB official API', 'TMDB verified local v3'}
PATH = re.compile(r'/[A-Za-z0-9_-]+\.(?:jpe?g|png|webp)', re.I)


def cache_key(scope):
    return PREFIX + ':'.join(str(part) for part in scope if part is not None)


def load(store, scope, cached=None):
    key = cache_key(scope)
    value = store.cache_get(key) if cached is None else cached.get(key)
    return value if isinstance(value, dict) and value.get('scope') == list(scope) else {}


def asset_url(asset, kind, now):
    if not isinstance(asset, dict) or asset.get('type') != kind:
        return ''
    source, path, timestamp = (asset.get(field) for field in ('source', 'file_path', 'refreshed_at'))
    if (not isinstance(source, str) or source not in SOURCES or not isinstance(path, str) or not PATH.fullmatch(path)
            or type(timestamp) not in (int, float) or not now - MAX_AGE < timestamp <= now + 60):
        return ''
    return Metadata.image(path, SIZES[kind])


def gallery(record, kind, *, neutral_only=False):
    rows = record.get(kind + 's')
    if not isinstance(rows, list):
        return []
    now = time.time()
    portraits = record.get('posters') if kind == 'backdrop' else None
    portrait_paths = {row['file_path'] for row in portraits[:8] if asset_url(row, 'poster', now)} if isinstance(portraits, list) else set()
    candidates = [(row.get('textless_candidate') is not True, url) for row in rows[:8]
                  if (url := asset_url(row, kind, now)) and row['file_path'] not in portrait_paths
                  and (not neutral_only or row.get('textless_candidate') is True)]
    return list(dict.fromkeys(url for _, url in sorted(candidates, key=lambda candidate: candidate[0])))


def episodes(record, scope):
    rows = record.get('episodes')
    if not isinstance(rows, list):
        return {}
    _, series, season, episode = scope
    now = time.time()
    timestamp = record.get('refreshed_at')
    fresh = type(timestamp) in (int, float) and now - MAX_AGE < timestamp <= now + 60
    paths, duplicates = {}, set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        number, ident = row.get('episode_number'), row.get('id')
        if (type(number) is not int or number < 1 or type(ident) is not int or ident < 1
                or type(row.get('season_number')) is not int or row['season_number'] != season
                or str(row.get('tmdb_id')) != series or (episode is not None and number != episode)):
            continue
        url = asset_url(row.get('still'), 'still', now)
        day = verified_date(row.get('air_date'))
        if not url and not (fresh and day):
            continue
        if number in paths:
            duplicates.add(number)
        paths[number] = (ident, url, day)
    return {number: value for number, value in paths.items() if number not in duplicates}


def _asset(path, kind, observed, language=None, *, neutral=False):
    if not isinstance(path, str) or not PATH.fullmatch(path):
        return None
    return {'file_path': path, 'type': kind, 'source': 'TMDB official API',
            'language': language, 'textless_candidate': neutral, 'refreshed_at': observed}


def _gallery(data, kind, observed, *, typed_path=False):
    images = data.get('images') or {}
    if not isinstance(images, dict) or images.get('id') not in (None, data['id']):
        raise ProviderError('TMDB_ID_MISMATCH', 'TMDB 图片身份不一致')
    rows = images.get(kind + 's', [])
    if not isinstance(rows, list):
        raise ProviderError('TMDB_ARTWORK_INVALID', 'TMDB 图片数据不完整')
    candidates = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        width, height = row.get('width'), row.get('height')
        if type(width) is not int or type(height) is not int or min(width, height) < 1:
            continue
        if not (width < height if kind == 'poster' else width / height >= 1.4):
            continue
        language = row.get('iso_639_1')
        if kind == 'poster' and ('iso_639_1' not in row or language is not None):
            continue
        if (item := _asset(row.get('file_path'), kind, observed, language,
                           neutral='iso_639_1' in row and language is None)):
            candidates.append(item)
    candidates.sort(key=lambda row: (not row['textless_candidate'], row['language'] != 'ja'))
    if kind != 'poster' and typed_path and (item := _asset(data.get(kind + '_path'), kind, observed)):
        candidates.append(item)
    unique = {}
    for row in candidates:
        unique.setdefault(row['file_path'], row)
    return list(unique.values())[:8]


def refresh_exact(api, scope, old, *, gallery_allowed, window, cancelled):
    """Fetch one official exact scope and fill only missing, verified artwork."""
    media, identity, season, _ = scope
    path = f'/{media}/{identity}'
    data = api.call(path if season is None else f'{path}/season/{season}', {'append_to_response': 'images'})
    entity = data.get('id')
    if (type(entity) is not int or entity < 1 or (season is None and str(entity) != identity)
            or (season is not None and (type(data.get('season_number')) is not int or data['season_number'] != season
                                        or old.get('tmdb_season_id') not in (None, entity)))):
        raise ProviderError('TMDB_ID_MISMATCH', 'TMDB 图片身份不一致')
    observed = time.time()
    result = {**old, 'scope': list(scope), 'refreshed_at': observed, 'tmdb_season_id': entity if season is not None else None}
    for kind in ('poster', 'backdrop'):
        field = kind + 's'
        current = [item for item in old.get(field, []) if asset_url(item, kind, observed)]
        result[field] = current or (_gallery(data, kind, observed, typed_path=kind == 'poster' or season is None)
                                    if gallery_allowed else [])
    if gallery_allowed and not result['backdrops'] and season == 1 and not cancelled.wait(1):
        series = api.call(path, {'append_to_response': 'images'})
        if str(series.get('id')) != identity:
            raise ProviderError('TMDB_ID_MISMATCH', 'TMDB 图片身份不一致')
        regular = [(row['season_number'], row.get('id')) for row in series.get('seasons') or [] if isinstance(row, dict)
                   and type(row.get('season_number')) is int and row['season_number'] > 0]
        if regular == [(1, entity)]:
            result['backdrops'] = _gallery(series, 'backdrop', observed, typed_path=True)
    previous = {row['episode_number']: row for row in old.get('episodes', []) if isinstance(row, dict)
                and type(row.get('episode_number')) is int and row.get('season_number') == season
                and str(row.get('tmdb_id')) == identity}
    found, duplicate, ids = {}, set(), set()
    rows = (data.get('episodes') or []) if window else []
    for row in rows:
        if not isinstance(row, dict):
            continue
        number, ident = row.get('episode_number'), row.get('id')
        if (type(row.get('season_number')) is not int or row['season_number'] != season
                or type(number) is not int or not window[0] <= number <= window[1]
                or type(ident) is not int or ident < 1 or str(row.get('tmdb_id', identity)) != identity):
            continue
        if number in found or ident in ids:
            duplicate.add(number)
            duplicate.update(n for n, item in found.items() if item['id'] == ident)
            continue
        ids.add(ident)
        prior = previous.get(number, {})
        if prior and prior.get('id') != ident:
            continue
        still = prior.get('still')
        if not asset_url(still, 'still', observed):
            still = _asset(row.get('still_path'), 'still', observed)
        if still:
            found[number] = {'id': ident, 'episode_number': number, 'season_number': season, 'tmdb_id': int(identity),
                             'still': still, 'air_date': verified_date(row.get('air_date')) or prior.get('air_date')}
    previous.update({n: item for n, item in found.items() if n not in duplicate})
    result['episodes'] = list(previous.values())
    return result
