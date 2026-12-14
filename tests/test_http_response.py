from http.client import IncompleteRead
from unittest import TestCase
from unittest.mock import MagicMock, patch

from mikan115.errors import ProviderError
from mikan115.http_client import HTTP


class InterruptedResponseTests(TestCase):
    def test_short_body_with_content_length_is_rejected(self):
        transport = HTTP()
        response = MagicMock()
        response.__enter__.return_value.length = 100
        response.__enter__.return_value.read.return_value = b'{"ok": true}'
        with patch.object(transport, 'open', return_value=response), self.assertRaises(ProviderError) as error:
            transport.json('POST', 'https://api.bgm.tv/v0/search/subjects')
        self.assertTrue(error.exception.uncertain)

    def test_complete_body_returns_json_and_respects_limit(self):
        transport = HTTP()
        response = MagicMock()
        response.__enter__.return_value.read.return_value = b'{"ok": true}'
        url = 'https://api.bgm.tv/v0/subjects/975'
        with patch.object(transport, 'open', return_value=response):
            self.assertEqual(transport.json('GET', url), {'ok': True})
            with self.assertRaises(ProviderError) as oversized:
                transport.bytes('GET', url, limit=8)
            self.assertEqual(oversized.exception.code, 'UPSTREAM_TOO_LARGE')

    def test_interrupted_body_never_returns_partial_json(self):
        transport = HTTP()
        response = MagicMock()
        response.__enter__.return_value.read.side_effect = IncompleteRead(b'{"ok": true}')
        with patch.object(transport, 'open', return_value=response):
            for method in ('GET', 'POST'):
                with self.subTest(method=method), self.assertRaises(ProviderError) as interrupted:
                    transport.json(method, 'https://api.bgm.tv/v0/subjects/975')
                self.assertEqual(interrupted.exception.code, 'UPSTREAM_UNAVAILABLE')
                self.assertEqual(interrupted.exception.uncertain, method == 'POST')
