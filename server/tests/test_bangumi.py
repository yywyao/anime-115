import asyncio
import json
import time

import httpx

from anime115 import net
from anime115.bangumi import BangumiError, BangumiService


class FakeEngine:
    def __init__(self):
        self.calls = []
        self.next = {"ok": True, "action": "subscribed", "message": "已按规则订阅（G / 1080p）"}

    def _read_meta_file(self, bgm):
        return None

    async def bangumi_follow(self, bgm):
        self.calls.append(("follow", bgm))
        return self.next

    async def bgm_set_subscription_state(self, bgm, action):
        self.calls.append((action, bgm))
        return {"ok": True, "count": 1, "ids": ["s1"]}

    async def remove_scope(self, bgm):
        self.calls.append(("remove_scope", bgm))


class Resp:
    def __init__(self, data):
        self.status_code = 200
        self._data = data

    def json(self):
        return self._data


def make_svc(tmp_path):
    eng = FakeEngine()
    svc = BangumiService(eng, path=tmp_path / "bangumi.json")
    return svc, eng


def test_oauth_env_takes_precedence_and_legacy_fallback(tmp_path, monkeypatch):
    svc, _ = make_svc(tmp_path)
    svc._data["oauth"] = {"client_id": "legacy-id", "client_secret": "legacy-secret", "redirect_uri": "https://legacy/cb"}
    assert svc.oauth_configured() is True
    assert svc.redirect_uri() == "https://legacy/cb"

    monkeypatch.setenv("ANIME115_BANGUMI_CLIENT_ID", "env-id")
    monkeypatch.setenv("ANIME115_BANGUMI_CLIENT_SECRET", "env-secret")
    monkeypatch.setenv("ANIME115_BANGUMI_REDIRECT_URI", "https://env/cb")
    assert svc.oauth_configured() is True
    assert svc.redirect_uri() == "https://env/cb"
    url = svc.build_authorize_url("st")
    assert "client_id=env-id" in url and "env-secret" not in url
    assert "https%3A%2F%2Fenv%2Fcb" in url

    monkeypatch.delenv("ANIME115_BANGUMI_CLIENT_ID")
    monkeypatch.delenv("ANIME115_BANGUMI_CLIENT_SECRET")
    monkeypatch.delenv("ANIME115_BANGUMI_REDIRECT_URI")
    svc._data["oauth"] = {"client_id": "", "client_secret": "", "redirect_uri": ""}
    assert svc.oauth_configured() is False


def test_snapshot_hides_oauth_app_fields(tmp_path, monkeypatch):
    svc, _ = make_svc(tmp_path)
    svc._data["oauth"] = {"client_id": "some-client-id-1234", "client_secret": "top-secret", "redirect_uri": "https://x/cb"}
    snap = svc.snapshot()
    assert snap["configured"] is True
    for forbidden in ("client_id_masked", "secret_set", "redirect_uri", "client_secret", "client_id"):
        assert forbidden not in snap
    assert "top-secret" not in json.dumps(snap)
    assert "pending_follow_items" in snap


def test_login_oauth_updates_token_and_persists(tmp_path, monkeypatch):
    svc, _ = make_svc(tmp_path)
    svc._data["account"] = {"user_id": 100001, "username": "测试用户", "local_user": "admin"}
    svc._data["token"] = {
        "access_token": "old-access", "refresh_token": "old-refresh",
        "expires_at": time.time() - 100, "needs_reauth": True, "reauth_reason": "刷新令牌失败（HTTP 401）",
    }
    svc._data["sync"]["last_error"] = "old error"

    async def fake_exchange(code):
        return {"access_token": "new-access", "refresh_token": "new-refresh", "expires_in": 604800, "user_id": 100001}

    async def fake_me(token):
        assert token == "new-access"
        return {"id": 100001, "username": "测试用户", "nickname": "测试用户"}

    monkeypatch.setattr(svc, "exchange_code", fake_exchange)
    monkeypatch.setattr(svc, "fetch_me_with", fake_me)
    res = asyncio.run(svc.finish_oauth("code-1", mode="login", local_user=None))
    assert res["mode"] == "login" and res["user_id"] == 100001
    assert svc._data["token"]["access_token"] == "new-access"
    assert svc._data["token"]["needs_reauth"] is False
    assert svc._data["sync"]["last_error"] == ""
    saved = json.loads((tmp_path / "bangumi.json").read_text("utf-8"))
    assert saved["token"]["access_token"] == "new-access"
    assert saved["token"]["needs_reauth"] is False

    # 登录的 Bangumi 账号与已绑定账号不一致时拒绝，且不改动现有令牌
    async def fake_me_other(token):
        return {"id": 123, "username": "other"}

    monkeypatch.setattr(svc, "fetch_me_with", fake_me_other)
    try:
        asyncio.run(svc.finish_oauth("code-2", mode="login", local_user=None))
    except Exception as exc:  # BangumiError
        assert "未绑定" in str(exc)
    else:
        raise AssertionError("应拒绝未绑定账号登录")
    assert svc._data["token"]["access_token"] == "new-access"


def test_pull_counts_rate_change(tmp_path, monkeypatch):
    svc, _ = make_svc(tmp_path)
    svc._data["account"] = {"user_id": 1, "username": "u"}
    svc._data["token"] = {"access_token": "a", "expires_at": time.time() + 3600}
    svc._data["sync"]["last_pull_at"] = "2026-01-01 00:00:00"
    svc._data["collections"] = {"100": {"type": 3, "rate": 0, "synced_type": 3, "synced_rate": 0, "title": "T"}}

    rows = [{"subject_id": 100, "type": 3, "rate": 8, "subject": {"name": "T"}, "updated_at": "2026-01-02"}]

    async def fake_api(method, path, *, json_body=None, params=None):
        return Resp({"data": rows, "total": len(rows)})

    monkeypatch.setattr(svc, "_api", fake_api)

    async def noop_auto(*a, **k):
        return None

    monkeypatch.setattr(svc, "_maybe_auto", noop_auto)
    res = asyncio.run(svc.pull())
    assert res["ok"] is True
    assert res["changed"] >= 1
    assert res["rate_changed"] == 1
    assert svc._data["collections"]["100"]["rate"] == 8

    # 首次拉取作为基线：不计入 changed
    svc2, _ = make_svc(tmp_path / "b")
    svc2._data["account"] = {"user_id": 1, "username": "u"}
    svc2._data["token"] = {"access_token": "a", "expires_at": time.time() + 3600}
    monkeypatch.setattr(svc2, "_api", fake_api)
    monkeypatch.setattr(svc2, "_maybe_auto", noop_auto)
    res2 = asyncio.run(svc2.pull())
    assert res2["first"] is True
    assert res2["changed"] == 0


def test_maybe_auto_messages_and_pending(tmp_path):
    svc, eng = make_svc(tmp_path)
    svc._data["settings"]["auto_mode"] = "auto_transfer"
    svc._data["collections"] = {"50": {"type": 5, "title": "弃番样例"}, "51": {"type": 4, "title": "搁置样例"}}

    r = asyncio.run(svc._maybe_auto(50, 5, 3, at=time.time(), trigger="local"))
    assert r and r["ok"] is True
    assert r["message"].count("（") == 1 and r["message"].count("）") == 1
    assert ("drop", 50) in eng.calls

    r2 = asyncio.run(svc._maybe_auto(51, 4, 3, at=time.time(), trigger="local"))
    assert r2 and r2["message"].count("（") <= 1

    # 元数据未就绪 -> pending_follow 落库且快照带出可见条目
    eng.next = {"ok": False, "action": "pending", "message": "元数据未就绪，已加入追番范围，稍后自动重试"}
    svc._data["collections"]["52"] = {"type": 3, "title": "新番样例"}
    r3 = asyncio.run(svc._maybe_auto(52, 3, 1, at=time.time(), trigger="local"))
    assert r3 and r3["pending"] is True
    snap = svc.snapshot()
    assert 52 in snap["pending_follow"]
    items = snap["pending_follow_items"]
    assert any(it["bgm"] == 52 and it["title"] == "新番样例" for it in items)

    # 规则未命中 -> actions_log 保留原因
    eng.next = {"ok": False, "action": "no_rule", "message": "没有启用的订阅规则，已跳过自动追番；请到「订阅规则」页配置并启用规则"}
    svc._data["collections"]["53"] = {"type": 3, "title": "无规则样例"}
    r4 = asyncio.run(svc._maybe_auto(53, 3, 1, at=time.time(), trigger="local"))
    assert r4 and r4["ok"] is False and "订阅规则" in r4["message"]
    log = svc.snapshot()["actions_log"][0]
    assert "订阅规则" in log["message"]


def test_update_settings_validation(tmp_path):
    svc, _ = make_svc(tmp_path)
    out = svc.update_settings({"auto_mode": "scheduled", "auto_since": "2026-12-20 08:00", "actions": {"doing": "subscribe"}})
    assert out["auto_mode"] == "scheduled"
    assert out["actions"]["doing"] == "subscribe"
    assert svc.snapshot()["settings"]["auto_mode"] == "scheduled"
    try:
        svc.update_settings({"auto_mode": "bad"})
    except Exception as exc:
        assert "自动模式" in str(exc)
    else:
        raise AssertionError("应拒绝非法模式")

def test_pull_uses_api_limit_50_and_clears_error(tmp_path, monkeypatch):
    svc, _ = make_svc(tmp_path)
    svc._data["account"] = {"user_id": 1, "username": "tester"}
    svc._data["token"] = {"access_token": "a", "expires_at": time.time() + 3600}
    svc._data["sync"]["last_error"] = "HTTP 400"
    calls = []

    async def fake_api(method, path, *, json_body=None, params=None):
        calls.append((method, path, dict(params or {})))
        return Resp({"data": [{"subject_id": 101, "type": 3, "rate": 0, "subject": {"name": "T"}}], "total": 1})

    monkeypatch.setattr(svc, "_api", fake_api)

    async def noop_auto(*a, **k):
        return None

    monkeypatch.setattr(svc, "_maybe_auto", noop_auto)
    res = asyncio.run(svc.pull())
    assert res["ok"] is True and res["pulled"] == 1
    assert calls and calls[0][2]["limit"] == 50
    assert svc._data["sync"]["last_error"] == ""
    assert svc._data["sync"]["last_pull_at"]


def test_pull_paginates_with_limit_50(tmp_path, monkeypatch):
    svc, _ = make_svc(tmp_path)
    svc._data["account"] = {"user_id": 1, "username": "tester"}
    svc._data["token"] = {"access_token": "a", "expires_at": time.time() + 3600}
    seen = []

    async def fake_api(method, path, *, json_body=None, params=None):
        offset = int((params or {}).get("offset", 0))
        limit = int((params or {}).get("limit", 0))
        seen.append((offset, limit))
        assert limit <= 50, "Bangumi API limit 最大 50"
        rows = [
            {"subject_id": 1000 + i, "type": 3, "rate": 0, "subject": {"name": f"T{i}"}}
            for i in range(offset, min(offset + limit, 60))
        ]
        return Resp({"data": rows, "total": 60})

    monkeypatch.setattr(svc, "_api", fake_api)

    async def noop_auto(*a, **k):
        return None

    monkeypatch.setattr(svc, "_maybe_auto", noop_auto)
    res = asyncio.run(svc.pull())
    assert res["ok"] is True and res["pulled"] == 60
    assert seen == [(0, 50), (50, 50)]


def test_bangumi_api_requests_bypass_shared_cache(tmp_path):
    svc, _ = make_svc(tmp_path)
    svc._data["token"] = {"access_token": "a", "expires_at": time.time() + 2 * 86400}
    calls = []

    class FakeClient:
        async def request(self, method, url, **kwargs):
            calls.append(("request", method, url, kwargs))
            return Resp({"ok": True})

        async def get(self, url, **kwargs):
            calls.append(("get", "GET", url, kwargs))
            return Resp({"id": 1, "username": "tester"})

    svc._client = lambda: FakeClient()
    asyncio.run(svc._api("GET", "/v0/me"))
    asyncio.run(svc.fetch_me_with("token"))
    assert calls[0][0] == "request" and calls[0][3].get("use_cache") is False
    assert calls[1][0] == "get" and calls[1][3].get("use_cache") is False


def test_pull_400_keeps_local_collections_and_error(tmp_path, monkeypatch):
    svc, _ = make_svc(tmp_path)
    svc._data["account"] = {"user_id": 1, "username": "tester"}
    svc._data["token"] = {"access_token": "a", "expires_at": time.time() + 3600}
    svc._data["collections"] = {"100": {"type": 3, "title": "保留"}}

    class BadResp:
        status_code = 400

        def json(self):
            return {"title": "InvalidRequest", "description": "limit must be <= 50"}

    async def fake_api(method, path, *, json_body=None, params=None):
        return BadResp()

    monkeypatch.setattr(svc, "_api", fake_api)
    res = asyncio.run(svc.pull())
    assert res["ok"] is False and "HTTP 400" in res["message"]
    assert "HTTP 400" in svc._data["sync"]["last_error"]
    assert svc._data["collections"]["100"]["title"] == "保留"

def test_uncollect_does_not_enqueue_type_zero_outbox(tmp_path, monkeypatch):
    svc, _ = make_svc(tmp_path)
    svc._data["account"] = {"user_id": 1, "username": "tester"}
    svc._data["token"] = {"access_token": "a", "expires_at": time.time() + 2 * 86400}
    svc._data["collections"] = {"654294": {"type": 3, "rate": 0, "title": "T"}}
    calls = []

    async def fail_api(*a, **k):
        calls.append((a, k))
        raise AssertionError("取消收藏不应调用 Bangumi API")

    monkeypatch.setattr(svc, "_api", fail_api)
    res = asyncio.run(svc.set_collection(654294, type=0))
    assert res["item"] is None
    assert "654294" not in svc._data["collections"]
    assert "654294" not in svc._data["outbox"]
    assert "654294" in svc._data["uncollect_pending"]
    assert res["push_error"] and "不支持取消" in res["push_error"]
    assert calls == []


def test_legacy_type_zero_outbox_is_sanitized_without_network(tmp_path, monkeypatch):
    svc, _ = make_svc(tmp_path)
    svc._data["account"] = {"user_id": 1, "username": "tester"}
    svc._data["token"] = {"access_token": "a", "expires_at": time.time() + 2 * 86400}
    svc._data["outbox"] = {"654294": {"type": 0, "rate": 0, "since": 1}}
    svc._data["sync"]["last_error"] = (
        "HTTP 400：JSON Error Unmarshal type error: expected=collection.SubjectCollection, got=0, field=, offset=0"
    )
    calls = []

    async def fail_api(*a, **k):
        calls.append((a, k))
        raise AssertionError("无效 outbox 不应调用 Bangumi API")

    monkeypatch.setattr(svc, "_api", fail_api)
    ok, total = asyncio.run(svc.sync_outbox())
    assert (ok, total) == (0, 0)
    assert svc._data["outbox"] == {}
    assert "654294" in svc._data["uncollect_pending"]
    assert svc._data["sync"]["last_error"] == ""
    assert calls == []


def test_pull_respects_local_uncollect_pending(tmp_path, monkeypatch):
    svc, _ = make_svc(tmp_path)
    svc._data["account"] = {"user_id": 1, "username": "tester"}
    svc._data["token"] = {"access_token": "a", "expires_at": time.time() + 2 * 86400}
    svc._data["uncollect_pending"] = {"100": {"since": 1, "reason": "Bangumi API 不支持取消条目收藏"}}
    batches = [
        [{"subject_id": 100, "type": 3, "rate": 0, "subject": {"name": "T100"}},
         {"subject_id": 200, "type": 2, "rate": 8, "subject": {"name": "T200"}}],
        [{"subject_id": 200, "type": 2, "rate": 8, "subject": {"name": "T200"}}],
    ]

    async def fake_api(method, path, *, json_body=None, params=None):
        return Resp({"data": batches[0], "total": len(batches[0])})

    monkeypatch.setattr(svc, "_api", fake_api)

    async def noop_auto(*a, **k):
        return None

    monkeypatch.setattr(svc, "_maybe_auto", noop_auto)
    res = asyncio.run(svc.pull())
    assert res["ok"] is True
    assert "100" not in svc._data["collections"]
    assert "100" in svc._data["uncollect_pending"]
    assert svc._data["collections"]["200"]["type"] == 2

    async def fake_api_after(method, path, *, json_body=None, params=None):
        return Resp({"data": batches[1], "total": len(batches[1])})

    monkeypatch.setattr(svc, "_api", fake_api_after)
    res2 = asyncio.run(svc.pull())
    assert res2["ok"] is True
    assert "100" not in svc._data["uncollect_pending"]


def test_pull_failure_uses_exponential_backoff_and_success_resets(tmp_path, monkeypatch):
    svc, _ = make_svc(tmp_path)
    svc._data["account"] = {"user_id": 1, "username": "tester"}
    svc._data["token"] = {"access_token": "a", "expires_at": time.time() + 2 * 86400}

    async def fail_api(*a, **k):
        raise BangumiError("连接 Bangumi 失败：ReadTimeout")

    async def ok_api(*a, **k):
        return Resp({"data": [], "total": 0})

    async def scenario():
        monkeypatch.setattr(svc, "_api", fail_api)
        r1 = await svc.pull()
        assert r1["ok"] is False and 50 <= r1["retry_in"] <= 70
        assert svc._pull_failures == 1 and svc._next_pull_at > time.time() + 40
        r2 = await svc.pull()
        assert r2["ok"] is False and 100 <= r2["retry_in"] <= 150
        assert svc._pull_failures == 2
        r3 = await svc.pull()
        assert r3["ok"] is False and 200 <= r3["retry_in"] <= 320
        assert svc._pull_failures == 3

        monkeypatch.setattr(svc, "_api", ok_api)
        r4 = await svc.pull()
        assert r4["ok"] is True
        assert svc._pull_failures == 0 and svc._next_pull_at == 0.0

    asyncio.run(scenario())


def test_sync_outbox_singleflight_avoids_duplicate_push(tmp_path, monkeypatch):
    svc, _ = make_svc(tmp_path)
    svc._data["account"] = {"user_id": 1, "username": "tester"}
    svc._data["token"] = {"access_token": "a", "expires_at": time.time() + 2 * 86400}
    svc._data["outbox"] = {
        "1": {"type": 3, "rate": 0, "since": 1},
        "2": {"type": 3, "rate": 0, "since": 1},
    }
    calls = []

    async def fake_push(bgm):
        calls.append(bgm)
        await asyncio.sleep(0.03)
        svc._data["outbox"].pop(str(bgm), None)
        return True, None

    monkeypatch.setattr(svc, "_push_one", fake_push)

    async def scenario():
        results = await asyncio.gather(svc.sync_outbox(), svc.sync_outbox())
        assert sorted(calls) == [1, 2]
        assert sum(ok for ok, _total in results) == 2

    asyncio.run(scenario())


def test_api_error_preserves_underlying_timeout_detail(tmp_path, monkeypatch):
    svc, _ = make_svc(tmp_path)
    svc._data["token"] = {"access_token": "a", "expires_at": time.time() + 2 * 86400}

    class BadClient:
        async def request(self, *args, **kwargs):
            try:
                raise httpx.ReadTimeout("slow")
            except httpx.ReadTimeout as cause:
                raise net.UpstreamError("bangumi 连接失败：ReadTimeout", source="bangumi") from cause

    monkeypatch.setattr(svc, "_client", lambda: BadClient())

    async def scenario():
        try:
            await svc._api("GET", "/v0/me")
        except BangumiError as exc:
            assert "ReadTimeout" in str(exc)
        else:
            raise AssertionError("应抛出 BangumiError")

    asyncio.run(scenario())
