import contextlib
import json
from pathlib import Path
import sqlite3
import tempfile
import threading
import time
import unittest
import urllib.parse
from unittest import mock

from mikan115.catalog import Catalog
from mikan115.config import Config
from mikan115.errors import ProviderError
from mikan115.metadata import Metadata
from mikan115.store import Store


def image(path,language=None,width=1920,height=1080,score=5):
    return {'file_path':path,'iso_639_1':language,'width':width,'height':height,'vote_average':score}


class ArtworkSelection(unittest.TestCase):
    def test_tmdb_season_number_does_not_override_a_different_season_id(self):
        with tempfile.TemporaryDirectory() as temp:
            metadata=Metadata(Store(Path(temp)))
            replies={
                '/tv/77':{'id':77,'seasons':[{'season_number':2,'id':200}]},
                '/tv/77/season/2':{'id':100,'season_number':2},
            }
            metadata.call=lambda path,params:replies[path]
            with self.assertRaises(ProviderError) as error:
                metadata.title('tv','77',2)
            self.assertEqual(error.exception.code,'TMDB_ID_MISMATCH')

    def test_only_neutral_landscape_backgrounds_and_japanese_logos_are_selected(self):
        gallery={'backdrops':[image('/ja-title.jpg','ja',score=10),image('/portrait.jpg',width=600,height=900),image('/neutral.jpg')],
                 'logos':[image('/zh.png','zh',score=10),image('/unknown.png'),image('/ja.png','ja',width=900,height=300)]}
        result=Metadata.select_artwork(gallery)
        self.assertEqual(result['backdrops'],['https://image.tmdb.org/t/p/w1280/neutral.jpg'])
        self.assertEqual(result['logos'],['https://image.tmdb.org/t/p/original/ja.png'])
        self.assertEqual(result['logo_language'],'ja')

    def test_empty_gallery_does_not_reintroduce_title_art_or_portrait_fallback(self):
        result=Metadata.select_artwork({'backdrops':[image('/with-text.jpg','en')],'logos':[]},legacy_backdrop='https://image.tmdb.org/t/p/original/old.jpg')
        self.assertEqual(result['backdrops'],[]);self.assertEqual(result['logos'],[])
        self.assertIsNone(result['logo_language'])

    def test_legacy_backdrop_and_logo_urls_cannot_use_other_hosts_or_bare_logo_language(self):
        for url in ['https://mikanani.me/images/poster.jpg','https://image.tmdb.org.evil.test/t/p/original/x.jpg','https://image.tmdb.org@evil.test/t/p/original/x.jpg','https://image.tmdb.org/t/p/original/x.jpg?token=private']:
            self.assertEqual(Metadata.select_artwork({},legacy_backdrop=url)['backdrops'],[])
        result=Metadata.select_artwork({'logo_url':'https://image.tmdb.org/t/p/original/unknown.png'},legacy_backdrop='https://image.tmdb.org/t/p/original/old.jpg')
        self.assertEqual(result['backdrops'],['https://image.tmdb.org/t/p/w1280/old.jpg'])
        self.assertEqual(result['logos'],[])

    def test_images_api_explicitly_requests_japanese_and_neutral_images(self):
        class HTTP:
            def __init__(self):self.requests=[]
            def json(self,method,url,headers=None):
                self.requests.append((method,urllib.parse.urlsplit(url),headers))
                return {'backdrops':[image('/neutral.jpg')],'logos':[image('/ja.png','ja')]}
        with tempfile.TemporaryDirectory() as temp:
            store=Store(Path(temp));store.set_setting('tmdb_credentials',store.encrypt('synthetic-bearer-token'))
            http=HTTP();metadata=Metadata(store,http)
            for kind in ['tv','movie']:
                result=metadata.artwork(kind,77);self.assertTrue(result['logos'])
                _,url,headers=http.requests[-1]
                self.assertEqual(url.path,'/3/'+kind+'/77/images')
                self.assertEqual(urllib.parse.parse_qs(url.query),{'language':['ja'],'include_image_language':['ja,null']})
                self.assertNotIn('synthetic-bearer-token',url.geturl())
                self.assertEqual(headers['Authorization'],'Bearer synthetic-bearer-token')


class ArtworkCatalog(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name);(self.root/'seed').mkdir()
        self.store=Store(self.root/'state');self.catalog=Catalog(self.store,Config(root=self.root,data=self.root/'state'))
        self.base={'id':'second','tmdb_id':77,'media_type':'series','defaultSeason':2,'title':'第二季','ratings':{'mal':8.2},
                   'tmdb_season':2,'tmdb_mapping':{'status':'linked','type':'tv','id':77,'season':2},
                   'poster_url':'https://mikanani.me/second.jpg','backdrop_url':'https://image.tmdb.org/t/p/original/current.jpg'}
        (self.root/'seed'/'tmdb-logo-scopes.json').write_text(json.dumps({'series':{'tv:77':{'generic':['https://image.tmdb.org/t/p/original/correct.png'],'seasons':{}}}}),encoding='utf-8')
        with contextlib.closing(sqlite3.connect(self.catalog.seed)) as db:
            db.execute('CREATE TABLE works(id TEXT PRIMARY KEY,payload TEXT)')
            db.execute('CREATE TABLE provider_metadata(provider TEXT,external_id TEXT,payload TEXT)')
            for ident,kind,path in [(77,'series','correct'),(77,'movie','wrong-kind'),(78,'series','wrong-id')]:
                payload={'tmdb_id':ident,'media_type':kind,'logos':[{'language':'ja','url':'https://image.tmdb.org/t/p/w500/'+path+'.png'}],
                         'poster_url':'https://image.tmdb.org/t/p/w500/first-season.jpg','ratings':{'mal':1}}
                db.execute('INSERT INTO works VALUES(?,?)',(path,json.dumps(payload)))
            db.commit()
    def tearDown(self):self.catalog.close();self.temp.cleanup()

    def test_seed_logo_uses_exact_tmdb_id_and_media_type_without_changing_other_data(self):
        result=self.catalog.detail_artwork(self.base)
        self.assertEqual(result['detail_artwork']['logos'],['https://image.tmdb.org/t/p/original/correct.png'])
        for key,value in self.base.items():self.assertEqual(result[key],value)
        self.assertFalse(self.catalog.metadata.status()['tmdb_configured'])

    def test_no_key_keeps_local_logo_and_exact_neutral_candidate_without_refresh(self):
        self.store.cache_set('tmdb:v3:tv:77:2',{
            'tmdb_id':77,'defaultSeason':2,
            'season_artwork':{'backdrops':['https://image.tmdb.org/t/p/w1280/season-two.jpg']}},60)
        with mock.patch.object(self.catalog,'queue_tmdb_artwork',side_effect=AssertionError('no Key refresh')), \
             mock.patch.object(self.catalog.artwork_cache,'candidate_url',return_value=''):
            result=self.catalog.detail_artwork(self.base)
        self.assertEqual(result['detail_artwork']['logos'],['https://image.tmdb.org/t/p/original/correct.png'])
        self.assertEqual(result['detail_artwork']['backdrops'],['https://image.tmdb.org/t/p/w1280/season-two.jpg'])
        self.assertEqual(result['textlessBackdrop'],'')
        self.assertFalse(result['textlessBackdropState']['verified'])
        wrong={**self.base,'tmdb_season':3,'tmdb_mapping':{**self.base['tmdb_mapping'],'season':3}}
        self.assertEqual(self.catalog.detail_artwork(wrong)['detail_artwork']['backdrops'],[])

    def test_conflicted_or_multiple_work_identity_has_no_artwork(self):
        for extra in [{'tmdb_link_conflict':True},{'tmdb_mapping':{'status':'multiple_works'}}]:
            result=self.catalog.detail_artwork({**self.base,**extra})
            self.assertEqual(result['detail_artwork']['logos'],[]);self.assertEqual(result['detail_artwork']['backdrops'],[])

    def test_no_tmdb_identity_keeps_exact_anilist_poster_and_banner(self):
        self.catalog.config.anilist_catalog_enabled=True
        poster='https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/17.jpg'
        banner='https://s4.anilist.co/file/anilistcdn/media/anime/banner/17.jpg'
        self.store.cache_set('anilist:artwork:17',{
            'anilist_id':'17','poster':poster,'backdrop':banner})
        work={'id':'anilist-only','title':'AniList only',
              'provider_ids':{'anilist':'17'}}
        result=self.catalog.detail_artwork(work)
        self.assertEqual(result['poster_candidates'],[poster])
        self.assertEqual(result['backdrop_candidates'],[banner])
        self.assertEqual(result['detail_artwork']['backdrops'],[banner])
        self.assertEqual(result['textlessPosterState']['candidate_sources'],
                         {poster:'ANILIST_POSTER_EXACT_SCOPE'})
        self.assertEqual(result['textlessBackdropState']['candidate_sources'],
                         {banner:'ANILIST_BANNER_EXACT_SCOPE'})

    def test_refresh_is_nonblocking_coalesced_and_retains_stale_art_on_failure(self):
        self.catalog._logo_scopes={'tv:77':{'generic':['https://image.tmdb.org/t/p/original/old.png']}}
        key='tmdb:artwork:v1:tv:77';old={'backdrops':['https://image.tmdb.org/t/p/w1280/old.jpg'],'logos':['https://image.tmdb.org/t/p/original/old.png'],'logo_language':'ja'}
        self.store.cache_set(key,old,-1);self.store.set_setting('tmdb_credentials',self.store.encrypt('synthetic'))
        self.store.cache_set('tmdb:v3:tv:77:2',{'tmdb_id':77,'defaultSeason':2,'season_artwork':{'backdrops':old['backdrops']}},-1)
        entered=threading.Event();release=threading.Event();calls=[]
        def fail(*args):
            calls.append(args);entered.set();release.wait(2);raise RuntimeError('artificial upstream failure')
        self.catalog.metadata.artwork=fail
        try:
            start=time.monotonic()
            first=self.catalog.detail_artwork(self.base)
            self.assertLess(time.monotonic()-start,.5);self.assertTrue(entered.wait(1))
            second=self.catalog.detail_artwork(self.base)
            self.assertEqual(first['detail_artwork']['logos'],old['logos']);self.assertEqual(second['detail_artwork']['backdrops'],[]);self.assertFalse(second['textlessBackdropState']['verified']);self.assertEqual(self.catalog.browse_backdrop_candidates(self.base),old['backdrops'])
            self.assertEqual(len(calls),1)
        finally:release.set()

    def test_refreshed_gallery_overrides_legacy_art_without_replacing_season_or_ratings(self):
        self.store.set_setting('tmdb_credentials',self.store.encrypt('synthetic'))
        self.catalog._logo_scopes={'tv:77':{'seasons':{'2':['https://image.tmdb.org/t/p/original/new.png']}}}
        gallery={'backdrops':['https://image.tmdb.org/t/p/w1280/new.jpg'],'logos':['https://image.tmdb.org/t/p/original/new.png'],'logo_language':'ja'}
        self.store.cache_set('tmdb:artwork:v1:tv:77',gallery,60)
        self.store.cache_set('tmdb:v3:tv:77:2',{'tmdb_id':77,'defaultSeason':2,'season_artwork':{'backdrops':gallery['backdrops']}},60)
        result=self.catalog.detail_artwork(self.base)
        self.assertEqual(result['detail_artwork']['backdrops'],[]);self.assertFalse(result['textlessBackdropState']['verified']);self.assertEqual(self.catalog.browse_backdrop_candidates(self.base),gallery['backdrops'])
        self.assertEqual(result['defaultSeason'],2);self.assertEqual(result['ratings'],self.base['ratings'])

    def test_season_specific_logo_cannot_be_used_by_another_season_or_after_refresh(self):
        self.catalog._logo_scopes={'tv:77':{'generic':['/generic.png'],'seasons':{'1':['/first.png'],'2':['/second.png']}}}
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'logos':['https://image.tmdb.org/t/p/original/first.png'],'logo_language':'ja'},60)
        first=self.catalog.detail_artwork({**self.base,'tmdb_season':1,'tmdb_mapping':{'status':'linked','type':'tv','id':77,'season':1}})
        second=self.catalog.detail_artwork(self.base)
        self.assertEqual(first['detail_artwork']['logos'],['https://image.tmdb.org/t/p/original/first.png','https://image.tmdb.org/t/p/original/generic.png'])
        self.assertEqual(second['detail_artwork']['logos'],['https://image.tmdb.org/t/p/original/second.png','https://image.tmdb.org/t/p/original/generic.png'])
        self.assertNotIn(first['detail_artwork']['logos'][0],second['detail_artwork']['logos'])

    def test_steel_ball_run_uses_reviewed_season_six_logo_and_never_stone_ocean(self):
        mark={'seasons':{'5':['https://image.tmdb.org/t/p/original/season-five.png'],
                         '6':['https://image.tmdb.org/t/p/original/season-six.png']}}
        self.catalog._logo_scopes={'tv:45790':mark}
        self.store.cache_set('tmdb:artwork:v1:tv:45790',{'logos':mark['seasons']['5'],'logo_language':'ja'},60)
        work={**self.base,'tmdb_id':45790,'tmdb_season':6,
              'tmdb_mapping':{'status':'episode_scope','type':'tv','id':45790,'season':6,'episode':1}}
        logos=self.catalog.detail_artwork(work)['detail_artwork']['logos']
        self.assertEqual(logos[0],mark['seasons']['6'][0])
        self.assertFalse(set(logos)&set(mark['seasons']['5']))

    def test_unreviewed_multi_season_logo_is_not_guessed_from_gallery_ranking(self):
        self.store.set_setting('tmdb_credentials',self.store.encrypt('synthetic'))
        self.catalog._logo_scopes={}
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'logos':['https://image.tmdb.org/t/p/original/random-season.png'],'logo_language':'ja'},60)
        self.store.cache_set('tmdb:v3:tv:77:2',{'tmdb_id':77,'defaultSeason':2,'backdrop_path':'/confirmed-season-two.jpg'},60)
        self.assertEqual(self.catalog.detail_artwork(self.base)['detail_artwork']['logos'],[])
        self.assertTrue(self.catalog.browse_backdrop_candidates(self.base));self.assertFalse(self.catalog.detail_artwork(self.base)['detail_artwork']['backdrops'])

    def test_detail_rejects_other_season_backdrop_even_with_series_gallery(self):
        self.store.set_setting('tmdb_credentials',self.store.encrypt('synthetic'))
        self.store.cache_set('tmdb:artwork:v1:tv:77',{
            'backdrops':['https://image.tmdb.org/t/p/w1280/series.jpg']},60)
        self.store.cache_set('tmdb:v3:tv:77:2',{
            'tmdb_id':77,'defaultSeason':1,
            'season_artwork':{'backdrops':['https://image.tmdb.org/t/p/w1280/first.jpg']}},60)
        result=self.catalog.detail_artwork(self.base)
        self.assertEqual(result['detail_artwork']['backdrops'],[])

    def test_new_season_stops_unscoped_first_season_logo_and_preserves_generic_verified_mark(self):
        self.catalog._logo_scopes={}
        first={**self.base,'tmdb_season':1,'tmdb_mapping':{'status':'linked','type':'tv','id':77,'season':1}}
        self.assertTrue(self.catalog.detail_artwork(first)['detail_artwork']['logos'])
        self.catalog.save_works([self.base])
        self.assertEqual(self.catalog.detail_artwork(first)['detail_artwork']['logos'],[])
        self.catalog._logo_scopes={'tv:77':{'generic':['/generic.png']}}
        self.assertEqual(self.catalog.detail_artwork(self.base)['detail_artwork']['logos'],['https://image.tmdb.org/t/p/original/generic.png'])


if __name__=='__main__':unittest.main()
