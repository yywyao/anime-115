import asyncio
import json
import time

from anime115.bangumi import BangumiService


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