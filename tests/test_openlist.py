import json
import contextlib
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from mikan115.errors import AppError
from mikan115.openlist import OpenList
from mikan115.storage import create_storage_backend, selected_storage_backend, select_storage_backend
from tests.test_alist_provision import AListHTTP, COOKIE, Store
from tools.configure import configure as configure_deployment


def config(**overrides):
    values = dict(openlist_url='http://openlist:5244', openlist_username='admin',
                  openlist_password='managed-openlist-password', openlist_token='',
                  openlist_managed=True, alist_url='http://alist:5244',
                  alist_username='admin', alist_password='managed-alist-password',
                  alist_token='', alist_managed=True, storage_backend='alist')
    values.update(overrides)
    return SimpleNamespace(**values)


class OpenListAdapterTests(unittest.TestCase):
    def test_factory_uses_deployment_default_and_persisted_selection(self):
        store = Store()
        cfg = config(storage_backend='openlist')
        adapter = create_storage_backend(cfg, store, http=AListHTTP())
        self.assertIsInstance(adapter, OpenList)
        self.assertEqual(adapter.backend, 'openlist')
        select_storage_backend(cfg, store, 'alist')
        self.assertEqual(selected_storage_backend(cfg, store), 'alist')
        self.assertEqual(create_storage_backend(cfg, store, http=AListHTTP()).backend, 'alist')
        with self.assertRaises(AppError):
            select_storage_backend(cfg, store, 'unsupported')

    def test_settings_and_credentials_are_separate_from_alist(self):
        store = Store()
        http = AListHTTP()
        http.statuses = ['work']
        openlist = OpenList(config(), store, http)
        self.assertTrue(openlist.status(check=True)['ready'])
        self.assertTrue(openlist.status()['managed'])
        self.assertEqual(openlist.credentials(), ('', 'managed-openlist-password'))
        self.assertNotIn('openlist_connection', store.values)
        result = openlist.configure({'url': 'https://custom-openlist.test', 'username': 'owner',
                                      'password': 'custom-openlist-password'})
        self.assertEqual(result['mode'], 'custom')
        self.assertNotIn('custom-openlist-password', json.dumps(result))
        self.assertIn('openlist_connection', store.values)
        self.assertNotIn('alist_connection', store.values)
        self.assertEqual(store.values.get('alist_credentials'), None)

    def test_provisioning_uses_independent_marker_and_115_cloud_driver(self):
        store = Store()
        http = AListHTTP()
        http.statuses = ['work']
        openlist = OpenList(config(), store, http)
        sid = openlist.provision(COOKIE, '501', '22', '/mikan115-test', 'mikan115:test:501')
        row = http.storages[0]
        self.assertEqual(sid, row['id'])
        self.assertEqual(row['driver'], '115 Cloud')
        self.assertEqual(row['remark'], 'mikan115:test:501:openlist')
        self.assertEqual(openlist.inspect_reserved_mount('/mikan115-test', 'mikan115:test:501')['state'], 'managed')
        self.assertTrue(any(call[1].endswith('/api/admin/meta/create') for call in http.calls))
        self.assertTrue(any(call[1].endswith('/api/admin/storage/create') for call in http.calls))

    def test_backend_choice_does_not_probe_services(self):
        store = Store()
        cfg = config()
        result = select_storage_backend(cfg, store, 'openlist')
        self.assertEqual(result, {'backend': 'openlist'})
        self.assertEqual(store.values, {'storage_backend': 'openlist'})

    def test_fresh_deployment_generates_private_openlist_bootstrap_password(self):
        with tempfile.TemporaryDirectory() as temp:
            with contextlib.redirect_stdout(io.StringIO()):
                configure_deployment(Path(temp))
            text = (Path(temp) / '.env').read_text(encoding='utf-8')
            self.assertIn('OPENLIST_ADMIN_PASSWORD=', text)
            self.assertIn('MIKAN_STORAGE_BACKEND=alist', text)
            self.assertIn('OPENLIST_MANAGED=0', text)


if __name__ == '__main__':
    unittest.main()
