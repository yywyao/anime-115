import copy
from contextlib import closing
import gzip
from http.client import IncompleteRead
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import urllib.error

from mikan115.catalog import Catalog
from mikan115.catalog_sync import PublicFeeds
from mikan115.config import Config
from mikan115.public_catalogue import JOB, apply_public_catalogue, merge_public_catalogue
from mikan115.store import Store


def item(bid='100', **changes):
    return {'title': 'アニメ 第二季', 'titleTranslate': {'zh-Hans': ['动画 第二季']},
            'lang': 'ja', 'type': 'tv', 'begin': '2026-10-01T15:00:00.000Z',
            'sites': [{'site': 'bangumi', 'id': bid}], **changes}


def feed(*items):return {'items': list(items)}


class CompletionTests(unittest.TestCase):
    def test_public_rows_need_no_resource_mapping_or_artwork_and_preserve_seasons(self):
        result = merge_public_catalogue([], feed(item(), item('101', title='アニメ 第三季', begin='2027-01-01')), last=2027)
        self.assertEqual(result['stats']['added'], 2)
        rows = result['changed_works']
        self.assertEqual([row['id'] for row in rows], ['public:bangumi:100', 'public:bangumi:101'])
        self.assertEqual(rows[0]['format'], 'TV')
        self.assertEqual(rows[0]['air_date'], '2026-10-01')
        self.assertEqual(rows[1]['release_season'], '冬')
        self.assertNotIn('origin_country', rows[0])
        self.assertNotIn('mikan_id', rows[0])
        self.assertNotIn('poster_url', rows[0])

    def test_exact_bgm_fills_only_empty_fields_and_leaves_input_untouched(self):
        original = {'id': 'mikan:1', 'title': '既有名称', 'provider_ids': {'bangumi': '100', 'custom': 'kept'},
                    'mikan_id': '1', 'garden_mapping': {'evidence': 'kept'},
                    'ratings': {'bangumi': 8}, 'aliases': ['既有别名']}
        before = copy.deepcopy(original)
        result = merge_public_catalogue([original], feed(item()), source_version='verified-sha')
        self.assertEqual(original, before)
        self.assertEqual(result['stats']['updated'], 1)
        updated = result['changed_works'][0]
        for key, value in before.items():self.assertEqual(updated[key], value)
        self.assertEqual(updated['format'], 'TV')
        self.assertEqual(updated['public_catalogue_evidence']['format']['source_version'], 'verified-sha')
        self.assertEqual(merge_public_catalogue([updated], feed(item()))['changed_works'], [])

    def test_same_name_without_exact_id_never_joins_an_existing_work(self):
        original = {'id': 'unrelated', 'title': '动画 第二季'}
        result = merge_public_catalogue([original], feed(item()))
        self.assertEqual(result['stats']['added'], 1)
        self.assertEqual(result['changed_works'][0]['id'], 'public:bangumi:100')
        self.assertEqual(original, {'id': 'unrelated', 'title': '动画 第二季'})

    def test_duplicate_and_conflicting_ids_are_order_independent(self):
        same = item()
        result = merge_public_catalogue([], feed(same, same))
        self.assertEqual(result['stats']['added'], 1)
        altered = item(title='違う作品')
        self.assertEqual(merge_public_catalogue([], feed(same, altered))['changed_works'], [])
        a = item(sites=[{'site': 'bangumi', 'id': '100'}, {'site': 'aniList', 'id': '7'}])
        b = item('101', sites=[{'site': 'bangumi', 'id': '101'}, {'site': 'aniList', 'id': '7'}])
        for rows in ((a, b), (b, a)):
            result = merge_public_catalogue([], feed(*rows))
            self.assertEqual(result['stats']['conflicts'], 2)
            self.assertEqual(result['changed_works'], [])

    def test_auxiliary_id_ownership_and_ambiguous_existing_bgm_block_insertion(self):
        candidate = item(sites=[{'site': 'bangumi', 'id': '100'}, {'site': 'aniList', 'id': '7'}])
        existing = [{'id': 'other', 'provider_ids': {'bangumi': '200', 'anilist': '7'}}]
        self.assertEqual(merge_public_catalogue(existing, feed(candidate))['changed_works'], [])
        ambiguous = [{'id': 'a', 'provider_ids': {'bangumi': '100'}},
                     {'id': 'b', 'provider_ids': {'bangumi': '100'}}]
        self.assertEqual(merge_public_catalogue(ambiguous, feed(item()))['changed_works'], [])

    def test_conflicting_dates_format_and_source_ids_never_get_rewritten(self):
        for changes in ({'air_date': '2026-07-01'}, {'year': 2025}, {'release_season': '春'},
                        {'format': 'MOVIE'}, {'media_type': 'movie'}, {'provider_ids': {'bangumi': '100', 'mal': '9'}}):
            existing = {'id': 'keep', 'provider_ids': {'bangumi': '100'}, **changes}
            candidate = item(sites=[{'site': 'bangumi', 'id': '100'}, {'site': 'mal', 'id': '8'}])
            self.assertEqual(merge_public_catalogue([existing], feed(candidate))['changed_works'], [])

    def test_empty_partial_and_malformed_rows_do_not_remove_or_mutate_existing_data(self):
        existing = [{'id': 'keep', 'provider_ids': {'bangumi': '100'}, 'mikan_id': '1'}]
        before = copy.deepcopy(existing)
        for source in (feed(), feed(None, {}, item(begin='bad'), item(type=[]), item(sites='bad'))):
            result = merge_public_catalogue(existing, source)
            self.assertEqual(result['changed_works'], [])
            self.assertEqual(result['stats']['after'], 1)
        self.assertEqual(existing, before)
        with self.assertRaises(ValueError):merge_public_catalogue(existing, {'items': None})

    def test_only_supported_japanese_animation_in_default_year_range(self):
        source = feed(item('1', lang='zh-Hans'), item('2', type='manga'), item('3', type='music'),
                      item('4', begin='1999-01-01'), item('5', origin_country='CN'),
                      item('6', type='ova', origin_country=['日本']), item('7', type='web'), item('8', type='movie'))
        rows = merge_public_catalogue([], source)['changed_works']
        self.assertEqual([row['format'] for row in rows], ['OVA', 'ONA', 'MOVIE'])
        self.assertEqual(rows[0]['origin_country'], 'JP')
        self.assertEqual(merge_public_catalogue([], feed(item(begin='2011-01-01')), first=2011)['stats']['added'], 1)


class Reply(io.BytesIO):
    def __init__(self, raw, headers=None):
        super().__init__(raw)
        self.headers = headers or {}


class CachedCompletionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(self.root/'state')
        self.catalog = Catalog(self.store, Config(root=self.root, data=self.root/'state'))
        self.feeds = PublicFeeds(self.root/'feeds')

    def tearDown(self):
        self.catalog.close()
        self.temp.cleanup()

    def test_cached_completion_survives_restart_and_does_not_require_other_sources(self):
        (self.feeds.folder/'bgdata.json').write_text(json.dumps(feed(item())), encoding='utf-8')
        with patch('urllib.request.build_opener', side_effect=AssertionError('Network forbidden')):
            stats = self.feeds.complete_catalogue(self.catalog)
            self.assertEqual(stats['added'], 1)
            self.assertIsNone(PublicFeeds(self.feeds.folder).complete_catalogue(self.catalog))
        row = self.catalog.all_works()[0]
        self.assertEqual(row['provider_ids'], {'bangumi': '100'})
        self.assertEqual(self.store.one('SELECT failures FROM catalog_sync WHERE key=?', (JOB,))['failures'], 0)
        (self.feeds.folder/'bgdata.json').write_text('{"items":[]}', encoding='utf-8')
        self.assertIsNone(self.feeds.complete_catalogue(self.catalog))
        self.assertEqual(self.catalog.all_works(), [row])

    def test_apply_only_writes_changed_rows_and_is_idempotent(self):
        self.catalog.save_works([{'id': 'keep', 'mikan_id': '1', 'provider_ids': {'bangumi': '100'}}])
        self.assertEqual(apply_public_catalogue(self.catalog, feed(item()))['updated'], 1)
        with patch.object(self.catalog, 'save_works', side_effect=AssertionError('No rewrite')):
            self.assertEqual(apply_public_catalogue(self.catalog, feed(item()))['updated'], 0)

    def test_runtime_row_inherits_seed_mikan_mapping_when_payload_is_sparse(self):
        ident = 'public:bangumi:513878'
        payload = {'id': ident, 'title': '赛博朋克：边缘行者 2', 'provider_ids': {'bangumi': '513878'}}
        self.catalog.save_works([payload])
        seed_dir = self.root / 'seed'
        seed_dir.mkdir()
        with closing(sqlite3.connect(seed_dir / 'catalog.sqlite')) as db:
            db.execute('CREATE TABLE works(id TEXT PRIMARY KEY,payload TEXT NOT NULL,mikan_id TEXT,year INTEGER,season TEXT,weekday INTEGER)')
            db.execute('INSERT INTO works VALUES(?,?,?,?,?,?)',
                       (ident, json.dumps(payload, ensure_ascii=False), '4120', 2026, '秋', 0))
            db.commit()
        work = self.catalog.local_work(ident)
        self.assertEqual(work['mikan_id'], '4120')
        self.assertEqual(self.catalog.all_works()[0]['mikan_id'], '4120')

    def download(self, raw, headers=None):
        with patch('urllib.request.build_opener') as build:
            build.return_value.open.return_value = Reply(raw, headers)
            return self.feeds.get('bgdata.json', 'https://raw.githubusercontent.com/example/data.json',
                                  validate=PublicFeeds.validate_bangumi_data)

    def test_gzip_feed_is_bounded_and_persisted_decompressed(self):
        source = feed(item())
        raw = json.dumps(source).encode()
        compressed = gzip.compress(raw)
        self.assertEqual(self.download(compressed, {'Content-Encoding': 'gzip', 'Content-Length': str(len(compressed))}), source)
        self.assertEqual((self.feeds.folder/'bgdata.json').read_bytes(), raw)
        self.feeds.max_bytes = len(compressed) + 5
        with self.assertRaisesRegex(ValueError, 'too large'):
            self.download(compressed, {'Content-Encoding': 'gzip'})
        self.assertEqual((self.feeds.folder/'bgdata.json').read_bytes(), raw)

    def test_truncated_body_or_gzip_keeps_previous_good_cache(self):
        source = feed(item())
        raw = json.dumps(source).encode()
        self.download(raw)
        for body, headers in ((raw, {'Content-Length': str(len(raw)+1)}),
                              (gzip.compress(raw)[:-3], {'Content-Encoding': 'gzip'}),
                              (b'invalid-gzip', {'Content-Encoding': 'gzip'})):
            with self.assertRaises(ValueError):self.download(body, headers)
            self.assertEqual((self.feeds.folder/'bgdata.json').read_bytes(), raw)
        with patch('urllib.request.build_opener') as build:
            build.return_value.open.side_effect = IncompleteRead(b'partial', 100)
            with self.assertRaisesRegex(ValueError, 'Incomplete'):self.feeds.get('bgdata.json', 'https://example.com')
        self.assertEqual((self.feeds.folder/'bgdata.json').read_bytes(), raw)

    def test_304_without_validators_is_rejected_even_with_accept_encoding(self):
        raw = json.dumps(feed(item())).encode()
        (self.feeds.folder/'bgdata.json').write_bytes(raw)
        with patch('urllib.request.build_opener') as build:
            build.return_value.open.side_effect = urllib.error.HTTPError('https://example.com', 304, 'Not Modified', {}, None)
            with self.assertRaises(urllib.error.HTTPError):self.feeds.get('bgdata.json', 'https://example.com')


if __name__ == '__main__':unittest.main()
