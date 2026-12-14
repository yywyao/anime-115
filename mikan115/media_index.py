"""Read individual immutable Media Index records with the published hashes."""
import hashlib
import json
import re
import threading
import time

from .errors import ProviderError
from .http_client import HTTP


class MediaIndex:
    base = 'https://raw.githubusercontent.com/anilifecommunity/media-index/main/'

    def __init__(self, http=None):
        self.http = http or HTTP(timeout=8)
        self._lock = threading.RLock()
        self._release = None
        self._release_until = 0
        self._buckets = {}

    def read(self, path, expected=None):
        if not re.fullmatch(r'[A-Za-z0-9_./-]+\.json', path) or '..' in path.split('/'):
            raise ProviderError('MEDIA_INDEX_PATH', 'Media Index 路径无效')
        raw = self.http.bytes('GET', self.base + path, limit=4 * 1024 * 1024)
        if expected:
            digest = expected.get('sha256')
            if (not re.fullmatch(r'[a-f0-9]{64}', str(digest))
                    or hashlib.sha256(raw).hexdigest() != digest
                    or (expected.get('bytes') is not None and len(raw) != expected['bytes'])):
                raise ProviderError('MEDIA_INDEX_INTEGRITY', 'Media Index 完整性校验失败')
        try:
            value = json.loads(raw)
        except (ValueError, UnicodeError):
            raise ProviderError('MEDIA_INDEX_INVALID', 'Media Index 格式无效') from None
        if not isinstance(value, dict):
            raise ProviderError('MEDIA_INDEX_INVALID', 'Media Index 格式无效')
        return value

    def release(self):
        with self._lock:
            if self._release and self._release_until > time.monotonic():
                return self._release
            pointer = self.read('manifest.json')
            release = pointer.get('releaseId')
            if (pointer.get('contract') != 'anilife.media'
                    or not re.fullmatch(r'rel-[a-f0-9]{16}', str(release))
                    or pointer.get('releaseManifest') != f'releases/{release}/manifest.json'):
                raise ProviderError('MEDIA_INDEX_INVALID', 'Media Index 版本无效')
            manifest = self.read(pointer['releaseManifest'], {'sha256': pointer.get('manifestSha256')})
            if manifest.get('releaseId') != release or manifest.get('contract') != 'anilife.media':
                raise ProviderError('MEDIA_INDEX_INVALID', 'Media Index 版本不一致')
            self._release = release, manifest
            self._release_until = time.monotonic() + 300
            return self._release

    def record(self, namespace, key):
        release, manifest = self.release()
        bucket = hashlib.sha256(key.encode()).hexdigest()[:2]
        path = f'{namespace}/{bucket}/{key}.json'
        bucket_path = f'manifests/{namespace}/{bucket}.json'
        expected = next((row for row in ((manifest.get('manifests') or {}).get(namespace) or {}).get('files', [])
                         if row.get('path') == bucket_path), None)
        if not expected:
            return {}
        with self._lock:
            bucket_manifest = self._buckets.get((release, bucket_path))
            if bucket_manifest is None:
                bucket_manifest = self.read(f'releases/{release}/' + bucket_path, expected)
                if len(self._buckets) >= 128:self._buckets.clear()
                self._buckets[release, bucket_path] = bucket_manifest
        record = next((row for row in bucket_manifest.get('files', []) if row.get('path') == path and row.get('key') == key), None)
        return self.read(f'releases/{release}/' + path, record) if record else {}

    def fetch(self, work, *, include_episodes=True):
        ids = work.get('provider_ids') or {}
        ident = str(ids.get('anilist') or '')
        if not ident.isdigit() or int(ident) <= 0:
            return {}
        key = 'al-' + ident
        media = self.record('media', key)
        if not media:return {}
        actual = media.get('ids') or {}
        if (media.get('mediaKey') != key or media.get('kind') != 'ANIME'
                or str(actual.get('anilist')) != ident
                or any(ids.get(provider) and actual.get(provider) and str(ids[provider]) != str(actual[provider])
                       for provider in ('bangumi', 'mal', 'tvdb'))):
            raise ProviderError('MEDIA_INDEX_ID_MISMATCH', 'Media Index 作品关联不一致')
        episodes = self.record('episodes', key) if include_episodes and (media.get('episodes') or {}).get('available') else {}
        return {'anilist_id': ident, 'images': media.get('images') or {},
                'episodes': episodes.get('episodes') or [], 'release': self.release()[0]}
