"""封面纯函数、偏好存储与封面服务单测（不启动 Engine）。"""

import asyncio
import json
import os
import tempfile
import time
from pathlib import Path

import pytest

from anime115.service import cover_selection as sel
from anime115.service import cover_service as cs
from anime115.service.clients import ServiceError
from anime115.service.cover_prefs import (
    CoverPrefsStore,
    cover_prefs_default,
    cover_prefs_path,
    normalize_cover_data,
)


def test_pick_lang_art_prefers_requested_then_fallbacks():
    mapping = {"zh": "/zh.jpg", "ja": "/ja.jpg", "": "/none.jpg"}
    assert sel.pick_lang_art(mapping, "zh") == "/zh.jpg"
    assert sel.pick_lang_art(mapping, "en") == "/none.jpg"
    assert sel.pick_lang_art({}, "ja") is None
    assert sel.pick_lang_art(None, "ja") is None


def test_pick_lang_art_none_order():
    assert sel.pick_lang_art({"": "/none.jpg", "ja": "/ja.jpg"}, "none") == "/none.jpg"
    assert sel.pick_lang_art({"zh": "/zh.jpg", "ja": "/ja.jpg"}, "none") == "/ja.jpg"


def test_pick_lang_art_rank_and_bounds():
    cands = {"ja": ["/1.jpg", "/2.jpg"]}
    assert sel.pick_lang_art_rank(cands, "ja", 1) == "/1.jpg"
    assert sel.pick_lang_art_rank(cands, "ja", 99) == "/2.jpg"
    assert sel.pick_lang_art_rank(cands, "zh", 1) == "/1.jpg"
    assert sel.pick_lang_art_rank({}, "ja", 1) is None


def test_stable_pick_index_is_deterministic_and_bounded():
    vals = {sel.stable_pick_index("bgm:poster:ja", 10) for _ in range(5)}
    assert len(vals) == 1
    idx = next(iter(vals))
    assert 0 <= idx < 10
    assert sel.stable_pick_index("k", 0) == 0
    assert sel.stable_pick_index("k", 1) == 0


def test_default_selection_shape():
    s = sel.default_selection()
    assert set(s) == {"poster", "backdrop"}
    for cat in sel.CATS:
        assert set(s[cat]) == set(sel.LANGS)
        assert s[cat]["ja"] == {"mode": "fixed", "rank": 1, "top": 10, "picks": []}
    assert sel.selection_ranks(s)["poster"]["ja"] == 1


def test_pick_lang_art_selected_fixed_and_top_random():
    cands = {"ja": [f"/{i}.jpg" for i in range(1, 6)]}
    selection = {"poster": {"ja": {"mode": "fixed", "rank": 3, "top": 10, "picks": []}}}
    assert sel.pick_lang_art_selected(cands, "ja", selection, key="k", cat="poster") == "/3.jpg"
    selection["poster"]["ja"] = {"mode": "top_random", "top": 2, "rank": 1, "picks": []}
    got = sel.pick_lang_art_selected(cands, "ja", selection, key="k", cat="poster")
    assert got in {"/1.jpg", "/2.jpg"}


def test_pick_lang_art_selected_custom_random_and_fallback():
    cands = {"zh": ["/a.jpg", "/b.jpg", "/c.jpg"]}
    selection = {"poster": {"ja": {"mode": "custom_random", "rank": 1, "top": 10, "picks": [2, 3]}}}
    got = sel.pick_lang_art_selected(cands, "ja", selection, key="x", cat="poster")
    assert got in {"/b.jpg", "/c.jpg"}
    assert sel.pick_lang_art_selected({}, "ja", selection, key="x", cat="poster") is None


def test_normalize_selection_cell_clamps_non_strict():
    cell = sel.normalize_selection_cell({"mode": "fixed", "rank": 99, "top": 0, "picks": ["2", 2, 99, -1, True]})
    assert cell["mode"] == "fixed"
    assert cell["rank"] == 10
    assert cell["top"] == 1
    assert cell["picks"] == [2]


def test_normalize_selection_cell_strict_errors():
    with pytest.raises(ServiceError):
        sel.normalize_selection_cell({"mode": "nope"}, strict=True)
    with pytest.raises(ServiceError):
        sel.normalize_selection_cell({"mode": "fixed", "rank": 11}, strict=True)
    with pytest.raises(ServiceError):
        sel.normalize_selection_cell({"mode": "custom_random", "picks": []}, strict=True)
    with pytest.raises(ServiceError):
        sel.normalize_selection_cell({"picks": "x"}, strict=True)


def test_normalize_selection_custom_picks_sorted_deduped():
    cell = sel.normalize_selection_cell({"mode": "custom_random", "picks": [3, "1", 3, 5]}, strict=True)
    assert cell["picks"] == [1, 3, 5]


def test_normalize_selection_migrates_old_ranks_and_overrides():
    out = sel.normalize_selection(
        None,
        {"poster": {"ja": 10, "zh": 2}, "backdrop": {"none": 4}},
    )
    out = sel.normalize_selection(
        {"poster": {"ja": {"mode": "fixed", "rank": 10}}},
        {"poster": {"ja": 7}},
        apply_ranks_override=True,
    )
    assert out["poster"]["ja"]["rank"] == 7
    assert out["poster"]["ja"]["rank"] == 7
    with pytest.raises(ServiceError):
        sel.normalize_selection({"poster": {"ja": {"mode": "bad"}}}, strict=True)


def test_normalize_override_map_filters_invalid():
    raw = {
        "101": {"poster": "/p.jpg", "backdrop": "https://x/b.jpg"},
        "bad": {"poster": "/x.jpg"},
        "102": {"poster": "javascript:alert(1)"},
        "103": {"poster": "relative.jpg"},
        "104": {"poster": "/" + "a" * 601},
    }
    out = sel.normalize_override_map(raw)
    assert out == {"101": {"poster": "/p.jpg", "backdrop": "https://x/b.jpg"}}


def test_candidate_map_dedupes_and_limits_to_10():
    item = {"poster_choices": {"ja": [{"path": f"/{i}.jpg"} for i in range(15)] + ["/1.jpg"]}}
    out = sel.candidate_map(item, "poster")
    assert len(out["ja"]) == 10
    assert out["ja"][0] == "/0.jpg"


def test_candidate_map_images_and_lang_map_priority():
    item = {"poster_langs": {"ja": "/ja-main.jpg"}}
    images = {"poster": [{"path": "/ja1.jpg", "lang": "ja"}, {"path": "/zh1.jpg", "lang": "zh"}]}
    out = sel.candidate_map(item, "poster", images)
    assert out["ja"][0] == "/ja-main.jpg"
    assert out["zh"] == ["/zh1.jpg"]


def test_candidate_map_empty_fallbacks():
    assert sel.candidate_map({"poster": "/cover.jpg"}, "poster") == {"": ["/cover.jpg"]}
    assert sel.candidate_map({"poster": "http://x"}, "poster") == {}


def test_cover_prefs_path_and_default():
    p = cover_prefs_path("/tmp/state/tmdb-prefs.json")
    assert str(p).endswith("cover-prefs.json")
    d = cover_prefs_default()
    assert d["version"] == 2
    assert d["collection_use_tmdb"] is False
    assert d["active_scheme"] == ""


def test_normalize_cover_data_schemes_and_toggle():
    raw = {
        "selection": {"poster": {"ja": {"mode": "top_random", "top": 4}}},
        "overrides": {"101": {"poster": "/p.jpg"}},
        "schemes": {
            "方案A": {"selection": {"poster": {"ja": {"mode": "fixed", "rank": 2}}}, "updated_at": 123.9},
            "": {"selection": {}},
            "x" * 61: {"selection": {}},
        },
        "active_scheme": "方案A",
        "collection_use_tmdb": 1,
    }
    out = normalize_cover_data(raw)
    assert list(out["schemes"]) == ["方案A"]
    assert out["schemes"]["方案A"]["updated_at"] == 123
    assert out["active_scheme"] == "方案A"
    assert out["collection_use_tmdb"] is False
    assert out["overrides"] == {"101": {"poster": "/p.jpg"}}


def test_cover_prefs_store_missing_and_roundtrip(tmp_path):
    path = tmp_path / "cover-prefs.json"
    discover = tmp_path / "discover.json"
    discover.write_text("{}", "utf-8")
    store = CoverPrefsStore(lambda: path)
    assert store.load()["version"] == 2
    data = cover_prefs_default()
    data["collection_use_tmdb"] = True
    saved = store.save(data, discover_cache=discover)
    assert saved["collection_use_tmdb"] is True
    assert not discover.exists()
    assert store.load()["collection_use_tmdb"] is True


def test_cover_prefs_store_caches_by_mtime_and_returns_copy(tmp_path):
    path = tmp_path / "cover-prefs.json"
    store = CoverPrefsStore(lambda: path)
    path.write_text(json.dumps({"collection_use_tmdb": False}), "utf-8")
    first = store.load()
    first["collection_use_tmdb"] = True  # 修改返回值不得污染缓存
    assert store.load()["collection_use_tmdb"] is False
    time.sleep(0.01)
    path.write_text(json.dumps({"collection_use_tmdb": True}), "utf-8")
    st = path.stat()
    os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
    assert store.load()["collection_use_tmdb"] is True


def test_cover_prefs_store_invalidate_and_corrupt_file(tmp_path):
    path = tmp_path / "cover-prefs.json"
    store = CoverPrefsStore(lambda: path)
    path.write_text("{bad", "utf-8")
    assert store.load()["version"] == 2
    store.invalidate()
    assert store.load()["version"] == 2


class _FakeStore:
    def __init__(self, data=None):
        self.data = data or cover_prefs_default()

    def load(self):
        return json.loads(json.dumps(self.data))

    def save(self, data, discover_cache=None):
        self.data = normalize_cover_data(data, apply_ranks_override=True)
        return self.data


def _service(tmp_path=None):
    store = _FakeStore()
    base = Path(tmp_path) if tmp_path else Path(tempfile.mkdtemp(prefix="cover-svc-"))
    tmdb_file = base / "tmdb_key"
    tmdb_file.write_text("0123456789abcdef0123456789abcdef", "ascii")
    tmdb_prefs = base / "tmdb-prefs.json"
    tmdb_prefs.write_text('{"poster_lang":"ja","backdrop_lang":"none"}', "utf-8")
    return cs.CoverService(
        store=store,
        tmdb_file=lambda: tmdb_file,
        tmdb_prefs_file=lambda: tmdb_prefs,
        meta_dir=lambda: tmp_path,
        discover_cache=lambda: base / "discover.json",
    )


def test_resolve_image_override_wins():
    svc = _service()
    data = svc.store.load()
    data["overrides"] = {"101": {"poster": "/custom.jpg"}}
    svc.store.save(data)
    item = {"bgm": 101, "poster_choices": {"ja": ["/ja.jpg"]}}
    assert svc.resolve_image(item, "poster", {"poster_lang": "ja"}) == ("/custom.jpg", "custom")


def test_resolve_image_tmdb_then_anilist_then_bgm():
    svc = _service()
    item = {"bgm": 1, "poster_choices": {"ja": ["/ja.jpg"]}, "poster_anilist": "/ani.jpg", "poster_bgm": "/bgm.jpg"}
    assert svc.resolve_image(item, "poster", {"poster_lang": "ja"}) == ("/ja.jpg", "tmdb")
    assert svc.resolve_image({"bgm": 2, "poster_anilist": "/ani.jpg", "poster_bgm": "/bgm.jpg"}, "poster", {"poster_lang": "ja"}) == ("/ani.jpg", "anilist")
    assert svc.resolve_image({"bgm": 3, "poster_bgm": "/bgm.jpg"}, "poster", {"poster_lang": "ja"}) == ("/bgm.jpg", "bgm")
    assert svc.resolve_image({"bgm": 4}, "backdrop", {"backdrop_lang": "none"}) == ("", None)


def test_resolve_image_first_install_prefers_bgm_without_tmdb_key():
    store = _FakeStore()
    base = Path(tempfile.mkdtemp(prefix="cover-first-"))
    svc = cs.CoverService(
        store=store,
        tmdb_file=lambda: base / "tmdb_key",
        tmdb_prefs_file=lambda: base / "tmdb-prefs.json",
        meta_dir=lambda: None,
        discover_cache=lambda: base / "discover.json",
    )
    item = {"bgm": 1, "poster_choices": {"ja": ["/tmdb.jpg"]}, "poster_bgm": "/bgm.jpg"}
    assert svc.resolve_image(item, "poster", {"poster_lang": "ja"}) == ("/bgm.jpg", "bgm")


def test_apply_image_prefs_sets_both_and_metadata():
    svc = _service()
    item = {"bgm": 1, "poster_choices": {"ja": ["/p.jpg"]}, "backdrop_choices": {"": ["/b.jpg"]}}
    out = svc.apply_image_prefs(item)
    assert (out["poster"], out["poster_from"]) == ("/p.jpg", "tmdb")
    assert (out["backdrop"], out["backdrop_from"]) == ("/b.jpg", "tmdb")


def test_collection_posters_toggle_and_resolution(tmp_path):
    (tmp_path / "index.json").write_text(
        json.dumps({"items": {"101": {"bgm": 101, "poster_choices": {"ja": ["/ja.jpg"]}, "poster_bgm": "/bgm.jpg"}}}),
        "utf-8",
    )
    svc = _service(tmp_path)
    assert svc.collection_posters([(101, "/orig.jpg")]) == {}
    data = svc.store.load()
    data["collection_use_tmdb"] = True
    svc.store.save(data)
    assert svc.collection_posters([(101, "/orig.jpg"), (999, "/x.jpg")]) == {101: "/ja.jpg"}


def test_collection_posters_applies_override_when_toggle_off():
    svc = _service()
    data = svc.store.load()
    data["overrides"] = {"101": {"poster": "/custom.jpg"}}
    svc.store.save(data)
    assert svc.collection_posters([(101, "/orig.jpg"), (102, "/orig2.jpg")]) == {101: "/custom.jpg"}


def test_cover_candidates_reads_meta_choices(tmp_path):
    (tmp_path / "101.json").write_text(
        json.dumps({"name_cn": "测试番", "cover_choices": {"poster": {"ja": [{"path": "/a.jpg", "w": 1, "h": 2}]}}}),
        "utf-8",
    )
    (tmp_path / "index.json").write_text(json.dumps({"items": {}}), "utf-8")
    svc = _service(tmp_path)
    res = asyncio.run(svc.cover_candidates(101))
    assert res["name"] == "测试番"
    assert res["candidates"]["poster"]["ja"][0]["path"] == "/a.jpg"
    with pytest.raises(ServiceError):
        asyncio.run(svc.cover_candidates(999))


def test_cover_search_matches_names_and_orders_score(tmp_path):
    (tmp_path / "index.json").write_text(
        json.dumps({"items": {
            "1": {"bgm": 1, "name": "葬送のフリーレン", "name_cn": "葬送的芙莉莲", "score": 8.8, "date": "2023-09-29", "tmdb": [{"kind": "tv", "id": 9}]},
            "2": {"bgm": 2, "name": "Frieren", "score": 7.0},
        }}, ensure_ascii=False),
        "utf-8",
    )
    svc = _service(tmp_path)
    res = asyncio.run(svc.cover_search("芙莉莲"))
    assert res["items"][0]["bgm"] == 1 and res["items"][0]["mapped"] is True
    assert asyncio.run(svc.cover_search("frieren"))["items"][0]["bgm"] == 2


def test_cover_scheme_and_toggle_roundtrip(tmp_path):
    svc = _service(tmp_path)
    asyncio.run(svc.set_collection_cover_source(True))
    asyncio.run(svc.set_cover_selection({"poster": {"ja": {"mode": "top_random", "top": 4}}}))
    asyncio.run(svc.save_cover_scheme("方案A"))
    asyncio.run(svc.set_cover_selection({"poster": {"ja": {"mode": "fixed", "rank": 2}}}))
    applied = asyncio.run(svc.apply_cover_scheme("方案A"))
    assert applied["prefs"]["selection"]["poster"]["ja"]["mode"] == "top_random"
    assert applied["prefs"]["collection_use_tmdb"] is True
    with pytest.raises(ServiceError):
        asyncio.run(svc.apply_cover_scheme("不存在"))
    deleted = asyncio.run(svc.delete_cover_scheme("方案A"))
    assert "方案A" not in deleted["prefs"]["schemes"]
    reset = asyncio.run(svc.reset_cover_prefs())
    assert reset["prefs"]["collection_use_tmdb"] is False

def test_pick_lang_art_selected_keeps_language_when_count_insufficient():
    # 无字只有 1 张、日文有多张：前 N 随机/自选/固定排名均不得切到日文
    cands = {"": ["/none.jpg"], "ja": ["/j1.jpg", "/j2.jpg", "/j3.jpg"]}
    selection = {"poster": {"none": {"mode": "top_random", "top": 3, "rank": 1, "picks": []}}}
    for key in ("k1", "k2", "k3", "k4", "k5"):
        assert sel.pick_lang_art_selected(cands, "none", selection, key=key, cat="poster") == "/none.jpg"
    selection["poster"]["none"] = {"mode": "custom_random", "rank": 1, "top": 3, "picks": [2, 3]}
    assert sel.pick_lang_art_selected(cands, "none", selection, key="k", cat="poster") == "/none.jpg"
    selection["poster"]["none"] = {"mode": "fixed", "rank": 3, "top": 3, "picks": []}
    assert sel.pick_lang_art_selected(cands, "none", selection, key="k", cat="poster") == "/none.jpg"


def test_pick_lang_art_selected_none_falls_back_tmdb_ja_then_zh():
    selection = {"poster": {"none": {"mode": "fixed", "rank": 2, "top": 3, "picks": []}}}
    cands = {"ja": ["/ja1.jpg", "/ja2.jpg"], "zh": ["/zh1.jpg", "/zh2.jpg", "/zh3.jpg"], "en": ["/en1.jpg"]}
    assert sel.pick_lang_art_selected(cands, "none", selection, key="k", cat="poster") == "/ja2.jpg"
    cands = {"zh": ["/zh1.jpg", "/zh2.jpg", "/zh3.jpg"], "en": ["/en1.jpg"]}
    assert sel.pick_lang_art_selected(cands, "none", selection, key="k", cat="poster") == "/zh2.jpg"
    assert sel.pick_lang_art_selected({}, "none", selection, key="k", cat="poster") is None
    assert sel.pick_lang_art_selected({"": [], "ja": []}, "none", selection, key="k", cat="poster") is None


def test_pick_lang_art_selected_other_lang_insufficient_does_not_switch():
    cands = {"zh": ["/zh1.jpg"], "ja": ["/j1.jpg", "/j2.jpg", "/j3.jpg"], "": ["/none.jpg"]}
    selection = {"poster": {"zh": {"mode": "top_random", "top": 10, "rank": 1, "picks": []}}}
    assert sel.pick_lang_art_selected(cands, "zh", selection, key="k", cat="poster") == "/zh1.jpg"
    selection["poster"]["zh"] = {"mode": "custom_random", "rank": 1, "top": 10, "picks": [2, 3]}
    assert sel.pick_lang_art_selected(cands, "zh", selection, key="k", cat="poster") == "/zh1.jpg"
    # 中文完全为 0 张时才按回退链进入无字，再进入日文
    only_none = {"": ["/none.jpg"], "ja": ["/j1.jpg"]}
    selection["poster"]["zh"] = {"mode": "fixed", "rank": 1, "top": 10, "picks": []}
    assert sel.pick_lang_art_selected(only_none, "zh", selection, key="k", cat="poster") == "/none.jpg"
    only_ja = {"ja": ["/j1.jpg", "/j2.jpg"]}
    assert sel.pick_lang_art_selected(only_ja, "zh", selection, key="k", cat="poster") == "/j1.jpg"


def test_resolve_image_none_prefers_tmdb_ja_zh_before_anilist_bgm():
    svc = _service()
    item = {
        "bgm": 11,
        "poster_choices": {"ja": ["/ja.jpg"], "zh": ["/zh.jpg"]},
        "poster_anilist": "/ani.jpg",
        "poster_bgm": "/bgm.jpg",
    }
    assert svc.resolve_image(item, "poster", {"poster_lang": "none"}) == ("/ja.jpg", "tmdb")
    item["poster_choices"] = {"zh": ["/zh.jpg"]}
    assert svc.resolve_image(item, "poster", {"poster_lang": "none"}) == ("/zh.jpg", "tmdb")
    item["poster_choices"] = {}
    assert svc.resolve_image(item, "poster", {"poster_lang": "none"}) == ("/ani.jpg", "anilist")
    item.pop("poster_anilist")
    assert svc.resolve_image(item, "poster", {"poster_lang": "none"}) == ("/bgm.jpg", "bgm")
    # 横图不借用竖图候选，TMDB 全无时回退 AniList/占位
    assert svc.resolve_image(item, "backdrop", {"backdrop_lang": "none"}) == ("", None)


def test_apply_image_prefs_keeps_poster_and_backdrop_buckets_separate():
    svc = _service()
    item = {
        "bgm": 12,
        "poster_choices": {"": ["/p-none.jpg"], "ja": ["/p-ja.jpg"]},
        "backdrop_choices": {"": ["/b-none.jpg"], "zh": ["/b-zh.jpg"]},
    }
    out = svc.apply_image_prefs(item, {"poster_lang": "none", "backdrop_lang": "none"})
    assert (out["poster"], out["poster_from"]) == ("/p-none.jpg", "tmdb")
    assert (out["backdrop"], out["backdrop_from"]) == ("/b-none.jpg", "tmdb")
