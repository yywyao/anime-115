from concurrent.futures import ThreadPoolExecutor
import threading
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from mikan115.batch import Batch
from mikan115.errors import AppError, ProviderError
from mikan115.planning_cache import PlanningCache
from mikan115.resource_finder import ResourceFinder
from mikan115.store import Store


class ResourcePlanningTest(unittest.TestCase):
    def test_parallel_reads_share_one_snapshot(self):
        cache=PlanningCache()
        begun=threading.Event();finish=threading.Event()
        count=[]
        def load():
            count.append(True);begun.set();finish.wait(2);return {'work':'a'}
        with ThreadPoolExecutor(2) as pool:
            first=pool.submit(cache.get,'key',load,ttl=10)
            self.assertTrue(begun.wait(1))
            second=pool.submit(cache.get,'key',load,ttl=10)
            finish.set()
            self.assertEqual(first.result()[0],second.result()[0])
        self.assertEqual(count,[True])

    def test_garden_enforces_subject_and_actual_btih_before_merging_sources(self):
        with tempfile.TemporaryDirectory() as folder:
            catalogue=Mock();catalogue.browse_subject.return_value='77'
            group={'subgroupId':'1','subgroupName':'组','resources':[
                {'title':'[组] 番剧 S02E01 [1080p]','resourceHash':'1'*40,'magnetUrl':'magnet:?xt=urn:btih:'+'a'*40},
                {'title':'[组] 番剧 S02E02 [1080p]','resourceHash':'b'*40},
            ]}
            catalogue.mikan_resource_snapshot.return_value=([group],[group],'cached')
            batch=Batch(catalogue,Mock(),Mock())
            http=Mock()
            matches=[{'subjectId':77,'title':'[组] 番剧 S02E01 [1080p]','magnet':'magnet:?xt=urn:btih:'+'a'*40},
                     {'subjectId':78,'title':'不同番剧 S02E02','magnet':'magnet:?xt=urn:btih:'+'b'*40}]
            http.json.return_value={'status':'OK','pagination':{'page':1,'complete':True},'resources':matches}
            finder=ResourceFinder(Store(Path(folder)),catalogue,batch,http)
            _,rows,_,_,_=finder.workset({},'42','all',1,'')
            self.assertEqual(rows[0]['resource']['sources'],['mikan','garden'])
            self.assertFalse(rows[1]['resource']['infohash'])
            self.assertEqual(len(rows),2)
            self.assertNotIn('seeders',rows[0]['resource'])
            finder.workset({},'42','all',1,'')
            self.assertEqual(http.json.call_count,1)

    def test_independent_inventory_read_reuses_snapshot_without_loading_resources(self):
        catalogue=Mock();inventory=Mock();workflow=Mock()
        work={'id':'show','mikan_id':'42'}
        context={'work':work,'mikan_id':'42','season':2,'scope_key':'exact'}
        stock={'pending':{'cloud':[],'vps':[],'strm':[]},'cloud_verified':True,'error':None}
        inventory.snapshot.return_value=(context,stock);inventory.owned.return_value=set()
        batch=Batch(catalogue,workflow,Mock(),inventory)
        batch.resource_finder=Mock()
        user={'id':1,'is_admin':False}
        self.assertEqual(batch.resource_inventory(user,'show')['cache'],'fresh')
        self.assertEqual(batch.resource_inventory(user,'show')['cache'],'cached')
        self.assertEqual(inventory.snapshot.call_count,1)
        batch.resource_inventory(user,'show',refresh=True)
        self.assertTrue(inventory.snapshot.call_args.kwargs['refresh'])
        batch.resource_finder.workset.assert_not_called()

    def test_forced_request_does_not_reuse_nonforced_flight(self):
        cache=PlanningCache()
        begun=threading.Event();finish=threading.Event()
        def background():
            begun.set();finish.wait(2);return 'old'
        with ThreadPoolExecutor(2) as pool:
            older=pool.submit(cache.get,'key',background,ttl=10)
            self.assertTrue(begun.wait(1))
            forced=pool.submit(cache.get,'key',lambda:'validated',ttl=10,refresh=True)
            finish.set()
            self.assertEqual(older.result()[0],'old')
            self.assertEqual(forced.result()[0],'validated')


if __name__=='__main__':unittest.main()
