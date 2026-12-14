"""Verify a private managed Windows trial without printing credentials."""
import argparse
import hashlib
import hmac
import http.cookiejar
import ipaddress
import json
import sqlite3
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from cryptography.fernet import Fernet, InvalidToken


QA_USERNAME = 'trial-qa-admin'
QA_PASSWORD_CONTEXT = b'anime115-managed-trial-admin-v1'
MANAGED_SERVICES = ('alist', 'openlist', 'sonarr')
STATUS_PATHS = {
    'alist': '/api/settings/alist',
    'openlist': '/api/settings/openlist',
    'sonarr': '/api/settings/sonarr',
}


class VerificationError(RuntimeError):
    def __init__(self, message, *, code='TRIAL_VERIFICATION_FAILED', status=None):
        super().__init__(message)
        self.code = code
        self.status = status


def _loopback_url(value):
    try:
        parsed = urllib.parse.urlsplit(str(value))
        port = parsed.port
    except ValueError as error:
        raise VerificationError('Application URL is invalid', code='INVALID_APP_URL') from error
    if (parsed.scheme not in {'http', 'https'} or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment or parsed.path not in {'', '/'}):
        raise VerificationError('Application URL must be a plain loopback origin', code='INVALID_APP_URL')
    host = parsed.hostname
    try:
        loopback = ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = host == 'localhost'
    if not loopback:
        raise VerificationError('Refusing to send local credentials outside loopback', code='NON_LOOPBACK_APP')
    return urllib.parse.urlunsplit((parsed.scheme, parsed.netloc, '', '', '')), port


def _read_private_state(home):
    app = (Path(home) / 'app').resolve()
    database = app / 'mikan115.sqlite'
    key_file = app / 'secret.key'
    if not database.is_file() or not key_file.is_file():
        raise VerificationError('Managed trial data is incomplete', code='TRIAL_DATA_MISSING')
    key_material = key_file.read_bytes().strip()
    try:
        cipher = Fernet(key_material)
        connection = sqlite3.connect(database.as_uri() + '?mode=ro', uri=True)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        try:
            settings = {
                row['key']: row['value']
                for row in connection.execute('SELECT key,value FROM settings').fetchall()
            }
            user_count = connection.execute('SELECT COUNT(*) FROM users').fetchone()[0]
        finally:
            connection.close()
    except (InvalidToken, sqlite3.Error, ValueError) as error:
        raise VerificationError('Managed trial data could not be read', code='TRIAL_DATA_INVALID') from error

    managed = {}
    for service in MANAGED_SERVICES:
        encrypted = settings.get('managed_windows_' + service)
        if not encrypted:
            raise VerificationError('Managed service state is missing', code='MANAGED_STATE_MISSING')
        try:
            value = json.loads(cipher.decrypt(encrypted.encode()).decode())
            port, credential = value
        except (InvalidToken, ValueError, TypeError, UnicodeError) as error:
            raise VerificationError('Managed service state could not be decrypted', code='MANAGED_STATE_INVALID') from error
        if type(port) is not int or not 1 <= port <= 65535 or not isinstance(credential, str) or len(credential) < 16:
            raise VerificationError('Managed service state is invalid', code='MANAGED_STATE_INVALID')
        managed[service] = {'url': f'http://127.0.0.1:{port}', 'port': port, 'credential': credential}

    password = 'trial-' + hmac.new(key_material, QA_PASSWORD_CONTEXT, hashlib.sha256).hexdigest()
    return {
        'database': database,
        'setup_token': settings.get('setup_token', ''),
        'setup_required': user_count == 0,
        'managed': managed,
        'qa_password': password,
    }


def _safe_status(payload):
    if not isinstance(payload, dict):
        raise VerificationError('Settings response is invalid', code='INVALID_SETTINGS_RESPONSE')
    return {
        'configured': payload.get('configured') is True,
        'managed': payload.get('managed') is True,
        'mode': payload.get('mode'),
        'ready': payload.get('ready') is True,
        'code': payload.get('code'),
        'selected': payload.get('selected') is True,
        'api_version': payload.get('api_version'),
        'error_present': bool(payload.get('error')),
    }


def _require_status(payload, *, mode, managed, label):
    safe = _safe_status(payload)
    if not safe['configured'] or not safe['ready'] or safe['code'] is not None:
        detail = (
            f"{label} is not ready "
            f"(configured={safe['configured']}, managed={safe['managed']}, "
            f"mode={safe['mode']}, code={safe['code']})"
        )
        raise VerificationError(detail, code='SERVICE_NOT_READY')
    if safe['mode'] != mode or safe['managed'] is not managed:
        raise VerificationError(label + ' returned an unexpected mode', code='UNEXPECTED_CONNECTION_MODE')
    return safe


class TrialClient:
    def __init__(self, base_url, timeout=20):
        self.base_url, self.port = _loopback_url(base_url)
        self.timeout = timeout
        self.csrf = ''
        self.jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),
            urllib.request.HTTPCookieProcessor(self.jar),
        )

    def request(self, method, path, body=None, *, csrf=False):
        headers = {'Accept': 'application/json'}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers['Content-Type'] = 'application/json'
        if csrf:
            headers['X-CSRF-Token'] = self.csrf
        request = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            response = self.opener.open(request, timeout=self.timeout)
        except urllib.error.HTTPError as error:
            response = error
        except OSError as error:
            raise VerificationError('Application is unavailable', code='APP_UNAVAILABLE') from error
        with response:
            try:
                payload = json.load(response)
            except (ValueError, UnicodeError):
                payload = None
            if not 200 <= response.status < 300:
                code = payload.get('code') if isinstance(payload, dict) else None
                raise VerificationError(
                    f'{method} {path} was rejected',
                    code=code or 'APP_REQUEST_REJECTED',
                    status=response.status,
                )
            if not isinstance(payload, dict):
                raise VerificationError('Application returned invalid JSON', code='INVALID_APP_RESPONSE')
            if isinstance(payload.get('csrf_token'), str):
                self.csrf = payload['csrf_token']
            return payload

    def authenticate(self, state):
        health = self.request('GET', '/api/health')
        if health.get('ok') is not True or health.get('service') != 'mikan115':
            raise VerificationError('Application health response is invalid', code='INVALID_APP_HEALTH')
        auth = self.request('GET', '/api/auth/config')
        if auth.get('setup_required') is True:
            if not state['setup_token']:
                raise VerificationError('Setup token is unavailable', code='SETUP_TOKEN_MISSING')
            self.request('POST', '/api/auth/setup', {
                'username': QA_USERNAME,
                'password': state['qa_password'],
                'setup_token': state['setup_token'],
            })
            auth_mode = 'created_synthetic_admin'
        else:
            auth_mode = 'logged_in'
        login = self.request('POST', '/api/auth/login', {
            'username': QA_USERNAME,
            'password': state['qa_password'],
        })
        if login.get('authenticated') is not True or not login.get('csrf_token'):
            raise VerificationError('Synthetic administrator login failed', code='QA_LOGIN_FAILED')
        me = self.request('GET', '/api/auth/me')
        user = me.get('user') or {}
        if me.get('authenticated') is not True or user.get('username') != QA_USERNAME or user.get('is_admin') is not True:
            raise VerificationError('Synthetic administrator session is invalid', code='QA_SESSION_INVALID')
        return auth_mode


def _custom_roundtrip(client, service, managed, *, api_version=None):
    if service == 'sonarr':
        custom_body = {
            'mode': 'custom',
            'url': managed['url'],
            'api_key': managed['credential'],
            'api_version': api_version or 'v3',
        }
    else:
        custom_body = {
            'mode': 'custom',
            'url': managed['url'],
            'username': 'admin',
            'password': managed['credential'],
        }
    custom = client.request('POST', STATUS_PATHS[service], custom_body, csrf=True)
    custom_safe = _require_status(custom, mode='custom', managed=False, label=service + ' custom connection')
    restored = client.request('POST', STATUS_PATHS[service], {'mode': 'automatic'}, csrf=True)
    restored_safe = _require_status(restored, mode='automatic', managed=True, label=service + ' automatic connection')
    return custom_safe, restored_safe


def _checked_status(client, service, selected):
    payload = client.request('GET', STATUS_PATHS[service])
    if service in {'alist', 'openlist'} and service != selected:
        payload = client.request('POST', STATUS_PATHS[service], {'check': True}, csrf=True)
    return payload


def _contains_plaintext(database, secrets):
    raw = database.read_bytes()
    return any(secret.encode() in raw for secret in secrets)


def _assert_report_private_values(report, home, client, state):
    serialized = json.dumps(report, ensure_ascii=False)
    private_values = [
        Path(home).resolve().name,
        QA_USERNAME,
        str(client.port),
        state.get('setup_token', ''),
        state.get('qa_password', ''),
    ]
    private_values.extend(str(value['port']) for value in state['managed'].values())
    private_values.extend(value['credential'] for value in state['managed'].values())
    found = any(value and value in serialized for value in private_values)
    if found:
        raise VerificationError(
            'A private deployment value appeared in the report',
            code='PRIVATE_VALUE_IN_REPORT',
        )


def verify(home, app_url, *, expected_backend=None, generated_at=None):
    state = _read_private_state(home)
    client = TrialClient(app_url)
    auth_mode = client.authenticate(state)

    backend = client.request('GET', '/api/settings/storage-backend')
    selected = backend.get('backend')
    if selected not in {'alist', 'openlist'}:
        raise VerificationError('Selected storage backend is invalid', code='INVALID_STORAGE_BACKEND')
    if expected_backend and selected != expected_backend:
        raise VerificationError('Selected storage backend does not match the trial home', code='BACKEND_MISMATCH')

    automatic = {}
    for service in MANAGED_SERVICES:
        payload = _checked_status(client, service, selected)
        automatic[service] = _require_status(
            payload,
            mode='automatic',
            managed=True,
            label=service + ' automatic connection',
        )

    custom = {}
    restored = {}
    try:
        for service in ('alist', 'openlist'):
            custom[service], restored[service] = _custom_roundtrip(client, service, state['managed'][service])
        custom['sonarr'], restored['sonarr'] = _custom_roundtrip(
            client,
            'sonarr',
            state['managed']['sonarr'],
            api_version=automatic['sonarr']['api_version'] or 'v3',
        )
    finally:
        # A failed custom preflight may leave an encrypted custom override behind.
        # Restore every service through the normal API before reporting failure.
        for service in MANAGED_SERVICES:
            try:
                client.request('POST', STATUS_PATHS[service], {'mode': 'automatic'}, csrf=True)
            except VerificationError:
                pass

    final = {}
    for service in MANAGED_SERVICES:
        payload = _checked_status(client, service, selected)
        final[service] = _require_status(
            payload,
            mode='automatic',
            managed=True,
            label=service + ' restored connection',
        )

    secrets = [state['managed'][service]['credential'] for service in MANAGED_SERVICES]
    plaintext_found = _contains_plaintext(state['database'], secrets)
    if plaintext_found:
        raise VerificationError('Managed credentials were found in plaintext at rest', code='PLAINTEXT_CREDENTIALS')

    report = {
        'schema_version': 1,
        'generated_at': generated_at or datetime.now().astimezone().isoformat(timespec='seconds'),
        'status': 'passed',
        'app': {
            'authenticated': auth_mode in {'created_synthetic_admin', 'logged_in'},
            'credentials_reported': False,
        },
        'storage_backend': {
            'selected': selected,
            'expected': expected_backend,
            'can_switch': backend.get('can_switch') is True,
        },
        'automatic': automatic,
        'custom_roundtrip': custom,
        'restored': final,
        'secret_hygiene': {
            'plaintext_managed_credentials_found_in_sqlite': False,
            'checked_services': list(MANAGED_SERVICES),
        },
        'privacy': {
            'private_trial_values_reported': False,
            'deployment_identity_reported': False,
            'service_ports_reported': False,
        },
        'checks': [
            'synthetic_admin_authenticated',
            'selected_backend_matches_home',
            'all_managed_services_automatic_and_ready',
            'alist_custom_and_automatic_roundtrip',
            'openlist_custom_and_automatic_roundtrip',
            'sonarr_custom_and_automatic_roundtrip',
            'managed_credentials_not_plaintext_in_sqlite',
            'no_private_deployment_values_in_report',
        ],
    }
    _assert_report_private_values(report, home, client, state)
    return report


def _write_report(path, report):
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=target.parent, delete=False) as output:
        temporary = Path(output.name)
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write('\n')
    temporary.replace(target)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', type=Path, required=True)
    parser.add_argument('--app-url', required=True)
    parser.add_argument('--expect-backend', choices=('alist', 'openlist'))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--timeout', type=float, default=20)
    args = parser.parse_args(argv)
    try:
        report = verify(
            args.home,
            args.app_url,
            expected_backend=args.expect_backend,
        )
        if args.output:
            _write_report(args.output, report)
    except VerificationError as error:
        failure = {
            'status': 'failed',
            'code': error.code,
            'detail': str(error),
            'http_status': error.status,
        }
        print(json.dumps(failure, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
