import asyncio
import json
import sqlite3
import time

import httpx
import pytest

from anime115 import net
from anime115.bangumi import BangumiService
from anime115.runtime import Ctx, Settings
from anime115.service import engine as engine_mod
from anime115.service.engine import Engine
from anime115.service.jobs import JobStore
from anime115.store import FileKV
import logging


class AsyncHandler(httpx.AsyncBaseTransport):
    def __init__(self, fn):
        self.fn = fn
        self.calls = []

    async def handle_async_request(self, request):
        self.calls.append(request)
        return await self.fn(request)


def run(coro):
    return asyncio.run(coro)


def make_hub(tmp_path, fn, metrics=None):
    handler = AsyncHandler(fn)
    hub = net.AsyncHub(tmp_path / "http.sqlite", metrics=metrics or net.Metrics(), transport=handler)
    return hub, handler


def test_fixed_ua_cache_etag_and_negative_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(net, "get_policy", lambda source: net.Policy(
        qps=100, concurrency=2, max_retries=0, cache_ttl=10, negative_ttl=60, stale_ttl=100,
        circuit_threshold=50, backoff_base=0.001,
    ))
    mode = {"status": 200, "calls": 0}

    async def handler(request):
        mode["calls"] += 1
        assert request.headers.get("user-agent") == net.FIXED_UA
        if request.headers.get("if-none-match") == '"v1"':
            return httpx.Response(304, headers={"etag": '"v1"'})
        if request.url.path == "/missing":
            return httpx.Response(404, json={"error": "not found"})
        return httpx.Response(200, json={"ok": True}, headers={"etag": '"v1"'})

    hub, h = make_hub(tmp_path, handler)
    c = hub.client("bangumi")

    async def scenario():
        r1 = await c.request("GET", "https://api.bgm.tv/test")
        assert r1.status_code == 200
        r2 = await c.request("GET", "https://api.bgm.tv/test")
        assert r2.status_code == 200 and mode["calls"] == 1
        # 过期后带 ETag 条件请求，304 复用缓存并续期
        with sqlite3.connect(tmp_path / "http.sqlite") as conn:
            conn.execute("UPDATE http_cache SET expires_at=0, stale_until=0 WHERE url LIKE '%/test'")
            conn.commit()
        r3 = await c.request("GET", "https://api.bgm.tv/test")
        assert r3.status_code == 200 and r3.json() == {"ok": True}
        assert r3.headers["x-anime115-cache"] == "revalidated"
        assert mode["calls"] == 2
        # 负缓存：404 第二次不再打上游
        n1 = await c.request("GET", "https://api.bgm.tv/missing")
        n2 = await c.request("GET", "https://api.bgm.tv/missing")
        assert n1.status_code == 404 and n2.status_code == 404
        assert mode["calls"] == 3
        snap = hub.snapshot()["sources"]["bangumi"]
        assert snap["cache_hits"] >= 1 and snap["cache_negative"] >= 1
        assert snap["cache_hit_rate"] == 2 / 5
        await hub.aclose()

    run(scenario())


def test_request_coalescing_singleflight(tmp_path, monkeypatch):
    monkeypatch.setattr(net, "get_policy", lambda source: net.Policy(
        qps=100, concurrency=4, max_retries=0, cache_ttl=30, stale_ttl=30, circuit_threshold=50,
    ))
    calls = {"n": 0}

    async def handler(request):
        calls["n"] += 1
        await asyncio.sleep(0.08)
        return httpx.Response(200, json={"n": calls["n"]})

    hub, _ = make_hub(tmp_path, handler)
    metrics = hub.metrics

    async def scenario():
        c = hub.client("tmdb")
        out = await asyncio.gather(*[c.request("GET", "https://api.themoviedb.org/3/x", cache_ttl=30) for _ in range(4)])
        assert {r.status_code for r in out} == {200}
        assert calls["n"] == 1
        snap = metrics.snapshot()["tmdb"]
        assert snap["coalesced"] >= 1
        await hub.aclose()

    run(scenario())


def test_retry_after_429_and_403_not_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(net, "get_policy", lambda source: net.Policy(
        qps=100, concurrency=1, max_retries=2, backoff_base=0.001, backoff_max=0.01,
        cache_ttl=0, circuit_threshold=50,
    ))
    state = {"n": 0}

    async def handler(request):
        if request.url.path.endswith("/retry"):
            state["n"] += 1
            if state["n"] == 1:
                return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": "rate"})
            return httpx.Response(200, json={"ok": True})
        return httpx.Response(403, json={"error": "forbidden"})

    hub, h = make_hub(tmp_path, handler)

    async def scenario():
        c = hub.client("tmdb")
        r = await c.request("GET", "https://api.themoviedb.org/3/retry", use_cache=False)
        assert r.status_code == 200 and state["n"] == 2
        r2 = await c.request("GET", "https://api.themoviedb.org/3/forbidden", use_cache=False)
        assert r2.status_code == 403
        assert len(h.calls) == 3  # 403 不重试
        snap = hub.metrics.snapshot()["tmdb"]
        assert snap["requests"] == 2 and snap["success"] == 1 and snap["failed"] == 1
        assert snap["attempts"] == 3 and snap["failed_attempts"] == 2
        assert snap["rate_429"] == 1 and snap["rate_403"] == 1 and snap["retries"] == 1
        await hub.aclose()

    run(scenario())


def test_timeout_retries_then_raises(tmp_path, monkeypatch):
    monkeypatch.setattr(net, "get_policy", lambda source: net.Policy(
        qps=100, concurrency=1, max_retries=2, backoff_base=0.001, cache_ttl=0, circuit_threshold=50,
    ))
    calls = {"n": 0}

    async def handler(request):
        calls["n"] += 1
        raise httpx.ReadTimeout("read timeout")

    hub, _ = make_hub(tmp_path, handler)

    async def scenario():
        c = hub.client("bangumi")
        with pytest.raises(net.UpstreamError):
            await c.request("GET", "https://api.bgm.tv/slow", use_cache=False)
        assert calls["n"] == 3
        snap = hub.metrics.snapshot()["bangumi"]
        assert snap["retries"] == 2
        assert snap["requests"] == 1 and snap["failed"] == 1
        assert snap["attempts"] == 3 and snap["failed_attempts"] == 3
        await hub.aclose()

    run(scenario())


def test_circuit_breaker_open_half_open_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr(net, "get_policy", lambda source: net.Policy(
        qps=100, concurrency=1, max_retries=0, cache_ttl=0,
        circuit_threshold=2, circuit_ratio=0.5, circuit_open_seconds=0.08,
    ))
    state = {"code": 503, "calls": 0}

    async def handler(request):
        state["calls"] += 1
        return httpx.Response(state["code"], json={"ok": state["code"] == 200})

    hub, _ = make_hub(tmp_path, handler)

    async def scenario():
        c = hub.client("tmdb")
        assert (await c.request("GET", "https://api.themoviedb.org/3/a", use_cache=False)).status_code == 503
        assert (await c.request("GET", "https://api.themoviedb.org/3/a", use_cache=False)).status_code == 503
        assert c.breaker.state == "open"
        with pytest.raises(net.CircuitOpenError):
            await c.request("GET", "https://api.themoviedb.org/3/a", use_cache=False)
        assert state["calls"] == 2
        await asyncio.sleep(0.1)
        state["code"] = 200
        r = await c.request("GET", "https://api.themoviedb.org/3/a", use_cache=False)
        assert r.status_code == 200 and c.breaker.state == "closed"
        # 来源隔离：另一个上游不受 tmdb 熔断影响
        other = hub.client("mikan")
        assert (await other.request("GET", "https://mikanani.me/RSS/x", use_cache=False)).status_code == 200
        await hub.aclose()

    run(scenario())


def test_stale_fallback_and_background_refresh(tmp_path, monkeypatch):
    monkeypatch.setattr(net, "get_policy", lambda source: net.Policy(
        qps=100, concurrency=1, max_retries=0, cache_ttl=10, stale_ttl=100, circuit_threshold=50,
    ))
    state = {"offline": False, "version": 1, "calls": 0}

    async def handler(request):
        state["calls"] += 1
        if state["offline"]:
            raise httpx.ConnectError("offline")
        return httpx.Response(200, json={"version": state["version"]})

    hub, _ = make_hub(tmp_path, handler)

    async def scenario():
        c = hub.client("bangumi")
        r1 = await c.request("GET", "https://api.bgm.tv/meta")
        assert r1.json() == {"version": 1}
        # 过期但在 stale 窗口：先返回旧缓存并后台刷新
        with sqlite3.connect(tmp_path / "http.sqlite") as conn:
            conn.execute("UPDATE http_cache SET expires_at=0 WHERE url LIKE '%/meta'")
            conn.commit()
        state["version"] = 2
        r2 = await c.request("GET", "https://api.bgm.tv/meta")
        assert r2.status_code == 200 and r2.headers["x-anime115-cache"] == "stale"
        await asyncio.sleep(0.15)
        r3 = await c.request("GET", "https://api.bgm.tv/meta")
        assert r3.json() == {"version": 2}
        # 断网且缓存过期 -> 过期缓存兜底
        with sqlite3.connect(tmp_path / "http.sqlite") as conn:
            conn.execute("UPDATE http_cache SET expires_at=0 WHERE url LIKE '%/meta'")
            conn.commit()
        state["offline"] = True
        r4 = await c.request("GET", "https://api.bgm.tv/meta")
        assert r4.status_code == 200 and r4.json() == {"version": 2}
        assert r4.headers["x-anime115-cache"] == "stale"
        snap = hub.metrics.snapshot()["bangumi"]
        assert snap["cache_stale"] >= 1
        await hub.aclose()

    run(scenario())


def test_poster_cache_singleflight_negative_and_stale(tmp_path, monkeypatch):
    monkeypatch.setattr(net, "get_policy", lambda source: net.Policy(qps=100, concurrency=4, max_retries=0,
                                                                     cache_ttl=0, circuit_threshold=50))
    monkeypatch.setattr(engine_mod, "POSTER_CACHE", tmp_path / "posters")
    eng = Engine(Ctx(FileKV(tmp_path / "kv.json"), Settings(), logging.getLogger("test")))
    calls = {"n": 0, "mode": "ok"}

    async def handler(request):
        calls["n"] += 1
        await asyncio.sleep(0.05)
        if calls["n"] == 1:
            return httpx.Response(200, content=b"IMAGEDATA", headers={"content-type": "image/jpeg"})
        if calls["n"] == 2:
            return httpx.Response(404)
        return httpx.Response(200, content=b"NEWIMAGE", headers={"content-type": "image/jpeg"})

    hub, _ = make_hub(tmp_path, handler)
    monkeypatch.setattr(net, "get_hub", lambda: hub)

    async def scenario():
        results = await asyncio.gather(
            eng.fetch_poster("https://image.tmdb.org/t/p/w500/a.jpg", 500),
            eng.fetch_poster("https://image.tmdb.org/t/p/w500/a.jpg", 500),
        )
        assert results[0] == (b"IMAGEDATA", "image/jpeg") and results[1] == results[0]
        assert calls["n"] == 1  # 并发单飞
        # 404 负缓存：第二次不再请求
        with pytest.raises(Exception):
            await eng.fetch_poster("https://image.tmdb.org/t/p/w500/missing.jpg", 500)
        with pytest.raises(Exception):
            await eng.fetch_poster("https://image.tmdb.org/t/p/w500/missing.jpg", 500)
        assert calls["n"] == 2
        await hub.aclose()

    run(scenario())


def test_job_store_idempotency_recovery_and_migration(tmp_path):
    store = JobStore(tmp_path / "jobs.sqlite")
    entry = {"title": "[G] 番剧 - 01 [1080p].mp4", "series": "番剧", "season": 1, "key": "k1"}
    jid, row = store.claim_transfer(series="番剧", season=1, key="k1", entry=entry)
    assert jid and row["state"] == "submitting"
    # 重复占用返回 existing，不产生第二条任务
    jid2, existing = store.claim_transfer(series="番剧", season=1, key="k1", entry=entry)
    assert jid2 is None and existing["id"] == jid
    store.mark_failed(jid, error="network", entry={**entry, "state": "failed"})
    assert store.stats()["failed"] == 1
    # 手动重试允许占用同一个失败任务
    jid3, row3 = store.claim_transfer(series="番剧", season=1, key="k1", entry=entry, allow_retry=True)
    assert jid3 == jid and row3["attempts"] == 2 and row3["state"] == "submitting"
    store.mark_submitted(jid, tid="tid-1", entry={**entry, "tid": "tid-1", "state": "submitted"})
    store.update_by_tid("tid-1", "done", entry={**entry, "tid": "tid-1", "state": "done"})
    assert store.stats()["done"] == 1
    # 旧 KV 任务迁移
    store2 = JobStore(tmp_path / "jobs2.sqlite")
    n = store2.migrate_entries([{"title": "[G] B - 02.mp4", "series": "B", "season": 1, "key": "k2", "tid": "", "state": "submitted"}],
                               [{"title": "[G] C - 03.mp4", "series": "C", "season": 1, "key": "k3", "tid": "t3", "state": "done"}])
    assert n == 2 and store2.stats()["total"] == 2
    assert store2.migrate_entries([], []) == 0
    # 可能已经送达的提交，重启时只能待核对，不能变成可重试的失败任务
    conn = sqlite3.connect(tmp_path / "jobs2.sqlite")
    conn.execute("UPDATE jobs SET state='submitting', lease_until=0 WHERE idem_key LIKE '%k2'")
    conn.commit()
    conn.close()
    store2 = JobStore(tmp_path / "jobs2.sqlite")
    assert store2.stats()["counts"]["uncertain"] == 1
    assert store2.failed() == []
    store.close()
    store2.close()


def test_engine_ck_invalid_pauses_and_duplicate_submit(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_mod, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(engine_mod, "POSTER_CACHE", tmp_path / "posters")
    eng = Engine(Ctx(FileKV(tmp_path / "kv.json"), Settings(), logging.getLogger("test")))
    eng.META_DIR = tmp_path / "meta"
    eng.RELEASES_DIR = tmp_path / "releases"
    eng.SCOPE_FILE = tmp_path / "scope.json"

    async def scenario():
        await eng.kv.set("pending", [{"tid": "x", "title": "t", "series": "s"}])
        await eng.kv.set("cookie", "UID=1; CID=2; SEID=3")
        await eng.kv.set("root", {"cid": "0", "path": "/anime"})
        await eng.kv.set("cookie_health", {"ok": False, "msg": "invalid", "at": "now"})
        await eng.kv.set("jobs_paused", {"cookie": True, "msg": "invalid", "at": time.time()})
        # CK 失效时轮询跳过，队列保留；订阅检查也暂停
        await eng.poll_once()
        assert len(await eng.kv.get("pending") or []) == 1
        res = await eng.check_subscriptions()
        assert res.get("paused") is True
        with pytest.raises(Exception):
            await eng.submit(torrent_url="magnet:?xt=urn:btih:abc", title="番剧")
        # 恢复 CK 后解除暂停
        await eng._set_cookie_health(True, "")
        assert (await eng.jobs_paused()).get("cookie") is False

    run(scenario())


def test_bangumi_refresh_singleflight(tmp_path, monkeypatch):
    svc = BangumiService(object(), path=tmp_path / "bangumi.json")
    svc._data["token"] = {"access_token": "old", "refresh_token": "r", "expires_at": time.time() - 10}
    calls = {"n": 0}

    class Resp:
        status_code = 200

        def json(self):
            return {"access_token": "new", "refresh_token": "r2", "expires_in": 604800}

    class FakeClient:
        async def post(self, url, **kwargs):
            calls["n"] += 1
            await asyncio.sleep(0.05)
            return Resp()

    monkeypatch.setattr(svc, "_client", lambda: FakeClient())

    async def scenario():
        await asyncio.gather(svc._refresh_token(), svc._refresh_token())
        assert calls["n"] == 1
        assert svc._data["token"]["access_token"] == "new"

    run(scenario())
