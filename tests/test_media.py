import io
import json
import tempfile
import unittest
from pathlib import Path

from mikan115.errors import AppError
from mikan115.media import MediaServerManager, NfoWriter, StrmManager
from mikan115.store import Store


class _Response:
    def close(self):
        return None


class _HTTP:
    def __init__(self):
        self.calls = []

    def json(self, method, url, body=None, headers=None, **kwargs):
        self.calls.append((method, url, body, headers))
        if url.endswith('/System/Info'):
            return {'Id': 'test', 'ServerName': 'Emby'}
        if url.endswith('/Library/VirtualFolders'):
            return [{'Id': '1', 'Name': 'Anime'}]
        if url.endswith('/Library/Media/Updated'):
            return {}
        return {}

    def open(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs.get('body'), kwargs.get('headers')))
        return _Response()


class MediaFeatures(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(self.root / 'data')
        self.library = self.root / 'data' / 'library'
        self.library.mkdir(parents=True)

    def tearDown(self):
        self.temp.cleanup()

    def test_media_server_keeps_secret_encrypted_and_refreshes_only_completed_video(self):
        http = _HTTP()
        manager = MediaServerManager(self.store, self.library, http)
        result = manager.configure('home', {
            'provider': 'emby', 'url': 'http://emby:8096', 'token': 'private-server-token',
            'libraries': ['1'],
        })
        self.assertTrue(result['configured'])
        self.assertNotIn('private-server-token', json.dumps(result))
        self.assertNotIn('private-server-token', self.store.path.read_bytes().decode('latin1'))
        video = self.library / 'Series' / 'Series - S01E01.mkv'
        video.parent.mkdir()
        video.write_bytes(b'video')
        refreshed = manager.refresh('home', [video])
        self.assertTrue(refreshed['accepted'])
        self.assertTrue(any(call[0] == 'POST' and call[1].endswith('/Library/Media/Updated') for call in http.calls))
        with self.assertRaises(AppError):
            manager.refresh('home', [self.library / 'missing.mkv'])

    def test_refresh_outbox_is_durable_and_retried(self):
        http = _HTTP()
        manager = MediaServerManager(self.store, self.library, http)
        manager.configure('home', {'provider': 'emby', 'url': 'http://emby:8096', 'token': 'private-server-token'})
        video = self.library / 'Series' / 'Series - S01E01.mkv'
        video.parent.mkdir()
        video.write_bytes(b'video')
        self.assertEqual(manager.enqueue_paths('task-1', [video])['queued'], 1)
        self.assertEqual(manager.status('home')['pending_refreshes'], 1)
        manager.tick()
        self.assertEqual(manager.status('home')['pending_refreshes'], 0)

    def test_nfo_contains_only_explicit_metadata_and_is_scoped(self):
        video = self.library / 'Series' / 'Series - S01E01.mkv'
        video.parent.mkdir(parents=True)
        video.write_bytes(b'video')
        result = NfoWriter(self.library).write(video, {
            'title_zh': '测试作品', 'original_title': 'テスト', 'year': 2026, 'tmdb_id': 123,
        }, {'season': 1, 'episode': 1, 'title': '第一集', 'air_date': '2026-01-01'})
        self.assertTrue(Path(result['show']).is_file())
        self.assertTrue(Path(result['episode']).is_file())
        self.assertIn('测试作品', Path(result['show']).read_text(encoding='utf-8'))
        with self.assertRaises(AppError):
            NfoWriter(self.library).write(self.root / 'outside.mkv', {}, {})

    def test_nfo_supports_movie_without_tvshow_sidecar(self):
        video = self.library / 'Movie' / 'Movie.mp4'
        video.parent.mkdir()
        video.write_bytes(b'video')
        result = NfoWriter(self.library).write(video, {'title_zh': '电影', 'media_type': 'movie', 'tmdb_id': 88})
        self.assertIsNone(result['show'])
        self.assertIn('<movie>', Path(result['episode']).read_text(encoding='utf-8'))

    def test_strm_is_owner_scoped_and_does_not_store_credentials(self):
        video = self.library / 'Series' / 'Series - S01E01.mkv'
        video.parent.mkdir(parents=True)
        video.write_bytes(b'video')
        manager = StrmManager(self.store, self.library, ttl=3600)
        result = manager.create('transfer-1', 'file-1', 7, video, video.name, 5, base_url='http://mikan')
        content = Path(result['path']).read_text(encoding='utf-8')
        self.assertTrue(content.startswith('http://mikan/api/strm/'))
        resolved = manager.resolve(content.strip().rsplit('/', 1)[1], 7)
        self.assertEqual(resolved['transfer_id'], 'transfer-1')
        with self.assertRaises(AppError):
            manager.resolve(content.strip().rsplit('/', 1)[1], 8)
        self.assertNotIn('115', content)
        manager.revoke(result['id'], 7)
        with self.assertRaises(AppError):
            manager.resolve(content.strip().rsplit('/', 1)[1], 7)


if __name__ == '__main__':
    unittest.main()
