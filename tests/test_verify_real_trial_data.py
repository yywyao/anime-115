import hashlib
import hmac
import http.server
import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.parse

from PIL import Image

from mikan115.store import Store
from tools.verify_managed_trial import (
    QA_PASSWORD_CONTEXT,
    QA_USERNAME,
    VerificationError,
)
from tools.verify_real_trial_data import (
    MOVIE_CHARACTERS,
    MOVIE_TITLE,
    SERIES_TITLE,
    _decode_image,
    _resource_summary,
    verify,
)


def _png(width=4, height=6, color=(24, 80, 140)):
    output = io.BytesIO()
    Image.new('RGB', (width, height), color).save(output, format='PNG')
    return output.getvalue()


class FakeDataState:
    def __init__(self):
        self.setup_required = True
        self.setup_token = 'private-setup-token-for-real-data-test'
        self.password = ''
        self.csrf = 'private-csrf-for-real-data-test'
        self.session = 'private-session-for-real-data-test'
        self.managed = {
            'alist': {'port': 41001, 'credential': 'private-alist-credential-for-real-data-test'},
            'openlist': {'port': 41002, 'credential': 'private-openlist-credential-for-real-data-test'},
            'sonarr': {'port': 41003, 'credential': 'private-sonarr-credential-for-real-data-test'},
        }
        self.requests = []


def _resource_item(source, index):
    return {
        'resourceHash': f'{index:040x}',
        'infohash': f'{index:040x}',
        'title': f'public release {source} {index}',
        'sources': [source],
        'release': {
            'episodes': [8],
            'season': 2,
            'group': 'public group',
            'resolution': '1080p',
        },
    }


def _resource_payload(source, count, *, episode=False, complete=False, both=False):
    items = [_resource_item(source if not both else ('mikan' if index % 2 == 0 else 'garden'), index)
             for index in range(count)]
    payload = {
        'items': items,
        'page': 1,
        'more': False,
        'status': {},
        'source': 'all' if both else source,
        'preview_cached': True,
        'preview_outcome': 'ready',
    }
    if episode:
        payload.update({
            'preview_scope': 'episode',
            'preview_complete': complete,
            'preview_pending': False,
            'preview_retry_after': 2,
        })
    if both:
        payload['preview_sources'] = {
            'mikan': {'preview_outcome': 'ready', 'preview_cached': True},
            'garden': {'preview_outcome': 'ready', 'preview_cached': True},
        }
    return payload


def _character(name, role, prefix, *, voice=None):
    return {
        'id': name,
        'name': name,
        'role': role,
        'profile_candidates': [
            f'/api/artwork/{prefix}-character',
            'https://lain.bgm.tv/pic/person/l/example.jpg',
        ],
        'voice_actors': ([{
            'id': voice,
            'name': voice,
            'profile_candidates': [
                f'/api/artwork/{prefix}-voice',
                'https://lain.bgm.tv/pic/person/l/example-voice.jpg',
            ],
        }] if voice else []),
    }


def _series_work():
    characters = [
        _character('Weak Kingsley', '主角', 'series-a', voice='测试声优'),
        _character('D', '主角', 'series-b', voice='第二个声优'),
    ]
    characters.extend(_character(f'character-{index}', '配角', f'series-{index}') for index in range(22))
    return {
        'id': 'public:bangumi:513878',
        'title': SERIES_TITLE,
        'format': 'ONA',
        'year': 2026,
        'media_type': 'series',
        'mikan_id': '4120',
        'provider_ids': {
            'bangumi': '513878',
            'tmdb': '105248',
            'tvdb': '384541',
            'anilist': '195539',
            'mal': '61990',
        },
        'poster_candidates': ['https://image.tmdb.org/t/p/w500/series.jpg'],
        'backdrop_candidates': [],
        'characters': characters,
    }


def _movie_work():
    names = ['蒼崎青子', '久遠寺有珠', '静希草十郎', '久万梨金鹿', '槻司鸢丸', '木乃美芳助']
    voices = ['戸松遥', '花澤香菜', '小林裕介', '安済知佳', '深町寿成', '梶川翔平']
    characters = [
        _character(name, '主角' if index < 3 else '配角', f'movie-{index}', voice=voices[index])
        for index, name in enumerate(names)
    ]
    return {
        'id': 'public:bangumi:362551',
        'title': MOVIE_TITLE,
        'format': 'MOVIE',
        'year': 2026,
        'media_type': 'movie',
        'provider_ids': {
            'bangumi': '362551',
            'tmdb': '920167',
            'anilist': '143103',
            'mal': '50668',
        },
        'poster_candidates': ['https://image.tmdb.org/t/p/w500/movie.jpg'],
        'backdrop_candidates': [],
        'characters': characters,
    }


class FakeDataHandler(http.server.BaseHTTPRequestHandler):
    state = None

    def log_message(self, *_):
        pass

    def _send_json(self, status, payload, *, cookie=False):
        raw = json.dumps(payload, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        if cookie:
            self.send_header('Set-Cookie', f'mikan115_session={self.state.session}; Path=/; HttpOnly')
        self.end_headers()
        self.wfile.write(raw)

    def _authenticated(self):
        return self.state.session in self.headers.get('Cookie', '')

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        self.state.requests.append(('GET', path))
        if path == '/api/health':
            return self._send_json(200, {'ok': True, 'service': 'mikan115'})
        if path == '/api/auth/config':
            return self._send_json(200, {'setup_required': self.state.setup_required})
        if path == '/api/auth/me':
            if not self._authenticated():
                return self._send_json(200, {'authenticated': False})
            return self._send_json(200, {
                'authenticated': True,
                'user': {'username': QA_USERNAME, 'is_admin': True},
                'csrf_token': self.state.csrf,
            })
        if not self._authenticated():
            return self._send_json(401, {'code': 'LOGIN_REQUIRED'})
        if path.startswith('/api/catalog/work/'):
            ident = urllib.parse.unquote(path[len('/api/catalog/work/'):])
            return self._send_json(200, _series_work() if ident == 'public:bangumi:513878' else _movie_work())
        if path == '/api/resource-search':
            query = urllib.parse.parse_qs(parsed.query)
            source = query.get('source', ['all'])[0]
            episode = 'episode' in query
            if not episode and source == 'mikan':
                return self._send_json(200, _resource_payload('mikan', 25))
            if not episode and source == 'garden':
                return self._send_json(200, _resource_payload('garden', 25))
            if not episode and source == 'all':
                return self._send_json(200, _resource_payload('all', 50, both=True))
            if episode and source == 'mikan':
                return self._send_json(200, _resource_payload('mikan', 12, episode=True, complete=True))
            if episode and source == 'garden':
                return self._send_json(200, _resource_payload('garden', 6, episode=True, complete=False))
            return self._send_json(200, _resource_payload('all', 12, episode=True, complete=False, both=True))
        if path.startswith('/api/artwork/'):
            raw = _png(color=(len(path), 40, 80))
            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        return self._send_json(404, {'code': 'NOT_FOUND'})

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        length = int(self.headers.get('Content-Length', '0'))
        body = json.loads(self.rfile.read(length)) if length else {}
        if path == '/api/auth/setup':
            if body.get('setup_token') != self.state.setup_token:
                return self._send_json(403, {'code': 'SETUP_TOKEN_REQUIRED'})
            self.state.setup_required = False
            self.state.password = body.get('password', '')
            return self._send_json(201, {'success': True})
        if path == '/api/auth/login':
            if body.get('username') != QA_USERNAME or body.get('password') != self.state.password:
                return self._send_json(401, {'code': 'INVALID_CREDENTIALS'})
            return self._send_json(200, {'authenticated': True, 'csrf_token': self.state.csrf}, cookie=True)
        return self._send_json(404, {'code': 'NOT_FOUND'})


class VerifyRealTrialData(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.home = self.root / 'trial-home'
        self.app = self.home / 'app'
        self.store = Store(self.app)
        self.state = FakeDataState()
        key_material = (self.app / 'secret.key').read_bytes().strip()
        self.state.password = 'trial-' + hmac.new(
            key_material,
            QA_PASSWORD_CONTEXT,
            hashlib.sha256,
        ).hexdigest()
        self.store.set_setting('setup_token', self.state.setup_token)
        for service, values in self.state.managed.items():
            self.store.set_setting(
                'managed_windows_' + service,
                self.store.encrypt(json.dumps([values['port'], values['credential']])),
            )
        handler = type('BoundFakeDataHandler', (FakeDataHandler,), {'state': self.state})
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.temp.cleanup()

    def test_verifies_real_data_shape_images_and_redacts_private_values(self):
        report = verify(self.home, self.url)
        self.assertEqual(report['status'], 'passed')
        self.assertEqual(report['works']['series']['title'], SERIES_TITLE)
        self.assertEqual(report['works']['movie']['title'], MOVIE_TITLE)
        self.assertTrue(MOVIE_CHARACTERS <= {
            item['name'] for item in report['works']['movie']['characters']
        })
        self.assertTrue(all(
            image['route'] == 'local_app'
            and image['mime'] == 'image/png'
            and image['width'] == 4
            and image['height'] == 6
            for image in report['images'].values()
        ))
        self.assertEqual(report['resources']['whole']['all']['item_count'], 50)
        self.assertEqual(report['resources']['season_2_episode_8']['all']['item_count'], 12)
        self.assertFalse(report['resources']['season_2_episode_8']['all']['preview_complete'])
        serialized = json.dumps(report, ensure_ascii=False)
        for value in self.state.managed.values():
            self.assertNotIn(value['credential'], serialized)
        self.assertNotIn(self.state.setup_token, serialized)
        self.assertNotIn(self.state.password, serialized)
        self.assertNotIn(self.state.session, serialized)
        self.assertNotIn(self.state.csrf, serialized)
        self.assertNotIn(self.home.name, serialized)
        self.assertNotIn('trial-qa-admin', serialized)
        self.assertNotIn('"port"', serialized)
        for value in self.state.managed.values():
            self.assertNotIn(str(value['port']), serialized)
        self.assertNotIn('https://lain.bgm.tv', serialized)
        self.assertNotIn('/api/artwork/', serialized)

    def test_resource_summary_rejects_private_download_fields(self):
        with self.assertRaises(VerificationError) as error:
            _resource_summary({'items': [], 'torrentUrl': 'private-value'})
        self.assertEqual(error.exception.code, 'PRIVATE_RESOURCE_FIELD_EXPOSED')

    def test_image_decoder_accepts_png_and_rejects_non_image_bytes(self):
        result = _decode_image(_png(), 'image/png')
        self.assertEqual((result['format'], result['mime'], result['width'], result['height']),
                         ('PNG', 'image/png', 4, 6))
        with self.assertRaises(VerificationError) as error:
            _decode_image(b'not an image', 'image/png')
        self.assertEqual(error.exception.code, 'ARTWORK_DECODE_FAILED')


if __name__ == '__main__':
    unittest.main()
