"""Calendar request cost, public cache refresh, and dated identity regressions."""
from pathlib import Path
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
        with self.store.transaction() as db:
            db.executemany('INSERT INTO users VALUES(?,?,?,0,0,0)',[(1,'one','unused'),(2,'two','unused')])

    def work(self, ident='sample', subject='22', year=2026, season='秋'):
        self.catalog.save_works([{'id':ident,'title':'作品'+ident,'year':year,'release_season':season,
                                 'provider_ids':{'bangumi':subject}}])

    def index(self, subject='22', rows=None, ttl=86400):
        self.store.cache_set('bangumi:episode-index:v1:'+subject,
                             rows if rows is not None else [{'episode_number':1,'air_date':'2026-11-01'}],ttl)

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


if __name__=='__main__':unittest.main()
