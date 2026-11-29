import io
import json
import tempfile
import unittest
from pathlib import Path
import datetime

from mikan115.library import Library
from mikan115.resource_limits import ResourceLimits
from mikan115.store import Store


class _CloudWorkflow:
    def __init__(self):
        self.downloads = 0
        self.files = [{'id': 'f1', 'name': 'Demo.S01E01.mkv', 'size': 3}]
    def get(self, user, tid):
        return {'id': tid, 'work_id': '236', 'infohash': 'a' * 40, 'title': 'Demo', 'state': 'FILES_READY', 'files': self.files}
    def download(self, user, tid, file_id, range_header=None):
        self.downloads += 1
        return self.files[0], io.BytesIO(b'xyz')


class _StreamWorkflow(_CloudWorkflow):
    connection_lock = None


class ResourceLimitTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(self.root / 'data')
        self.limits = ResourceLimits(self.store)

    def tearDown(self):
        self.temp.cleanup()

    def test_usage_is_separate_and_gate_is_durable(self):
        self.limits.record('vps_download', 10)
        self.limits.record('strm_proxy', 20)
        self.assertEqual(self.limits.usage()['vps_download'], 10)
        self.assertEqual(self.limits.usage()['strm_proxy'], 20)
        self.limits.pause('磁盘空间不足')
        self.assertTrue(self.limits.gate()['paused'])
        self.assertFalse(self.limits.check(self.root)['allowed'])
        self.limits.resume()
        self.assertFalse(self.limits.gate()['paused'])

    def test_quota_and_concurrency_are_enforced(self):
        self.limits.configure({'monthly_limit_bytes': 100, 'max_concurrency': 1})
        self.limits.record('vps_download', 90)
        result = self.limits.check(self.root, 11)
        self.assertFalse(result['allowed'])
        self.assertIn('已达到流量配额', result['reasons'])
        with self.store.transaction() as db:
            db.execute("CREATE TABLE library_tasks (id TEXT PRIMARY KEY,transfer_id TEXT,owner_user_id INTEGER,status TEXT,root_path TEXT,metadata TEXT,expected_episodes TEXT,aired_episodes TEXT,episodes TEXT,missing_episodes TEXT,created_at REAL,updated_at REAL,lease_until REAL DEFAULT 0)")
            import time
            db.execute("INSERT INTO library_tasks(id,transfer_id,owner_user_id,status,root_path,metadata,expected_episodes,aired_episodes,episodes,missing_episodes,created_at,updated_at,lease_until) VALUES('a','t',1,'DOWNLOADING',?,?,?,?,?,?,?, ?,?)", (str(self.root), '{}', '[]', '[]', '[]', '[]', time.time(), time.time(), time.time()+60))
        self.assertIn('已达到并发限制', self.limits.check(self.root)['reasons'])

    def test_reservation_prevents_parallel_quota_overcommit(self):
        self.limits.configure({'monthly_limit_bytes': 100, 'max_concurrency': 2})
        first, _ = self.limits.reserve('task-1', 60)
        second, reason = self.limits.reserve('task-2', 60)
        self.assertTrue(first)
        self.assertFalse(second)
        self.assertEqual(reason, '已达到流量配额')
        self.limits.release('task-1')
        second, _ = self.limits.reserve('task-2', 60)
        self.assertTrue(second)

    def test_midnight_window_uses_start_day_and_utc(self):
        self.limits.configure({'window_start': 23 * 60, 'window_end': 60, 'window_days': [0]})
        monday_late = datetime.datetime(2026, 11, 30, 23, 30, tzinfo=datetime.timezone.utc)
        tuesday_early = datetime.datetime(2026, 12, 1, 0, 30, tzinfo=datetime.timezone.utc)
        tuesday_late = datetime.datetime(2026, 12, 1, 2, 0, tzinfo=datetime.timezone.utc)
        self.assertTrue(self.limits.check(self.root, now=monday_late)['allowed'])
        self.assertTrue(self.limits.check(self.root, now=tuesday_early)['allowed'])
        self.assertFalse(self.limits.check(self.root, now=tuesday_late)['allowed'])

    def test_monthly_reset_uses_configured_fixed_offset(self):
        self.limits.configure({'reset_day': 1, 'timezone': 'UTC+08:00'})
        before = datetime.datetime(2026, 1, 31, 15, 59, tzinfo=datetime.timezone.utc)
        after = datetime.datetime(2026, 1, 31, 16, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(self.limits.period(before), '2026-01-01')
        self.assertEqual(self.limits.period(after), '2026-02-01')

    def test_stream_crossing_a_custom_reset_clock_accounts_in_each_period(self):
        self.limits.configure({'timezone':'UTC+08:00','reset_day':7,'reset_minute':90})
        before=datetime.datetime(2026,6,6,17,29,tzinfo=datetime.timezone.utc)
        after=before+datetime.timedelta(minutes=1)
        meter=self.limits.meter('strm_proxy');meter.add(32,before);meter.add(64,after);meter.flush()
        self.assertEqual(self.limits.period(before),'2026-05-07')
        self.assertEqual(self.limits.period(after),'2026-06-07')
        self.assertEqual(self.limits.usage(before)['strm_proxy'],32)
        self.assertEqual(self.limits.usage(after)['strm_proxy'],64)

    def test_monthly_reset_accepts_iana_timezone_and_rejects_typed_numeric_coercion(self):
        self.limits.configure({'reset_day': 1, 'timezone': 'America/New_York'})
        before = datetime.datetime(2026, 3, 1, 4, 59, tzinfo=datetime.timezone.utc)
        after = datetime.datetime(2026, 3, 1, 5, 0, tzinfo=datetime.timezone.utc)
        self.assertEqual(self.limits.period(before), '2026-02-01')
        self.assertEqual(self.limits.period(after), '2026-03-01')
        with self.assertRaises(ValueError):
            self.limits.configure({'max_concurrency': '2'})
        with self.assertRaises(ValueError):
            self.limits.configure({'timezone': 'UTC+15:00'})
        self.store.set_setting('resource_limits', '{"max_concurrency":"2"}')
        self.assertEqual(self.limits.config()['max_concurrency'], 1)

    def test_vps_pause_then_resume_preserves_cloud_and_exact_bytes(self):
        workflow = _StreamWorkflow()
        library = Library(self.store, workflow)
        with self.store.transaction() as db:
            db.execute("INSERT INTO transfers(id,account_uid,infohash,magnet,title,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)", ('transfer-1', '7', 'a' * 40, 'magnet', 'Demo', 'FILES_READY', 0, 0))
            db.execute("INSERT INTO transfer_naming(transfer_id,metadata,auto_rename,status,error,updated_at) VALUES(?,?,?,?,?,?)", ('transfer-1', json.dumps({'bangumi_id': '236'}), 0, 'PENDING', None, 0))
        user = {'id': 7, 'is_admin': False}
        library.limits.configure({'monthly_limit_bytes': 2})
        task = library.enqueue(user, 'transfer-1', {'mikan_id': '236', 'file_ids': ['f1']})
        self.assertEqual(library.run(task['task_id'])['status'], 'paused')
        self.assertEqual(workflow.downloads, 0)
        library.limits.configure({'monthly_limit_bytes': 100})
        resumed = library.run(task['task_id'])
        self.assertEqual(resumed['status'], 'complete')
        self.assertEqual((library.root / 'anime' / '未分类' / task['task_id'] / 'Demo.S01E01.mkv').read_bytes(), b'xyz')
        self.assertEqual(workflow.downloads, 1)

    def test_active_claims_hold_one_slot_and_expired_reservations_are_reclaimed(self):
        library=Library(self.store,_StreamWorkflow())
        library.limits.configure({'max_concurrency':2,'monthly_limit_bytes':9})
        user={'id':7,'is_admin':False}
        ids=[]
        for number in range(3):
            transfer=f'test-transfer-{number}'
            with self.store.transaction() as db:
                db.execute("INSERT INTO transfers(id,account_uid,infohash,magnet,title,state,created_at,updated_at) VALUES(?,?,?,?,?,'FILES_READY',0,0)",
                           (transfer,'7',str(number),'','Demo'))
            ids.append(library.enqueue(user,transfer)['task_id'])
        self.assertIsNotNone(library._claim(ids[0]))
        self.assertIsNotNone(library._claim(ids[1]))
        self.assertIsNone(library._claim(ids[2]))
        with self.store.transaction() as db:db.execute('UPDATE library_tasks SET lease_until=0 WHERE id=?',(ids[0],))
        self.assertIsNotNone(library._claim(ids[2]))
        self.assertIsNone(self.store.one('SELECT 1 FROM traffic_reservations WHERE task_id=?',(ids[0],)))
