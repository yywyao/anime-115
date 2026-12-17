"""采集器同步网络层：固定 UA、分源限流/并发、退避、熔断、条件请求和持久化缓存。

只使用标准库，直接随 collector 镜像分发，不引入额外依赖。
"""
from __future__ import annotations

import gzip
import hashlib
import http.client
import json
import os
import random
import sqlite3
import ssl
import threading
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

REPO_URL = "https://github.com/yywyao/anime-115"
DEFAULT_UA = "anime115-collector/3.1 (+" + REPO_URL + ")"


@dataclass(frozen=True)
class Policy:
    qps: float = 1.0
    concurrency: int = 1
    connect_timeout: float = 5.0
    read_timeout: float = 20.0
    total_timeout: float = 25.0
    max_retries: int = 2
    backoff_base: float = 1.0
    backoff_max: float = 30.0
    jitter: float = 0.25
    circuit_threshold: int = 8
    circuit_ratio: float = 0.5
    circuit_open_seconds: float = 60.0
    cache_ttl: float = 0.0
    negative_ttl: float = 0.0
    stale_ttl: float = 0.0


POLICIES: dict[str, Policy] = {
    "bangumi": Policy(qps=1.0, concurrency=2, cache_ttl=48 * 3600, negative_ttl=3600, stale_ttl=7 * 86400),
    "tmdb": Policy(qps=3.0, concurrency=3, cache_ttl=14 * 86400, negative_ttl=1800, stale_ttl=30 * 86400),
    "mikan": Policy(qps=1.0, concurrency=1, cache_ttl=20 * 60, negative_ttl=600, stale_ttl=7 * 86400),
    "anilist": Policy(qps=0.6, concurrency=1, cache_ttl=24 * 3600, negative_ttl=1800, stale_ttl=14 * 86400),
    "mal": Policy(qps=0.5, concurrency=1, cache_ttl=24 * 3600, negative_ttl=1800, stale_ttl=7 * 86400),
    "other": Policy(qps=1.0, concurrency=1, cache_ttl=0.0, stale_ttl=0.0),
}

_UA = DEFAULT_UA
_CACHE: "PersistentCache | None" = None
_CLIENTS: dict[str, "UpstreamClient"] = {}
_LOCK = threading.RLock()
_METRICS = None
_SNAPSHOT_PATH: Path | None = None
_CONFIGURED_CACHE_PATH: Path | None = None


def _env(name: str, default: Any) -> Any:
    raw = os.environ.get(name)
    if raw in (None, ""):
        return default
    try:
        return type(default)(float(raw)) if isinstance(default, (int, float)) else raw
    except (TypeError, ValueError):
        return default


def get_policy(source: str) -> Policy:
    base = POLICIES.get(source) or POLICIES["other"]
    vals = dict(base.__dict__)
    prefix = "ANIME115_NET_" + source.upper() + "_"
    for field in ("qps", "concurrency", "connect_timeout", "read_timeout", "total_timeout", "max_retries",
                  "backoff_base", "backoff_max", "circuit_threshold", "circuit_ratio",
                  "circuit_open_seconds", "cache_ttl", "negative_ttl", "stale_ttl"):
        raw = os.environ.get(prefix + field.upper())
        if raw not in (None, ""):
            try:
                vals[field] = type(vals[field])(float(raw)) if isinstance(vals[field], float) else int(float(raw))
            except (TypeError, ValueError):
                pass
    return Policy(**vals)


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sources: dict[str, dict[str, Any]] = defaultdict(self._new)

    @staticmethod
    def _new() -> dict[str, Any]:
        return {
            "requests": 0, "success": 0, "failed": 0, "retries": 0,
            "statuses": Counter(), "cache_hits": 0, "cache_misses": 0,
            "cache_stale": 0, "cache_negative": 0, "circuit_rejected": 0,
            "latency_sum_ms": 0.0, "latencies_ms": deque(maxlen=1000),
            "last_success_at": 0.0, "last_error": "", "last_error_at": 0.0,
        }

    def request(self, source: str, status: int | None, duration_ms: float, ok: bool, error: str = "") -> None:
        with self._lock:
            d = self._sources[source]
            d["requests"] += 1
            d["latency_sum_ms"] += max(0.0, duration_ms)
            d["latencies_ms"].append(max(0.0, duration_ms))
            if status is not None:
                d["statuses"][int(status)] += 1
            if ok:
                d["success"] += 1
                d["last_success_at"] = time.time()
            else:
                d["failed"] += 1
                d["last_error"] = (error or "")[:240]
                d["last_error_at"] = time.time()

    def cache(self, source: str, kind: str) -> None:
        with self._lock:
            d = self._sources[source]
            key = {"hit": "cache_hits", "miss": "cache_misses", "stale": "cache_stale",
                   "negative": "cache_negative"}.get(kind)
            if key:
                d[key] += 1

    def retry(self, source: str) -> None:
        with self._lock:
            self._sources[source]["retries"] += 1

    def circuit_rejected(self, source: str) -> None:
        with self._lock:
            self._sources[source]["circuit_rejected"] += 1

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            out: dict[str, Any] = {}
            for source, d in self._sources.items():
                lat = sorted(d["latencies_ms"])
                p95 = lat[min(len(lat) - 1, int(round(0.95 * (len(lat) - 1))))] if lat else 0.0
                req = d["requests"]
                lookups = d["cache_hits"] + d["cache_misses"] + d["cache_stale"]
                out[source] = {
                    "requests": req, "success": d["success"], "failed": d["failed"],
                    "retries": d["retries"], "statuses": {str(k): v for k, v in d["statuses"].items()},
                    "rate_429": d["statuses"].get(429, 0), "rate_403": d["statuses"].get(403, 0),
                    "rate_5xx": sum(v for k, v in d["statuses"].items() if 500 <= k < 600),
                    "cache_hits": d["cache_hits"], "cache_misses": d["cache_misses"],
                    "cache_stale": d["cache_stale"], "cache_negative": d["cache_negative"],
                    "cache_hit_rate": round((d["cache_hits"] + d["cache_negative"]) / lookups, 4) if lookups else 0.0,
                    "circuit_rejected": d["circuit_rejected"],
                    "latency_avg_ms": round(d["latency_sum_ms"] / req, 2) if req else 0.0,
                    "latency_p95_ms": round(p95, 2),
                    "last_success_at": d["last_success_at"],
                    "last_error": d["last_error"], "last_error_at": d["last_error_at"],
                }
            return out


METRICS = Metrics()


class CircuitBreaker:
    def __init__(self, threshold: int, ratio: float, open_seconds: float) -> None:
        self.threshold = max(2, threshold)
        self.ratio = min(1.0, max(0.0, ratio))
        self.open_seconds = open_seconds
        self.state = "closed"
        self.total = 0
        self.failures = 0
        self.open_until = 0.0
        self.half_open_inflight = False

    def allow(self) -> bool:
        now = time.monotonic()
        if self.state == "closed":
            return True
        if self.state == "open":
            if now < self.open_until:
                return False
            self.state = "half_open"
            self.half_open_inflight = False
        if self.half_open_inflight:
            return False
        self.half_open_inflight = True
        return True

    def record(self, ok: bool) -> None:
        if self.state == "half_open":
            self.half_open_inflight = False
            if ok:
                self.state = "closed"
                self.total = self.failures = 0
            else:
                self.state = "open"
                self.open_until = time.monotonic() + self.open_seconds
            return
        self.total += 1
        if not ok:
            self.failures += 1
        if self.total >= self.threshold and self.failures / max(1, self.total) >= self.ratio:
            self.state = "open"
            self.open_until = time.monotonic() + self.open_seconds

    def snapshot(self) -> dict[str, Any]:
        return {"state": self.state, "total": self.total, "failures": self.failures}


class PersistentCache:
    def __init__(self, path: Path, max_rows: int = 1800) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), timeout=15, check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS http_cache (
              source TEXT NOT NULL, cache_key TEXT NOT NULL, url TEXT NOT NULL,
              status INTEGER NOT NULL, headers TEXT NOT NULL, body BLOB NOT NULL,
              etag TEXT DEFAULT '', last_modified TEXT DEFAULT '',
              fetched_at REAL NOT NULL, expires_at REAL NOT NULL, stale_until REAL NOT NULL,
              negative INTEGER DEFAULT 0, PRIMARY KEY(source, cache_key)
            )
            """
        )
        self._conn.commit()
        self._max_rows = max(50, max_rows)
        self._writes = 0

    def get(self, source: str, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT url,status,headers,body,etag,last_modified,fetched_at,expires_at,stale_until,negative "
                "FROM http_cache WHERE source=? AND cache_key=?", (source, key),
            ).fetchone()
        if not row:
            return None
        try:
            headers = json.loads(row[2] or "{}")
        except ValueError:
            headers = {}
        return {
            "url": row[0], "status": int(row[1]), "headers": headers, "body": row[3] or b"",
            "etag": row[4] or "", "last_modified": row[5] or "", "fetched_at": float(row[6]),
            "expires_at": float(row[7]), "stale_until": float(row[8]), "negative": bool(row[9]),
        }

    def put(self, source: str, key: str, *, url: str, status: int, headers: dict[str, str],
            body: bytes, etag: str = "", last_modified: str = "", expires_at: float,
            stale_until: float, negative: bool = False) -> None:
        safe = {k: v for k, v in headers.items()
                if k.lower() not in {"set-cookie", "authorization", "cookie"}}
        with self._lock:
            self._conn.execute(
                "INSERT INTO http_cache(source,cache_key,url,status,headers,body,etag,last_modified,"
                "fetched_at,expires_at,stale_until,negative) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                "ON CONFLICT(source,cache_key) DO UPDATE SET url=excluded.url,status=excluded.status,"
                "headers=excluded.headers,body=excluded.body,etag=excluded.etag,"
                "last_modified=excluded.last_modified,fetched_at=excluded.fetched_at,"
                "expires_at=excluded.expires_at,stale_until=excluded.stale_until,negative=excluded.negative",
                (source, key, url, int(status), json.dumps(safe), sqlite3.Binary(body or b""),
                 etag or "", last_modified or "", time.time(), float(expires_at), float(stale_until),
                 int(negative)),
            )
            self._writes += 1
            if self._writes % 50 == 0 or self._writes <= 2:
                self._conn.execute("DELETE FROM http_cache WHERE stale_until < ?", (time.time(),))
                count = self._conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0]
                if count > self._max_rows:
                    self._conn.execute(
                        "DELETE FROM http_cache WHERE rowid IN (SELECT rowid FROM http_cache "
                        "ORDER BY fetched_at ASC LIMIT ?)", (count - self._max_rows,),
                    )
            self._conn.commit()

    def extend(self, source: str, key: str, expires_at: float, stale_until: float) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE http_cache SET expires_at=?, stale_until=? WHERE source=? AND cache_key=?",
                (float(expires_at), float(stale_until), source, key),
            )
            self._conn.commit()

    def count(self) -> int:
        with self._lock:
            return int(self._conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0])

    def close(self) -> None:
        with self._lock:
            try:
                self._conn.close()
            except Exception:  # noqa: BLE001
                pass


def expiry_or(stale_until: float, expires_at: float) -> float:
    return max(float(stale_until), float(expires_at))


def configure(*, ua: str | None = None, cache_path: Path | None = None, snapshot_path: Path | None = None) -> None:
    """由采集器启动时注入 UA、缓存路径和指标快照路径。"""
    global _UA, _CACHE, _SNAPSHOT_PATH, _CONFIGURED_CACHE_PATH
    with _LOCK:
        if ua:
            _UA = ua.strip() or DEFAULT_UA
        if snapshot_path is not None:
            _SNAPSHOT_PATH = Path(snapshot_path)
        if cache_path is not None and Path(cache_path) != _CONFIGURED_CACHE_PATH:
            if _CACHE is not None:
                _CACHE.close()
            _CACHE = PersistentCache(Path(cache_path))
            _CONFIGURED_CACHE_PATH = Path(cache_path)
            _CLIENTS.clear()


def source_for(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    if host.endswith("bgm.tv"):
        return "bangumi"
    if host.endswith("themoviedb.org") or host.endswith("tmdb.org"):
        return "tmdb"
    if host.endswith("mikanani.me"):
        return "mikan"
    if host.endswith("anilist.co"):
        return "anilist"
    if host.endswith("myanimelist.net"):
        return "mal"
    return "other"


def _cache_key(method: str, url: str) -> str:
    parts = urlsplit(url)
    return hashlib.sha256((method.upper() + " " + urlunsplit((parts.scheme, parts.netloc, parts.path, parts.query, ""))).encode()).hexdigest()


def _retry_after(value: str | None) -> float | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        return max(0.0, parsedate_to_datetime(text).timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return None


class _Pool:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._idle: dict[tuple[str, str, int], list[http.client.HTTPConnection]] = defaultdict(list)
        self._ssl = ssl.create_default_context()

    def _new(self, scheme: str, host: str, port: int, timeout: float):
        if scheme == "https":
            return http.client.HTTPSConnection(host, port, timeout=timeout, context=self._ssl)
        return http.client.HTTPConnection(host, port, timeout=timeout)

    def request(self, method: str, url: str, headers: dict[str, str], body: bytes | None,
                *, connect_timeout: float, read_timeout: float) -> tuple[int, dict[str, str], bytes]:
        parts = urlsplit(url)
        scheme = parts.scheme.lower()
        host = parts.hostname or ""
        port = parts.port or (443 if scheme == "https" else 80)
        target = urlunsplit(("", "", parts.path or "/", parts.query, ""))
        key = (scheme, host, port)
        last_exc: Exception | None = None
        for fresh in (False, True):
            conn = None
            if not fresh:
                with self._lock:
                    pool = self._idle.get(key) or []
                    conn = pool.pop() if pool else None
            if conn is None:
                conn = self._new(scheme, host, port, connect_timeout)
            try:
                conn.connect()
                if conn.sock is not None:
                    conn.sock.settimeout(read_timeout)
                conn.request(method, target, body=body, headers=headers)
                resp = conn.getresponse()
                data = resp.read()
                resp_headers = {k: v for k, v in resp.getheaders()}
                status = resp.status
                if resp.will_close or headers.get("Connection", "").lower() == "close":
                    conn.close()
                else:
                    with self._lock:
                        pool = self._idle[key]
                        if len(pool) < 4:
                            pool.append(conn)
                        else:
                            conn.close()
                if headers.get("Accept-Encoding", "").lower().find("gzip") >= 0 and \
                        resp_headers.get("Content-Encoding", "").lower() == "gzip" and data:
                    try:
                        data = gzip.decompress(data)
                    except OSError:
                        pass
                return status, resp_headers, data
            except (http.client.HTTPException, OSError) as exc:
                last_exc = exc
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
                if fresh:
                    raise
        raise last_exc or OSError("request failed")


class Response:
    def __init__(self, status: int, headers: dict[str, str], body: bytes, url: str) -> None:
        self.status = self.status_code = status
        self.headers = headers
        self.body = body
        self.url = url

    def json(self) -> Any:
        return json.loads(self.body.decode("utf-8"))


class UpstreamClient:
    def __init__(self, source: str) -> None:
        self.source = source
        self.policy = get_policy(source)
        self.breaker = CircuitBreaker(self.policy.circuit_threshold, self.policy.circuit_ratio,
                                      self.policy.circuit_open_seconds)
        self._sem = threading.BoundedSemaphore(max(1, self.policy.concurrency))
        self._rate_lock = threading.Lock()
        self._next_at = 0.0
        self._pool = _POOL

    def _wait_rate(self) -> None:
        if self.policy.qps <= 0:
            return
        interval = 1.0 / self.policy.qps
        with self._rate_lock:
            wait = max(0.0, self._next_at - time.monotonic())
            if wait > 0:
                time.sleep(wait)
            self._next_at = max(time.monotonic(), self._next_at) + interval

    def _delay(self, attempt: int, retry_after: str | None) -> float:
        base = min(self.policy.backoff_max, self.policy.backoff_base * (2 ** max(0, attempt)))
        delay = base + base * self.policy.jitter * random.random()
        ra = _retry_after(retry_after)
        if ra is not None:
            delay = max(delay, ra)
        return min(delay, max(self.policy.backoff_max * 4, ra or 0.0))

    def request(self, method: str, url: str, *, headers: dict[str, str] | None = None,
                data: bytes | None = None, json_body: Any = None, timeout: float | None = None,
                follow_redirects: bool = True, use_cache: bool = True,
                cache_ttl: float | None = None, negative_ttl: float | None = None,
                stale_ttl: float | None = None) -> Response:
        method_u = method.upper()
        is_get = method_u == "GET"
        ttl = self.policy.cache_ttl if cache_ttl is None else cache_ttl
        neg_ttl = self.policy.negative_ttl if negative_ttl is None else negative_ttl
        stale = self.policy.stale_ttl if stale_ttl is None else stale_ttl
        cacheable = is_get and use_cache and _CACHE is not None and ttl > 0
        key = _cache_key(method_u, url) if cacheable else ""
        hdrs = {"User-Agent": _UA, "Accept": "application/json", **(headers or {})}
        # 统一固定 UA：即使调用方传了旧 UA 也覆盖
        for k in list(hdrs):
            if k.lower() == "user-agent":
                hdrs.pop(k)
        hdrs["User-Agent"] = _UA
        hdrs.setdefault("Accept-Encoding", "gzip")
        if data is None and json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        cached = _CACHE.get(self.source, key) if cacheable else None
        now = time.time()
        if cached and now < cached["expires_at"]:
            METRICS.cache(self.source, "negative" if cached["negative"] else "hit")
            return Response(cached["status"], {**cached["headers"], "X-Anime115-Cache": "hit"},
                            cached["body"], cached.get("url") or url)
        if cacheable:
            METRICS.cache(self.source, "miss")
        conditional = dict(hdrs)
        if cached and method_u == "GET":
            if cached.get("etag"):
                conditional.setdefault("If-None-Match", cached["etag"])
            if cached.get("last_modified"):
                conditional.setdefault("If-Modified-Since", cached["last_modified"])
        current_method, current_url, current_data = method_u, url, data
        redirects = 0
        while True:
            last_exc: Exception | None = None
            attempt = 0
            while attempt <= self.policy.max_retries:
                started = time.monotonic()
                status: int | None = None
                try:
                    self._wait_rate()
                    with self._sem:
                        status, rh, body = self._pool.request(
                            current_method, current_url, conditional, current_data,
                            connect_timeout=self.policy.connect_timeout, read_timeout=self.policy.read_timeout,
                        )
                    duration = (time.monotonic() - started) * 1000.0
                    retryable = status in (408, 429, 500, 502, 503, 504)
                    ok = status < 400 or status == 304
                    self.breaker.record(status not in (408, 429) and status < 500)
                    METRICS.request(self.source, status, duration, ok,
                                    "" if ok else "HTTP %d" % status)
                    if status == 304 and cached:
                        new_exp = time.time() + ttl
                        _CACHE.extend(self.source, key, new_exp, new_exp + stale)
                        MERGED = dict(cached["headers"])
                        for k in ("etag", "last-modified", "cache-control", "expires"):
                            if rh.get(k) or rh.get(k.title()):
                                MERGED[k] = rh.get(k) or rh.get(k.title())
                        cached = dict(cached, expires_at=new_exp, stale_until=new_exp + stale, headers=MERGED)
                        return Response(cached["status"], {**MERGED, "X-Anime115-Cache": "revalidated"},
                                        cached["body"], current_url)
                    if retryable and attempt < self.policy.max_retries:
                        attempt += 1
                        METRICS.retry(self.source)
                        ra = rh.get("Retry-After") or rh.get("retry-after")
                        time.sleep(self._delay(attempt - 1, ra))
                        continue
                    break
                except (http.client.HTTPException, OSError) as exc:
                    last_exc = exc
                    duration = (time.monotonic() - started) * 1000.0
                    self.breaker.record(False)
                    METRICS.request(self.source, None, duration, False, type(exc).__name__)
                    if attempt < self.policy.max_retries:
                        attempt += 1
                        METRICS.retry(self.source)
                        time.sleep(self._delay(attempt - 1, None))
                        continue
                    if cached and time.time() < cached["stale_until"] and stale > 0:
                        METRICS.cache(self.source, "stale")
                        return Response(cached["status"], {**cached["headers"], "X-Anime115-Cache": "stale"},
                                        cached["body"], cached.get("url") or current_url)
                    raise
            # 到这里拿到非重试/耗尽后的响应 status/rh/body
            if status in (301, 302, 303, 307, 308) and follow_redirects and redirects < 3:
                loc = rh.get("Location") or rh.get("location") or ""
                if loc:
                    current_url = urllib.parse.urljoin(current_url, loc)
                    if status == 303 or (status in (301, 302) and current_method == "POST"):
                        current_method, current_data = "GET", None
                        conditional.pop("Content-Type", None)
                    redirects += 1
                    cached = None  # 重定向目标另行缓存
                    continue
            if status in (429, 408, 500, 502, 503, 504) or last_exc is not None:
                if cached and time.time() < cached["stale_until"] and stale > 0:
                    METRICS.cache(self.source, "stale")
                    return Response(cached["status"], {**cached["headers"], "X-Anime115-Cache": "stale"},
                                    cached["body"], current_url)
            rh_lower = {k.lower(): v for k, v in rh.items()}
            if cacheable and 200 <= status < 400 and _CACHE is not None and current_url == url:
                _CACHE.put(self.source, key, url=url, status=status, headers=rh, body=body,
                           etag=rh_lower.get("etag", ""), last_modified=rh_lower.get("last-modified", ""),
                           expires_at=time.time() + ttl, stale_until=time.time() + ttl + stale)
            elif cacheable and neg_ttl > 0 and status in (404, 410) and _CACHE is not None:
                _CACHE.put(self.source, key, url=url, status=status, headers=rh, body=body,
                           expires_at=time.time() + neg_ttl, stale_until=time.time() + neg_ttl, negative=True)
            out = Response(status, rh, body, current_url)
            return out


_POOL = _Pool()


def get_client(source: str) -> UpstreamClient:
    with _LOCK:
        c = _CLIENTS.get(source)
        if c is None:
            c = UpstreamClient(source)
            _CLIENTS[source] = c
        return c


def fetch_bytes(url: str, headers: dict | None = None, timeout: float | None = None) -> Response:
    source = source_for(url)
    client = get_client(source)
    if timeout:
        old = client.policy
        # timeout 覆盖：按需临时放宽读超时（不影响缓存/限流配置）
        client.policy = Policy(**{**old.__dict__, "total_timeout": float(timeout),
                                  "read_timeout": min(float(timeout), max(5.0, float(timeout) - 2.0))})
        try:
            return client.request("GET", url, headers=headers)
        finally:
            client.policy = old
    return client.request("GET", url, headers=headers)


def post_json(url: str, payload: dict, headers: dict | None = None, timeout: float | None = None) -> Response:
    source = source_for(url)
    client = get_client(source)
    return client.request("POST", url, headers={**(headers or {}), "Content-Type": "application/json"},
                          json_body=payload, follow_redirects=False)


def snapshot() -> dict[str, Any]:
    sources = METRICS.snapshot()
    for name, client in _CLIENTS.items():
        row = sources.setdefault(name, {})
        row["circuit"] = client.breaker.snapshot()
    last = max((row.get("last_success_at") or 0 for row in sources.values()), default=0)
    return {
        "ua": _UA,
        "generated_at": time.time(),
        "last_success_at": last,
        "cache_entries": _CACHE.count() if _CACHE is not None else 0,
        "sources": sources,
    }


def write_snapshot(path: Path | None = None) -> None:
    target = Path(path) if path else _SNAPSHOT_PATH
    if target is None:
        return
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(json.dumps(snapshot(), ensure_ascii=False), "utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, target)
    except OSError:
        pass


# 延迟导入 urllib.parse，避免模块顶部循环依赖（仅 request 重定向时使用）
import urllib.parse  # noqa: E402