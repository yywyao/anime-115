import json
import pathlib
import tempfile
import unittest
from datetime import datetime, timezone

from mikan115.anilist_catalog import AniListCatalog
from mikan115.errors import ProviderError
from mikan115.store import Store


class FakeHTTP:
    def __init__(self, payload=None, error=None):
        self.payload = payload or {}
        self.error = error
        self.calls = []

    def bytes(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if self.error:
            raise self.error
        return json.dumps(self.payload).encode()


class AniListCatalogTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(pathlib.Path(self.temp.name))

    def tearDown(self):
        self.temp.cleanup()

    def test_bounded_category_variables_and_season_rollover(self):
        at_year_end = datetime(2026, 12, 31, tzinfo=timezone.utc)
        current = AniListCatalog.variables('current', 99, 'tv', 'Action', date=at_year_end)
        self.assertEqual(current['page'], AniListCatalog.max_page)
        self.assertEqual(current['season'], 'FALL')
        self.assertEqual(current['seasonYear'], 2026)
        self.assertEqual(current['formats'], ['TV'])
        self.assertEqual(current['genres'], ['Action'])
        upcoming = AniListCatalog.variables('upcoming', 1, date=at_year_end)
        self.assertEqual((upcoming['season'], upcoming['seasonYear']), ('WINTER', 2027))
        unfiltered = AniListCatalog.variables('now', 1)
        self.assertIsNone(unfiltered['season'])
        self.assertIsNone(unfiltered['formats'])
        self.assertIsNone(unfiltered['genres'])
        body = AniListCatalog.request_body(unfiltered)
        self.assertNotIn('format_in:', body['query'])
        self.assertNotIn('genre_in:', body['query'])
        self.assertNotIn('season:', body['query'])
        self.assertEqual(set(body['variables']), {'page', 'perPage', 'sort'})
        with self.assertRaises(ProviderError):
            AniListCatalog.variables('unknown', 1)
        with self.assertRaises(ProviderError):
            AniListCatalog.variables('now', 1, 'NOT_A_FORMAT')
        with self.assertRaises(ProviderError):
            AniListCatalog.variables('now', 1, genre='made-up')

    def test_live_rankings_validate_id_and_cache_short_lived_results(self):
        payload = {'data': {'Page': {'pageInfo': {'currentPage': 1, 'hasNextPage': True, 'total': 200},
            'media': [
                {'id': 17, 'title': {'english': 'Work', 'native': '作品'}, 'format': 'TV',
                 'status': 'RELEASING', 'seasonYear': 2026, 'genres': ['Action'], 'averageScore': 87,
                 'popularity': 40000, 'trending': 55,
                 'coverImage': {'extraLarge': 'https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/17.jpg'},
                 'bannerImage': 'https://s4.anilist.co/file/anilistcdn/media/anime/banner/17.jpg'},
                {'id': '18', 'title': {'english': 'bad id'}},
            ]}}}
        http = FakeHTTP(payload)
        catalog = AniListCatalog(self.store, http)
        first = catalog.ranking('now', 1, 'TV', 'Action')
        self.assertEqual(len(first['items']), 1)
        self.assertEqual(first['items'][0]['id'], 'anilist:17')
        self.assertEqual(first['items'][0]['ratings'], {'anilist': 8.7})
        self.assertTrue(first['has_more'])
        self.assertEqual(first['items'][0]['poster_url'], payload['data']['Page']['media'][0]['coverImage']['extraLarge'])
        self.assertEqual(first['items'][0]['backdrop_url'], payload['data']['Page']['media'][0]['bannerImage'])
        self.assertEqual(catalog.ranking('now', 1, 'TV', 'Action'), first)
        self.assertEqual(len(http.calls), 1)
        self.assertEqual(self.store.all("SELECT key FROM catalog_cache WHERE key LIKE 'anilist:%'"), [])
        self.assertEqual(http.calls[0][0], 'POST')
        variables = http.calls[0][2]['body']['variables']
        self.assertEqual(variables['formats'], ['TV'])
        self.assertEqual(variables['genres'], ['Action'])

    def test_image_hosts_and_paths_are_constrained(self):
        good = 'https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/17.jpg'
        self.assertEqual(AniListCatalog.image_url(good, 'poster'), good)
        self.assertEqual(AniListCatalog.image_url(good, 'banner'), '')
        for value in [
            'http://s4.anilist.co/file/anilistcdn/media/anime/cover/17.jpg',
            'https://evil.example/file/anilistcdn/media/anime/cover/17.jpg',
            good + '?x=1',
            'https://s4.anilist.co/file/other/17.jpg',
        ]:
            self.assertEqual(AniListCatalog.image_url(value, 'poster'), '')

    def test_catalog_joins_only_a_unique_exact_anilist_id_and_keeps_bangumi_presentation(self):
        try:
            from mikan115.catalog import Catalog
            from mikan115.config import Config
        except ModuleNotFoundError as error:
            if error.name == 'opencc':
                self.skipTest('project runtime dependency opencc is not installed')
            raise
        with tempfile.TemporaryDirectory() as root_path:
            root = pathlib.Path(root_path)
            catalog = Catalog(Store(root / 'state'), Config(root=root, data=root / 'state', anilist_catalog_enabled=True))
            local = {'id': 'catalog~1', 'title': '本地中文标题', 'provider_ids': {'bangumi': '123', 'anilist': '17'},
                     'ratings': {'bangumi': 8.4}, 'rating_details': {'bangumi': {'provider_id': '123'}}}
            duplicate = {'id': 'catalog~2', 'title': '另一季', 'provider_ids': {'anilist': '18'}}
            duplicate2 = {'id': 'catalog~3', 'title': '重复关联', 'provider_ids': {'anilist': '18'}}
            catalog.save_works([local, duplicate, duplicate2])

            class Ranking:
                def cached_artwork(self,ident):return None
                def ranking(self, *args):
                    return {'category': 'now', 'page': 1, 'per_page': 24, 'has_more': False, 'total': 2,
                        'source': 'anilist', 'items': [
                            {'id': 'anilist:17', 'title': 'AniList English', 'provider_ids': {'anilist': '17'}, 'ratings': {'anilist': 8.8},
                             'external_url': 'https://anilist.co/anime/17/', 'poster_url': 'https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/17.jpg'},
                            {'id': 'anilist:18', 'title': 'Ambiguous', 'provider_ids': {'anilist': '18'},
                             'external_url': 'https://anilist.co/anime/18/'},
                        ]}

            catalog.anilist_catalog = Ranking()
            result = catalog.anilist_ranking()
            self.assertEqual(result['works'][0]['id'], 'catalog~1')
            self.assertEqual(result['works'][0]['title'], '本地中文标题')
            self.assertEqual(result['works'][0]['ratings']['bangumi'], 8.4)
            self.assertEqual(result['works'][0]['ratings']['anilist'], 8.8)
            self.assertEqual(result['works'][0]['anilist_poster_url'], 'https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/17.jpg')
            self.assertTrue(result['works'][1]['anilist_only'])
            self.assertEqual(result['works'][1]['id'], 'anilist:18')
            catalog.close()


if __name__ == '__main__':
    unittest.main()
