import json
from pathlib import Path
import time
from types import SimpleNamespace
from unittest.mock import patch

from mikan115 import releases
from mikan115.notifications import KEY, Notifications, emit
from mikan115.store import Store
from tests import test_library as library_fixtures
from tests.test_workflow import Harness


class NotificationIntegrationTests(Harness):
    endpoint = '/api/settings/notifications'

    def subscribe(self, *events):
        response, body, _ = self.request('POST', self.endpoint, {
            'channel': 'inbox', 'enabled': True, 'events': list(events),
        })
        self.assertEqual(response, 200, body)

    def inbox_events(self):
        return [item['event'] for item in self.app.notifications.inbox()['items']]

    def test_published_telegram_settings_outbox_and_test_send_survive_reopen(self):
        token = '123456789:fixture_token_for_offline_test'
        chat_id = '-1001234567890'
        # The public release d48630a stored this encrypted document and
        # attached the channel revision to its pending delivery.
        stored = self.store.encrypt(json.dumps({'telegram': {
            'enabled': True, 'events': ['cloud_ready'], 'secret': token,
            'chat_id': chat_id, 'revision': 'fixture-published-revision',
        }}))
        self.store.set_setting(KEY, stored)
        event_id = '1' * 32
        stamp = time.time() - 10
        with self.store.transaction() as db:
            db.execute('INSERT INTO notification_events VALUES(?,?,?,?,0,NULL)',
                       (event_id, 'cloud_ready', 'fixture-published-dedupe', stamp))
            db.execute('INSERT INTO notification_delivery(event_id,channel,revision,state,due_at) VALUES(?,?,?,?,?)',
                       (event_id, 'telegram', 'fixture-published-revision', 'pending', stamp))

        reopened = Store(self.store.data)
        self.app.notifications = Notifications(reopened)
        emit(reopened, 'cloud_failed', 'fixture-unsubscribed')
        code, settings, _ = self.request('GET', self.endpoint)
        self.assertEqual(code, 200)
        self.assertEqual(settings['channels']['telegram'], {
            'enabled': True, 'configured': True, 'events': ['cloud_ready'],
        })
        self.assertEqual(reopened.setting(KEY), stored)
        for secret in (token, chat_id):
            self.assertNotIn(secret, json.dumps(settings))
            self.assertNotIn(secret, stored)

        with patch('mikan115.notifications.PublicHTTPS') as https:
            conn = https.return_value
            response = conn.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"ok":true}'
            self.assertEqual(self.request('POST', self.endpoint + '/test', {'channel': 'telegram'})[0], 200)
            https.assert_not_called()
            self.app.notifications.tick(stamp + 1)
            self.app.notifications.tick(stamp + 31)
            self.assertEqual(https.call_count, 2)
            self.assertEqual(https.call_args.args, ('api.telegram.org',))
            deliveries = conn.request.call_args_list
            self.assertEqual(deliveries[0].args[:2], ('POST', f'/bot{token}/sendMessage'))
            self.assertEqual(deliveries[0].args[3]['Idempotency-Key'], event_id)
            self.assertEqual([json.loads(call.args[2]) for call in deliveries], [
                {'chat_id': chat_id, 'text': '115 转存完成'},
                {'chat_id': chat_id, 'text': '通知测试'},
            ])

            code, body, _ = self.request('POST', self.endpoint, {
                'channel': 'telegram', 'enabled': True,
                'events': ['cloud_ready', 'cloud_failed'], 'secret': '', 'chat_id': '',
            })
            self.assertEqual(code, 200, body)
            emit(reopened, 'cloud_failed', 'fixture-subscription')
            emit(reopened, 'cloud_failed', 'fixture-subscription')
            self.app.notifications.tick(stamp + 61)
            self.assertEqual(https.call_count, 3)
            self.assertEqual(json.loads(conn.request.call_args.args[2]), {
                'chat_id': chat_id, 'text': '115 转存失败',
            })
        _, status, _ = self.request('GET', self.endpoint)
        self.assertEqual([delivery['state'] for delivery in status['deliveries']], ['sent'] * 3)

    def test_telegram_ambiguous_network_failure_is_not_retried_automatically(self):
        token = '123456789:fixture_token_for_offline_test'
        self.app.notifications.configure({
            'channel': 'telegram', 'enabled': True, 'events': ['cloud_ready'],
            'secret': token, 'chat_id': '-1001234567890',
        })
        emit(self.store, 'cloud_ready', 'fixture-ambiguous-delivery')
        now = time.time()
        with patch('mikan115.notifications.PublicHTTPS') as https:
            conn = https.return_value
            conn.request.side_effect = TimeoutError('fixture timeout after request')
            self.app.notifications.tick(now + 1)
            _, status, _ = self.request('GET', self.endpoint)
            self.assertEqual([delivery['state'] for delivery in status['deliveries']], ['failed'])
            self.app.notifications.tick(now + 120)
            self.assertEqual(conn.request.call_count, 1)
            conn.request.side_effect = None
            response = conn.getresponse.return_value.__enter__.return_value
            response.status = 200
            response.read.return_value = b'{"ok":true}'
            code, result, _ = self.request('POST', self.endpoint + '/retry', {
                'id': status['deliveries'][0]['id'], 'channel': 'telegram',
            })
            self.assertEqual(code, 200, result)
            self.app.notifications.tick(now + 200)
            self.assertEqual(conn.request.call_count, 2)
            _, status, _ = self.request('GET', self.endpoint)
            self.assertEqual([delivery['state'] for delivery in status['deliveries']], ['sent'])

    def test_release_matching_review_and_failed_automation_are_distinct(self):
        self.subscribe('release_found', 'rule_matched', 'review_pending', 'automation_failed')
        self.catalog.save_works([{
            'id': 'mikan:236', 'mikan_id': '236', 'title': 'Fixture Show',
            'series_title': 'Fixture Show', 'provider_ids': {'bangumi': '101'},
            'tmdb_id': 77, 'tmdb_season': 2,
            'tmdb_mapping': {'status': 'linked', 'id': 77, 'type': 'tv', 'season': 2},
        }])
        self.app.rss.episode_aligner = None
        endpoint = '/api/auto-downloader'
        draft = {'work_ids': ['mikan:236'], 'mode': 'review', 'include_existing': True,
                 'rules': {'resolutions': ['1080p'], 'rename': False}}

        def release(episode, resolution):
            key = f'{episode:064x}'
            title = f'[Fixture] Fixture Show S02E{episode:02d} [{resolution}][简日]'
            return {'key': key, 'legacy_key': key, 'title': title,
                    'release': releases.parse(title, '7'), 'size': 512_000_000,
                    'provider': 'mikan', 'bangumi_id': '236', 'published_at': time.time(),
                    'infohash': key[-40:], 'magnet': 'magnet:?xt=urn:btih:' + key[-40:], 'torrent': ''}

        accepted = release(1, '1080p')
        filtered = release(2, '720p')
        rows = [accepted, filtered]

        def entries(source):
            return [{**item, 'source_key': source.key} for item in rows] if source.provider == 'mikan' else []

        with patch.object(self.app.rss.feeds, 'entries', side_effect=entries):
            code, preview, _ = self.request('POST', endpoint, {'action': 'preview', 'data': draft})
            self.assertEqual(code, 200, preview)
            code, result, _ = self.request('POST', endpoint, {
                'action': 'save', 'data': draft, 'token': preview['token'],
            })
            self.assertEqual(code, 200, result)
            ident = result['ids'][0]
            self.assertEqual(self.request('POST', endpoint, {'action': 'settings', 'data': {'enabled': True}})[0], 200)
            for _ in range(2):
                self.app.rss.poll({'id': ident})
            self.assertCountEqual(self.inbox_events(), ['release_found', 'release_found', 'rule_matched', 'review_pending'])
            code, result, _ = self.request('POST', endpoint, {
                'action': 'approve', 'id': ident, 'item_id': accepted['key'],
            })
            self.assertEqual(code, 200, result)
            self.app.rss.poll({'id': ident})
        self.assertEqual(self.inbox_events().count('automation_failed'), 1)
        self.assertEqual(self.state.submit_count, 0)

    def test_durable_changes_and_update_detection_use_credential_free_messages(self):
        self.subscribe('cloud_ready', 'cloud_failed', 'naming_done', 'organize_done',
                       'automation_failed', 'update_available')
        self.store.log('info', 'transfer', 'TASK_STATE', 'fixture-ready', stage='FILES_READY')
        self.store.log('info', 'transfer', 'TASK_STATE', 'fixture-failed', stage='FAILED')
        self.store.log('info', 'naming', 'NAMING_DONE', 'fixture-ready', files=2)
        self.store.log('info', 'storage', 'FILES_PUBLISHED', 'fixture-ready', files=2)
        for code in ['NOTIFICATION_WORKER_FAILED', 'UNEXPECTED_ERROR', 'UNEXPECTED_ERROR']:
            self.store.log('error', 'server', 'WORKER_FAILED', code=code)
        manifests = [{'version': version * 40, 'files': {'run.py': {'sha': '0' * 40}}}
                     for version in ('a', 'a', 'b')]
        with patch.object(self.app.updates, 'manifest', side_effect=manifests):
            for _ in manifests:
                self.assertTrue(self.app.updates.check()['available'])
        self.assertCountEqual(self.inbox_events(), ['cloud_ready', 'cloud_failed', 'naming_done',
            'organize_done', 'automation_failed', 'update_available', 'update_available'])
        items = json.dumps(self.app.notifications.inbox())
        self.assertNotIn('fixture-ready', items)
        self.assertNotIn('UNEXPECTED_ERROR', items)

    def test_expired_cookie_from_transfer_poll_notifies_once_and_can_recover(self):
        self.subscribe('cookie_expired', 'service_recovered')
        self.bind()
        job = self.create()
        self.assertEqual(job['state'], 'CLOUD_DOWNLOADING')
        self.state.expired = True
        self.app.workflow.poll(job['id'])
        self.assertEqual(self.app.workflow.get(self.user, job['id'])['state'], 'AUTH_REQUIRED')
        self.assertFalse(self.app.workflow.cookie_verified())
        for _ in range(2):
            self.app.notifications.check_services(self.app.alist, self.app.sonarr)
        self.assertEqual(self.inbox_events(), ['cookie_expired'])
        self.state.expired = False
        self.bind()
        self.app.notifications.check_services(self.app.alist, self.app.sonarr)
        self.assertEqual(self.inbox_events(), ['service_recovered', 'cookie_expired'])

    def test_vps_disk_and_quota_alerts_deduplicate_and_terminal_state_notifies(self):
        self.subscribe('disk_low', 'quota_reached', 'vps_failed', 'vps_ready')
        with self.store.transaction() as db:
            db.execute('INSERT INTO transfers(id,account_uid,infohash,magnet,title,state,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                       ('transfer-1', '7', 'a' * 40, 'magnet:?xt=urn:btih:' + 'a' * 40, 'fixture', 'FILES_READY', 0, 0))
        library = self.app.library
        library.workflow = library_fixtures.Workflow([{'id': 'f1', 'name': 'Fixture.S01E01.mkv', 'size': 3}], {'f1': b'one'})
        queued = library.enqueue(self.user, 'transfer-1', {'file_ids': ['f1']})['task_id']
        library.limits.configure({'monthly_limit_bytes': 2, 'disk_floor_bytes': 100})
        with patch('mikan115.resource_limits.shutil.disk_usage', return_value=SimpleNamespace(free=100)):
            for _ in range(2):
                self.assertIsNone(library._claim(queued))
        self.assertCountEqual(self.inbox_events(), ['disk_low', 'quota_reached'])
        library.limits.configure({'monthly_limit_bytes': 0, 'disk_floor_bytes': 0})
        item = self.store.one('SELECT target_path FROM library_items WHERE library_task_id=?', (queued,))
        path = Path(item['target_path'])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b'own')
        self.assertEqual(library.run(queued)['status'], 'failed')
        path.unlink()
        library.retry(self.user, queued)
        self.assertEqual(library.run(queued)['status'], 'complete')
        self.assertCountEqual(self.inbox_events(), ['disk_low', 'quota_reached', 'vps_failed', 'vps_ready'])
