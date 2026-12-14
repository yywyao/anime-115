"""Verify real trial catalog, RSS previews, and artwork without leaking URLs."""
import argparse
import hashlib
import io
import json
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools.verify_managed_trial import (
    TrialClient,
    VerificationError,
    _read_private_state,
    _write_report,
)


SERIES_WORK_ID = 'public:bangumi:513878'
MOVIE_WORK_ID = 'public:bangumi:362551'
SERIES_TITLE = '赛博朋克：边缘行者 2'
MOVIE_TITLE = '魔法使之夜'
MOVIE_CHARACTERS = {'蒼崎青子', '久遠寺有珠', '静希草十郎'}
MOVIE_VOICES = {'戸松遥', '花澤香菜', '小林裕介'}
PROVIDER_KEYS = ('bangumi', 'tmdb', 'tvdb', 'anilist', 'mal')
PREVIEW_SOURCE_KEYS = (
    'preview_outcome',
    'preview_cached',
    'preview_stale',
    'preview_rss',
    'preview_incomplete',
    'preview_complete',
    'preview_pending',
)
SENSITIVE_KEYS = {
    'authorization',
    'cookie',
    'csrf_token',
    'api_key',
    'password',
    'secret',
    'session',
    'setup_token',
    'token',
    'magneturl',
    'torrenturl',
    'downloadurl',
}
MAX_IMAGE_BYTES = 8 * 1024 * 1024


def _require(condition, code, detail):
    if not condition:
        raise VerificationError(detail, code=code)


def _safe_text(value, limit=240):
    text = str(value or '').strip()
    return text[:limit]


def _safe_provider_ids(work):
    source = work.get('provider_ids') or {}
    return {
        key: _safe_text(source.get(key), 32)
        for key in PROVIDER_KEYS
        if source.get(key) not in (None, '')
    }


def _assert_no_sensitive_keys(value):
    if isinstance(value, dict):
        normalized_sensitive = {key.replace('_', '') for key in SENSITIVE_KEYS}
        for key, child in value.items():
            normalized = str(key).replace('_', '').casefold()
            if normalized in normalized_sensitive:
                raise VerificationError(
                    'A resource response exposed a private download field',
                    code='PRIVATE_RESOURCE_FIELD_EXPOSED',
                )
            _assert_no_sensitive_keys(child)
    elif isinstance(value, list):
        for child in value:
            _assert_no_sensitive_keys(child)


def _candidate_kind(value):
    text = str(value or '').strip()
    if not text:
        return 'none'
    parsed = urllib.parse.urlsplit(text)
    if not parsed.scheme and not parsed.netloc and parsed.path.startswith('/api/artwork/'):
        return 'local_app'
    if parsed.scheme == 'https' and parsed.hostname:
        return 'external'
    return 'unsupported'


def _local_artwork_path(values):
    for value in values or []:
        text = str(value or '').strip()
        parsed = urllib.parse.urlsplit(text)
        if (not parsed.scheme and not parsed.netloc and not parsed.query
                and not parsed.fragment and parsed.path.startswith('/api/artwork/')):
            return parsed.path
    return ''


def _candidate_summary(values):
    kinds = [_candidate_kind(value) for value in values or []]
    return {
        'count': len(kinds),
        'local_app': kinds.count('local_app'),
        'external': kinds.count('external'),
        'unsupported': kinds.count('unsupported'),
    }


def _source_counts(items):
    counts = {}
    for item in items or []:
        if not isinstance(item, dict):
            continue
        for source in item.get('sources') or []:
            name = _safe_text(source, 32)
            if name:
                counts[name] = counts.get(name, 0) + 1
    return counts


def _resource_summary(payload):
    _assert_no_sensitive_keys(payload)
    items = payload.get('items')
    if not isinstance(items, list):
        raise VerificationError('Resource preview response is invalid', code='INVALID_RESOURCE_RESPONSE')
    sources = payload.get('preview_sources')
    safe_sources = {}
    if isinstance(sources, dict):
        for provider, values in sources.items():
            if not isinstance(values, dict):
                continue
            safe_sources[_safe_text(provider, 32)] = {
                key: values[key]
                for key in PREVIEW_SOURCE_KEYS
                if key in values and isinstance(values[key], (bool, str, int, float, type(None)))
            }
    timing = payload.get('timing_ms')
    safe_timing = {
        key: round(float(value), 2)
        for key, value in (timing or {}).items()
        if key in {'work', 'resources'} and isinstance(value, (int, float))
    } if isinstance(timing, dict) else {}
    return {
        'source': _safe_text(payload.get('source'), 32),
        'item_count': len(items),
        'page': payload.get('page'),
        'more': payload.get('more') is True,
        'preview_scope': _safe_text(payload.get('preview_scope'), 32) or None,
        'preview_complete': payload.get('preview_complete'),
        'preview_pending': payload.get('preview_pending'),
        'preview_cached': payload.get('preview_cached') is True,
        'preview_outcome': _safe_text(payload.get('preview_outcome'), 32) or None,
        'preview_retry_after': payload.get('preview_retry_after'),
        'preview_sources': safe_sources,
        'status_source_count': len(payload.get('status') or {}) if isinstance(payload.get('status'), dict) else 0,
        'item_sources': _source_counts(items),
        'timing_ms': safe_timing,
    }


def _character_summary(character):
    voices = []
    for voice in character.get('voice_actors') or []:
        if not isinstance(voice, dict):
            continue
        voices.append({
            'name': _safe_text(voice.get('name'), 80),
            'image_candidates': _candidate_summary(voice.get('profile_candidates')),
        })
    return {
        'name': _safe_text(character.get('name'), 80),
        'role': _safe_text(character.get('role'), 32),
        'image_candidates': _candidate_summary(character.get('profile_candidates')),
        'voice_actors': voices,
    }


def _work_summary(work):
    characters = [
        _character_summary(character)
        for character in work.get('characters') or []
        if isinstance(character, dict)
    ]
    return {
        'id': _safe_text(work.get('id'), 80),
        'title': _safe_text(work.get('title'), 160),
        'format': _safe_text(work.get('format'), 32),
        'year': work.get('year'),
        'media_type': _safe_text(work.get('media_type'), 32),
        'mikan_id': _safe_text(work.get('mikan_id'), 32) or None,
        'provider_ids': _safe_provider_ids(work),
        'poster_candidates': _candidate_summary(work.get('poster_candidates')),
        'backdrop_candidates': _candidate_summary(work.get('backdrop_candidates')),
        'character_count': len(characters),
        'characters': characters,
    }


def _decode_image(raw, declared_mime=''):
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError as error:
        raise VerificationError('Pillow is required for image verification', code='PILLOW_MISSING') from error
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
    except (OSError, UnidentifiedImageError, ValueError) as error:
        raise VerificationError('Artwork bytes could not be decoded', code='ARTWORK_DECODE_FAILED') from error
    with image:
        detected_mime = {
            'JPEG': 'image/jpeg',
            'PNG': 'image/png',
            'WEBP': 'image/webp',
        }.get(str(image.format or '').upper())
        _require(detected_mime is not None, 'ARTWORK_FORMAT_UNSUPPORTED', 'Artwork format is unsupported')
        declared = str(declared_mime or '').split(';', 1)[0].strip().casefold()
        _require(
            not declared or declared == detected_mime,
            'ARTWORK_MIME_MISMATCH',
            'Artwork MIME type does not match its bytes',
        )
        _require(image.width > 0 and image.height > 0, 'ARTWORK_DIMENSIONS_INVALID', 'Artwork dimensions are invalid')
        return {
            'format': str(image.format or '').upper(),
            'mime': detected_mime,
            'width': image.width,
            'height': image.height,
        }


def _fetch_local_image(client, path):
    _require(bool(_local_artwork_path([path])), 'ARTWORK_ROUTE_INVALID', 'Artwork route is not local')
    request = urllib.request.Request(
        client.base_url + path,
        headers={'Accept': 'image/webp,image/jpeg,image/png'},
        method='GET',
    )
    try:
        response = client.opener.open(request, timeout=client.timeout)
    except urllib.error.HTTPError as error:
        raise VerificationError(
            'Local artwork request was rejected',
            code='ARTWORK_HTTP_ERROR',
            status=error.status,
        ) from error
    except OSError as error:
        raise VerificationError('Local artwork is unavailable', code='ARTWORK_UNAVAILABLE') from error
    with response:
        raw = response.read(MAX_IMAGE_BYTES + 1)
        _require(len(raw) <= MAX_IMAGE_BYTES, 'ARTWORK_TOO_LARGE', 'Local artwork exceeds the verification limit')
        _require(response.status == 200, 'ARTWORK_HTTP_ERROR', 'Local artwork did not return HTTP 200',)
        decoded = _decode_image(raw, response.headers.get('Content-Type', ''))
        return {
            'route': 'local_app',
            'http_status': response.status,
            'mime': decoded['mime'],
            'format': decoded['format'],
            'width': decoded['width'],
            'height': decoded['height'],
            'bytes': len(raw),
            'sha256': hashlib.sha256(raw).hexdigest(),
        }


def _first_local_image(character):
    path = _local_artwork_path(character.get('profile_candidates'))
    if path:
        return path
    for voice in character.get('voice_actors') or []:
        path = _local_artwork_path(voice.get('profile_candidates'))
        if path:
            return path
    return ''


def _first_character_with_local_image(characters, *, require_voice=False):
    for character in characters:
        if require_voice and not any(
            _local_artwork_path(voice.get('profile_candidates'))
            for voice in character.get('voice_actors') or []
        ):
            continue
        if _local_artwork_path(character.get('profile_candidates')):
            return character
    return None


def _first_voice_with_local_image(character):
    for voice in character.get('voice_actors') or []:
        if _local_artwork_path(voice.get('profile_candidates')):
            return voice
    return None


def _request_work(client, work_id):
    path = '/api/catalog/work/' + urllib.parse.quote(work_id, safe='') + '?episodes=0'
    return client.request('GET', path)


def _request_resource(client, work_id, *, source, episode=None, season=None):
    query = {'work_id': work_id, 'source': source}
    if episode is not None:
        query['episode'] = str(episode)
    if season is not None:
        query['season'] = str(season)
    return client.request('GET', '/api/resource-search?' + urllib.parse.urlencode(query))


def _require_resource(summary, *, source, minimum, outcome='ready', complete=None, pending=None):
    _require(summary['source'] == source, 'RESOURCE_SOURCE_MISMATCH', 'Resource source did not match the request')
    _require(summary['item_count'] >= minimum, 'RESOURCE_ITEMS_MISSING', 'Resource preview returned too few items')
    _require(summary['preview_outcome'] == outcome, 'RESOURCE_OUTCOME_UNEXPECTED', 'Resource preview outcome is unexpected')
    _require(summary['preview_cached'] is True, 'RESOURCE_NOT_CACHED', 'Resource preview did not use the local cache')
    if complete is not None:
        _require(summary['preview_complete'] is complete, 'RESOURCE_COMPLETE_UNEXPECTED',
                 'Resource preview completion state is unexpected')
    if pending is not None:
        _require(summary['preview_pending'] is pending, 'RESOURCE_PENDING_UNEXPECTED',
                 'Resource preview pending state is unexpected')


def _require_combined_sources(summary):
    sources = summary.get('preview_sources') or {}
    for provider in ('mikan', 'garden'):
        _require(
            (sources.get(provider) or {}).get('preview_outcome') == 'ready',
            'RESOURCE_SOURCE_NOT_READY',
            'Combined resource preview has a source that is not ready',
        )


def _assert_report_private_values(report, state, home, client):
    serialized = json.dumps(report, ensure_ascii=False)
    private_values = [
        Path(home).resolve().name,
        str(client.port),
        state.get('setup_token', ''),
        state.get('qa_password', ''),
    ]
    private_values.extend(str(value.get('port', '')) for value in (state.get('managed') or {}).values())
    private_values.extend(
        value.get('credential', '')
        for value in (state.get('managed') or {}).values()
    )
    found = any(value and value in serialized for value in private_values)
    _require(not found, 'PRIVATE_VALUE_IN_REPORT', 'A private trial value appeared in the report')


def verify(home, app_url, *, generated_at=None):
    state = _read_private_state(home)
    client = TrialClient(app_url)
    client.authenticate(state)

    series_work = _request_work(client, SERIES_WORK_ID)
    movie_work = _request_work(client, MOVIE_WORK_ID)
    series = _work_summary(series_work)
    movie = _work_summary(movie_work)

    _require(series['title'] == SERIES_TITLE, 'SERIES_TITLE_MISMATCH', 'Series title is unexpected')
    _require(series['format'] == 'ONA', 'SERIES_FORMAT_MISMATCH', 'Series format is unexpected')
    _require(series['provider_ids'].get('bangumi') == '513878', 'BANGUMI_ID_MISMATCH',
             'Series Bangumi ID is unexpected')
    _require(series['provider_ids'].get('tmdb') == '105248', 'TMDB_ID_MISMATCH',
             'Series TMDB ID is unexpected')
    _require(series['character_count'] >= 24, 'CHARACTERS_MISSING', 'Series characters are incomplete')
    series_character = _first_character_with_local_image(
        series_work.get('characters') or [],
        require_voice=True,
    )
    _require(series_character is not None, 'CHARACTER_ARTWORK_MISSING',
             'Series character or voice artwork is not locally available')
    series_voice = _first_voice_with_local_image(series_character)
    _require(series_voice is not None, 'VOICE_ARTWORK_MISSING', 'Series voice artwork is not locally available')

    _require(movie['title'] == MOVIE_TITLE, 'MOVIE_TITLE_MISMATCH', 'Movie title is unexpected')
    _require(movie['format'] == 'MOVIE', 'MOVIE_FORMAT_MISMATCH', 'Movie format is unexpected')
    _require(movie['provider_ids'].get('bangumi') == '362551', 'BANGUMI_ID_MISMATCH',
             'Movie Bangumi ID is unexpected')
    _require(movie['provider_ids'].get('tmdb') == '920167', 'TMDB_ID_MISMATCH',
             'Movie TMDB ID is unexpected')
    movie_character_names = {item['name'] for item in movie['characters']}
    _require(MOVIE_CHARACTERS <= movie_character_names, 'CHARACTER_NAMES_MISSING',
             'Movie Chinese character names are incomplete')
    movie_voice_names = {
        voice['name']
        for item in movie['characters']
        for voice in item['voice_actors']
    }
    _require(MOVIE_VOICES <= movie_voice_names, 'VOICE_NAMES_MISSING',
             'Movie Chinese voice names are incomplete')
    _require(not any('(voice)' in name.casefold() or '（voice）' in name.casefold()
                     for name in movie_voice_names),
             'VOICE_NAME_DIRTY', 'Voice names contain a display suffix')
    movie_character = _first_character_with_local_image(
        movie_work.get('characters') or [],
        require_voice=True,
    )
    _require(movie_character is not None, 'CHARACTER_ARTWORK_MISSING',
             'Movie character or voice artwork is not locally available')
    movie_voice = _first_voice_with_local_image(movie_character)
    _require(movie_voice is not None, 'VOICE_ARTWORK_MISSING', 'Movie voice artwork is not locally available')

    whole_mikan = _resource_summary(_request_resource(client, SERIES_WORK_ID, source='mikan'))
    whole_garden = _resource_summary(_request_resource(client, SERIES_WORK_ID, source='garden'))
    whole_all = _resource_summary(_request_resource(client, SERIES_WORK_ID, source='all'))
    episode_mikan = _resource_summary(_request_resource(
        client, SERIES_WORK_ID, source='mikan', episode=8, season=2))
    episode_garden = _resource_summary(_request_resource(
        client, SERIES_WORK_ID, source='garden', episode=8, season=2))
    episode_all = _resource_summary(_request_resource(
        client, SERIES_WORK_ID, source='all', episode=8, season=2))

    _require_resource(whole_mikan, source='mikan', minimum=25)
    _require_resource(whole_garden, source='garden', minimum=25)
    _require_resource(whole_all, source='all', minimum=50)
    _require_combined_sources(whole_all)
    _require_resource(episode_mikan, source='mikan', minimum=12, complete=True, pending=False)
    _require_resource(episode_garden, source='garden', minimum=6, pending=False)
    _require_resource(episode_all, source='all', minimum=12, pending=False)
    _require_combined_sources(episode_all)
    _require(
        episode_all['item_count'] >= max(episode_mikan['item_count'], episode_garden['item_count']),
        'EPISODE_AGGREGATION_MISMATCH',
        'Combined episode preview lost source items',
    )

    images = {}
    series_character_path = _local_artwork_path(series_character.get('profile_candidates'))
    series_voice_path = _local_artwork_path(series_voice.get('profile_candidates'))
    movie_character_path = _local_artwork_path(movie_character.get('profile_candidates'))
    movie_voice_path = _local_artwork_path(movie_voice.get('profile_candidates'))
    _require(series_character_path != series_voice_path, 'ARTWORK_ROLE_VOICE_COLLISION',
             'Series character and voice use the same artwork')
    _require(movie_character_path != movie_voice_path, 'ARTWORK_ROLE_VOICE_COLLISION',
             'Movie character and voice use the same artwork')
    for label, subject, path in (
        ('series_character', series_character.get('name'), series_character_path),
        ('series_voice', series_voice.get('name'), series_voice_path),
        ('movie_character', movie_character.get('name'), movie_character_path),
        ('movie_voice', movie_voice.get('name'), movie_voice_path),
    ):
        images[label] = {
            'subject': _safe_text(subject, 80),
            **_fetch_local_image(client, path),
        }

    report = {
        'schema_version': 1,
        'generated_at': generated_at or datetime.now().astimezone().isoformat(timespec='seconds'),
        'status': 'passed',
        'app': {
            'authenticated': True,
            'credentials_reported': False,
        },
        'works': {
            'series': series,
            'movie': movie,
        },
        'resources': {
            'work_id': SERIES_WORK_ID,
            'whole': {
                'mikan': whole_mikan,
                'garden': whole_garden,
                'all': whole_all,
            },
            'season_2_episode_8': {
                'mikan': episode_mikan,
                'garden': episode_garden,
                'all': episode_all,
            },
        },
        'images': images,
        'privacy': {
            'full_artwork_urls_reported': False,
            'resource_download_fields_reported': False,
            'private_trial_values_reported': False,
            'deployment_identity_reported': False,
            'service_ports_reported': False,
            'sensitive_key_scan_passed': True,
        },
        'checks': [
            'authenticated_with_private_trial_state',
            'series_bangumi_identity_and_characters',
            'movie_bangumi_identity_chinese_names_and_voices',
            'whole_work_mikan_garden_and_all_ready',
            'episode_mikan_garden_and_all_ready',
            'episode_all_ready_with_combined_sources',
            'character_and_voice_local_artwork_decoded',
            'no_private_values_in_report',
            'no_private_deployment_values_in_report',
        ],
    }
    _assert_report_private_values(report, state, home, client)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, required=True)
    parser.add_argument('--app-url', required=True)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--timeout', type=float, default=30)
    args = parser.parse_args(argv)
    try:
        report = verify(args.home, args.app_url)
        if args.output:
            _write_report(args.output, report)
    except VerificationError as error:
        failure = {
            'status': 'failed',
            'code': error.code,
            'detail': str(error),
            'http_status': error.status,
        }
        print(json.dumps(failure, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
