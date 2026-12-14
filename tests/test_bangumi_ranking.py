import pathlib
import tempfile
import unittest
from urllib.parse import parse_qs, urlsplit

from mikan115.bangumi_ranking import BangumiJapaneseRanking
from mikan115.errors import ProviderError
from mikan115.store import Store


def subject(ident, *, japanese=True, title='作品', score=8.0):
    tags = [{'name': '日本'}] if japanese else [{'name': '美国'}]
    return {
        'id': ident, 'name': '原名 ' + str(ident), 'name_cn': title + str(ident),
        'platform': 'TV', 'date': '2026-01-02', 'summary': '中文简介',
        'images': {'medium': f'https://lain.bgm.tv/pic/cover/l/{ident}.jpg'},
        'rating': {'rank': ident, 'score': score}, 'tags': tags,
    }


class FakeHTTP:
    def __init__(self, pages=None, error=None):
        self.pages = pages or {}; self.error = error; self.calls = []

    def json(self, method, url, **kwargs):
        self.calls.append((method, url))
        if self.error: raise self.error
        offset = int(parse_qs(urlsplit(url).query)['offset'][0])
        return self.pages[offset]


class BangumiRankingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(pathlib.Path(self.temp.name))

    def tearDown(self):
        self.temp.cleanup()

    def test_keeps_canonical_order_and_exact_japan_tag(self):
        first = [subject(i, japanese=False) for i in range(1, 99)]
        first += [subject(101), subject(102)]
        second = [subject(103), subject(104)]
        http = FakeHTTP({0: {'data': first, 'total': 104}, 100: {'data': second, 'total': 104}})
        result = BangumiJapaneseRanking(self.store, http).entries()
        self.assertEqual([row['bangumiId'] for row in result['results']], ['101', '102', '103', '104'])
        self.assertEqual([row['source_position'] for row in result['results']], [99, 100, 101, 102])
        self.assertEqual(len(http.calls), 2)

    def test_exact_local_id_is_preferred_and_missing_id_uses_public_fallback(self):
        first = [subject(i, japanese=False) for i in range(1, 100)] + [subject(101)]
        http = FakeHTTP({0: {'data': first, 'total': 100}})
        result = BangumiJapaneseRanking(self.store, http).entries([
            {'id': 'catalog~101', 'title': '本地中文名', 'provider_ids': {'bangumi': '101'}},
        ])
        self.assertEqual(result['results'][0]['id'], 'catalog~101')
        self.assertEqual(result['results'][0]['title'], '本地中文名')
        self.assertEqual(result['results'][0]['bangumiId'], '101')

    def test_stale_snapshot_survives_upstream_failure(self):
        stale = {'version': 1, 'mode': 'bangumi-japanese', 'source': 'bangumi',
                 'updated_at': 1, 'complete': True, 'results': [
                     {'bangumiId': '101', 'title': '旧作品', 'provider_ids': {'bangumi': '101'}}]}
        self.store.cache_set(BangumiJapaneseRanking.cache_key, stale, -1)
        client = BangumiJapaneseRanking(self.store, FakeHTTP(error=ProviderError('UPSTREAM_UNAVAILABLE', '失败')))
        result = client.entries()
        self.assertEqual(result['results'][0]['bangumiId'], '101')
        self.assertEqual(result['refresh_error'], 'UPSTREAM_UNAVAILABLE')

    def test_invalid_upstream_schema_without_stale_is_rejected(self):
        client = BangumiJapaneseRanking(self.store, FakeHTTP({0: {'unexpected': []}}))
        with self.assertRaises(ProviderError) as error:
            client.snapshot()
        self.assertEqual(error.exception.code, 'BANGUMI_SCHEMA_CHANGED')

    def test_cold_fallback_returns_before_official_fetch(self):
        http = FakeHTTP({0: {'data': [subject(101)], 'total': 1}})
        ranking = BangumiJapaneseRanking(self.store, http)
        tasks = []
        local = ranking.snapshot(background=lambda _, fetch: not tasks.append(fetch),
                                 cold_fallback=lambda refreshing: {'source': 'catalog', 'refreshing': refreshing})
        self.assertEqual(local, {'source': 'catalog', 'refreshing': True})
        self.assertEqual(http.calls, [])
        tasks[0]()
        self.assertEqual(ranking.snapshot()['source'], 'bangumi')


if __name__ == '__main__':
    unittest.main()
