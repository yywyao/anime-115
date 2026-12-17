import asyncio
import json
import logging

import pytest

from anime115.runtime import Ctx, Settings
from anime115.store import FileKV
from anime115.service import engine as engine_mod
from anime115.service.engine import Engine


def make_engine(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_mod, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(engine_mod, "POSTER_CACHE", tmp_path / "posters")
    kv = FileKV(tmp_path / "kv.json")
    ctx = Ctx(kv, Settings(transfer_limit=2), logging.getLogger("test.rules"))
    eng = Engine(ctx)
    eng.META_DIR = tmp_path / "meta"
    eng.RELEASES_DIR = tmp_path / "releases"
    eng.SCOPE_FILE = tmp_path / "scope.json"
    eng.TMDB_FILE = tmp_path / "tmdb_key"
    eng.GROUP_RANK_FILE = tmp_path / "group_rank.json"
    return eng


def test_rule_include_exclude_regex_case_insensitive(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    rule = eng._norm_rule(
        {
            "name": "正则规则",
            "groups": ["ANi"],
            "resolutions": ["1080p"],
            "include": ["1080[Pp]"],
            "exclude": ["\\d+-\\d+", "[Bb]aha"],
        },
        0,
    )
    items = [
        {"title": "[ANi] 某番 - 01 [1080p]", "group": "ANi", "resolution": "1080p", "subtitle": "CHS", "subtitle_tags": ["简中"]},
        {"title": "[ANi] 某番 [01-12] [1080p]", "group": "ANi", "resolution": "1080p", "subtitle": "CHS", "subtitle_tags": ["简中"]},
        {"title": "[ANi] 某番 - 02 [720p]", "group": "ANi", "resolution": "720p", "subtitle": "CHS", "subtitle_tags": ["简中"]},
        {"title": "[ANi] 某番 - 03 [1080P]", "group": "ANi", "resolution": "1080p", "subtitle": "CHS", "subtitle_tags": ["简中"], "group_alt": "baha"},
    ]
    # 第 3 条被分辨率过滤；第 2 条被合集排除；第 4 条标题无 baha 保留；第 1 条命中
    assert eng._pick_from_rule(items, rule) == ("ANi", "1080p")

    only_exclude = eng._norm_rule({"name": "排除", "exclude": ["[Bb]aha"]}, 1)
    baha = [{"title": "[ANi] 某番 - 03 [1080P][Baha]", "group": "ANi", "resolution": "1080p"}]
    assert eng._pick_from_rule(baha, only_exclude) is None

    include_only = eng._norm_rule({"name": "包含", "include": ["简中|CHS"]}, 2)
    assert eng._pick_from_rule([{"title": "某番 1080p CHS", "group": "G", "resolution": "1080p"}], include_only) == ("G", "1080p")
    assert eng._pick_from_rule([{"title": "某番 1080p CHT", "group": "G", "resolution": "1080p"}], include_only) is None

    # 旧式纯文本排除仍可用
    legacy = eng._norm_rule({"name": "旧规则", "exclude": ["合集"]}, 3)
    assert eng._pick_from_rule([{"title": "某番 合集 1080p", "group": "G", "resolution": "1080p"}], legacy) is None


def test_rule_regex_validation_and_roundtrip(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)

    async def run():
        with pytest.raises(Exception) as ei:
            await eng.save_rule({"name": "坏规则", "include": ["("]})
        assert "正则" in str(ei.value)

        saved = await eng.save_rule({"name": "好规则", "include": ["1080[Pp]"], "exclude": ["720"]})
        assert saved["rule"]["include"] == ["1080[Pp]"]
        assert saved["rule"]["exclude"] == ["720"]
        items = await eng.get_rules()
        assert items[0]["include"] == ["1080[Pp]"]
        assert items[0]["exclude"] == ["720"]

    asyncio.run(run())


def test_bgm_meta_passes_region_from_index(monkeypatch, tmp_path):
    eng = make_engine(tmp_path, monkeypatch)
    eng.META_DIR.mkdir(parents=True, exist_ok=True)
    (eng.META_DIR / "900.json").write_text(
        json.dumps({"bgm": 900, "name": "国产动画", "subject": {"name": "国产动画", "tags": [{"name": "国产"}]}}),
        "utf-8",
    )
    (eng.META_DIR / "index.json").write_text(
        json.dumps({"items": {"900": {"region": "cn", "has_res": False}}}),
        "utf-8",
    )

    async def run():
        data = await eng.bgm_meta(900)
        assert data["region"] == "cn"
        assert data["has_res"] is False

    asyncio.run(run())