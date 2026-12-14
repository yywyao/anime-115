import contextlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from mikan115.catalog import Catalog
from mikan115.collections import Collections
from mikan115.config import Config
from mikan115.errors import AppError, ProviderError
from mikan115.release_calendar import ReleaseCalendar
from mikan115.store import Store


class CollectionAndCalendarTest(unittest.TestCase):
    def setUp(self):
        folder=tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root=Path(folder.name)
        self.store=Store(root/'data')
        self.catalog=Catalog(self.store,Config(root=root,data=root/'data'))
        self.addCleanup(self.catalog.close)
        with self.store.transaction() as db:
            db.executemany('INSERT INTO users VALUES(?,?,?,0,0,0)',((1,'a1','unused'),(2,'a2','unused')))
        self.catalog.save_works([{'id':'sample','title':'目录作品','year':2026,'release_season':'秋','provider_ids':{'bangumi':'22'}}])
        self.http=Mock()
        self.collections=Collections(self.store,self.catalog,self.http)

    def test_local_collection_and_account_update_are_isolated(self):
        self.http.json.return_value={'id':42,'username':'demo','nickname':'隔离账号','avatar':{}}
        secret='testing-private-token-22'
        self.assertTrue(self.collections.bind(1,secret)['bound'])
        self.assertNotIn(secret,str(self.collections.status(1)))
        self.assertNotIn(secret,str(self.collections.account(1)))
        self.assertFalse(self.collections.status(2)['bound'])
        self.collections.save(1,'sample',{'state':3,'rate':8,'progress':3,'tags':['放送','休闲']})
        self.assertEqual(self.collections.browse(1,term='目录',state='3')['items'][0]['rate'],8)
        self.assertEqual(self.collections.list(2),[])
        self.collections.unbind(1)
        self.assertEqual(self.collections.entry(1,'sample')['progress'],3)

    def test_bangumi_pull_reports_conflict_and_single_work_resolution_requires_opt_in(self):
        remote={'subject_id':22,'type':3,'rate':5,'ep_status':2,'tags':[],'private':True}
        self.http.json.side_effect=[{'id':42,'username':'demo'}, {'total':1,'data':[remote]},remote,remote]
        self.collections.bind(1,'testing-private-token-22')
        self.collections.save(1,'sample',{'state':3,'rate':9,'progress':2})
        result=self.collections.pull(1,0)
        self.assertEqual(result['conflicts'],['22'])
        self.assertEqual(self.collections.entry(1,'sample')['rate'],9)
        with self.assertRaisesRegex(AppError,'Bangumi 收藏已变化'):
            self.collections.synchronize(1,'sample')
        self.http.open.assert_not_called()
        adopted=self.collections.synchronize(1,'sample',use_bangumi=True)
        self.assertEqual(adopted['rate'],5)
        self.assertFalse(adopted['pending'])

    def test_push_uses_verified_episode_ids_and_never_sets_anime_ep_status(self):
        remote={'subject_id':22,'type':3,'rate':8,'ep_status':2,'tags':[],'private':True}
        missing=ProviderError();missing.provider_status=404
        self.http.json.side_effect=[{'id':42,'username':'demo'},missing,remote]
        self.http.open.side_effect=lambda *args,**kwargs:contextlib.nullcontext(object())
        self.collections.bind(1,'testing-private-token-22')
        self.collections.save(1,'sample',{'state':3,'rate':8,'progress':2})
        self.catalog.store.cache_set('bangumi:episode-index:v1:22',[{'id':1021,'episode_number':1},{'id':1022,'episode_number':2}])
        self.assertEqual(self.collections.synchronize(1,'sample')['progress'],2)
        methods=[(call.args[0],call.kwargs['body']) for call in self.http.open.call_args_list]
        self.assertNotIn('ep_status',methods[0][1])
        self.assertEqual(methods[1],('PATCH',{'episode_id':[1021,1022],'type':2}))

    def test_alias_dedup_and_provider_scales_survive_reopen(self):
        self.catalog.save_works([{'id':'alias','title':'目录作品','provider_ids':{
            'bangumi':'22','anilist':'151','mal':'404'}}])
        with self.store.transaction() as db:db.execute('INSERT INTO favorites VALUES(1,?)',('alias',))
        self.collections.save(1,'sample',{'state':3,'rate':8})
        other=Collections(Store(self.store.data),self.catalog,self.http)
        self.assertEqual(len(other.list(1)),1)
        view=other.entry(1,'alias')['local_equivalents']
        self.assertEqual((view['anilist']['state'],view['anilist']['rating']),('CURRENT',80))
        self.assertEqual((view['mal']['state'],view['mal']['rating']),('watching',8))
        self.assertEqual(view['bangumi']['state'],3)
        self.assertEqual(other.list(2),[])
        other.remove(1,'sample')
        self.assertEqual(other.list(1),[])

    def test_all_provider_states_and_unrated_entries_remain_distinct(self):
        self.catalog.save_works([{'id':'multi','title':'映射测试','provider_ids':{
            'bangumi':'23','anilist':'152','mal':'405'}}])
        for state,(ani,mal) in enumerate([('PLANNING','plan_to_watch'),('COMPLETED','completed'),
                ('CURRENT','watching'),('PAUSED','on_hold'),('DROPPED','dropped')],1):
            for rate in (0,1,10):
                self.collections.save(1,'multi',{'state':state,'rate':rate})
                view=self.collections.entry(1,'multi')['local_equivalents']
                self.assertEqual([view[p]['state'] for p in ('bangumi','anilist','mal')],[state,ani,mal])
                self.assertEqual([view[p]['rating'] for p in ('bangumi','anilist','mal')],
                                 [rate or None,rate*10 or None,rate or None])
        self.assertEqual(self.collections.list(2),[])

    def test_lost_push_response_rechecks_before_writing_again(self):
        missing=ProviderError();missing.provider_status=404
        remote={'subject_id':22,'type':3,'rate':9,'ep_status':0,'private':True}
        self.http.json.side_effect=[{'id':42,'username':'demo'},missing,remote]
        self.http.open.side_effect=ProviderError()
        self.collections.bind(1,'testing-private-token-22')
        self.collections.save(1,'sample',{'state':3,'rate':9})
        with self.assertRaises(ProviderError):self.collections.synchronize(1,'sample')
        self.assertTrue(self.collections.entry(1,'sample')['pending'])
        other=Collections(Store(self.store.data),self.catalog,self.http)
        self.assertFalse(other.synchronize(1,'sample')['pending'])
        self.http.open.assert_called_once()

    def test_outage_then_incorrect_remote_subject_keeps_local_rate(self):
        remote={'subject_id':22,'type':3,'rate':8,'ep_status':0}
        self.http.json.side_effect=[{'id':42,'username':'demo'},ProviderError(),{**remote,'subject_id':23},remote]
        self.collections.bind(1,'testing-private-token-22')
        self.collections.save(1,'sample',{'state':3,'rate':8})
        for _ in range(2):
            with self.assertRaises(ProviderError):self.collections.synchronize(1,'sample',use_bangumi=True)
            self.assertTrue(self.collections.entry(1,'sample')['pending'])
        self.assertFalse(self.collections.synchronize(1,'sample')['pending'])
        self.http.open.assert_not_called()

    def test_calendar_keeps_date_only_airings_and_converts_explicit_instants(self):
        self.collections.save(1,'sample',{'state':3,'rate':0,'progress':0})
        self.store.set_setting('calendar_timezone:1','UTC+09:00')
        self.store.cache_set('bangumi:detail:v2:22',{'id':22,'episodes':[
            {'episode_number':1,'air_date':'2026-10-06'},
            {'episode_number':2,'air_date':'2026-10-11','air_datetime':'2026-10-11T18:30:00Z'},
            {'episode_number':3,'published_at':1792001000},
        ]})
        calendar=ReleaseCalendar(self.store,self.catalog,self.collections)
        self.assertEqual([(r['episode'],r['date'],r['time']) for r in calendar.list('2026-10','collection',{'id':1})['events']],
                         [(1,'2026-10-06',None),(2,'2026-10-12','03:30')])
        self.assertEqual(calendar.list('2026-10','collection',{'id':2})['events'],[])
        with self.assertRaises(AppError):calendar.list('2026-10','collection')


if __name__=='__main__':unittest.main()
