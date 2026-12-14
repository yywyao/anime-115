"""Calendar request cost, public cache refresh, and dated identity regressions."""
from pathlib import Path
from datetime import date, datetime, timedelta, timezone
from http.client import IncompleteRead
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from mikan115.catalog import Catalog
from mikan115.collections import Collections
from mikan115.config import Config
from mikan115.errors import ProviderError
from mikan115.release_calendar import ReleaseCalendar
from mikan115.store import Store


class ReleaseCalendarTest(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root=Path(folder.name)
        self.store=Store(root/'data')
        self.catalog=Catalog(self.store,Config(root=root,data=root/'data'))
        self.addCleanup(self.catalog.close)
        self.collections=Collections(self.store,self.catalog,Mock())
        self.calendar=ReleaseCalendar(self.store,self.catalog,self.collections)
        # Tests use explicit provider fixtures, never real public requests.
        self.catalog.public_overview.http=Mock()
        self.catalog.public_overview.http.json.side_effect=ProviderError()
        with self.store.transaction() as db:
            db.executemany('INSERT INTO users VALUES(?,?,?,0,0,0)',[(1,'one','unused'),(2,'two','unused')])

    def work(self, ident='sample', subject='22', year=2026, season='秋'):
        self.catalog.save_works([{'id':ident,'title':'作品'+ident,'year':year,'release_season':season,
                                 'provider_ids':{'bangumi':subject}}])

    def index(self, subject='22', rows=None, ttl=86400):
        self.store.cache_set('bangumi:episode-index:v1:'+subject,
                             rows if rows is not None else [{'episode_number':1,'air_date':'2026-11-01'}],ttl)
        self.store.cache_set('calendar:episode-coverage:'+subject,True,ttl)

    def test_calendar_never_promotes_unreviewed_card_images(self):
        self.work()
        self.index()
        card={'id':'sample','backdrop_candidates':['https://example.org/title.jpg'],
              'textlessBackdrop':'/unverified.jpg','poster_candidates':['/poster.jpg']}
        with patch.object(self.catalog,'browse_presentations',return_value=[card]):
            event=self.calendar.list('2026-11')['events'][0]
        self.assertEqual((event['background'],event['backdrop_candidates']),('',[]))

    def test_calendar_uses_per_url_sources_and_keeps_banner_but_not_plain_tmdb(self):
        self.work()
        self.index()
        tmdb='https://image.tmdb.org/t/p/w1280/plain.jpg'
        banner='https://s4.anilist.co/file/anilistcdn/media/anime/banner/22.jpg'
        first='https://image.tmdb.org/t/p/w1280/first.jpg'
        card={'id':'sample','textlessBackdropState':{
            'candidate_urls':[tmdb,banner,first],
            'candidate_sources':{
                tmdb:'TMDB_EXACT_SCOPE',
                banner:'ANILIST_BANNER_EXACT_SCOPE',
                first:'first_season_fallback',
            },
        }}
        with patch.object(self.catalog,'browse_presentations',return_value=[card]):
            event=self.calendar.list('2026-11')['events'][0]
        self.assertEqual(event['background'],banner)
        self.assertEqual(event['backdrop_candidates'],[banner,first])

    def test_calendar_keeps_legacy_reason_contract_when_sources_are_absent(self):
        self.work()
        self.index()
        first='https://image.tmdb.org/t/p/w1280/first.jpg'
        other='https://image.tmdb.org/t/p/w1280/other.jpg'
        card={'id':'sample','textlessBackdropState':{
            'candidate_urls':[first,other],
            'candidate_reason':'first_season_fallback',
        }}
        with patch.object(self.catalog,'browse_presentations',return_value=[card]):
            event=self.calendar.list('2026-11')['events'][0]
        self.assertEqual(event['background'],first)
        self.assertEqual(event['backdrop_candidates'],[first,other])

    def test_calendar_without_key_uses_only_reviewed_exact_season_cache(self):
        work={'id':'sample','title':'Test','year':2026,'release_season':'秋','format':'TV',
              'provider_ids':{'bangumi':'22','tmdb':'77'},'tmdb_id':77,'tmdb_season':2,
              'tmdb_mapping':{'id':77,'status':'linked','season':2,'type':'tv'}}
        self.catalog.save_works([work])
        self.index()
        def lookup(scope,kind,**kwargs):
            if (scope,kind)==('tv:77:s2','backdrop'):
                return {'verified_textless':True,'cache_key':'backdrop:tv:77:s2',
                        'source_url':'https://image.tmdb.org/t/p/w1280/season2.jpg'}
        with patch.object(self.catalog.artwork_cache,'get',side_effect=lookup):
            def background():return self.calendar.list('2026-11')['events'][0]['background']
            self.assertEqual(background(),'/api/artwork/backdrop%3Atv%3A77%3As2')
            self.catalog.save_works([{**work,'tmdb_mapping':{**work['tmdb_mapping'],'status':'episode_scope','episode':13}}])
            self.assertEqual(background(),'')
            self.catalog.save_works([{**work,'tmdb_season':3,'tmdb_mapping':{**work['tmdb_mapping'],'season':3}}])
            self.assertEqual(background(),'')

    def test_only_projects_work_with_a_dated_event(self):
        for number in range(30):self.work(str(number),str(number+1))
        self.index('22')
        with patch.object(self.catalog,'browse_presentations',wraps=self.catalog.browse_presentations) as project:
            result=self.calendar.list('2026-11')
        self.assertEqual(len(result['events']),1)
        self.assertEqual([row['id'] for row in project.call_args.args[0]],['21'])

    def test_historical_long_running_subject_is_included_from_detail_cache(self):
        self.work(year=2001,season='冬')
        self.store.cache_set('bangumi:detail:v2:22',{'id':22,'episodes':[
            {'episode_number':900,'air_date':'2026-11-04'}]},-1)
        self.assertEqual(self.calendar.list('2026-11')['events'][0]['episode'],900)

    def test_newer_correction_outside_month_removes_old_date(self):
        self.work()
        self.index(ttl=-1)
        self.store.cache_set('bangumi:detail:v2:22',{'id':22,'episodes':[
            {'episode_number':1,'air_date':'2027-01-01'}]})
        self.assertEqual(self.calendar.list('2026-11')['events'],[])

    def test_datetime_only_edge_is_converted_before_window_filter(self):
        self.work()
        self.index(rows=[{'episode_number':1,'air_datetime':'2026-10-24T17:00:00Z'}])
        event=self.calendar.list('2026-11')['events'][0]
        self.assertEqual((event['date'],event['time']),('2026-10-25','01:00'))

    def test_explicit_instant_takes_precedence_over_date_only_label(self):
        self.work(year=2001,season='冬')
        self.index(rows=[{'episode_number':1,'air_date':'2025-01-01',
                          'air_datetime':'2026-11-01T00:00:00Z'}])
        self.assertEqual(self.calendar.list('2026-11')['events'][0]['date'],'2026-11-01')

    def test_wrong_subject_detail_does_not_supply_airings(self):
        self.work()
        self.store.cache_set('bangumi:detail:v2:22',{'id':23,'episodes':[
            {'episode_number':1,'air_date':'2026-11-01'}]})
        self.assertEqual(self.calendar.list('2026-11')['events'],[])

    def test_collection_does_not_share_account_results_and_late_dates_are_visible(self):
        self.work()
        self.collections.save(1,'sample',{'state':3})
        self.index()
        self.assertEqual(len(self.calendar.list('2026-11','collection',{'id':1})['events']),1)
        self.assertEqual(self.calendar.list('2026-11','collection',{'id':2})['events'],[])
        self.index(rows=[{'episode_number':2,'air_date':'2026-11-02'}])
        self.assertEqual(self.calendar.list('2026-11','collection',{'id':1})['events'][0]['episode'],2)

    def test_refresh_is_coalesced_and_late_public_results_appear_on_next_read(self):
        self.work()
        self.catalog.config.catalog_auto_update=True
        entered=threading.Event();release=threading.Event()
        self.addCleanup(release.set)
        def fetch(subject):
            entered.set()
            self.assertTrue(release.wait(5))
            self.index(subject)
        with patch.object(self.catalog.public_overview,'fetch_episode_index',side_effect=fetch) as fetch_mock:
            self.assertEqual(self.calendar.list('2026-11')['events'],[])
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.calendar.list('2026-11')['events'],[])
            self.assertEqual(fetch_mock.call_count,1)
            thread=self.catalog._inflight['calendar-episodes']
            release.set()
            thread.join(3)
            self.assertEqual(len(self.calendar.list('2026-11')['events']),1)
            self.assertEqual(fetch_mock.call_count,1)

    def test_failed_refresh_keeps_stale_dates_and_backs_off(self):
        self.work()
        self.index(ttl=-1)
        self.catalog.config.catalog_auto_update=True
        callbacks=[]
        with patch.object(self.catalog,'background',side_effect=lambda key,callback:callbacks.append(callback)), \
             patch.object(self.catalog.public_overview,'fetch_episode_index',side_effect=ProviderError()):
            self.assertEqual(len(self.calendar.list('2026-11')['events']),1)
            callbacks.pop()()
            self.assertEqual(len(self.calendar.list('2026-11')['events']),1)
            self.assertEqual(callbacks,[])

    def test_refresh_is_bounded_and_skips_fresh_indexes(self):
        for number in range(8):self.work(str(number),str(number+1))
        self.index('1')
        self.catalog.config.catalog_auto_update=True
        callbacks=[]
        def fetch(subject):self.index(subject)
        with patch.object(self.catalog,'background',side_effect=lambda key,callback:callbacks.append(callback)), \
             patch.object(self.catalog.public_overview,'fetch_episode_index',side_effect=fetch) as fetched:
            self.calendar.list('2026-11')
            callbacks.pop()()
            self.assertEqual(fetched.call_count,4)
            self.assertNotIn('1',[call.args[0] for call in fetched.call_args_list])

    def test_following_scope_is_account_specific_and_disabled_rules_are_excluded(self):
        self.work()
        self.index()
        with self.store.transaction() as db:
            db.execute('''INSERT INTO subscriptions(id,user_id,work_id,bangumi_id,subgroup_id,title)
                          VALUES('test',1,'sample','22','group','作品')''')
        self.assertEqual(len(self.calendar.list('2026-11','following',{'id':1})['events']),1)
        self.assertEqual(self.calendar.list('2026-11','following',{'id':2})['events'],[])
        with self.store.transaction() as db:db.execute("UPDATE subscriptions SET enabled=0 WHERE id='test'")
        self.assertEqual(self.calendar.list('2026-11','following',{'id':1})['events'],[])

    def test_exact_bangumi_numbers_are_not_filtered_as_tmdb_episode_numbers(self):
        self.catalog.save_works([{'id':'special','title':'特别篇','year':2026,'release_season':'秋',
            'provider_ids':{'bangumi':'22','tmdb':'33'},'tmdb_mapping':
            {'id':'33','status':'episode_scope','type':'tv','season':0,'episode':7}}])
        self.index()
        self.assertEqual(self.calendar.list('2026-11')['events'][0]['episode'],1)

    def test_tmdb_dates_require_exact_season_and_do_not_invent_weekly_airings(self):
        self.catalog.save_works([{'id':'season2','title':'第二季','year':2026,'release_season':'秋',
            'provider_ids':{'tmdb':'33'},'tmdb_mapping':{'id':'33','status':'linked','type':'tv','season':2},
            'air_date':'2026-11-01','air_weekday':1}])
        self.catalog.public_tmdb_data('tv','33')
        self.catalog._public_tmdb={('tv','33'):{'episodes':[
            {'episode_number':1,'season_number':1,'air_date':'2026-11-01'},
            {'episode_number':2,'season_number':2,'air_date':'2026-11-02'},
            {'episode_number':3,'air_date':'2026-11-03'}]}}
        self.assertEqual([(row['episode'],row['date']) for row in self.calendar.list('2026-11')['events']],
                         [(2,'2026-11-02')])

    def test_progressive_response_finishes_only_after_verified_background_dates(self):
        self.work()
        self.catalog.config.catalog_auto_update=True
        self.catalog.public_overview.http.json.side_effect=None
        self.catalog.public_overview.http.json.return_value={'total':1,'data':[
            {'subject_id':22,'id':101,'type':0,'sort':1,'airdate':'2026-11-08'}]}
        callbacks=[]
        with patch.object(self.catalog,'background',side_effect=lambda key,callback:callbacks.append(callback)):
            initial=self.calendar.list('2026-11')
            self.assertEqual((initial['complete'],initial['refreshing'],initial['retry_after']),(False,True,2))
            callbacks.pop()()
            final=self.calendar.list('2026-11')
        self.assertEqual((final['complete'],final['refreshing'],final['retry_after']),(True,False,None))
        self.assertEqual([(row['episode'],row['date'],row['event_type']) for row in final['events']],[(1,'2026-11-08','episode')])
        self.assertEqual(callbacks,[])

    def test_official_pagination_follows_actual_offsets_and_keeps_late_episodes(self):
        self.work()
        def page(method,url,**kwargs):
            offset=int(url.rsplit('=',1)[1])
            # Even a short intermediate page must not skip episode 101.
            count=100 if offset==0 else 105
            return {'total':205,'offset':offset,'data':[
                {'subject_id':22,'id':number,'type':0,'sort':number,
                 'airdate':'2026-11-10' if number==205 else '2020-01-01'}
                for number in range(offset+1,offset+count+1)]}
        self.catalog.public_overview.http.json.side_effect=page
        self.calendar.fetch_episode_index('22')
        self.assertEqual(self.catalog.public_overview.http.json.call_count,2)
        self.assertEqual(self.store.cache_get('calendar:episode-coverage:22'),True)
        self.assertEqual(self.calendar.list('2026-11')['events'][0]['episode'],205)

    def test_official_episode_page_retries_one_transient_timeout(self):
        self.work()
        response={'total':1,'offset':0,'data':[
            {'subject_id':22,'id':101,'type':0,'sort':1,'airdate':'2026-11-08'}]}
        self.catalog.public_overview.http.json.side_effect=[ProviderError('UPSTREAM_UNAVAILABLE'),response]
        with patch('mikan115.release_calendar.time.sleep') as sleep:
            self.calendar.fetch_episode_index('22')
        self.assertEqual(self.catalog.public_overview.http.json.call_count,2)
        self.assertIn(((0.25,),{}),[(call.args,call.kwargs) for call in sleep.call_args_list])
        self.assertTrue(self.store.cache_get('calendar:episode-coverage:22'))
        self.assertEqual(self.calendar.list('2026-11')['events'][0]['episode'],1)

    def test_official_failure_retains_old_dates_and_legacy_is_not_full_coverage(self):
        self.work()
        self.index(ttl=-1)
        stale=self.store.cache_get('bangumi:episode-index:v1:22',stale=True)
        self.catalog.public_overview.http.json.side_effect=[{'total':2,'data':[
            {'subject_id':22,'sort':1,'type':0,'airdate':'2026-12-01'}]},ProviderError()]
        with patch.object(self.catalog.public_overview,'fetch_episode_index',return_value=stale) as fallback:
            self.calendar.fetch_episode_index('22')
        fallback.assert_not_called()
        self.assertEqual(self.store.cache_get('bangumi:episode-index:v1:22',stale=True),stale)
        self.assertIsNone(self.store.cache_get('calendar:episode-coverage:22'))
        self.assertEqual(self.calendar.list('2026-11')['events'][0]['date'],'2026-11-01')

    def test_official_wrong_subject_is_rejected(self):
        self.catalog.public_overview.http.json.side_effect=None
        self.catalog.public_overview.http.json.return_value={'total':1,'data':[
            {'subject_id':23,'sort':1,'airdate':'2026-11-01'}]}
        with patch.object(self.catalog.public_overview,'fetch_episode_index',side_effect=ProviderError()):
            with self.assertRaises(ProviderError):self.calendar.fetch_episode_index('22')
        self.assertIsNone(self.store.cache_get('bangumi:episode-index:v1:22',stale=True))

    def test_official_duplicate_episode_pages_do_not_certify_coverage(self):
        self.index(ttl=-1)
        previous=self.store.cache_get('bangumi:episode-index:v1:22',stale=True)
        repeated={'subject_id':22,'id':101,'type':0,'sort':1,'airdate':'2026-12-01'}
        self.catalog.public_overview.http.json.side_effect=[
            {'total':2,'offset':0,'data':[repeated]},
            {'total':2,'offset':1,'data':[repeated]}]
        self.calendar.fetch_episode_index('22')
        self.assertEqual(self.store.cache_get('bangumi:episode-index:v1:22',stale=True),previous)
        self.assertIsNone(self.store.cache_get('calendar:episode-coverage:22'))

    def test_official_page_beyond_total_does_not_certify_coverage(self):
        self.index(ttl=-1)
        previous=self.store.cache_get('bangumi:episode-index:v1:22',stale=True)
        self.catalog.public_overview.http.json.side_effect=None
        self.catalog.public_overview.http.json.return_value={'total':1,'data':[
            {'subject_id':22,'id':number,'type':0,'sort':number,'airdate':'2026-12-01'}
            for number in (1,2)]}
        self.calendar.fetch_episode_index('22')
        self.assertEqual(self.store.cache_get('bangumi:episode-index:v1:22',stale=True),previous)
        self.assertIsNone(self.store.cache_get('calendar:episode-coverage:22'))

    def test_disabled_background_does_not_poll_or_claim_missing_episodes_complete(self):
        self.work()
        result=self.calendar.list('2026-11')
        self.assertEqual((result['complete'],result['refreshing'],result['retry_after']),(False,False,None))
        self.catalog.public_overview.http.json.assert_not_called()

    def test_current_weekday_subject_finds_old_series_without_premiere_event(self):
        now=datetime.now(timezone(timedelta(hours=8))).date()
        first=now.replace(day=1)
        stop=(first+timedelta(days=32)).replace(day=1)
        self.work(year=2001,season='冬')
        self.index(rows=[{'episode_number':42,'air_date':first.isoformat()}])
        self.catalog.config.catalog_auto_update=True
        self.catalog.public_overview.http.json.side_effect=None
        self.catalog.public_overview.http.json.return_value=[{'items':[
            {'id':22,'type':2,'air_date':'2001-01-01','air_weekday':1}]}]+[{'items':[]} for _ in range(6)]
        callbacks=[]
        with patch.object(self.catalog,'background',side_effect=lambda key,callback:callbacks.append(callback)):
            self.assertFalse(self.calendar.refresh_current_subjects(first,stop,now)['complete'])
            callbacks.pop()()
            result=self.calendar.list(first.isoformat()[:7])
        self.assertEqual([(row['episode'],row['date']) for row in result['events']],[(42,first.isoformat())])
        self.assertTrue(result['complete'])

    def test_empty_catalog_current_month_hydrates_exact_weekday_work_then_episode(self):
        first=datetime.now(timezone(timedelta(hours=8))).date().replace(day=1)
        self.catalog.config.catalog_auto_update=True
        weekly=[{'items':[{'id':22,'type':2,'name':'Weekly Anime','name_cn':'连载动画',
            'air_date':'2001-01-01','images':{'large':'https://lain.bgm.tv/cover.jpg'}}]}]+[{'items':[]} for _ in range(6)]
        def read(method,url,**kwargs):
            if url.endswith('/calendar'):return weekly
            return {'total':1,'data':[{'subject_id':22,'sort':42,'type':0,'airdate':first.isoformat()}]}
        self.catalog.public_overview.http.json.side_effect=read
        callbacks=[]
        with patch.object(self.catalog,'background',side_effect=lambda key,callback:callbacks.append(callback)):
            initial=self.calendar.list(first.isoformat()[:7])
            self.assertEqual(initial['events'],[])
            self.assertTrue(initial['refreshing'])
            callbacks.pop()()
            hydrated=self.calendar.list(first.isoformat()[:7])
            self.assertEqual(hydrated['events'],[])
            callbacks.pop()()
            final=self.calendar.list(first.isoformat()[:7])
        self.assertEqual([(row['work_id'],row['episode']) for row in final['events']],[('public:bangumi:22',42)])
        self.assertTrue(final['complete'])
        work=self.catalog.local_work('public:bangumi:22')
        self.assertEqual(work['year'],2001)
        self.assertFalse(work.get('image') or work.get('poster_url'))

    def test_current_weekday_incomplete_transport_backs_off(self):
        first=date(2026,12,1)
        self.catalog.config.catalog_auto_update=True
        self.catalog.public_overview.http.json.side_effect=IncompleteRead(b'')
        callbacks=[]
        with patch.object(self.catalog,'background',side_effect=lambda key,callback:callbacks.append(callback)):
            self.calendar.refresh_current_subjects(first,date(2027,1,1),first)
            callbacks.pop()()
            state=self.calendar.refresh_current_subjects(first,date(2027,1,1),first)
        self.assertFalse(state['complete'])
        self.assertFalse(state['refreshing'])
        self.assertEqual(state['retry_after'],900)
        self.assertEqual(callbacks,[])

    def test_official_page_ceiling_is_not_marked_complete(self):
        def page(method,url,**kwargs):
            offset=int(url.rsplit('=',1)[1])
            return {'total':2001,'offset':offset,'data':[
                {'subject_id':22,'id':number,'type':0,'sort':number,'airdate':'2026-11-01'}
                for number in range(offset+1,offset+201)]}
        self.catalog.public_overview.http.json.side_effect=page
        self.calendar.fetch_episode_index('22')
        self.assertEqual(self.catalog.public_overview.http.json.call_count,10)
        self.assertEqual(len(self.store.cache_get('bangumi:episode-index:v1:22')),2000)
        self.assertIsNone(self.store.cache_get('calendar:episode-coverage:22'))

    def scheduled_ready(self):
        self.catalog.config.catalog_auto_update=True
        self.store.cache_set('calendar:current-subjects:v1',[],7*86400)

    def test_scheduled_pages_resume_after_restart_one_subject_per_tick(self):
        now=datetime.now(timezone(timedelta(hours=8))).date()
        season=('冬','春','夏','秋')[(now.month-1)//3]
        self.work('one','22',now.year,season)
        self.work('two','23',now.year,season)
        self.scheduled_ready()
        def page(method,url,**kwargs):
            offset=int(url.rsplit('=',1)[1])
            subject=int(url.split('subject_id=')[1].split('&')[0])
            total=401 if subject==22 else 1
            return {'total':total,'offset':offset,'data':[
                {'subject_id':subject,'id':subject*10000+n,'type':0,'sort':n,'airdate':now.isoformat()}
                for n in range(offset+1,min(offset+200,total)+1)]}
        self.catalog.public_overview.http.json.side_effect=page
        with patch('mikan115.release_calendar.time.sleep'):
            result=self.calendar.refresh_scheduled()
            self.assertEqual((result['subject'],result['state']),('22','partial'))
            self.assertEqual(self.catalog.public_overview.http.json.call_count,2)
            # A new calendar instance reads the same persisted cursor.
            resumed=ReleaseCalendar(self.store,self.catalog,self.collections)
            self.assertEqual(resumed.refresh_scheduled()['subject'],'22')
            self.assertIn('offset=400',self.catalog.public_overview.http.json.call_args.args[1])
            self.assertEqual(resumed.refresh_scheduled()['subject'],'23')
        self.assertEqual(len(self.store.cache_get('bangumi:episode-index:v1:22')),401)
        self.assertTrue(self.store.cache_get('calendar:episode-coverage:22'))

    def test_valid_page_survives_outage_then_resumes_after_store_reopen(self):
        first={'total':2,'offset':0,'data':[
            {'subject_id':22,'id':101,'type':0,'sort':1,'airdate':'2026-12-01'}]}
        self.catalog.public_overview.http.json.side_effect=[first,ProviderError('UPSTREAM_UNAVAILABLE'),ProviderError('UPSTREAM_UNAVAILABLE')]
        with patch('mikan115.release_calendar.time.sleep'), patch.object(self.catalog.public_overview,'fetch_episode_index') as legacy:
            self.assertEqual(self.calendar.fetch_episode_index('22',max_pages=2),'failed')
            legacy.assert_not_called()
        reopened=Store(self.store.data)
        other=Catalog(reopened,self.catalog.config)
        self.addCleanup(other.close)
        other.public_overview.http=Mock()
        other.public_overview.http.json.return_value={'total':2,'offset':1,'data':[
            {'subject_id':22,'id':102,'type':0,'sort':2,'airdate':'2026-12-08'}]}
        reading=ReleaseCalendar(reopened,other,self.collections)
        with patch('mikan115.release_calendar.time.sleep'):
            self.assertEqual(reading.fetch_episode_index('22',max_pages=2),'updated')
        self.assertIn('offset=1',other.public_overview.http.json.call_args.args[1])
        self.assertEqual([row['air_date'] for row in reopened.cache_get('bangumi:episode-index:v1:22')],
            ['2026-12-01','2026-12-08'])

    def test_source_429_survives_restart_and_never_uses_legacy(self):
        error=ProviderError()
        error.provider_status=429
        error.retry_after='1200'
        self.catalog.public_overview.http.json.side_effect=error
        self.catalog.config.catalog_auto_update=True
        with patch.object(self.catalog.public_overview,'fetch_episode_index') as legacy:
            self.assertEqual(self.calendar.fetch_episode_index('22'),'cooldown')
            reopened=Store(self.store.data)
            restarted=ReleaseCalendar(reopened,self.catalog,self.collections)
            self.assertEqual(restarted.fetch_episode_index('23'),'cooldown')
            self.assertEqual(restarted.refresh_scheduled()['state'],'cooldown')
            legacy.assert_not_called()
        self.assertGreater(self.store.cache_get('bangumi:public-cooldown:v1')-__import__('time').time(),1190)
        self.assertEqual(self.catalog.public_overview.http.json.call_count,1)

    def test_blank_and_empty_exact_response_preserve_old_date_and_identity(self):
        self.work()
        self.index(rows=[{'episode_number':1,'bangumi_episode_id':101,'air_date':'2026-11-01'}],ttl=-1)
        self.catalog.public_overview.http.json.side_effect=None
        self.catalog.public_overview.http.json.return_value={'total':1,'data':[
            {'subject_id':22,'id':102,'type':0,'sort':1,'airdate':''}]}
        with patch('mikan115.release_calendar.time.sleep'):
            self.assertEqual(self.calendar.fetch_episode_index('22'),'undated')
            self.catalog.public_overview.http.json.return_value={'total':0,'data':[]}
            self.assertEqual(self.calendar.fetch_episode_index('22'),'undated')
        self.assertEqual(self.store.cache_get('bangumi:episode-index:v1:22')[0],
            {'episode_number':1,'bangumi_episode_id':101,'air_date':'2026-11-01'})
        self.assertIsNone(self.store.cache_get('calendar:episode-coverage:22'))
        self.assertFalse(self.calendar.list('2026-11')['complete'])

    def test_scheduled_and_request_refresh_share_network_lock(self):
        now=datetime.now(timezone(timedelta(hours=8))).date()
        self.work(year=now.year,season=('冬','春','夏','秋')[(now.month-1)//3])
        self.scheduled_ready()
        self.calendar._bangumi_lock.acquire()
        try:
            self.assertEqual(self.calendar.refresh_scheduled()['state'],'busy')
            self.assertEqual(self.calendar.fetch_episode_index('22'),'busy')
        finally:self.calendar._bangumi_lock.release()
        self.catalog.public_overview.http.json.assert_not_called()

    def test_scheduled_discovers_old_current_subject_once_weekly(self):
        now=datetime.now(timezone(timedelta(hours=8))).date()
        self.catalog.config.catalog_auto_update=True
        weekly=[{'items':[{'id':22,'type':2,'name':'Long running','name_cn':'连载',
            'air_date':'2001-01-01'}]}]+[{'items':[]} for _ in range(6)]
        def read(method,url,**kwargs):
            if url.endswith('/calendar'):return weekly
            return {'total':1,'data':[{'subject_id':22,'id':101,'sort':900,'type':0,'airdate':now.isoformat()}]}
        self.catalog.public_overview.http.json.side_effect=read
        with patch('mikan115.release_calendar.time.sleep'):
            self.assertEqual(self.calendar.refresh_scheduled()['subject'],'22')
            self.assertEqual(self.calendar.refresh_scheduled()['state'],'idle')
        self.assertEqual(self.catalog.public_overview.http.json.call_count,2)
        self.assertEqual(self.calendar.list(now.isoformat()[:7])['events'][0]['episode'],900)

    def test_scheduled_includes_next_quarter_and_excludes_inactive_old_work(self):
        now=datetime.now(timezone(timedelta(hours=8))).date()
        q=(now.month-1)//3
        self.work('old','22',2001,'冬')
        self.work('future','23',now.year+(q==3),('冬','春','夏','秋')[(q+1)%4])
        self.scheduled_ready()
        self.catalog.public_overview.http.json.side_effect=None
        self.catalog.public_overview.http.json.return_value={'total':0,'data':[]}
        self.assertEqual(self.calendar.refresh_scheduled()['subject'],'23')
        self.assertIn('subject_id=23',self.catalog.public_overview.http.json.call_args.args[1])
        self.assertEqual(self.calendar.refresh_scheduled()['state'],'idle')

    def test_exact_api_requests_are_paced(self):
        self.catalog.public_overview.http.json.side_effect=None
        self.catalog.public_overview.http.json.return_value={'total':0,'data':[]}
        with patch('mikan115.release_calendar.time.sleep') as sleep:
            self.calendar.fetch_episode_index('22')
            self.calendar.fetch_episode_index('23')
        self.assertEqual(sleep.call_count,1)
        self.assertTrue(0<sleep.call_args.args[0]<=1)

    def anilist_work(self, ident='ani', aid='88'):
        self.catalog.save_works([{'id':ident,'title':ident,'year':2026,'release_season':'秋',
            'provider_ids':{'anilist':aid}}])

    def airing_page(self, page, more, instant=None, media=88):
        instant=instant or int(datetime(2026,11,1,12,tzinfo=timezone.utc).timestamp())
        return {'data':{'Page':{'pageInfo':{'total':5000,'hasNextPage':more},'airingSchedules':[
            {'id':page,'mediaId':media,'episode':page,'airingAt':instant,
             'media':{'id':media,'type':'ANIME','isAdult':False}}]}}}

    def test_anilist_follows_has_next_across_batches_and_only_exact_local_id(self):
        self.anilist_work()
        self.catalog.config.anilist_catalog_enabled=True
        self.catalog.config.catalog_auto_update=True
        def read(method,url,**kwargs):
            page=kwargs['body']['variables']['page']
            return self.airing_page(page,page<5)
        self.catalog.anilist_catalog.http=Mock()
        self.catalog.anilist_catalog.http.json.side_effect=read
        callbacks=[]
        args=(date(2026,11,1),date(2026,12,1),timezone(timedelta(hours=8)),[],'all')
        with patch.object(self.catalog,'background',side_effect=lambda key,callback:callbacks.append(callback)):
            rows,state=self.calendar.anilist_airings(*args)
            self.assertEqual((rows,state['complete'],state['refreshing']),([],False,True))
            callbacks.pop()()
            rows,state=self.calendar.anilist_airings(*args)
            self.assertEqual(len(rows),4)
            self.assertFalse(state['complete'])
            callbacks.pop()()
            rows,state=self.calendar.anilist_airings(*args)
        self.assertEqual([ep['episode_number'] for _,ep in rows],[1,2,3,4,5])
        self.assertTrue(state['complete'])
        self.assertFalse(state['refreshing'])
        self.assertEqual(self.catalog.anilist_catalog.http.json.call_count,5)
        self.assertEqual(self.store.all("SELECT key FROM catalog_cache WHERE key LIKE '%anilist%'"),[])

    def test_anilist_user_timezone_boundaries_and_ambiguous_ids_are_not_guessed(self):
        self.anilist_work()
        self.catalog.config.anilist_catalog_enabled=True
        self.catalog.config.catalog_auto_update=True
        # Tokyo is already November while this UTC-8 user is still in October.
        instant=int(datetime(2026,11,1,0,tzinfo=timezone.utc).timestamp())
        self.catalog.anilist_catalog.http=Mock()
        self.catalog.anilist_catalog.http.json.return_value=self.airing_page(1,False,instant)
        args=(date(2026,10,1),date(2026,11,1),timezone(timedelta(hours=-8)),[],'all')
        callbacks=[]
        with patch.object(self.catalog,'background',side_effect=lambda key,callback:callbacks.append(callback)):
            self.calendar.anilist_airings(*args)
            callbacks.pop()()
            rows,state=self.calendar.anilist_airings(*args)
        self.assertEqual(self.calendar.date_in_zone(rows[0][1],args[2])[0],date(2026,10,31))
        bound=self.catalog.anilist_catalog.http.json.call_args.kwargs['body']['variables']
        self.assertEqual(bound['start']+1,int(datetime(2026,10,1,tzinfo=args[2]).timestamp()))
        self.anilist_work('ambiguous')
        self.assertEqual(self.calendar.anilist_airings(*args)[0],[])

    def test_anilist_failure_keeps_partial_rows_and_backs_off(self):
        self.anilist_work()
        self.catalog.config.anilist_catalog_enabled=True
        self.catalog.config.catalog_auto_update=True
        self.catalog.anilist_catalog.http=Mock()
        self.catalog.anilist_catalog.http.json.side_effect=[self.airing_page(1,True),ProviderError()]
        callbacks=[]
        args=(date(2026,11,1),date(2026,12,1),timezone.utc,[],'all')
        with patch.object(self.catalog,'background',side_effect=lambda key,callback:callbacks.append(callback)):
            self.calendar.anilist_airings(*args)
            callbacks.pop()()
            rows,state=self.calendar.anilist_airings(*args)
        self.assertEqual(len(rows),1)
        self.assertFalse(state['complete'])
        self.assertFalse(state['refreshing'])
        self.assertGreaterEqual(state['retry_after'],899)
        self.assertEqual(callbacks,[])

    def test_december_beijing_exact_utc_window_is_half_open(self):
        self.anilist_work()
        self.catalog.config.anilist_catalog_enabled=True
        self.catalog.config.catalog_auto_update=True
        # Beijing Dec 1 00:00 through Jan 1 00:00 is this exact UTC interval.
        start=int(datetime(2026,11,30,16,tzinfo=timezone.utc).timestamp())
        stop=int(datetime(2026,12,31,16,tzinfo=timezone.utc).timestamp())
        self.catalog.anilist_catalog.http=Mock()
        items=[self.airing_page(number,False,instant)['data']['Page']['airingSchedules'][0]
               for number,instant in enumerate((start-1,start,stop-1,stop),1)]
        self.catalog.anilist_catalog.http.json.return_value={'data':{'Page':{
            'pageInfo':{'hasNextPage':False},'airingSchedules':items}}}
        zone=timezone(timedelta(hours=8))
        args=(date(2026,12,1),date(2027,1,1),zone,[],'all')
        callbacks=[]
        with patch.object(self.catalog,'background',side_effect=lambda key,callback:callbacks.append(callback)):
            self.calendar.anilist_airings(*args)
            callbacks.pop()()
            rows,state=self.calendar.anilist_airings(*args)
        self.assertEqual([episode['episode_number'] for _,episode in rows],[2,3])
        self.assertEqual([self.calendar.date_in_zone(episode,zone)[0] for _,episode in rows],
                         [date(2026,12,1),date(2026,12,31)])
        variables=self.catalog.anilist_catalog.http.json.call_args.kwargs['body']['variables']
        self.assertEqual(variables,{'start':start-1,'stop':stop,'page':1})
        self.assertTrue(state['complete'])

    def test_anilist_personal_views_only_link_chosen_works(self):
        self.anilist_work()
        self.anilist_work('other','99')
        self.catalog.config.anilist_catalog_enabled=True
        self.catalog.config.catalog_auto_update=True
        self.catalog.anilist_catalog.http=Mock()
        first=self.airing_page(1,False)['data']['Page']['airingSchedules']
        other=self.airing_page(2,False,media=99)['data']['Page']['airingSchedules']
        self.catalog.anilist_catalog.http.json.return_value={'data':{'Page':{
            'pageInfo':{'hasNextPage':False},'airingSchedules':first+other}}}
        chosen=[self.catalog.local_work('ani')]
        args=(date(2026,11,1),date(2026,12,1),timezone.utc,chosen,'collection')
        callbacks=[]
        with patch.object(self.catalog,'background',side_effect=lambda key,callback:callbacks.append(callback)):
            self.calendar.anilist_airings(*args)
            callbacks.pop()()
            for view in ('collection','following'):
                rows,state=self.calendar.anilist_airings(*args[:-1],view)
                self.assertEqual([work['id'] for work,_ in rows],['ani'])
                self.assertEqual(self.calendar.anilist_airings(*args[:3],[],view)[0],[])
                self.assertTrue(state['complete'])

    def test_anilist_page_ceiling_remains_incomplete(self):
        self.anilist_work()
        self.catalog.config.anilist_catalog_enabled=True
        self.catalog.config.catalog_auto_update=True
        self.catalog.anilist_catalog.http=Mock()
        self.catalog.anilist_catalog.http.json.side_effect=lambda *args,**kwargs:self.airing_page(
            kwargs['body']['variables']['page'],True)
        args=(date(2026,11,1),date(2026,12,1),timezone.utc,[],'all')
        callbacks=[]
        with patch.object(self.catalog,'background',side_effect=lambda key,callback:callbacks.append(callback)):
            self.calendar.anilist_airings(*args)
            for _ in range(10):
                callbacks.pop()()
                rows,state=self.calendar.anilist_airings(*args)
        self.assertEqual(len(rows),40)
        self.assertEqual(self.catalog.anilist_catalog.http.json.call_count,40)
        self.assertEqual((state['complete'],state['refreshing'],state['retry_after']),(False,False,None))
        self.assertEqual(callbacks,[])


if __name__=='__main__':unittest.main()
