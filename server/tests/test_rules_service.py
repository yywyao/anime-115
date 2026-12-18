"""RuleService 单测：不启动 Engine，直接用内存 KV。"""

import asyncio

import pytest

from anime115.service.clients import ServiceError
from anime115.service.rules_service import RuleService


class FakeKV:
    def __init__(self, data=None):
        self.data = dict(data or {})

    async def get(self, key):
        return self.data.get(key)

    async def set(self, key, value):
        self.data[key] = value


def test_norm_rule_defaults_and_dedup():
    rec = RuleService.norm_rule({"name": "  默认  ", "groups": ["A", " A ", "B"], "resolutions": ["2160p", "1080P", "720p"]})
    assert rec["name"] == "默认"
    assert rec["groups"] == ["A", "B"]
    assert rec["resolutions"] == ["1080p", "720p"]
    assert rec["limit_mode"] == "new"
    assert rec["recent_n"] == 1
    assert rec["enabled"] is True
    assert len(rec["id"]) == 10


def test_norm_rule_clamps_recent_n_and_priority():
    rec = RuleService.norm_rule({"name": "x", "recent_n": 99, "priority": "bad"}, 3)
    assert rec["recent_n"] == 30
    assert rec["priority"] == 4


def test_save_sort_delete_reorder():
    async def run():
        kv = FakeKV()
        svc = RuleService(kv)
        await svc.save_rule({"name": "B", "priority": 2})
        await svc.save_rule({"name": "A", "priority": 1})
        rules = await svc.get_rules()
        assert [r["name"] for r in rules] == ["A", "B"]

        # 相同优先级自动排到最后
        res = await svc.save_rule({"name": "C", "priority": 1})
        assert [r["name"] for r in res["items"]] == ["A", "B", "C"]

        rid = next(r["id"] for r in res["items"] if r["name"] == "C")
        out = await svc.delete_rule(rid)
        assert out["ok"] is True
        assert [r["name"] for r in out["items"]] == ["A", "B"]

        ids = [r["id"] for r in out["items"]]
        reordered = await svc.reorder_rules(list(reversed(ids)))
        assert [r["name"] for r in reordered["items"]] == ["B", "A"]

    asyncio.run(run())


def test_invalid_regex_rejected_without_writing():
    async def run():
        kv = FakeKV()
        svc = RuleService(kv)
        with pytest.raises(ServiceError):
            await svc.save_rule({"name": "坏规则", "include": ["("]})
        assert await kv.get("rules") is None

    asyncio.run(run())


def test_pick_from_rule_prefers_group_and_resolution():
    rule = RuleService.norm_rule({"name": "r", "groups": ["ANi"], "resolutions": ["1080p"]})
    items = [
        {"title": "Show - 01 [1080p]", "group": "Other", "resolution": "1080p"},
        {"title": "Show - 01 [1080p]", "group": "ANi", "resolution": "1080p"},
        {"title": "Show - 01 [720p]", "group": "ANi", "resolution": "720p"},
    ]
    assert RuleService.pick_from_rule(items, rule) == ("ANi", "1080p")


def test_pick_from_rule_include_exclude():
    inc = RuleService.norm_rule({"name": "含", "include": ["简中|CHS"]})
    exc = RuleService.norm_rule({"name": "排", "exclude": ["合集"]})
    rows = [{"title": "某番 1080p CHS", "group": "G", "resolution": "1080p"}]
    assert RuleService.pick_from_rule(rows, inc) == ("G", "1080p")
    assert RuleService.pick_from_rule(rows, exc) == ("G", "1080p")
    assert RuleService.pick_from_rule([{"title": "某番 合集 1080p", "group": "G", "resolution": "1080p"}], exc) is None


def test_pick_from_rule_without_groups_takes_latest():
    rule = RuleService.norm_rule({"name": "r"})
    items = [
        {"title": "Show - 01 [1080p]", "group": "G1", "resolution": "1080p", "pub": "2026-01-01", "episode": 1},
        {"title": "Show - 02 [1080p]", "group": "G2", "resolution": "1080p", "pub": "2026-01-08", "episode": 2},
    ]
    assert RuleService.pick_from_rule(items, rule) == ("G2", "1080p")