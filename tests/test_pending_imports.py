"""Isolated pending-import persistence and TMDB scheduling; no upstream traffic."""
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from mikan115.errors import AppError
from mikan115.magnet_import import describe
from mikan115.pending_imports import PendingImports
from mikan115.store import Store


class PendingImportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name))
        with self.store.transaction() as db:
            db.execute("INSERT INTO users(id,username,password_hash,created_at) VALUES(1,'isolated','unused',0)")
        self.user = {'id': 1}
        self.metadata = Mock()
        self.metadata.status.return_value = {'tmdb_configured': False}
        self.catalog = SimpleNamespace(metadata=self.metadata, all_works=lambda: [
            {'id': 'verified-season', 'title': 'Demo', 'tmdb_id': 77}],
            tmdb_scope=lambda work: ('tv', 77, 1))
        self.inventory = SimpleNamespace(context=lambda ident: {'work_id': ident, 'scope_key': 'tmdb:tv:77:s1', 'season': 1})
        self.pending = PendingImports(self.store, self.catalog, self.inventory)
        self.item = describe('a'*40, 'magnet:?xt=urn:btih:'+'a'*40, '[Group] Demo - 01 [1080p][简日]')

    def save(self):
        return self.pending.save(self.user, self.item, 'cloud', '作品未确认')

    def test_reopen_resumes_queue_keeps_original_and_does_not_create_transfers(self):
        ident = self.save()
        restarted = PendingImports(Store(Path(self.temp.name)), self.catalog, self.inventory)
        restarted.tick()
        row = restarted.get(self.user, ident)
        self.assertEqual(row['candidate_state'], 'local_only')
        self.assertEqual(json.loads(row['candidates_json'])[0]['work_id'], 'verified-season')
        self.metadata.call.assert_not_called()
        self.assertEqual(restarted.original(row), self.item)
        self.assertEqual(self.store.all('SELECT * FROM transfers'), [])
        self.assertEqual(self.store.all("SELECT name FROM sqlite_master WHERE name='library_requests'"), [])
        self.assertNotIn('magnet:', json.dumps(restarted.list(self.user)))
        self.assertNotIn(self.item['magnet'], row['original_encrypted'])

    def test_tmdb_candidates_are_only_suggestions_and_failure_keeps_success_with_backoff(self):
        ident = self.save()
        self.metadata.status.return_value = {'tmdb_configured': True}
        self.metadata.call.return_value = {'results': [
            {'id': 77, 'media_type': 'tv', 'name': 'Demo', 'first_air_date': '2026-01-01'},
            {'id': 99, 'media_type': 'person', 'name': 'Actor'}]}
        self.pending.tick()
        row = self.pending.get(self.user, ident)
        self.assertEqual(row['status'], 'REVIEW'); self.assertEqual(row['confirmation_json'], '{}')
        successful = json.loads(row['candidates_json'])
        self.assertEqual(successful[-1]['url'], 'https://www.themoviedb.org/tv/77')
        error = AppError('TMDB_UNAVAILABLE', 'must-not-persist-private-provider-text')
        error.retry_after = '7200'
        self.metadata.call.side_effect = error
        with self.store.transaction() as db:
            db.execute('UPDATE pending_imports SET candidate_due=0 WHERE id=?', (ident,))
        self.pending._next_tick = 0
        with patch('mikan115.pending_imports.time.time', return_value=100000):
            self.pending.tick()
            self.pending.request_candidates(self.user, ident)
        row = self.pending.get(self.user, ident)
        self.assertEqual(row['candidate_state'], 'retry')
        self.assertGreaterEqual(row['candidate_due'], 107200)
        self.assertEqual(json.loads(row['candidates_json']), successful)
        self.assertNotIn('private-provider', json.dumps(self.pending.list(self.user)))
        calls = self.metadata.call.call_count
        self.pending._next_tick = 0
        with patch('mikan115.pending_imports.time.time', return_value=100001):
            self.pending.tick()
        self.assertEqual(self.metadata.call.call_count, calls)

    def test_confirmation_is_versioned_owned_and_never_changes_catalog_or_original(self):
        ident = self.save()
        confirmed = self.pending.confirm(self.user, ident, {'version': 1, 'work_id': 'verified-season', 'season': 1, 'episodes': [3, 2, 3]})
        self.assertEqual(confirmed['confirmation']['episodes'], [2, 3])
        self.assertEqual(self.pending.original(self.pending.get(self.user, ident)), self.item)
        self.assertEqual(self.store.all('SELECT * FROM catalog_works'), [])
        with self.assertRaises(AppError):
            self.pending.confirm(self.user, ident, {'version': 1, 'work_id': 'verified-season', 'season': 1, 'episodes': [4]})
        with self.assertRaises(AppError):
            self.pending.get({'id': 999, 'is_admin': True}, ident)
        with self.assertRaises(AppError):
            self.pending.confirm(self.user, ident, {'version': 2, 'work_id': 'verified-season', 'season': True, 'episodes': [2]})

    def test_incomplete_tmdb_response_does_not_erase_previous_candidates(self):
        ident = self.save()
        previous = [{'tmdb_id': 77, 'title': 'Previous public candidate', 'source': 'TMDB'}]
        with self.store.transaction() as db:
            db.execute('UPDATE pending_imports SET candidates_json=? WHERE id=?', (json.dumps(previous), ident))
        self.metadata.status.return_value = {'tmdb_configured': True}
        self.metadata.call.return_value = {'results': []}  # Missing authoritative total_results=0.
        self.pending.tick()
        row = self.pending.get(self.user, ident)
        self.assertEqual(json.loads(row['candidates_json']), previous)
        self.assertEqual(row['candidate_state'], 'retry')

    def test_uncertain_rss_without_magnet_keeps_original_and_source_without_fetching(self):
        rss = {'key': 'rss-item-1', 'title': 'Unidentified batch', 'torrent': 'https://example.invalid/file.torrent'}
        ident = self.pending.ingest_rss(self.user, rss, '集号未确认', destination='vps',
                                        source_reference={'subscription_id': 'test-sub'})
        row = self.pending.get(self.user, ident)
        original = json.loads(self.store.decrypt(row['original_encrypted']))
        self.assertEqual(original['source_reference']['rss_item'], rss)
        self.assertEqual(original['source_reference']['subscription_id'], 'test-sub')
        self.assertEqual(original['item']['magnet'], '')
        self.assertEqual(row['status'], 'REVIEW')
        self.assertEqual(self.pending.ingest_rss(self.user, rss, '作品未确认', destination='vps',
                         source_reference={'subscription_id': 'test-sub'}), ident)
        self.assertEqual(self.store.all('SELECT * FROM transfers'), [])
        self.metadata.call.assert_not_called()

    def test_rss_requires_explicit_validated_magnet_not_a_hash_in_its_torrent_url(self):
        rss = {'key': 'rss-only', 'title': 'Demo batch', 'torrent': 'https://example.invalid/'+'b'*40+'.torrent'}
        ident = self.pending.ingest_rss(self.user, rss, '季集未确认')
        body = {'version': 1, 'work_id': 'verified-season', 'season': 1, 'episodes': [1, 2]}
        with self.assertRaises(AppError):
            self.pending.confirm(self.user, ident, body)
        with self.assertRaises(AppError):
            self.pending.confirm(self.user, ident, {**body, 'magnet': rss['torrent']})
        result = self.pending.confirm(self.user, ident, {**body, 'magnet': self.item['magnet']})
        self.assertEqual(result['status'], 'CONFIRMED'); self.assertFalse(result['requires_magnet'])
        self.assertEqual(result['confirmation']['infohash'], 'a'*40)
        self.assertNotIn('magnet:', json.dumps(result)); self.assertNotIn('magnet_encrypted', json.dumps(result))
        row = self.pending.get(self.user, ident)
        self.assertEqual(self.pending.original(row)['magnet'], '')
        self.assertEqual(self.store.all('SELECT * FROM transfers'), [])

    def test_confirmed_non_btih_rss_item_does_not_reenter_when_title_changes(self):
        rss = {'key': 'stable-key', 'title': 'Demo - 01', 'torrent': 'https://example.invalid/file.torrent'}
        reference = {'subscription_id': 'sub-1', 'item_key': 'stable-key'}
        first = self.pending.ingest_rss(self.user, rss, '集号未确认', source_reference=reference)
        self.pending.confirm(self.user, first, {
            'version': 1,
            'work_id': 'verified-season',
            'season': 1,
            'episodes': [1],
            'magnet': self.item['magnet'],
        })
        second = self.pending.ingest_rss(
            self.user,
            {**rss, 'title': 'Demo - 01 corrected'},
            '集号未确认',
            source_reference=reference,
        )
        self.assertEqual(second, first)
        self.assertEqual(self.pending.get(self.user, first)['status'], 'CONFIRMED')
        self.assertEqual(self.store.one('SELECT count(*) n FROM pending_imports')['n'], 1)
        self.assertEqual(self.store.all('SELECT * FROM transfers'), [])


if __name__ == '__main__':
    unittest.main()
