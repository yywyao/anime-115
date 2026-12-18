import asyncio
import gzip
import importlib.util
import json
import sys
import time
from pathlib import Path

import httpx
import pytest

from anime115 import logbuf, net, paths
from anime115.service import feedback, maintenance
from anime115.service.clients import ServiceError
from anime115.store import FileKV


class AsyncHandler(httpx.AsyncBaseTransport):
    def __init__(self, fn):
        self.fn = fn
        self.calls = []

    async def handle_async_request(self, request):
        self.calls.append(request)
        return await self.fn(request)


def _make_hub(tmp_path, fn):
    handler = AsyncHandler(fn)
    hub = net.AsyncHub(tmp_path / "http.sqlite", metrics=net.Metrics(), transport=handler)
    return hub, handler


def test_http_cache_strips_gzip_encoding_and_replays_json(tmp_path, monkeypatch):
    monkeypatch.setattr(net, "get_policy", lambda source: net.Policy(
        qps=100, concurrency=2, max_retries=0, cache_ttl=30, negative_ttl=10, stale_ttl=60,
        circuit_threshold=50,
    ))
    payload = {"list": [{"id": 611077, "name": "名探偵プリキュア！"}], "ok": True}
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    calls = {"n": 0}

    async def handler(request):
        calls["n"] += 1
        return httpx.Response(
            200,
            headers={"content-encoding": "gzip", "content-type": "application/json", "etag": '"g1"'},
            stream=httpx.ByteStream(gzip.compress(raw)),
        )

    hub, _ = _make_hub(tmp_path, handler)

    async def scenario():
        c = hub.client("bangumi")
        r1 = await c.request("GET", "https://api.bgm.tv/search/subject/demo", cache_ttl=30)
        assert r1.status_code == 200 and r1.json() == payload
        r2 = await c.request("GET", "https://api.bgm.tv/search/subject/demo", cache_ttl=30)
        assert r2.status_code == 200
        assert r2.headers.get("x-anime115-cache") == "hit"
        assert "content-encoding" not in {k.lower() for k in r2.headers.keys()}
        assert r2.json() == payload
        assert calls["n"] == 1
        with net.sqlite3.connect(tmp_path / "http.sqlite") as conn:
            stored_headers = json.loads(conn.execute("SELECT headers FROM http_cache").fetchone()[0])
        assert "content-encoding" not in {k.lower() for k in stored_headers}
        await hub.aclose()

    asyncio.run(scenario())


def test_legacy_cached_gzip_header_is_sanitized_on_read(tmp_path):
    cache = net.PersistentCache(tmp_path / "http.sqlite")
    body = b'{"ok": true}'
    cache.put("bangumi", "k", url="https://api.bgm.tv/x", status=200,
              headers={"Content-Encoding": "gzip", "Content-Length": "999", "ETag": '"x"'},
              body=body, expires_at=time.time() + 60, stale_until=time.time() + 120)
    row = cache.get("bangumi", "k")
    assert row is not None
    assert not ({"content-encoding", "content-length"} & {k.lower() for k in row["headers"]})
    assert row["headers"].get("ETag") == '"x"'
    cache.close()


def test_persistent_cache_degrades_when_directory_unwritable(tmp_path):
    blocked = tmp_path / "not-a-dir"
    blocked.write_text("x", "utf-8")
    cache = net.PersistentCache(blocked / "cache" / "http.sqlite")
    assert cache.enabled is False
    assert cache.disabled_reason
    assert cache.get("bangumi", "k") is None
    cache.put("bangumi", "k", url="u", status=200, headers={}, body=b"x",
              expires_at=time.time() + 1, stale_until=time.time() + 2)
    assert cache.count() == 0
    cache.close()


def test_hub_search_works_with_disabled_persistent_cache(tmp_path, monkeypatch):
    monkeypatch.setattr(net, "get_policy", lambda source: net.Policy(
        qps=100, concurrency=2, max_retries=0, cache_ttl=30, circuit_threshold=50,
    ))
    blocked = tmp_path / "blocked"
    blocked.write_text("x", "utf-8")
    async def handler(request):
        return httpx.Response(200, json={"ok": True})
    handler_obj = AsyncHandler(handler)
    hub = net.AsyncHub(blocked / "cache" / "http.sqlite", metrics=net.Metrics(), transport=handler_obj)

    async def scenario():
        c = hub.client("bangumi")
        r1 = await c.request("GET", "https://api.bgm.tv/search/subject/a", cache_ttl=30)
        r2 = await c.request("GET", "https://api.bgm.tv/search/subject/a", cache_ttl=30)
        assert r1.json() == {"ok": True} and r2.json() == {"ok": True}
        assert len(handler_obj.calls) == 2  # 缓存降级后仍可重复访问上游
        assert hub.snapshot()["cache_enabled"] is False
        await hub.aclose()

    asyncio.run(scenario())


def test_coalesced_request_survives_one_waiter_timeout(tmp_path, monkeypatch):
    monkeypatch.setattr(net, "get_policy", lambda source: net.Policy(
        qps=100, concurrency=2, max_retries=0, cache_ttl=30, circuit_threshold=50,
    ))
    calls = {"n": 0}

    async def handler(request):
        calls["n"] += 1
        await asyncio.sleep(0.25)
        return httpx.Response(200, json={"ok": True, "n": calls["n"]})

    hub, _ = _make_hub(tmp_path, handler)

    async def scenario():
        c = hub.client("bangumi")
        first = asyncio.create_task(asyncio.wait_for(c.request("GET", "https://api.bgm.tv/slow", cache_ttl=30), timeout=0.05))
        await asyncio.sleep(0.02)
        second = asyncio.create_task(c.request("GET", "https://api.bgm.tv/slow", cache_ttl=30))
        try:
            await first
            raise AssertionError("first waiter should time out")
        except asyncio.TimeoutError:
            pass
        r = await asyncio.wait_for(second, timeout=2)
        assert r.status_code == 200 and r.json()["ok"] is True
        assert calls["n"] == 1
        await hub.aclose()

    asyncio.run(scenario())


def test_search_engine_does_not_500_when_upstream_search_fails(tmp_path, monkeypatch):
    from anime115.service import engine as engine_mod
    from anime115.service.engine import Engine
    from anime115.runtime import Ctx, Settings
    import logging

    logbuf.install(logging.getLogger())
    monkeypatch.setattr(engine_mod, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(engine_mod, "POSTER_CACHE", tmp_path / "posters")
    eng = Engine(Ctx(FileKV(tmp_path / "kv.json"), Settings(transfer_limit=2), logging.getLogger("test.p46")))
    eng.META_DIR = tmp_path / "meta"
    eng.RELEASES_DIR = tmp_path / "releases"
    eng.SCOPE_FILE = tmp_path / "scope.json"
    eng.ONDEMAND_DIR = tmp_path / "collector-requests"

    async def fail_get(*args, **kwargs):
        raise httpx.ConnectError("boom")

    class FakeHub:
        async def get(self, *args, **kwargs):
            raise httpx.ConnectError("boom")

    monkeypatch.setattr(net, "get_hub", lambda *a, **k: FakeHub())
    out = asyncio.run(eng.search_bgm("名侦探光之美少女"))
    assert out["items"] == []
    assert out.get("query") == "名侦探光之美少女"
    assert any("Bangumi 搜索接口失败" in line for line in logbuf.recent_errors(20))


class FakeKV:
    def __init__(self, data=None):
        self.data = dict(data or {})

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value


class FakeEngine:
    def __init__(self, data=None, collector=None):
        self.kv = FakeKV(data)
        self._collector = collector or {"scope": 3303, "exported": 3303, "errors": 0, "meta_files": 3303,
                                        "recent_errors": ["meta 1 subject 失败：TimeoutError"]}

    async def collector_status(self):
        return self._collector


def _setup_feedback(tmp_path, monkeypatch):
    monkeypatch.setattr(feedback, "REPORTS_DIR", tmp_path / "feedback")
    monkeypatch.setattr(feedback, "REPO", "yywyao/anime-115")
    monkeypatch.setattr(maintenance, "UPDATE_DIR", tmp_path / "update")
    monkeypatch.setattr(maintenance, "REPO", "yywyao/anime-115")
    monkeypatch.setattr(feedback, "API_BASE", "https://api.github.com")


def test_feedback_saves_report_includes_diagnostics_and_lists(tmp_path, monkeypatch):
    _setup_feedback(tmp_path, monkeypatch)
    monkeypatch.setattr(logbuf, "recent_errors", lambda limit=20: ["ERROR token=abc123 https://secret.example.com"])
    monkeypatch.setattr(logbuf, "recent_api_errors", lambda limit=24: ["GET /api/v1/anime115/search2?q=x -> HTTP 500 (12ms) id=abc"])
    res = asyncio.run(feedback.build_feedback(FakeEngine(), {
        "category": "bug", "title": "搜索返回 500", "description": "重复搜索空白",
    }))
    assert res["ok"] and res["saved"] and res["report_id"]
    saved = tmp_path / "feedback" / f"{res['report_id']}.md"
    assert saved.is_file()
    text = saved.read_text("utf-8")
    assert "最近失败的 API 请求" in text and "HTTP 500" in text
    assert "TimeoutError" in text and "secret.example.com" not in text and "abc123" not in text
    rows = feedback.list_reports()
    assert rows and rows[0]["id"] == res["report_id"]
    got = feedback.get_report(res["report_id"])
    assert got and got["markdown"] == res["full_markdown"]
    assert feedback.get_report("../escape") is None


def test_feedback_submit_without_token_saves_and_reports_not_configured(tmp_path, monkeypatch):
    _setup_feedback(tmp_path, monkeypatch)
    res = asyncio.run(feedback.submit_feedback(FakeEngine(), {"title": "无 Token", "description": "描述"}))
    assert res["submitted"] is False and res["reason"] == "not_configured"
    assert res["saved"] is True and (tmp_path / "feedback" / f"{res['report_id']}.md").is_file()


def test_feedback_submit_creates_issue_and_marks_report(tmp_path, monkeypatch):
    _setup_feedback(tmp_path, monkeypatch)
    token = "ghp_" + "A" * 30
    eng = FakeEngine({"feedback_cfg": {"token": token}})
    calls = []

    async def fake_github(method, url, tok, payload=None):
        calls.append((method, url, tok, payload))
        return httpx.Response(201, json={"html_url": "https://github.com/yywyao/anime-115/issues/9", "number": 9})

    monkeypatch.setattr(feedback, "_github_request", fake_github)
    res = asyncio.run(feedback.submit_feedback(eng, {"title": "Issue 直投", "description": "详情"}))
    assert res["submitted"] is True and res["issue_number"] == 9
    assert "issues/9" in res["issue_url_created"]
    assert calls and calls[0][0] == "POST" and calls[0][1].endswith("/repos/yywyao/anime-115/issues")
    assert token not in res["full_markdown"]
    meta = json.loads((tmp_path / "feedback" / f"{res['report_id']}.json").read_text("utf-8"))
    assert meta["submitted"] is True


def test_feedback_submit_handles_rate_limit_and_invalid_token(tmp_path, monkeypatch):
    _setup_feedback(tmp_path, monkeypatch)
    token = "github_pat_" + "B" * 30
    eng = FakeEngine({"feedback_cfg": {"token": token}})

    async def limited(method, url, tok, payload=None):
        return httpx.Response(403, headers={"x-ratelimit-remaining": "0"}, text="API rate limit exceeded")

    monkeypatch.setattr(feedback, "_github_request", limited)
    res = asyncio.run(feedback.submit_feedback(eng, {"title": "限流", "description": "x"}))
    assert res["submitted"] is False and res["reason"] == "rate_limited"
    assert res["saved"] is True

    async def unauthorized(method, url, tok, payload=None):
        return httpx.Response(401, json={"message": "Bad credentials"})

    monkeypatch.setattr(feedback, "_github_request", unauthorized)
    with pytest.raises(ServiceError, match="无效"):
        asyncio.run(feedback.set_feedback_config(eng, token))


def test_feedback_config_masks_token_and_saves_when_network_unavailable(tmp_path, monkeypatch):
    _setup_feedback(tmp_path, monkeypatch)
    eng = FakeEngine()

    async def offline(method, url, tok, payload=None):
        raise httpx.ConnectError("network down")

    monkeypatch.setattr(feedback, "_github_request", offline)
    res = asyncio.run(feedback.set_feedback_config(eng, "ghp_" + "C" * 30))
    assert res["configured"] is True and res["verified"] is False
    assert res["token_hint"].endswith("CCCC")
    assert "ghp_" not in json.dumps(res)
    cfg = asyncio.run(feedback.feedback_config(eng))
    assert cfg["configured"] is True and cfg["source"] == "settings"


def test_update_check_rate_limit_keeps_previous_release_and_classifies(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "UPDATE_DIR", tmp_path / "update")
    monkeypatch.setattr(maintenance, "REPO", "yywyao/anime-115")
    monkeypatch.setattr(maintenance, "APP_VERSION", "4.2.0")
    (tmp_path / "update").mkdir(parents=True, exist_ok=True)
    (tmp_path / "update" / "check.json").write_text(json.dumps({
        "checked_at": int(time.time()) - 7200,
        "latest": "4.3.0",
        "release_name": "v4.3.0",
        "release_url": "https://github.com/yywyao/anime-115/releases/tag/v4.3.0",
    }), "utf-8")

    async def limited(url):
        raise ServiceError("GitHub API 限流（未登录时每小时 60 次），请稍后重试或配置 GitHub Token")

    monkeypatch.setattr(maintenance, "_github_json", limited)
    st = asyncio.run(maintenance.check_update(force=True))
    assert st["last_error_kind"] == "rate_limit"
    assert "限流" in st["last_error"]
    assert st["latest"] == "4.3.0" and st["has_update"] is True
    assert st["next_retry_at"] > int(time.time())
    # 非强制检查在失败重试窗口内不会再次请求 GitHub
    st2 = asyncio.run(maintenance.check_update(force=False))
    assert st2["last_error"] == st["last_error"]
    assert maintenance._classify_github_error("无法连接 GitHub（网络超时）") == "network"
    assert maintenance._classify_github_error("GitHub 返回 HTTP 502") == "server"


def test_update_script_supports_hash_incremental_mirror_and_same_version_skip():
    root = Path(__file__).resolve().parents[2]
    text = (root / "deploy" / "update.sh").read_text("utf-8")
    assert "sync_tree_hashes" in text and "sha256" in text
    assert "当前已是 v$TARGET" in text and "ANIME115_FORCE_UPDATE" in text
    assert "ANIME115_GITHUB_MIRROR" in text and "download_url" in text
    assert "跳过 web 镜像构建与重启" in text and "TOTAL_CHANGED" in text
    helper = (root / "deploy" / "update-helper.sh").read_text("utf-8")
    assert "last-auto-fail" in helper and "3600" in helper and "ANIME115_GITHUB_API_BASE" in helper
    timer = (root / "deploy" / "systemd" / "anime115-update-auto.timer").read_text("utf-8")
    assert "*:17:00" in timer


def test_compose_initializes_shared_state_permissions_for_uid_1000():
    root = Path(__file__).resolve().parents[2]
    compose = (root / "deploy" / "compose.example.yaml").read_text("utf-8")
    assert "init-state:" in compose and "chown -R 1000:1000 /data/state /data/collector" in compose
    assert "service_completed_successfully" in compose
    dockerfile = (root / "collector" / "Dockerfile").read_text("utf-8")
    assert "uid 1000" in dockerfile and "USER anime115" in dockerfile
    assert '"serve"' in dockerfile


def test_collector_recent_errors_ring(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIME115_COLLECTOR_DIR", str(tmp_path / "collector"))
    monkeypatch.setenv("ANIME115_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("ANIME115_COLLECTOR_DB", str(tmp_path / "collector" / "index.sqlite"))
    path = Path(__file__).resolve().parents[2] / "collector" / "collector_v3.py"
    spec = importlib.util.spec_from_file_location("collector_v3_p46", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    for i in range(25):
        mod.note_error(f"err-{i} token=secret123")
    rows = mod.recent_errors()
    assert len(rows) == 20 and "err-24" in rows[-1] and "err-0" not in rows[0]


def test_meta_missing_returns_pending_200_instead_of_404():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from anime115.service.router import build_router

    class FakeEngine:
        async def bgm_meta(self, bgm: int):
            raise ServiceError("元数据还没准备好")

    app = FastAPI()
    app.include_router(build_router(FakeEngine()), prefix="/api")
    r = TestClient(app).get("/api/meta/611077")
    assert r.status_code == 200
    assert r.json() == {"bgm": 611077, "pending": True}

def test_update_check_bypasses_generic_http_cache(monkeypatch):
    from anime115.service import maintenance

    calls = []
    class _Resp:
        status_code = 200
        headers = {}
        def json(self):
            return {"tag_name": "v4.4.1", "name": "anime115 v4.4.1", "body": "fix", "html_url": "https://example.invalid/r"}
    class _Hub:
        async def get(self, source, url, **kwargs):
            calls.append({"source": source, "url": url, **kwargs})
            return _Resp()
    monkeypatch.setattr(maintenance.net, "get_hub", lambda: _Hub())
    data = asyncio.run(maintenance._fetch_latest_release())
    assert data["latest"] == "4.4.1"
    assert calls and calls[0]["source"] == "github"
    assert calls[0].get("use_cache") is False
    assert "cache_ttl" not in calls[0]
