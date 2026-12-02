import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock

from mikan115.catalog import Catalog
from mikan115.config import Config
from mikan115.errors import ProviderError
from mikan115.public_presentation import PublicOverview
from mikan115.store import Store


class CandidateProjection(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        (self.root/'seed').mkdir()
        (self.root/'seed/tmdb-japanese-posters.json').write_text(json.dumps({'tv:77:2':'/japanese.jpg'}))
        self.store=Store(self.root/'state')
        self.catalog=Catalog(self.store,Config(root=self.root,data=self.root/'state'))
        self.catalog.artwork_cache.candidate_url=lambda *args:''
        self.catalog.queue_episode_artwork=lambda *args:False
        self.work={'id':'second','title':'第二季','tmdb_id':77,'tmdb_season':2,
            'provider_ids':{'bangumi':'100'},'tmdb_mapping':{'status':'linked','type':'tv','id':77,'season':2}}

    def tearDown(self):
        self.catalog.close()
        self.temp.cleanup()

    def test_order_prefers_tmdb_textless_then_japanese_then_season_without_bangumi_or_mikan(self):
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
        ])
        self.assertNotIn(cover,value['poster_candidates'])

    def test_exact_mapping_conflict_does_not_leak_tmdb_poster(self):
        value=self.catalog.home_presentation({**self.work,'tmdb_link_conflict':True,'poster_url':'https://image.tmdb.org/t/p/w500/wrong.jpg'})
        self.assertEqual(value['poster_candidates'],[])

    def test_local_cache_url_precedes_direct_fallback(self):
        self.catalog.artwork_cache.candidate_url=lambda *args:'/api/artwork/local'
        self.assertEqual(self.catalog.image_candidates('tv:77:s2','poster',['https://image.tmdb.org/t/p/w500/a.jpg']),
            ['/api/artwork/local','https://image.tmdb.org/t/p/w500/a.jpg'])

    def test_wrong_season_and_provider_stills_are_cleared(self):
        rows=[{'season_number':1,'episode_number':1,'still_url':'https://image.tmdb.org/t/p/w780/wrong.jpg'},
              {'season_number':2,'episode_number':1,'tmdb_id':88,'still_url':'https://image.tmdb.org/t/p/w780/wrong.jpg'}]
        values=self.catalog.episode_artwork_projection(self.work,rows)
        self.assertTrue(all(row['still_candidates']==[] and row['still_url']=='' for row in values))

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
        self.assertEqual(self.catalog.detail_artwork(work)['detail_artwork']['backdrops'],expected_two)
        first={**work,'tmdb_season':1,'tmdb_mapping':{**work['tmdb_mapping'],'season':1}}
        expected_one=['https://image.tmdb.org/t/p/w1280/one-gallery.jpg',
                      'https://image.tmdb.org/t/p/w1280/season-one.jpg',
                      'https://image.tmdb.org/t/p/w1280/series-gallery.jpg',
                      'https://image.tmdb.org/t/p/w1280/normal.jpg',
                      'https://image.tmdb.org/t/p/w1280/series.jpg']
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
        self.catalog.pending_refresh=lambda _,handler:handler() is None
        self.assertTrue(self.catalog.queue_tmdb_title(scope))
        self.assertFalse(self.catalog.queue_tmdb_title(scope))
        self.assertEqual(calls,[('tv','77',2)])

    def test_episode_artwork_queue_respects_persisted_retry_after_catalog_restart(self):
        from email.message import Message

        class Response:
            def __init__(self):
                self.headers=Message();self.headers['Content-Type']='image/jpeg'
            def __enter__(self):return self
            def __exit__(self,*_):return False
            def read(self,limit=-1):return (b'\xff\xd8\xff'+b'still')[:limit]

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
        self.catalog.pending_refresh=lambda _key,handler:handler()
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
        pres=self.catalog.home_presentation(tv_work)
        self.assertIn('https://image.tmdb.org/t/p/w500/s1.jpg',pres['poster_candidates'])
        self.assertIn('https://image.tmdb.org/t/p/w1280/bg.jpg',pres['backdrop_candidates'])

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

    def test_select_artwork_extracts_textless_and_japanese_portrait_posters(self):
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
        self.assertEqual(art['ja_posters'],['https://image.tmdb.org/t/p/w500/jp.jpg'])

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
                    def read(self,n):return b'\x89PNG\r\n\x1a\n' + b'\x00'*32
                return Resp()
        cache=ArtworkCache(self.store,root=self.root/'art',http=StubHTTP(),max_bytes=1024*1024)
        try:
            cache._validate_body=lambda b,m:'image/png'
            cache.store_candidate('tv:77:s2','poster','https://image.tmdb.org/t/p/w500/clean.jpg')
            url=cache.candidate_url('tv:77:s2','poster','https://image.tmdb.org/t/p/w500/clean.jpg')
            self.assertTrue(url.startswith('/api/artwork/'))
            cache.clear('poster')
            self.assertEqual(cache.candidate_url('tv:77:s2','poster','https://image.tmdb.org/t/p/w500/clean.jpg'),'')
        finally:
            cache.close()


if __name__=='__main__':unittest.main()
