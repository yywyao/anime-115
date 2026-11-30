import json
import tempfile
import threading
import unittest
from pathlib import Path

from mikan115.library import Library
from mikan115.reconcile import MediaReconciler
from mikan115.store import Store


class _Workflow:
    pass


class _Pan:
    def __init__(self, fail=()):
        self.fail=set(fail)
        self.tree={
            '0':[{'cid':'10','n':'anime'}],
            '10':[{'cid':'20','n':'Series'}],
            '20':[{'cid':'21','n':'Season 01'}],
            '21':[{'fid':'900','n':'Series - S01E01.mkv','s':4}],
        }
    def verify_child(self,*args): return None
    def list_files(self,cid):
        if str(cid) in self.fail: raise RuntimeError('temporary provider error')
        return list(self.tree.get(str(cid),[]))
    def locate_file(self,cid,path):
        for part in path.split('/'):
            item=next(row for row in self.list_files(cid) if row['n']==part)
            if item.get('fid'):return cid,item
            cid=item['cid']
        raise AssertionError('fixture path must name a file')


class _CloudWorkflow:
    def __init__(self, pan): self.pan=pan; self.pan_factory=lambda cookie: pan; self.connection_lock=threading.RLock()


class _Catalog:
    def work(self, ident): return {'id': str(ident), 'canonical_id': str(ident), 'tmdb_id': 100, 'tmdb_season': 1}
    @staticmethod
    def tmdb_scope(work): return ('tv', '100', 1, None)


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name) / 'state')
        self.library = Library(self.store, _Workflow())
        self.reconciler = MediaReconciler(self.store, self.library)
        with self.store.transaction() as db:
            db.executescript('''CREATE TABLE cloud_series(series_key TEXT PRIMARY KEY,name TEXT NOT NULL UNIQUE,cid TEXT);
                CREATE TABLE cloud_layouts(transfer_id TEXT PRIMARY KEY,series_key TEXT NOT NULL,stage_cid TEXT NOT NULL,stage_path TEXT NOT NULL,status TEXT NOT NULL,target_cid TEXT,target_path TEXT,target_name TEXT);
                CREATE TABLE cloud_outputs(transfer_id TEXT NOT NULL,file_id TEXT NOT NULL,remote_id TEXT NOT NULL,name TEXT NOT NULL,size INTEGER NOT NULL,status TEXT NOT NULL,PRIMARY KEY(transfer_id,file_id));''')
        self.video = self.library.root / 'anime' / '测试系列' / '测试系列 - S01E01 [1080p].mkv'
        self.video.parent.mkdir(parents=True)
        self.video.write_bytes(b'unchanged')

    def tearDown(self):
        self.temp.cleanup()

    def test_local_scan_is_read_only_and_reports_unmatched_and_duplicate(self):
        duplicate = self.video.with_name('测试系列 - S01E01 [720p].mkv')
        duplicate.write_bytes(b'duplicate')
        before = self.video.read_bytes()
        result = self.reconciler.scan('local')
        states = {item['state'] for item in result['items']}
        self.assertIn('DUPLICATE', states)
        self.assertEqual(self.video.read_bytes(), before)
        self.assertTrue(self.video.exists() and duplicate.exists())
        latest = self.reconciler.latest()
        self.assertEqual(latest['plan']['status'], 'PREVIEW')

    def test_confirm_association_does_not_move_or_overwrite_file(self):
        result = self.reconciler.scan('local')
        unmatched = [item['entry_id'] for item in result['items'] if item['state'] == 'UNMATCHED']
        self.assertTrue(unmatched)
        original = self.video.read_bytes()
        confirmed = self.reconciler.confirm(result['id'], unmatched, work_id='tmdb:tv:100:s1', season=1)
        self.assertEqual(confirmed['confirmed'], len(unmatched))
        self.assertEqual(self.video.read_bytes(), original)
        row = self.store.one('SELECT state,association_json FROM reconcile_entries WHERE id=?', (unmatched[0],))
        self.assertEqual(row['state'], 'ASSOCIATED')
        self.assertEqual(json.loads(row['association_json'])['work_id'], 'tmdb:tv:100:s1')
        imported = self.reconciler.confirmed(None, {'work_id':'tmdb:tv:100:s1','season':1})
        self.assertEqual(imported[0]['scope'], 'vps')
        from mikan115.inventory import Inventory
        self.assertEqual(Inventory.owned({'vps': [], 'imported': imported}, 'vps'), {1})
        with self.assertRaises(Exception) as denied:
            self.reconciler.confirmed_work_ids({'is_admin':False})
        self.assertEqual(denied.exception.code,'ADMIN_REQUIRED')
        admin={'is_admin':True}
        self.assertEqual(self.reconciler.confirmed_work_ids(admin),{'work_ids':['tmdb:tv:100:s1'],'page':1,'has_more':False})
        with self.store.transaction() as db:
            db.execute("UPDATE reconcile_entries SET state='MISSING' WHERE id=?",(unmatched[0],))
        self.assertEqual(self.reconciler.confirmed_work_ids(admin)['work_ids'],[])

    def test_path_outside_authorized_root_is_rejected(self):
        with self.assertRaises(Exception):
            self.reconciler.scan('local', root_name='../outside')

    def test_association_requires_exact_catalog_season(self):
        self.reconciler.catalog = _Catalog()
        result=self.reconciler.scan('local')
        ids=[item['entry_id'] for item in result['items'] if item['state']=='UNMATCHED']
        with self.assertRaises(Exception):
            self.reconciler.confirm(result['id'], ids, work_id='mikan:100', season=2)

    def test_cloud_scan_recurses_verified_root_and_marks_id_drift_without_false_missing(self):
        pan=_Pan(); self.reconciler.workflow=_CloudWorkflow(pan)
        with self.store.transaction() as db:
            db.execute("INSERT INTO binding(id,account_uid,account_name,cookie_encrypted,root_cid,root_name,mount_path,storage_id,ready,updated_at) VALUES(1,?,?,?,?,?,?,?,?,?)",
                       ('7','test',self.store.encrypt('UID=7; CID=1; SEID=x'),'10','anime','/anime',1,1,0))
            db.execute("INSERT INTO cloud_series VALUES('series-1','Series','20')")
            db.execute("INSERT INTO cloud_layouts VALUES('transfer-1','series-1','20','Series','PUBLISHED','21','Series','Series')")
            db.execute("INSERT INTO transfers(id,account_uid,infohash,magnet,title,state,created_at,updated_at) VALUES('transfer-1','7','x','magnet:?xt=urn:btih:x','Series','FILES_READY',0,0)")
            db.execute("INSERT INTO transfer_files(id,transfer_id,path,name,size) VALUES('file-1','transfer-1','Series/Season 01/Series - S01E01.mkv','Series - S01E01.mkv',4)")
            db.execute("INSERT INTO cloud_outputs VALUES('transfer-1','file-1','899','Series - S01E01.mkv',4,'DONE')")
        result=self.reconciler.scan('cloud',cloud_dirs=['Series'])
        states={item['state'] for item in result['items']}
        self.assertIn('DRIFT',states)
        self.assertIn('MISSING',states)
        self.assertFalse(result['summary']['partial'])

    def test_partial_cloud_scan_does_not_create_missing_plan_items(self):
        pan=_Pan(fail={'20'}); self.reconciler.workflow=_CloudWorkflow(pan)
        with self.store.transaction() as db:
            db.execute("INSERT INTO binding(id,account_uid,account_name,cookie_encrypted,root_cid,root_name,mount_path,storage_id,ready,updated_at) VALUES(1,?,?,?,?,?,?,?,?,?)",
                       ('7','test',self.store.encrypt('UID=7; CID=1; SEID=x'),'10','anime','/anime',1,1,0))
        result=self.reconciler.scan('cloud')
        self.assertTrue(result['summary']['partial'])
        self.assertNotIn('MISSING',result['counts'])

    def test_cloud_confirmation_rechecks_file_and_counts_missing_after_rescan(self):
        from mikan115.errors import AppError
        pan=_Pan();self.reconciler.workflow=_CloudWorkflow(pan)
        with self.store.transaction() as db:
            db.execute("INSERT INTO binding(id,account_uid,account_name,cookie_encrypted,root_cid,root_name,mount_path,storage_id,ready,updated_at) VALUES(1,?,?,?,?,?,?,?,?,?)",
                       ('7','test',self.store.encrypt('UID=7; CID=1; SEID=x'),'10','anime','/anime',1,1,0))
        plan=self.reconciler.scan('cloud')
        entry=plan['items'][0]['entry_id']
        pan.tree['21'][0]['fid']='901'
        with self.assertRaises(AppError):self.reconciler.confirm(plan['id'],[entry],work_id='work-1',season=1)
        pan.tree['21'][0]['fid']='900'
        self.reconciler.confirm(plan['id'],[entry],work_id='work-1',season=1)
        context={'work_id':'work-1','season':1}
        self.assertEqual(len(self.reconciler.confirmed(None,context)),1)
        pan.tree['21'].clear()
        self.assertEqual(self.reconciler.scan('cloud')['counts']['MISSING'],1)
        self.assertEqual(self.reconciler.confirmed(None,context),[])

    def test_confirmed_missing_media_is_not_counted_after_next_scan(self):
        result=self.reconciler.scan('local')
        ids=[item['entry_id'] for item in result['items'] if item['state']=='UNMATCHED']
        self.reconciler.confirm(result['id'],ids,work_id='tmdb:tv:100:s1',season=1)
        self.video.unlink()
        result=self.reconciler.scan('local')
        imported=self.reconciler.confirmed(None,{'work_id':'tmdb:tv:100:s1','season':1})
        self.assertEqual(imported,[])
        self.assertIn('MISSING',{item['state'] for item in result['items']})

    def test_recreated_path_with_new_fingerprint_requires_review(self):
        result=self.reconciler.scan('local')
        ids=[item['entry_id'] for item in result['items'] if item['state']=='UNMATCHED']
        self.reconciler.confirm(result['id'],ids,work_id='tmdb:tv:100:s1',season=1)
        self.video.unlink()
        self.reconciler.scan('local')
        self.video.write_bytes(b'recreated')
        result=self.reconciler.scan('local')
        current=[item for item in result['items'] if item['name']==self.video.name]
        self.assertEqual(len(current),1)
        self.assertEqual(current[0]['state'],'UNMATCHED')

    def test_confirm_rejects_file_changed_since_preview(self):
        result=self.reconciler.scan('local')
        ids=[item['entry_id'] for item in result['items'] if item['state']=='UNMATCHED']
        self.assertTrue(ids)
        self.video.write_bytes(b'replaced')
        with self.assertRaises(Exception) as raised:
            self.reconciler.confirm(result['id'],ids,work_id='tmdb:tv:100:s1',season=1)
        self.assertEqual(getattr(raised.exception,'code',None),'RECONCILE_CHANGED')
        self.assertEqual(self.store.all("SELECT * FROM reconcile_associations WHERE status='CONFIRMED'"),[])


if __name__ == '__main__':
    unittest.main()
