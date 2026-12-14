import errno
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import time

from mikan115.errors import AppError
from mikan115.library import Library
from mikan115.library_paths import rename_noreplace
from mikan115.pan115 import Pan115RateLimit
from mikan115.store import Store


class Stream(io.BytesIO):
    status=200
    headers={}


class Workflow:
    def __init__(self,files,contents):
        self.files=files;self.contents=contents;self.downloads=[]

    def get(self,user,tid):
        if tid!='transfer-1':raise AppError('TASK_NOT_FOUND','任务不存在',404)
        return {'id':tid,'work_id':'236','infohash':'a'*40,'title':'测试动漫','state':'FILES_READY','files':self.files}

    def download(self,user,tid,file_id,range_header=None):
        self.downloads.append((user,tid,file_id))
        file=next(item for item in self.files if str(item['id'])==str(file_id))
        return file,Stream(self.contents[str(file_id)])


class Catalog:
    def work(self,mikan_id):
        return {'episodes':[{'season_number':1,'episode_number':1,'air_date':'2025-01-01'},{'season_number':1,'episode_number':2,'air_date':'2025-01-02'},{'season_number':1,'episode_number':3,'air_date':'2025-01-03'}]}


class MovieCatalog:
    def work(self,mikan_id):
        return {'media_type':'movie','tmdb_id':9914,
                'tmdb_mapping':{'status':'linked','type':'movie','id':9914},'episodes':[]}


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(Path(self.temp.name)/'state')
        self.files=[{'id':'f1','name':'Test.S01E01.mkv','size':3},{'id':'f2','name':'Test.S01E03.mkv','size':3}]
        self.workflow=Workflow(self.files,{'f1':b'one','f2':b'tri'})
        self.library=Library(self.store,self.workflow,catalog=Catalog())
        with self.store.transaction() as db:
            db.execute("INSERT INTO users(id,username,password_hash,is_admin,disabled,created_at) VALUES(?,?,?,?,?,?)",(7,'library-user','hash',0,0,0))
            db.execute("INSERT INTO transfers(id,account_uid,infohash,magnet,title,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)",('transfer-1','7','a'*40,'magnet:?xt=urn:btih:'+'a'*40,'测试动漫','FILES_READY',0,0))
            db.execute('INSERT INTO transfer_naming(transfer_id,metadata,auto_rename,status,error,updated_at) VALUES(?,?,?,?,?,?)',('transfer-1',json.dumps({'bangumi_id':'236','resource_hash':'r'*40}),0,'PENDING',None,0))
        self.user={'id':7,'is_admin':False}

    def tearDown(self):self.temp.cleanup()

    def test_rule_vps_directory_stays_under_published_season(self):
        self.workflow.layout=SimpleNamespace(ready=lambda _: True, row=lambda _: {
            'status':'PUBLISHED','series_name':'Verified Series','directory_mode':'season','target_name':'Season 01'})
        with self.store.transaction() as db:
            db.execute('UPDATE transfer_naming SET metadata=?', (json.dumps({'vps_subdirectory':'Archive'}),))
        queued=self.library.enqueue(self.user,'transfer-1',{'file_ids':['f1']})
        task=self.library._task_row(queued['task_id'])
        self.assertEqual(Path(task['root_path']).parts[-3:],('Verified Series','Season 01','Archive'))
        self.assertEqual(self.library.enqueue(self.user,'transfer-1',{'file_ids':['f1']})['task_id'],queued['task_id'])
        with self.assertRaises(AppError):self.library._destination('transfer-1','unused','../outside')

    def test_equal_size_file_created_after_queue_is_not_adopted(self):
        result=self.library.enqueue(self.user,'transfer-1',{'file_ids':['f1']})
        item=self.store.one('SELECT * FROM library_items WHERE library_task_id=?',(result['task_id'],))
        path=Path(item['target_path']);path.parent.mkdir(parents=True,exist_ok=True)
        path.write_bytes(b'own')
        self.assertEqual(path.stat().st_size,item['size'])
        self.assertEqual(self.library.run(result['task_id'])['status'],'failed')
        self.assertEqual(path.read_bytes(),b'own')
        self.assertEqual(self.workflow.downloads,[])

    def test_publish_refuses_target_created_during_native_rename(self):
        ident=self.library.enqueue(self.user,'transfer-1',{'file_ids':['f1']})['task_id']
        item=self.store.one('SELECT * FROM library_items WHERE library_task_id=?',(ident,))
        path=Path(item['target_path'])
        def race(*args,**kwargs):
            path.write_bytes(b'own')
            rename_noreplace(*args,**kwargs)
        with patch('mikan115.library.rename_noreplace',side_effect=race),self.assertRaises(AppError) as error:
            self.library._download_item(self.library._claim(ident),item)
        self.assertEqual(error.exception.code,'LIBRARY_FILE_CONFLICT')
        self.assertEqual(path.read_bytes(),b'own')

    def test_cross_device_preserves_verified_download_without_publishing(self):
        ident=self.library.enqueue(self.user,'transfer-1',{'file_ids':['f1']})['task_id']
        item=self.store.one('SELECT * FROM library_items WHERE library_task_id=?',(ident,))
        with patch('mikan115.library.rename_noreplace',side_effect=OSError(errno.EXDEV,'cross device')),self.assertRaises(AppError) as error:
            self.library._download_item(self.library._claim(ident),item)
        self.assertEqual(error.exception.code,'LIBRARY_CROSS_DEVICE')
        path=Path(item['target_path'])
        self.assertFalse(path.exists())
        partial=self.store.one('SELECT basename FROM library_partial WHERE item_id=?',(item['id'],))
        self.assertEqual((path.parent/partial['basename']).read_bytes(),b'one')

    def test_restart_recovers_a_file_published_by_the_same_task(self):
        result=self.library.enqueue(self.user,'transfer-1',{'file_ids':['f1']})
        ident=result['task_id'];claimed=self.library._claim(ident)
        item=self.store.one('SELECT * FROM library_items WHERE library_task_id=?',(ident,))
        self.library._download_item(claimed,item)
        self.assertIsNotNone(self.store.one('SELECT identity FROM library_publish WHERE item_id=?',(item['id'],)))
        with self.store.transaction() as db:db.execute('UPDATE library_tasks SET lease_until=0 WHERE id=?',(ident,))
        self.assertEqual(self.library.run(ident)['status'],'complete')
        self.assertEqual([request[-1] for request in self.workflow.downloads],['f1'])
        self.assertIsNone(self.store.one('SELECT identity FROM library_publish WHERE item_id=?',(item['id'],)))

    def test_queue_is_persistent_and_summary_uses_explicit_file_ids(self):
        task=self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['f1','f2']})
        self.assertEqual(task['status'],'queued');self.assertEqual(task['episodes'],[1,3]);self.assertEqual(task['missing_episodes'],[2])
        done=self.library.run(task['task_id'])
        self.assertEqual(done['status'],'complete');self.assertEqual(done['episodes'],[1,3])
        self.assertTrue(all(item['status']=='COMPLETE' for item in done['files']))
        summary=self.library.summary(self.user,['236'])['items']['236']
        self.assertEqual(summary['status'],'partial');self.assertEqual(summary['episodes'],[1,3]);self.assertEqual(summary['missing_episodes'],[2]);self.assertEqual(summary['expected_episodes'],[1,2,3]);self.assertEqual(summary['task_ids'],[task['task_id']])
        self.assertEqual(summary['release_hashes'],['r'*40]);self.assertNotIn('target_path',done['files'][0])
        self.assertEqual(sorted(call[2] for call in self.workflow.downloads),['f1','f2'])

    def test_no_vps_task_reports_idle_availability(self):
        idle=self.library.task(self.user,'transfer-1')
        self.assertEqual(idle['state'],'IDLE');self.assertTrue(idle['available'])

    def test_explicit_file_selection_survives_organizing_and_restart(self):
        ready=[False]
        self.workflow.layout=SimpleNamespace(
            ready=lambda _: ready[0],
            row=lambda _: {'status':'PUBLISHED','series_name':'Verified Series',
                           'directory_mode':'season','target_name':'Season 01'})
        waiting=self.library.request(self.user,'transfer-1',{'file_ids':['f1']})
        self.assertEqual(waiting['state'],'waiting_organize')
        request=self.store.one('SELECT * FROM library_requests')
        self.assertEqual(json.loads(request['file_ids']),['f1'])
        self.assertIsNone(self.store.one('SELECT * FROM library_tasks'))

        ready[0]=True
        restarted=Library(Store(self.store.data),self.workflow,catalog=Catalog())
        self.assertEqual(restarted.tick()[0]['status'],'complete')
        self.assertEqual([call[-1] for call in self.workflow.downloads],['f1'])
        self.assertEqual(
            [row['file_id'] for row in self.store.all('SELECT file_id FROM library_items')],
            ['f1'])
        self.assertEqual(self.store.one('SELECT status FROM library_requests')['status'],'SUBMITTED')

    def test_explicit_selection_replaces_waiting_download_all_intent(self):
        ready=[False]
        self.workflow.layout=SimpleNamespace(ready=lambda _: ready[0],row=lambda _: None)
        self.library.request(self.user,'transfer-1')
        self.assertIsNone(self.store.one('SELECT file_ids FROM library_requests')['file_ids'])
        self.library.request(self.user,'transfer-1',{'file_ids':['f1']})
        self.assertEqual(json.loads(self.store.one('SELECT file_ids FROM library_requests')['file_ids']),['f1'])

        ready[0]=True
        self.assertEqual(self.library.tick()[0]['status'],'complete')
        self.assertEqual([call[-1] for call in self.workflow.downloads],['f1'])

    def test_explicit_request_failure_does_not_leave_waiting_retry(self):
        self.workflow.files=[{'id':'bad','name':'../secret.mkv','size':1}]
        with self.assertRaises(AppError) as error:
            self.library.request(self.user,'transfer-1',{'file_ids':['bad']})
        self.assertEqual(error.exception.code,'UNSAFE_LIBRARY_NAME')
        self.assertIsNone(self.store.one('SELECT * FROM library_requests'))

    def test_summary_counts_only_real_video_files_and_supports_episode_formats(self):
        self.files.extend([{'id':'f3','name':'Test [02].mp4','size':3},{'id':'f4','name':'Test OP01.mp4','size':3},{'id':'f5','name':'Test [03].ass','size':3}])
        self.workflow.contents.update({'f3':b'two','f4':b'op!','f5':b'ass'})
        task=self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['f1','f2','f3','f4','f5']})
        self.library.run(task['task_id']);summary=self.library.summary(self.user,['236'])['items']['236']
        self.assertEqual(summary['episodes'],[1,2,3]);self.assertEqual(summary['status'],'complete')

    def test_movie_summary_counts_verified_file_without_fabricated_episode(self):
        self.files[:]=[{'id':'movie','name':'Ave Mujica [Group] [1080p].mp4','size':5}]
        self.workflow.contents={'movie':b'movie'}
        self.library=Library(self.store,self.workflow,catalog=MovieCatalog())
        task=self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['movie']})
        self.assertEqual(self.library.run(task['task_id'])['status'],'complete')
        summary=self.library.summary(self.user,['236'])['items']['236']
        self.assertEqual(summary['status'],'complete')
        self.assertEqual(summary['episodes'],[])
        self.assertEqual(summary['expected_episodes'],[])
        self.assertEqual(summary['episode_count'],0)

    def test_failed_enqueue_is_idempotent_and_requeued(self):
        self.workflow.contents['f1']=b'wrong'
        first=self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['f1']});self.assertEqual(self.library.run(first['task_id'])['status'],'failed')
        self.workflow.contents['f1']=b'one';second=self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['f1']})
        self.assertEqual(second['task_id'],first['task_id']);self.assertEqual(second['status'],'queued');self.assertEqual(self.library.run(first['task_id'])['status'],'complete')

    def test_network_interruption_resumes_only_unfinished_files(self):
        class InterruptedStream(Stream):
            def read(self,*args):raise ConnectionResetError
        task=self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['f1','f2']})
        original=self.workflow.download
        attempts=[]
        fail={'f2'}
        def stream(user,tid,fid):
            attempts.append(fid)
            file,response=original(user,tid,fid)
            if fid in fail:
                fail.remove(fid);response.close()
                return file,InterruptedStream()
            return file,response
        self.workflow.download=stream
        interrupted=self.library.run(task['task_id'])
        self.assertEqual(interrupted['status'],'queued')
        self.assertEqual(self.library.tick(),[])
        self.assertEqual(self.store.one('SELECT retry_count FROM library_tasks')['retry_count'],1)
        with self.store.transaction() as db:db.execute('UPDATE library_tasks SET lease_until=0')
        restarted=Library(Store(self.store.data),self.workflow,catalog=Catalog())
        self.assertEqual(restarted.tick()[0]['status'],'complete')
        self.assertEqual(attempts.count('f1'),1)
        self.assertEqual(attempts.count('f2'),2)

    def test_restart_resumes_bytes_only_with_the_same_validated_range(self):
        class InterruptedStream(Stream):
            headers={'ETag':'"original"','Content-Length':'3'}
            def read(self,*args):
                if self.tell():raise ConnectionResetError
                return super().read(1)

        task=self.library.enqueue(self.user,'transfer-1',{'file_ids':['f1','f2']})
        calls=[]
        def stream(user,tid,fid,range_header=None):
            calls.append((fid,range_header))
            file=next(item for item in self.files if item['id']==fid)
            if fid=='f1' and range_header is None:return file,InterruptedStream(b'one')
            if fid=='f1':
                response=Stream(b'ne');response.status=206
                response.headers={'ETag':'"original"','Content-Range':'bytes 1-2/3','Content-Length':'2'}
                return file,response
            return file,Stream(b'tri')
        self.workflow.download=stream
        self.assertEqual(self.library.run(task['task_id'])['status'],'queued')
        self.assertEqual(self.store.one('SELECT committed FROM library_partial')['committed'],1)
        with self.store.transaction() as db:db.execute('UPDATE library_tasks SET lease_until=0')
        restarted=Library(Store(self.store.data),self.workflow,catalog=Catalog())
        self.assertEqual(restarted.tick()[0]['status'],'complete')
        self.assertIn(('f1','bytes=1-'),calls)
        item=self.store.one("SELECT target_path FROM library_items WHERE file_id='f1'")
        self.assertEqual(Path(item['target_path']).read_bytes(),b'one')
        self.assertIsNone(self.store.one('SELECT committed FROM library_partial'))

    def test_provider_cooldown_preserves_checkpoint_and_retry_budget(self):
        queued = self.library.enqueue(self.user, 'transfer-1', {'file_ids': ['f1']})
        task_id = queued['task_id']
        ranges = []

        def download(user, transfer_id, file_id, range_header=None):
            ranges.append(range_header)
            if len(ranges) == 1:
                response = Stream(b'o')
                response.headers = {'ETag': '"original"', 'Content-Length': '3'}
            elif len(ranges) == 2:
                raise Pan115RateLimit(120)
            else:
                response = Stream(b'ne')
                response.status = 206
                response.headers = {'ETag': '"original"', 'Content-Range': 'bytes 1-2/3', 'Content-Length': '2'}
            return self.files[0], response

        self.workflow.download = download
        self.assertEqual(self.library.run(task_id)['status'], 'queued')
        checkpoint = self.store.one('SELECT * FROM library_partial')
        self.assertEqual(checkpoint['committed'], 1)
        with self.store.transaction() as db:
            db.execute('UPDATE library_tasks SET lease_until=0,retry_count=6 WHERE id=?', (task_id,))

        before = time.time()
        waiting = self.library.run(task_id)
        self.assertEqual(waiting['status'], 'queued')
        self.assertEqual(waiting['files'][0]['status'], 'QUEUED')
        row = self.library._task_row(task_id)
        self.assertEqual(row['retry_count'], 6)
        self.assertGreaterEqual(row['lease_until'], before + 120)
        self.assertEqual(self.store.one('SELECT * FROM library_partial'), checkpoint)
        restarted = Library(Store(self.store.data), self.workflow, catalog=Catalog())
        self.assertEqual(restarted.tick(), [])

        with self.store.transaction() as db:
            db.execute('UPDATE library_tasks SET lease_until=0 WHERE id=?', (task_id,))
        self.assertEqual(restarted.tick()[0]['status'], 'complete')
        self.assertEqual(ranges, [None, 'bytes=1-', 'bytes=1-'])
        item = self.store.one('SELECT target_path FROM library_items')
        self.assertEqual(Path(item['target_path']).read_bytes(), b'one')

    def test_completed_task_accepts_incremental_file_ids_without_new_task(self):
        first=self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['f1']})
        self.assertEqual(self.library.run(first['task_id'])['status'],'complete')
        second=self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['f1','f2']})
        self.assertEqual(second['task_id'],first['task_id']);self.assertEqual(second['status'],'queued')
        self.assertEqual(self.library.run(first['task_id'])['status'],'complete')
        self.assertEqual(len(self.store.all('SELECT * FROM library_items WHERE library_task_id=?',(first['task_id'],))),2)

    def test_following_revision_and_pause_are_checked_at_queue_transaction(self):
        with self.store.transaction() as db:
            db.execute("INSERT INTO subscriptions(id,user_id,work_id,bangumi_id,subgroup_id,title,enabled,initialized,last_polled,rules_json,source_encrypted,source_kind,revision,removed) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",('sub-1',7,'236','236','7','测试',1,1,0,'{}','','bangumi',4,0))
        queued=self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['f1']},following=('sub-1',4))
        self.assertIsNotNone(queued)
        self.store.set_setting('rss_paused','1')
        self.assertIsNone(self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['f1','f2']},following=('sub-1',4)))

    def test_tick_processes_claimed_queue_once(self):
        task=self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['f1']})
        result=self.library.tick(1)
        self.assertEqual(result[0]['task_id'],task['task_id']);self.assertEqual(result[0]['status'],'complete')
        self.assertEqual(len(self.workflow.downloads),1)

    def test_stale_worker_is_fenced_after_lease_takeover(self):
        task=self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['f1']})
        claimed=self.library._claim(task['task_id'])
        self.assertTrue(self.library._lease_owned(claimed))
        with self.store.transaction() as db:
            db.execute("UPDATE library_tasks SET lease_owner='replacement-worker',lease_until=? WHERE id=?",(time.time()+180,task['task_id']))
        self.assertFalse(self.library._lease_owned(claimed))

    def test_stale_terminal_finish_cannot_release_replacement_reservation(self):
        task=self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['f1']})
        claimed=self.library._claim(task['task_id'])
        with self.store.transaction() as db:
            db.execute("UPDATE library_tasks SET lease_owner='replacement-worker',lease_until=? WHERE id=?",(time.time()+180,task['task_id']))
        self.library._finish(task['task_id'],'FAILED','stale',claimed['lease_owner'])
        self.assertEqual(self.store.one('SELECT status FROM library_tasks WHERE id=?',(task['task_id'],))['status'],'DOWNLOADING')
        self.assertIsNotNone(self.store.one('SELECT 1 FROM traffic_reservations WHERE task_id=?',(task['task_id'],)))

    def test_size_mismatch_does_not_commit_partial_file(self):
        self.workflow.contents['f1']=b'wrong-size'
        task=self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['f1']})
        result=self.library.run(task['task_id'])
        self.assertEqual(result['status'],'failed');self.assertFalse([p for p in self.library.root.rglob('*') if p.is_file()])

    def test_no_paths_or_unconfirmed_mikan_id_are_accepted(self):
        with self.assertRaises(AppError) as error:
            self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['/etc/passwd']})
        self.assertEqual(error.exception.code,'LIBRARY_FILE_ID_INVALID')
        with self.assertRaises(AppError) as error:
            self.library.enqueue(self.user,'transfer-1',{'mikan_id':'999','file_ids':['f1']})
        self.assertEqual(error.exception.code,'LIBRARY_MIKAN_ID_REQUIRED')

    def test_untrusted_filename_is_rejected_before_queue_creation(self):
        self.workflow.files=[{'id':'bad','name':'../secret.mkv','size':1}]
        self.workflow.contents['bad']=b'x'
        with self.assertRaises(AppError) as error:
            self.library.enqueue(self.user,'transfer-1',{'mikan_id':'236','file_ids':['bad']})
        self.assertEqual(error.exception.code,'UNSAFE_LIBRARY_NAME')
        self.assertIsNone(self.store.one('SELECT * FROM library_tasks'))


if __name__=='__main__':unittest.main()
