import importlib.util
import sys
from pathlib import Path


def _load_collector(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIME115_COLLECTOR_DIR", str(tmp_path / "collector"))
    monkeypatch.setenv("ANIME115_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("ANIME115_COLLECTOR_DB", str(tmp_path / "collector" / "index.sqlite"))
    path = Path(__file__).resolve().parents[2] / "collector" / "collector_v3.py"
    spec = importlib.util.spec_from_file_location("collector_v2_rss_test", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_nonair_refresh_policy_prefers_user_scope_and_backs_off(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    now = 1_800_000_000
    recent = now - 3 * 86400
    old = now - 60 * 86400

    # 已导出但不在放送日历里的用户 scope 近期番：30 分钟低频刷新
    assert mod._nonair_refresh_policy(611077, {"last_pub_ts": recent}, {611077}, now) == (
        mod.RSS_USER_REFRESH,
        True,
    )
    # 其他近期有发布的非日历番：6 小时低频刷新，避免批量请求 Mikan
    assert mod._nonair_refresh_policy(2, {"last_pub_ts": recent}, {611077}, now) == (
        mod.RSS_RECENT_REFRESH,
        True,
    )
    # 老番/无发布记录：每周兜底
    assert mod._nonair_refresh_policy(611077, {"last_pub_ts": old}, {611077}, now) == (
        mod.WEEK_SECONDS,
        False,
    )
    assert mod._nonair_refresh_policy(3, {"last_pub_ts": 0}, {611077}, now) == (
        mod.WEEK_SECONDS,
        False,
    )


def test_airing_rss_due_keeps_polling_after_first_hit_and_backs_off(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    now = 1_800_000_000
    cycle = now - 3600

    # 已在当天命中过（found_at 非 0）不应导致整周期停刷
    w = {"last_rss_at": now - mod.POLL_BASE - 1, "attempts": 0, "found_at": now - 600}
    assert mod._rss_due(w, True, now) is True
    # 未到退避间隔时不重复请求
    w = {"last_rss_at": now - 60, "attempts": 0, "found_at": 0}
    assert mod._rss_due(w, True, now) is False
    # 多次未发现新集后指数退避到上限
    w = {"last_rss_at": now - mod.POLL_MAX - 1, "attempts": 3, "found_at": 0}
    assert mod._rss_due(w, True, now) is True
    w = {"last_rss_at": now - mod.POLL_MAX + 60, "attempts": 3, "found_at": 0}
    assert mod._rss_due(w, True, now) is False
    # 窗口外按周兜底
    assert mod._rss_due({"last_rss_at": now - 6 * 86400, "attempts": 0}, False, now) is False
    assert mod._rss_due({"last_rss_at": now - 7 * 86400, "attempts": 0}, False, now) is True
    assert cycle < now