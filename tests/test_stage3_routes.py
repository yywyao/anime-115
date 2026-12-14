import urllib.request

from mikan115.storage import selected_storage_backend
from tests.test_workflow import Harness


class StageThreeRoutes(Harness):
    def test_account_management_and_registration_routes_are_disabled(self):
        before=self.store.all('SELECT * FROM users')
        for path in ('/api/admin/users','/api/admin/users/1'):
            self.assertEqual(self.request('GET',path)[0],410)
            self.assertEqual(self.request('POST',path,{'username':'another','password':'synthetic-password'})[0],410)
        self.assertEqual(self.request('POST','/api/auth/register',{'username':'another','password':'synthetic-password'})[0],410)
        self.assertEqual(self.store.all('SELECT * FROM users'),before)

    def test_catalog_time_is_admin_only_and_csrf_protected(self):
        route = '/api/settings/metadata/refresh/daily'
        self.assertEqual(self.request('GET', route, client=urllib.request.build_opener())[0], 401)
        self.assertEqual(self.request('GET', route)[1]['time'], '03:00')
        self.assertEqual(self.request('POST', route, {'time':'04:30'}, csrf=False)[0], 403)
        self.assertEqual(self.request('POST', route, {'time':'25:30'})[0], 400)
        self.assertEqual(self.request('POST', route, {'time':'04:30'})[0], 200)
        self.assertEqual(self.request('GET', route)[1]['time'], '04:30')
        self.legacy_user('regular','test-user-password')
        client=self.legacy_client('regular','test-user-password')
        self.assertEqual(self.request('GET', route,client=client)[0], 401)
        self.assertEqual(self.request('POST', route, {'time':'00:01'},client=client)[0], 401)

    def test_storage_selection_is_admin_only_and_updates_the_workflow(self):
        route = '/api/settings/storage-backend'
        public = urllib.request.build_opener()
        self.assertEqual(self.request('GET', route, client=public)[0], 401)
        self.assertEqual(self.request('POST', route, {'backend': 'openlist'}, csrf=False)[0], 403)
        self.assertEqual(self.request('POST', route, {'backend': []})[0], 400)

        status, data, _ = self.request('POST', route, {'backend': 'openlist'})
        self.assertEqual(status, 200)
        self.assertEqual(data, {'backend': 'openlist', 'can_switch': True})
        self.assertEqual(self.app.workflow.alist.backend, 'openlist')
        self.assertEqual(selected_storage_backend(self.config, self.store), 'openlist')
        self.assertEqual(self.request('GET', '/api/settings/alist')[1]['selected'], False)

        self.legacy_user('regular','test-user-password')
        client=self.legacy_client('regular','test-user-password')
        self.assertEqual(self.request('GET', '/api/settings/openlist',client=client)[0], 401)
        self.assertEqual(self.request('POST', route, {'backend': 'alist'},client=client)[0], 401)

    def test_provider_cannot_switch_with_existing_binding_or_tasks(self):
        self.bind()
        route = '/api/settings/storage-backend'
        self.assertFalse(self.request('GET', route)[1]['can_switch'])
        status, data, _ = self.request('POST', route, {'backend': 'openlist'})
        self.assertEqual((status, data['code']), (409, 'STORAGE_BACKEND_BOUND'))
        self.assertIs(self.app.workflow.alist, self.alist)
        self.assertEqual(selected_storage_backend(self.config, self.store), 'alist')

    def test_automatic_download_routes_require_login_and_csrf(self):
        route = '/api/auto-downloader'
        public = urllib.request.build_opener()
        self.assertEqual(self.request('GET', route, client=public)[0], 401)
        self.assertEqual(self.request('POST', route, {'action': 'check'}, csrf=False)[0], 403)
