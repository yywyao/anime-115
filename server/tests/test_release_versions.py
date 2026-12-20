"""字幕版本识别、订阅筛选与版本感知去重。"""
import asyncio
from functools import wraps

from anime115.runtime import Ctx, Settings
from anime115.service import engine as engine_mod
from anime115.service import release_versions as rv
from anime115.service.organizer import OrganizeRetry
from anime115.store import FileKV


def run_async(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return run


def make_engine(tmp_path):
    eng = engine_mod.Engine(Ctx(FileKV(tmp_path / "kv.json"), Settings()))
    eng.panel_cache = "alist"
    eng.META_DIR = tmp_path / "meta"
    eng.RELEASES_DIR = tmp_path / "releases"
    eng.META_DIR.mkdir()
    eng.RELEASES_DIR.mkdir()
    return eng


def item(ep, tag):
    return {
        "title": f"[雪飘工作室] 深空列车 - {ep:02d} [1080p] [{tag}]",
        "group": "雪飘工作室",
        "resolution": "1080p",
        "episode": ep,
        "season": 1,
        "subtitle_tags": [tag],
        "subtitle": "CHS,JP" if tag == "简日" else "CHT,JP",
        "torrent": f"https://fixture.invalid/{tag}/{ep}.torrent",
    }


def test_release_versions_classify_match_and_label():
    assert rv.normalize_tags(["繁日", "简日", "非法", "简日"]) == ["简日", "繁日"]
    assert rv.tags_from_title("[G] 深空列车 - 01 [1080p][简繁日外挂][ASS]") == ["简繁日", "双语", "ASS"]
    assert rv.version_key(["简日"], "ASS") == "简日+ASS"
    assert rv.item_matches({"title": "x", "subtitle_tags": ["简日", "双语", "ASS"]}, subtitle_tags=["简日"])
    assert rv.item_matches({"title": "x", "subtitle_tags": ["简日", "双语", "ASS"]}, subtitle_tags=["简日"], subtitle_effect="ASS")
    assert not rv.item_matches({"title": "x", "subtitle_tags": ["繁日", "双语"]}, subtitle_tags=["简日"])
    assert rv.item_matches({"title": "x", "subtitle": "CHT,JP"}, subtitle_tags=["繁日"])
    assert rv.label(["简日"], "ASS") == "简日+ASS"
    assert rv.label([]) == "全部版本"


@run_async
async def test_candidates_only_return_selected_version_and_keep_other_version_deduped(tmp_path):
    eng = make_engine(tmp_path)
    items = [item(1, "简日"), item(1, "繁日"), item(2, "简日"), item(2, "繁中")]
    got = await eng._subscription_candidates(
        items, series="深空列车", season=1, group="雪飘工作室", resolution="1080p",
        sid=None, limit=3, subtitle_tags=["简日"],
    )
    assert [x["subtitle_tags"][0] for x in got] == ["简日", "简日"]
    # 简日第 1 集已转存：简日第 1 集应去重，繁日同集不应被简日订阅混入，繁日订阅自身可下。
    await eng.kv.set("history", [{
        "series": "深空列车", "season": 1, "title": items[0]["title"], "key": eng._key(items[0]["title"]),
        "version_key": "简日", "subtitle_tags": ["简日"], "state": "done",
    }])
    got_jp = await eng._subscription_candidates(
        items, series="深空列车", season=1, group="雪飘工作室", resolution="1080p",
        sid=None, limit=3, subtitle_tags=["简日"],
    )
    assert [x["episode"] for x in got_jp] == [2]
    got_tcn = await eng._subscription_candidates(
        items, series="深空列车", season=1, group="雪飘工作室", resolution="1080p",
        sid=None, limit=3, subtitle_tags=["繁日"],
    )
    assert [x["episode"] for x in got_tcn] == [1]
    # 无版本过滤的旧订阅保持旧行为：第 1 集已被任一版本下过，仍跳过。
    got_old = await eng._subscription_candidates(
        items, series="深空列车", season=1, group="雪飘工作室", resolution="1080p",
        sid=None, limit=3,
    )
    assert [x["episode"] for x in got_old] == [2, 2]


@run_async
async def test_subscribe_creates_independent_version_records_and_updates(tmp_path):
    eng = make_engine(tmp_path)
    calls = []

    async def fake_submit(**kw):
        calls.append(kw)
        return {"ok": True, "submitted": 1, "failed": 0, "uncertain": 0,
                "results": [{"ok": True, "title": "x"}]}

    eng.submit = fake_submit
    url = "https://mikanani.me/RSS/Bangumi?bangumiId=42"
    r1 = await eng.subscribe(rss_url=url, title="深空列车", group="雪飘工作室", resolution="1080p",
                             limit=1, subtitle_tags=["简日"])
    r2 = await eng.subscribe(rss_url=url, title="深空列车", group="雪飘工作室", resolution="1080p",
                             limit=1, subtitle_tags=["繁日"])
    assert r1["created"] and r2["created"]
    assert r1["subscription"]["id"] != r2["subscription"]["id"]
    assert r1["subscription"]["subtitle_tags"] == ["简日"]
    assert r2["subscription"]["subtitle_tags"] == ["繁日"]
    assert calls[-1]["subtitle_tags"] == ["繁日"]
    # 无版本过滤仍与版本过滤并存
    r3 = await eng.subscribe(rss_url=url, title="深空列车", group="雪飘工作室", resolution="1080p", limit=1)
    assert r3["created"] and r3["subscription"]["subtitle_tags"] == []
    assert len(await eng.kv.get("subscriptions")) == 3
    updated = await eng.update_subscription(r2["subscription"]["id"], subtitle_tags=["简中"], subtitle_effect="ASS")
    assert updated["subscription"]["subtitle_tags"] == ["简中"]
    assert updated["subscription"]["subtitle_effect"] == "ASS"
    # 旧订阅（无 subtitle_tags 字段）保持兼容：按全部版本处理，不被强制改写。
    subs = await eng.kv.get("subscriptions")
    subs[2].pop("subtitle_tags", None)
    subs[2].pop("subtitle_effect", None)
    await eng.kv.set("subscriptions", subs)
    old = await eng.subscription(subs[2]["id"])
    assert rv.version_key(old.get("subtitle_tags") or [], old.get("subtitle_effect") or "") == ""


@run_async
async def test_suggest_and_check_subscription_inherit_version_filter(tmp_path):
    eng = make_engine(tmp_path)
    items = [item(1, "繁日"), item(1, "简日")]

    async def fake_rules():
        return [{"id": "r1", "name": "简日 1080p", "enabled": True, "groups": ["雪飘工作室"],
                 "resolutions": ["1080p"], "subtitle_tags": ["简日"], "limit_mode": "new"}]

    async def fake_rel(bgm):
        return {"items": items}

    eng.get_rules = fake_rules
    eng.releases = fake_rel
    eng._load_index = lambda: {}
    sug = await eng.suggest(7)
    assert sug["subtitle_tags"] == ["简日"] and sug["group"] == "雪飘工作室"

    sid = "sub-version-check"
    await eng.kv.set("subscriptions", [{
        "id": sid, "title": "深空列车", "series": "深空列车", "season": 1,
        "rss_url": "https://mikanani.me/RSS/Bangumi?bangumiId=42", "enabled": True,
        "group": "雪飘工作室", "resolution": "1080p", "subtitle_tags": ["简日"],
        "subtitle_effect": "", "limit": 2, "bgm": None,
    }])
    captured = []

    async def fake_fetch(url):
        return [dict(x) for x in items]

    async def fake_submit(targets, **kw):
        captured.extend(x["title"] for x in targets)
        return {"ok": True, "submitted": len(targets), "failed": 0, "uncertain": 0, "duplicates": 0,
                "results": [{"ok": True, "title": x["title"]} for x in targets]}

    eng.fetch_rss = fake_fetch
    eng._submit_targets = fake_submit
    res = await eng.check_subscription(sid)
    assert res["ok"] and res["submitted"] == 1
    assert captured and all("简日" in t for t in captured) and not any("繁日" in t for t in captured)


@run_async
async def test_poll_waits_for_alist_directory_visibility_before_marking_done(tmp_path, monkeypatch):
    eng = make_engine(tmp_path)
    folder = "/115/anime/深空列车"
    await eng.kv.set("pending", [{
        "tid": "t1", "series": "深空列车", "season": 1, "title": "[G] 深空列车 - 01 [1080p].mkv",
        "folder": folder, "before_names": [], "state": "downloading", "panel": "alist",
    }])

    class DelayedPanel:
        calls = 0

        async def fs_list(self, path, *, refresh=True):
            DelayedPanel.calls += 1
            return [] if DelayedPanel.calls == 1 else [{"name": "raw.mkv", "is_dir": False}]

        async def task_info(self, tid):
            return {"state": 2, "progress": 100}

    panel = DelayedPanel()

    async def fake_active():
        return panel

    async def fake_active_name():
        return "alist"

    organize_calls = 0

    async def fake_organize(entry, alist):
        nonlocal organize_calls
        organize_calls += 1
        if organize_calls == 1:
            raise OrganizeRetry("等待网盘目录内容刷新")
        return ["[G] 深空列车 - S01E01 [CHS-JP] [1080p].mkv"]

    monkeypatch.setattr(eng, "active", fake_active)
    monkeypatch.setattr(eng, "active_name", fake_active_name)
    monkeypatch.setattr(eng, "organize", fake_organize)
    await eng.poll_once()
    pending = await eng.kv.get("pending")
    assert len(pending) == 1 and pending[0]["state"] == "organizing"
    assert await eng.kv.get("history") is None
    pending[0]["rename_wait_until"] = 0
    await eng.kv.set("pending", pending)
    await eng.poll_once()
    pending = await eng.kv.get("pending")
    assert len(pending) == 1 and pending[0]["state"] == "organizing"
    assert pending[0]["rename_attempts"] == 2
    assert await eng.kv.get("history") is None
    pending[0]["rename_wait_until"] = 0
    await eng.kv.set("pending", pending)
    await eng.poll_once()
    history = await eng.kv.get("history") or []
    assert len(history) == 1 and history[0]["state"] == "done"
    assert history[0]["renamed"] == ["[G] 深空列车 - S01E01 [CHS-JP] [1080p].mkv"]
    assert "rename_attempts" not in history[0]