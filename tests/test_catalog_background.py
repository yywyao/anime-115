import datetime
from email.message import Message
import hashlib
import io
import json
import urllib.error
import urllib.parse
import urllib.request
from unittest.mock import patch

from mikan115.catalog import Catalog
from mikan115.catalog_background import bangumi_months, catalog_refresh_intervals, update_bangumi_month, update_subject_details
from mikan115.catalog_sync import BANGUMI_DATA, EXTLINKS, FRIBB, MANIFEST, PublicFeeds
from mikan115.errors import AppError, ProviderError
from mikan115.public_episode_index import episode_mappings
from tests.test_public_episode_index import manifest, payload
from tests.test_workflow import Harness


class BangumiFixture:
    def __init__(self):
        self.calls = []
        self.fail = False

    def json(self, method, url, **kwargs):
        self.calls.append(url)
        if self.fail:raise ProviderError('UPSTREAM_UNAVAILABLE', '测试错误')
        path = urllib.parse.urlsplit(url)
        if path.path.endswith('/subjects') and path.query:
            query = urllib.parse.parse_qs(path.query)
            year, month = int(query['year'][0]), int(query['month'][0])
            ident = year * 100 + month
            return {'total': 1, 'data': [{'id': ident, 'type': 2, 'name_cn': '季度作品', 'name': 'アニメ',
                'date': f'{year}-{month:02}-01', 'eps': 12, 'rating': {'score': 7.3}}]}
        if path.path.endswith('/characters'):
            return [{'id': 20, 'name': '角色', 'actors': [{'id': 30, 'name': '声优'}]}]
        if path.path.endswith('/subjects'):
            return []
        if path.path.endswith('/episodes'):
            return {'data': [{'id': 101, 'sort': 1, 'type': 0, 'name_cn': '第一集', 'airdate': '2027-04-02'}], 'total': 12}
        return {'id': int(path.path.rsplit('/', 1)[1]), 'type': 2, 'eps_count': 12,
                'summary': '主角在小镇认识了新的朋友。'}


def timestamp(value):
    return datetime.datetime.fromisoformat(value).timestamp()


class FeedReply(io.BytesIO):
    def __init__(self, payload, etag='"v1"'):
        super().__init__(json.dumps(payload).encode())
        self.headers = Message()
        self.headers['ETag'] = etag


class BackgroundCatalogue(Harness):
    def setUp(self):
        super().setUp()
        self.now = timestamp('2026-12-31T15:59:59+00:00')
        self.provider = BangumiFixture()
        self.app.catalog.public_overview.http = self.provider
        self.app.catalog.clock = lambda: self.now

    def test_exact_hong_kong_rollover_discovers_next_season_and_restarts_without_reloading(self):
        catalog = self.app.catalog
        self.assertEqual(bangumi_months(self.now)[0], (2026, 10))
        for expected in ((2026,10),(2026,11),(2026,12),(2027,1),(2027,2),(2027,3),(2026,7),(2026,8),(2026,9)):
            self.assertEqual(update_bangumi_month(catalog), expected)
        self.assertIsNone(update_bangumi_month(catalog))

        self.now += 1
        restarted = Catalog(self.store, self.config, self.provider, clock=lambda: self.now)
        try:
            self.assertEqual(bangumi_months(self.now)[0], (2027, 1))
            self.assertEqual(update_bangumi_month(restarted), (2027, 4))
            self.assertEqual(restarted.local_work('public:bangumi:202704')['release_season'], '春')
        finally:
            restarted.close()
        self.assertEqual(len(self.provider.calls), 10)

    def test_refresh_intervals_validate_persist_and_take_effect_for_already_cached_data(self):
        self.now = timestamp('2027-01-15T00:00:00+08:00')
        defaults = catalog_refresh_intervals(self.store)
        self.assertEqual(defaults, {'bangumi_season_hours':24,'bangumi_ranking_hours':6,'reference_hours':24})
        route = '/api/settings/metadata/refresh'
        self.assertEqual(self.request('GET',route,client=urllib.request.build_opener())[0],401)
        self.assertEqual(self.request('GET',route)[1],defaults)
        self.assertEqual(self.request('POST',route,{'bangumi_season_hours':48},csrf=False)[0],403)
        for invalid in ({}, {'reference_hours':23}, {'reference_hours':169},
                        {'bangumi_ranking_hours':True}, {'bad_field':24}):
            with self.assertRaises(AppError):catalog_refresh_intervals(self.store,invalid)
        catalog = self.app.catalog
        for _ in range(9):update_bangumi_month(catalog)
        status, scheduled, _ = self.request('POST',route,{'bangumi_season_hours':48,'bangumi_ranking_hours':12})
        self.assertEqual(status,200)
        self.assertEqual(scheduled, catalog_refresh_intervals(self.store))
        ranking = catalog.bangumi_ranking
        self.store.cache_set(ranking.cache_key, {'updated_at':datetime.datetime.now().timestamp()-8*3600,'results':[]}, 0)
        self.assertIsNotNone(ranking._fresh_snapshot())
        self.now += 25 * 3600
        self.assertIsNone(update_bangumi_month(catalog))
        catalog_refresh_intervals(self.store, {'bangumi_season_hours':24,'bangumi_ranking_hours':6})
        self.assertIsNone(ranking._fresh_snapshot())
        self.assertEqual(update_bangumi_month(catalog), (2027, 1))

    def test_background_completion_visible_from_work_episode_and_month_apis_and_retains_last_good(self):
        self.now = timestamp('2027-04-01T01:00:00+08:00')
        catalog = self.app.catalog
        self.assertEqual(update_bangumi_month(catalog), (2027, 4))
        catalog.background = lambda key, callback: callback() or True
        self.assertEqual(update_subject_details(catalog), 1)
        work_id = 'public:bangumi:202704'
        status, work, _ = self.request('GET', f'/api/catalog/work/{work_id}')
        self.assertEqual(status, 200)
        self.assertEqual(work['overviewZh'], '主角在小镇认识了新的朋友。')
        self.assertEqual(work['characters'][0]['id'], 20)
        self.assertEqual(work['characters'][0]['voice_actors'][0]['id'], 30)
        status, episodes, _ = self.request('GET', f'/api/catalog/work/{work_id}/episodes')
        self.assertEqual(status, 200)
        self.assertEqual(episodes['episodes'][0]['bangumi_episode_id'], 101)
        # The signed-in default is personal. A public refresh must not add a favourite.
        status, personal, _ = self.request('GET', '/api/calendar/month?month=2027-04')
        self.assertEqual(status, 200)
        self.assertEqual(personal['events'], [])
        status, calendar, _ = self.request('GET', '/api/calendar/month?month=2027-04&view=all')
        self.assertEqual(status, 200)
        self.assertTrue(any(event['work_id']==work_id and event['date']=='2027-04-02' for event in calendar['events']))

        self.provider.fail = True
        self.now += 86401
        self.assertEqual(update_bangumi_month(catalog), (2027, 4))
        row = self.store.one("SELECT * FROM catalog_sync WHERE key='bangumi:month:2027-04'")
        self.assertGreater(row['last_success'], 0)
        self.assertEqual(row['failures'], 1)
        self.assertGreater(row['next_due'], self.now)
        self.assertEqual(catalog.local_work(work_id)['title'], '季度作品')

    def test_conditional_feed_revalidation_and_invalid_payload_preserve_last_good_after_restart(self):
        data = [{'bgm_id': 10, 'tmdb_id': 'tv/77/season/2'}]
        calls = []

        class Origin:
            def open(self, request, **kwargs):
                calls.append(request.get_header('If-none-match'))
                if len(calls) == 1:return FeedReply(data)
                if len(calls) == 2:raise urllib.error.HTTPError(request.full_url, 304, 'Not Modified', {}, None)
                return FeedReply({'unexpected': 'schema'}, '"bad"')

        folder = self.config.data/'public-feeds'
        with patch('urllib.request.build_opener', return_value=Origin()):
            self.assertEqual(PublicFeeds(folder).load_extlinks(), data)
            self.assertEqual(PublicFeeds(folder).load_extlinks(), data)
            with self.assertRaises(ValueError):PublicFeeds(folder).load_extlinks()
        self.assertEqual(calls, [None, '"v1"', '"v1"'])
        self.assertEqual(PublicFeeds(folder).cached('bangumi-extlinks.json')[1], data)

    def test_unchanged_feeds_do_not_rewrite_catalogue_and_one_source_can_retry_independently(self):
        episode_payload = payload()
        subject_payload = {'schemaVersion':1, 'subjects':[{'bangumiId':22, 'targets':[{'type':'tv','id':77,'season':2}]}]}
        release = manifest(episode_payload)
        release['files']['subjects.json'] = {'sha256': hashlib.sha256(json.dumps(subject_payload).encode()).hexdigest()}
        datasets = {BANGUMI_DATA:{'items':[{'title':'Fixture', 'sites':[{'site':'bangumi','id':'22'}]}]},
                    FRIBB:[{'anilist_id': 88}], EXTLINKS:[{'bgm_id':22,'anilist_id':88}], MANIFEST:release}
        calls = []
        self.app.catalog.save_works([{'id':'fixture','title':'Fixture','provider_ids':{'bangumi':'22'}}])

        class Origin:
            def open(self, request, **kwargs):
                url = request.full_url
                validator = request.get_header('If-none-match')
                calls.append(url)
                if validator and url==EXTLINKS:raise urllib.error.HTTPError(url, 503, 'Unavailable', {}, None)
                if validator:raise urllib.error.HTTPError(url, 304, 'Not Modified', {}, None)
                data = datasets.get(url)
                if data is None:data = subject_payload if url.endswith('/subjects.json') else episode_payload
                return FeedReply(data)

        folder = self.config.data/'public-feeds'
        with patch('urllib.request.build_opener', return_value=Origin()):
            PublicFeeds(folder).refresh(self.app.catalog)
            initial = self.store.one("SELECT * FROM catalog_works WHERE id='fixture'")
            self.assertEqual(json.loads(initial['payload'])['provider_ids']['anilist'], '88')
            self.assertEqual(len(calls), 6)
            PublicFeeds(folder).refresh(self.app.catalog)
            self.assertEqual(len(calls), 6)
            self.now += 86401
            PublicFeeds(folder).refresh(self.app.catalog)
            self.assertEqual(calls[6:], [BANGUMI_DATA, FRIBB, EXTLINKS, MANIFEST])

        self.assertEqual(self.store.one("SELECT * FROM catalog_works WHERE id='fixture'"), initial)
        extlinks = self.store.one("SELECT * FROM catalog_sync WHERE key='feed:extlinker'")
        self.assertEqual(extlinks['failures'], 1)
        self.assertEqual(extlinks['next_due'], self.now+3600)
        self.assertLess(extlinks['last_success'], self.now)
        self.assertEqual(self.store.one("SELECT failures FROM catalog_sync WHERE key='feed:open-ani'")['failures'], 0)

    def test_partial_open_ani_release_retains_active_subjects_and_episodes_after_restart(self):
        releases = {}
        for commit, tmdb_id in (('a', 33), ('b', 44)):
            episodes = payload([{'type':'tv', 'id':tmdb_id, 'season':2, 'episode':7}])
            subjects = {'schemaVersion':1, 'subjects':[{'bangumiId':22,
                         'targets':[{'type':'tv', 'id':tmdb_id, 'season':2}]}]}
            release = manifest(episodes, commit)
            release['files']['subjects.json'] = {'sha256': hashlib.sha256(json.dumps(subjects).encode()).hexdigest()}
            releases[commit] = release, subjects, episodes
        datasets = {BANGUMI_DATA:{'items':[{'title':'Fixture', 'sites':[{'site':'bangumi', 'id':'22'}]}]},
                    FRIBB:[{'anilist_id':88}], EXTLINKS:[{'bgm_id':22, 'anilist_id':88}]}
        commit, fail_episodes = 'a', False
        calls = []

        class Origin:
            def open(self, request, **kwargs):
                url = request.full_url
                calls.append(url)
                release, subjects, episodes = releases[commit]
                if url == MANIFEST:return FeedReply(release)
                if url.endswith('/subjects.json'):return FeedReply(subjects)
                if url.endswith('/episodes.json'):
                    if fail_episodes:raise urllib.error.HTTPError(url, 503, 'Unavailable', {}, None)
                    return FeedReply(episodes)
                return FeedReply(datasets[url])

        folder = self.config.data/'public-feeds'
        work = {'id':'fixture', 'title':'Fixture', 'provider_ids':{'bangumi':'22'}}
        catalog = self.app.catalog
        catalog.save_works([work])

        def assert_release(source, expected_commit, tmdb_id):
            loaded = episode_mappings(self.store, '22')
            self.assertEqual(loaded['source_commit'], expected_commit * 40)
            self.assertEqual(loaded['episodes'][0]['targets'][0]['id'], tmdb_id)
            self.assertEqual(source._references.enrich(work)['tmdb_id'], tmdb_id)

        with patch('urllib.request.build_opener', return_value=Origin()):
            PublicFeeds(folder).refresh(catalog)
            assert_release(catalog, 'a', 33)
            # Older deployments have only the unversioned download files.
            (folder/f"mapping-manifest-{'a'*40}.json").unlink()
            (folder/f"mapping-subjects-{'a'*40}.json").unlink()
            self.now += 86401
            commit, fail_episodes = 'b', True
            PublicFeeds(folder).refresh(catalog)
            assert_release(catalog, 'a', 33)
            last_success = self.store.one("SELECT * FROM catalog_sync WHERE key='feed:open-ani'")
            self.assertEqual(last_success['failures'], 1)
            self.assertEqual(json.loads((folder/'mapping-manifest.json').read_bytes())['sourceCommit'], 'b'*40)
            self.assertEqual(json.loads((folder/'mapping-subjects.json').read_bytes()), releases['b'][1])

            restarted = Catalog(self.store, self.config, self.provider, clock=lambda: self.now)
            try:
                count_before_restart = len(calls)
                PublicFeeds(folder).refresh(restarted)
                assert_release(restarted, 'a', 33)
                self.assertEqual(len(calls), count_before_restart)
                self.now = last_success['next_due'] + 1
                fail_episodes = False
                PublicFeeds(folder).refresh(restarted)
                assert_release(restarted, 'b', 44)
                self.assertEqual(len(calls), count_before_restart + 2)
                self.assertEqual(self.store.one("SELECT failures FROM catalog_sync WHERE key='feed:open-ani'")['failures'], 0)
            finally:
                restarted.close()
