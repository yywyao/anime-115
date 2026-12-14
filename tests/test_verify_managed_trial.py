import hashlib
import hmac
import http.server
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.parse import urlsplit

from mikan115.store import Store
from tools.verify_managed_trial import (
    QA_PASSWORD_CONTEXT,
    QA_USERNAME,
    VerificationError,
    verify,
)


class FakeTrialState:
    def __init__(self):
        self.setup_required = True
        self.setup_token = 'private-setup-token-for-test'
        self.password = ''
        self.csrf = 'private-csrf-for-test'
        self.session = 'private-session-for-test'
        self.modes = {'alist': 'automatic', 'openlist': 'automatic', 'sonarr': 'automatic'}
        self.managed = {
            'alist': {'port': 41001, 'credential': 'private-alist-credential-for-test'},
            'openlist': {'port': 41002, 'credential': 'private-openlist-credential-for-test'},
            'sonarr': {'port': 41003, 'credential': 'private-sonarr-credential-for-test'},
        }
        self.requests = []


class FakeTrialHandler(http.server.BaseHTTPRequestHandler):
    state = None

    def log_message(self, *_):
        pass

    def _body(self):
        length = int(self.headers.get('Content-Length', '0'))
        return json.loads(self.rfile.read(length)) if length else {}

    def _send(self, status, payload, *, cookie=False):
        raw = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        if cookie:
            self.send_header(
                'Set-Cookie',
                f'mikan115_session={self.state.session}; Path=/; HttpOnly; SameSite=Lax',
            )
        self.end_headers()
        self.wfile.write(raw)

    def _authenticated(self):
        return self.state.session in self.headers.get('Cookie', '')

    def _status(self, service):
        mode = self.state.modes[service]
        port = self.state.managed[service]['port']
        result = {
            'configured': True,
            'managed': mode == 'automatic',
            'mode': mode,
            'url': f'http://127.0.0.1:{port}',
            'ready': True,
            'code': None,
            'error': None,
        }
        if service == 'sonarr':
            result['api_version'] = 'v3'
        else:
            result['username'] = 'admin'
        return result

    def do_GET(self):
        path = urlsplit(self.path).path
        self.state.requests.append(('GET', path))
        if path == '/api/health':
            return self._send(200, {'ok': True, 'service': 'mikan115'})
        if path == '/api/auth/config':
            return self._send(200, {'setup_required': self.state.setup_required})
        if path == '/api/auth/me':
            if not self._authenticated():
                return self._send(200, {'authenticated': False})
            return self._send(200, {
                'authenticated': True,
                'user': {'username': QA_USERNAME, 'is_admin': True},
                'csrf_token': self.state.csrf,
            })
        if not self._authenticated():
            return self._send(401, {'code': 'LOGIN_REQUIRED'})
        if path == '/api/settings/storage-backend':
            return self._send(200, {'backend': 'alist', 'can_switch': True})
        service = path.rsplit('/', 1)[-1]
        if service in self.state.modes:
            return self._send(200, self._status(service))
        return self._send(404, {'code': 'NOT_FOUND'})

    def do_POST(self):
        path = urlsplit(self.path).path
        self.state.requests.append(('POST', path))
        body = self._body()
        if path == '/api/auth/setup':
            if body.get('setup_token') != self.state.setup_token:
                return self._send(403, {'code': 'SETUP_TOKEN_REQUIRED'})
            self.state.setup_required = False
            self.state.password = body.get('password')
            return self._send(201, {'success': True, 'user': {'username': QA_USERNAME}})
        if path == '/api/auth/login':
            if body.get('username') != QA_USERNAME or body.get('password') != self.state.password:
                return self._send(401, {'code': 'INVALID_CREDENTIALS'})
            return self._send(200, {
                'authenticated': True,
                'csrf_token': self.state.csrf,
            }, cookie=True)
        if not self._authenticated() or self.headers.get('X-CSRF-Token') != self.state.csrf:
            return self._send(403, {'code': 'CSRF_REQUIRED'})
        service = path.rsplit('/', 1)[-1]
        if service not in self.state.modes:
            return self._send(404, {'code': 'NOT_FOUND'})
        if body == {'check': True}:
            pass
        elif body.get('mode') == 'automatic':
            self.state.modes[service] = 'automatic'
        elif body.get('mode') == 'custom':
            credential = body.get('api_key') if service == 'sonarr' else body.get('password')
            if body.get('url') != f"http://127.0.0.1:{self.state.managed[service]['port']}":
                return self._send(409, {'code': 'CONNECTION_FAILED'})
            if credential != self.state.managed[service]['credential']:
                return self._send(409, {'code': 'CONNECTION_FAILED'})
            self.state.modes[service] = 'custom'
        else:
            return self._send(400, {'code': 'INVALID_SETTINGS'})
        return self._send(200, self._status(service))


class VerifyManagedTrial(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.home = self.root / 'trial-home'
        self.app = self.home / 'app'
        self.store = Store(self.app)
        self.state = FakeTrialState()
        key_material = (self.app / 'secret.key').read_bytes().strip()
        self.state.password = 'trial-' + hmac.new(
            key_material,
            QA_PASSWORD_CONTEXT,
            hashlib.sha256,
        ).hexdigest()
        self.store.set_setting('setup_token', self.state.setup_token)
        for service, values in self.state.managed.items():
            self.store.set_setting(
                'managed_windows_' + service,
                self.store.encrypt(json.dumps([values['port'], values['credential']])),
            )
        handler = type('BoundFakeTrialHandler', (FakeTrialHandler,), {'state': self.state})
        self.server = http.server.ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.url = f'http://127.0.0.1:{self.server.server_port}'

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)
        self.temp.cleanup()

    def test_verifies_automatic_custom_roundtrip_and_redacts_secrets(self):
        report = verify(self.home, self.url, expected_backend='alist')
        self.assertEqual(report['status'], 'passed')
        self.assertEqual(report['storage_backend']['selected'], 'alist')
        self.assertTrue(all(value['managed'] for value in report['restored'].values()))
        self.assertTrue(all(value['ready'] for value in report['restored'].values()))
        self.assertEqual(
            {service: state for service, state in self.state.modes.items()},
            {'alist': 'automatic', 'openlist': 'automatic', 'sonarr': 'automatic'},
        )
        serialized = json.dumps(report)
        for value in self.state.managed.values():
            self.assertNotIn(value['credential'], serialized)
        self.assertNotIn(self.state.setup_token, serialized)
        self.assertNotIn(self.state.password, serialized)
        self.assertNotIn(self.state.session, serialized)
        self.assertNotIn(self.state.csrf, serialized)
        self.assertNotIn(self.home.name, serialized)
        self.assertNotIn(QA_USERNAME, serialized)
        self.assertNotIn('"port"', serialized)
        for value in self.state.managed.values():
            self.assertNotIn(str(value['port']), serialized)
        self.assertFalse(report['privacy']['deployment_identity_reported'])
        self.assertFalse(report['privacy']['service_ports_reported'])

    def test_rejects_a_non_loopback_application_origin(self):
        with self.assertRaises(VerificationError) as error:
            verify(self.home, 'https://example.com', expected_backend='alist')
        self.assertEqual(error.exception.code, 'NON_LOOPBACK_APP')

    def test_backend_mismatch_fails_before_custom_changes(self):
        with self.assertRaises(VerificationError) as error:
            verify(self.home, self.url, expected_backend='openlist')
        self.assertEqual(error.exception.code, 'BACKEND_MISMATCH')
        self.assertFalse(any(path.endswith('/sonarr') and method == 'POST'
                             for method, path in self.state.requests))


if __name__ == '__main__':
    unittest.main()
