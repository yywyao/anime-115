import json
import io
from PIL import Image
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from mikan115.catalog import Catalog
from mikan115.config import Config
from mikan115.errors import ProviderError
from mikan115.public_presentation import PublicOverview
from mikan115.store import Store
from mikan115 import tmdb_paths


class CandidateProjection(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        (self.root/'seed').mkdir()
        (self.root/'seed/tmdb-japanese-posters.json').write_text(json.dumps({'tv:77:2':'/japanese.jpg'}))
        self.store=Store(self.root/'state')
        self.store.set_setting('tmdb_credentials',self.store.encrypt('configured-test-fixture'))
        self.catalog=Catalog(self.store,Config(root=self.root,data=self.root/'state'))
        self.catalog.artwork_cache.candidate_url=lambda *args:''
        self.catalog.queue_episode_artwork=lambda *args:False
        self.work={'id':'second','title':'第二季','tmdb_id':77,'tmdb_season':2,
            'provider_ids':{'bangumi':'100'},'tmdb_mapping':{'status':'linked','type':'tv','id':77,'season':2}}

    def tearDown(self):
        self.catalog.close()
        self.temp.cleanup()

    def test_order_prefers_tmdb_textless_and_uses_bangumi_last(self):
        self.catalog.public_tmdb_data('tv','77')
        self.catalog._public_season_posters={'77:2':'/season.jpg'}
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'textless_posters':['/series-textless.jpg'],'ja_posters':['/series-ja.jpg']})
        self.store.cache_set('tmdb:v3:tv:77:2',{'season_artwork':{
            'textless_posters':['/textless.jpg'],'ja_posters':['/gallery-ja.jpg']}})
        cover='https://lain.bgm.tv/pic/cover/l/ab/cd/100.jpg'
        self.store.cache_set('bangumi:poster:100',cover,-1)
        value=self.catalog.home_presentation({**self.work,'mikan_poster_url':'https://mikanani.me/wrong.jpg',
                                              'poster_url':'https://image.tmdb.org/t/p/w500/series-ja.jpg'})
        self.assertEqual(value['poster_candidates'],[
            'https://image.tmdb.org/t/p/w500/textless.jpg',
            'https://image.tmdb.org/t/p/w500/japanese.jpg',
            'https://image.tmdb.org/t/p/w500/gallery-ja.jpg',
            'https://image.tmdb.org/t/p/w500/season.jpg',
            cover,
        ])

    def test_private_neutral_precedes_ordinary_and_rejects_format_or_season_conflict(self):
        scope=('tv','77',2,None)
        self.store.cache_set(tmdb_paths.cache_key(scope),{'scope':list(scope),
            'posters':[{'file_path':'/neutral.jpg','type':'poster','source':'TMDB official API',
                        'textless_candidate':True,'refreshed_at':time.time()}]})
        card=self.catalog.browse_presentations([self.work])[0]
        self.assertEqual([url.split('/')[-1] for url in card['poster_candidates']],['neutral.jpg','japanese.jpg'])
        self.assertFalse(card['textlessPosterState']['verified'])
        for override in ({'media_type':'movie'},{'tmdb_season':1}):
            self.assertEqual(self.catalog.home_presentation({**self.work,**override},touch=False)['poster_candidates'],[])

    def test_exact_anilist_fallback_is_after_all_eligible_tmdb_candidates(self):
        self.catalog.config.anilist_catalog_enabled=True
        work={**self.work,'provider_ids':{'bangumi':'100','anilist':'17'}}
        poster='https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/17.jpg'
        banner='https://s4.anilist.co/file/anilistcdn/media/anime/banner/17.jpg'
        self.store.cache_set('anilist:artwork:17',{'anilist_id':'17','poster':poster,'backdrop':banner})
        self.store.cache_set('tmdb:v3:tv:77:2',{'tmdb_id':77,'defaultSeason':2,'season_artwork':{
            'textless_posters':['/textless.jpg'],'ja_posters':['/japanese.jpg'],
            'backdrops':['/neutral.jpg'],'normal_backdrops':['/normal.jpg']}})
        value=self.catalog.home_presentation(work,touch=False)
        self.assertEqual(value['poster_candidates'][:3],[
            'https://image.tmdb.org/t/p/w500/textless.jpg',
            'https://image.tmdb.org/t/p/w500/japanese.jpg',poster])
        expected=['https://image.tmdb.org/t/p/w1280/neutral.jpg',
                  'https://image.tmdb.org/t/p/w1280/normal.jpg',banner]
        self.assertEqual(value['backdrop_candidates'],expected)
        self.assertEqual(value['textlessBackdropState']['candidate_sources'],{
            expected[0]:'TMDB_NEUTRAL_EXACT_SCOPE',
            expected[1]:'TMDB_EXACT_SCOPE',
            expected[2]:'ANILIST_BANNER_EXACT_SCOPE',
        })
        self.assertIn('https://image.tmdb.org/t/p/w1280/neutral.jpg',self.catalog.browse_backdrop_candidates(work))
        self.assertEqual(self.catalog.home_presentation({**work,'provider_ids':{'anilist':'18'}},touch=False)['poster_candidates'],value['poster_candidates'][:2])

    def test_no_key_uses_only_exact_anilist_banner_and_not_bangumi_or_wrong_tmdb_art(self):
        self.store.set_setting('tmdb_credentials','')
        self.catalog.config.anilist_catalog_enabled=True
        work={**self.work,'provider_ids':{'bangumi':'100','anilist':'17'}}
        self.store.cache_set('tmdb:v3:tv:77:2',{'season_artwork':{'textless_posters':['/wrong.jpg'],'backdrops':['/wrong-bg.jpg']}})
        b2='https://lain.bgm.tv/pic/cover/m/bg2.jpg'
        b1='https://lain.bgm.tv/pic/cover/m/bg1.jpg'
        a2='https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/17.jpg'
        banner='https://s4.anilist.co/file/anilistcdn/media/anime/banner/17.jpg'
        self.store.cache_set('anilist:artwork:17',{'anilist_id':'17','poster':a2,'backdrop':banner})
        self.store.cache_set('bangumi:poster:100',b2)
        work['bangumi_cover']={'subject_id':'99','urls':[b1]}
        with mock.patch.object(self.catalog.metadata,'artwork') as remote:
            art=self.catalog.home_presentation(work,touch=False)
            remote.assert_not_called()
        self.assertEqual(art['poster_candidates'],[a2,b2])
        self.assertEqual(art['backdrop_candidates'],[banner])
        self.assertEqual(art['textlessBackdropState']['candidate_sources'],
                         {banner:'ANILIST_BANNER_EXACT_SCOPE'})
        self.assertNotIn('https://image.tmdb.org/t/p/w1280/wrong-bg.jpg',
                         art['backdrop_candidates'])
        rows=[{'season_number':2,'episode_number':1,'still_url':'/wrong-still.jpg'}]
        self.assertEqual(self.catalog.episode_artwork_projection(work,rows)[0]['still_candidates'],[])
        related=self.catalog.detail_related([{'id':91,'name':'相关作品','poster_path':'/key-required.jpg'}],'relation')
        self.assertEqual(related[0]['poster_candidates'],[])

    def test_anilist_banner_requires_exact_cached_identity_and_banner_path(self):
        self.catalog.config.anilist_catalog_enabled=True
        work={**self.work,'provider_ids':{'bangumi':'100','anilist':'17'}}
        banner='https://s4.anilist.co/file/anilistcdn/media/anime/banner/18.jpg'
        self.assertEqual(self.catalog.anilist_backdrop_candidate(work,artwork={
            'anilist_id':'18','backdrop':banner}),'')
        cover='https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/17.jpg'
        self.assertEqual(self.catalog.anilist_backdrop_candidate(work,artwork={
            'anilist_id':'17','backdrop':cover}),'')

    def test_artwork_discovery_never_registers_anilist_banner(self):
        self.catalog.config.anilist_catalog_enabled=True
        banner='https://s4.anilist.co/file/anilistcdn/media/anime/banner/17.jpg'
        self.store.cache_set('anilist:artwork:17',
            {'anilist_id':'17','backdrop':banner})
        self.catalog.local_work=lambda _:{**self.work,
            'provider_ids':{'bangumi':'100','anilist':'17'}}
        with mock.patch.object(self.catalog.artwork_cache,'register_candidate') as register:
            self.assertEqual(
                self.catalog.discover_artwork_candidates('second','backdrop')['candidates'],[])
            register.assert_not_called()

    def test_failed_tmdb_refresh_keeps_prior_success_and_records_retry(self):
        scope=('tv','77',2,None)
        previous={'tmdb_id':77,'defaultSeason':2,'season_artwork':{'textless_posters':['/previous.jpg']}}
        self.store.cache_set('tmdb:v3:tv:77:2',previous,-1)
        self.catalog.metadata.title=lambda *args:(_ for _ in ()).throw(ProviderError('UPSTREAM_UNAVAILABLE','unavailable'))
        self.catalog.pending_refresh=lambda _,handler,**_options:handler() is None
        self.assertTrue(self.catalog.queue_tmdb_title(scope))
        self.assertEqual(self.store.cache_get('tmdb:v3:tv:77:2',stale=True),previous)
        self.assertEqual(self.store.cache_get('tmdb:v3:tv:77:2:retry')['code'],'UPSTREAM_UNAVAILABLE')
        self.assertFalse(self.catalog.queue_tmdb_title(scope))

    def test_exact_mapping_conflict_does_not_leak_tmdb_poster(self):
        value=self.catalog.home_presentation({**self.work,'tmdb_link_conflict':True,'poster_url':'https://image.tmdb.org/t/p/w500/wrong.jpg'})
        self.assertEqual(value['poster_candidates'],[])

    def test_native_bangumi_poster_survives_conflicting_tmdb_mapping(self):
        cover='https://lain.bgm.tv/pic/cover/m/right-season.jpg'
        self.store.cache_set('bangumi:poster:100',cover)
        work={**self.work,'id':'public:bangumi:100','tmdb_link_conflict':True,
              'poster_url':'https://image.tmdb.org/t/p/w500/wrong.jpg'}
        card=self.catalog.browse_presentations([work])[0]
        self.assertEqual(card['poster_candidates'],[cover])
        self.assertEqual(card['backdrop_candidates'],[])
        self.assertEqual(self.catalog.bangumi_poster_candidates({**work,'id':'public:bangumi:101'}),[])

    def test_verified_season_override_applies_to_search_without_borrowing_series_art(self):
        self.catalog.save_works([{**self.work,'title':'唯一的海岛动画','tmdb_season':1,
            'tmdb_mapping':{'status':'linked','type':'tv','id':77,'season':1}}])
        self.store.cache_set('tmdb:v3:tv:77:1',{'season_artwork':{'textless_posters':['/wrong-season.jpg']}})
        self.catalog.search('海岛动画')
        self.catalog.update_metadata_mapping('second',{'provider_ids':{'tmdb':'77'},
            'tmdb_mapping':{'type':'tv','id':77,'season':2}})
        self.store.cache_set('tmdb:v3:tv:77:2',{'season_artwork':{'textless_posters':['/exact-season.jpg']}})
        card=self.catalog.search('海岛动画')['results'][0]
        self.assertIn('https://image.tmdb.org/t/p/w500/exact-season.jpg',card['poster_candidates'])
        self.assertNotIn('https://image.tmdb.org/t/p/w500/wrong-season.jpg',card['poster_candidates'])
        self.assertEqual(self.catalog.tmdb_scope(self.catalog.seed_rows('WHERE id=?',('second',),1)[0]),('tv','77',2,None))

    def test_reaffirming_tmdb_season_preserves_a_verified_cour_window(self):
        self.catalog.config.catalog_auto_update=False
        part={**self.work,'tmdb_mapping':{**self.work['tmdb_mapping'],'episode_start':17,'episode_end':28}}
        self.catalog.save_works([part])
        existing={'provider_ids':{'tmdb':'77'},'tmdb_mapping':self.work['tmdb_mapping']}
        with self.store.transaction() as db:
            db.execute('INSERT INTO catalog_metadata_overrides(work_id,payload,updated_at) VALUES(?,?,?)',
                (part['id'],json.dumps(existing),0))
        self.assertEqual(self.catalog.tmdb_part_window(self.catalog.local_work(part['id']),'100'),(17,28))
        self.catalog.update_metadata_mapping(part['id'],{'provider_ids':{'tmdb':'77'},
            'tmdb_mapping':{'type':'tv','id':77,'season':2}})
        same=self.catalog.local_work(part['id'])
        self.assertEqual(self.catalog.tmdb_part_window(same,'100'),(17,28))
        self.assertEqual(self.catalog.metadata_override(part['id'])['tmdb_mapping']['episode_end'],28)
        self.store.cache_set('tmdb:v3:tv:77:2',{'season_artwork':{'backdrops':['/shared.jpg']}})
        self.assertEqual(self.catalog.home_presentation(same,touch=False)['backdrop_candidates'],[])
        self.catalog.update_metadata_mapping(part['id'],{'provider_ids':{'tmdb':'77'},
            'tmdb_mapping':{'type':'tv','id':77,'season':3}})
        self.assertIsNone(self.catalog.tmdb_part_window(self.catalog.local_work(part['id']),'100'))

    def test_override_keeps_legacy_cour_start_only_for_same_bangumi_subject(self):
        part={**self.work,'tmdb_mapping':{**self.work['tmdb_mapping'],'episode_start':17}}
        self.catalog.save_works([part])
        self.catalog.update_metadata_mapping(part['id'],{'provider_ids':{'tmdb':'77'},
            'tmdb_mapping':{'type':'tv','id':77,'season':2}})
        self.assertEqual(self.catalog.tmdb_part_start(self.catalog.local_work(part['id'])),17)
        self.catalog.update_metadata_mapping(part['id'],{'provider_ids':{'bangumi':'101'}})
        self.assertEqual(self.catalog.tmdb_part_start(self.catalog.local_work(part['id'])),0)
        self.assertNotIn('episode_start',self.catalog.metadata_override(part['id'])['tmdb_mapping'])

    def test_private_paths_complete_browse_candidates_without_replacing_or_mirroring_old_images(self):
        scope=('tv','77',2,None)
        now=time.time()
        def asset(path,kind):
            return {'file_path':path,'type':kind,'source':'TMDB official API','refreshed_at':now}
        self.store.cache_set(tmdb_paths.cache_key(scope),{'scope':list(scope),
            'posters':[asset('/saved.jpg','poster'),asset('https://example.org/external.jpg','poster')],
            'backdrops':[asset('/saved.jpg','backdrop'),asset('/landscape.jpg','backdrop'),
                         {**asset('/expired.jpg','backdrop'),'refreshed_at':now-tmdb_paths.MAX_AGE-1}]})
        with mock.patch.object(self.catalog.artwork_cache,'candidate_url',return_value='') as byte_cache:
            views=self.catalog.browse_presentations([self.work])
        self.assertEqual(views[0]['poster_candidates'],[
            'https://image.tmdb.org/t/p/w500/japanese.jpg','https://image.tmdb.org/t/p/w500/saved.jpg'])
        self.assertEqual(views[0]['backdrop_candidates'],[])
        self.assertNotIn('https://image.tmdb.org/t/p/w1280/landscape.jpg',[call.args[-1] for call in byte_cache.call_args_list])
        self.assertFalse(self.catalog.refresh_home_posters([self.work],2026,'秋'))
        self.store.set_setting('tmdb_credentials','')
        self.assertEqual(self.catalog.home_presentation(self.work)['backdrop_candidates'],[])

    def test_private_episode_paths_reject_another_season_id_and_split_window(self):
        scope=('tv','77',2,None)
        part={**self.work,'tmdb_mapping':{**self.work['tmdb_mapping'],'episode_start':29,'episode_end':30}}
        episodes=[{'tmdb_id':77,'season_number':season,'id':100+n,'episode_number':n,'still':{
            'file_path':f'/e{n}.jpg','type':'still','source':'TMDB official API','refreshed_at':time.time()}}
            for season,n in [(2,28),(2,29),(2,30),(1,31)]]
        self.store.cache_set(tmdb_paths.cache_key(scope),{'scope':list(scope),'episodes':episodes})
        items=[{'season_number':2,'episode_number':n} for n in [28,29,30,31]]
        items[2]['tmdb_episode_id']=999
        with mock.patch.object(self.catalog,'queue_episode_artwork') as queue:
            result=self.catalog.episode_artwork_projection(part,items)
            self.catalog.episode_artwork_projection(part,result)
            queue.assert_not_called()
        self.assertEqual([row['still_candidates'] for row in result],[[],['https://image.tmdb.org/t/p/w780/e29.jpg'],[],[]])
        self.assertEqual(self.catalog.home_presentation(part)['poster_candidates'],[])

    def test_private_still_can_join_the_local_bangumi_episode_by_exact_date(self):
        scope=('tv','77',2,None)
        self.store.cache_set(tmdb_paths.cache_key(scope),{'scope':list(scope),'episodes':[
            {'tmdb_id':77,'season_number':2,'id':101,'episode_number':1,'air_date':'2026-10-10',
             'still':{'file_path':'/dated.jpg','type':'still','source':'TMDB official API','refreshed_at':time.time()}}]})
        primary=self.catalog.private_tmdb_episode_rows(self.work,scope)
        matches=self.catalog._merge_episode_page(primary,[{'id':999,'episode_number':1,'air_date':'2026-10-10'}],2)
        row=self.catalog.episode_artwork_projection(self.work,self.catalog.detail_episodes(matches))[0]
        self.assertEqual(row['still_candidates'],['https://image.tmdb.org/t/p/w780/dated.jpg'])
        mismatch=self.catalog._merge_episode_page(primary,[{'id':999,'episode_number':1,'air_date':'2026-10-11'}],2)
        row=self.catalog.episode_artwork_projection(self.work,self.catalog.detail_episodes(mismatch))[0]
        self.assertEqual(row['still_candidates'],[])

    def test_shared_tmdb_season_does_not_leak_into_a_later_part(self):
        self.catalog.config.anilist_catalog_enabled=True
        work={**self.work,'format':'TV','provider_ids':{'bangumi':'100','anilist':'17'},
              'tmdb_mapping':{'status':'episode_scope','type':'tv','id':77,'season':2,'episode':29},
              'episodes':[{'season_number':2,'episode_number':i} for i in range(1,39)]}
        self.catalog.local_work=lambda _:work
        self.catalog.pending_refresh=lambda *_args,**_options:True
        self.catalog.public_overview.episode_total=lambda *_args,**_options:10
        self.store.cache_set('tmdb:v3:tv:77:2',{'season_artwork':{
            'textless_posters':['/wrong-part.jpg'],'backdrops':['/wrong-background.jpg']}})
        poster='https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/17.jpg'
        background='https://s4.anilist.co/file/anilistcdn/media/anime/banner/17.jpg'
        self.store.cache_set('anilist:artwork:17',{'anilist_id':'17','poster':poster,'backdrop':background})
        artwork=self.catalog.home_presentation(work)
        self.assertEqual(artwork['poster_candidates'],[poster])
        self.assertEqual(artwork['backdrop_candidates'],[background])
        self.assertEqual(artwork['textlessBackdropState']['candidate_sources'],
                         {background:'ANILIST_BANNER_EXACT_SCOPE'})
        self.assertNotIn('https://image.tmdb.org/t/p/w1280/wrong-background.jpg',
                         artwork['backdrop_candidates'])
        page=self.catalog.work_episodes('second')
        self.assertEqual(page['total'],10)
        self.assertEqual([row['episode_number'] for row in page['episodes']],list(range(29,39)))

    def test_local_cache_url_precedes_direct_fallback(self):
        self.catalog.artwork_cache.candidate_url=lambda *args:'/api/artwork/local'
        self.assertEqual(self.catalog.image_candidates('tv:77:s2','poster',['https://image.tmdb.org/t/p/w500/a.jpg']),
            ['/api/artwork/local','https://image.tmdb.org/t/p/w500/a.jpg'])
        raw='https://image.tmdb.org/t/p/w500/a.jpg'
        values,sources=self.catalog.image_candidates_with_sources(
            'tv:77:s2','poster',[raw],{raw:'TMDB_EXACT_SCOPE'})
        self.assertEqual(values,['/api/artwork/local',raw])
        self.assertEqual(sources,{'/api/artwork/local':'TMDB_EXACT_SCOPE',
                                   raw:'TMDB_EXACT_SCOPE'})

    def test_series_textless_candidates_precede_japanese_season_art(self):
        first={**self.work,'tmdb_season':1,'tmdb_mapping':{**self.work['tmdb_mapping'],'season':1}}
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'textless_posters':['/neutral.jpg'],'backdrops':['/neutral-bg.jpg']})
        self.store.cache_set('tmdb:v3:tv:77:1',{'tmdb_id':77,'defaultSeason':1,'known_seasons':[1],
            'season_artwork':{'ja_posters':['/ja.jpg'],'normal_backdrops':['/normal.jpg']}})
        value=self.catalog.home_presentation(first,touch=False)
        self.assertEqual(value['poster_candidates'][:2],['https://image.tmdb.org/t/p/w500/neutral.jpg','https://image.tmdb.org/t/p/w500/ja.jpg'])
        self.assertEqual(value['backdrop_candidates'],[
            'https://image.tmdb.org/t/p/w1280/neutral-bg.jpg',
            'https://image.tmdb.org/t/p/w1280/normal.jpg'])
        self.assertEqual(value['textlessBackdropState']['candidate_sources'],{
            'https://image.tmdb.org/t/p/w1280/neutral-bg.jpg':'TMDB_NEUTRAL_EXACT_SCOPE',
            'https://image.tmdb.org/t/p/w1280/normal.jpg':'TMDB_EXACT_SCOPE',
        })
        self.assertFalse(value['textlessBackdropState']['verified'])

    def test_unknown_season_count_does_not_assign_series_gallery_to_first_season(self):
        first={**self.work,'tmdb_season':1,'tmdb_mapping':{**self.work['tmdb_mapping'],'season':1}}
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'textless_posters':['/series.jpg'],'backdrops':['/series-bg.jpg']})
        self.store.cache_set('tmdb:v3:tv:77:1',{'season_artwork':{'ja_posters':['/season-one.jpg']}})
        art=self.catalog.home_presentation(first,touch=False)
        self.assertEqual(art['backdrop_candidates'],[])
        self.assertEqual(art['poster_candidates'],['https://image.tmdb.org/t/p/w500/season-one.jpg'])

    def test_single_episode_still_never_appears_as_a_work_backdrop(self):
        special={**self.work,'format':'SPECIAL','tmdb_mapping':{**self.work['tmdb_mapping'],
            'status':'episode_scope','episode':1}}
        self.store.cache_set('tmdb:v3:tv:77:2:1',{'tmdb_id':77,'defaultSeason':2,'backdrop_path':'/legacy-still.jpg'})
        self.assertEqual(self.catalog.home_presentation(special,touch=False)['backdrop_candidates'],[])
        self.assertEqual(self.catalog.browse_presentations([special])[0]['backdrop_candidates'],[])

    def test_surface_alias_matches_exact_season_but_split_cour_keeps_own_artwork(self):
        self.catalog.config.catalog_auto_update=False
        current=self.catalog.current()
        season={**self.work,'id':'public:bangumi:100','title':'海岛冒险','year':current['year'],
                'release_season':current['season']}
        alias={**season,'id':'mikan:1','canonical_id':season['id'],'mikan_id':'1'}
        split={**season,'id':'public:bangumi:101','title':'海岛冒险 后半部','provider_ids':{'bangumi':'101'},
               'tmdb_mapping':{**season['tmdb_mapping'],'episode_start':13,'episode_end':24}}
        self.catalog.save_works([alias,season,split])
        wide='https://image.tmdb.org/t/p/w1280/s2.jpg'
        cover='https://lain.bgm.tv/pic/cover/m/split.jpg'
        self.store.cache_set('bangumi:poster:101',cover)
        self.store.cache_set('tmdb:v3:tv:77:2',{'tmdb_id':77,'defaultSeason':2,
            'season_artwork':{'textless_posters':['/s2poster.jpg'],'backdrops':[wide]}})
        neutral=self.catalog.home_presentation(alias,touch=False)
        self.assertEqual(neutral['backdrop_candidates'],[wide])
        self.assertFalse(neutral['textlessBackdropState']['verified'])
        self.catalog.artwork_cache.get=lambda scope,kind,**kw: ({
            'cache_key':'backdrop:tv:77:s2','verified_textless':True,'source_url':wide}
            if scope=='tv:77:s2' and kind=='backdrop' else None)
        direct=self.catalog.browse_cards([alias['id'],split['id']])['works']
        landing=self.catalog.browse_season(current['year'],current['season'])['works']
        search=self.catalog.search('海岛冒险')['results']
        details=[self.catalog.work(item['id'],include_episodes=False) for item in (alias,split)]
        for cards in (direct,landing,search,details):
            with self.subTest(ids=[card['id'] for card in cards]):
                exact=next(card for card in cards if card['id'] in {alias['id'],season['id']})
                later=next(card for card in cards if card['id']==split['id'])
                self.assertEqual(exact['backdrop_candidates'],['/api/artwork/backdrop%3Atv%3A77%3As2'])
                self.assertEqual(later['poster_candidates'],[cover])
                self.assertEqual(later['backdrop_candidates'],[])

    def test_future_episode_uses_only_same_season_background_without_becoming_a_still(self):
        self.catalog.clock=lambda:1735689600  # 2025-01-01 UTC
        self.catalog.public_tmdb_data('tv','77')
        self.catalog._public_tmdb={('tv','77'):{'number_of_seasons':2,'backdrop_path':'/series.jpg',
            'seasons':[{'season_number':1,'backdrop_path':'/wrong-season.jpg'}]}}
        self.store.cache_set('tmdb:v3:tv:77:2',{'tmdb_id':77,'defaultSeason':2,
            'season_artwork':{'backdrops':['/season-two.jpg']}})
        rows=[{'season_number':2,'episode_number':1,'air_date':'2025-01-02'},
              {'season_number':2,'episode_number':2,'air_date':'2024-12-31'},
              {'season_number':2,'episode_number':3,'air_date':''},
              {'season_number':1,'episode_number':1,'air_date':'2025-01-02'}]
        self.assertEqual(self.catalog.episode_artwork_projection(self.work,rows)[0]['still_candidates'],[])
        self.catalog.artwork_cache.get=lambda scope,kind,**kw: ({
            'cache_key':'backdrop:tv:77:s2','verified_textless':True,
            'source_url':'https://image.tmdb.org/t/p/w1280/season-two.jpg'}
            if scope=='tv:77:s2' and kind=='backdrop' else None)
        values=self.catalog.episode_artwork_projection(self.work,rows)
        self.assertEqual(values[0]['still_candidates'],['/api/artwork/backdrop%3Atv%3A77%3As2'])
        self.assertEqual(values[0]['still_state'],'SEASON_PREVIEW')
        self.assertFalse(values[0]['still_is_episode'])
        self.assertFalse(values[0]['still_cached'])
        self.assertTrue(all(not row['still_candidates'] for row in values[1:]))
        self.assertIsNone(self.catalog.artwork_cache.get('tv:77:s2:e1','episode'))
        with mock.patch.object(self.catalog,'queue_episode_artwork') as queue:
            repeated=self.catalog.episode_artwork_projection(self.work,values)
            queue.assert_not_called()
        self.assertEqual(repeated[0]['still_state'],'SEASON_PREVIEW')
        self.assertEqual(repeated[0]['still_candidates'],values[0]['still_candidates'])

    def test_future_episode_rejects_unscoped_or_mismatched_backgrounds(self):
        self.catalog.clock=lambda:1735689600
        self.catalog.public_tmdb_data('tv','77')
        self.catalog._public_tmdb={('tv','77'):{'number_of_seasons':2,'backdrop_path':'/unscoped.jpg'}}
        row={'season_number':2,'episode_number':1,'air_date':'2025-01-02'}
        self.assertEqual(self.catalog.episode_artwork_projection(self.work,[row])[0]['still_candidates'],[])
        self.store.cache_set('tmdb:v3:tv:77:2',{'tmdb_id':88,'defaultSeason':2,'backdrop_path':'/wrong.jpg'})
        self.assertEqual(self.catalog.episode_artwork_projection(self.work,[row])[0]['still_candidates'],[])

    def test_enabling_anilist_does_not_implicitly_enable_media_index(self):
        self.catalog.config.anilist_catalog_enabled=True
        self.catalog.anilist_catalog.artwork=lambda _:{'anilist_id':'17','poster':'','backdrop':''}
        self.catalog.pending_refresh=lambda _,handler,**options:handler() is None
        with mock.patch.object(self.catalog.media_index,'fetch') as fetch:
            self.catalog.anilist_artwork({**self.work,'provider_ids':{'anilist':'17'}})
            fetch.assert_not_called()

    def test_split_cour_rejects_outside_raw_still_and_long_numbers_are_not_truncated(self):
        part={**self.work,'tmdb_mapping':{**self.work['tmdb_mapping'],'episode_start':29,'episode_end':38}}
        items=[{'season_number':2,'episode_number':n,'still_url':f'/episode{n}.jpg'} for n in [28,29,38,39,1101]]
        projected=self.catalog.episode_artwork_projection(part,items)
        self.assertEqual([bool(row['still_candidates']) for row in projected],[False,True,True,False,False])
        long=self.catalog.episode_artwork_projection(self.work,items[-1:])[0]
        self.assertTrue(long['still_url'].endswith('/episode1101.jpg'))

    def test_wrong_season_and_provider_stills_are_cleared(self):
        rows=[{'season_number':1,'episode_number':1,'still_url':'https://image.tmdb.org/t/p/w780/wrong.jpg'},
              {'season_number':2,'episode_number':1,'tmdb_id':88,'still_url':'https://image.tmdb.org/t/p/w780/wrong.jpg'}]
        values=self.catalog.episode_artwork_projection(self.work,rows)
        self.assertTrue(all(row['still_candidates']==[] and row['still_url']=='' for row in values))

    def test_third_party_episode_artwork_requires_an_explicit_opt_in(self):
        work={**self.work,'provider_ids':{'anilist':'17'}}
        external_url='https://artworks.thetvdb.com/banners/episodes/12/still.jpg'
        rows=[{'season_number':2,'episode_number':1,'still_source':'anizip',
               'still_anilist_id':'17','still_url':external_url}]
        self.assertEqual(self.catalog.episode_artwork_projection(work,rows)[0]['still_candidates'],[])
        self.catalog.config.external_episode_artwork_enabled=True
        self.assertEqual(self.catalog.episode_artwork_projection(work,rows)[0]['still_candidates'],[external_url])

    def test_open_ani_split_season_mapping_persists_and_keeps_still(self):
        mapping={'bangumi_episode_id':'200','bangumi_episode_number':13,'tmdb_id':'77',
                 'tmdb_season_number':3,'tmdb_episode_number':1,'source':'open-ani'}
        self.catalog.save_indexed_episode_mappings('second','100',[mapping])
        saved=self.store.one('SELECT * FROM episode_mappings WHERE work_id=?',('second',))
        self.assertEqual((saved['bangumi_subject_id'],saved['tmdb_season_number'],saved['tmdb_episode_number']),('100',3,1))
        rows=self.catalog._merge_episode_page([{'season_number':3,'episode_number':1,'tmdb_id':'77',
            'still_url':'https://image.tmdb.org/t/p/w780/exact.jpg'}],[{'id':200,'episode_number':13}],2,[mapping])
        projected=self.catalog.episode_artwork_projection(self.work,self.catalog.detail_episodes(rows))
        self.assertEqual(projected[0]['bangumi_episode_id'],200)
        self.assertEqual(projected[0]['still_candidates'],['https://image.tmdb.org/t/p/w780/exact.jpg'])

    def test_bangumi_episode_identity_survives_public_projection(self):
        row=PublicOverview.episode_rows([{'id':200,'sort':13,'type':0}])[0]
        self.assertEqual((row['bangumi_episode_id'],row['bangumi_episode_number']),(200,13))

    def test_single_season_backdrop_chain_keeps_exact_and_series_images(self):
        self.catalog.public_tmdb_data('tv','77')
        self.catalog._public_tmdb={('tv','77'):{'number_of_seasons':1,'backdrop_url':'/series.jpg'}}
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'backdrops':['/series-gallery.jpg'],'normal_backdrops':['/normal.jpg']})
        first={**self.work,'tmdb_season':1,'tmdb_mapping':{**self.work['tmdb_mapping'],'season':1},
               'backdrop_url':'/series.jpg','detail_artwork':{'backdrops':['/exact-a.jpg','/exact-b.jpg']}}
        result=self.catalog.browse_backdrop_candidates(first)
        self.assertEqual(result,[
            'https://image.tmdb.org/t/p/w1280/series-gallery.jpg',
            'https://image.tmdb.org/t/p/w1280/series.jpg',
            'https://image.tmdb.org/t/p/w1280/exact-a.jpg',
            'https://image.tmdb.org/t/p/w1280/exact-b.jpg',
            'https://image.tmdb.org/t/p/w1280/normal.jpg',
        ])
        self.assertEqual(self.catalog.browse_backdrop_candidates({**first,'tmdb_link_conflict':True}),[])

    def test_multi_season_backdrop_uses_only_exact_art_for_the_sequel(self):
        self.catalog.public_tmdb_data('tv','77')
        self.catalog._public_tmdb={('tv','77'):{'number_of_seasons':2,'backdrop_path':'/series.jpg',
            'seasons':[{'season_number':1,'backdrop_path':'/season-one.jpg'},
                       {'season_number':2,'backdrop_path':'/season-two.jpg'}]}}
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'backdrops':['/series-gallery.jpg'],'normal_backdrops':['/normal.jpg']})
        self.store.cache_set('tmdb:v3:tv:77:1',{'season_artwork':{'backdrops':['/one-gallery.jpg']}})
        self.store.cache_set('tmdb:v3:tv:77:2',{'season_artwork':{'backdrops':['/two-gallery.jpg']}})
        work={**self.work,'backdrop_url':'/series.jpg','detail_artwork':{'backdrops':['/series-gallery.jpg']}}
        expected_two=['https://image.tmdb.org/t/p/w1280/two-gallery.jpg',
                      'https://image.tmdb.org/t/p/w1280/season-two.jpg']
        self.assertEqual(self.catalog.browse_backdrop_candidates(work),expected_two)
        self.assertEqual(self.catalog.detail_artwork(work)['detail_artwork']['backdrops'],[])
        first={**work,'tmdb_season':1,'tmdb_mapping':{**work['tmdb_mapping'],'season':1}}
        expected_one=['https://image.tmdb.org/t/p/w1280/one-gallery.jpg',
                      'https://image.tmdb.org/t/p/w1280/season-one.jpg']
        self.assertEqual(self.catalog.browse_backdrop_candidates(first),expected_one)
        self.assertNotIn('https://image.tmdb.org/t/p/w1280/one-gallery.jpg',expected_two)
        self.assertNotIn('https://image.tmdb.org/t/p/w1280/two-gallery.jpg',expected_one)
        self.assertNotIn('https://image.tmdb.org/t/p/w1280/season-one.jpg',expected_two)
        self.assertNotIn('https://image.tmdb.org/t/p/w1280/season-two.jpg',expected_one)
        unlinked={**work,'tmdb_mapping':{**work['tmdb_mapping'],'status':'multiple_works'}}
        self.assertEqual(self.catalog.browse_backdrop_candidates(unlinked),[])
        special={**work,'tmdb_mapping':{**work['tmdb_mapping'],'status':'episode_scope','episode':1}}
        self.assertEqual(self.catalog.browse_backdrop_candidates(special),[])
        self.assertEqual(self.catalog.home_presentation(special)['poster_candidates'],[])

    def test_legacy_review_of_series_art_does_not_apply_to_sequel(self):
        self.catalog.public_tmdb_data('tv','77')
        self.catalog._public_tmdb={('tv','77'):{'poster_path':'/first.jpg'}}
        previous={'cache_key':'poster:tv:77:s2','verified_textless':True,
                  'source_url':'https://image.tmdb.org/t/p/original/first.jpg'}
        with mock.patch.object(self.catalog.artwork_cache,'get',return_value=previous):
            value=self.catalog.textless_artwork(self.work,'poster')
        self.assertFalse(value['verified'])
        self.assertEqual(value['url'],'')

    def test_public_subject_refresh_shares_one_slot(self):
        self.catalog.public_overview.should_refresh=lambda *args,**kwargs:True
        with mock.patch.object(self.catalog,'pending_refresh',return_value=True) as pending:
            self.catalog.queue_public_presentation('100',need_overview=True,need_poster=False)
            self.catalog.queue_public_detail('100')
        self.assertEqual([entry.args[0] for entry in pending.call_args_list],
                         ['bangumi:subject:100','bangumi:subject:100'])

    def test_public_subject_waits_in_backlog_and_runs_once(self):
        release=threading.Event()
        finished=threading.Event()
        try:
            for index in range(4):
                self.assertTrue(self.catalog.background('busy:'+str(index),lambda:release.wait(3)))
            self.catalog.public_overview.refresh_detail=lambda _:finished.set()
            self.assertTrue(self.catalog.queue_public_detail('100'))
            self.assertTrue(self.catalog.queue_public_detail('100'))
            self.assertEqual(list(self.catalog._subject_backlog),['bangumi:subject:100'])
            self.assertFalse(finished.is_set())
        finally:
            release.set()
        self.assertTrue(finished.wait(3))
        self.assertFalse(self.catalog._subject_backlog)

    def test_mismatched_persisted_season_metadata_cannot_supply_artwork(self):
        self.store.cache_set('tmdb:v3:tv:77:2',{'tmdb_id':77,'defaultSeason':1,
            'poster_url':'/wrong-poster.jpg','backdrop_url':'/wrong-backdrop.jpg'},60)
        self.assertNotIn('https://image.tmdb.org/t/p/w500/wrong-poster.jpg',
                         self.catalog.home_presentation(self.work)['poster_candidates'])
        self.assertEqual(self.catalog.browse_backdrop_candidates(self.work),[])

    def test_admin_cannot_discover_a_backdrop_from_an_unscoped_work_field(self):
        self.catalog.local_work=lambda _:{**self.work,'backdrop_url':'/unscoped.jpg'}
        self.assertEqual(self.catalog.discover_artwork_candidates('second','backdrop')['candidates'],[])

    def test_absent_stills_do_not_keep_refetching_a_fresh_season(self):
        scope=('tv','77',2,None)
        key='tmdb:v3:tv:77:2'
        self.store.cache_set(key,{'episodes':[{'episode_number':1}]})
        calls=[]
        def refresh(*args):
            calls.append(args)
            return {'episodes':[{'episode_number':1}],'season_artwork':{}}
        self.catalog.metadata.title=refresh
        self.catalog.pending_refresh=lambda _,handler,**_options:handler() is None
        self.assertTrue(self.catalog.queue_tmdb_title(scope))
        self.assertFalse(self.catalog.queue_tmdb_title(scope))
        self.assertEqual(calls,[('tv','77',2)])

    def test_episode_artwork_queue_respects_persisted_retry_after_catalog_restart(self):
        from email.message import Message

        class Response:
            def __init__(self):
                self.headers=Message();self.headers['Content-Type']='image/png'
            def __enter__(self):return self
            def __exit__(self,*_):return False
            def read(self,limit=-1):
                output=io.BytesIO();Image.new('RGB',(2,2)).save(output,format='PNG')
                return output.getvalue()[:limit]

        class HTTP:
            def __init__(self,fail):self.fail=fail;self.calls=0
            def open(self,*args,**kwargs):
                self.calls+=1
                if self.fail:raise ProviderError('UPSTREAM_UNAVAILABLE','暂时不可用')
                return Response()

        scope=('tv','77',2,1)
        source='https://image.tmdb.org/t/p/w780/still.jpg'
        http=HTTP(True)
        self.catalog.artwork_cache.http=http
        with self.assertRaises(ProviderError):
            self.catalog.artwork_cache.put('tv:77:s2:e1','episode',source)
        key='episode:tv:77:s2:e1'
        failure=self.store.one('SELECT next_retry FROM artwork_cache WHERE cache_key=?',(key,))
        self.assertIsNotNone(failure)
        self.assertEqual(http.calls,1)

        self.catalog.close()
        self.catalog=Catalog(self.store,Config(root=self.root,data=self.root/'state'),http=http)
        self.catalog.pending_refresh=lambda _key,handler,**_options:handler()
        self.assertFalse(self.catalog.queue_episode_artwork(scope,source))
        self.assertEqual(http.calls,1)

        http.fail=False
        with mock.patch('mikan115.artwork_cache.time.time',return_value=failure['next_retry']+1):
            self.assertTrue(self.catalog.queue_episode_artwork(scope,source))
        self.assertEqual(http.calls,2)
        self.assertTrue(self.catalog.artwork_cache.get('tv:77:s2:e1','episode'))

    def test_episode_page_exposes_missing_rows_and_stays_within_known_total(self):
        self.catalog.local_work=lambda _ : {**self.work,'episodes':[{'episode_number':1,'season_number':2}]}
        self.catalog.public_overview.should_fetch_episode_page=lambda *args,**kwargs:False
        self.store.cache_set('bangumi:episodes-total:v1:100',3)
        missing=self.catalog.work_episodes('second',page=2,page_size=2)
        self.assertEqual((missing['total'],missing['episodes'],missing['incomplete']),(3,[],True))

        episodes=[{'id':100+number,'episode_number':number} for number in range(1,5)]
        self.store.cache_set('bangumi:episodes:100:0:4',{'id':'100','total':4,'episodes':episodes})
        page=self.catalog.work_episodes('second',page=1,page_size=4)
        self.assertEqual([row['episode_number'] for row in page['episodes']],[1,2,3])
        self.assertEqual((page['total'],page['has_more'],page['incomplete']),(3,False,False))

    def test_public_overview_fetch_does_not_poison_detail_fetched(self):
        class HTTP:
            def __init__(self):self.calls=[]
            def json(self,method,url,**kwargs):
                self.calls.append(url)
                if url.endswith('/subjects/100'):
                    return {'id':100,'type':2,'summary':'测试简介','eps':12,'images':{'large':'https://lain.bgm.tv/pic/cover/l/ab/cd/100.jpg'}}
                if url.endswith('/subjects/100/characters'):
                    return [{'id':9,'name':'主角','relation':'主角','images':{'large':'https://lain.bgm.tv/pic/crt/l/ab/cd/9.jpg'},
                             'actors':[{'id':10,'name':'声优','images':{'large':'https://lain.bgm.tv/pic/crt/l/ab/cd/10.jpg'}}]}]
                if url.endswith('/subjects/100/subjects'):return []
                return {'data':[{'id':200,'sort':1,'type':0}]}
        http=HTTP()
        overview=PublicOverview(self.store,http)
        overview.refresh('100',need_overview=True,need_poster=True)
        self.assertTrue(overview.should_refresh_detail('100'))
        detail=overview.refresh_detail('100')
        self.assertTrue(detail['detail_fetched'])
        self.assertEqual(detail['eps_count'],12)
        self.assertEqual(len(detail['characters']),1)

    def test_tv_series_with_legacy_episode_scope_keeps_full_season_artwork(self):
        self.catalog.public_tmdb_data('tv','77')
        self.catalog._public_tmdb={('tv','77'):{'number_of_seasons':1}}
        self.catalog._public_season_posters={'77:1':'/s1.jpg'}
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'backdrops':['/bg.jpg']})
        tv_work={'id':'tv-1','title':'测试新番','format':'TV','tmdb_id':77,'tmdb_season':1,
                 'provider_ids':{'bangumi':'100'},
                 'tmdb_mapping':{'status':'episode_scope','type':'tv','id':77,'season':1,'episode':1}}
        self.assertEqual(self.catalog.tmdb_scope(tv_work),('tv','77',1,None))
        unverified=self.catalog.home_presentation(tv_work)
        self.assertIn('https://image.tmdb.org/t/p/w500/s1.jpg',unverified['poster_candidates'])
        self.assertEqual(unverified['backdrop_candidates'],[])
        self.store.cache_set('tmdb:v3:tv:77:1',{'tmdb_id':77,'defaultSeason':1,'known_seasons':[1],
            'season_episode_count':12})
        tv_work['bangumi_episode_count']=12
        pres=self.catalog.home_presentation(tv_work)
        self.assertIn('https://image.tmdb.org/t/p/w500/s1.jpg',pres['poster_candidates'])
        self.assertIn('https://image.tmdb.org/t/p/w1280/bg.jpg',self.catalog.browse_backdrop_candidates(tv_work))
        self.assertEqual(pres['backdrop_candidates'],
                         ['https://image.tmdb.org/t/p/w1280/bg.jpg'])
        self.assertEqual(pres['textlessBackdropState']['candidate_sources'],{
            'https://image.tmdb.org/t/p/w1280/bg.jpg':'TMDB_EXACT_SCOPE'})

    def test_numeric_actor_image_revision_is_normalized_but_private_queries_rejected(self):
        url='https://lain.bgm.tv/pic/crt/l/ab/cd/10_prsn.jpg'
        self.assertEqual(PublicOverview.image_url(url+'?r=1637964101'),url)
        self.assertEqual(PublicOverview.image_url(url+'?token=private'),'')

    def test_voice_actor_is_filtered_to_exact_subject(self):
        class HTTP:
            def json(self,method,url,**kwargs):
                if url.endswith('/subjects/100'):
                    return {'id':100,'type':2,'characters':[{'id':9,'name':'角色'}],'relations':[{'id':101}],
                            'episodes':[{'id':200,'sort':1,'type':0}]}
                if url.endswith('/characters/9/persons'):
                    return [{'id':10,'name':'正确配音','subject_id':100},{'id':11,'name':'别季配音','subject_id':101}]
                raise AssertionError(url)
        result=PublicOverview(self.store,HTTP()).fetch_detail('100')
        self.assertEqual([row['id'] for row in result['characters'][0]['actors']],[10])

    def test_detail_related_bangumi_does_not_leak_bangumi_cover_when_unmatched(self):
        rows=[{'id':999,'name_cn':'纯Bangumi关联','relation':'续集',
               'images':{'large':'https://lain.bgm.tv/pic/cover/l/aa/bb/999.jpg'}}]
        related=self.catalog.detail_related(rows,'relation',namespace='bangumi')
        self.assertEqual(len(related),1)
        self.assertEqual(related[0]['poster_url'],'')
        self.assertEqual(related[0]['poster_candidates'],[])

    def test_select_artwork_only_accepts_neutral_portrait_candidates(self):
        from mikan115.metadata import Metadata
        art=Metadata.select_artwork({
            'posters':[
                {'file_path':'/en.jpg','width':500,'height':750,'iso_639_1':'en','vote_average':9},
                {'file_path':'/blank.jpg','width':500,'height':750,'iso_639_1':None,'vote_average':5},
                {'file_path':'/jp.jpg','width':500,'height':750,'iso_639_1':'ja','vote_average':6},
                {'file_path':'/wide.jpg','width':1280,'height':720,'iso_639_1':None,'vote_average':8},
            ],
            'backdrops':[],'logos':[],
        })
        self.assertEqual(art['textless_posters'],['https://image.tmdb.org/t/p/w500/blank.jpg'])
        self.assertEqual(art['ja_posters'],[])

    def test_artwork_cache_index_stays_consistent_after_store_and_clear(self):
        from mikan115.artwork_cache import ArtworkCache
        class StubHTTP:
            def open(self,method,url,headers=None):
                class Resp:
                    def __enter__(self):return self
                    def __exit__(self,*a):return False
                    class headers:
                        @staticmethod
                        def get_content_type():return 'image/png'
                    def read(self,n):
                        output=io.BytesIO();Image.new('RGB',(2,2)).save(output,format='PNG')
                        return output.getvalue()[:n]
                return Resp()
        cache=ArtworkCache(self.store,root=self.root/'art',http=StubHTTP(),max_bytes=1024*1024)
        try:
            cache.store_candidate('tv:77:s2','poster','https://image.tmdb.org/t/p/w500/clean.jpg')
            url=cache.candidate_url('tv:77:s2','poster','https://image.tmdb.org/t/p/w500/clean.jpg')
            self.assertTrue(url.startswith('/api/artwork/'))
            cache.clear('poster')
            self.assertEqual(cache.candidate_url('tv:77:s2','poster','https://image.tmdb.org/t/p/w500/clean.jpg'),'')
        finally:
            cache.close()


if __name__=='__main__':unittest.main()
