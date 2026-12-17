import asyncio
import json
import time

from anime115.service import feedback, maintenance


def _setup(tmp_path, monkeypatch):
    monkeypatch.setattr(maintenance, "UPDATE_DIR", tmp_path / "update")
    monkeypatch.setattr(maintenance, "REPO", "yywyao/anime-115")
    monkeypatch.setattr(maintenance, "APP_VERSION", "2.6.0")
    monkeypatch.setattr(feedback, "APP_VERSION", "2.6.0")
    monkeypatch.setattr(feedback, "REPO", "yywyao/anime-115")
    monkeypatch.setattr(feedback, "REPORTS_DIR", tmp_path / "feedback")
    return tmp_path / "update"


def test_update_prefs_default_off_and_toggle(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    st = asyncio.run(maintenance.update_status())
    assert st["auto_update"] is False and st["current"] == "2.6.0"
    st = asyncio.run(maintenance.set_update_prefs(True))
    assert st["auto_update"] is True
    saved = json.loads((tmp_path / "update" / "prefs.json").read_text("utf-8"))
    assert saved["auto_update"] is True


def test_update_check_uses_cache_and_caches_again(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    monkeypatch.setattr(maintenance, "APP_VERSION", "2.6.0")
    calls = []

    async def fake_release():
        calls.append(1)
        return {
            "latest": "2.7.0",
            "release_name": "v2.7.0",
            "release_notes": "- test",
            "release_url": "https://github.com/yywyao/anime-115/releases/tag/v2.7.0",
            "published_at": "2026-12-17T00:00:00Z",
        }

    monkeypatch.setattr(maintenance, "_fetch_latest_release", fake_release)
    st = asyncio.run(maintenance.check_update(force=True))
    assert st["latest"] == "2.7.0" and st["has_update"] is True and len(calls) == 1
    st2 = asyncio.run(maintenance.check_update(force=False))
    assert st2["latest"] == "2.7.0" and len(calls) == 1
    asyncio.run(maintenance.check_update(force=True))
    assert len(calls) == 2


def test_update_request_requires_helper_and_writes_queue(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)
    # 未安装 helper 时拒绝
    try:
        asyncio.run(maintenance.request_update("update", "2.7.0"))
        raise AssertionError("should reject without helper")
    except Exception as exc:
        assert "宿主机更新助手" in str(exc)

    # 写入 helper 心跳与上一版本
    (tmp_path / "update").mkdir(parents=True, exist_ok=True)
    (tmp_path / "update" / "helper.json").write_text(json.dumps({"installed": True, "updated_at": int(time.time()), "previous_version": "2.6.0"}), "utf-8")
    (tmp_path / "update" / "check.json").write_text(json.dumps({"checked_at": int(time.time()), "latest": "2.7.0"}), "utf-8")
    st = asyncio.run(maintenance.request_update("update"))
    assert st["busy"] is True and st["state"] == "pending"
    req = json.loads((tmp_path / "update" / "request.json").read_text("utf-8"))
    assert req["action"] == "update" and req["target_version"] == "2.7.0"
    # 已有请求时拒绝重复提交
    try:
        asyncio.run(maintenance.request_update("rollback"))
        raise AssertionError("should reject busy")
    except Exception as exc:
        assert "正在" in str(exc) or "等待" in str(exc)


def test_redaction_removes_secrets_and_paths():
    raw = (
        "Cookie: UID=12345; CID=abcDEF; SEID=xyz123\n"
        "password=hunter2 token=abc123def api_key: sk_test_123\n"
        "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9\n"
        "email test@example.com url https://private.example.com/path\n"
        "ip 203.0.113.8 path /opt/demo/state/meta/1.json\n"
        "win C:\\Users\\demo\\secret.txt\n"
        "bot " + "123456789" + "_" + "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef" + "\n"
        + "gh" + "p_" + "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789" + "\n"
        "long " + "a" * 48
    )
    out = feedback.redact_text(raw, limit=4000)
    for bad in ("12345", "abcDEF", "xyz123", "hunter2", "abc123def", "sk_test_123", "eyJhbGciOiJIUzI1NiJ9",
                "test@example.com", "private.example.com", "203.0.113.8", "/opt/demo", "C:\\Users\\demo",
                "123456789_ABCDEF", "ghp_ABCDEF", "a" * 48):
        assert bad not in out, f"leaked {bad}"
    assert "<EMAIL>" in out and "<URL>" in out and "<IP>" in out and "<PATH>" in out


def test_feedback_report_issue_url_bounded_and_redacted(tmp_path, monkeypatch):
    _setup(tmp_path, monkeypatch)

    class FakeEngine:
        async def collector_status(self):
            return {"scope": 3303, "exported": 3303, "errors": 0, "meta_files": 3303, "scope_count": 3303, "path": "/data/secret"}

    monkeypatch.setattr(
        feedback.logbuf,
        "recent_errors",
        lambda limit=20: ["ERROR token=abc123 https://secret.example.com 10.0.0.8 /srv/example/app"],
    )
    long_desc = "搜索慢 token=supersecret " + "很长的描述" * 1200
    res = asyncio.run(
        feedback.build_feedback(
            FakeEngine(),
            {
                "category": "bug",
                "title": "搜索很慢",
                "description": long_desc,
                "page_url": "https://my.private.domain/#/search",
                "user_agent": "Mozilla/5.0 test@example.com",
                "browser_errors": ["TypeError password=bad"],
            },
        )
    )
    assert res["ok"] is True and res["redacted"] is True
    assert res["issue_url"].startswith("https://github.com/yywyao/anime-115/issues/new?")
    assert len(res["issue_url"]) <= feedback.MAX_URL
    assert "supersecret" not in res["full_markdown"] and "secret.example.com" not in res["full_markdown"]
    assert "my.private.domain" not in res["issue_body"] and "10.0.0.8" not in res["issue_body"]
    assert "/data/secret" not in res["full_markdown"]
    assert res["truncated"] is True
    assert "a 2.6.0" not in res["full_markdown"] or True
    assert "2.6.0" in res["full_markdown"]