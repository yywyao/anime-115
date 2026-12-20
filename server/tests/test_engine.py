import asyncio
import json
import logging
import time

import pytest

from anime115 import urlguard
from anime115.runtime import Ctx, Settings
from anime115.store import FileKV
from anime115.service import engine as engine_mod
from anime115.service.engine import Engine
from anime115.service.organizer import OrganizeRetry


def make_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_mod, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(engine_mod, "POSTER_CACHE", tmp_path / "posters")
    kv = FileKV(tmp_path / "kv.json")
    ctx = Ctx(kv, Settings(transfer_limit=2), logging.getLogger("test.engine"))
    eng = Engine(ctx)
    eng.META_DIR = tmp_path / "meta"
    eng.RELEASES_DIR = tmp_path / "releases"
    eng.SCOPE_FILE = tmp_path / "scope.json"
    eng.TMDB_FILE = tmp_path / "tmdb_key"
    eng.GROUP_RANK_FILE = tmp_path / "group_rank.json"
    return eng


def test_bgm_pause_skips_ended_and_resume_clears(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)

    async def run():
        await eng.kv.set(
            "subscriptions",
            [
                {"id": "a", "bgm": 7, "enabled": True, "ended": False, "series": "A"},
                {"id": "b", "bgm": 7, "enabled": False, "ended": True, "closed_by": "bangumi", "series": "B"},
            ],
        )
        r = await eng.bgm_set_subscription_state(7, "pause")
        assert r["count"] == 1 and r["ids"] == ["a"]
        subs = await eng.kv.get("subscriptions")
        a = next(s for s in subs if s["id"] == "a")
        b = next(s for s in subs if s["id"] == "b")
        assert a["enabled"] is False and a["paused_by"] == "bangumi"
        assert "paused_by" not in b  # 已结束订阅不叠 pause 标记
        assert "ended" in b and b["ended"] is True
        assert "closed_by" in b and b["closed_by"] == "bangumi"

        r2 = await eng.bgm_set_subscription_state(7, "resume")
        assert r2["count"] == 2
        subs = await eng.kv.get("subscriptions")
        for s in subs:
            assert s["enabled"] is True and s.get("ended") is False
            for k in ("ended_at", "paused_by", "paused_at", "closed_by", "closed_at", "dropped"):
                assert k not in s

    asyncio.run(run())


def test_concurrent_subscribe_does_not_block_each_other(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(engine_mod.urlguard, "validate_url", lambda url, resolve=True: "mikanani.me")

    async def fake_submit(**kwargs):
        if "慢" in kwargs["title"]:
            await asyncio.sleep(1.0)
        else:
            await asyncio.sleep(0.02)
        return {"ok": True, "series": kwargs["title"], "folder": "anime/" + kwargs["title"], "results": [{"ok": True, "title": "e1", "tid": "t1"}]}

    monkeypatch.setattr(eng, "submit", fake_submit)

    async def run():
        t0 = time.monotonic()
        slow = asyncio.create_task(eng.subscribe(rss_url="https://mikanani.me/RSS/1.xml", title="慢番"))
        await asyncio.sleep(0.03)
        t_fast = time.monotonic()
        fast = await eng.subscribe(rss_url="https://mikanani.me/RSS/2.xml", title="快番")
        fast_cost = time.monotonic() - t_fast
        slow_res = await slow
        total = time.monotonic() - t0
        assert fast["ok"] is True and slow_res["ok"] is True
        assert fast_cost < 0.5, f"快订阅被慢订阅阻塞了 {fast_cost:.2f}s"
        assert total >= 1.0
        subs = await eng.kv.get("subscriptions")
        assert {s["series"] for s in subs} == {"慢番", "快番"}
        for s in subs:
            assert s["total"] == 1
        assert fast["subscription"]["total"] == 1
        assert slow_res["subscription"]["total"] == 1

    asyncio.run(run())


def test_check_subscription_does_not_hold_subs_lock_during_network(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)

    async def run():
        await eng.kv.set(
            "subscriptions",
            [{"id": "s1", "series": "S", "rss_url": "https://mikanani.me/RSS/1.xml", "enabled": True, "limit": 2, "total": 0}],
        )
        gate = asyncio.Event()
        entered = asyncio.Event()

        async def fake_fetch(url):
            entered.set()
            await gate.wait()
            return []

        monkeypatch.setattr(eng, "fetch_rss", fake_fetch)
        task = asyncio.create_task(eng.check_subscription("s1"))
        await entered.wait()
        # 网络进行中，订阅锁必须可立即获取
        await asyncio.wait_for(eng._subs_lock.acquire(), timeout=0.2)
        eng._subs_lock.release()
        # 期间另一个订阅写入不会被覆盖
        subs = await eng.kv.get("subscriptions")
        subs.append({"id": "s2", "series": "S2", "rss_url": "https://mikanani.me/RSS/2.xml", "enabled": True})
        await eng.kv.set("subscriptions", subs)
        gate.set()
        res = await task
        assert res["ok"] is True and res["checked"] == 1
        after = await eng.kv.get("subscriptions")
        assert {s["id"] for s in after} == {"s1", "s2"}
        assert next(s for s in after if s["id"] == "s1")["last_check"]

    asyncio.run(run())


def test_analyze_rss_reuses_disk_cache(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(engine_mod.urlguard, "validate_url", lambda url, resolve=True: "mikanani.me")
    import hashlib

    url = "https://mikanani.me/RSS/cached.xml"
    cache = tmp_path / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    content = b"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0"><channel><title>[TestGroup] \xe8\x91\xac\xe9\x80\x81\xe7\x9a\x84\xe8\x8a\x99\xe8\x8e\x89\xe8\x8e\xb2 \xe7\xac\xac\xe4\xb8\x80\xe5\xad\xa3</title>
<item><title>[TestGroup] \xe8\x91\xac\xe9\x80\x81\xe7\x9a\x84\xe8\x8a\x99\xe8\x8e\x89\xe8\x8e\xb2 \xe7\xac\xac\xe4\xb8\x80\xe5\xad\xa3 - 01 [1080p]</title></item>
</channel></rss>"""
    (cache / f"rss-{hashlib.sha1(url.encode()).hexdigest()}.xml").write_bytes(content)

    async def run():
        t0 = time.monotonic()
        data = await eng.analyze_rss(url)
        cost = time.monotonic() - t0
        assert data["ready"] is True and data["cached"] is True
        assert data["season"] == 1
        assert data["group_name"] == "TestGroup"
        assert cost < 0.3, f"缓存解析耗时 {cost:.3f}s"

    asyncio.run(run())


def test_analyze_rss_async_pending_then_ready(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(engine_mod.urlguard, "validate_url", lambda url, resolve=True: "mikanani.me")
    url = "https://mikanani.me/RSS/slow.xml"

    async def slow_download(u, path):
        await asyncio.sleep(1.5)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("<rss><channel><title>Slow Show</title></channel></rss>", "utf-8")

    monkeypatch.setattr(eng, "_download_rss", slow_download)

    async def run():
        t0 = time.monotonic()
        first = await eng.analyze_rss(url)
        cost = time.monotonic() - t0
        assert first["pending"] is True and first["ready"] is False
        assert cost < 1.5, f"慢上游未异步返回：{cost:.2f}s"
        await asyncio.sleep(1.0)
        second = await eng.analyze_rss(url)
        assert second["ready"] is True and second["official_title"] == "Slow Show"

    asyncio.run(run())


def test_analyze_rss_rejects_non_whitelist(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(engine_mod.urlguard, "validate_url", lambda url, resolve=True: (_ for _ in ()).throw(urlguard.UrlNotAllowed("不支持的 RSS 来源")))

    async def run():
        with pytest.raises(Exception) as ei:
            await eng.analyze_rss("http://127.0.0.1/rss")
        assert "不支持" in str(ei.value)

    asyncio.run(run())


def test_subscribe_rejects_bad_rss_url(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)

    async def run():
        with pytest.raises(Exception) as ei:
            await eng.subscribe(rss_url="http://10.0.0.1/x.xml", title="X")
        assert "支持" in str(ei.value) or "不支持" in str(ei.value)

    asyncio.run(run())


def test_bgm_finished_unreleased_upcoming_not_ended(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    meta_dir = eng.META_DIR
    meta_dir.mkdir(parents=True, exist_ok=True)

    def put(bgm, subject):
        (meta_dir / f"{bgm}.json").write_text(
            json.dumps({"bgm": bgm, "subject": subject}, ensure_ascii=False), "utf-8"
        )

    put(1, {"date": None, "eps": 0, "infobox": [{"key": "放送开始", "value": "2099年10月"}]})
    put(2, {"date": None, "eps": 0, "infobox": [{"key": "放送开始", "value": "*"}]})
    put(3, {"date": "1999-09-29", "eps": 28})
    put(4, {"date": None, "eps": 10})
    (meta_dir / "index.json").write_text(
        json.dumps(
            {
                "items": {
                    "1": {"air_weekday": None},
                    "2": {"air_weekday": None},
                    "3": {"air_weekday": None},
                    "4": {"air_weekday": 1},
                }
            }
        ),
        "utf-8",
    )

    assert eng._meta_premiere_date({"subject": {"infobox": [{"key": "放送开始", "value": "2027年10月"}]}}) == "2027-10-01"
    assert eng._bgm_finished(1) is None
    assert eng._bgm_finished(2) is None
    assert eng._bgm_finished(3) is True
    assert eng._bgm_finished(4) is False


def test_bangumi_follow_fallback_search_rss(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    meta_dir = tmp_path / "meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    (meta_dir / "900.json").write_text('{"name_cn": "新番测试", "name": "New Show"}', "utf-8")
    (meta_dir / "index.json").write_text('{"items": {"900": {"air_weekday": 1}}}', "utf-8")

    async def fake_rules():
        return [{"id": "r1", "name": "默认", "enabled": True, "priority": 1, "groups": ["首选组"], "resolutions": ["1080p"], "limit_mode": "new", "recent_n": 1, "auto_subscribe": True}]

    monkeypatch.setattr(eng, "get_rules", fake_rules)

    async def fake_releases(bgm):
        return {"items": []}

    monkeypatch.setattr(eng, "releases", fake_releases)

    captured = {}

    async def fake_subscribe(**kwargs):
        captured.update(kwargs)
        return {
            "ok": False,
            "created": True,
            "ended": False,
            "subscription": {"id": "sid1", "bgm": 900, "total": 0},
            "transfer": {"ok": False, "message": "RSS 里没有可转存的资源"},
        }

    monkeypatch.setattr(eng, "subscribe", fake_subscribe)
    monkeypatch.setattr(eng, "push_scope", lambda bgm: asyncio.sleep(0))

    async def run():
        r = await eng.bangumi_follow(900)
        assert r["ok"] is True and r["action"] == "subscribed"
        assert captured["rss_url"].startswith("https://mikanani.me/RSS/Search?searchstr=")
        assert "%E9%A6%96%E9%80%89%E7%BB%84" in captured["rss_url"]  # 首选组被编码进搜索词
        assert captured["group"] == "首选组" and captured["resolution"] == "1080p"
        assert "搜索订阅" in r["message"]

        # 没有启用规则时给出可操作的提示
        async def no_rules():
            return []

        monkeypatch.setattr(eng, "get_rules", no_rules)
        r2 = await eng.bangumi_follow(900)
        assert r2["ok"] is False and r2["action"] == "no_rule" and "订阅规则" in r2["message"]

    asyncio.run(run())


def test_discover_week_groups_airing_items(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    meta_dir = tmp_path / "meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    items = {
        # 无蜜柑资源的新番也必须进入放送日历（但不进原有 rail / total）
        "101": {"bgm": 101, "name_cn": "日历新番", "poster": "/p101.jpg", "air_weekday": 2, "score": 8.0, "has_res": False},
        "102": {"bgm": 102, "name_cn": "周一低分", "poster": "/p102.jpg", "air_weekday": 1, "score": 7.5, "has_res": True},
        "103": {"bgm": 103, "name_cn": "周一高分", "poster": "/p103.jpg", "air_weekday": 1, "score": 8.5, "has_res": True},
        "104": {"bgm": 104, "name_cn": "周日横图", "backdrop": "/b104.jpg", "air_weekday": 7, "score": 6.0, "has_res": True},
        "105": {"bgm": 105, "name_cn": "已完结", "poster": "/p105.jpg", "air_weekday": 0, "has_res": True},
        "106": {"bgm": 106, "name_cn": "无图", "air_weekday": 3, "score": 9.0, "has_res": True},
        "107": {"bgm": 107, "name_cn": "无星期", "poster": "/p107.jpg", "has_res": True},
    }
    for i in range(25):
        bgm = 200 + i
        items[str(bgm)] = {
            "bgm": bgm,
            "name_cn": f"周四{i}",
            "poster": f"/p{bgm}.jpg",
            "air_weekday": 4,
            "score": i,
            "has_res": True,
        }
    (meta_dir / "index.json").write_text(
        json.dumps({"items": items}, ensure_ascii=False), "utf-8"
    )

    payload = eng._discover_build()
    assert payload["ver"] == 6
    assert [d["weekday"] for d in payload["week"]] == [1, 2, 3, 4, 5, 6, 7]
    by_day = {d["weekday"]: d["items"] for d in payload["week"]}
    assert [it["bgm"] for it in by_day[1]] == [103, 102]
    assert [it["bgm"] for it in by_day[2]] == [101]
    assert by_day[3] == []
    assert len(by_day[4]) == 25  # 日历不套用 rail 的 24 条上限
    assert [it["bgm"] for it in by_day[7]] == [104]
    assert payload["airing_total"] == 29
    assert all(it.get("air_weekday") == day for day, rows in by_day.items() for it in rows)
    assert 106 not in [it["bgm"] for rows in by_day.values() for it in rows]
    # 原有发现页口径不变：无资源新番不进 total/today，仅进放送日历
    assert payload["total"] == 30
    assert all(it["bgm"] != 101 for it in payload["today"])

    eng.DISCOVER_CACHE = tmp_path / "cache" / "discover.json"
    eng.DISCOVER_CACHE.parent.mkdir(parents=True, exist_ok=True)
    eng.DISCOVER_CACHE.write_text('{"ver": 3, "hero": []}', "utf-8")

    async def check_cache():
        cached_old = await eng.discover()
        assert cached_old["ver"] == 6 and len(cached_old["week"]) == 7

    asyncio.run(check_cache())


def test_image_prefs_and_region_filter(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    meta_dir = tmp_path / "meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    eng.TMDB_PREFS_FILE = tmp_path / "tmdb-prefs.json"
    eng.TMDB_PREFS_FILE.write_text('{"poster_lang":"zh","backdrop_lang":"en"}', "utf-8")
    items = {
        "1": {
            "bgm": 1, "name_cn": "日本番", "poster": "/nocover.jpg", "backdrop": "/b0.jpg",
            "poster_langs": {"": "/p0.jpg", "zh": "/pzh.jpg", "en": "/pen.jpg"},
            "backdrop_langs": {"": "/b0.jpg", "en": "/ben.jpg"},
            "air_weekday": 1, "score": 8.0, "has_res": True, "region": "jp",
        },
        "2": {
            "bgm": 2, "name_cn": "国产动画", "poster": "/p2.jpg", "air_weekday": 1,
            "score": 9.0, "has_res": True, "region": "cn",
        },
    }
    (meta_dir / "index.json").write_text(json.dumps({"items": items}, ensure_ascii=False), "utf-8")
    payload = eng._discover_build()
    assert payload["week"][0]["items"][0]["bgm"] == 1
    assert payload["week"][0]["items"][0]["poster"] == "/pzh.jpg"
    assert payload["week"][0]["items"][0]["backdrop"] == "/ben.jpg"
    assert payload["airing_total"] == 1


def test_image_prefs_same_size_fallback_chain(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    eng.TMDB_PREFS_FILE = tmp_path / "tmdb-prefs.json"
    eng.META_DIR = tmp_path / "meta"
    eng.META_DIR.mkdir(parents=True, exist_ok=True)
    # 无语言：无字 → 日文 → 中文；其他语言优先自身，再按 无字 → 日文 → 中文
    assert eng._pick_lang_art({"zh": "/pzh.jpg", "ja": "/pja.jpg", "en": "/pen.jpg"}, "none") == "/pja.jpg"
    assert eng._pick_lang_art({"": "/p0.jpg", "zh": "/pzh.jpg"}, "none") == "/p0.jpg"
    assert eng._pick_lang_art({"zh": "/pzh.jpg"}, "zh") == "/pzh.jpg"
    assert eng._pick_lang_art({"": "/p0.jpg"}, "en") == "/p0.jpg"
    assert eng._pick_lang_art({"ja": "/pja.jpg"}, "en") == "/pja.jpg"
    eng.TMDB_PREFS_FILE.write_text('{"poster_lang":"none","backdrop_lang":"none"}', "utf-8")
    prefs = eng._tmdb_prefs()
    item = {
        "poster_langs": {"zh": "/pzh.jpg", "ja": "/pja.jpg"},
        "backdrop_langs": {"en": "/ben.jpg"},
        "poster": "/fallback-text.jpg",
        "poster_anilist": "/anilist-cover.jpg",
        "backdrop": "/fallback-b.jpg",
        "backdrop_anilist": "/anilist-banner.jpg",
    }
    out = eng._apply_image_prefs(item, prefs)
    assert out["poster"] == "/pja.jpg" and out["poster_from"] == "tmdb"
    assert out["backdrop"] == "/anilist-banner.jpg" and out["backdrop_from"] == "anilist"
    no_tmdb = {"poster_anilist": "/anilist-cover.jpg", "backdrop_anilist": "/anilist-banner.jpg"}
    out2 = eng._apply_image_prefs(no_tmdb, prefs)
    assert out2["poster"] == "/anilist-cover.jpg" and out2["poster_from"] == "anilist"
    assert out2["backdrop"] == "/anilist-banner.jpg" and out2["backdrop_from"] == "anilist"
    # 没有 TMDB 且没有 AniList：海报回退 BGM；横图不使用竖图裁切
    fallback = {"poster_bgm": "https://bgm/cover.jpg", "backdrop_langs": {"zh": "/bzh.jpg"}}
    out3 = eng._apply_image_prefs(fallback, prefs)
    assert out3["poster"] == "https://bgm/cover.jpg" and out3["poster_from"] == "bgm"
    # 无字竖图缺失时同类型回退日文，不拿横图充竖图
    same_type = {
        "poster_langs": {"zh": "/pzh.jpg", "ja": "/pja.jpg"},
        "backdrop_langs": {"": "/b0.jpg", "zh": "/bzh.jpg"},
        "poster_bgm": "https://bgm/cover.jpg",
        "backdrop": "/bzh.jpg",
    }
    out4 = eng._apply_image_prefs(same_type, prefs)
    assert out4["poster"] == "/pja.jpg" and out4["poster_from"] == "tmdb"
    assert out4["backdrop"] == "/b0.jpg" and out4["backdrop_from"] == "tmdb"
    # 首次安装无 Key 且未自定义偏好：默认 BGM 竖封面
    eng.TMDB_PREFS_FILE.unlink()
    if eng.TMDB_FILE.exists():
        eng.TMDB_FILE.unlink()
    assert eng._apply_image_prefs(same_type, eng._tmdb_prefs())["poster"] == "https://bgm/cover.jpg"
    # 候选排名与单作品覆盖
    eng.TMDB_PREFS_FILE.write_text('{"poster_lang":"ja","backdrop_lang":"none"}', "utf-8")
    ranked = {
        "bgm": 9,
        "poster_langs": {"ja": "/ja1.jpg"},
        "poster_choices": {"ja": ["/ja1.jpg", "/ja2.jpg", "/ja3.jpg"]},
        "backdrop_langs": {"": "/b1.jpg"},
        "backdrop_choices": {"": ["/b1.jpg", "/b2.jpg"]},
    }
    p2 = dict(eng._tmdb_prefs())
    assert eng._apply_image_prefs(ranked, p2)["poster"] == "/ja1.jpg"
    cover = eng.cover_prefs()
    cover["ranks"]["poster"]["ja"] = 2
    eng._save_cover_prefs(cover)
    assert eng._apply_image_prefs(ranked, p2)["poster"] == "/ja2.jpg"
    cover = eng.cover_prefs()
    cover["overrides"]["9"] = {"poster": "/ja3.jpg"}
    eng._save_cover_prefs(cover)
    assert eng._apply_image_prefs(ranked, p2)["poster"] == "/ja3.jpg"
    assert eng._apply_image_prefs(ranked, p2)["poster_from"] == "custom"


def test_discover_cache_ver6_hit(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    eng.DISCOVER_CACHE = tmp_path / "cache" / "discover.json"
    eng.DISCOVER_CACHE.parent.mkdir(parents=True, exist_ok=True)
    eng.DISCOVER_CACHE.write_text('{"ver": 6, "hero": [], "week": []}', "utf-8")
    calls = []
    orig = eng._discover_build
    monkeypatch.setattr(eng, "_discover_build", lambda: calls.append(1) or orig())
    out = asyncio.run(eng.discover())
    assert out["ver"] == 6 and not calls


def _write_search_index(eng, items):
    eng.META_DIR.mkdir(parents=True, exist_ok=True)
    (eng.META_DIR / "index.json").write_text(
        json.dumps({"items": {str(x["bgm"]): x for x in items}}, ensure_ascii=False), "utf-8"
    )


def test_search_local_enough_skips_external_and_caches_index(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    engine_mod._SEARCH_CACHE.clear()
    items = [
        {"bgm": i, "name": f"葬送的芙莉莲 {i}", "name_cn": "葬送的芙莉莲", "poster": "/p.jpg", "score": 9.0 - i * 0.1}
        for i in range(1, 8)
    ]
    items.append({"bgm": 99, "name": "国产动画", "name_cn": "国产动画", "tags": ["国产"]})
    _write_search_index(eng, items)
    entries1, _ = eng._load_search_index()
    entries2, _ = eng._load_search_index()
    assert entries1 is entries2

    async def should_not_call(keyword, nq):
        raise AssertionError("local results enough should not call Bangumi API")

    monkeypatch.setattr(eng, "_fetch_bangumi_search", should_not_call)
    out = asyncio.run(eng.search_bgm("芙莉莲"))
    assert len(out["items"]) == 7
    assert all(not x["name"].startswith("国产") for x in out["items"])

    # 索引文件 mtime 变化后缓存失效
    time.sleep(0.01)
    _write_search_index(eng, items[:2])
    entries3, _ = eng._load_search_index()
    assert entries3 is not entries1 and len(entries3) == 2


def test_search_applies_custom_cover_and_invalidates_cache(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    eng.TMDB_PREFS_FILE = tmp_path / "tmdb-prefs.json"
    (tmp_path / "tmdb_key").write_text("a" * 32, "ascii")
    engine_mod._SEARCH_CACHE.clear()
    _write_search_index(eng, [
        {"bgm": 101, "name": "葬送的芙莉莲", "name_cn": "葬送的芙莉莲", "poster": "/orig.jpg",
         "poster_choices": {"ja": ["/ja.jpg"]}, "poster_langs": {"ja": "/ja.jpg"}, "poster_bgm": "/orig.jpg"},
    ])
    data = eng.cover_prefs()
    data["overrides"] = {"101": {"poster": "/custom1.jpg"}}
    eng._save_cover_prefs(data)
    out1 = asyncio.run(eng.search_bgm("芙莉莲"))
    assert out1["items"][0]["poster"] == "/custom1.jpg"

    data = eng.cover_prefs()
    data["overrides"] = {"101": {"poster": "/custom2.jpg"}}
    eng._save_cover_prefs(data)
    out2 = asyncio.run(eng.search_bgm("芙莉莲"))
    assert out2["items"][0]["poster"] == "/custom2.jpg"


def test_search_without_cover_candidates_keeps_original_poster(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    eng.TMDB_PREFS_FILE = tmp_path / "tmdb-prefs.json"
    (tmp_path / "tmdb_key").write_text("a" * 32, "ascii")
    engine_mod._SEARCH_CACHE.clear()
    _write_search_index(eng, [{"bgm": 102, "name": "无候选番", "name_cn": "无候选番", "poster": "/legacy.jpg"}])
    out = asyncio.run(eng.search_bgm("无候选番"))
    assert out["items"][0]["poster"] == "/legacy.jpg"


def test_search_external_timeout_falls_back_to_local(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    engine_mod._SEARCH_CACHE.clear()
    _write_search_index(eng, [{"bgm": 1, "name": "芙莉莲", "name_cn": "葬送的芙莉莲", "poster": "/p.jpg"}])

    async def slow_api(keyword, nq):
        await asyncio.sleep(1.0)
        return []

    monkeypatch.setattr(eng, "_fetch_bangumi_search", slow_api)
    monkeypatch.setattr(engine_mod, "_SEARCH_API_TIMEOUT", 0.05)
    t0 = time.monotonic()
    out = asyncio.run(eng.search_bgm("芙莉莲"))
    assert time.monotonic() - t0 < 0.7
    assert len(out["items"]) == 1 and out["items"][0]["bgm"] == 1


def test_search_bangumi_response_cached(monkeypatch, tmp_path):
    import httpx
    from anime115 import net as net_mod

    eng = make_engine(tmp_path, monkeypatch)
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(
            200,
            json={"list": [{"id": 10, "name": "葬送的芙莉莲", "name_cn": "葬送的芙莉莲", "rating": {"score": 9.2}}]},
        )

    hub = net_mod.AsyncHub(tmp_path / "http.sqlite", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(engine_mod.net, "get_hub", lambda: hub)
    r1 = asyncio.run(eng._fetch_bangumi_search("芙莉莲", "芙莉莲"))
    r2 = asyncio.run(eng._fetch_bangumi_search("芙莉莲", "芙莉莲"))
    assert len(calls) == 1 and r1 == r2 and r1[0]["bgm"] == 10
    # 重启场景：新建 AsyncHub 读取同一个持久化缓存仍可命中，不再打上游
    hub2 = net_mod.AsyncHub(tmp_path / "http.sqlite", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(engine_mod.net, "get_hub", lambda: hub2)
    eng._search_api_cache.clear()
    r3 = asyncio.run(eng._fetch_bangumi_search("芙莉莲", "芙莉莲"))
    assert len(calls) == 1 and r3[0]["bgm"] == 10


class _FakeAlist:
    def __init__(self, folder: str, names: list[str]):
        self.tree = {folder: [{"name": n, "is_dir": False} for n in names]}

    async def fs_list(self, path: str):
        return [dict(x) for x in self.tree[path]]

    async def fs_rename(self, path: str, new_name: str):
        directory, name = path.rsplit("/", 1)
        if path in self.tree:
            self.tree[directory + "/" + new_name] = self.tree.pop(path)
            for row in self.tree[directory]:
                if row["name"] == name:
                    row["name"] = new_name
                    return
            raise AssertionError(f"missing dir: {path}")
        for row in self.tree[directory]:
            if row["name"] == name:
                row["name"] = new_name
                return
        raise AssertionError(f"missing file: {path}")


def _organize_entry():
    return {
        "folder": "anime/名侦探光之美少女",
        "series": "名侦探光之美少女",
        "before_names": [],
        "season": 1,
        "title": "[FSD粉雪社] 名侦探光之美少女 - 01 [1080p][CHS][ASS]",
    }


def test_organize_renames_single_external_subtitle_with_video(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)

    async def no_flatten(_entry):
        return []

    monkeypatch.setattr(eng, "_flatten", no_flatten)
    folder = "anime/名侦探光之美少女"
    alist = _FakeAlist(
        folder,
        [
            "[FSD粉雪社] 名侦探光之美少女 - 01 [1080p][CHS][ASS].mp4",
            "[FSD粉雪社] 名侦探光之美少女 - 01 [CHS].ass",
        ],
    )
    renamed = asyncio.run(eng.organize(_organize_entry(), alist))
    names = sorted(x["name"] for x in alist.tree[folder])
    base = "[FSD粉雪社] 名侦探光之美少女 - S01E01 [CHS-JP] [1080p]"
    assert names == sorted([base + ".mp4", base + ".ass"])
    assert set(renamed) == {base + ".mp4", base + ".ass"}
    assert asyncio.run(eng.organize(_organize_entry(), alist)) == []


def test_organize_keeps_distinct_tags_for_multiple_subtitles(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)

    async def no_flatten(_entry):
        return []

    monkeypatch.setattr(eng, "_flatten", no_flatten)
    folder = "anime/名侦探光之美少女"
    alist = _FakeAlist(
        folder,
        [
            "[FSD粉雪社] 名侦探光之美少女 - 01 [1080p][CHS][ASS].mp4",
            "[FSD粉雪社] 名侦探光之美少女 - 01 [CHS].ass",
            "[FSD粉雪社] 名侦探光之美少女 - 01 [CHT].ass",
        ],
    )
    asyncio.run(eng.organize(_organize_entry(), alist))
    names = sorted(x["name"] for x in alist.tree[folder])
    base = "[FSD粉雪社] 名侦探光之美少女 - S01E01 [CHS-JP] [1080p]"
    assert base + ".CHS.ass" in names
    assert base + ".CHT.ass" in names


def test_organize_matches_subtitle_without_episode_only_when_video_is_unique(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)

    async def no_flatten(_entry):
        return []

    monkeypatch.setattr(eng, "_flatten", no_flatten)
    folder = "anime/名侦探光之美少女"
    alist = _FakeAlist(
        folder,
        [
            "[FSD粉雪社] 名侦探光之美少女 - 01 [1080p][CHS][ASS].mp4",
            "[FSD粉雪社] 名侦探光之美少女 [CHS].ass",
        ],
    )
    asyncio.run(eng.organize(_organize_entry(), alist))
    names = sorted(x["name"] for x in alist.tree[folder])
    base = "[FSD粉雪社] 名侦探光之美少女 - S01E01 [CHS-JP] [1080p]"
    assert base + ".ass" in names

    alist2 = _FakeAlist(
        folder,
        [
            "[FSD粉雪社] 名侦探光之美少女 - 01 [1080p][CHS][ASS].mp4",
            "[FSD粉雪社] 名侦探光之美少女 - 02 [1080p][CHS][ASS].mp4",
            "[FSD粉雪社] 名侦探光之美少女 [CHS].ass",
        ],
    )
    asyncio.run(eng.organize(_organize_entry(), alist2))
    assert "[FSD粉雪社] 名侦探光之美少女 [CHS].ass" in [x["name"] for x in alist2.tree[folder]]


def test_organize_subtitle_rename_is_idempotent(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)

    async def no_flatten(_entry):
        return []

    monkeypatch.setattr(eng, "_flatten", no_flatten)
    folder = "anime/名侦探光之美少女"
    base = "[FSD粉雪社] 名侦探光之美少女 - S01E01 [CHS-JP] [1080p]"
    alist = _FakeAlist(folder, [base + ".mp4", base + ".ass"])
    renamed = asyncio.run(eng.organize(_organize_entry(), alist))
    assert renamed == []
    assert sorted(x["name"] for x in alist.tree[folder]) == sorted([base + ".mp4", base + ".ass"])


def test_organize_flsnow_external_subtitles_with_real_filenames(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)

    async def no_flatten(_entry):
        return []

    monkeypatch.setattr(eng, "_flatten", no_flatten)
    folder = "anime/名侦探光之美少女"
    alist = _FakeAlist(
        folder,
        [
            "[FLsnow][Star-Detective_Precure][45][TVer_1080p].mkv",
            "[FLsnow][Star-Detective_Precure][45][TVer_1080p].chs&jpn.ass",
            "[FLsnow][Star-Detective_Precure][45][TVer_1080p].cht&jpn.ass",
        ],
    )
    entry = {
        "folder": folder,
        "series": "名侦探光之美少女",
        "before_names": [],
        "season": 1,
        "title": "[FLsnow][Star-Detective_Precure][45][TVer_1080p]",
    }
    asyncio.run(eng.organize(entry, alist))
    names = sorted(x["name"] for x in alist.tree[folder])
    base = "[FLsnow] 名侦探光之美少女 - S01E45 [CHS-JP] [1080p]"
    assert names == sorted([base + ".mkv", base + ".CHS&JP.ass", base + ".CHT&JP.ass"])
    assert asyncio.run(eng.organize(entry, alist)) == []


def test_organize_flsnow_torrent_folder_and_bilingual_subtitles(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    folder = "anime/名侦探光之美少女！"
    raw_dir = "[FLsnow][Star-Detective_Precure][46][1080p]"
    raw_path = folder + "/" + raw_dir
    alist = _FakeAlist(folder, [raw_dir])
    alist.tree[folder][0]["is_dir"] = True
    alist.tree[raw_path] = [
        {"name": "[FLsnow][Star-Detective_Precure][46][TVer_1080p].mkv", "is_dir": False},
        {"name": "[FLsnow][Star-Detective_Precure][46][TVer_1080p].chs&jpn.ass", "is_dir": False},
        {"name": "[FLsnow][Star-Detective_Precure][46][TVer_1080p].cht&jpn.ass", "is_dir": False},
    ]
    entry = {
        "folder": folder,
        "series": "名侦探光之美少女！",
        "before_names": ["【fsd粉羽社】名侦探光之美少女[44][演出必须继续].mp4"],
        "season": 1,
        "title": "[雪飘工作室][名探侦プリキュア！/Star Detective Precure！/名侦探光之美少女！][1080p][46][简繁日外挂](检索:Q娃)",
    }
    renamed = asyncio.run(eng.organize(entry, alist))
    base = "[雪飘工作室] 名侦探光之美少女！ - S01E46 [CHS&CHT-JP] [1080p]"
    assert [r["name"] for r in alist.tree[folder]] == [base]
    assert sorted(r["name"] for r in alist.tree[folder + "/" + base]) == sorted([
        base + ".mkv", base + ".CHS&JP.ass", base + ".CHT&JP.ass",
    ])
    assert (base + "/") in renamed and (base + ".mkv") in renamed
    assert asyncio.run(eng.organize(entry, alist)) == []


def test_organize_collection_torrent_foreign_names_and_archives(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    folder = "anime/冰海战记"
    raw_dir = "[BeanSub&LoliHouse] Vinland Saga [WebRip 1080p HEVC-10bit AAC ASSx2]"
    raw_path = folder + "/" + raw_dir
    sibling = "【旧字幕组】冰海战记 第01集.mp4"
    alist = _FakeAlist(folder, [sibling, raw_dir])
    alist.tree[folder][1]["is_dir"] = True
    alist.tree[raw_path] = [
        {"name": f"[BeanSub&LoliHouse] Vinland Saga - {ep:02d} [WebRip 1080p HEVC-10bit AAC ASSx2].mkv", "is_dir": False}
        for ep in (3, 1, 2)
    ] + [
        {"name": "[BeanSub&LoliHouse] Vinland Saga - Subtitles.zip", "is_dir": False},
        {"name": "[BeanSub&LoliHouse] Vinland Saga - Fonts.zip", "is_dir": False},
    ]
    entry = {
        "folder": folder,
        "series": "冰海战记",
        "before_names": [sibling.casefold()],
        "season": 1,
        "title": "[豌豆字幕组&LoliHouse] 海盗战记 / Vinland Saga - 01-03 修正合集 "
                 "[WebRip 1080p HEVC-10bit AAC][简繁外挂字幕][Fin]",
    }
    renamed = asyncio.run(eng.organize(entry, alist))
    coll = "[豌豆字幕组&LoliHouse] 冰海战记 - S01E01-E03 [CHS&CHT-JP] [1080p]"
    assert {r["name"] for r in alist.tree[folder]} == {sibling, coll}
    inner = {r["name"] for r in alist.tree[folder + "/" + coll]}
    assert inner == {
        *[f"[豌豆字幕组&LoliHouse] 冰海战记 - S01E{ep:02d} [CHS&CHT-JP] [1080p].mkv" for ep in (1, 2, 3)],
        coll + " - Subtitles.zip", coll + " - Fonts.zip",
    }
    assert coll + "/" in renamed and coll + " - Subtitles.zip" in renamed
    # 既有同作品文件不被触碰，重复整理幂等
    assert sibling in {r["name"] for r in alist.tree[folder]}
    assert asyncio.run(eng.organize(entry, alist)) == []


def test_organize_does_not_touch_unrelated_new_directory(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    folder = "anime/冰海战记"
    raw_dir = "[OtherGroup] Different Show"
    raw_path = folder + "/" + raw_dir
    alist = _FakeAlist(folder, [raw_dir])
    alist.tree[folder][0]["is_dir"] = True
    alist.tree[raw_path] = [
        {"name": "[OtherGroup] Different Show - 01 [1080p].mkv", "is_dir": False},
        {"name": "[OtherGroup] Different Show - 02 [1080p].mkv", "is_dir": False},
    ]
    entry = {
        "folder": folder, "series": "冰海战记", "before_names": [], "season": 1,
        "title": "[豌豆字幕组&LoliHouse] 海盗战记 / Vinland Saga - 01-24 修正合集 [WebRip 1080p]",
    }
    assert asyncio.run(eng.organize(entry, alist)) == []
    assert alist.tree[folder] == [{"name": raw_dir, "is_dir": True}]


def test_organize_renames_new_single_file_when_repack_group_differs(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    folder = "anime/重生者的魔法一定要特别 第二季"
    raw = "[Dynamis One] Kikansha no Mahou wa Tokubetsu desu 2nd Season - 23 (ABEMA 1280x720 AVC AAC MKV) [9F244117].mkv"
    alist = _FakeAlist(folder, [])
    alist.tree[folder + "/" + raw] = []
    alist.tree[folder].append({"name": raw, "is_dir": False})
    entry = {
        "folder": folder, "series": "重生者的魔法一定要特别 第二季", "before_names": [], "season": 2,
        "title": "[黒ネズミたち] 重生者的魔法一定要特别 第二季 / Kikansha no Mahou wa Tokubetsu desu 2nd Season - 23 (ABEMA 1280x720 AVC AAC MKV)",
    }
    renamed = asyncio.run(eng.organize(entry, alist))
    assert renamed and any("S02E23" in n for n in renamed)
    assert all(r["name"].endswith(".mkv") and "S02E23" in r["name"] for r in alist.tree[folder])


def test_organize_retries_until_nested_collection_directory_is_visible(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    folder = "anime/碧蓝之海 第三季"
    raw_dir = "[KTXP][Grand_Blue_Dreaming_S3][01v3+02v3][GB_CN][AV1_opus][1080p]"
    raw_path = folder + "/" + raw_dir
    alist = _FakeAlist(folder, [])
    alist.tree[folder].append({"name": raw_dir, "is_dir": True})
    alist.tree[raw_path] = []
    entry = {
        "folder": folder, "series": "碧蓝之海 第三季", "before_names": [], "season": 3,
        "title": "[KTXP][Grand_Blue_Dreaming_S3][01v3+02v3][GB_CN][AV1_opus][1080p]",
    }
    with pytest.raises(OrganizeRetry):
        asyncio.run(eng.organize(entry, alist))
    alist.tree[raw_path] = [
        {"name": "[KTXP][Grand_Blue_Dreaming_S3][01v3][GB_CN][AV1_opus][1080p].mkv", "is_dir": False},
        {"name": "[KTXP][Grand_Blue_Dreaming_S3][02v3][GB_CN][AV1_opus][1080p].mkv", "is_dir": False},
    ]
    renamed = asyncio.run(eng.organize(entry, alist))
    assert any("S03E01-E02" in n and n.endswith("/") for n in renamed)
    folder_name = alist.tree[folder][0]["name"]
    assert "S03E01-E02" in folder_name
    assert sorted(r["name"] for r in alist.tree[folder + "/" + folder_name]) == [
        "[KTXP] 碧蓝之海 第三季 - S03E01 [CHS-JP] [1080p].mkv",
        "[KTXP] 碧蓝之海 第三季 - S03E02 [CHS-JP] [1080p].mkv",
    ]


def test_reorganize_preserves_renamed_on_idempotent_rerun(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    entry = {"tid": "t1", "state": "done", "before_names": [], "renamed": [], "name_after": ""}

    async def fake_active():
        return object()

    async def fake_active_name():
        return "alist"

    calls = []

    async def fake_organize(entry, alist):
        calls.append(1)
        return ["a.mkv", "b.mkv"] if len(calls) == 1 else []

    monkeypatch.setattr(eng, "active", fake_active)
    monkeypatch.setattr(eng, "active_name", fake_active_name)
    monkeypatch.setattr(eng, "organize", fake_organize)
    asyncio.run(eng.kv.set("history", [entry]))
    first = asyncio.run(eng._reorganize("t1", True))
    assert first["results"][0]["renamed"] == ["a.mkv", "b.mkv"]
    second = asyncio.run(eng._reorganize("t1", True))
    assert second["results"][0]["renamed"] == []
    saved = asyncio.run(eng.kv.get("history"))[0]
    assert saved["renamed"] == ["a.mkv", "b.mkv"] and saved["name_after"] == "a.mkv"