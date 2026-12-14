"""Offline exact-season artwork and private calendar collection regressions."""
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from mikan115 import tmdb_paths
from mikan115.catalog import Catalog
from mikan115.collections import Collections
from mikan115.config import Config
from mikan115.release_calendar import ReleaseCalendar
from mikan115.store import Store


class CachedCalendarBackdrops(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root=Path(temp.name)
        self.store=Store(root/'state')
        http=Mock()
        http.json.side_effect=AssertionError('offline fixture must not request upstream')
        http.bytes.side_effect=AssertionError('offline fixture must not download images')
        self.catalog=Catalog(self.store,Config(root=root,data=root/'state'),http)
        self.addCleanup(self.catalog.close)
        self.catalog.artwork_cache.candidate_url=lambda *args:''
        self.catalog.artwork_cache.get=Mock(return_value=None)
        self.catalog.metadata.call=Mock(side_effect=AssertionError('no Key refresh'))
        self.collections=Collections(self.store,self.catalog,http)
        self.calendar=ReleaseCalendar(self.store,self.catalog,self.collections)
        with self.store.transaction() as db:
            db.executemany('INSERT INTO users VALUES(?,?,?,0,0,0)',[(1,'one','unused'),(2,'two','unused')])
        self.work={'id':'second','title':'第二季','year':2026,'release_season':'秋','format':'TV',
                   'provider_ids':{'bangumi':'22','tmdb':'77'},'tmdb_id':77,'tmdb_season':2,
                   'tmdb_mapping':{'type':'tv','id':77,'season':2,'status':'linked'}}
        self.catalog.save_works([self.work])
        self.index()

    def index(self, subject='22', count=1):
        self.store.cache_set('bangumi:episode-index:v1:'+subject,[
            {'episode_number':n,'air_date':f'2026-12-{n:02d}'} for n in range(1,count+1)])
        self.store.cache_set('calendar:episode-coverage:'+subject,True)

    def exact(self, **extra):
        self.store.cache_set('tmdb:v3:tv:77:2',{'tmdb_id':77,'defaultSeason':2,**extra})

    def test_checked_missing_uses_first_season_only_until_exact_returns(self):
        self.store.cache_set('tmdb:v3:tv:77:1',{'tmdb_id':77,'defaultSeason':1,
            'season_artwork':{'backdrops':['/first.jpg'],'textless_posters':['/first_p.jpg']}})
        self.exact(season_artwork={'checked_kinds':['poster','backdrop']})
        for card in (self.catalog.home_presentation(self.work),self.catalog.browse_presentations([self.work])[0]):
            self.assertEqual(card['first_season_fallback'],['backdrop','poster'])
            self.assertTrue(card['backdrop_candidates'][0].endswith('/w1280/first.jpg'))
            self.assertTrue(card['poster_candidates'][0].endswith('/w500/first_p.jpg'))
            self.assertEqual(card['textlessBackdropState']['candidate_sources'],
                             {card['backdrop_candidates'][0]:'first_season_fallback'})
            self.assertFalse(card['textlessBackdropState']['verified'])
        event=self.calendar.list('2026-12')['events'][0]
        self.assertTrue(event['first_season_fallback'])
        self.assertTrue(event['background'].endswith('/first.jpg'))
        self.exact(season_artwork={'checked_kinds':['backdrop'],'backdrops':['/exact.jpg']})
        card=self.catalog.home_presentation(self.work)
        self.assertEqual(card['first_season_fallback'],[])
        self.assertTrue(card['backdrop_candidates'][0].endswith('/exact.jpg'))
        self.catalog.metadata.call.assert_not_called()

    def test_missing_or_conflicting_gallery_does_not_authorize_first_season(self):
        self.store.cache_set('tmdb:v3:tv:77:1',{'tmdb_id':77,'defaultSeason':1,
            'season_artwork':{'backdrops':['/first.jpg']}})
        self.exact(season_artwork={'backdrops':[]})
        self.assertFalse(self.catalog.home_presentation(self.work)['first_season_fallback'])
        self.exact(season_artwork={'checked_kinds':['backdrop']})
        for change in ({'format':'MOVIE'},{'media_type':'movie'},{'tmdb_link_conflict':True},
                       {'tmdb_id':78},{'tmdb_mapping':{}},{'format':'OVA'}):
            self.assertFalse(self.catalog.home_presentation({**self.work,**change})['first_season_fallback'])
        self.catalog.metadata.call.assert_not_called()

    def test_split_season_counts_only_the_confirmed_window(self):
        episodes=[dict(season_number=2,episode_number=i,air_date='2020-01-01') for i in range(1,60)]
        for start,end,expected in [(1,24,24),(25,48,24),(49,60,11)]:
            mapping={**self.work['tmdb_mapping'],'episode_start':start,'episode_end':end}
            facts=self.catalog.browse_facts({**self.work,'tmdb_mapping':mapping,'episodes':episodes,'aired_episodes':59})
            self.assertEqual((facts['aired_episodes'],facts['total_episodes']),(expected,end-start+1))
            if expected==end-start+1:self.assertEqual(facts['status'],'FINISHED')

    def test_no_key_reads_reviewed_same_season_for_home_browse_detail_and_calendar(self):
        def reviewed(scope,kind,**kwargs):
            if (scope,kind)==('tv:77:s2','backdrop'):
                return {'verified_textless':True,'cache_key':'backdrop:tv:77:s2',
                        'source_url':'https://image.tmdb.org/t/p/w1280/exact.jpg'}
        self.catalog.artwork_cache.get.side_effect=reviewed
        expected='/api/artwork/backdrop%3Atv%3A77%3As2'
        for projected in (self.catalog.home_presentation(self.work,touch=False),
                          self.catalog.browse_presentations([self.work])[0],self.catalog.detail_artwork(self.work)):
            self.assertEqual(projected['backdrop_candidates'],[expected])
            self.assertTrue(projected['textlessBackdropState']['verified'])
        self.assertEqual(self.calendar.list('2026-12')['events'][0]['background'],expected)
        self.catalog.metadata.call.assert_not_called()

    def test_exact_neutral_cache_is_a_candidate_without_becoming_reviewed(self):
        self.exact(season_artwork={'backdrops':['/neutral.jpg'],'normal_backdrops':['/title.jpg']})
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'backdrops':['/series.jpg']})
        expected='https://image.tmdb.org/t/p/w1280/neutral.jpg'
        for projected in (self.catalog.home_presentation(self.work,touch=False),
                          self.catalog.browse_presentations([self.work])[0],self.catalog.detail_artwork(self.work)):
            self.assertEqual(projected['backdrop_candidates'],[expected])
            self.assertFalse(projected['textlessBackdropState']['verified'])
            self.assertEqual(projected['textlessBackdrop'],'')
        event=self.calendar.list('2026-12')['events'][0]
        self.assertEqual((event['background'],event['backdrop_candidates']),(expected,[expected]))
        self.catalog.metadata.call.assert_not_called()

    def test_private_neutral_candidates_require_identity_freshness_language_and_type(self):
        scope=('tv','77',2,None)
        def asset(path, **extra):
            return {'file_path':path,'type':'backdrop','source':'TMDB official API',
                    'language':None,'textless_candidate':True,'refreshed_at':time.time(),**extra}
        self.store.cache_set(tmdb_paths.cache_key(scope),{'scope':list(scope),'backdrops':[
            asset('/correct.jpg'),asset('/with-title.jpg',language='ja'),asset('/ordinary.jpg',textless_candidate=False),
            asset('/portrait.jpg',type='poster'),asset('/expired.jpg',refreshed_at=time.time()-tmdb_paths.MAX_AGE-5)]})
        self.assertEqual(self.catalog.browse_presentations([self.work])[0]['backdrop_candidates'],[
            'https://image.tmdb.org/t/p/w1280/correct.jpg'])
        self.assertEqual(self.catalog.cached_backdrop_candidates({**self.work,'tmdb_season':3}),[])
        self.store.cache_set(tmdb_paths.cache_key(scope),{'scope':['tv','77',1,None],
                                                         'backdrops':[asset('/wrong-season.jpg')]})
        self.assertEqual(self.catalog.cached_backdrop_candidates(self.work),[])

    def test_series_neutral_gallery_requires_proven_single_season_and_no_exclusions(self):
        self.catalog.public_tmdb_data('tv','77')
        first={**self.work,'tmdb_season':1,'tmdb_mapping':{**self.work['tmdb_mapping'],'season':1}}
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'backdrops':['/single.jpg','/blocked.jpg'],
                                                   'excluded_backdrops':['/blocked.jpg']})
        self.assertEqual(self.catalog.cached_backdrop_candidates(first),[])
        self.catalog._public_tmdb={('tv','77'):{'number_of_seasons':1,'seasons':[{'season_number':1}]}}
        expected=['https://image.tmdb.org/t/p/w1280/single.jpg']
        self.assertEqual(self.catalog.browse_presentations([first])[0]['backdrop_candidates'],expected)
        self.assertEqual(self.catalog.cached_backdrop_candidates(self.work),[])
        self.catalog._public_tmdb={('tv','77'):{'number_of_seasons':2,'seasons':[{'season_number':1},{'season_number':2}]}}
        self.assertEqual(self.catalog.cached_backdrop_candidates(first),[])

    def test_film_neutral_gallery_keeps_exact_type_and_never_reuses_tv_art(self):
        movie={**self.work,'media_type':'movie','format':'MOVIE','tmdb_mapping':{'status':'linked','type':'movie','id':77}}
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'backdrops':['/tv.jpg']})
        self.store.cache_set('tmdb:artwork:v1:movie:77',{'backdrops':['/film.jpg']})
        self.assertEqual(self.catalog.home_presentation(movie,touch=False)['backdrop_candidates'],[
            'https://image.tmdb.org/t/p/w1280/film.jpg'])
        self.assertEqual(self.catalog.cached_backdrop_candidates(self.work),[])

    def test_excluded_rejected_stills_and_portraits_never_reenter_neutral_candidates(self):
        self.exact(season_artwork={'backdrops':['/good.jpg','/blocked.jpg','/rejected.jpg','/still.jpg','/poster.jpg']},
                   poster_path='/poster.jpg',episodes=[{'season_number':2,'episode_number':1,'still_path':'/still.jpg'}])
        self.store.cache_set('tmdb:artwork:v1:tv:77',{'excluded_backdrops':['/blocked.jpg']})
        candidate=self.catalog.artwork_cache.register_candidate('tv:77:s2','backdrop',
            'https://image.tmdb.org/t/p/w1280/rejected.jpg')
        with self.store.transaction() as db:
            db.execute("UPDATE artwork_candidates SET status='rejected' WHERE candidate_id=?",(candidate['candidate_id'],))
        self.assertEqual(self.catalog.browse_presentations([self.work])[0]['backdrop_candidates'],[
            'https://image.tmdb.org/t/p/w1280/good.jpg'])
        self.catalog.artwork_cache.get.return_value={'verified_textless':True,'cache_key':'backdrop:tv:77:s2',
            'source_url':'https://image.tmdb.org/t/p/w1280/rejected.jpg'}
        self.assertFalse(self.catalog.textless_artwork(self.work,'backdrop')['verified'])

    def test_wrong_season_manga_external_episode_and_unconfirmed_mapping_stay_empty(self):
        self.exact(season_artwork={'backdrops':['/second.jpg']})
        for override in ({'tmdb_season':1},{'format':'MANGA'},{'media_type':'manga'},
                {'tmdb_mapping':{**self.work['tmdb_mapping'],'status':'episode_scope','episode':13}},
                {'tmdb_mapping':{**self.work['tmdb_mapping'],'status':'pending'}},
                {'tmdb_mapping':{**self.work['tmdb_mapping'],'episode_start':13}},
                {'tmdb_link_conflict':True}):
            with self.subTest(override=override):
                work={**self.work,**override}
                self.assertEqual(self.catalog.home_presentation(work,touch=False)['backdrop_candidates'],[])
                self.assertEqual(self.catalog.detail_artwork(work)['detail_artwork']['backdrops'],[])
        self.exact(defaultSeason=1,season_artwork={'backdrops':['/wrong.jpg']})
        self.assertEqual(self.catalog.cached_backdrop_candidates(self.work),[])

    def test_calendar_projects_once_per_work_not_per_episode(self):
        self.index(count=20)
        self.exact(season_artwork={'backdrops':['/neutral.jpg']})
        with patch.object(self.catalog,'cached_backdrop_candidates',wraps=self.catalog.cached_backdrop_candidates) as lookup, \
             patch.object(self.store,'cache_many',wraps=self.store.cache_many) as batches:
            events=self.calendar.list('2026-12')['events']
        self.assertEqual(len(events),20)
        self.assertEqual(lookup.call_count,1)
        self.assertLessEqual(batches.call_count,4)
        self.assertTrue(all(event['background'].endswith('/neutral.jpg') for event in events))

    def test_collection_keeps_existing_imported_items_private_and_empty_stays_empty(self):
        imported=self.collections.remote_work('23',{'id':23,'type':2,'name_cn':'已导入作品','date':'2026-10-01'})
        self.collections.save(1,imported,{'state':3})
        self.index('23')
        self.collections.save(2,'second',{'state':3})
        self.assertEqual([e['work_id'] for e in self.calendar.list('2026-12','collection',{'id':1})['events']],[imported])
        self.assertEqual([e['work_id'] for e in self.calendar.list('2026-12','collection',{'id':2})['events']],['second'])
        self.collections.remove(1,imported)
        self.assertEqual(self.calendar.list('2026-12','collection',{'id':1})['events'],[])
        self.assertEqual(len(self.calendar.list('2026-12','all')['events']),2)

    def test_bangumi_and_anilist_portrait_fallbacks_are_preserved(self):
        cover='https://lain.bgm.tv/pic/cover/m/22.jpg'
        self.store.cache_set('bangumi:poster:22',cover)
        self.assertEqual(self.catalog.home_presentation(self.work,touch=False)['poster_candidates'],[cover])

    def test_browse_country_format_source_and_public_genres_survive_projection(self):
        # Use the provider's actual cache key so the test stays coupled to identity,
        # not to an incidental prefix spelling.
        self.store.cache_set(self.catalog.public_overview.facts_key('22'),
            {'tags':[{'name':'日本'},{'name':'科幻'}],'genres':['Science Fiction']})
        movie={**self.work,'format':'','media_type':'movie','mikan_id':'236'}
        card=self.catalog.browse_presentations([movie])[0]
        self.assertEqual((card['format'],card['origin_country'],card['mikan_id']),('MOVIE','JP','236'))
        self.assertEqual(card['genres'],['Science Fiction'])
        for format in ('OVA','MUSIC'):
            self.assertEqual(self.catalog.browse_presentations([{**self.work,'format':format}])[0]['format'],format)
        explicit={**self.work,'origin_country':['JP','CN'],'title_original':'テスト'}
        self.assertEqual(self.catalog.browse_presentations([explicit])[0]['origin_country'],'CN')

    def test_country_evidence_precedes_japanese_title_and_unknown_is_not_fabricated(self):
        self.store.cache_set(self.catalog.public_overview.facts_key('22'),
            {'infobox':[{'key':'国家/地区','value':'韩国'}],'tags':[{'name':'日本'}]})
        work={**self.work,'title_original':'テスト'}
        self.assertEqual(self.catalog.browse_presentations([work])[0]['origin_country'],'KR')
        self.assertEqual(self.catalog.browse_presentations([{**work,'country_of_origin':'Deutschland'}])[0]['origin_country'],'OTHER')
        unknown={**self.work,'provider_ids':{},'title_original':'An unknown animation'}
        self.assertEqual(self.catalog.browse_presentations([unknown])[0]['origin_country'],'')
        self.assertEqual(self.catalog.browse_presentations([{**unknown,'title_original':'テスト'}])[0]['origin_country'],'')


if __name__=='__main__':unittest.main()
