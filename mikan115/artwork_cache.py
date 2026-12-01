"""Bounded, private artwork cache for already-authorized public image URLs.

The cache intentionally does not proxy arbitrary URLs.  Only HTTPS TMDB image
paths are accepted, and callers must pass an independently confirmed artwork
scope.  Binary files live beside the SQLite metadata so database backups stay
small and stale metadata can be retained when an upstream request fails.
"""

from __future__ import annotations

import hashlib
import ipaddress
import mimetypes
import os
from pathlib import Path
import re
import socket
import shutil
import time
import urllib.parse

from .errors import AppError, ProviderError
from .http_client import HTTP


_IMAGE_HOST = "image.tmdb.org"
_IMAGE_PATH = re.compile(r"^/t/p/(?:w92|w154|w185|w342|w500|w780|w1280|original)/[A-Za-z0-9_-]+\.(?:jpe?g|png|webp)$", re.I)
_MIME_EXT = {"image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp"}
_MAGIC = {
    "image/jpeg": lambda data: data.startswith(b"\xff\xd8\xff"),
    "image/png": lambda data: data.startswith(b"\x89PNG\r\n\x1a\n"),
    "image/webp": lambda data: data.startswith(b"RIFF") and data[8:12] == b"WEBP",
}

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
CREATE TABLE IF NOT EXISTS artwork_candidates (
 candidate_id TEXT PRIMARY KEY, cache_key TEXT NOT NULL, kind TEXT NOT NULL,
 source_url TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending',
 created_at REAL NOT NULL, reviewed_at REAL NOT NULL DEFAULT 0,
 UNIQUE(cache_key,source_url)
);
CREATE INDEX IF NOT EXISTS artwork_candidates_review ON artwork_candidates(status,created_at);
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

    def __init__(self, store, *, root=None, http=None, budgets=None,
                 max_bytes=12 * 1024 * 1024, retry_seconds=900):
        self.store = store
        self.root = Path(root or (store.data / "artwork-cache"))
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root.chmod(0o700)
        now=time.time()
        for partial in self.root.glob(".*.part"):
            try:
                if now-partial.stat().st_mtime > 3600:
                    partial.unlink(missing_ok=True)
            except OSError:
                pass
        self.http = http or HTTP(timeout=20)
        configured = {}
        for kind in self.DEFAULT_BUDGETS:
            raw = store.setting("artwork_cache_budget_" + kind)
            try:
                if raw is not None and int(raw) > 0:
                    configured[kind] = int(raw)
            except (TypeError, ValueError):
                pass
        self.budgets = {**self.DEFAULT_BUDGETS, **configured, **(budgets or {})}
        self.max_bytes = max(64 * 1024, int(max_bytes))
        self.retry_seconds = max(30, int(retry_seconds))
        with self.store.transaction() as connection:
            connection.executescript(SCHEMA)
            # The cache was introduced before explicit artwork review metadata.
            # Keep existing installations upgradeable without rebuilding or
            # touching their binary files.
            columns = {row[1] for row in connection.execute("PRAGMA table_info(artwork_cache)")}
            if "verified_textless" not in columns:
                connection.execute("ALTER TABLE artwork_cache ADD COLUMN verified_textless INTEGER NOT NULL DEFAULT 0")
            if "reviewed_at" not in columns:
                connection.execute("ALTER TABLE artwork_cache ADD COLUMN reviewed_at REAL NOT NULL DEFAULT 0")

    @staticmethod
    def key(scope, kind):
        if not isinstance(scope, str) or not re.fullmatch(r"(?:tv|movie):[0-9]+(?::s[0-9]+)?(?::e[0-9]+)?", scope):
            raise AppError("INVALID_ARTWORK_SCOPE", "图片关联范围无效")
        if kind not in ArtworkCache.DEFAULT_BUDGETS:
            raise AppError("INVALID_ARTWORK_KIND", "图片类型无效")
        return f"{kind}:{scope}"

    @staticmethod
    def allowed_url(value):
        """Return a canonical TMDB URL, or an empty string if unsafe."""
        if not isinstance(value, str):
            return ""
        parsed = urllib.parse.urlsplit(value)
        try:
            port = parsed.port
        except ValueError:
            return ""
        if parsed.scheme != "https" or parsed.hostname != _IMAGE_HOST or parsed.username or parsed.password:
            return ""
        if parsed.query or parsed.fragment or port:
            return ""
        if not _IMAGE_PATH.fullmatch(parsed.path):
            return ""
        return urllib.parse.urlunsplit(("https", _IMAGE_HOST, parsed.path, "", ""))

    def _path(self, file_name):
        path = (self.root / file_name).resolve()
        root = self.root.resolve()
        if path.parent != root:
            raise AppError("INVALID_ARTWORK_PATH", "图片缓存路径无效")
        return path

    def _row(self, cache_key, *, stale=True):
        row = self.store.one("SELECT * FROM artwork_cache WHERE cache_key=?", (cache_key,))
        if not row or row["state"] not in {"ready", "stale"}:
            return None
        path = self._path(row["file_name"])
        if not path.is_file() or path.stat().st_size != row["size"]:
            return None
        if not stale and row["next_retry"] and row["next_retry"] > time.time():
            return None
        now = time.time()
        if now-row["last_accessed"]>60:
            with self.store.transaction() as connection:
                connection.execute("UPDATE artwork_cache SET last_accessed=? WHERE cache_key=?", (now, cache_key))
        return {**row, "path": path}

    def get(self, scope, kind, *, stale=True):
        return self._row(self.key(scope, kind), stale=stale)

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
        if not isinstance(cache_key, str) or not re.fullmatch(
                r"(?:episode|poster|backdrop|person|other):(tv|movie):[0-9]+(?::s[0-9]+)?(?::e[0-9]+)?",
                cache_key):
            raise AppError("INVALID_ARTWORK_KEY", "图片缓存标识无效")
        row = self.store.one("SELECT * FROM artwork_cache WHERE cache_key=?", (cache_key,))
        # Episode stills are exact TMDB episode assets.  They are source-
        # verified by season/episode identity and do not require the poster
        # textless review gate; poster/backdrop/person assets do.
        if not row or row["state"] not in {"ready", "stale"} or (
                row["kind"] != "episode" and not row["verified_textless"]):
            return None
        path = self._path(row["file_name"])
        if not path.is_file() or path.stat().st_size != row["size"]:
            return None
        now=time.time()
        if now-row["last_accessed"]>60:
            with self.store.transaction() as connection:
                connection.execute("UPDATE artwork_cache SET last_accessed=? WHERE cache_key=?", (now, cache_key))
        return {**row, "path": path}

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
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET source_url=excluded.source_url,state=CASE WHEN artwork_cache.file_name<>'' THEN artwork_cache.state ELSE 'candidate' END,error_code='',updated_at=excluded.updated_at",
                (cache_key, kind, url, "", "", 0, "", "candidate", "", 0, 0, 0, now, 0, 0),
            )
        result=self.public_entry(self.store.one("SELECT * FROM artwork_cache WHERE cache_key=?", (cache_key,))) or {}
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
            "SELECT c.*,a.mime_type,a.size,a.sha256 FROM artwork_candidates c LEFT JOIN artwork_cache a ON a.cache_key=c.cache_key WHERE "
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
        temporary = self._path("." + file_name + ".part")
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as output:
                output.write(body)
                output.flush()
                os.fsync(output.fileno())
            os.replace(temporary, path)
            path.chmod(0o600)
        except FileExistsError:
            temporary.unlink(missing_ok=True)
            raise ProviderError("ARTWORK_BUSY", "图片缓存正在写入，请稍后重试")
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
        return path

    def _validate_body(self, body, content_type):
        mime = (content_type or "").split(";", 1)[0].strip().lower()
        if mime not in _MAGIC or not _MAGIC[mime](body[:16]):
            raise ProviderError("ARTWORK_INVALID_TYPE", "上游图片格式无效")
        if len(body) > self.max_bytes:
            raise ProviderError("ARTWORK_TOO_LARGE", "上游图片超过大小限制")
        return mime

    @staticmethod
    def _assert_public_host():
        """Reject a compromised/local DNS answer before opening the image.

        The URL allowlist is necessary but not sufficient for SSRF safety: a
        trusted hostname can be mis-resolved by a local DNS override.  We do
        not send credentials to this request, but still refuse private,
        loopback, link-local, multicast, reserved and unspecified addresses.
        """
        try:
            answers = socket.getaddrinfo(_IMAGE_HOST, 443, type=socket.SOCK_STREAM)
        except OSError as error:
            raise ProviderError("ARTWORK_DNS_FAILED", "图片来源暂时无法解析") from error
        for answer in answers:
            try:
                address = ipaddress.ip_address(answer[4][0])
            except ValueError as error:
                raise ProviderError("ARTWORK_DNS_FAILED", "图片来源地址无效") from error
            if (address.is_private or address.is_loopback or address.is_link_local
                    or address.is_multicast or address.is_reserved or address.is_unspecified):
                raise AppError("ARTWORK_PRIVATE_ROUTE", "图片来源地址不安全")

    def _failure(self, cache_key, kind, source_url, code):
        now = time.time()
        previous = self.store.one("SELECT next_retry FROM artwork_cache WHERE cache_key=?", (cache_key,))
        delay = self.retry_seconds if not previous else min(self.retry_seconds * 8, max(self.retry_seconds, previous["next_retry"] - now) * 2)
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO artwork_cache(cache_key,kind,source_url,file_name,mime_type,size,sha256,state,error_code,fetched_at,last_accessed,next_retry,updated_at,verified_textless,reviewed_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(cache_key) DO UPDATE SET source_url=excluded.source_url,state=CASE WHEN artwork_cache.file_name<>'' THEN 'stale' ELSE 'error' END,error_code=excluded.error_code,next_retry=excluded.next_retry,updated_at=excluded.updated_at",
                (cache_key, kind, source_url, "", "", 0, "", "error", code, 0, now, now + delay, now, 0, 0),
            )

    def put(self, scope, kind, source_url, *, verified_textless=False):
        """Fetch and store one explicitly verified candidate.

        Neutral TMDB language metadata is not proof that pixels contain no
        text. Callers must pass ``verified_textless=True`` after their own
        review/allowlist decision. The cache records this decision only through
        the caller's stable scope and never guesses across seasons.
        """
        cache_key = self.key(scope, kind)
        url = self.allowed_url(source_url)
        if not url:
            self._failure(cache_key, kind, "", "ARTWORK_SOURCE_NOT_ALLOWED")
            raise AppError("ARTWORK_SOURCE_NOT_ALLOWED", "图片来源不受支持")
        if not verified_textless and kind != "episode":
            self._failure(cache_key, kind, url, "ARTWORK_REVIEW_REQUIRED")
            raise AppError("ARTWORK_REVIEW_REQUIRED", "图片尚未完成无字素材核对")
        try:
            # Test/in-process HTTP adapters are deliberately injectable; the
            # production adapter performs DNS safety checks before connecting.
            if isinstance(self.http, HTTP):
                self._assert_public_host()
            with self.http.open("GET", url, headers={"Accept": "image/avif,image/webp,image/jpeg,image/png"}) as response:
                # The shared HTTP client only permits same-origin redirects.
                # Artwork is stricter: the final URL must be the exact
                # allowlisted path we registered, so a same-host redirect
                # cannot silently turn this cache into a path proxy.
                final_url = getattr(response, "geturl", lambda: url)()
                if final_url != url or self.allowed_url(final_url) != url:
                    raise ProviderError("ARTWORK_REDIRECT", "图片来源发生了不受支持的重定向")
                declared = response.headers.get_content_type()
                body = response.read(self.max_bytes + 1)
            mime = self._validate_body(body, declared)
        except (ProviderError, AppError) as error:
            self._failure(cache_key, kind, url, getattr(error, "code", "ARTWORK_FETCH_FAILED"))
            raise
        except (OSError, ValueError) as error:
            self._failure(cache_key, kind, url, "ARTWORK_FETCH_FAILED")
            raise ProviderError("ARTWORK_FETCH_FAILED", "图片暂时无法获取") from error
        digest = hashlib.sha256(body).hexdigest()
        file_name = digest + _MIME_EXT[mime]
        self._write(file_name, body)
        now = time.time()
        with self.store.transaction() as connection:
            connection.execute(
                "INSERT INTO artwork_cache(cache_key,kind,source_url,file_name,mime_type,size,sha256,state,error_code,fetched_at,last_accessed,next_retry,updated_at,verified_textless,reviewed_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(cache_key) DO UPDATE SET kind=excluded.kind,source_url=excluded.source_url,file_name=excluded.file_name,mime_type=excluded.mime_type,size=excluded.size,sha256=excluded.sha256,state='ready',error_code='',fetched_at=excluded.fetched_at,last_accessed=excluded.last_accessed,next_retry=0,updated_at=excluded.updated_at,verified_textless=1,reviewed_at=excluded.reviewed_at",
                (cache_key, kind, url, file_name, mime, len(body), digest, "ready", "", now, now, 0, now,
                 1 if (verified_textless or kind == "episode") else 0, now if verified_textless else 0),
            )
        self.evict(kind)
        return self.get(scope, kind)

    def evict(self, kind=None):
        kinds = [kind] if kind else list(self.budgets)
        for current in kinds:
            rows = self.store.all("SELECT cache_key,file_name,size FROM artwork_cache WHERE kind=? AND state IN ('ready','stale') ORDER BY last_accessed ASC", (current,))
            total = sum(int(row["size"]) for row in rows)
            for row in rows:
                if total <= self.budgets.get(current, self.DEFAULT_BUDGETS["other"]):
                    break
                path = self._path(row["file_name"])
                path.unlink(missing_ok=True)
                total -= int(row["size"])
                with self.store.transaction() as connection:
                    connection.execute("DELETE FROM artwork_cache WHERE cache_key=?", (row["cache_key"],))

    def stats(self):
        rows = self.store.all("SELECT kind,COUNT(*) AS items,COALESCE(SUM(size),0) AS bytes FROM artwork_cache WHERE state IN ('ready','stale') GROUP BY kind")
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
        for current in kinds:
            if current not in self.DEFAULT_BUDGETS:
                raise AppError("INVALID_ARTWORK_KIND", "图片类型无效")
            rows = self.store.all("SELECT cache_key,file_name FROM artwork_cache WHERE kind=? AND state IN ('ready','stale','error')", (current,))
            for row in rows:
                if row["file_name"]:
                    self._path(row["file_name"]).unlink(missing_ok=True)
            with self.store.transaction() as connection:
                connection.execute("DELETE FROM artwork_cache WHERE kind=? AND state IN ('ready','stale','error')", (current,))
        return self.stats()
