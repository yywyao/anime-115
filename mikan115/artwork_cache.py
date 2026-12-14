"""Bounded, private artwork cache for already-authorized public image URLs.

The cache accepts fixed provider image paths and independently confirmed
artwork scopes. Binary files live beside SQLite and remain available when an
upstream refresh fails.
"""

from __future__ import annotations

import hashlib
import http.client
import ipaddress
import io
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import re
import socket
import shutil
import stat
import tempfile
import threading
import time
import urllib.parse
import urllib.error
import urllib.request

from PIL import Image

from .errors import AppError, ProviderError
from .http_client import HTTP


_IMAGE_HOST = "image.tmdb.org"
_IMAGE_PATH = re.compile(r"^/t/p/(?:w92|w154|w185|w342|w500|w780|w1280|original)/[A-Za-z0-9_-]+\.(?:jpe?g|png|webp)$", re.I)
_BANGUMI_HOST = "lain.bgm.tv"
_BANGUMI_PATH = re.compile(r"/pic/(cover|crt|person|prsn)/[a-z]/(?:[A-Za-z0-9_-]{1,40}/){0,4}[A-Za-z0-9_-]{1,120}\.(?:jpe?g|png|webp)", re.I)
_TMDB_SCOPE = r"(?:tv|movie):[0-9]{1,12}(?::s[0-9]{1,4})?(?::e[0-9]{1,5})?"
_BANGUMI_SCOPE = r"bgm:(?:subject|character|person):[0-9]{1,12}"
_KINDS = r"(?:poster|backdrop|person|other)"
_CANDIDATE_KEY = re.compile(rf"{_KINDS}:(?:{_TMDB_SCOPE}|{_BANGUMI_SCOPE}):src:[0-9a-f]{{24}}")
_LEGACY_KEY = re.compile(rf"(?:episode|{_KINDS}):{_TMDB_SCOPE}")
_MIME_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
_FAKE_IP_NET = ipaddress.ip_network("198.18.0.0/15")
_NAT64_NET = ipaddress.ip_network("64:ff9b::/96")
_LOCAL_NAT64_NET = ipaddress.ip_network("64:ff9b:1::/48")
_BINARY_NAME = re.compile(r"[0-9a-f]{64}\.(?:jpg|png|webp)")
_MAGIC = {
    "image/jpeg": lambda data: data.startswith(b"\xff\xd8\xff"),
    "image/png": lambda data: data.startswith(b"\x89PNG\r\n\x1a\n"),
    "image/webp": lambda data: data.startswith(b"RIFF") and data[8:12] == b"WEBP",
}
_IMAGE_FORMAT = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
_MAX_IMAGE_PIXELS = 24_000_000
_MAX_IMAGE_SIDE = 16384

class _RejectArtworkRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        fp.close()
        raise ProviderError("ARTWORK_REDIRECT", "图片来源发生了不受支持的重定向")


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Pin direct sockets, retaining the provider hostname for TLS.

    An environment proxy remains a trusted transport: urllib sends CONNECT
    for the fixed provider hostname. Remote DNS/routing are controlled by
    that proxy. Local origin DNS is validated even with a configured proxy.
    """

    def __init__(self, host, *, origin, addresses, **kwargs):
        super().__init__(host, **kwargs)
        default_connect = self._create_connection

        def connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
            if address[0].lower() != origin:
                return default_connect(address, timeout, source_address)
            last_error = None
            for family, socktype, protocol, _, sockaddr in addresses:
                sock = socket.socket(family, socktype, protocol)
                try:
                    if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                        sock.settimeout(timeout)
                    if source_address:
                        sock.bind(source_address)
                    sock.connect(sockaddr)
                    return sock
                except OSError as error:
                    last_error = error
                    sock.close()
            raise last_error or OSError("No validated artwork address")

        self._create_connection = connect


class _PinnedHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, origin, addresses, context):
        super().__init__(context=context)
        self.origin, self.addresses = origin, addresses

    def https_open(self, request):
        def connection(host, **kwargs):
            return _PinnedHTTPSConnection(host, origin=self.origin, addresses=self.addresses, **kwargs)
        return self.do_open(connection, request, context=self._context)


SCHEMA = """
CREATE TABLE IF NOT EXISTS artwork_cache (
 cache_key TEXT PRIMARY KEY, kind TEXT NOT NULL, source_url TEXT NOT NULL,
 file_name TEXT NOT NULL, mime_type TEXT NOT NULL, size INTEGER NOT NULL,
 sha256 TEXT NOT NULL, state TEXT NOT NULL, error_code TEXT NOT NULL DEFAULT '',
 fetched_at REAL NOT NULL DEFAULT 0, last_accessed REAL NOT NULL DEFAULT 0,
 next_retry REAL NOT NULL DEFAULT 0, updated_at REAL NOT NULL,
 verified_textless INTEGER NOT NULL DEFAULT 0,
 reviewed_at REAL NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS artwork_cache_lru ON artwork_cache(kind,last_accessed);
CREATE INDEX IF NOT EXISTS artwork_cache_review ON artwork_cache(state,kind,updated_at);
CREATE INDEX IF NOT EXISTS artwork_cache_file ON artwork_cache(file_name);
CREATE INDEX IF NOT EXISTS artwork_cache_source ON artwork_cache(source_url,fetched_at);
CREATE TABLE IF NOT EXISTS artwork_candidates (
 candidate_id TEXT PRIMARY KEY, cache_key TEXT NOT NULL, kind TEXT NOT NULL,
 source_url TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
 created_at REAL NOT NULL, reviewed_at REAL NOT NULL DEFAULT 0,
 UNIQUE(cache_key,source_url)
);
CREATE INDEX IF NOT EXISTS artwork_candidates_review ON artwork_candidates(status,created_at);
CREATE TABLE IF NOT EXISTS artwork_approved (
 cache_key TEXT PRIMARY KEY, kind TEXT NOT NULL, source_url TEXT NOT NULL,
 reviewed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS artwork_retries (
 cache_key TEXT NOT NULL, kind TEXT NOT NULL, source_url TEXT NOT NULL,
 next_retry REAL NOT NULL, updated_at REAL NOT NULL,
 PRIMARY KEY(cache_key,source_url)
);
"""


class ArtworkCache:
    """Persistent image bytes with bounded per-kind LRU eviction.

    ``scope`` must be the confirmed provider scope, for example
    ``tv:1399:s2:e3``.  It is used as part of the key and is never inferred
    from a title or a URL.
    """

    DEFAULT_BUDGETS = {"episode": 1024 * 1024 * 1024,
                       "poster": 512 * 1024 * 1024,
                       "backdrop": 512 * 1024 * 1024,
                       "person": 256 * 1024 * 1024,
                       "other": 256 * 1024 * 1024}
    CANDIDATE_TTL = 30 * 86400

    def __init__(self, store, *, root=None, http=None, budgets=None,
                 max_bytes=12 * 1024 * 1024, retry_seconds=900):
        self.store = store
        self.root = Path(root or (store.data / "artwork-cache"))
        if self.root.is_symlink() or getattr(self.root, "is_junction", lambda: False)():
            raise AppError("INVALID_ARTWORK_PATH", "图片缓存路径无效")
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.chmod(0o700)
        self._root_resolved = self.root.resolve()
        now=time.time()
        for partial in self.root.glob(".*.part"):
            try:
                if now-partial.stat().st_mtime > 3600:
                    partial.unlink(missing_ok=True)
            except OSError:
                pass
        self.http = http or HTTP(timeout=20)
        self._validated_files = {}
        configured = {}
        for kind in self.DEFAULT_BUDGETS:
            raw = store.setting("artwork_cache_budget_" + kind)
            try:
                if raw is not None and int(raw) > 0:
                    configured[kind] = int(raw)
            except (TypeError, ValueError):
                pass
        self.budgets = {**self.DEFAULT_BUDGETS, **configured, **(budgets or {})}
        self.max_bytes = max(1, min(12 * 1024 * 1024, int(max_bytes)))
        self.retry_seconds = max(30, int(retry_seconds))
        self._files_lock = threading.RLock()
        self._generations = {kind: 0 for kind in self.DEFAULT_BUDGETS}
        self._pending_deletes = set()
        self._index_lock = threading.RLock()
        self._transport_lock = threading.Lock()
        self._tls_context = None
        self._row_cache = None
        self._queue_lock = threading.Lock()
        self._queued = set()
        self._closed = False
        self._workers = ThreadPoolExecutor(max_workers=6, thread_name_prefix="artwork")
        with self.store.transaction() as connection:
            has_retries = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='artwork_retries'").fetchone()
            connection.executescript(SCHEMA)
            # The cache was introduced before explicit artwork review metadata.
            # Keep existing installations upgradeable without rebuilding or
            # touching their binary files.
            columns = {row[1] for row in connection.execute("PRAGMA table_info(artwork_cache)")}
            if "verified_textless" not in columns:
                connection.execute("ALTER TABLE artwork_cache ADD COLUMN verified_textless INTEGER NOT NULL DEFAULT 0")
            if "reviewed_at" not in columns:
                connection.execute("ALTER TABLE artwork_cache ADD COLUMN reviewed_at REAL NOT NULL DEFAULT 0")
            # Review decisions outlive disposable binary/LRU rows. Upgrade
            # existing verified bytes and previously approved review records.
            connection.execute(
                "INSERT OR IGNORE INTO artwork_approved(cache_key,kind,source_url,reviewed_at) "
                "SELECT cache_key,kind,source_url,reviewed_at FROM artwork_cache WHERE verified_textless=1")
            connection.execute(
                "INSERT OR IGNORE INTO artwork_approved(cache_key,kind,source_url,reviewed_at) "
                "SELECT cache_key,kind,source_url,reviewed_at FROM artwork_candidates WHERE status='approved' "
                "ORDER BY reviewed_at DESC,created_at DESC")
            if not has_retries:
                connection.execute(
                    "INSERT INTO artwork_retries(cache_key,kind,source_url,next_retry,updated_at) "
                    "SELECT cache_key,kind,source_url,next_retry,updated_at FROM artwork_cache WHERE next_retry>0")
        self._approved_sources = {row["cache_key"]: row["source_url"]
                                  for row in self.store.all("SELECT cache_key,source_url FROM artwork_approved")}
        # Recover files left behind by a crash between rename and DB commit,
        # or by Windows holding an evicted image open during the last run.
        with self._files_lock:
            referenced = {row["file_name"] for row in self.store.all("SELECT DISTINCT file_name FROM artwork_cache")}
            for path in self._root_resolved.iterdir():
                if _BINARY_NAME.fullmatch(path.name) and path.name not in referenced:
                    try:
                        status = path.lstat()
                        # Another cache instance may be between rename and
                        # commit; never collect a newly written file.
                        if (stat.S_ISREG(status.st_mode) or stat.S_ISLNK(status.st_mode)) and time.time() - status.st_mtime > 3600:
                            self._remove_unreferenced(path.name)
                    except FileNotFoundError:
                        pass

    @staticmethod
    def key(scope, kind):
        if not isinstance(scope, str) or not re.fullmatch(_TMDB_SCOPE, scope):
            raise AppError("INVALID_ARTWORK_SCOPE", "图片关联范围无效")
        if kind not in ArtworkCache.DEFAULT_BUDGETS:
            raise AppError("INVALID_ARTWORK_KIND", "图片类型无效")
        return f"{kind}:{scope}"

    @staticmethod
    def allowed_url(value):
        """Return a canonical TMDB URL, or an empty string if unsafe."""
        if (not isinstance(value, str) or len(value) > 2048
                or any(ord(char) <= 32 or ord(char) == 127 for char in value)):
            return ""
        try:
            parsed = urllib.parse.urlsplit(value)
            port = parsed.port
        except (UnicodeError, ValueError):
            return ""
        if parsed.scheme != "https" or parsed.hostname != _IMAGE_HOST or parsed.username or parsed.password:
            return ""
        if parsed.query or parsed.fragment or port:
            return ""
        if not _IMAGE_PATH.fullmatch(parsed.path):
            return ""
        return urllib.parse.urlunsplit(("https", _IMAGE_HOST, parsed.path, "", ""))

    @staticmethod
    def candidate_source(scope, kind, value):
        if kind not in {"poster", "backdrop", "person", "other"} or not isinstance(scope, str):
            return ""
        if re.fullmatch(_TMDB_SCOPE, scope):
            return ArtworkCache.allowed_url(value)
        if (not re.fullmatch(_BANGUMI_SCOPE, scope) or not isinstance(value, str) or len(value) > 2048
                or any(ord(char) <= 32 or ord(char) == 127 for char in value)):
            return ""
        try:
            parsed = urllib.parse.urlsplit(value)
            matched = _BANGUMI_PATH.fullmatch(parsed.path)
        except (UnicodeError, ValueError):
            return ""
        if (parsed.scheme != "https" or parsed.netloc != _BANGUMI_HOST or parsed.query or parsed.fragment
                or not matched):
            return ""
        if scope.startswith("bgm:subject:"):
            return value if kind == "poster" and matched[1] == "cover" else ""
        return value if kind == "person" and matched[1] in {"crt", "person", "prsn"} else ""

    @staticmethod
    def valid_key(cache_key):
        return isinstance(cache_key, str) and bool(_LEGACY_KEY.fullmatch(cache_key) or _CANDIDATE_KEY.fullmatch(cache_key))

    @staticmethod
    def _candidate_key(scope, kind, source):
        return f"{kind}:{scope}:src:{hashlib.sha256(source.encode()).hexdigest()[:24]}"

    def _refresh_candidate(self, key, kind, source, generation, verified_textless=False):
        try:
            self._store(key, kind, source, generation=generation, verified_textless=verified_textless,
                        approved_only=verified_textless)
        except (AppError, OSError):
            pass  # Retained in cache state; the catalogue also offers the source URL.
        finally:
            with self._queue_lock:
                self._queued.discard((key, generation))

    def _queue_fetch(self, key, kind, source, generation, *, verified_textless=False):
        # Caller holds _files_lock: queueing and clear use the same epoch.
        with self._queue_lock:
            token = (key, generation)
            if not self._closed and token not in self._queued and len(self._queued) < 64:
                self._queued.add(token)
                self._workers.submit(self._refresh_candidate, key, kind, source, generation, verified_textless)

    def generation(self, kind):
        """Capture a kind's clear epoch before handing work to another queue."""
        if kind not in self.DEFAULT_BUDGETS:
            raise AppError("INVALID_ARTWORK_KIND", "图片类型无效")
        with self._files_lock:
            return self._generations[kind]

    def retry_due(self, scope, kind, source_url, *, now=None):
        """Whether the exact association may retry, including after restart."""
        if kind == "episode":
            legacy_key = self.key(scope, kind)
            source = self.allowed_url(source_url)
            keys = (legacy_key, legacy_key)
        else:
            source = self.candidate_source(scope, kind, source_url)
            if not source:
                return False
            candidate_key = self._candidate_key(scope, kind, source)
            legacy_key = f"{kind}:{scope}"
            keys = (candidate_key, legacy_key)
        if not source:
            return False
        row = self.store.one(
            "SELECT MAX(next_retry) AS next_retry FROM artwork_retries WHERE cache_key IN (?,?) AND kind=? AND source_url=?",
            (*keys, kind, source))
        return not row or (row["next_retry"] or 0) <= (time.time() if now is None else now)

    def _indexed_row(self, cache_key):
        with self._index_lock:
            if self._row_cache is None:
                self._row_cache = {
                    row["cache_key"]: dict(row)
                    for row in self.store.all("SELECT * FROM artwork_cache")
                }
            row = self._row_cache.get(cache_key)
            return dict(row) if row else None

    def _sync_index(self, cache_key):
        with self._index_lock:
            if self._row_cache is None:
                return
            row = self.store.one("SELECT * FROM artwork_cache WHERE cache_key=?", (cache_key,))
            if row:
                self._row_cache[cache_key] = dict(row)
            else:
                self._row_cache.pop(cache_key, None)

    def _invalidate_index(self):
        with self._index_lock:
            self._row_cache = None

    def candidate_url(self, scope, kind, source_url):
        """Offer cached bytes now and schedule a bounded fetch when needed."""
        source = self.candidate_source(scope, kind, source_url)
        if not source or self._closed:
            return ""
        key = self._candidate_key(scope, kind, source)
        with self._files_lock:
            row = self._indexed_row(key)
            ready = bool(row and self._has_file(row))
            now = time.time()
            if not row or (row["next_retry"] <= now and (not ready or row["fetched_at"] + self.CANDIDATE_TTL <= now)):
                self._queue_fetch(key, kind, source, self._generations[kind])
            return f"/api/artwork/{key}" if ready else ""

    def store_candidate(self, scope, kind, source_url):
        """Cache one exact provider association without granting textless status."""
        source = self.candidate_source(scope, kind, source_url)
        if not source:
            raise AppError("ARTWORK_SOURCE_NOT_ALLOWED", "图片来源不受支持")
        return self._store(self._candidate_key(scope, kind, source), kind, source)

    def retry_failed(self, limit=4):
        """Resume previously authorized image fetches without a page request."""
        with self._files_lock:
            rows = self.store.all("""SELECT r.cache_key,r.kind,r.source_url FROM artwork_retries r
                LEFT JOIN artwork_approved a ON a.cache_key=r.cache_key AND a.source_url=r.source_url
                LEFT JOIN artwork_cache c ON c.cache_key=r.cache_key
                WHERE r.next_retry<=? AND r.source_url<>''
                  AND (a.cache_key IS NOT NULL OR (r.kind='episode' AND c.source_url=r.source_url)
                       OR r.cache_key LIKE '%:src:%')
                ORDER BY r.next_retry LIMIT ?""", (time.time(), limit))
            for row in rows:
                key, kind, source = row['cache_key'], row['kind'], row['source_url']
                if not self.valid_key(key) or kind not in self.DEFAULT_BUDGETS or not key.startswith(kind+':'):
                    continue
                approved = self._approved_sources.get(key)==source
                if _CANDIDATE_KEY.fullmatch(key):
                    scope = key[len(kind)+1:key.rindex(':src:')]
                    if self.candidate_source(scope,kind,source)!=source or key!=self._candidate_key(scope,kind,source):
                        continue
                elif (kind!='episode' and not approved) or self.allowed_url(source)!=source:
                    continue
                self._queue_fetch(key,kind,source,self._generations[kind],verified_textless=approved)

    def close(self):
        with self._queue_lock:
            self._closed = True
        self._workers.shutdown(wait=True, cancel_futures=True)

    def _path(self, file_name):
        if not isinstance(file_name, str) or not _BINARY_NAME.fullmatch(file_name):
            raise AppError("INVALID_ARTWORK_PATH", "图片缓存路径无效")
        path = self._root_resolved / file_name
        if path.is_symlink() or getattr(path, "is_junction", lambda: False)() or path.resolve().parent != self._root_resolved:
            raise AppError("INVALID_ARTWORK_PATH", "图片缓存路径无效")
        return path

    def _has_file(self, row):
        if (row["state"] not in {"ready", "stale"} or not row["file_name"]
                or not 0 < row["size"] <= self.max_bytes):
            return False
        try:
            path = self._path(row["file_name"])
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_size != row["size"]:
                return False
            fingerprint = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
            expected = (fingerprint, row["sha256"], row["mime_type"])
            if self._validated_files.get(row["file_name"]) != expected:
                body = path.read_bytes()
                if hashlib.sha256(body).hexdigest() != row["sha256"]:
                    return False
                self._validate_body(body, row["mime_type"])
                if len(self._validated_files) >= 4096:
                    self._validated_files.clear()
                self._validated_files[row["file_name"]] = expected
            return True
        except (OSError, AppError):
            return False

    def _row(self, cache_key, *, stale=True, public=False, touch=True):
        row = self._indexed_row(cache_key)
        if not row or not self._has_file(row):
            return None
        if public and row["kind"] != "episode" and not row["verified_textless"] and not _CANDIDATE_KEY.fullmatch(cache_key):
            return None
        if not stale and row["next_retry"] and row["next_retry"] > time.time():
            return None
        if touch:
            now = time.time()
            if now - row["last_accessed"] > 60:
                with self.store.transaction() as connection:
                    connection.execute("UPDATE artwork_cache SET last_accessed=? WHERE cache_key=?", (now, cache_key))
                with self._index_lock:
                    if self._row_cache is not None and cache_key in self._row_cache:
                        self._row_cache[cache_key]["last_accessed"] = now
        return {**row, "path": self._path(row["file_name"])}

    def get(self, scope, kind, *, stale=True, touch=True):
        key = self.key(scope, kind)
        with self._files_lock:
            row = self._row(key, stale=stale, touch=touch)
            if row:
                return row
            source = self._approved_sources.get(key)
            if source and self.retry_due(scope, kind, source):
                self._queue_fetch(key, kind, source, self._generations[kind], verified_textless=True)
        return None

    @staticmethod
    def public_entry(row):
        """Return a route-safe cache record without exposing the filesystem.

        API handlers should use this projection for JSON responses and use the
        cache key with :meth:`open_binary` for the actual bytes.  The absolute
        cache path is intentionally omitted.
        """
        if not row:
            return None
        return {key: row.get(key) for key in (
            "cache_key", "kind", "source_url", "mime_type", "size", "sha256",
            "state", "error_code", "verified_textless", "fetched_at", "updated_at",
        )}

    def open_binary(self, cache_key):
        """Open a ready cache item after validating its key and on-disk state."""
        if not self.valid_key(cache_key):
            raise AppError("INVALID_ARTWORK_KEY", "图片缓存标识无效")
        return self._row(cache_key, public=True)

    def register_candidate(self, scope, kind, source_url):
        """Register an allowlisted candidate for explicit admin review.

        Registration never downloads bytes and never makes a candidate public.
        A candidate is tied to the exact provider scope (including season and
        episode where supplied), so a title cannot silently borrow another
        work's artwork.
        """
        cache_key = self.key(scope, kind)
        url = self.allowed_url(source_url)
        if not url:
            raise AppError("ARTWORK_SOURCE_NOT_ALLOWED", "图片来源不受支持")
        candidate_id=hashlib.sha256((self.key(scope,kind)+"\n"+url).encode()).hexdigest()[:32]
        now = time.time()
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO artwork_candidates(candidate_id,cache_key,kind,source_url,status,created_at,reviewed_at) VALUES(?,?,?,?,?,?,?) "
                "ON CONFLICT(cache_key,source_url) DO UPDATE SET status=CASE WHEN artwork_candidates.status='approved' THEN 'approved' ELSE 'pending' END",
                (candidate_id,self.key(scope,kind),kind,url,"pending",now,0),
            )
            connection.execute(
                "INSERT INTO artwork_cache(cache_key,kind,source_url,file_name,mime_type,size,sha256,state,error_code,fetched_at,last_accessed,next_retry,updated_at,verified_textless,reviewed_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET source_url=excluded.source_url,state='candidate',error_code='',updated_at=excluded.updated_at WHERE artwork_cache.file_name=''",
                (cache_key, kind, url, "", "", 0, "", "candidate", "", 0, 0, 0, now, 0, 0),
            )
        result=self.public_entry(self.store.one("SELECT * FROM artwork_cache WHERE cache_key=?", (cache_key,))) or {}
        self._sync_index(cache_key)
        result.update({"candidate_id":candidate_id,"source_url":url,"state":"candidate"})
        return result

    def review_candidates(self, *, scope=None, kind=None):
        """List candidates awaiting review without exposing private paths."""
        clauses = ["c.status='pending'"]
        args = []
        if scope is not None:
            clauses.append("c.cache_key LIKE ?")
            args.append("%:" + str(scope))
        if kind is not None:
            if kind not in self.DEFAULT_BUDGETS:
                raise AppError("INVALID_ARTWORK_KIND", "图片类型无效")
            clauses.append("c.kind=?")
            args.append(kind)
        result=[]
        for row in self.store.all(
            "SELECT c.*,a.mime_type,a.size,a.sha256 FROM artwork_candidates c LEFT JOIN artwork_cache a "
            "ON a.cache_key=c.cache_key AND a.source_url=c.source_url WHERE "
            + " AND ".join(clauses) + " ORDER BY c.created_at DESC", args):
            result.append({"candidate_id":row["candidate_id"],"cache_key":row["cache_key"],"kind":row["kind"],
                           "source_url":row["source_url"],"state":"candidate","mime_type":row.get("mime_type"),
                           "size":row.get("size",0),"sha256":row.get("sha256","")})
        return result

    def approve_candidate(self, scope, kind, *, source_url=None):
        """Approve one exact candidate and fetch it into the bounded cache."""
        cache_key = self.key(scope, kind)
        query="SELECT candidate_id,source_url FROM artwork_candidates WHERE cache_key=? AND status='pending'"
        args=[cache_key]
        if source_url:
            query+=" AND source_url=?";args.append(self.allowed_url(source_url))
        row = self.store.one(query+" ORDER BY created_at DESC LIMIT 1", args)
        url = row["source_url"] if row else ""
        if not row:
            raise AppError("ARTWORK_CANDIDATE_NOT_FOUND", "图片候选不存在", 404)
        result=self.put(scope, kind, url, verified_textless=True)
        with self.store.transaction() as connection:
            connection.execute("UPDATE artwork_candidates SET status='approved',reviewed_at=? WHERE candidate_id=?", (time.time(),row["candidate_id"]))
        return result

    def approve_candidate_id(self, candidate_id):
        """Approve a previously discovered candidate without accepting a URL."""
        row=self.store.one("SELECT cache_key,source_url FROM artwork_candidates WHERE candidate_id=? AND status='pending'", (str(candidate_id),))
        if not row:raise AppError("ARTWORK_CANDIDATE_NOT_FOUND", "图片候选不存在", 404)
        kind,scope=row["cache_key"].split(":",1)
        return self.approve_candidate(scope,kind,source_url=row["source_url"])

    def _write(self, file_name, body):
        path = self._path(file_name)
        if path.is_file() and path.stat().st_size == len(body):
            with path.open('rb') as existing:
                if hashlib.file_digest(existing,'sha256').hexdigest() == path.stem:
                    return
        fd, name = tempfile.mkstemp(dir=self._root_resolved, prefix=".artwork-", suffix=".part")
        temporary = Path(name)
        try:
            with os.fdopen(fd, "wb") as output:
                output.write(body)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
            path.chmod(0o600)
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise

    def _validate_body(self, body, content_type):
        if len(body) > self.max_bytes:
            raise ProviderError("ARTWORK_TOO_LARGE", "上游图片超过大小限制")
        mime = (content_type or "").split(";", 1)[0].strip().lower()
        if mime not in _MAGIC or not _MAGIC[mime](body[:16]):
            raise ProviderError("ARTWORK_INVALID_TYPE", "上游图片格式无效")
        try:
            # Restrict decoder selection, dimensions and frames before allocating
            # pixels. Magic bytes and HTTP success do not prove an image loads.
            with Image.open(io.BytesIO(body), formats=[_IMAGE_FORMAT[mime]]) as image:
                width, height = image.size
                if (width <= 0 or height <= 0 or max(width, height) > _MAX_IMAGE_SIDE
                        or width * height > _MAX_IMAGE_PIXELS or getattr(image, "n_frames", 1) != 1):
                    raise ProviderError("ARTWORK_INVALID_IMAGE", "上游图片无法解码")
                image.verify()
            with Image.open(io.BytesIO(body), formats=[_IMAGE_FORMAT[mime]]) as image:
                image.load()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError) as error:
            raise ProviderError("ARTWORK_INVALID_IMAGE", "上游图片无法解码") from error
        return mime

    @staticmethod
    def _assert_public_host(host):
        """Reject a compromised/local DNS answer before opening the image.

        The URL allowlist is necessary but not sufficient for SSRF safety: a
        trusted hostname can be mis-resolved by a local DNS override.  We do
        not send credentials to this request, but still refuse private,
        loopback, link-local, multicast, reserved and unspecified addresses.
        TUN Fake-IP pools (198.18.0.0/15) are deliberately supported. Return the
        vetted addresses so a direct connection never resolves DNS again.
        """
        try:
            answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        except OSError as error:
            raise ProviderError("ARTWORK_DNS_FAILED", "图片来源暂时无法解析") from error
        if not answers:
            raise ProviderError("ARTWORK_DNS_FAILED", "图片来源暂时无法解析")
        for answer in answers:
            try:
                address = ipaddress.ip_address(answer[4][0])
            except ValueError as error:
                raise ProviderError("ARTWORK_DNS_FAILED", "图片来源地址无效") from error
            if address.version == 6:
                if address.is_site_local or address in _LOCAL_NAT64_NET or address.teredo:
                    raise AppError("ARTWORK_PRIVATE_ROUTE", "图片来源地址不安全")
                if address.ipv4_mapped:
                    address = address.ipv4_mapped
                elif address in _NAT64_NET:
                    address = ipaddress.IPv4Address(int(address) & 0xffffffff)
                elif address.sixtofour:
                    address = address.sixtofour
            if address.version == 4 and address in _FAKE_IP_NET:
                continue
            if (not address.is_global or address.is_private or address.is_loopback or address.is_link_local
                    or address.is_multicast or address.is_reserved or address.is_unspecified):
                raise AppError("ARTWORK_PRIVATE_ROUTE", "图片来源地址不安全")
        return tuple(answers)

    def _open_source(self, url):
        headers = {"Accept": "image/webp,image/jpeg,image/png"}
        # Explicit adapters (including subclasses that override open) retain
        # their transport policy, such as the local-only regression harness.
        if getattr(self.http.open, "__func__", None) is not HTTP.open:
            return self.http.open("GET", url, headers=headers)
        host = urllib.parse.urlsplit(url).hostname
        addresses = self._assert_public_host(host)
        with self._transport_lock:
            if self._tls_context is None:
                self._tls_context = urllib.request.HTTPSHandler()._context
            context = self._tls_context
        opener = urllib.request.build_opener(_RejectArtworkRedirect(), _PinnedHTTPSHandler(host, addresses, context))
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 Mikan115/0.1", **headers})
        try:
            return opener.open(request, timeout=self.http.timeout)
        except urllib.error.HTTPError as error:
            error.close()
            raise ProviderError("ARTWORK_FETCH_FAILED", "图片暂时无法获取") from None
        except urllib.error.URLError as error:
            raise ProviderError("ARTWORK_FETCH_FAILED", "图片暂时无法获取") from error

    def _failure(self, cache_key, kind, source_url, code, *, generation=None, approved_only=False):
        with self._files_lock:
            if ((generation is not None and generation != self._generations[kind])
                    or (approved_only and self._approved_sources.get(cache_key) != source_url)):
                return
            self._record_failure(cache_key, kind, source_url, code)

    def _record_failure(self, cache_key, kind, source_url, code):
        now = time.time()
        previous = self.store.one("SELECT next_retry,updated_at FROM artwork_retries WHERE cache_key=? AND source_url=?", (cache_key, source_url))
        last_delay = previous["next_retry"] - previous["updated_at"] if previous else 0
        delay = min(self.retry_seconds * 8, max(self.retry_seconds, last_delay * 2))
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO artwork_retries(cache_key,kind,source_url,next_retry,updated_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(cache_key,source_url) DO UPDATE SET next_retry=excluded.next_retry,updated_at=excluded.updated_at",
                (cache_key, kind, source_url, now + delay, now))
            connection.execute(
                "INSERT INTO artwork_cache(cache_key,kind,source_url,file_name,mime_type,size,sha256,state,error_code,fetched_at,last_accessed,next_retry,updated_at,verified_textless,reviewed_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET source_url=CASE WHEN artwork_cache.file_name<>'' THEN artwork_cache.source_url ELSE excluded.source_url END,state=CASE WHEN artwork_cache.file_name<>'' THEN 'stale' ELSE 'error' END,error_code=excluded.error_code,next_retry=excluded.next_retry,updated_at=excluded.updated_at",
                (cache_key, kind, source_url, "", "", 0, "", "error", code, 0, now, now + delay, now, 0, 0),
            )
        self._sync_index(cache_key)

    def put(self, scope, kind, source_url, *, verified_textless=False, generation=None):
        """Fetch and store one explicitly verified candidate.

        Neutral TMDB language metadata is not proof that pixels contain no
        text. Callers must pass ``verified_textless=True`` after their own
        review/allowlist decision. The cache records this decision only through
        the caller's stable scope and never guesses across seasons.
        """
        cache_key = self.key(scope, kind)
        if generation is None:
            generation = self.generation(kind)
        url = self.allowed_url(source_url)
        if not url:
            self._failure(cache_key, kind, "", "ARTWORK_SOURCE_NOT_ALLOWED", generation=generation)
            raise AppError("ARTWORK_SOURCE_NOT_ALLOWED", "图片来源不受支持")
        if not verified_textless and kind != "episode":
            self._failure(cache_key, kind, url, "ARTWORK_REVIEW_REQUIRED", generation=generation)
            raise AppError("ARTWORK_REVIEW_REQUIRED", "图片尚未完成无字素材核对")
        return self._store(cache_key, kind, url, verified_textless=verified_textless, generation=generation)

    def _store(self, cache_key, kind, url, *, verified_textless=False, generation=None, approved_only=False):
        # Reuse already validated bytes when two scopes have the exact same
        # provider URL. Identity still belongs to the caller, never the URL.
        with self._files_lock:
            if generation is None:
                generation = self._generations[kind]
            if (generation != self._generations[kind]
                    or (approved_only and self._approved_sources.get(cache_key) != url)):
                return None
            previous = self.store.one(
                "SELECT * FROM artwork_cache WHERE source_url=? AND cache_key<>? AND state='ready' AND fetched_at>? ORDER BY fetched_at DESC LIMIT 1",
                (url, cache_key, time.time() - self.CANDIDATE_TTL),
            )
            if previous and self._has_file(previous):
                self._save(cache_key, kind, url, previous["file_name"], previous["mime_type"], previous["size"],
                           previous["sha256"], previous["fetched_at"], verified_textless)
                return self._row(cache_key)
        try:
            with self._open_source(url) as response:
                # Also constrain injectable in-process adapters.
                final_url = getattr(response, "geturl", lambda: url)()
                if final_url != url:
                    raise ProviderError("ARTWORK_REDIRECT", "图片来源发生了不受支持的重定向")
                declared = response.headers.get_content_type()
                length = getattr(response.headers, "get", lambda *_: None)("Content-Length")
                if length is not None:
                    length = int(length)
                    if length > self.max_bytes:
                        raise ProviderError("ARTWORK_TOO_LARGE", "上游图片超过大小限制")
                    if length <= 0:
                        raise ProviderError("ARTWORK_FETCH_FAILED", "图片暂时无法获取")
                body = response.read(self.max_bytes + 1)
                if length is not None and length != len(body):
                    raise ProviderError("ARTWORK_FETCH_FAILED", "图片暂时无法获取")
            mime = self._validate_body(body, declared)
        except AppError as error:
            self._failure(cache_key, kind, url, getattr(error, "code", "ARTWORK_FETCH_FAILED"), generation=generation, approved_only=approved_only)
            raise
        except (OSError, ValueError, http.client.HTTPException) as error:
            self._failure(cache_key, kind, url, "ARTWORK_FETCH_FAILED", generation=generation, approved_only=approved_only)
            raise ProviderError("ARTWORK_FETCH_FAILED", "图片暂时无法获取") from error
        digest = hashlib.sha256(body).hexdigest()
        file_name = digest + _MIME_EXT[mime]
        try:
            with self._files_lock:
                if (generation != self._generations[kind]
                        or (approved_only and self._approved_sources.get(cache_key) != url)):
                    return None
                self._write(file_name, body)
                self._save(cache_key, kind, url, file_name, mime, len(body), digest, time.time(), verified_textless)
                return self._row(cache_key)
        except AppError as error:
            self._failure(cache_key, kind, url, error.code, generation=generation, approved_only=approved_only)
            raise
        except OSError as error:
            self._failure(cache_key, kind, url, "ARTWORK_WRITE_FAILED", generation=generation, approved_only=approved_only)
            raise ProviderError("ARTWORK_WRITE_FAILED", "图片暂时无法保存") from error

    def _save(self, cache_key, kind, url, file_name, mime, size, digest, fetched_at, verified_textless):
        previous = self.store.one("SELECT file_name FROM artwork_cache WHERE cache_key=?", (cache_key,))
        now = time.time()
        with self.store.transaction() as connection:
            connection.execute("DELETE FROM artwork_retries WHERE cache_key=? AND source_url=?", (cache_key, url))
            connection.execute(
                "INSERT INTO artwork_cache(cache_key,kind,source_url,file_name,mime_type,size,sha256,state,error_code,fetched_at,last_accessed,next_retry,updated_at,verified_textless,reviewed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(cache_key) DO UPDATE SET kind=excluded.kind,source_url=excluded.source_url,file_name=excluded.file_name,mime_type=excluded.mime_type,size=excluded.size,sha256=excluded.sha256,state='ready',error_code='',fetched_at=excluded.fetched_at,last_accessed=excluded.last_accessed,next_retry=0,updated_at=excluded.updated_at,verified_textless=excluded.verified_textless,reviewed_at=excluded.reviewed_at",
                (cache_key, kind, url, file_name, mime, size, digest, "ready", "", fetched_at, now, 0, now,
                 int(verified_textless), now if verified_textless else 0),
            )
            if verified_textless:
                connection.execute(
                    "INSERT INTO artwork_approved(cache_key,kind,source_url,reviewed_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(cache_key) DO UPDATE SET kind=excluded.kind,source_url=excluded.source_url,reviewed_at=excluded.reviewed_at",
                    (cache_key, kind, url, now))
        if verified_textless:
            self._approved_sources[cache_key] = url
        self._sync_index(cache_key)
        if previous and previous["file_name"] != file_name:
            self._remove_unreferenced(previous["file_name"])
        self.evict(kind)

    def _remove_unreferenced(self, file_name):
        if not isinstance(file_name, str) or not _BINARY_NAME.fullmatch(file_name):
            return
        if not self.store.one("SELECT 1 FROM artwork_cache WHERE file_name=? LIMIT 1", (file_name,)):
            try:
                # Unlinking a link removes the link itself, never its target.
                (self._root_resolved / file_name).unlink(missing_ok=True)
                self._pending_deletes.discard(file_name)
            except PermissionError:
                # Windows can keep a recently evicted image open until the
                # current HTTP response finishes.
                self._pending_deletes.add(file_name)
        else:
            self._pending_deletes.discard(file_name)

    def _retry_pending_deletes(self):
        for file_name in tuple(self._pending_deletes):
            self._remove_unreferenced(file_name)

    def evict(self, kind=None):
        kinds = [kind] if kind else list(self.budgets)
        removed = False
        with self._files_lock:
            self._retry_pending_deletes()
            for current in kinds:
                rows = self.store.all("SELECT file_name,MAX(size) AS size FROM artwork_cache WHERE kind=? AND state IN ('ready','stale') GROUP BY file_name ORDER BY MAX(last_accessed)", (current,))
                total = sum(row["size"] for row in rows)
                for row in rows:
                    if total <= self.budgets[current]:
                        break
                    with self.store.transaction() as connection:
                        connection.execute("DELETE FROM artwork_cache WHERE kind=? AND file_name=?", (current, row["file_name"]))
                    removed = True
                    self._remove_unreferenced(row["file_name"])
                    total -= row["size"]
            if removed:
                self._invalidate_index()

    def stats(self):
        rows = self.store.all("SELECT kind,SUM(aliases) AS items,SUM(size) AS bytes FROM (SELECT kind,COUNT(*) AS aliases,MAX(size) AS size FROM artwork_cache WHERE state IN ('ready','stale') GROUP BY kind,file_name) GROUP BY kind")
        result = {kind: {"items": 0, "bytes": 0, "budget": self.budgets.get(kind, self.DEFAULT_BUDGETS["other"])}
                  for kind in self.DEFAULT_BUDGETS}
        for row in rows:
            result[row["kind"]] = {"items": row["items"], "bytes": row["bytes"],
                                    "budget": self.budgets.get(row["kind"], self.DEFAULT_BUDGETS["other"])}
        return result

    def configure_budget(self, kind, byte_limit):
        """Persist one administrator-selected budget and evict only excess."""
        if kind not in self.DEFAULT_BUDGETS:
            raise AppError("INVALID_ARTWORK_KIND", "图片类型无效")
        try:
            value = int(byte_limit)
        except (TypeError, ValueError) as error:
            raise AppError("INVALID_ARTWORK_BUDGET", "缓存容量无效") from error
        if value < 1024 * 1024 or value > 32 * 1024 * 1024 * 1024:
            raise AppError("INVALID_ARTWORK_BUDGET", "缓存容量应为 1 MiB 至 32 GiB")
        self.budgets[kind] = value
        self.store.set_setting("artwork_cache_budget_" + kind, value)
        self.evict(kind)
        return self.stats()[kind]

    @staticmethod
    def ocr_capability():
        """Report optional OCR capability; never silently auto-approves art."""
        executable = shutil.which("tesseract")
        return {
            "available": bool(executable),
            "executable": executable or "",
            "auto_approve": False,
            "reason": "需要人工确认无字素材" if not executable else "OCR 仅作辅助，仍需人工确认",
        }

    def clear(self, kind=None):
        """Remove binary cache entries while retaining review candidates."""
        kinds = [kind] if kind else list(self.DEFAULT_BUDGETS)
        with self._files_lock:
            self._retry_pending_deletes()
            for current in kinds:
                if current not in self.DEFAULT_BUDGETS:
                    raise AppError("INVALID_ARTWORK_KIND", "图片类型无效")
                self._generations[current] += 1
                rows = self.store.all("SELECT DISTINCT file_name FROM artwork_cache WHERE kind=? AND state IN ('ready','stale','error')", (current,))
                with self.store.transaction() as connection:
                    connection.execute("DELETE FROM artwork_cache WHERE kind=? AND state IN ('ready','stale','error')", (current,))
                    connection.execute("DELETE FROM artwork_retries WHERE kind=?", (current,))
                for row in rows:
                    self._remove_unreferenced(row["file_name"])
            self._invalidate_index()
        return self.stats()
