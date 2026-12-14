from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
import random
import sqlite3
import string
import tempfile
import threading
import time
import unittest
import zlib
from unittest.mock import Mock

from mikan115.errors import ProviderError
from mikan115.resource_finder import ResourceFinder
from mikan115.resource_preview import PublicPreviewCache
from mikan115.store import Store


def page(source='garden', number=1):
    identity=f'{number:040x}'
    return {'items':[{'resourceHash':identity,'infohash':identity,'provider':source,'sources':[source],
                     'title':'[组] 公开动画 S01E01 [1080p]','release':{'episodes':[1],'resolution':'1080p'}}],
            'more':False,'status':{},'source':source,'groups':[]}


def garden_page(number=1, subject=77):
    return {'status':'OK','pagination':{'page':1,'complete':True},'resources':[
        {'subjectId':subject,'type':'动画','title':'[组] 公开动画 S01E01 [1080p]',
         'magnet':f'magnet:?xt=urn:btih:{number:040x}'}]}


class PreviewDiskTest(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.path=Path(temporary.name)/'public.sqlite'
        self.now=1000000
        self.cache=PublicPreviewCache(self.path,clock=lambda:self.now)

    def test_compressed_allowlist_omits_private_fields_and_download_authority(self):
        result=page()
        result['cookie']='private'
        result['items'][0].update(magnetUrl='private',torrentUrl='private',user_id=99,inventory={'secret':'private'})
        result['items'][0].update(size='1 GiB',sizeBytes=1073741824,isBatch=False,subgroupId='10',subgroupName='公开组')
        result['items'][0]['release']['authorization']='private'
        result['items'][0]['release']['episodes'].append({'secret':'private'})
        self.assertTrue(self.cache.put('garden','77',result))
        cached=self.cache.get('garden','77')
        self.assertNotIn('private',json.dumps(cached))
        self.assertEqual(cached['items'][0]['release']['episodes'],[1])
        for field in ('size','sizeBytes','isBatch','subgroupId','subgroupName'):
            self.assertEqual(cached['items'][0][field],result['items'][0][field])
        self.assertEqual(cached['preview_outcome'],'ready')
        stats=self.cache.stats()
        self.assertGreater(stats['raw_bytes'],stats['compressed_bytes'])
        self.assertEqual(stats['disk_bytes'],self.path.stat().st_size)
        self.assertLessEqual(stats['disk_bytes'],stats['budget_bytes'])

    def test_seven_day_expiry_and_one_day_true_empty_marker(self):
        self.cache.put('garden','77',page())
        self.now+=7*86400-1
        self.assertIsNotNone(self.cache.get('garden','77'))
        self.now+=1
        self.assertIsNone(self.cache.get('garden','77'))
        self.assertTrue(self.cache.get('garden','77',stale=True)['preview_stale'])
        empty={**page(),'items':[]}
        self.cache.put('garden','88',empty)
        self.assertEqual(self.cache.get('garden','88')['preview_outcome'],'empty')
        self.now+=86400
        self.assertIsNone(self.cache.get('garden','88'))

    def test_expired_pages_are_sparse_audits_and_empty_never_periodically_retries(self):
        candidates=[{'source':'garden','source_id':str(n),'work_id':str(n)} for n in range(1,5)]
        self.cache.reconcile(candidates)
        for n in range(1,5):self.cache.put('garden',str(n),{**page(number=n),'items':[] if n==4 else page(number=n)['items']})
        self.now+=8*86400
        self.assertEqual(self.cache.due(),[])
        audit=self.cache.audit_due('garden')
        self.assertEqual(len(audit),1)
        self.assertNotEqual(audit[0]['source_id'],'4')
        self.assertEqual(self.cache.audit_due('garden'),[])
        restarted=PublicPreviewCache(self.path,clock=lambda:self.now)
        self.assertEqual(restarted.audit_due('garden'),[])
        self.now+=6*3600
        self.assertEqual(len(restarted.audit_due('garden')),1)
        self.assertEqual(restarted.stats()['fresh'],0)

    def test_unchanged_reconcile_makes_no_database_writes(self):
        candidates=[{'source':'garden','source_id':str(n),'work_id':str(n)} for n in range(1,101)]
        self.cache.reconcile(candidates)
        with closing(sqlite3.connect(self.path)) as observer:
            version=observer.execute('PRAGMA data_version').fetchone()[0]
            self.cache.reconcile(candidates)
            self.assertEqual(observer.execute('PRAGMA data_version').fetchone()[0],version)

    def test_failure_and_429_backoff_persist_across_restart_without_losing_success(self):
        self.cache.put('garden','77',page())
        error=ProviderError();error.provider_status=429;error.retry_after='1200'
        self.cache.failed('garden','77',error)
        restarted=PublicPreviewCache(self.path,clock=lambda:self.now)
        self.assertFalse(restarted.permit('garden'))
        self.assertTrue(restarted.permit('mikan'))
        self.assertEqual(restarted.get('garden','77')['items'],self.cache.get('garden','77')['items'])
        self.now+=1199
        self.assertFalse(restarted.permit('garden'))
        self.now+=1
        self.assertTrue(restarted.permit('garden'))

    def test_http_date_retry_after_is_respected(self):
        from email.utils import formatdate
        error=ProviderError();error.provider_status=429;error.retry_after=formatdate(self.now+1700,usegmt=True)
        self.cache.failed('garden','77',error)
        self.assertGreaterEqual(self.cache.status()['providers']['garden']['next_allowed'],self.now+1700)

    def test_pause_and_queue_restart_partial_observation_and_generation(self):
        candidate={'source':'garden','source_id':'77','work_id':'work'}
        self.cache.reconcile([candidate])
        self.assertTrue(self.cache.observe('garden','77',['a'*40,'b'*40]))
        generation=self.cache.generation('garden','77')
        self.cache.put('garden','77',page(),generation=generation)
        self.assertFalse(self.cache.observe('garden','77',['a'*40]))
        self.assertEqual(self.cache.due(),[])
        self.assertTrue(self.cache.observe('garden','77',['c'*40]))
        # An update arriving during a fetch must survive that fetch's completion.
        self.cache.put('garden','77',page(),generation=generation)
        self.assertEqual(len(self.cache.due()),1)
        self.cache.set_paused(True)
        restarted=PublicPreviewCache(self.path,clock=lambda:self.now)
        self.assertTrue(restarted.status()['paused'])
        self.assertEqual(restarted.due()[0]['source_id'],'77')
        restarted.reconcile([])
        self.assertEqual(restarted.due(),[])
        self.assertIsNotNone(restarted.get('garden','77'))

    def test_budget_uses_database_bytes_and_evicts_compressed_payloads(self):
        cache=PublicPreviewCache(self.path.parent/'bounded.sqlite',budget=128*1024,clock=lambda:self.now)
        rng=random.Random(1)
        for ident in range(1,70):
            result=page(number=ident)
            result['items']=[{**page(number=ident*100+n)['items'][0],
                             'title':''.join(rng.choices(string.ascii_letters,k=500))} for n in range(25)]
            self.assertTrue(cache.put('garden',str(ident),result))
            self.assertLessEqual(cache.disk_bytes(),cache.budget)
            self.now+=1
        self.assertLess(cache.stats()['snapshots'],69)
        self.assertIsNotNone(cache.get('garden','69'))
        self.assertIsNone(cache.get('garden','1'))

    def test_invalid_failed_or_oversize_page_cannot_replace_success(self):
        self.cache.put('garden','77',page())
        with self.assertRaises(ValueError):self.cache.put('garden','77',{**page(),'status':{'garden':'error'}})
        with self.assertRaises(ValueError):self.cache.put('garden','77',page('mikan'))
        self.assertEqual(self.cache.stats()['snapshots'],1)
        self.assertNotEqual(self.cache.key('mikan','77'),self.cache.key('garden','77'))
        self.assertNotEqual(self.cache.key('garden','78'),self.cache.key('garden','77'))

    def test_corrupt_compressed_or_wrong_shape_snapshot_is_a_miss(self):
        self.cache.put('garden','77',page())
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('UPDATE snapshots SET payload=?,raw_bytes=2',(zlib.compress(b'[]'),))
            db.commit()
        self.assertIsNone(self.cache.get('garden','77'))
        with closing(sqlite3.connect(self.path)) as db:
            db.execute('UPDATE snapshots SET payload=?',(b'not zlib',))
            db.commit()
        self.assertIsNone(self.cache.get('garden','77'))


class PreviewFinderTest(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.store=Store(Path(temporary.name));self.catalog=Mock();self.batch=Mock();self.http=Mock()
        self.work={'id':'work','mikan_id':'42','provider_ids':{'bangumi':'77'},'year':2026,'release_season':'秋'}
        self.catalog.local_work.side_effect=lambda ident:self.work
        self.catalog.browse_subject.side_effect=lambda work:(work.get('provider_ids') or {}).get('bangumi','')
        self.catalog.all_works.return_value=[self.work]
        self.catalog.current.return_value={'year':2026,'season':'秋'}
        self.catalog.mikan_resource_snapshot.return_value=([],[],'fresh')
        self.batch.candidates_from_groups.return_value=[]
        self.http.json.return_value=garden_page()
        self.finder=ResourceFinder(self.store,self.catalog,self.batch,self.http)
        self.finder.preview_cache.interval=0
        self.addCleanup(self.finder.close)

    def search(self,source='garden',**kwargs):
        return self.finder.search('work',None,source,1,'',**kwargs)

    def test_disk_hit_and_alias_bypass_upstream_but_submit_rechecks(self):
        self.assertEqual(self.search()['preview_outcome'],'ready')
        self.http.json.reset_mock()
        self.assertTrue(self.search()['preview_cached'])
        self.work['id']='alias'
        self.assertTrue(self.search()['preview_cached'])
        self.http.json.assert_not_called()
        self.finder.workset(self.work,'42','garden',1,'',recheck=True)
        self.http.json.assert_called_once()
        # Preview acquisition itself does not duplicate uncompressed provider cache.
        self.assertEqual(len(self.store.all("SELECT key FROM catalog_cache WHERE key LIKE 'anime-garden:%'")),1)

    def test_combined_preview_keeps_ready_source_when_other_source_is_unmapped(self):
        self.work.pop('mikan_id')
        result=self.search('all')
        self.assertEqual(result['preview_outcome'],'ready')
        self.assertEqual(len(result['items']),1)
        self.assertEqual(result['status'],{'mikan':'尚未关联蜜柑'})
        self.assertEqual(result['preview_sources']['mikan']['preview_outcome'],'unmapped')
        self.assertEqual(result['preview_sources']['garden']['preview_outcome'],'ready')
        self.assertFalse(result['preview_cached'])
        self.http.json.assert_called_once()
        self.catalog.mikan_resource_snapshot.assert_not_called()
        cached=self.search('all')
        self.assertEqual(cached['preview_outcome'],'ready')
        self.assertTrue(cached['preview_cached'])
        self.http.json.assert_called_once()

    def test_combined_preview_outcome_prefers_displayable_ready_source(self):
        cases=[
            ({'ready','unmapped'},True,'ready'),
            ({'ready','fetch_failed'},True,'ready'),
            ({'ready','backoff'},True,'ready'),
            ({'unmapped'},False,'unmapped'),
            ({'unmapped','backoff'},False,'backoff'),
            ({'unmapped','empty'},False,'empty'),
            ({'fetch_failed'},True,'fetch_failed'),
        ]
        for outcomes,has_items,expected in cases:
            with self.subTest(outcomes=outcomes,has_items=has_items):
                parts=[{'preview_outcome':outcome} for outcome in outcomes]
                self.assertEqual(self.finder._combined_preview_outcome(parts,has_items),expected)

    def test_preview_live_read_does_not_write_old_uncompressed_cache(self):
        self.search()
        self.assertEqual(self.store.all("SELECT key FROM catalog_cache WHERE key LIKE 'anime-garden:%'"),[])

    def test_failed_refresh_preserves_old_list_and_retry_after(self):
        old=self.search()
        error=ProviderError();error.provider_status=429;error.retry_after='1800'
        self.http.json.side_effect=error
        result=self.search(refresh=True)
        self.assertEqual(result['items'],old['items'])
        self.assertEqual(result['preview_outcome'],'fetch_failed')
        self.assertGreaterEqual(self.finder.preview_cache.status()['providers']['garden']['next_allowed'],time.time()+1798)
        self.search(refresh=True)
        self.assertEqual(self.http.json.call_count,2)
        self.assertTrue(self.search()['preview_cached'])

    def test_true_empty_and_incomplete_pages_have_different_outcomes(self):
        self.http.json.return_value={'status':'OK','pagination':{'page':1,'complete':True},'resources':[]}
        self.assertEqual(self.search()['preview_outcome'],'empty')
        self.http.json.return_value={'status':'OK','pagination':{'page':1,'complete':False},'resources':[]}
        self.assertEqual(self.search(refresh=True)['preview_outcome'],'fetch_failed')
        self.assertEqual(self.finder.preview_cache.get('garden','77')['preview_outcome'],'empty')

    def test_prefetch_and_warm_style_read_share_one_cold_request(self):
        entered=threading.Event();release=threading.Event();self.addCleanup(release.set)
        def load(*args,**kwargs):entered.set();self.assertTrue(release.wait(3));return garden_page()
        self.http.json.side_effect=load
        with ThreadPoolExecutor(2) as pool:
            first=pool.submit(self.search)
            self.assertTrue(entered.wait(1))
            second=pool.submit(self.search,prefer_preview=False)
            time.sleep(.03);release.set()
            self.assertEqual(first.result()['items'],second.result()['items'])
        self.http.json.assert_called_once()

    def test_initial_exact_mappings_warm_once_then_only_changed_source(self):
        self.catalog.all_works.return_value=[self.work,{**self.work,'id':'alias'}]
        initial=self.finder.warm_public_previews()
        self.assertEqual(initial['candidates'],2)
        self.assertEqual(initial['checked'],2)
        self.assertEqual(initial['ready'],1);self.assertEqual(initial['empty'],1)
        self.assertEqual(self.finder.warm_public_previews()['checked'],0)
        self.assertEqual(self.catalog.all_works.call_count,1)
        self.assertFalse(self.finder.observe_public_releases('garden','77',[f'{1:040x}']))
        self.assertEqual(self.finder.warm_public_previews()['checked'],0)
        self.assertTrue(self.finder.observe_public_releases('garden','77',[f'{2:040x}']))
        self.assertEqual(self.finder.warm_public_previews()['checked'],1)
        self.assertEqual(self.http.json.call_count,2)
        self.assertEqual(self.catalog.mikan_resource_snapshot.call_count,1)

    def test_warm_selected_source_never_waits_for_other_provider(self):
        self.catalog.mikan_resource_snapshot.side_effect=AssertionError('unselected source must not run')
        self.assertEqual(self.finder.warm_public_previews(source='garden')['checked'],1)
        self.catalog.mikan_resource_snapshot.assert_not_called()
        self.http.json.assert_called_once()

    def test_mikan_own_full_page_index_write_does_not_dirty_visible_snapshot(self):
        def snapshot(*args,**kwargs):
            with self.store.transaction() as db:
                # The source parser indexed a row beyond the visible first 25.
                db.execute('INSERT OR REPLACE INTO release_sources VALUES(?,?,?,?)',('c'*40,'42','10',time.time()))
            return [],[],'fresh'
        self.catalog.mikan_resource_snapshot.side_effect=snapshot
        self.assertEqual(self.finder.warm_public_previews(source='mikan')['checked'],1)
        self.finder.reconcile_public_previews()
        self.assertEqual(self.finder.warm_public_previews(source='mikan')['checked'],0)
        self.catalog.mikan_resource_snapshot.assert_called_once()

    def test_remap_cannot_block_new_target_and_unmapped_work_is_not_fetched(self):
        self.finder.reconcile_public_previews()
        self.work['provider_ids']['bangumi']='88'
        self.http.json.return_value=garden_page(subject=88)
        self.finder.reconcile_public_previews()
        due=self.finder.preview_cache.due(source='garden')
        self.assertEqual([r['source_id'] for r in due],['88'])
        self.finder.warm_public_previews()
        self.assertIsNotNone(self.finder.preview_cache.get('garden','88'))
        self.catalog.all_works.return_value=[{'id':'unmapped'}]
        self.assertEqual(self.finder.reconcile_public_previews()['candidates'],0)
        self.assertEqual(self.finder.warm_public_previews()['checked'],0)

    def test_stop_and_pause_are_resumable(self):
        stop=threading.Event();stop.set()
        self.assertEqual(self.finder.warm_public_previews(stop_event=stop)['checked'],0)
        self.finder.preview_cache.set_paused(True)
        self.assertEqual(self.finder.warm_public_previews()['checked'],0)
        self.http.json.assert_not_called()
        self.finder.preview_cache.set_paused(False)
        self.assertEqual(self.finder.warm_public_previews()['checked'],2)


if __name__=='__main__':unittest.main()
