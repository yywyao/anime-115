"""统一出站请求层：固定 UA、分源限流/并发、退避、熔断、请求合并和持久化缓存。

服务端与采集器遵循同一套策略字段；本模块只使用 httpx 与标准库，不依赖业务模块。
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
import sqlite3
import threading
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

import httpx

from . import __version__

REPO_URL = "https://github.com/yywyao/anime-115"
DEFAULT_UA = f"anime115/{__version__} (+{REPO_URL})"
FIXED_UA = (os.environ.get("ANIME115_HTTP_UA") or "").strip() or DEFAULT_UA


def _env_float(name: str, default: float) -> float:
    try:
        raw = os.environ.get(name)
        return float(raw) if raw not in (None, "") else default
    except (TypeError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        raw = os.environ.get(name)
        return int(raw) if raw not in (None, "") else default
    except (TypeError, ValueError):
        return default


@dataclass(frozen=True)
class Policy:
    qps: float = 1.0
    concurrency: int = 2
    connect_timeout: float = 5.0
    read_timeout: float = 15.0
    write_timeout: float = 10.0
    pool_timeout: float = 5.0
    total_timeout: float = 20.0
    max_retries: int = 2
    backoff_base: float = 1.0
    backoff_max: float = 30.0
    jitter: float = 0.25
    circuit_threshold: int = 10
    circuit_ratio: float = 0.5
    circuit_open_seconds: float = 60.0
    cache_ttl: float = 0.0
    negative_ttl: float = 0.0
    stale_ttl: float = 0.0
    max_connections: int = 8


# 默认可配置策略（可用 ANIME115_NET_<SOURCE>_QPS / _CONCURRENCY / _CACHE_TTL / _MAX_RETRIES 覆盖）
_DEFAULT_POLICIES: dict[str, dict[str, Any]] = {
    "bangumi": dict(qps=1.0, concurrency=2, read_timeout=25.0, total_timeout=30.0, max_retries=2,
                    circuit_threshold=10, circuit_open_seconds=60.0,
                    cache_ttl=48 * 3600, negative_ttl=3600, stale_ttl=7 * 86400),
    "bangumi_oauth": dict(qps=0.5, concurrency=1, total_timeout=20.0, max_retries=1,
                          circuit_threshold=5, circuit_open_seconds=30.0,
                          cache_ttl=0.0, negative_ttl=0.0, stale_ttl=0.0),
    "tmdb": dict(qps=3.0, concurrency=4, total_timeout=20.0, max_retries=2,
                 circuit_threshold=10, circuit_open_seconds=60.0,
                 cache_ttl=14 * 86400, negative_ttl=1800, stale_ttl=30 * 86400),
    "mikan": dict(qps=1.0, concurrency=1, total_timeout=25.0, read_timeout=20.0, max_retries=2,
                  circuit_threshold=8, circuit_open_seconds=90.0,
                  cache_ttl=20 * 60, negative_ttl=600, stale_ttl=7 * 86400),
    "anilist": dict(qps=0.6, concurrency=1, total_timeout=20.0, max_retries=2,
                    circuit_threshold=8, circuit_open_seconds=60.0,
                    cache_ttl=24 * 3600, negative_ttl=1800, stale_ttl=14 * 86400),
    "pan115": dict(qps=1.0, concurrency=1, total_timeout=30.0, read_timeout=25.0, max_retries=2,
                   circuit_threshold=8, circuit_open_seconds=60.0,
                   cache_ttl=0.0, negative_ttl=0.0, stale_ttl=0.0),
    "panel": dict(qps=1.5, concurrency=1, total_timeout=30.0, read_timeout=25.0, max_retries=2,
                  circuit_threshold=8, circuit_open_seconds=60.0,
                  cache_ttl=0.0, negative_ttl=0.0, stale_ttl=0.0),
    "github": dict(qps=0.5, concurrency=1, total_timeout=10.0, max_retries=1,
                   circuit_threshold=5, circuit_open_seconds=120.0,
                   cache_ttl=6 * 3600, negative_ttl=1800, stale_ttl=7 * 86400),
    "image": dict(qps=4.0, concurrency=6, total_timeout=20.0, max_retries=2,
                  circuit_threshold=10, circuit_open_seconds=60.0,
                  cache_ttl=0.0, negative_ttl=1800, stale_ttl=0.0, max_connections=12),
}


def get_policy(source: str) -> Policy:
    base = dict(_DEFAULT_POLICIES.get(source) or _DEFAULT_POLICIES["bangumi"])
    prefix = "ANIME115_NET_" + source.upper() + "_"
    for field_name in ("qps", "concurrency", "connect_timeout", "read_timeout", "write_timeout",
                       "pool_timeout", "total_timeout", "max_retries", "backoff_base", "backoff_max",
                       "circuit_threshold", "circuit_ratio", "circuit_open_seconds",
                       "cache_ttl", "negative_ttl", "stale_ttl"):
        raw = os.environ.get(prefix + field_name.upper())
        if raw not in (None, ""):
            try:
                base[field_name] = type(base.get(field_name, 0))(float(raw)) if field_name in (
                    "qps", "circuit_ratio"
                ) else type(base.get(field_name, 0))(float(raw)) if field_name in (
                    "connect_timeout", "read_timeout", "write_timeout", "pool_timeout", "total_timeout",
                    "backoff_base", "backoff_max", "circuit_open_seconds", "cache_ttl", "negative_ttl",
                    "stale_ttl",
                ) else type(base.get(field_name, 0))(int(float(raw)))
            except (TypeError, ValueError):
                pass
    return Policy(**base)


class UpstreamError(httpx.HTTPError):
    """网络层最终失败（继承 httpx.HTTPError，兼容既有异常捕获）。"""

    def __init__(self, message: str, *, source: str = "", status: int | None = None) -> None:
        super().__init__(message)
        self.source = source
        self.status = status


class CircuitOpenError(UpstreamError):
    pass


class CircuitBreaker:
    def __init__(self, threshold: int = 10, ratio: float = 0.5, open_seconds: float = 60.0) -> None:
        self.threshold = max(2, threshold)
        self.ratio = min(1.0, max(0.0, ratio))
        self.open_seconds = open_seconds
        self.state = "closed"
        self.total = 0
        self.failures = 0
        self.open_until = 0.0
        self.half_open_inflight = False
        self.opened_at = 0.0

    def allow(self, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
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

    def record(self, success: bool) -> None:
        if self.state == "half_open":
            self.half_open_inflight = False
            if success:
                self._reset()
                self.state = "closed"
            else:
                self._open()
            return
        self.total += 1
        if not success:
            self.failures += 1
        if self.total >= self.threshold and self.failures / max(1, self.total) >= self.ratio:
            self._open()

    def _open(self) -> None:
        self.state = "open"
        self.open_until = time.monotonic() + self.open_seconds
        self.opened_at = time.time()

    def _reset(self) -> None:
        self.total = 0
        self.failures = 0
        self.half_open_inflight = False

    def snapshot(self) -> dict[str, Any]:
        return {"state": self.state, "failures": self.failures, "total": self.total,
                "opened_at": self.opened_at}


class Metrics:
    """进程内请求指标（线程安全），供运行状态面板读取。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._sources: dict[str, dict[str, Any]] = defaultdict(self._new_source)

    @staticmethod
    def _new_source() -> dict[str, Any]:
        return {
            "requests": 0, "success": 0, "failed": 0, "attempts": 0, "failed_attempts": 0,
            "retries": 0, "statuses": Counter(), "cache_hits": 0, "cache_misses": 0,
            "cache_stale": 0, "cache_negative": 0, "coalesced": 0,
            "circuit_rejected": 0, "latency_sum_ms": 0.0,
            "latencies_ms": deque(maxlen=1000), "last_success_at": 0.0,
            "last_error": "", "last_error_at": 0.0,
        }

    def record_attempt(self, source: str, *, status: int | None, duration_ms: float,
                       success: bool) -> None:
        """记录单次 HTTP 尝试；重试不放大逻辑请求数和最终失败数。"""
        with self._lock:
            d = self._sources[source]
            d["attempts"] += 1
            d["latency_sum_ms"] += max(0.0, duration_ms)
            d["latencies_ms"].append(max(0.0, duration_ms))
            if status is not None:
                d["statuses"][int(status)] += 1
            if not success:
                d["failed_attempts"] += 1

    def record_request(self, source: str, *, success: bool, error: str = "") -> None:
        """记录一次逻辑请求的最终结果（含重试/过期兜底后）。"""
        with self._lock:
            d = self._sources[source]
            d["requests"] += 1
            if success:
                d["success"] += 1
                d["last_success_at"] = time.time()
            else:
                d["failed"] += 1
                d["last_error"] = (error or "")[:240]
                d["last_error_at"] = time.time()

    def record_cache(self, source: str, kind: str) -> None:
        with self._lock:
            d = self._sources[source]
            key = {"hit": "cache_hits", "miss": "cache_misses", "stale": "cache_stale",
                   "negative": "cache_negative"}.get(kind, kind)
            if key in d:
                d[key] += 1

    def record_retry(self, source: str, count: int = 1) -> None:
        with self._lock:
            self._sources[source]["retries"] += count

    def record_coalesced(self, source: str) -> None:
        with self._lock:
            self._sources[source]["coalesced"] += 1

    def record_circuit_rejected(self, source: str) -> None:
        with self._lock:
            self._sources[source]["circuit_rejected"] += 1

    def mark_last_success(self, source: str) -> None:
        with self._lock:
            self._sources[source]["last_success_at"] = time.time()

    def snapshot(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            out: dict[str, dict[str, Any]] = {}
            for source, d in self._sources.items():
                lat = sorted(d["latencies_ms"])
                p95 = lat[min(len(lat) - 1, int(round(0.95 * (len(lat) - 1))))] if lat else 0.0
                req = d["requests"]
                attempts = d["attempts"]
                lookups = d["cache_hits"] + d["cache_negative"] + d["cache_misses"] + d["cache_stale"]
                out[source] = {
                    "requests": req,
                    "success": d["success"],
                    "failed": d["failed"],
                    "attempts": attempts,
                    "failed_attempts": d["failed_attempts"],
                    "retries": d["retries"],
                    "statuses": {str(k): v for k, v in d["statuses"].items()},
                    "rate_429": d["statuses"].get(429, 0),
                    "rate_403": d["statuses"].get(403, 0),
                    "rate_5xx": sum(v for k, v in d["statuses"].items() if 500 <= k < 600),
                    "cache_hits": d["cache_hits"],
                    "cache_misses": d["cache_misses"],
                    "cache_stale": d["cache_stale"],
                    "cache_negative": d["cache_negative"],
                    "cache_hit_rate": round((d["cache_hits"] + d["cache_negative"]) / lookups, 4) if lookups else 0.0,
                    "coalesced": d["coalesced"],
                    "circuit_rejected": d["circuit_rejected"],
                    "latency_avg_ms": round(d["latency_sum_ms"] / attempts, 2) if attempts else 0.0,
                    "latency_p95_ms": round(p95, 2),
                    "last_success_at": d["last_success_at"],
                    "last_error": d["last_error"],
                    "last_error_at": d["last_error_at"],
                }
            return out


_CACHE_DROP_HEADERS = {
    "set-cookie", "authorization", "cookie",
    # 回放的正文已是 httpx 解压后的字节，编码/长度/连接类头必须剥离，
    # 否则命中缓存时会按 Content-Encoding 再解码一次导致失败或空结果。
    "content-encoding", "content-length", "transfer-encoding", "connection",
    "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "upgrade",
}


def _cache_safe_headers(headers: dict[str, str] | None) -> dict[str, str]:
    return {k: v for k, v in (headers or {}).items() if str(k).lower() not in _CACHE_DROP_HEADERS}


class PersistentCache:
    """SQLite 持久化 HTTP 缓存：正文 + 条件请求头 + 负缓存 + 过期兜底时间。

    缓存目录不可写、数据库只读或损坏时不向上抛错：自动降级为无持久缓存，
    搜索/封面等接口仍可走上游与内存缓存，避免整个接口返回 HTTP 500。
    """

    def __init__(self, path: Path, *, max_rows: int = 1500) -> None:
        self.path = Path(path)
        self._lock = threading.RLock()
        self._max_rows = max(50, max_rows)
        self._writes = 0
        self._conn: sqlite3.Connection | None = None
        self.disabled_reason = ""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), timeout=15, check_same_thread=False)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=NORMAL")
                conn.execute("PRAGMA busy_timeout=15000")
                conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS http_cache (
                      source TEXT NOT NULL,
                      cache_key TEXT NOT NULL,
                      url TEXT NOT NULL,
                      status INTEGER NOT NULL,
                      headers TEXT NOT NULL,
                      body BLOB NOT NULL,
                      etag TEXT DEFAULT '',
                      last_modified TEXT DEFAULT '',
                      fetched_at REAL NOT NULL,
                      expires_at REAL NOT NULL,
                      stale_until REAL NOT NULL,
                      negative INTEGER DEFAULT 0,
                      PRIMARY KEY(source, cache_key)
                    )
                    """
                )
                conn.commit()
            except Exception:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass
                raise
            self._conn = conn
        except (OSError, sqlite3.Error) as exc:
            self.disabled_reason = type(exc).__name__
            logging.getLogger("anime115").warning(
                "HTTP 持久缓存不可写或不可用，已降级（搜索仍可使用）：%s", type(exc).__name__
            )

    @property
    def enabled(self) -> bool:
        return self._conn is not None

    def _disable(self, exc: BaseException) -> None:
        if self.disabled_reason:
            return
        self.disabled_reason = type(exc).__name__
        logging.getLogger("anime115").warning(
            "HTTP 持久缓存读写失败，已降级（搜索仍可使用）：%s", type(exc).__name__
        )
        conn, self._conn = self._conn, None
        if conn is not None:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    def get(self, source: str, key: str) -> dict[str, Any] | None:
        with self._lock:
            conn = self._conn
            if conn is None:
                return None
            try:
                row = conn.execute(
                    "SELECT url,status,headers,body,etag,last_modified,fetched_at,expires_at,stale_until,negative "
                    "FROM http_cache WHERE source=? AND cache_key=?", (source, key),
                ).fetchone()
            except sqlite3.Error as exc:
                self._disable(exc)
                return None
        if not row:
            return None
        try:
            headers = json.loads(row[2] or "{}")
        except ValueError:
            headers = {}
        if not isinstance(headers, dict):
            headers = {}
        return {
            "url": row[0], "status": int(row[1]), "headers": _cache_safe_headers(headers), "body": row[3] or b"",
            "etag": row[4] or "", "last_modified": row[5] or "",
            "fetched_at": float(row[6]), "expires_at": float(row[7]),
            "stale_until": float(row[8]), "negative": bool(row[9]),
        }

    def put(self, source: str, key: str, *, url: str, status: int, headers: dict[str, str],
            body: bytes, etag: str = "", last_modified: str = "", expires_at: float,
            stale_until: float, negative: bool = False) -> None:
        now = time.time()
        safe_headers = _cache_safe_headers(headers)
        with self._lock:
            conn = self._conn
            if conn is None:
                return
            try:
                conn.execute(
                    "INSERT INTO http_cache(source,cache_key,url,status,headers,body,etag,last_modified,"
                    "fetched_at,expires_at,stale_until,negative) VALUES(?,?,?,?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(source,cache_key) DO UPDATE SET url=excluded.url,status=excluded.status,"
                    "headers=excluded.headers,body=excluded.body,etag=excluded.etag,"
                    "last_modified=excluded.last_modified,fetched_at=excluded.fetched_at,"
                    "expires_at=excluded.expires_at,stale_until=excluded.stale_until,negative=excluded.negative",
                    (source, key, url, int(status), json.dumps(safe_headers), sqlite3.Binary(body or b""),
                     etag or "", last_modified or "", now, float(expires_at), float(stale_until), int(negative)),
                )
                self._writes += 1
                if self._writes % 50 == 0 or self._writes <= 2:
                    conn.execute("DELETE FROM http_cache WHERE stale_until < ?", (now,))
                    count = conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0]
                    if count > self._max_rows:
                        conn.execute(
                            "DELETE FROM http_cache WHERE rowid IN (SELECT rowid FROM http_cache "
                            "ORDER BY fetched_at ASC LIMIT ?)", (count - self._max_rows,),
                        )
                conn.commit()
            except sqlite3.Error as exc:
                try:
                    conn.rollback()
                except sqlite3.Error:
                    pass
                self._disable(exc)

    def extend(self, source: str, key: str, *, expires_at: float, stale_until: float,
               headers: dict[str, str] | None = None) -> None:
        with self._lock:
            conn = self._conn
            if conn is None:
                return
            try:
                if headers is not None:
                    conn.execute(
                        "UPDATE http_cache SET expires_at=?, stale_until=?, headers=? WHERE source=? AND cache_key=?",
                        (float(expires_at), float(stale_until), json.dumps(_cache_safe_headers(headers)),
                         source, key),
                    )
                else:
                    conn.execute(
                        "UPDATE http_cache SET expires_at=?, stale_until=? WHERE source=? AND cache_key=?",
                        (float(expires_at), float(stale_until), source, key),
                    )
                conn.commit()
            except sqlite3.Error as exc:
                self._disable(exc)

    def count(self) -> int:
        with self._lock:
            conn = self._conn
            if conn is None:
                return 0
            try:
                return int(conn.execute("SELECT COUNT(*) FROM http_cache").fetchone()[0])
            except sqlite3.Error as exc:
                self._disable(exc)
                return 0

    def close(self) -> None:
        with self._lock:
            conn, self._conn = self._conn, None
            if conn is not None:
                try:
                    conn.close()
                except Exception:  # noqa: BLE001
                    pass


def _retry_after_seconds(value: str | None) -> float | None:
    text = (value or "").strip()
    if not text:
        return None
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(text)
        return max(0.0, dt.timestamp() - time.time())
    except (TypeError, ValueError, OverflowError):
        return None


def _cache_key(method: str, url: str, params: dict[str, Any] | None) -> str:
    parts = urlsplit(url)
    query = parts.query
    if params:
        extra = urlencode(sorted((str(k), str(v)) for k, v in params.items() if v is not None))
        query = (query + "&" + extra) if query else extra
    normalized = urlunsplit((parts.scheme, parts.netloc, parts.path, query, ""))
    return hashlib.sha256(f"{method.upper()} {normalized}".encode("utf-8")).hexdigest()


class UpstreamClient:
    """单个上游的客户端；对外方法兼容 httpx.AsyncClient 的 get/post/request 常用参数。"""

    def __init__(self, hub: "AsyncHub", source: str, policy: Policy) -> None:
        self.hub = hub
        self.source = source
        self.policy = policy
        self.breaker = CircuitBreaker(policy.circuit_threshold, policy.circuit_ratio, policy.circuit_open_seconds)
        self._rate_lock = asyncio.Lock()
        self._next_at = 0.0
        self._sem = asyncio.Semaphore(max(1, policy.concurrency))
        self._client = httpx.AsyncClient(
            timeout=httpx.Timeout(policy.total_timeout, connect=policy.connect_timeout,
                                  read=policy.read_timeout, write=policy.write_timeout,
                                  pool=policy.pool_timeout),
            limits=httpx.Limits(max_connections=max(policy.max_connections, policy.concurrency),
                                max_keepalive_connections=max(2, policy.concurrency)),
            follow_redirects=False,
            headers={"User-Agent": FIXED_UA},
            transport=hub.transport,
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _rate_wait(self) -> None:
        if self.policy.qps <= 0:
            return
        interval = 1.0 / self.policy.qps
        async with self._rate_lock:
            now = time.monotonic()
            wait = max(0.0, self._next_at - now)
            if wait > 0:
                await asyncio.sleep(wait)
                now = time.monotonic()
            self._next_at = max(now, self._next_at) + interval

    async def request(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        content: bytes | str | None = None,
        data: Any = None,
        json_body: Any = None,
        files: Any = None,
        follow_redirects: bool | None = None,
        timeout: float | httpx.Timeout | None = None,
        use_cache: bool = True,
        cache_ttl: float | None = None,
        negative_ttl: float | None = None,
        stale_ttl: float | None = None,
        coalesce: bool = True,
        allow_retries: bool = True,
        **kwargs: Any,
    ) -> httpx.Response:
        """发起请求；kwarg ``json`` 由兼容包装器转成 json_body。"""
        method_u = method.upper()
        is_get = method_u == "GET"
        ttl = self.policy.cache_ttl if cache_ttl is None else cache_ttl
        neg_ttl = self.policy.negative_ttl if negative_ttl is None else negative_ttl
        stale = self.policy.stale_ttl if stale_ttl is None else stale_ttl
        cacheable = is_get and use_cache and self.hub.cache is not None and self.hub.cache.enabled and ttl > 0
        key = _cache_key(method_u, url, params) if cacheable else ""
        request_headers = {"User-Agent": FIXED_UA, **(headers or {})}
        if "user-agent" in {k.lower() for k in (headers or {})}:
            # 显式传入的 UA 仍统一为固定 UA，避免各模块漂移
            request_headers = {k: v for k, v in request_headers.items() if k.lower() != "user-agent"}
            request_headers["User-Agent"] = FIXED_UA

        cached = self.hub.cache.get(self.source, key) if cacheable else None
        now = time.time()
        if cached and now < cached["expires_at"]:
            self.hub.metrics.record_cache(self.source, "negative" if cached["negative"] else "hit")
            return self._synthetic(cached, note="hit")
        if cached and now < cached["stale_until"] and stale > 0:
            # stale-while-revalidate：先返回旧数据，后台单飞刷新
            self.hub.metrics.record_cache(self.source, "stale")
            self.hub.schedule_refresh(self, method_u, url, params, headers, content, data,
                                      json_body, files, follow_redirects, timeout, ttl, neg_ttl, stale, key)
            return self._synthetic(cached, note="stale")

        if cacheable:
            self.hub.metrics.record_cache(self.source, "miss")

        flight_key = f"{self.source}|{_cache_key(method_u, url, params)}"
        if is_get and coalesce and allow_retries:
            running = self.hub._inflight.get(flight_key)
            if running is not None and not running.done():
                self.hub.metrics.record_coalesced(self.source)
                return await asyncio.shield(running)
            task = asyncio.create_task(self._fetch_with_policy(
                method_u, url, params, request_headers, content, data, json_body, files,
                follow_redirects, timeout, cacheable, key, ttl, neg_ttl, stale, cached,
            ))
            self.hub._inflight[flight_key] = task

            def _done(t: asyncio.Task[httpx.Response]) -> None:
                if self.hub._inflight.get(flight_key) is t:
                    self.hub._inflight.pop(flight_key, None)
                # 取走异常避免后台任务无人等待时出现 "exception was never retrieved" 告警
                if not t.cancelled():
                    try:
                        t.exception()
                    except Exception:  # noqa: BLE001
                        pass

            task.add_done_callback(_done)
            # 必须 shield：某个调用方超时/取消（例如搜索 wait_for 到点）时不能连带取消其他复用该请求的调用方
            return await asyncio.shield(task)

        return await self._fetch_with_policy(
            method_u, url, params, request_headers, content, data, json_body, files,
            follow_redirects, timeout, cacheable, key, ttl, neg_ttl, stale, cached,
            allow_retries=allow_retries,
        )

    async def _fetch_with_policy(
        self, method: str, url: str, params: dict[str, Any] | None, headers: dict[str, str],
        content: bytes | str | None, data: Any, json_body: Any, files: Any,
        follow_redirects: bool | None, timeout: Any, cacheable: bool, key: str,
        ttl: float, neg_ttl: float, stale: float, cached: dict[str, Any] | None,
        *, allow_retries: bool = True,
    ) -> httpx.Response:
        if not self.breaker.allow():
            self.hub.metrics.record_circuit_rejected(self.source)
            if cached and time.time() < cached["stale_until"]:
                self.hub.metrics.record_cache(self.source, "stale")
                return self._synthetic(cached, note="stale")
            raise CircuitOpenError(f"{self.source} 上游暂时熔断，请稍后重试", source=self.source)
        conditional = dict(headers)
        if cached and method == "GET":
            if cached.get("etag"):
                conditional.setdefault("If-None-Match", cached["etag"])
            if cached.get("last_modified"):
                conditional.setdefault("If-Modified-Since", cached["last_modified"])

        # 创建离线任务、文件改名等请求收到超时并不代表服务端未执行。
        max_retries = max(0, int(self.policy.max_retries)) if allow_retries else 0
        last_exc: Exception | None = None
        last_status: int | None = None
        attempt = 0
        while attempt <= max_retries:
            started = time.monotonic()
            status: int | None = None
            try:
                await self._rate_wait()
                async with self._sem:
                    req_kwargs: dict[str, Any] = {}
                    if content is not None:
                        req_kwargs["content"] = content
                    if data is not None:
                        req_kwargs["data"] = data
                    if json_body is not None:
                        req_kwargs["json"] = json_body
                    if files is not None:
                        req_kwargs["files"] = files
                    resp = await self._client.request(
                        method, url, params=params, headers=conditional,
                        follow_redirects=bool(follow_redirects) if follow_redirects is not None else True,
                        **({"timeout": timeout} if timeout is not None else {}), **req_kwargs,
                    )
                status = resp.status_code
                duration_ms = (time.monotonic() - started) * 1000.0
                retryable = status in (408, 429, 500, 502, 503, 504)
                success = status < 400
                breaker_success = status not in (408, 429) and status < 500
                self.breaker.record(breaker_success)
                self.hub.metrics.record_attempt(self.source, status=status, duration_ms=duration_ms,
                                                success=success or status == 304)
                if status == 304 and cached:
                    new_exp = time.time() + ttl
                    new_stale = new_exp + stale
                    merged_headers = dict(cached["headers"])
                    for k in ("etag", "last-modified", "cache-control", "expires"):
                        if resp.headers.get(k):
                            merged_headers[k] = resp.headers.get(k)
                    self.hub.cache.extend(self.source, key, expires_at=new_exp, stale_until=new_stale,
                                          headers=merged_headers)
                    cached = dict(cached, expires_at=new_exp, stale_until=new_stale,
                                  headers=_cache_safe_headers(merged_headers))
                    self.hub.metrics.record_request(self.source, success=True)
                    return self._synthetic(cached, note="revalidated")
                if retryable and attempt < max_retries:
                    attempt += 1
                    self.hub.metrics.record_retry(self.source)
                    delay = self._retry_delay(attempt - 1, resp.headers.get("retry-after"))
                    await asyncio.sleep(delay)
                    continue
                if success and cacheable and self.hub.cache is not None:
                    now_ts = time.time()
                    etag = resp.headers.get("etag") or (cached or {}).get("etag") or ""
                    last_mod = resp.headers.get("last-modified") or (cached or {}).get("last_modified") or ""
                    self.hub.cache.put(
                        self.source, key, url=url, status=status, headers=dict(resp.headers),
                        body=resp.content, etag=etag, last_modified=last_mod,
                        expires_at=now_ts + ttl, stale_until=now_ts + ttl + stale,
                    )
                elif cacheable and neg_ttl > 0 and status in (404, 410) and self.hub.cache is not None:
                    now_ts = time.time()
                    self.hub.cache.put(
                        self.source, key, url=url, status=status, headers=dict(resp.headers),
                        body=resp.content, expires_at=now_ts + neg_ttl,
                        stale_until=now_ts + neg_ttl, negative=True,
                    )
                if retryable:
                    # 重试耗尽：有旧数据则兜底，否则返回最后一次响应交由调用方判断
                    if cached and time.time() < cached["stale_until"] and stale > 0:
                        self.hub.metrics.record_request(self.source, success=True)
                        self.hub.metrics.record_cache(self.source, "stale")
                        return self._synthetic(cached, note="stale")
                self.hub.metrics.record_request(
                    self.source,
                    success=success or status == 304,
                    error="" if success or status == 304 else f"HTTP {status}",
                )
                return resp
            except (httpx.TimeoutException, httpx.TransportError, OSError) as exc:
                last_exc = exc
                duration_ms = (time.monotonic() - started) * 1000.0
                self.breaker.record(False)
                self.hub.metrics.record_attempt(self.source, status=status, duration_ms=duration_ms,
                                                success=False)
                if attempt < max_retries:
                    attempt += 1
                    self.hub.metrics.record_retry(self.source)
                    await asyncio.sleep(self._retry_delay(attempt - 1, None))
                    continue
                if cached and time.time() < cached["stale_until"] and stale > 0:
                    self.hub.metrics.record_request(self.source, success=True)
                    self.hub.metrics.record_cache(self.source, "stale")
                    return self._synthetic(cached, note="stale")
                self.hub.metrics.record_request(self.source, success=False, error=type(exc).__name__)
                raise UpstreamError(f"{self.source} 连接失败：{type(exc).__name__}", source=self.source,
                                    status=last_status) from exc
        # 理论上不会到达
        if cached and stale > 0 and time.time() < cached["stale_until"]:
            self.hub.metrics.record_request(self.source, success=True)
            self.hub.metrics.record_cache(self.source, "stale")
            return self._synthetic(cached, note="stale")
        self.hub.metrics.record_request(
            self.source, success=False,
            error=f"{type(last_exc).__name__}" if last_exc else (f"HTTP {last_status}" if last_status else "未知错误"),
        )
        raise UpstreamError(f"{self.source} 请求失败：{last_exc or '未知错误'}", source=self.source,
                            status=last_status)

    def _retry_delay(self, attempt: int, retry_after: str | None) -> float:
        retry_s = _retry_after_seconds(retry_after)
        base = min(self.policy.backoff_max, self.policy.backoff_base * (2 ** max(0, attempt)))
        jitter = base * self.policy.jitter * random.random()
        delay = base + jitter
        if retry_s is not None:
            delay = max(delay, retry_s)
        return min(max(delay, 0.0), max(self.policy.backoff_max * 4, retry_s or 0.0))

    @staticmethod
    def _synthetic(cached: dict[str, Any], *, note: str = "hit") -> httpx.Response:
        headers = _cache_safe_headers(cached.get("headers") or {})
        headers["X-Anime115-Cache"] = note
        req = httpx.Request("GET", cached.get("url") or "http://cache.local/")
        return httpx.Response(int(cached.get("status") or 200), headers=headers,
                              content=cached.get("body") or b"", request=req)

    # 兼容 httpx.AsyncClient 常用接口
    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        json_body = kwargs.pop("json", None)
        return await self.request("GET", url, json_body=json_body, **kwargs)

    async def post(self, url: str, **kwargs: Any) -> httpx.Response:
        json_body = kwargs.pop("json", None)
        return await self.request("POST", url, json_body=json_body, **kwargs)

    async def put(self, url: str, **kwargs: Any) -> httpx.Response:
        json_body = kwargs.pop("json", None)
        return await self.request("PUT", url, json_body=json_body, **kwargs)

    async def delete(self, url: str, **kwargs: Any) -> httpx.Response:
        return await self.request("DELETE", url, **kwargs)


class AsyncHub:
    """进程内网络枢纽：按来源缓存客户端，共享缓存与指标。"""

    def __init__(self, cache_path: Path | None = None, *, metrics: Metrics | None = None,
                 transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.metrics = metrics or METRICS
        self.transport = transport
        self.cache = PersistentCache(cache_path) if cache_path is not None else None
        self._clients: dict[str, UpstreamClient] = {}
        self._inflight: dict[str, asyncio.Task[httpx.Response]] = {}
        self._bg: set[asyncio.Task[Any]] = set()
        self._closed = False

    def client(self, source: str) -> UpstreamClient:
        c = self._clients.get(source)
        if c is None:
            c = UpstreamClient(self, source, get_policy(source))
            self._clients[source] = c
        return c

    def schedule_refresh(self, client: UpstreamClient, method: str, url: str, params: dict[str, Any] | None,
                         headers: dict[str, str] | None, content: Any, data: Any, json_body: Any,
                         files: Any, follow_redirects: bool | None, timeout: Any,
                         ttl: float, neg_ttl: float, stale: float, key: str) -> None:
        flight_key = f"{client.source}|{_cache_key(method, url, params)}"
        if flight_key in self._inflight:
            return
        async def _run() -> None:
            try:
                # 直接走底层请求，避免再次命中 stale 分支
                cached = self.cache.get(client.source, key) if self.cache else None
                await client._fetch_with_policy(
                    method, url, params, {"User-Agent": FIXED_UA, **(headers or {})},
                    content, data, json_body, files, follow_redirects, timeout,
                    True, key, ttl, neg_ttl, stale, cached,
                )
            except Exception:  # noqa: BLE001
                pass
        task = asyncio.create_task(_run())
        self._inflight[flight_key] = task
        self._bg.add(task)
        def _done(t: asyncio.Task[Any]) -> None:
            self._bg.discard(t)
            if self._inflight.get(flight_key) is t:
                self._inflight.pop(flight_key, None)
        task.add_done_callback(_done)

    async def request(self, source: str, method: str, url: str, **kwargs: Any) -> httpx.Response:
        return await self.client(source).request(method, url, **kwargs)

    async def get(self, source: str, url: str, **kwargs: Any) -> httpx.Response:
        json_body = kwargs.pop("json", None)
        return await self.client(source).request("GET", url, json_body=json_body, **kwargs)

    async def post(self, source: str, url: str, **kwargs: Any) -> httpx.Response:
        json_body = kwargs.pop("json", None)
        return await self.client(source).request("POST", url, json_body=json_body, **kwargs)

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        for task in list(self._bg):
            task.cancel()
        for client in self._clients.values():
            await client.aclose()
        if self.cache is not None:
            self.cache.close()

    def snapshot(self) -> dict[str, Any]:
        sources = self.metrics.snapshot()
        for name, client in self._clients.items():
            row = sources.setdefault(name, {})
            row["circuit"] = client.breaker.snapshot()
            row["policy"] = {
                "qps": client.policy.qps, "concurrency": client.policy.concurrency,
                "total_timeout": client.policy.total_timeout, "max_retries": client.policy.max_retries,
                "cache_ttl": client.policy.cache_ttl, "stale_ttl": client.policy.stale_ttl,
            }
        cache_enabled = bool(self.cache is not None and self.cache.enabled)
        return {
            "ua": FIXED_UA,
            "sources": sources,
            "cache_entries": self.cache.count() if cache_enabled and self.cache is not None else 0,
            "cache_enabled": cache_enabled,
            "cache_disabled_reason": (self.cache.disabled_reason if self.cache is not None else ""),
        }


METRICS = Metrics()
_HUB: AsyncHub | None = None


def get_hub(cache_path: Path | None = None) -> AsyncHub:
    """服务进程内共享的 AsyncHub；cache_path 默认 paths.CACHE_DIR/http.sqlite。"""
    global _HUB
    if _HUB is None:
        if cache_path is None:
            from . import paths
            cache_path = paths.CACHE_DIR / "http.sqlite"
        _HUB = AsyncHub(cache_path)
    return _HUB


async def close_hub() -> None:
    global _HUB
    if _HUB is not None:
        await _HUB.aclose()
        _HUB = None
