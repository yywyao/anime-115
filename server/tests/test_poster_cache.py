"""封面缓存空间管理单测：上限校验、状态、LRU、过期清理与安全边界。"""

import asyncio
import os
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from anime115.service.clients import ServiceError
from anime115.service.poster_cache import (
    LIMIT_KEY,
    PosterCacheService,
    parse_limit_mb,
    valid_limit_mb,
)


class FakeKV:
    def __init__(self, data=None):
        self.data = dict(data or {})

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value


def _svc(tmp_path, default_bytes=512 * 1024 * 1024):
    return PosterCacheService(lambda: tmp_path, default_limit_bytes=default_bytes)


def _write(path, size, mtime):
    path.write_bytes(b"x" * size)
    os.utime(path, (mtime, mtime))


def test_parse_limit_mb_valid_and_invalid():
    assert parse_limit_mb(0) == 0
    assert parse_limit_mb(64) == 64
    assert parse_limit_mb(20480) == 20480
    for bad in (-1, 63, 20481, True, "512", 512.5, None):
        assert valid_limit_mb(bad) is False
        with pytest.raises(ServiceError):
            parse_limit_mb(bad)


def test_load_and_save_limit_uses_kv_and_default(tmp_path):
    async def run():
        svc = _svc(tmp_path, default_bytes=256 * 1024 * 1024)
        kv = FakeKV()
        assert await svc.load_limit(kv) == 256
        assert svc.limit_bytes == 256 * 1024 * 1024
        assert await svc.save_limit(kv, 128) == 128
        assert kv.data[LIMIT_KEY] == 128
        assert svc.limit_bytes == 128 * 1024 * 1024
        kv.data[LIMIT_KEY] = "bad"
        assert await svc.load_limit(kv) == 256

    asyncio.run(run())


def test_status_counts_files_negatives_and_bytes(tmp_path):
    svc = _svc(tmp_path)
    _write(tmp_path / "a.jpg", 10, 1000)
    _write(tmp_path / "b.png", 20, 1001)
    (tmp_path / "c.neg").write_text(str(time.time() + 60), "ascii")
    svc.set_limit_bytes(1000)
    st = svc.status()
    assert st["files"] == 2
    assert st["negatives"] == 1
    assert st["used_bytes"] == 30 + len((tmp_path / "c.neg").read_bytes())
    assert st["limit_bytes"] == 1000
    assert st["limit_mb"] == 0  # 1000 bytes 四舍五入 0 MB


def test_cleanup_lru_evicts_oldest_to_80_percent(tmp_path):
    svc = _svc(tmp_path)
    svc.set_limit_bytes(100)
    base = time.time() - 1000
    for i in range(10):
        _write(tmp_path / f"{i}.jpg", 15, base + i)
    res = svc.cleanup("lru", now=base + 2000)
    remaining = sorted(p.name for p in tmp_path.iterdir())
    total = sum((tmp_path / n).stat().st_size for n in remaining)
    assert total <= 80
    assert "0.jpg" not in remaining and "9.jpg" in remaining
    assert res["removed"] == 5
    assert res["freed_bytes"] == 75
    assert svc.status()["last_cleanup_at"] == base + 2000


def test_cleanup_lru_noop_when_under_limit_or_unlimited(tmp_path):
    svc = _svc(tmp_path)
    svc.set_limit_bytes(100)
    _write(tmp_path / "a.jpg", 50, 10)
    assert svc.cleanup("lru", now=20)["removed"] == 0
    svc.set_limit_bytes(0)
    _write(tmp_path / "b.jpg", 500, 11)
    assert svc.cleanup("lru", now=20)["removed"] == 0
    assert {p.name for p in tmp_path.iterdir()} == {"a.jpg", "b.jpg"}


def test_cleanup_removes_expired_negative_and_old_tmp(tmp_path):
    svc = _svc(tmp_path)
    now = 10_000
    (tmp_path / "old.neg").write_text(str(now - 1), "ascii")
    (tmp_path / "fresh.neg").write_text(str(now + 100), "ascii")
    _write(tmp_path / "old.tmp", 3, now - 4000)
    _write(tmp_path / "fresh.tmp", 4, now - 10)
    _write(tmp_path / "poster.jpg", 5, now - 10)
    res = svc.cleanup("lru", now=now)
    names = {p.name for p in tmp_path.iterdir()}
    assert "old.neg" not in names and "fresh.neg" in names
    assert "old.tmp" not in names and "fresh.tmp" in names
    assert "poster.jpg" in names
    assert res["removed"] == 2


def test_cleanup_all_clears_everything(tmp_path):
    svc = _svc(tmp_path)
    _write(tmp_path / "a.jpg", 5, 1)
    _write(tmp_path / "b.tmp", 3, time.time())
    (tmp_path / "c.neg").write_text(str(time.time() + 100), "ascii")
    res = svc.cleanup("all")
    assert list(tmp_path.iterdir()) == []
    assert res["removed"] == 3


def test_cleanup_invalid_mode(tmp_path):
    svc = _svc(tmp_path)
    with pytest.raises(ServiceError):
        svc.cleanup("wat")


def test_cleanup_does_not_follow_symlink_outside_cache(tmp_path):
    cache = tmp_path / "cache"
    cache.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("keep", "utf-8")
    try:
        os.symlink(outside, cache / "link.jpg")
    except (OSError, NotImplementedError):
        pytest.skip("symlink not supported")
    svc = PosterCacheService(lambda: cache, default_limit_bytes=100)
    svc.cleanup("all")
    assert outside.exists()
    assert (cache / "link.jpg").is_symlink()


def test_cleanup_thread_safe(tmp_path):
    svc = _svc(tmp_path)
    svc.set_limit_bytes(50)
    for i in range(20):
        _write(tmp_path / f"{i}.jpg", 10, i)
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda _: svc.cleanup("lru"), range(8)))
    total = sum(p.stat().st_size for p in tmp_path.iterdir())
    assert total <= 40
    assert sum(r["removed"] for r in results) == 16


def test_cleanup_missing_directory_is_safe(tmp_path):
    svc = _svc(tmp_path / "missing")
    st = svc.status()
    assert st["files"] == 0 and st["used_bytes"] == 0
    assert svc.cleanup("lru")["removed"] == 0
    assert svc.cleanup("all")["removed"] == 0


def test_engine_cache_methods_with_kv(tmp_path, monkeypatch):
    import logging
    from anime115.runtime import Ctx, Settings
    from anime115.store import FileKV
    from anime115.service import engine as engine_mod
    from anime115.service.engine import Engine

    monkeypatch.setattr(engine_mod, "POSTER_CACHE", tmp_path / "posters")
    eng = Engine(Ctx(FileKV(tmp_path / "kv.json"), Settings(), logging.getLogger("test")))
    (tmp_path / "posters").mkdir()
    _write(tmp_path / "posters" / "x.jpg", 5, 1)

    async def run():
        st = await eng.poster_cache_status()
        assert st["ok"] is True and st["files"] == 1
        res = await eng.set_poster_cache_limit(128)
        assert res["ok"] is True and res["status"]["limit_mb"] == 128
        with pytest.raises(ServiceError):
            await eng.set_poster_cache_limit(10)
        cl = await eng.cleanup_poster_cache("all")
        assert cl["ok"] is True and cl["removed"] == 1

    asyncio.run(run())


def test_router_cache_endpoints_and_poster_etag():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from anime115.service.router import build_router

    class FakeEngine:
        async def fetch_poster(self, url, w):
            return b"fake-image", "image/jpeg"

        async def poster_cache_status(self):
            return {"ok": True, "used_bytes": 1, "limit_bytes": 100, "limit_mb": 0, "files": 1, "negatives": 0}

        async def set_poster_cache_limit(self, limit_mb):
            if limit_mb not in (0, 128):
                raise ServiceError("bad limit")
            return {"ok": True, "status": {"limit_mb": limit_mb}}

        async def cleanup_poster_cache(self, mode):
            if mode not in ("lru", "all"):
                raise ServiceError("bad mode")
            return {"ok": True, "mode": mode, "removed": 2}

    app = FastAPI()
    app.include_router(build_router(FakeEngine()), prefix="/api")
    c = TestClient(app)
    assert c.get("/api/cache/poster/status").json()["ok"] is True
    assert c.put("/api/cache/poster/limit", json={"limit_mb": 128}).json()["status"]["limit_mb"] == 128
    assert c.put("/api/cache/poster/limit", json={"limit_mb": 3}).status_code == 400
    assert c.post("/api/cache/poster/cleanup", json={"mode": "all"}).json()["removed"] == 2
    assert c.post("/api/cache/poster/cleanup", json={"mode": "bad"}).status_code == 400
    r = c.get("/api/poster", params={"url": "https://image.tmdb.org/t/p/w500/a.jpg"})
    assert r.status_code == 200 and r.headers.get("etag")
    assert r.headers.get("cache-control", "").startswith("public, max-age=604800")
    r2 = c.get("/api/poster", params={"url": "https://image.tmdb.org/t/p/w500/a.jpg"}, headers={"If-None-Match": r.headers["etag"]})
    assert r2.status_code == 304