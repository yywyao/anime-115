from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock

from mikan115.errors import AppError, ProviderError
from mikan115.batch import Batch
from mikan115 import releases
from mikan115.resource_finder import EpisodeSelection, ResourceFinder
from mikan115.store import Store


def response(infohash='a', subject=77):
    return {'status':'OK','pagination':{'page':1,'complete':True},'resources':[
        {'subjectId':subject,'title':'[组] 动画 S02E01 [1080p]',
         'magnet':'magnet:?xt=urn:btih:'+infohash*40}]}


class ResourceFinderCacheTest(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.store=Store(Path(temporary.name));self.catalog=Mock();self.batch=Mock();self.http=Mock()
        self.catalog.browse_subject.return_value='77'
        self.catalog.mikan_resource_snapshot.return_value=([],[],'cached')
        self.batch.candidates_from_groups.return_value=[]
        self.http.json.return_value=response()
        self.finder=ResourceFinder(self.store,self.catalog,self.batch,self.http)
        self.addCleanup(self.finder.close)

    def test_availability_keeps_exact_resource_ids_through_outage(self):
        self.http.json.return_value['resources'][0]['type']='动画'
        self.http.json.return_value['resources'].append(dict(type='动画',subjectId=33,magnet='not a magnet'))
        self.assertEqual(self.finder.available_subjects(),{'garden':['77'],'mikan':[]})
        with self.store.transaction() as db:
            db.execute("UPDATE catalog_cache SET expires_at=0")
        self.http.json.side_effect=ProviderError('UPSTREAM_UNAVAILABLE','offline')
        self.assertEqual(self.finder.available_subjects()['garden'],['77'])
        self.assertEqual(self.finder.available_subjects()['garden'],['77'])
        self.assertEqual(self.http.json.call_count,2)

    def test_cold_index_does_not_fabricate_empty_rankings_on_failure(self):
        self.http.json.side_effect=ProviderError('UPSTREAM_UNAVAILABLE','offline')
        for _ in range(2):
            with self.assertRaises(AppError) as error:self.finder.available_subjects()
            self.assertEqual(error.exception.code,'RESOURCE_INDEX_UNAVAILABLE')
        self.assertEqual(self.http.json.call_count,1)

    def expire_garden(self):
        with self.store.transaction() as db:
            db.execute("UPDATE catalog_cache SET expires_at=0 WHERE key LIKE 'anime-garden:v1:%'")

    def pending_garden(self):
        with self.finder._state_lock:
            return [entry[1] for key,entry in self.finder._inflight.items() if key[0]=='garden']

    def test_split_episode_and_confirmed_ranges_use_both_numbering_systems(self):
        self.catalog.tmdb_scope.return_value=('tv','99',1,None)
        work={'id':'catalog~77','mikan_id':'42'}
        with self.store.transaction() as conn:
            conn.executemany('''INSERT INTO episode_mappings(work_id,bangumi_subject_id,bangumi_episode_id,
                bangumi_episode_number,tmdb_id,tmdb_season_number,tmdb_episode_number,source,confidence,manual,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)''', [
                (work['id'],'77','101',13,'99',2,1,'open-ani','verified',0,1),
                (work['id'],'77','102',14,'99',2,2,'manual','verified',1,1),
            ])
        selection=self.finder.episode_selection(work,'13','2','101')
        self.assertEqual(selection,EpisodeSelection(13,2,1,(13,14)))
        def candidate(title):return {'title':title,'release':releases.parse(title),'resource':{}}
        rows=self.finder.episode_items([candidate(title) for title in
            ['S01E13','S02E01-E03','EP13-EP14','EP13-EP15','EP16']],selection)
        self.assertEqual([row['title'] for row in rows],['S02E01-E03','EP13-EP14','EP13-EP15'])
        self.assertEqual([row['resource'].get('inventory_episodes') for row in rows],[[1,2,3],[1,2],None])
        self.assertTrue(rows[2]['resource']['episode_review_required'])
        with self.assertRaises(AppError):self.finder.episode_selection(work,'14','2','101')
        with self.assertRaises(AppError):self.finder.episode_selection(work,'13','2','200')

    def test_episode_filter_checks_history_before_paging_and_merges_provider_hash(self):
        old='[组] 动画 S02E01-E03 [1080p]'
        magnet='magnet:?xt=urn:btih:'+'a'*40
        row={'resourceHash':'a'*40,'title':old,'magnetUrl':magnet}
        current={'subgroupId':'10','subgroupName':'组','expandable':True,'resources':[
            {'resourceHash':f'{n:040x}','title':f'[组] 动画 S02E{n}'} for n in range(60,100)]}
        older={**current,'resources':[*current['resources'],row]}
        self.catalog.mikan_resource_snapshot.side_effect=lambda _bid,sg,**_: ([older] if sg else [current],[current],'fresh')
        self.batch.candidates_from_groups.side_effect=Batch.candidates_from_groups
        upstream=response()
        upstream['resources'][0]['title']=old
        self.http.json.return_value=upstream
        scope=EpisodeSelection(2,2,2)
        result=self.finder.workset({'mikan_id':'42'},'42','all',1,'',selection=scope)
        self.assertEqual([item['key'] for item in result[1]],['a'*40])
        self.assertEqual(result[1][0]['resource']['sources'],['mikan','garden'])
        self.assertEqual(result[1][0]['release']['episodes'],[1,2,3])
        self.assertEqual(self.catalog.mikan_resource_snapshot.call_count,2)
        self.assertIn('pageSize=100',self.http.json.call_args.args[1])
        self.finder.workset({'mikan_id':'42'},'42','all',1,'',selection=scope)
        self.assertEqual(self.catalog.mikan_resource_snapshot.call_count,2)

    def test_cold_same_page_requests_coalesce_without_duplicate_provider_calls(self):
        entered=threading.Event();release=threading.Event();self.addCleanup(release.set)
        def fetch(*args,**kwargs):entered.set();self.assertTrue(release.wait(4));return response()
        self.http.json.side_effect=fetch
        with ThreadPoolExecutor(2) as pool:
            first=pool.submit(self.finder.workset,{},'42','all',1,'')
            self.assertTrue(entered.wait(1))
            second=pool.submit(self.finder.workset,{},'42','all',1,'')
            release.set();self.assertEqual(first.result(),second.result())
        self.assertEqual(self.http.json.call_count,1)
        self.assertEqual(self.catalog.mikan_resource_snapshot.call_count,1)

    def test_stale_garden_is_immediate_and_refreshed_data_appears_on_next_read(self):
        self.finder.garden('77',1,'');self.expire_garden()
        entered=threading.Event();release=threading.Event();self.addCleanup(release.set)
        def fetch(*args,**kwargs):entered.set();self.assertTrue(release.wait(4));return response('b')
        self.http.json.side_effect=fetch
        started=time.perf_counter();rows,_,notice=self.finder.garden('77',1,'')
        self.assertLess(time.perf_counter()-started,.5)
        self.assertEqual(rows[0]['key'],'a'*40);self.assertEqual(notice,'使用缓存')
        self.assertTrue(entered.wait(1));pending=self.pending_garden();release.set()
        for future in pending:future.result(2)
        self.assertEqual(self.finder.garden('77',1,'')[0][0]['key'],'b'*40)

    def test_stale_garden_failure_preserves_cache_and_uses_backoff(self):
        self.finder.garden('77',1,'');self.expire_garden()
        self.http.json.side_effect=ProviderError()
        rows,_,notice=self.finder.garden('77',1,'')
        self.assertEqual((rows[0]['key'],notice),('a'*40,'使用缓存'))
        for future in self.pending_garden():
            with self.assertRaises(ProviderError):future.result(2)
        self.finder.garden('77',1,'')
        self.assertEqual(self.http.json.call_count,2)

    def test_explicit_refresh_bypasses_page_and_provider_cache(self):
        first=self.finder.workset({},'42','garden',1,'')
        self.http.json.return_value=response('b')
        self.assertEqual(self.finder.workset({},'42','garden',1,''),first)
        refreshed=self.finder.workset({},'42','garden',1,'',refresh=True)
        self.assertEqual(refreshed[1][0]['key'],'b'*40)
        self.assertEqual(self.http.json.call_count,2)

    def test_cached_public_page_cannot_be_mutated_by_preview_callers(self):
        first=self.finder.workset({},'42','garden',1,'')
        first[1][0]['resource']['sources'].append('forged')
        self.assertEqual(self.finder.workset({},'42','garden',1,'')[1][0]['resource']['sources'],['garden'])

    def test_recheck_propagates_garden_failure_instead_of_returning_stale(self):
        self.finder.workset({},'42','garden',1,'')
        self.http.json.side_effect=ProviderError()
        with self.assertRaises(ProviderError):self.finder.workset({},'42','garden',1,'',recheck=True)
        self.assertEqual(self.http.json.call_count,2)

    def test_recheck_propagates_mikan_failure_and_rejects_stale_snapshot(self):
        self.catalog.mikan_resource_snapshot.side_effect=ProviderError()
        with self.assertRaises(ProviderError):self.finder.workset({},'42','mikan',1,'',recheck=True)
        self.catalog.mikan_resource_snapshot.side_effect=None
        self.catalog.mikan_resource_snapshot.return_value=([],[],'stale')
        with self.assertRaises(ProviderError):self.finder.workset({},'42','mikan',1,'',recheck=True)

    def test_recheck_does_not_join_or_get_overwritten_by_late_stale_fetch(self):
        self.finder.garden('77',1,'');self.expire_garden()
        entered=threading.Event();release=threading.Event();self.addCleanup(release.set)
        def fetch(*args,**kwargs):
            if threading.current_thread().name=='resource-refresh':
                entered.set();self.assertTrue(release.wait(4));return response('b')
            return response('c')
        self.http.json.side_effect=fetch
        self.finder.garden('77',1,'');self.assertTrue(entered.wait(1));pending=self.pending_garden()
        strict=self.finder.garden('77',1,'',recheck=True)
        self.assertEqual(strict[0][0]['key'],'c'*40)
        release.set()
        for future in pending:future.result(2)
        self.assertEqual(self.finder.garden('77',1,'')[0][0]['key'],'c'*40)

    def test_independent_providers_run_concurrently(self):
        mikan_entered=threading.Event();garden_entered=threading.Event()
        def mikan(*args,**kwargs):
            mikan_entered.set();self.assertTrue(garden_entered.wait(2));return [],[],'fresh'
        def garden(*args,**kwargs):
            garden_entered.set();self.assertTrue(mikan_entered.wait(2));return response()
        self.catalog.mikan_resource_snapshot.side_effect=mikan;self.http.json.side_effect=garden
        self.assertEqual(len(self.finder.workset({},'42','all',1,'')[1]),1)

    def test_total_provider_concurrency_is_bounded(self):
        lock=threading.Lock();active=0;maximum=0
        def fetch(*args,**kwargs):
            nonlocal active,maximum
            with lock:active+=1;maximum=max(maximum,active)
            time.sleep(.025)
            with lock:active-=1
            return response()
        self.http.json.side_effect=fetch
        with ThreadPoolExecutor(8) as pool:
            results=list(pool.map(lambda n:self.finder.garden(str(n+1),1,''),range(8)))
        self.assertLessEqual(maximum,4);self.assertEqual(len(results),8)

    def test_wrong_subject_and_unverified_hash_never_enter_results(self):
        self.http.json.return_value=response(subject=78)
        self.assertEqual(self.finder.workset({},'42','garden',1,'')[1],[])
        invalid=response();invalid['resources'][0]['magnet']='magnet:?xt=urn:btih:invalid'
        self.http.json.return_value=invalid
        self.assertEqual(self.finder.workset({},'42','garden',1,'',refresh=True)[1],[])

    def test_page_filters_do_not_modify_public_source_cache_or_trigger_more_fetches(self):
        first=self.finder.workset({},'42','garden',1,'')
        # Presentation/rule filtering happens on copies of the same public page.
        selected=[row for row in first[1] if row['release'].get('resolution')=='1080p']
        selected.clear()
        self.assertEqual(len(self.finder.workset({},'42','garden',1,'')[1]),1)
        self.http.json.assert_called_once()

    def test_search_requires_matching_source_and_boolean_refresh(self):
        self.catalog.local_work.return_value={'id':'work','mikan_id':'42'}
        with self.assertRaises(AppError):self.finder.search('work','43','garden',1,'')
        with self.assertRaises(AppError):self.finder.search('work','42','garden',1,'',refresh='1')

    def test_recheck_rejects_mismatched_explicit_work_source_before_network(self):
        with self.assertRaises(AppError):
            self.finder.workset({'mikan_id':'42'},'43','all',1,'',recheck=True)
        self.http.json.assert_not_called();self.catalog.mikan_resource_snapshot.assert_not_called()

    def test_failed_explicit_refresh_retains_previous_results_with_notice(self):
        old=self.finder.workset({},'42','garden',1,'')
        self.http.json.side_effect=ProviderError()
        refreshed=self.finder.workset({},'42','garden',1,'',refresh=True)
        self.assertEqual(refreshed[1],old[1]);self.assertEqual(refreshed[3]['garden'],'使用缓存')

    def test_mikan_explicit_refresh_revalidates_provider_snapshot(self):
        self.finder.workset({},'42','mikan',1,'')
        self.finder.workset({},'42','mikan',1,'',refresh=True)
        self.assertTrue(self.catalog.mikan_resource_snapshot.call_args.kwargs['recheck'])
        self.assertEqual(self.catalog.mikan_resource_snapshot.call_count,2)


if __name__=='__main__':unittest.main()
