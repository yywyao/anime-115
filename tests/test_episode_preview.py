from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock

from mikan115.batch import Batch
from mikan115.errors import ProviderError
from mikan115 import releases
from mikan115.resource_finder import ResourceFinder, EpisodeSelection
from mikan115.store import Store


def item(number=1, title='[组] 动画 S01E01 [1080p]', source='garden'):
    identity=f'{number:040x}'
    return {'resourceHash':identity,'infohash':identity,'provider':source,'sources':[source],
            'title':title,'release':releases.parse(title)}


def public_page(items, source='garden', more=True):
    return {'items':items,'status':{},'source':source,'more':more,'groups':[]}


def upstream(page=1, complete=True, titles=None):
    return {'status':'OK','pagination':{'page':page,'complete':complete},'resources':[
        {'subjectId':77,'type':'动画','title':title,'magnet':f'magnet:?xt=urn:btih:{number:040x}'}
        for number,title in (titles or [(1,'[组] 动画 S01E01 [1080p]')])]}


class EpisodePreviewTest(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.store=Store(Path(temporary.name));self.catalog=Mock();self.batch=Mock();self.http=Mock()
        self.work={'id':'work','mikan_id':'42','provider_ids':{'bangumi':'77'}}
        self.catalog.local_work.return_value=self.work
        self.catalog.browse_subject.side_effect=lambda work:work.get('provider_ids',{}).get('bangumi','')
        self.catalog.tmdb_scope.return_value=('tv','99',1,None)
        self.catalog.all_works.return_value=[self.work]
        self.catalog.current.return_value={'year':2026,'season':'秋'}
        self.catalog.mikan_resource_snapshot.return_value=([],[],'fresh')
        self.batch.candidates_from_groups.side_effect=Batch.candidates_from_groups
        self.http.json.return_value=upstream()
        self.finder=ResourceFinder(self.store,self.catalog,self.batch,self.http)
        self.finder.preview_cache.interval=0
        self.addCleanup(self.finder.close)

    def search(self,source='garden',**kwargs):
        return self.finder.search('work',None,source,1,'',episode=1,season=1,**kwargs)

    def drain(self):
        deadline=time.monotonic()+4
        while time.monotonic()<deadline:
            with self.finder._state_lock:
                pending=[entry[1] for key,entry in self.finder._inflight.items() if key[0]=='episode-preview']
            if not pending:return
            for future in pending:future.result(timeout=3)
        self.fail('background episode request did not complete')

    def test_stale_work_snapshot_returns_immediately_and_strictly_then_completes(self):
        cache=self.finder.preview_cache
        cache.put('garden','77',public_page([
            item(),item(2,'动画 S02E01'),item(3,'动画 S01E01-E12'),item(4,'动画 S01E01 [合集]')]))
        with cache._db() as db:db.execute('UPDATE snapshots SET verified=0')
        entered=threading.Event();release=threading.Event();self.addCleanup(release.set)
        def load(*_,**__):entered.set();release.wait(3);return upstream()
        self.http.json.side_effect=load
        started=time.perf_counter();result=self.search()
        self.assertLess(time.perf_counter()-started,.25)
        self.assertEqual([r['resourceHash'] for r in result['items']],[f'{1:040x}'])
        self.assertTrue(result['preview_stale']);self.assertTrue(result['preview_pending'])
        self.assertFalse(result['preview_complete']);self.assertFalse(result['more'])
        self.assertTrue(entered.wait(1));release.set();self.drain()
        self.assertTrue(self.search()['preview_complete'])
        self.assertEqual(self.http.json.call_count,1)

    def test_first_25_without_match_is_pending_not_authoritative_empty(self):
        self.finder.preview_cache.put('garden','77',public_page([item(2,'动画 S01E02')]))
        result=self.search();self.assertEqual(result['items'],[])
        self.assertEqual(result['preview_outcome'],'pending');self.assertFalse(result['preview_complete'])
        self.drain();self.assertEqual(len(self.search()['items']),1)

    def test_restart_continues_page_and_retains_submit_page(self):
        self.http.json.return_value=upstream(1,False,[(2,'动画 S01E02')])
        self.search();self.drain()
        self.finder.close()
        self.http.json.return_value=upstream(2,True)
        self.finder=ResourceFinder(self.store,self.catalog,self.batch,self.http)
        self.finder.preview_cache.interval=0
        self.addCleanup(self.finder.close)
        result=self.search();self.assertFalse(result['preview_complete']);self.assertFalse(result['more'])
        self.drain();result=self.search()
        self.assertTrue(result['preview_complete']);self.assertEqual(result['items'][0]['preview_page'],2)
        self.assertIn('page=2',self.http.json.call_args.args[1])
        self.assertEqual(self.http.json.call_count,2)

    def test_incomplete_and_failure_preserve_success_but_true_empty_is_distinct(self):
        self.search();self.drain();old=self.search()
        self.http.json.return_value={'status':'OK','pagination':{'page':1,'complete':False},'resources':[]}
        self.search(refresh=True);self.drain();failed=self.search()
        self.assertEqual(failed['items'],old['items']);self.assertFalse(failed['preview_complete'])
        self.assertEqual(failed['preview_outcome'],'backoff')
        with self.finder.preview_cache._db() as db:
            db.execute('UPDATE providers SET next_allowed=0');db.execute('UPDATE episode_targets SET due=0')
        self.http.json.return_value={'status':'OK','pagination':{'page':1,'complete':True},'resources':[]}
        self.search();self.drain();empty=self.search()
        self.assertEqual(empty['items'],[]);self.assertTrue(empty['preview_complete'])
        self.assertEqual(empty['preview_outcome'],'empty')

    def test_retry_after_is_persisted_and_polling_never_retries_early(self):
        error=ProviderError();error.provider_status=429;error.retry_after='1800'
        self.http.json.side_effect=error
        self.search();self.drain()
        for _ in range(5):
            result=self.search();self.assertGreaterEqual(result['preview_retry_after'],1798)
            self.assertFalse(result['preview_complete']);self.assertEqual(result['preview_outcome'],'backoff')
        self.assertEqual(self.http.json.call_count,1)

    def test_concurrent_clicks_share_one_request_and_plain_interval_is_not_error(self):
        self.finder.preview_cache.interval=2
        entered=threading.Event();release=threading.Event();self.addCleanup(release.set)
        def load(*_,**__):entered.set();release.wait(3);return upstream()
        self.http.json.side_effect=load
        with ThreadPoolExecutor(5) as pool:
            results=list(pool.map(lambda _:self.search(),range(5)))
        self.assertTrue(entered.wait(1));self.assertTrue(all(not r['status'] for r in results))
        release.set();self.drain();self.assertEqual(self.http.json.call_count,1)
        self.assertTrue(self.search()['preview_complete'])

    def test_changed_source_and_season_never_reuse_old_episode(self):
        self.search();self.drain();self.assertTrue(self.search()['items'])
        self.work['provider_ids']['bangumi']='88'
        self.http.json.side_effect=ProviderError()
        self.assertEqual(self.search()['items'],[]);self.drain()
        self.assertIsNone(self.finder.preview_cache.get('garden','88',scope=['episode-v1',1,1,1,[]]))
        self.work['provider_ids']['bangumi']='77'
        self.catalog.tmdb_scope.return_value=('tv','99',2,None)
        result=self.finder.search('work',None,'garden',1,'',episode=1,season=2)
        self.assertEqual(result['items'],[]);self.assertFalse(result['preview_complete'])
        self.drain()

    def test_new_public_hash_invalidates_only_matching_source_and_rewarm(self):
        self.search();self.drain();self.assertTrue(self.search()['preview_complete'])
        self.finder.observe_public_releases('garden','77',['b'*40])
        result=self.search();self.assertFalse(result['preview_complete']);self.drain()
        self.assertEqual(self.http.json.call_count,2)
        self.assertTrue(self.search()['preview_complete'])

    def test_partial_refresh_does_not_keep_obsolete_results_forever(self):
        self.search();self.drain();self.assertTrue(self.search()['items'])
        self.http.json.return_value=upstream(1,False,[(2,'动画 S01E02')])
        self.search(refresh=True);self.drain()
        partial=self.finder.preview_cache.get('garden','77',scope=['episode-v1',1,1,1,[]])
        self.assertTrue(partial['items']);self.assertFalse(partial['preview_complete'])
        # A new complete empty page replaces the previous complete snapshot;
        # the previous successful row is only a temporary fallback while scanning.
        self.http.json.return_value={'status':'OK','pagination':{'page':2,'complete':True},'resources':[]}
        self.search();self.drain();result=self.search()
        self.assertEqual(result['items'],[]);self.assertTrue(result['preview_complete'])

    def test_mikan_history_one_group_per_step_and_original_group_recheck(self):
        base={'subgroupId':'10','subgroupName':'组','expandable':True,
              'resources':[{'resourceHash':'b'*40,'title':'动画 S01E01-E12'}]}
        history={**base,'resources':base['resources']+[{'resourceHash':'a'*40,'title':'动画 S01E01'}]}
        self.catalog.mikan_resource_snapshot.side_effect=lambda bid,group,**kw:([history] if group else [base],[base],'fresh')
        first=self.search('mikan');self.assertFalse(first['preview_complete']);self.drain()
        self.assertEqual(self.catalog.mikan_resource_snapshot.call_count,1)
        self.search('mikan');self.drain();result=self.search('mikan')
        self.assertTrue(result['preview_complete']);self.assertEqual(len(result['items']),1)
        row=result['items'][0];self.assertEqual(row['preview_group'],'10')
        _,checked,_,_,_=self.finder.workset(self.work,'42','mikan',row['preview_page'],'',
            group=row['preview_group'],selection=EpisodeSelection(1,1,1),recheck=True)
        self.assertIn(row['resourceHash'],[r['resource']['resourceHash'] for r in checked])
        self.assertNotIn('magnetUrl',row);self.assertNotIn('torrentUrl',row)

    def test_paused_queue_has_no_network_and_background_worker_resumes(self):
        self.finder.preview_cache.set_paused(True)
        result=self.search();self.assertEqual(result['preview_outcome'],'paused')
        self.http.json.assert_not_called()
        self.finder.preview_cache.set_paused(False)
        self.finder.warm_public_previews(source='garden');self.drain()
        self.assertTrue(self.search()['preview_complete']);self.http.json.assert_called_once()

    def test_local_increment_requests_only_affected_source_and_deduplicates_hash(self):
        row={'resourceHash':f'{1:040x}','title':'动画 S01E01',
             'magnetUrl':f'magnet:?xt=urn:btih:{1:040x}'}
        group={'subgroupId':'10','subgroupName':'组','expandable':False,'resources':[row]}
        self.catalog.mikan_resource_snapshot.return_value=([group],[group],'fresh')
        self.search('all');self.drain();result=self.search('all')
        self.assertEqual(len(result['items']),1)
        self.assertEqual(set(result['items'][0]['sources']),{'mikan','garden'})
        self.http.json.reset_mock();self.catalog.mikan_resource_snapshot.reset_mock()
        self.finder.observe_public_releases('garden','77',['b'*40])
        self.finder.warm_public_previews(source='garden');self.drain()
        self.http.json.assert_called_once();self.catalog.mikan_resource_snapshot.assert_not_called()
        self.assertNotIn('episode_previous_items',self.search('garden'))

    def test_unmapped_sources_are_not_authoritative_empty_and_never_fetched(self):
        self.work.pop('mikan_id');self.work['provider_ids']={}
        result=self.search('all')
        self.assertEqual(result['preview_outcome'],'unmapped')
        self.assertFalse(result['preview_complete']);self.assertFalse(result['preview_pending'])
        self.http.json.assert_not_called();self.catalog.mikan_resource_snapshot.assert_not_called()

    def test_combined_episode_stays_ready_when_other_source_is_unmapped(self):
        self.work.pop('mikan_id')
        self.search('all');self.drain()
        result=self.search('all')
        self.assertEqual(result['preview_outcome'],'ready')
        self.assertTrue(result['preview_complete'])
        self.assertTrue(result['items'])
        self.assertEqual(result['status'],{'mikan':'尚未关联蜜柑'})
        self.assertEqual(result['preview_sources']['mikan']['preview_outcome'],'unmapped')
        self.assertEqual(result['preview_sources']['garden']['preview_outcome'],'ready')
        self.assertTrue(result['preview_cached'])
        self.http.json.assert_called_once()
        self.catalog.mikan_resource_snapshot.assert_not_called()

    def test_combined_episode_distinguishes_incomplete_scan_from_source_failure(self):
        selection=EpisodeSelection(8,2,8)
        combine=ResourceFinder._episode_preview
        mikan_item=item(1,'[组] 动画 S02E08 [1080p]','mikan')
        garden_item=item(2,'[组] 动画 S02E08 [1080p]','garden')
        def part(outcome,rows=(),*,complete=False,pending=False):
            return {'items':list(rows),'page':1,'more':False,'status':{},'groups':[],
                    'source':outcome,'preview_scope':'episode','preview_complete':complete,
                    'preview_pending':pending,'preview_cached':True,'preview_outcome':outcome,
                    'preview_retry_after':2}
        cases=[
            ('incomplete-ready',[part('ready',[mikan_item]),part('ready',[garden_item])],'ready',False),
            ('pending-ready',[part('pending',pending=True),part('ready',[garden_item])],'ready',False),
            ('failed',[part('fetch_failed'),part('pending',pending=True)],'fetch_failed',False),
            ('backoff',[part('backoff'),part('pending',pending=True)],'backoff',False),
            ('unmapped',[part('unmapped'),part('unmapped')],'unmapped',False),
        ]
        for name,parts,expected_outcome,expected_complete in cases:
            with self.subTest(case=name):
                self.finder._episode_preview=Mock(side_effect=parts)
                result=combine(self.finder,self.work,'42','all',selection)
                self.assertEqual(result['preview_outcome'],expected_outcome)
                self.assertEqual(result['preview_complete'],expected_complete)
                self.assertEqual(result['preview_sources']['mikan']['preview_outcome'],parts[0]['preview_outcome'])
                self.assertEqual(result['preview_sources']['garden']['preview_outcome'],parts[1]['preview_outcome'])


if __name__=='__main__':unittest.main()
