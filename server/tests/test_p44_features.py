import asyncio
import importlib.util
import json
import logging
import sys
import time
from pathlib import Path

import pytest

from anime115.runtime import Ctx, Settings
from anime115.service import engine as engine_mod
from anime115.service import naming
from anime115.service.engine import Engine
from anime115.store import FileKV


def _make_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_mod, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(engine_mod, "POSTER_CACHE", tmp_path / "posters")
    kv = FileKV(tmp_path / "kv.json")
    ctx = Ctx(kv, Settings(transfer_limit=2), logging.getLogger("test.p44"))
    eng = Engine(ctx)
    eng.META_DIR = tmp_path / "meta"
    eng.RELEASES_DIR = tmp_path / "releases"
    eng.SCOPE_FILE = tmp_path / "scope.json"
    eng.ONDEMAND_DIR = tmp_path / "collector-requests"
    return eng


def test_naming_batch_ranges_large_start_and_keywords():
    info = naming.parse_release("[Group] Show [13-24合集][1080p]")
    assert info.is_batch is True
    assert (info.episode, info.episode_end) == (13, 24)

    info_cn = naming.parse_release("[Group] Show 第25-36话 合集 [1080p]")
    assert info_cn.is_batch is True
    assert (info_cn.episode, info_cn.episode_end) == (25, 36)

    info_dash = naming.parse_release("[Group] Show - 101-112 合集 [1080p]")
    assert info_dash.is_batch is True
    assert (info_dash.episode, info_dash.episode_end) == (101, 112)

    for title in ("[Group] Show Batch [1080p]", "[Group] Show 全集 [1080p]", "[Group] Show 全24话 [1080p]"):
        it = naming.parse_release(title)
        assert it.is_batch is True
        assert it.episode is None  # 没有显式区间时不能臆造从第 1 集开始

    single = naming.parse_release("[Group] Show - 05 [1080p]")
    assert single.is_batch is False
    assert single.episode == 5


def test_engine_releases_enriches_cached_batch_fields(tmp_path, monkeypatch):
    eng = _make_engine(tmp_path, monkeypatch)
    eng.RELEASES_DIR.mkdir(parents=True, exist_ok=True)
    (eng.RELEASES_DIR / "1.json").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "group": "G",
                        "title": "[G] Show [13-24合集][1080p]",
                        "torrent": "https://example.com/1.torrent",
                        "size": 1,
                        "pub": "2026-12-18T00:00:00",
                        "episode": None,
                    }
                ]
            },
            ensure_ascii=False,
        ),
        "utf-8",
    )

    async def fake_meta(_bgm):
        return {"name_cn": "测试"}

    monkeypatch.setattr(eng, "bgm_meta", fake_meta)
    out = asyncio.run(eng.releases(1))
    it = out["items"][0]
    assert it["is_batch"] is True
    assert (it["episode"], it["episode_end"]) == (13, 24)
    assert isinstance(it["subtitle_tags"], list)


def test_push_scope_requests_ondemand_only_when_meta_missing(tmp_path, monkeypatch):
    eng = _make_engine(tmp_path, monkeypatch)
    asyncio.run(eng.push_scope(12345))
    req = eng.ONDEMAND_DIR / "12345.json"
    assert req.is_file()
    assert json.loads(req.read_text("utf-8"))["bgm"] == 12345

    eng.META_DIR.mkdir(parents=True, exist_ok=True)
    (eng.META_DIR / "67890.json").write_text("{}", "utf-8")
    asyncio.run(eng.push_scope(67890))
    assert not (eng.ONDEMAND_DIR / "67890.json").exists()


def _load_collector(tmp_path, monkeypatch):
    monkeypatch.setenv("ANIME115_COLLECTOR_DIR", str(tmp_path / "collector"))
    monkeypatch.setenv("ANIME115_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("ANIME115_COLLECTOR_DB", str(tmp_path / "collector" / "index.sqlite"))
    path = Path(__file__).resolve().parents[2] / "collector" / "collector_v3.py"
    spec = importlib.util.spec_from_file_location("collector_v3_p44", path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    mod.DB.parent.mkdir(parents=True, exist_ok=True)
    mod.META_DIR.mkdir(parents=True, exist_ok=True)
    return mod


def test_tmdb_season_images_use_season_backdrop_and_series_fallback(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    db = mod.db_rw()

    def fake_fetch(url, headers=None, timeout=25):
        if "/season/2/images" in url:
            return json.dumps(
                {
                    "posters": [
                        {"file_path": "/s2-poster.jpg", "iso_639_1": "ja", "width": 680, "height": 1020,
                         "vote_average": 8.0, "vote_count": 30}
                    ],
                }
            ).encode()
        if "/season/2?language=zh-CN" in url:
            return json.dumps(
                {
                    "episodes": [
                        {"still_path": "/s2-still-high.jpg", "vote_average": 8.2, "vote_count": 50},
                        {"still_path": "/s2-still-low.jpg", "vote_average": 7.0, "vote_count": 5},
                    ]
                }
            ).encode()
        if "/season/3/images" in url:
            return json.dumps({"posters": [], "backdrops": []}).encode()
        if "/season/3?language=zh-CN" in url:
            return json.dumps({"episodes": []}).encode()
        if url.endswith("/tv/100/images?include_image_language=null,zh,ja,en?api_key=x") or "/tv/100/images" in url:
            return json.dumps(
                {
                    "backdrops": [
                        {"file_path": "/series-backdrop.jpg", "iso_639_1": "", "width": 1920, "height": 1080,
                         "vote_average": 9.0, "vote_count": 999}
                    ],
                    "logos": [
                        {"file_path": "/logo.svg", "iso_639_1": "ja", "width": 500, "height": 200,
                         "vote_average": 0, "vote_count": 0}
                    ],
                }
            ).encode()
        raise AssertionError(url)

    monkeypatch.setattr(mod, "fetch", fake_fetch)
    monkeypatch.setattr(mod.time, "sleep", lambda _x: None)
    mod.tmdb_images(db, 1, [{"kind": "tv", "id": 100, "season": 2}], "?api_key=x", {})
    bd = [r[0] for r in db.execute("SELECT path FROM paths WHERE scope='tv/100/season/2' AND category='backdrop'")]
    poster = [r[0] for r in db.execute("SELECT path FROM paths WHERE scope='tv/100/season/2' AND category='poster'")]
    assert bd == ["/s2-still-high.jpg", "/s2-still-low.jpg"]
    assert poster == ["/s2-poster.jpg"]

    mod.tmdb_images(db, 1, [{"kind": "tv", "id": 100, "season": 3}], "?api_key=x", {})
    bd3 = [r[0] for r in db.execute("SELECT path FROM paths WHERE scope='tv/100/season/3' AND category='backdrop'")]
    assert bd3 == ["/series-backdrop.jpg"]


def test_tv_season_resolution_prefers_explicit_season_and_date(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    monkeypatch.setattr(
        mod,
        "_tv_seasons",
        lambda tid, suffix, headers: [
            {"season": 1, "air_date": "2020-01-01"},
            {"season": 2, "air_date": "2022-01-01"},
            {"season": 3, "air_date": "2024-01-01"},
        ],
    )
    assert mod._resolve_tv_season(1, {"name_cn": "某番 第2季", "name": "Show 2nd Season", "date": "2022-04-01"}, [], "?api_key=x", {}) == 2
    assert mod._resolve_tv_season(1, {"name_cn": "某番", "name": "Show", "date": "2024-06-01"}, [], "?api_key=x", {}) == 3
    assert mod._resolve_tv_season(1, {"name_cn": "某番", "name": "Show", "date": "2021-06-01"}, [], "?api_key=x", {}) == 1


def test_tmdb_url_with_auth_joins_query_correctly(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    url = mod._tmdb_url_with_auth("https://api.themoviedb.org/3/tv/1/images?include_image_language=null,zh,ja,en", "?api_key=abc")
    assert url == "https://api.themoviedb.org/3/tv/1/images?include_image_language=null,zh,ja,en&api_key=abc"
    assert mod._tmdb_url_with_auth("https://api.themoviedb.org/3/tv/1", "?api_key=abc").endswith("/tv/1?api_key=abc")


def test_quick_initial_exports_subject_before_secondary_meta(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    mod.DB.parent.mkdir(parents=True, exist_ok=True)
    mod.META_DIR.mkdir(parents=True, exist_ok=True)
    db = mod.db_rw()
    mod.bootstrap_mapping(db)
    calls = []

    def fake_bgm_get(url):
        calls.append(url)
        assert url == "/v0/subjects/611077"
        return {
            "id": 611077,
            "name": "名探偵プリキュア！",
            "name_cn": "名侦探光之美少女！",
            "date": "2026-02-01",
            "summary": "",
            "images": {"large": "https://lain.bgm.tv/pic/cover/l/test.jpg"},
        }

    monkeypatch.setattr(mod, "bgm_get", fake_bgm_get)
    assert mod.quick_initial(db, 611077, now=123) is True
    meta = json.loads((mod.META_DIR / "611077.json").read_text("utf-8"))
    assert meta["name_cn"] == "名侦探光之美少女！"
    assert calls == ["/v0/subjects/611077"]


def test_collect_ratings_repairs_missing_anilist_media_row(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    db = mod.db_rw()
    mod.save_meta(db, 611077, "subject", {"name": "名探偵プリキュア！", "date": "2026-02-01"})
    db.execute(
        "INSERT OR REPLACE INTO ratings(bgm, tmdb, tmdb_votes, mal, mal_id, anilist, anilist_id, updated_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (611077, None, None, None, None, 76.0, 202957, 1),
    )
    db.commit()
    monkeypatch.setattr(
        mod,
        "_anilist_search",
        lambda title, year: {
            "id": 202957,
            "idMal": 63042,
            "averageScore": 76,
            "title": {"romaji": "Meitantei Precure!", "native": "名探偵プリキュア！"},
            "coverImage": {"extraLarge": "https://s4.anilist.co/cover.jpg"},
            "bannerImage": "https://s4.anilist.co/banner.jpg",
        },
    )
    out = mod.collect_ratings(db, 611077, "", {}, int(time.time()), force=False)
    am = mod._anilist_media_row(db, 611077)
    assert out["anilist"] == 76
    assert am.get("anilist_id") == 202957
    assert am.get("cover_url") == "https://s4.anilist.co/cover.jpg"
    assert am.get("banner_url") == "https://s4.anilist.co/banner.jpg"


def test_collector_dockerfile_uses_serve_for_ondemand(tmp_path):
    dockerfile = (Path(__file__).resolve().parents[2] / "collector" / "Dockerfile").read_text("utf-8")
    assert '"serve"' in dockerfile and "sleep 600" not in dockerfile


def test_fresh_install_without_tmdb_uses_bgm_poster_and_anilist_backdrop(tmp_path, monkeypatch):
    eng = _make_engine(tmp_path, monkeypatch)
    monkeypatch.setattr(eng, "_has_tmdb_key", lambda: False)
    monkeypatch.setattr(eng, "_prefs_customized", lambda: False)
    prefs = {"poster_lang": "ja", "backdrop_lang": "none"}
    cover = {"poster_lang": "ja", "backdrop_lang": "none", "overrides": {}, "selection": {}}
    item = {
        "bgm": 611077,
        "poster_bgm": "https://lain.bgm.tv/pic/cover/l/x.jpg",
        "poster_anilist": "https://s4.anilist.co/cover.jpg",
        "backdrop_anilist": "https://s4.anilist.co/banner.jpg",
    }
    poster, pfrom = eng._resolve_image(item, "poster", prefs, cover=cover)
    backdrop, bfrom = eng._resolve_image(item, "backdrop", prefs, cover=cover)
    assert poster == "https://lain.bgm.tv/pic/cover/l/x.jpg" and pfrom == "bgm"
    assert backdrop == "https://s4.anilist.co/banner.jpg" and bfrom == "anilist"


def test_primary_art_target_prefers_matching_or_first_positive_season(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    targets = [
        {"kind": "tv", "id": 30983, "season": 0},
        {"kind": "tv", "id": 30983, "season": 1},
        {"kind": "tv", "id": 30983, "season": 2},
    ]
    assert mod._primary_art_targets(targets, {"name_cn": "某番"}) == [{"kind": "tv", "id": 30983, "season": 1}]
    assert mod._primary_art_targets(targets, {"name_cn": "某番 第2季"}) == [{"kind": "tv", "id": 30983, "season": 2}]


def test_process_requests_quick_exports_meta_and_dedupes(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    mod.ONDEMAND_DIR.mkdir(parents=True, exist_ok=True)
    mod.SCOPE_FILE.write_text(json.dumps({"bgm": [555]}), "utf-8")
    req = mod.ONDEMAND_DIR / "555.json"
    req.write_text(json.dumps({"bgm": 555, "ts": int(time.time())}), "utf-8")
    called = {"enrich": []}

    def fake_fetch_meta(db, bgm, ttl, now, kinds=None):
        mod.save_meta(db, bgm, "subject", {"name": "新番", "name_cn": "新番", "summary": "中文简介", "rating": {"score": 8.0}, "images": {}})
        return 1

    monkeypatch.setattr(mod, "_fetch_meta", fake_fetch_meta)
    monkeypatch.setattr(mod, "tmdb_auth", lambda: ("", {}))
    monkeypatch.setattr(mod, "enrich_initial", lambda db, bgm, s, h, now=None: called["enrich"].append(bgm))
    monkeypatch.setattr(mod, "ensure_legacy_import", lambda db: 0)
    n = mod.process_requests()
    assert n == 1
    assert called["enrich"] == [555]
    assert (mod.META_DIR / "555.json").is_file()
    assert not req.exists()

    # 已有 meta 的请求直接忽略，不再抓取
    req2 = mod.ONDEMAND_DIR / "556.json"
    req2.write_text(json.dumps({"bgm": 556}), "utf-8")
    (mod.META_DIR / "556.json").write_text("{}", "utf-8")
    assert mod.process_requests() == 0
    assert not req2.exists()