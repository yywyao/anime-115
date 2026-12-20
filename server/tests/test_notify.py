import asyncio

import pytest

from anime115.service import notify


def test_render_and_status_keep_secrets_private():
    cfg = {"enabled": True, "token": "123456:secret-token", "chat_id": "998877"}
    st = notify.status(cfg)
    assert st["configured"] is True
    assert st["enabled"] is True
    assert "token" not in st and "chat_id" not in st
    loaded = notify.load_config(cfg)
    assert loaded["configured"] is True
    text = notify.render("transfer_done", series="番剧<A>", episode=3, title="[组] 番剧 - 03.mp4", message="ok & done")
    assert "<b>[Anime115] 转存完成</b>" in text
    assert "系列：番剧&lt;A&gt;" in text
    assert "集数：第 3 集" in text
    assert "说明：ok &amp; done" in text


def test_dedupe_window_and_legacy_compatibility():
    now = 1_800_000_000
    ttl = notify.NOTIFY_SENT_TTL
    raw = [["fresh", now - 100], ["expired", now - ttl - 1], "legacy-key"]
    assert notify.is_sent(raw, "fresh", now)
    assert notify.is_sent(raw, "legacy-key", now)
    assert not notify.is_sent(raw, "expired", now)

    new = notify.mark_sent(raw, "fresh", now + 5)
    assert notify.is_sent(new, "fresh", now + 10)
    assert notify.is_sent(new, "legacy-key", now + 10)
    assert not notify.is_sent(new, "expired", now + 10)
    # 超过时间窗后允许再次发送
    assert not notify.is_sent(new, "fresh", now + 5 + ttl)

    many = [[f"k{i}", now] for i in range(260)]
    trimmed = notify.mark_sent(many, "latest", now)
    assert len(trimmed) == notify.NOTIFY_SENT_MAX
    assert trimmed[-1][0] == "latest"


def test_test_send_requires_config(monkeypatch):
    with pytest.raises(ValueError, match="请先配置并启用"):
        asyncio.run(notify.test_send({}))
    with pytest.raises(ValueError, match="请先配置并启用"):
        asyncio.run(notify.test_send({"enabled": False, "token": "t", "chat_id": "1"}))


def test_test_send_success_and_failure(monkeypatch):
    async def ok_send(_cfg, _text):
        return True, ""

    async def fail_send(_cfg, _text):
        return False, "HTTP 401"

    cfg = {"enabled": True, "token": "t", "chat_id": "1"}
    monkeypatch.setattr(notify, "send_telegram", ok_send)
    res = asyncio.run(notify.test_send(cfg))
    assert res == {"ok": True, "dry_run": False, "configured": True, "sent": True}

    monkeypatch.setattr(notify, "send_telegram", fail_send)
    res2 = asyncio.run(notify.test_send(cfg))
    assert res2["ok"] is False and res2["sent"] is False and res2["error"] == "HTTP 401"


def test_event_filters_and_quiet_hours():
    cfg = notify.load_config({
        "enabled": True, "token": "t", "chat_id": "1",
        "events": ["transfer_done", "cookie_invalid"],
        "quiet_start": "23:00", "quiet_end": "07:00",
    })
    assert cfg["events"] == ["transfer_done", "cookie_invalid"]
    # 用明确的本地时间构造边界，避免依赖具体测试机时区
    import time as _time
    base = _time.mktime((2026, 12, 20, 12, 0, 0, 0, 0, -1))
    assert notify.allow_event(cfg, "transfer_done", base) is True
    assert notify.allow_event(cfg, "subscribe", base) is False
    quiet = _time.mktime((2026, 12, 20, 23, 30, 0, 0, 0, -1))
    night = _time.mktime((2026, 12, 21, 3, 0, 0, 0, 0, -1))
    assert notify.allow_event(cfg, "transfer_done", quiet) is False
    assert notify.allow_event(cfg, "transfer_done", night) is False
    st = notify.status({"enabled": True, "token": "t", "chat_id": "1", "events": ["transfer_done"]})
    assert st["enabled_events"] == ["transfer_done"] and "token" not in st