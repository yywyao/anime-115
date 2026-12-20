"""离线转存回归。所有账号、目录、RSS、任务均为临时模拟数据。"""
import asyncio
import json
import logging
import os
from pathlib import Path

import httpx
import pytest

from anime115 import net
from anime115.runtime import Ctx, Settings
from anime115.service import engine as engine_mod
from anime115.service.clients import OfflineRejected, PanClient, ServiceError
from anime115.service.engine import Engine
from anime115.service.jobs import JobStore
from anime115.store import FileKV


FOLDER = "/115/anime/Orion"


def release(ep, group="G"):
    return {"title": f"[{group}] Orion - {ep:02d} [1080p]", "torrent": f"magnet:?xt=urn:btih:test{ep}",
            "size": 123, "resolution": "1080p", "group": group}


def file(name, size=123):
    return {"name": name, "size": size, "is_dir": False}


class Panel:
    def __init__(self):
        self.calls = []
        self.errors = {}
        self.tree = {
            "/115": [{"name": "anime", "is_dir": True}],
            "/115/anime": [{"name": "Orion", "is_dir": True}],
            FOLDER: [],
        }
        self.renamed = []

    async def fs_list(self, path, **_):
        return [dict(r) for r in self.tree[path]]

    async def add_offline(self, path, urls, tool):
        assert path == FOLDER
        self.calls.append(urls[0])
        number = len(self.calls)
        await asyncio.sleep(0)
        if number in self.errors:
            raise self.errors[number]
        return f"task{number}"

    async def fs_rename(self, path, new_name):
        parent, name = path.rsplit("/", 1)
        row = next(r for r in self.tree[parent] if r["name"] == name)
        self.renamed.append((name, new_name))
        row["name"] = new_name


@pytest.fixture
def demo(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_mod, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(engine_mod, "POSTER_CACHE", tmp_path / "posters")
    monkeypatch.setattr(engine_mod.urlguard, "validate_url", lambda *_: "example.invalid")
    kv = FileKV(tmp_path / "kv.json")
    e = Engine(Ctx(kv, Settings(), logging.getLogger("test.safety")))
    e.META_DIR = tmp_path / "meta"
    e.META_DIR.mkdir()
    panel = Panel()

    async def active():
        return panel

    async def init():
        await kv.set("cookie", "dummy")
        await kv.set("root", {"path": "anime"})
        await kv.set("offline_tool", "dummy")

    asyncio.run(init())
    monkeypatch.setattr(e, "active", active)
    monkeypatch.setattr(e, "_notify_bg", lambda *_args, **_kwargs: None)
    try:
        yield e, panel
    finally:
        e.jobs.close()


async def submit(e, *targets):
    return await e._submit_targets(list(targets), series="Orion", season=1)


def test_two_clients_submit_once_and_other_season_is_distinct(demo):
    e, panel = demo

    async def scenario():
        a, b = await asyncio.gather(submit(e, release(1)), submit(e, release(1)))
        assert len(panel.calls) == 1 and a["submitted"] + b["submitted"] == 1
        assert len(await e.kv.get("pending")) == 1
        assert not await e._fresh_items([release(1)], series="Orion", season=1)
        assert await e._fresh_items([release(1)], series="Orion", season=2)
        assert await e._fresh_items([release(1)], series="Other", season=1)
        await submit(e, {**release(1, "Z"), "torrent": "magnet:?xt=other"})
        assert len(panel.calls) == 1  # 集号相同且仍在处理
        another = JobStore(e.jobs.path)
        try:
            jid, _ = another.claim_transfer(series="Orion", season=1, key="alt", entry=release(1, "Z"))
            assert not jid
        finally:
            another.close()

    asyncio.run(scenario())


def test_timeout_restart_lag_then_confirm_once(demo, monkeypatch):
    e, panel = demo
    panel.errors[1] = TimeoutError("connection lost")

    async def scenario():
        result = await submit(e, release(5))
        assert not result["ok"] and result["uncertain"] == 1 and result["failed"] == 0
        uid = result["results"][0]["tid"]
        e.jobs.close()
        e.jobs = JobStore(e.jobs.path)
        await e.poll_once()
        assert e.jobs.get_by_tid(uid)["state"] == "uncertain"
        snapshot = await e.tasks()
        assert snapshot["counts"]["uncertain"] == 1
        assert snapshot["items"][0]["tid"] == uid
        with pytest.raises(ServiceError, match="待核对"):
            await e.retry_task(uid)
        with pytest.raises(ServiceError, match="待核对"):
            await e.drop_task(uid)
        assert (await submit(e, release(5)))["uncertain"] == 1
        panel.tree[FOLDER].append(file(release(5)["title"] + ".mkv", size=33))
        e._next_reconcile = 0
        await e.poll_once()
        assert e.jobs.get_by_tid(uid)["state"] == "uncertain"
        panel.tree[FOLDER][0]["size"] = 123
        e._next_reconcile = 0
        await e.poll_once()
        assert e.jobs.get_by_tid(uid)["state"] == "done"
        assert (await e.tasks())["counts"]["done"] == 1
        assert not (await submit(e, release(5)))["submitted"]
        assert len(panel.calls) == 1 and not panel.renamed

    asyncio.run(scenario())


def test_interrupted_startup_recovers_without_resubmitting(demo):
    e, panel = demo

    async def scenario():
        for ep in [3, 6]:
            item = release(ep)
            item.update(key=e._key(item["title"]), series="Orion", season=1, panel="alist", folder=FOLDER)
            jid, _ = e.jobs.claim_transfer(series="Orion", season=1, key=item["key"], entry=item)
            if ep == 6:
                e.jobs.mark_submitted(jid, tid="xyz", entry=item)
        await e.start()
        await e.stop()
        assert e.jobs.counts()["uncertain"] == 1
        assert [x["tid"] for x in await e.kv.get("pending")] == ["xyz"]
        assert not (await submit(e, release(3), release(6)))["submitted"]
        assert not panel.calls

    asyncio.run(scenario())


def test_partial_subscription_and_retry_only_failed_item(demo, monkeypatch):
    e, panel = demo
    panel.errors[2] = OfflineRejected("任务被拒")
    rows = [release(n) for n in [5, 4, 3, 2, 1]]

    async def fake_rss(_):
        return rows

    monkeypatch.setattr(e, "fetch_rss", fake_rss)
    monkeypatch.setattr(e, "_bgm_finished", lambda _: True)

    async def scenario():
        s = await e.subscribe(rss_url="https://example.invalid/rss", title="Orion", limit=2)
        assert s["saved"] and s["ended"] and not s["ok"]
        assert s["transfer"]["partial"] and s["subscription"]["total"] == 1
        assert len(panel.calls) == 2
        failed_id = s["transfer"]["results"][1]["tid"]
        assert (await e.retry_task(failed_id))["tid"] == "task3"
        assert panel.calls == [rows[n]["torrent"] for n in [0, 1, 1]]
        assert (await e.check_subscription(s["subscription"]["id"]))["submitted"] == 0
        assert len(panel.calls) == 3
        rows.insert(0, release(6))
        assert (await e.check_subscription(s["subscription"]["id"]))["submitted"] == 1
        assert panel.calls[-1] == release(6)["torrent"]
        assert (await e.tasks())["counts"]["failed"] == 0

    asyncio.run(scenario())


def test_subscription_saved_when_feed_fails(demo, monkeypatch):
    e, panel = demo

    async def broken(_):
        raise ServiceError("模拟 RSS 超时")

    monkeypatch.setattr(e, "fetch_rss", broken)
    result = asyncio.run(e.subscribe(rss_url="https://example.invalid/rss", title="Orion"))
    assert not result["ok"] and result["saved"] and result["created"]
    assert "模拟 RSS 超时" in result["subscription"]["last_error"]
    assert not panel.calls


def test_no_prior_file_changes_and_no_retry_of_successful_transfer(demo):
    e, panel = demo
    original = release(3)["title"] + ".mp4"
    prior = file(original)
    panel.tree[FOLDER].append(prior)

    async def scenario():
        result = await submit(e, release(3))
        tid = result["results"][0]["tid"]
        new_name = release(3)["title"] + ".mkv"
        conflict = "[G] Orion - S01E03 [CHS-JP] [1080p].mkv"
        panel.tree[FOLDER].extend([file(new_name), file(conflict), file("[Other] Orion - 03.mkv")])

        async def completed(_):
            return {"state": 2}

        panel.task_info = completed
        await e.poll_once()
        assert e.jobs.get_by_tid(tid)["state"] == "rename_failed"
        assert prior["name"] == original and not panel.renamed
        panel.tree[FOLDER].remove(file(conflict))
        assert (await e.retry_task(tid))["action"] == "rename"
        assert panel.renamed == [(new_name, conflict)] and len(panel.calls) == 1
        with pytest.raises(ServiceError):
            await e.retry_task(tid)
        assert len(panel.calls) == 1

    asyncio.run(scenario())


def test_pending_arrivals_survive_poll(demo):
    e, panel = demo

    async def scenario():
        await submit(e, release(1))

        async def polling(tid):
            assert tid == "task1"
            await submit(e, release(2))
            return {"state": 3}

        panel.task_info = polling
        await e.poll_once()
        assert [r["tid"] for r in await e.kv.get("pending")] == ["task2"]
        assert [r["tid"] for r in await e.kv.get("history")] == ["task1"]

    asyncio.run(scenario())


def test_side_effecting_calls_do_not_retry(monkeypatch, tmp_path):
    calls = []

    def handler(req):
        calls.append(req)
        raise httpx.ReadTimeout("no response", request=req)

    hub = net.AsyncHub(tmp_path / "http.sqlite", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(net, "get_hub", lambda: hub)

    async def scenario():
        client = PanClient("alist", "https://example.invalid", "", "")
        with pytest.raises(ServiceError):
            await client.add_offline("/test", ["magnet:?xt=demo"], "115")
        await hub.aclose()

    asyncio.run(scenario())
    assert len(calls) == 1


def test_index_snapshot_replaced_without_mutating_shared_data(demo):
    e, _ = demo
    path = e.META_DIR / "index.json"
    obj = {"items": {"1": {"bgm": 1, "name": "A", "genres": ["B"], "mikan": [3]}}}
    (e.META_DIR / "1.json").write_text('{"bgm":1,"name":"A"}', encoding="utf-8")
    path.write_text(json.dumps(obj), encoding="utf-8")
    old_stat = path.stat()
    first = e._load_index()
    assert e._load_index() is first
    assert e._load_search_index()[0][0]["raw"] is first["1"]
    merged = asyncio.run(e.bgm_meta(1))
    merged["mikan"].append(5)
    merged["genres"].clear()
    assert e._load_index() == obj["items"]
    tmp = path.with_suffix(".tmp")
    obj["items"]["1"]["name"] = "Z"
    tmp.write_text(json.dumps(obj), encoding="utf-8")
    os.utime(tmp, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))
    os.replace(tmp, path)
    assert e._load_index()["1"]["name"] == "Z"
    assert e._load_search_index()[1][1]["name"] == "Z"
    path.write_text("{", encoding="utf-8")
    assert not e._load_index()
    assert e._load_search_index() == ([], {})
