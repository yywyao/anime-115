import asyncio
import json
import logging

import pytest

from anime115.bangumi import BangumiService
from anime115.runtime import Ctx, Settings
from anime115.store import FileKV
from anime115.service import engine as engine_mod
from anime115.service.engine import Engine
from anime115.service.clients import ServiceError


def make_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_mod, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(engine_mod, "POSTER_CACHE", tmp_path / "posters")
    kv = FileKV(tmp_path / "kv.json")
    ctx = Ctx(kv, Settings(transfer_limit=2), logging.getLogger("test.covers"))
    eng = Engine(ctx)
    eng.META_DIR = tmp_path / "meta"
    eng.RELEASES_DIR = tmp_path / "releases"
    eng.SCOPE_FILE = tmp_path / "scope.json"
    eng.TMDB_FILE = tmp_path / "tmdb_key"
    eng.TMDB_PREFS_FILE = tmp_path / "tmdb-prefs.json"
    eng.GROUP_RANK_FILE = tmp_path / "group_rank.json"
    eng.TMDB_PREFS_FILE.write_text('{"poster_lang":"ja","backdrop_lang":"none"}', "utf-8")
    return eng


def test_old_ranks_migrate_and_new_selection_roundtrip(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    eng._cover_prefs_file().write_text(
        json.dumps(
            {
                "ranks": {"poster": {"ja": 10, "zh": 2}, "backdrop": {"none": 4}},
                "overrides": {},
                "schemes": {"旧方案": {"ranks": {"poster": {"ja": 7}}, "overrides": {}}},
            },
            ensure_ascii=False,
        ),
        "utf-8",
    )
    prefs = eng.cover_prefs()
    assert prefs["version"] == 2
    assert prefs["selection"]["poster"]["ja"]["mode"] == "fixed"
    assert prefs["selection"]["poster"]["ja"]["rank"] == 10
    assert prefs["selection"]["poster"]["zh"]["rank"] == 2
    assert prefs["selection"]["backdrop"]["none"]["rank"] == 4
    assert prefs["schemes"]["旧方案"]["selection"]["poster"]["ja"]["rank"] == 7

    async def run():
        selection = {
            "poster": {
                "ja": {"mode": "top_random", "rank": 1, "top": 6, "picks": []},
                "zh": {"mode": "custom_random", "rank": 1, "top": 10, "picks": [2, 5, 9]},
            }
        }
        res = await eng.set_cover_selection(selection)
        assert res["prefs"]["selection"]["poster"]["ja"]["mode"] == "top_random"
        assert res["prefs"]["selection"]["poster"]["ja"]["top"] == 6
        assert res["prefs"]["selection"]["poster"]["zh"]["picks"] == [2, 5, 9]
        assert res["prefs"]["selection"]["backdrop"]["none"]["rank"] == 4

        with pytest.raises(ServiceError):
            await eng.set_cover_selection({"poster": {"ja": {"mode": "custom_random", "picks": []}}})
        with pytest.raises(ServiceError):
            await eng.set_cover_selection({"poster": {"ja": {"mode": "fixed", "rank": 11}}})
        with pytest.raises(ServiceError):
            await eng.set_cover_selection({"poster": {"ja": {"mode": "nope"}}})

    asyncio.run(run())


def test_selection_strategy_fixed_top_and_custom_are_stable(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    prefs = eng._tmdb_prefs()
    choices = [f"/ja{i}.jpg" for i in range(1, 11)]
    item = {"bgm": 42, "poster_langs": {"ja": choices[0]}, "poster_choices": {"ja": choices}}
    # 固定第 10 张
    cover = eng.cover_prefs()
    cover["selection"]["poster"]["ja"] = {"mode": "fixed", "rank": 10, "top": 10, "picks": []}
    cover["ranks"] = eng._selection_ranks(cover["selection"])
    eng._save_cover_prefs(cover)
    assert eng._apply_image_prefs(item, prefs)["poster"] == "/ja10.jpg"

    # 前 3 张随机，结果稳定且落在前 3 张
    cover = eng.cover_prefs()
    cover["selection"]["poster"]["ja"] = {"mode": "top_random", "rank": 1, "top": 3, "picks": []}
    cover["ranks"] = eng._selection_ranks(cover["selection"])
    eng._save_cover_prefs(cover)
    got = [eng._apply_image_prefs(item, prefs)["poster"] for _ in range(5)]
    assert len(set(got)) == 1 and got[0] in choices[:3]
    # 不同作品可以有不同结果（至少多个作品里不全相同；用 200 个作品验证分布）
    picks = set()
    for bgm in range(1, 201):
        picks.add(eng._apply_image_prefs({**item, "bgm": bgm}, prefs)["poster"])
    assert len(picks) == 3

    # 自选 2/5/9 随机，结果稳定且属于自选集合
    cover = eng.cover_prefs()
    cover["selection"]["poster"]["ja"] = {"mode": "custom_random", "rank": 1, "top": 10, "picks": [2, 5, 9]}
    cover["ranks"] = eng._selection_ranks(cover["selection"])
    eng._save_cover_prefs(cover)
    got2 = eng._apply_image_prefs(item, prefs)["poster"]
    assert got2 in {"/ja2.jpg", "/ja5.jpg", "/ja9.jpg"}
    assert got2 == eng._apply_image_prefs(item, prefs)["poster"]

    # 自定义选择第 10 张但回退语言只有 2 张时，不越界
    fallback = {"bgm": 42, "poster_langs": {"zh": "/zh1.jpg"}, "poster_choices": {"zh": ["/zh1.jpg", "/zh2.jpg"]}}
    cover = eng.cover_prefs()
    cover["selection"]["poster"]["ja"] = {"mode": "custom_random", "rank": 1, "top": 10, "picks": [10]}
    cover["ranks"] = eng._selection_ranks(cover["selection"])
    eng._save_cover_prefs(cover)
    # 日文选择 10，但 ja 无候选 → 回退 zh（zh 自选为空则取第 1 张）
    assert eng._apply_image_prefs(fallback, prefs)["poster"] == "/zh1.jpg"


def test_scheme_keeps_collection_toggle_and_search_candidates(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    eng.META_DIR.mkdir(parents=True, exist_ok=True)
    (eng.META_DIR / "index.json").write_text(
        json.dumps(
            {
                "items": {
                    "101": {
                        "bgm": 101,
                        "name": "葬送のフリーレン",
                        "name_cn": "葬送的芙莉莲",
                        "date": "2023-09-29",
                        "score": 8.8,
                        "poster": "/p101.jpg",
                        "tmdb": [{"kind": "tv", "id": 123, "season": 1}],
                    },
                    "102": {
                        "bgm": 102,
                        "name": "ONE PIECE",
                        "name_cn": "海贼王",
                        "date": "1999-10-20",
                        "score": 8.1,
                        "poster": "/p102.jpg",
                        "tmdb": [],
                    },
                }
            },
            ensure_ascii=False,
        ),
        "utf-8",
    )

    async def run():
        res = await eng.cover_search("芙莉莲")
        assert res["items"][0]["bgm"] == 101
        assert res["items"][0]["name_cn"] == "葬送的芙莉莲"
        assert res["items"][0]["mapped"] is True
        assert res["items"][0]["tmdb"][0]["id"] == 123
        assert (await eng.cover_search("onepiece"))["items"][0]["bgm"] == 102

        toggle = await eng.set_collection_cover_source(True)
        assert toggle["collection_use_tmdb"] is True
        sel = {"poster": {"ja": {"mode": "top_random", "top": 4, "picks": []}}}
        await eng.set_cover_selection(sel)
        await eng.save_cover_scheme("随机方案")
        await eng.set_cover_selection({"poster": {"ja": {"mode": "fixed", "rank": 3}}})
        applied = await eng.apply_cover_scheme("随机方案")
        assert applied["prefs"]["selection"]["poster"]["ja"]["mode"] == "top_random"
        assert applied["prefs"]["collection_use_tmdb"] is True

    asyncio.run(run())


def test_collection_poster_toggle_and_bangumi_rows(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    eng.META_DIR.mkdir(parents=True, exist_ok=True)
    (eng.META_DIR / "index.json").write_text(
        json.dumps(
            {
                "items": {
                    "101": {
                        "bgm": 101,
                        "name": "作品A",
                        "name_cn": "作品A",
                        "poster": "/old.jpg",
                        "poster_langs": {"ja": "/ja1.jpg"},
                        "poster_choices": {"ja": ["/ja1.jpg", "/ja2.jpg"]},
                        "poster_bgm": "https://bgm/cover.jpg",
                        "tmdb": [{"kind": "tv", "id": 1}],
                    },
                    "102": {
                        "bgm": 102,
                        "name": "作品B",
                        "name_cn": "作品B",
                        "poster": "/old-b.jpg",
                        "poster_langs": {"ja": "/bja1.jpg"},
                        "poster_bgm": "https://bgm/b.jpg",
                        "tmdb": [{"kind": "tv", "id": 2}],
                    },
                }
            },
            ensure_ascii=False,
        ),
        "utf-8",
    )
    svc = BangumiService(eng, path=tmp_path / "bangumi.json")
    svc._data["collections"] = {
        "101": {"type": 3, "rate": 8, "title": "作品A", "poster": "https://bgm/cover.jpg", "changed_at": "2026-01-02"},
        "102": {"type": 1, "rate": 0, "title": "作品B", "poster": "https://bgm/b.jpg", "changed_at": "2026-01-01"},
        "999": {"type": 2, "rate": 0, "title": "不在索引", "poster": "https://bgm/999.jpg", "changed_at": "2026-01-01"},
    }
    # 关闭：维持 BGM 海报
    rows = svc.list_collections()["items"]
    assert next(x for x in rows if x["bgm"] == 101)["poster"] == "https://bgm/cover.jpg"

    async def run():
        await eng.set_collection_cover_source(True)
        # 开启后：101 命中 TMDB；没有候选的 999 保留原 BGM 海报
        got = {r["bgm"]: r["poster"] for r in svc.list_collections()["items"]}
        assert got[101] == "/ja1.jpg"
        assert got[102] == "/bja1.jpg"
        assert got[999] == "https://bgm/999.jpg"

        # 详情同样解析
        assert svc.get_collection(101)["item"]["poster"] == "/ja1.jpg"

        await eng.set_collection_cover_source(False)
        assert svc.get_collection(101)["item"]["poster"] == "https://bgm/cover.jpg"

    asyncio.run(run())