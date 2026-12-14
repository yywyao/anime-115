"""Only loopback services and throwaway state are used here."""
import threading
import urllib.request
from unittest.mock import patch

from tests.test_workflow import Harness


class PublicPreviewService(Harness):
    def test_control_is_admin_csrf_and_persistent(self):
        path = '/api/resource-previews'
        self.assertEqual(self.request('GET', path, client=urllib.request.build_opener())[0], 401)
        self.assertEqual(self.request('POST', path, {'paused': True}, csrf=False)[0], 403)
        self.assertEqual(self.request('POST', path, {'paused': 1})[0], 400)
        status, body, _ = self.request('POST', path, {'paused': True})
        self.assertEqual(status, 200)
        self.assertTrue(body['paused'])
        self.assertEqual(body['budget_bytes'], 256 * 1024 * 1024)
        self.assertGreater(body['disk_bytes'], 0)
        self.assertTrue(self.request('GET', path)[1]['paused'])
        self.assertFalse(self.request('POST', path, {'paused': False})[1]['paused'])

    def test_public_feed_id_only_and_no_unrelated_providers(self):
        feeds = self.app.rss.feeds
        release = 'f' * 40
        xml = ('<rss><channel><item><title>A</title><infohash>' + release +
               '</infohash><subjectId>456</subjectId></item></channel></rss>').encode()
        with patch.object(feeds, 'observe_public_releases') as observe:
            feeds.entries(feeds.normalize(self.config.mikan_url + '/RSS/Bangumi?bangumiId=123'), xml)
            observe.assert_called_once_with('mikan', '123', [release])
            observe.reset_mock()
            feeds.entries(feeds.normalize('https://api.animes.garden/feed.xml?subject=457'), xml)
            observe.assert_not_called()
            feeds.entries(feeds.normalize('https://api.animes.garden/feed.xml?subject=456'), xml)
            observe.assert_called_once_with('garden', '456', [release])

    def test_catalog_signal_runs_without_private_worker(self):
        self.app.start_public_previews()
        self.assertFalse(self.app.preview_workers)
        finder = self.app.batch.resource_finder
        ran = {source: threading.Event() for source in ('mikan','garden')}
        self.catalog.resource_warm_callback()
        with patch.object(finder, 'reconcile_public_previews') as reconcile, patch.object(
            finder, 'warm_public_previews', side_effect=lambda **kw: ran[kw['source']].set() or {'checked': 0}
        ), patch.object(self.app, 'config', catalog_auto_update=True):
            self.app.start_public_previews()
            self.assertTrue(all(signal.wait(3) for signal in ran.values()))
            reconcile.assert_called_once()
            self.assertIsNone(self.app.worker)
