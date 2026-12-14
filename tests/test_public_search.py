from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock

from mikan115.catalog import Catalog
from mikan115.config import Config
from mikan115.errors import ProviderError
from mikan115.store import Store


class ColdSearchTests(TestCase):
    def setUp(self):
        directory = self.enterContext(TemporaryDirectory())
        data = Path(directory)
        self.http = Mock()
        config = Config(root=data, data=data, catalog_auto_update=True)
        self.catalog = Catalog(Store(data), config, http=self.http)
        self.addCleanup(self.catalog.close)

    def test_official_results_keep_exact_id_and_link_the_official_cover(self):
        self.catalog.save_works([{'id': 'existing', 'provider_ids': {'bangumi': '1'}, 'title': '独立已知条目'}])
        self.http.json.return_value = {'data': [
            {'type': 2, 'id': 1, 'name': '上游名称', 'name_cn': '相似字词',
             'images': {'medium': 'https://lain.bgm.tv/pic/cover/m/existing.jpg'}},
            {'type': 2, 'id': 2, 'name': '公式の作品', 'name_cn': '零配置作品', 'date': '2026-10-03',
             'images': {'large': 'https://lain.bgm.tv/pic/cover/l/sample.jpg'}},
            {'type': 2, 'id': 3, 'name': '未显示', 'nsfw': True},
            {'type': 1, 'id': 4, 'name': '书籍'},
        ]}
        rows = self.catalog.search('零配置作品', sort='match')['results']
        self.assertEqual([row['id'] for row in rows], ['existing', 'public:bangumi:2'])
        self.assertEqual(self.catalog.local_work('existing')['title'], '独立已知条目')
        self.assertEqual(self.catalog.local_work('public:bangumi:2')['provider_ids'], {'bangumi': '2'})
        self.assertEqual(rows[1]['poster_candidates'], ['https://lain.bgm.tv/pic/cover/l/sample.jpg'])
        self.assertEqual(rows[1]['backdrop_candidates'], [])
        self.assertEqual(self.catalog.search('零配置作品')['results'][0]['id'], 'public:bangumi:2')
        self.http.json.assert_called_once()

    def test_other_filters_stay_local_and_provider_error_is_retryable(self):
        self.assertEqual(self.catalog.search('零配置作品', year='2026')['results'], [])
        self.http.json.assert_not_called()
        self.http.json.side_effect = ProviderError('UPSTREAM_UNAVAILABLE', '无法连接')
        with self.assertRaises(ProviderError):
            self.catalog.search('零配置作品')
        with self.assertRaisesRegex(ProviderError, '请稍后重试'):
            self.catalog.search('另一部作品')
        self.http.json.assert_called_once()

    def test_local_search_cover_batch_only_stores_ids_on_the_requested_page(self):
        rows=[{'id':'existing','provider_ids':{'bangumi':'1'},'title':'本地作品'}]
        pending=[]
        self.catalog.pending_refresh=lambda key,action: pending.append(action) is None
        cover='https://lain.bgm.tv/pic/cover/m/existing.jpg'
        self.catalog.public_search.find=Mock(return_value=[
            {'bangumi_cover':{'subject_id':'1','urls':[cover]}},
            {'bangumi_cover':{'subject_id':'7','urls':['https://lain.bgm.tv/pic/cover/m/unrelated.jpg']}},
        ])
        self.assertTrue(self.catalog.refresh_search_covers('本地作品',rows,{}))
        pending[0]()
        self.assertEqual(self.catalog.bangumi_poster_candidates(rows[0]),[cover])
        self.assertIsNone(self.catalog.store.cache_get('bangumi:poster:7'))
