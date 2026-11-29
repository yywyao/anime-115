import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import tempfile
import threading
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
        with self.assertRaises(AppError) as error:
            manager.refresh('home', [None])
        self.assertEqual(error.exception.code, 'INVALID_MEDIA_PATH')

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

    def test_media_providers_use_authenticated_http_and_accept_empty_refresh(self):
        calls=[]
        class MediaAPI(BaseHTTPRequestHandler):
            def log_message(self,*args):pass

            def do_GET(self):self.respond()

            def do_POST(self):self.respond()

            def respond(self):
                provider,_,path=self.path.lstrip('/').partition('/')
                headers={'plex':'X-Plex-Token','emby':'X-Emby-Token','jellyfin':'X-Emby-Token'}
                if self.headers.get(headers.get(provider,''))!='fixture-media-key':
                    self.send_error(401);return
                raw=self.rfile.read(int(self.headers.get('Content-Length',0)))
                body=json.loads(raw) if raw else None
                calls.append((provider,self.command,path,body))
                records={('plex','library/sections'):{'MediaContainer':{'Directory':[{'key':'1','title':'Anime'}]}},
                         ('emby','System/Info'):{'Id':'emby-fixture'},('jellyfin','System/Info'):{'Id':'jellyfin-fixture'},
                         ('emby','Library/VirtualFolders'):[{'ItemId':'1','Name':'Anime'}],
                         ('jellyfin','Library/VirtualFolders'):[{'ItemId':'1','Name':'Anime'}]}
                if self.command=='GET' and (provider,path) in records:
                    raw=json.dumps(records[provider,path]).encode()
                elif self.command=='POST' and path in {'library/sections/1/refresh','Library/Media/Updated','Items/1/Refresh?Recursive=true'}:
                    self.send_response(204);self.end_headers();return
                else:self.send_error(404);return
                self.send_response(200);self.send_header('Content-Type','application/json')
                self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)

        server=ThreadingHTTPServer(('127.0.0.1',0),MediaAPI)
        worker=threading.Thread(target=server.serve_forever,daemon=True);worker.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        manager=MediaServerManager(self.store,self.library)
        video=self.library/'episode.mkv';video.write_bytes(b'fixture')
        for provider in ('emby','jellyfin','plex'):
            with self.subTest(provider=provider):
                url=f'http://127.0.0.1:{server.server_port}/{provider}'
                manager.configure(provider,{'provider':provider,'url':url,'token':'fixture-media-key',
                                             'libraries':['1'],'path_map':{'.':'/media'}})
                self.assertTrue(manager.check(provider)['ready'])
                self.assertEqual(len(manager.libraries(provider)),1)
                self.assertTrue(manager.refresh(provider,[video])['accepted'])
                self.assertTrue(manager.refresh_selected(provider)['accepted'])
        self.assertIn(('plex','POST','library/sections/1/refresh',None),calls)
        for provider in ('emby','jellyfin'):
            self.assertIn((provider,'POST','Library/Media/Updated',{'Updates':[{'Path':'/media/episode.mkv','UpdateType':'Created'}]}),calls)
        manager.configure('plex',{'token':'fixture-invalid-key'})
        with self.assertRaises(AppError):manager.check('plex')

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

    def test_nfo_does_not_replace_existing_user_sidecar(self):
        video = self.library / 'Series' / 'Series - S01E01.mkv'
        video.parent.mkdir(parents=True)
        video.write_bytes(b'video')
        nfo = video.with_suffix('.nfo')
        nfo.write_text('<custom/>', encoding='utf-8')
        result = NfoWriter(self.library).write(video, {'title_zh': '新标题'})
        self.assertFalse(result['written'])
        self.assertEqual(nfo.read_text(encoding='utf-8'), '<custom/>')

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
