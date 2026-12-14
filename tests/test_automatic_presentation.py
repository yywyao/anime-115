import contextlib
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from mikan115.catalog import Catalog
from mikan115.catalog_background import ARTWORK_CURSOR, ARTWORK_JOB, update_exact_artwork
from mikan115.config import Config
from mikan115.errors import ProviderError
from mikan115.metadata import Metadata
from mikan115.store import Store
from mikan115 import tmdb_paths


class BangumiHTTP:
    def __init__(self):
        self.lookups=[]

    def json(self,method,url,**kwargs):
        self.lookups.append(url)
        tail=url.split('?',1)[0].rsplit('/',1)[1]
        if tail in {'characters','persons','relations','subjects'}:return []
        if tail=='episodes':return {'data':[]}
        ident=int(tail)
        return {'id':ident,'type':2,'summary':'主角在小镇认识了新的朋友。','images':{
            'large':f'https://lain.bgm.tv/pic/cover/l/00/12/{ident}_cover.jpg'}}


class AutomaticPresentation(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        root=Path(self.temp.name)
        (root/'seed').mkdir()
        self.store=Store(root/'state')
        self.http=BangumiHTTP()
        self.catalog=Catalog(self.store,Config(root=root,data=root/'state'),self.http)
        self.catalog.current=lambda:{'year':2026,'season':'秋'}
        def synchronous(key,callback):
            callback()
            return True
        self.catalog.background=synchronous
        self.new={
            'id':'next-season','title':'新番','provider_ids':{'bangumi':'200','tmdb':'77'},'year':2027,'release_season':'冬',
            'media_type':'series','tmdb_id':77,'tmdb_season':1,'tmdb_mapping':{'id':77,'type':'tv','season':1,'status':'linked'},
        }

    def tearDown(self):
        self.catalog.close()
        self.temp.cleanup()

    def test_next_quarter_warms_public_assets_before_the_first_detail_visit(self):
        old={**self.new,'id':'old-season','year':2017,'provider_ids':{'bangumi':'201'}}
        self.catalog.save_works([old,self.new])
        self.assertEqual(self.catalog.update_presentation_batch(limit=1),1)
        self.assertEqual(len(self.http.lookups),1)
        self.assertTrue(self.http.lookups[0].endswith('/200'))
        art=self.catalog.home_presentation(self.new)
        self.assertEqual(art['homePoster'],'https://lain.bgm.tv/pic/cover/l/00/12/200_cover.jpg')
        self.assertEqual(art['backdrop_candidates'],[])
        self.assertEqual(self.catalog.work('next-season')['overviewZh'],'主角在小镇认识了新的朋友。')
        self.assertEqual(sum(1 for url in self.http.lookups if url.endswith('/200')),1)

    def test_configured_tmdb_warms_all_exact_assets_without_opening_a_page(self):
        self.catalog.save_works([self.new])
        metadata=self.catalog.metadata
        metadata.status=lambda:{'tmdb_configured':True}
        metadata.title=lambda *_:{'overview_zh':'这是提供方的中文简介。'}
        metadata.artwork=lambda *_:{'backdrops':['https://image.tmdb.org/t/p/w1280/wide.jpg'],
                                     'logos':['https://image.tmdb.org/t/p/original/jp.png'],'logo_language':'ja'}
        metadata.poster=lambda *_:'https://image.tmdb.org/t/p/w500/vertical.jpg'
        self.assertEqual(self.catalog.update_presentation_batch(limit=1),1)
        self.assertEqual(self.catalog.update_presentation_batch(limit=1),0)
        self.assertEqual(self.catalog.home_presentation(self.new)['homePoster'],'https://image.tmdb.org/t/p/w500/vertical.jpg')
        work=self.catalog.work('next-season')
        self.assertEqual(work['overviewZh'],'这是提供方的中文简介。')
        self.assertEqual(work['detail_artwork']['logos'],['https://image.tmdb.org/t/p/original/jp.png'])

    def test_interactive_anilist_opt_in_does_not_authorize_background_collection(self):
        self.catalog.anilist_artwork=Mock(return_value={})
        rows=[{**self.new,'id':f'preview-{index}','year':year,'release_season':season,
               'provider_ids':{'anilist':str(100+index)}} for index,(year,season) in enumerate([
                   (2026,'秋'),(2026,'秋'),(2026,'秋'),(2027,'冬'),(2027,'冬'),(2027,'冬'),(2016,'秋')])]
        self.catalog.all_works=lambda:rows
        self.catalog.update_presentation_batch()
        self.catalog.anilist_artwork.assert_not_called()
        self.catalog.config=replace(self.catalog.config,anilist_catalog_enabled=True)
        self.catalog.update_presentation_batch()
        self.catalog.anilist_artwork.assert_not_called()

    def test_partial_anilist_refresh_failure_retains_both_previous_images_until_expiry(self):
        self.catalog.config=replace(self.catalog.config,anilist_catalog_enabled=True,external_episode_artwork_enabled=True)
        work={**self.new,'provider_ids':{'anilist':'100'}}
        key='anilist:artwork:100'
        previous={'anilist_id':'100','poster':'https://s4.anilist.co/file/anilistcdn/media/anime/cover/old.jpg',
                  'backdrop':'https://s4.anilist.co/file/anilistcdn/media/anime/banner/old.jpg'}
        self.store.cache_set(key,previous,-1)
        prior_expiry=self.store.one('SELECT expires_at FROM catalog_cache WHERE key=?',(key,))['expires_at']
        self.catalog.pending_refresh=lambda _key,callback,**_kwargs:callback()
        self.catalog.anilist_catalog.artwork=Mock(return_value={**previous,'backdrop':''})
        self.catalog.media_index.fetch=Mock(side_effect=ProviderError('NO_CANDIDATES','暂无候选'))
        self.assertEqual(self.catalog.anilist_artwork(work),previous)
        self.assertEqual(self.store.one('SELECT expires_at FROM catalog_cache WHERE key=?',(key,))['expires_at'],prior_expiry)
        self.assertEqual(self.store.cache_get(key+':retry')['code'],'NO_CANDIDATES')

    def test_legacy_empty_synopsis_and_empty_gallery_do_not_mask_verified_sources(self):
        self.catalog.metadata.status=lambda:{'tmdb_configured':True}
        root=self.catalog.config.root
        (root/'seed/tmdb-japanese-logos.json').write_text('{"tv:77":["/verified.png"]}',encoding='utf-8')
        with contextlib.closing(sqlite3.connect(self.catalog.seed)) as db:
            db.execute('CREATE TABLE provider_metadata(provider,external_id,payload)')
            payload={'tmdb_id':77,'media_type':'tv','number_of_seasons':1,
                     'backdrop_url':'https://image.tmdb.org/t/p/original/cached.jpg'}
            db.execute('INSERT INTO provider_metadata VALUES(?,?,?)',('TMDB','77',json.dumps(payload)))
            db.commit()
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'backdrops':[],'logos':[]},60)
        self.store.cache_set('bangumi:overview-zh:200','',86400)
        work=self.catalog.present_detail(self.new)
        self.assertEqual(work['overviewZh'],'主角在小镇认识了新的朋友。')
        self.assertEqual(work['detail_artwork']['backdrops'],[])
        self.assertIn('https://image.tmdb.org/t/p/w1280/cached.jpg',self.catalog.browse_backdrop_candidates(self.new))
        self.assertEqual(work['detail_artwork']['logos'],['https://image.tmdb.org/t/p/original/verified.png'])

    def test_backdrop_known_to_contain_text_is_not_restored(self):
        self.catalog.metadata.status=lambda:{'tmdb_configured':True}
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'backdrops':[],'logos':[],
            'excluded_backdrops':['https://image.tmdb.org/t/p/w1280/marked.jpg']},60)
        work={**self.new,'backdrop_url':'https://image.tmdb.org/t/p/original/marked.jpg'}
        self.assertEqual(self.catalog.detail_artwork(work)['detail_artwork']['backdrops'],[])

    @staticmethod
    def exact_season(season, *, with_bad_still=False):
        rows = [{'id': season * 100, 'season_number': season, 'episode_number': 1, 'still_path': f'/still-{season}.jpg'}]
        if with_bad_still:
            rows.append({'id': 399, 'season_number': season + 1, 'episode_number': 2, 'still_path': '/wrong.jpg'})
        return {'id': season * 1000, 'season_number': season, 'episodes': rows, 'images': {
            'id': season * 1000,
            'posters': [{'file_path': f'/poster-{season}.jpg', 'width': 500, 'height': 750, 'iso_639_1': None}],
            'backdrops': [{'file_path': f'/wide-{season}.jpg', 'width': 1280, 'height': 720, 'iso_639_1': None},
                          {'file_path': '/vertical.jpg', 'width': 500, 'height': 750}]}}

    def test_scheduled_paths_restart_preserves_cursor_and_season_identity(self):
        first = {**self.new, 'id': 'exact-a', 'tmdb_season': 2, 'tmdb_mapping': {**self.new['tmdb_mapping'], 'season': 2}}
        second = {**first, 'id': 'exact-b', 'tmdb_season': 3, 'provider_ids': {'bangumi': '201', 'tmdb': '77'},
                  'tmdb_mapping': {**first['tmdb_mapping'], 'season': 3}}
        self.catalog.save_works([second, first])
        with self.store.transaction() as db:
            db.execute('INSERT INTO users VALUES(1,?,?,0,0,0)', ('synthetic', 'unused'))
            db.execute('INSERT INTO favorites VALUES(?,?)', (1, first['id']))
        metadata = self.catalog.metadata
        metadata.call = Mock(side_effect=[self.exact_season(2, with_bad_still=True), self.exact_season(3)])
        update_exact_artwork(self.catalog)
        metadata.call.assert_not_called()
        metadata.status = lambda: {'tmdb_configured': True}
        update_exact_artwork(self.catalog)
        update_exact_artwork(self.catalog)
        self.assertEqual([call.args[0] for call in metadata.call.call_args_list], ['/tv/77/season/2'])
        scope = self.catalog.tmdb_scope(first)
        record = tmdb_paths.load(self.store, scope)
        self.assertEqual(list(tmdb_paths.episodes(record, scope)), [1])
        self.assertEqual(tmdb_paths.gallery(record, 'backdrop'), ['https://image.tmdb.org/t/p/w1280/wide-2.jpg'])
        self.assertEqual(tmdb_paths.load(self.store, self.catalog.tmdb_scope(second)), {})
        other = Catalog(Store(self.store.data), self.catalog.config, self.http, metadata=metadata,
                        clock=lambda: time.time() + 181)
        self.addCleanup(other.close)
        update_exact_artwork(other)
        self.assertEqual([call.args[0] for call in metadata.call.call_args_list], ['/tv/77/season/2', '/tv/77/season/3'])
        self.assertEqual(other.home_presentation(first, touch=False)['homePoster'],
                         'https://image.tmdb.org/t/p/w500/poster-2.jpg')
        self.assertEqual(other.home_presentation(second, touch=False)['homePoster'],
                         'https://image.tmdb.org/t/p/w500/poster-3.jpg')
        self.assertTrue(other.store.one('SELECT 1 FROM favorites WHERE user_id=1 AND work_id=?', (first['id'],)))

    def test_scheduled_artwork_rate_limit_keeps_good_rows_and_retries_same_scope(self):
        work = {**self.new, 'tmdb_season': 2, 'tmdb_mapping': {**self.new['tmdb_mapping'], 'season': 2}}
        self.catalog.save_works([work])
        self.store.set_setting('tmdb_credentials', self.store.encrypt('synthetic-credential'))
        metadata = self.catalog.metadata
        limited = ProviderError('UPSTREAM_HTTP_ERROR')
        limited.provider_status = 429
        limited.retry_after = '120'
        metadata.http.json = Mock(side_effect=limited)
        scope = self.catalog.tmdb_scope(work)
        existing = {'scope': list(scope), 'posters': [{'file_path': '/old.jpg', 'type': 'poster',
                    'source': 'TMDB official API', 'refreshed_at': time.time()}]}
        self.store.cache_set(tmdb_paths.cache_key(scope), existing, 3600)
        update_exact_artwork(self.catalog)
        self.assertIsNone(self.store.setting(ARTWORK_CURSOR))
        self.assertEqual(tmdb_paths.load(self.store, scope), existing)
        self.assertGreater(self.store.one('SELECT next_due FROM catalog_sync WHERE key=?', (ARTWORK_JOB,))['next_due'], time.time()+110)
        with self.assertRaisesRegex(ProviderError, 'TMDB 请求已延后'):
            Metadata(Store(self.store.data), http=metadata.http).call('/tv/77/season/3')
        metadata.http.json.assert_called_once()

    def test_scheduled_shared_cour_fetches_only_its_verified_episode_window(self):
        first = {**self.new, 'id': 'part-a', 'tmdb_mapping': {**self.new['tmdb_mapping'], 'episode_start': 1, 'episode_end': 1}}
        later = {**first, 'id': 'part-b', 'provider_ids': {'bangumi': '201', 'tmdb': '77'},
                 'tmdb_mapping': {**first['tmdb_mapping'], 'episode_start': 2, 'episode_end': 2}}
        self.catalog.save_works([first, later])
        result = self.exact_season(1)
        result['episodes'].append({'id': 102, 'season_number': 1, 'episode_number': 2, 'still_path': '/unrelated.jpg'})
        self.catalog.metadata.status = lambda: {'tmdb_configured': True}
        self.catalog.metadata.call = Mock(return_value=result)
        update_exact_artwork(self.catalog)
        scope = self.catalog.tmdb_scope(first)
        record = tmdb_paths.load(self.store, scope)
        self.assertFalse(tmdb_paths.gallery(record, 'poster') or tmdb_paths.gallery(record, 'backdrop'))
        self.assertEqual(list(tmdb_paths.episodes(record, scope)), [1])
        self.catalog.metadata.call.assert_called_once()

    def test_catalog_worker_invokes_both_jobs_without_a_page_visit(self):
        self.catalog.config = replace(self.catalog.config, catalog_auto_update=True)
        self.catalog.start_presentation_updates = Mock()
        self.catalog.update_next_quarter = Mock()
        self.catalog.complete_pending_details = Mock()
        self.catalog.bangumi_ranking.snapshot = Mock()
        self.catalog.metadata.status=lambda:{'tmdb_configured':True}
        exact, calendar = threading.Event(), threading.Event()
        with (patch('mikan115.calendar_archive.sync_archive'),
              patch('mikan115.catalog.update_missing_cover'),
              patch('mikan115.catalog.update_bangumi_month'), patch('mikan115.catalog.update_subject_details'),
              patch('mikan115.catalog.update_exact_artwork', side_effect=lambda _: exact.set()),
              patch('mikan115.catalog_sync.update_cross_references')):
            self.catalog.start_updates(calendar.set)
            self.assertTrue(exact.wait(3))
            self.assertTrue(calendar.wait(3))
            self.catalog.close()


class ChineseTranslations(unittest.TestCase):
    def test_traditional_chinese_is_used_when_simplified_chinese_is_missing(self):
        translations={'overview':'English description','translations':{'translations':[
            {'iso_639_1':'ja','iso_3166_1':'JP','data':{'overview':'日本語の紹介'}},
            {'iso_639_1':'zh','iso_3166_1':'TW','data':{'overview':'在未來的城鎮冒險。'}},
        ]}}
        self.assertEqual(Metadata.chinese_overview(translations),'在未来的城镇冒险。')
