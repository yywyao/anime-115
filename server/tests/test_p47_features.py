import asyncio
import importlib.util
import json
import logging
import sqlite3
import sys
import time
from pathlib import Path

from anime115.runtime import Ctx, Settings
from anime115.store import FileKV
from anime115.service import engine as engine_mod
from anime115.service.bangumi_router import build_bangumi_router
from anime115.service.engine import Engine


def _load_collector(tmp_path, monkeypatch, name="collector_v3_p47"):
    monkeypatch.setenv("ANIME115_COLLECTOR_DIR", str(tmp_path / "collector"))
    monkeypatch.setenv("ANIME115_STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setenv("ANIME115_COLLECTOR_DB", str(tmp_path / "collector" / "index.sqlite"))
    path = Path(__file__).resolve().parents[2] / "collector" / "collector_v3.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _make_engine(tmp_path, monkeypatch):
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
    eng.META_DIR.mkdir(parents=True, exist_ok=True)
    eng.RELEASES_DIR.mkdir(parents=True, exist_ok=True)
    return eng


def test_region_not_misclassified_by_theme_or_stray_tag(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    yaowu = {"tags": [{"name": n} for n in ("中国风", "中华风", "日本", "轻小说改")], "infobox": []}
    jackie = {"tags": [{"name": n} for n in ("国产", "欧美", "美国", "美国动画", "美漫")], "infobox": []}
    cn = {"tags": [{"name": "国产"}, {"name": "中国动画"}], "infobox": []}
    assert mod._subject_region(yaowu) == "jp"
    assert mod._subject_region(jackie) == "us"
    assert mod._subject_region(cn) == "cn"


def test_title_variants_include_infobox_aliases(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    subject = {
        "name_cn": "成龙历险记 第四季",
        "name": "成龙历险记 第四季",
        "infobox": [{"key": "别名", "value": [{"v": "Jackie Chan Adventures"}]}],
    }
    variants = mod._title_variants(subject, {})
    assert "成龙历险记 第四季" in variants
    assert "成龙历险记" in variants
    assert "Jackie Chan Adventures" in variants


def test_attempt_due_cooldown_and_completion_rules(tmp_path, monkeypatch):
    mod = _load_collector(tmp_path, monkeypatch)
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE sync_progress (key TEXT PRIMARY KEY, value TEXT, updated_at INTEGER)")
    db.execute("CREATE TABLE airing (bgm INTEGER PRIMARY KEY)")
    now = int(time.time())
    assert mod._attempt_due(db, "map_retry:1", 1800, now) is True
    assert mod._attempt_due(db, "map_retry:1", 1800, now + 60) is False
    assert mod._attempt_due(db, "map_retry:1", 1800, now + 1801) is True
    assert mod._rss_synced({"wrote": False, "newest": 0}, [4106]) is False
    assert mod._rss_synced({"wrote": True, "newest": 0}, [4106]) is True
    assert mod._rss_synced({"wrote": True, "newest": 0}, []) is False

    complete = {
        "characters": [{"id": 1}], "relations": [{"id": 2}],
        "tmdb": [{"kind": "tv", "id": 240}], "ratings": {"tmdb": 8.1},
        "mikan": [4106], "persons": [{"id": 3}],
    }
    assert mod.meta_needs_completion(db, 1, complete) is False
    missing_chars = {**complete, "characters": []}
    assert mod.meta_needs_completion(db, 1, missing_chars) is True
    db.execute("INSERT INTO airing(bgm) VALUES(568244)")
    assert mod.meta_needs_completion(db, 568244, {**complete, "mikan": []}) is True
    assert mod.meta_needs_completion(db, 568244, complete) is False


def test_engine_meta_merges_fresh_index_and_releases_pending(tmp_path, monkeypatch):
    eng = _make_engine(tmp_path, monkeypatch)
    # This case must exercise a pending catalogue even when the live RSS feed has entries.
    async def empty_feed(url):
        assert 'bangumiId=4106' in url
        return []
    monkeypatch.setattr(eng, "fetch_rss", empty_feed)
    meta = {
        "bgm": 568244, "name": "薬屋のひとりごと 第3期", "name_cn": "药屋少女的呢喃 第三季",
        "subject": {"tags": []}, "characters": [], "persons": [], "relations": [],
        "tmdb": [], "mikan": [], "images": {}, "ratings": {"bgm": 7.3},
    }
    (eng.META_DIR / "568244.json").write_text(json.dumps(meta, ensure_ascii=False), "utf-8")
    index = {
        "items": {
            "568244": {
                "name_cn": "药屋少女的呢喃 第三季", "name": "薬屋のひとりごと 第3期",
                "air_weekday": 5, "region": "jp", "mikan": [4106], "has_res": True,
                "tmdb": [{"kind": "tv", "id": 220542, "season": 1}],
                "ratings": {"bgm": 7.3, "tmdb": 8.7},
            }
        }
    }
    (eng.META_DIR / "index.json").write_text(json.dumps(index, ensure_ascii=False), "utf-8")

    async def run():
        merged = await eng.bgm_meta(568244)
        assert merged["region"] == "jp"
        assert merged["mikan"] == [4106]
        assert merged["has_res"] is True
        rel = await eng.releases(568244)
        assert rel["pending"] is True and rel["mikan"] == [4106]

    asyncio.run(run())


def test_collections_status_map_route_not_shadowed_by_bgm_route():
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    class FakeSvc:
        def is_bound(self):
            return True

        def collection_status_map(self):
            return {"items": {"334401": {"type": 3, "rate": 8}}}

        def get_collection(self, bgm: int):
            return {"bound": True, "item": {"bgm": bgm, "type": 3, "rate": 8}}

    app = FastAPI()
    app.include_router(build_bangumi_router(FakeSvc()), prefix="/api/v1/anime115/bangumi")
    r = TestClient(app).get("/api/v1/anime115/bangumi/collections/status-map")
    assert r.status_code == 200
    body = r.json()
    assert body["bound"] is True
    assert body["items"]["334401"] == {"type": 3, "rate": 8}
