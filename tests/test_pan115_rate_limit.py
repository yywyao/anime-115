from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from mikan115.cloud_layout import CloudLayout
from mikan115.config import Config
from mikan115.errors import ProviderError
from mikan115.pan115 import Pan115, Pan115RateLimit
from mikan115.store import Store
from mikan115.workflow import Workflow


class Pan115Cooldown(unittest.TestCase):
    def setUp(self):
        self.now = 1000
        self.http = Mock()
        self.http.json.return_value = {'state': True, 'cid': '1', 'data': []}
        for fixture in (patch('mikan115.pan115._ACCOUNT_GATES', {}),
                        patch('mikan115.pan115.monotonic', side_effect=lambda: self.now),
                        patch('mikan115.pan115.sleep', side_effect=self.advance)):
            fixture.start()
            self.addCleanup(fixture.stop)

    def advance(self, seconds):
        self.now += seconds

    def client(self, uid='42', **kwargs):
        return Pan115(f'UID={uid}; CID=synthetic-fixture-cid; SEID=synthetic-fixture-seid', self.http, **kwargs)

    def test_405_cools_shared_account_without_repeating_move(self):
        upstream = ProviderError('UPSTREAM_HTTP_ERROR', uncertain=True)
        upstream.provider_status = 405
        self.http.json.side_effect = upstream
        with self.assertRaises(Pan115RateLimit) as moved:
            self.client('42_web').move_file('100', '1')
        self.assertTrue(moved.exception.uncertain)

        self.http.json.side_effect = None
        with self.assertRaises(Pan115RateLimit) as waiting:
            self.client('42_other').list_files('1')
        self.assertFalse(waiting.exception.uncertain)
        self.assertEqual(self.http.json.call_count, 1)
        self.assertEqual(self.client('43').list_files('1'), [])

        self.advance(waiting.exception.retry_after)
        self.assertEqual(self.client().list_files('1'), [])
        self.assertEqual([call.args[0] for call in self.http.json.call_args_list], ['POST', 'GET', 'GET'])

    def test_429_only_uses_the_gate_for_the_direct_provider(self):
        upstream = ProviderError('UPSTREAM_HTTP_ERROR')
        upstream.provider_status = 429
        self.http.json.side_effect = upstream
        for _ in range(2):
            with self.assertRaises(Pan115RateLimit) as limited:
                self.client().list_files('1')
            self.advance(limited.exception.retry_after)
        self.assertEqual(self.now, 1360)
        with self.assertRaises(ProviderError) as other:
            self.client(web_base='https://storage.example').list_files('1')
        self.assertIs(other.exception, upstream)

    def test_requests_from_different_clients_share_one_pace(self):
        self.client('42_web').list_files('1')
        self.client('42_other').list_files('1')
        self.assertEqual(self.now, 1001)
        self.client('43').list_files('1')
        self.assertEqual(self.now, 1001)

    def test_rate_limited_offline_lookup_has_no_ambiguous_write(self):
        upstream = ProviderError('UPSTREAM_HTTP_ERROR', uncertain=True)
        upstream.provider_status = 429
        self.http.json.side_effect = upstream
        with self.assertRaises(Pan115RateLimit) as limited:
            self.client().find_offline_task('a' * 40, '1')
        self.assertFalse(limited.exception.uncertain)
        self.http.json.assert_called_once()


class LayoutCooldown(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.config = Config(root=Path(self.directory.name), data=Path(self.directory.name) / 'state')

    def layout(self):
        store = Store(self.config.data)
        return CloudLayout(store, Workflow(store, self.config, alist=None), catalog=None)

    def test_cooldown_survives_restart_and_does_not_starve_later_jobs(self):
        layout = self.layout()
        with layout.store.transaction() as db:
            for job in range(6):
                db.execute("""INSERT INTO transfers(id,account_uid,infohash,magnet,title,work_id,state,created_at,updated_at)
                    VALUES(?, '42', ?, '', '', 'fixture', 'FILES_READY', ?, ?)""", (str(job), str(job), job, job))
        layout.publish = Mock(side_effect=Pan115RateLimit(120))
        with patch('mikan115.cloud_layout.time.time', return_value=1000) as clock, patch('mikan115.cloud_layout.enqueue') as notify:
            layout.tick()
            self.assertEqual(layout.publish.call_count, 5)
            notify.assert_not_called()
            row = layout.store.one('SELECT state,error_code,lease_until FROM transfers WHERE id=?', ('0',))
            self.assertEqual(row, {'state': 'FILES_READY', 'error_code': 'PAN115_RATE_LIMITED', 'lease_until': 1120})

            reopened = self.layout()
            reopened.publish = Mock()
            reopened.tick()
            self.assertEqual([call.args[0]['id'] for call in reopened.publish.call_args_list], ['5'])
            reopened.publish.reset_mock()
            clock.return_value = 1120
            reopened.tick()
            self.assertEqual([call.args[0]['id'] for call in reopened.publish.call_args_list], ['0', '1', '2', '3', '4'])

    def test_definite_local_cooldown_releases_only_unsent_series_reservation(self):
        layout = self.layout()
        for uncertain in (False, True):
            with self.subTest(uncertain=uncertain):
                key = str(int(uncertain))
                with layout.store.transaction() as db:
                    db.execute('INSERT INTO cloud_series(series_key,name,pending_name) VALUES(?,?,?)', (key, key, 'pending-' + key))
                pan = Mock()
                pan.list_files.return_value = []
                pan.create_folder.side_effect = Pan115RateLimit(120, uncertain=uncertain)
                with self.assertRaises(Pan115RateLimit):
                    layout.ensure_series(pan, {'root_cid': '1'}, key)
                row = layout.store.one('SELECT create_started FROM cloud_series WHERE series_key=?', (key,))
                self.assertEqual(row['create_started'], int(uncertain))
