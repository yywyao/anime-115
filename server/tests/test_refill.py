"""补齐全程使用临时 KV、SQLite 和假面板，不接触真实网盘。"""
import asyncio
import json
from functools import wraps
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastapi import FastAPI
from pydantic import ValidationError

from anime115.runtime import Ctx, Settings
from anime115.service import engine as engine_mod
from anime115.service.clients import OfflineRejected, Pan115, PanClient, ServiceError
from anime115.service.refill import (
    RecheckRequired, RefillRequest, RefillService, RefillSubmit, _file_span,
)
from anime115.service.router import build_router
from anime115.store import FileKV


def run_async(fn):
    @wraps(fn)
    def run(*args, **kwargs):
        return asyncio.run(fn(*args, **kwargs))
    return run


ROOT = "/115/anime"
NAME = "深空列车"
FOLDER = ROOT + "/" + NAME
QUERY = RefillRequest(bgm=7, season=2)


def row(name, directory=False, size=1000):
    return {"name": name, "is_dir": directory, "size": size}


def release(ep, end=None, *, season=2, group="晨星", resolution="1080p", subtitle="CHS,JP"):
    span = f"S{season:02d}E{ep:02d}" + (f"-{end:02d}" if end else "")
    return {
        "mikan": 42, "season": season, "episode": ep, "episode_end": end,
        "title": f"[{group}] {NAME} {span} [{resolution}] [{subtitle}]",
        "group": group, "resolution": resolution, "subtitle": subtitle, "size": 512,
        "torrent": f"https://fixture.invalid/{group}/{span}.torrent",
    }


class FakePanel:
    def __init__(self):
        self.tree = {
            "/115": [row("anime", True)],
            ROOT: [row(NAME, True)],
            FOLDER: [row("S02E01.mkv"), row("S02E02.mp4")],
        }
        self.reads = []
        self.writes = []
        self.failure = None

    async def fs_list(self, path, *, refresh=True):
        assert refresh is True
        self.reads.append(path)
        return [r.copy() for r in self.tree[path]]

    async def add_offline(self, folder, urls, tool):
        assert folder == FOLDER and len(urls) == 1
        self.writes.append(urls[0])
        if self.failure:
            raise self.failure
        return "task-" + str(len(self.writes))


@pytest.fixture()
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(engine_mod, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(engine_mod, "POSTER_CACHE", tmp_path / "posters")
    engine = engine_mod.Engine(Ctx(FileKV(tmp_path / "kv.json"), Settings()))
    panel = FakePanel()
    engine.panel_cache = "alist"
    engine.META_DIR = tmp_path / "meta"
    engine.RELEASES_DIR = tmp_path / "releases"
    engine.META_DIR.mkdir()
    engine.RELEASES_DIR.mkdir()
    meta = {"bgm": 7, "name_cn": NAME, "tmdb": [{"season": 2}], "subject": {"eps": 6},
            "air_weekday": None, "mikan": [42]}
    (engine.META_DIR / "7.json").write_text(json.dumps(meta), "utf-8")
    releases = engine.RELEASES_DIR / "7.json"
    releases.write_text(json.dumps({"title": NAME, "items": [release(i) for i in range(1, 7)]}), "utf-8")

    async def seed():
        for key, value in {
            "cookie": "fixture-only", "cookie_info": {"uid": "fixture"},
            "root": {"cid": "42", "path": "/anime"}, "root_input": "anime",
            "offline_tool": "fixture",
        }.items():
            await engine.kv.set(key, value)

    asyncio.run(seed())
    monkeypatch.setattr(engine, "active", AsyncMock(return_value=panel))
    monkeypatch.setattr(engine, "_normalize_target_url", AsyncMock(side_effect=lambda url: url))
    monkeypatch.setattr(engine, "_notify_bg", lambda *args, **kwargs: None)
    monkeypatch.setattr(engine, "fetch_rss", AsyncMock(side_effect=AssertionError("禁止访问外部网络")))
    yield SimpleNamespace(svc=RefillService(engine), engine=engine, panel=panel, releases=releases)
    engine.jobs._conn.close()


def confirm(preview, ids=None, query=QUERY):
    if ids is None:
        ids = [r["id"] for r in preview["items"] if r["selected"]]
    return RefillSubmit(**query.model_dump(), ids=ids, token=preview["token"])


@pytest.mark.parametrize("name,season,episodes", [
    ("[03].mp4", None, {3}), ("第3集.mkv", None, {3}), ("03-04.mp4", None, {3, 4}),
    ("深空列车.S02E07.mkv", 2, {7}), ("深空列车 第三季 第4集.mkv", 3, {4}),
    ("S02E05-E07.mp4", 2, {5, 6, 7}), ("SP01.mkv", None, set()),
    ("S01E03-S02E06.mkv", None, set()), ("深空列车 第3.5集.mp4", None, set()),
])
def test_video_numbers(name, season, episodes):
    assert _file_span(name) == (season, episodes)


@run_async
async def test_multiple_seasons_are_scoped_and_preview_never_writes(app):
    tree = app.panel.tree
    tree[FOLDER] += [row("Season 02", True), row("S01", True), row("S01E06.mkv"),
                     row("05.mkv"), row("S02E04.ass"), row("S02E06.mkv", size=0)]
    tree[FOLDER + "/Season 02"] = [row("[03].mp4")]
    before = json.dumps(tree)
    result = await app.svc.preview(QUERY)
    assert result["folder"] == FOLDER and result["total"] == 6
    assert result["present"] == [1, 2, 3] and result["missing"] == [4]
    assert len(result["unknown"]) == 2
    assert result["items"][0]["episodes"] == [4]
    assert not app.panel.writes and json.dumps(tree) == before
    assert FOLDER + "/S01" not in app.panel.reads
    assert await app.engine.kv.get("subscriptions") is None
    assert not app.engine.jobs.list_active_entries()


@run_async
async def test_mixed_seasons_keep_only_unambiguous_sources(app):
    meta_path = app.engine.META_DIR / "7.json"
    meta = json.loads(meta_path.read_text("utf-8"))
    meta["tmdb"].append({"season": 1})
    meta_path.write_text(json.dumps(meta), "utf-8")
    app.panel.tree[FOLDER] += [row("S01E03.mkv"), row("S02E04.wmv"), row("NCOP01.mp4"), row("05.mp4")]
    rows = [
        release(3), release(4), release(5), release(6, season=1),
        {**release(6), "season": None, "title": "[晨星] 深空列车 - 06 [1080p]"},
        {**release(6), "title": "[晨星] 深空列车 S00E06"},
        {**release(6), "title": "[晨星] 深空列车 S02E06.5"},
    ]
    app.releases.write_text(json.dumps({"items": rows}), "utf-8")
    preview = await app.svc.preview(QUERY)
    assert preview["total"] is None
    assert preview["present"] == [1, 2, 4]
    assert preview["missing"] == [3] and preview["unknown"]
    assert [it["episodes"] for it in preview["items"]] == [[3]]


@run_async
async def test_ledger_history_active_and_overlap_require_explicit_selection(app):
    app.releases.write_text(json.dumps({"items": [release(1, 3), release(4), release(5)]}), "utf-8")
    entry = {**release(4), "folder": FOLDER, "series": NAME, "tid": "old", "state": "done"}
    app.engine.jobs.migrate_entries([], [entry])
    await app.engine.kv.set("pending", [{**entry, **release(5), "state": "submitted", "tid": "new"}])
    preview = await app.svc.preview(QUERY)
    assert preview["missing"] == [3, 4, 6] and preview["unavailable"] == [6]
    assert preview["pending"] == [5]
    assert not any(x["selected"] for x in preview["items"])
    old, batch = preview["items"]
    assert old["restore"] == [4] and batch["overlap"] == [1, 2]
    result = await app.svc.submit(confirm(preview, [old["id"]]))
    assert result["ok"] and app.panel.writes == [release(4)["torrent"]]
    assert app.engine.jobs.done_entries(NAME, 2)[0]["tid"] == "old"
    assert app.engine.jobs.list_active_entries()[0]["refill_episodes"] == [4]
    assert (await app.svc.preview(QUERY))["pending"] == [4, 5]


@pytest.mark.parametrize("case", ["duplicate", "unreadable", "invalid_child", "conflict", "unrecognized", "wrong_account_dir"])
@run_async
async def test_uncertain_inventory_blocks_automatic_refill(app, case):
    tree = app.panel.tree
    if case == "duplicate":
        tree[ROOT].append(row(NAME, True))
    elif case == "unreadable":
        del tree[FOLDER]
    elif case == "invalid_child":
        tree[FOLDER].append(row("..", True))
    elif case == "conflict":
        await app.engine.kv.set("subscriptions", [{"series": NAME, "season": 2, "bgm": 9}])
    elif case == "unrecognized":
        tree[FOLDER].append(row("无法识别.mkv"))
    else:
        await app.engine.kv.set("root_input", "../anime")
        with pytest.raises(ServiceError):
            await app.svc.preview(QUERY)
        assert not app.panel.reads
        return
    preview = await app.svc.preview(QUERY)
    assert preview["unknown"] and not preview["items"] and not preview["missing"]
    assert not app.panel.writes


@run_async
async def test_filters_wrong_seasons_batch_and_duplicate_sources(app):
    rows = [release(3), release(3), release(3, 4), release(4, season=1),
            release(6, group="A"), release(5, subtitle="JP"), release(6, resolution="720p")]
    app.releases.write_text(json.dumps({"items": rows}), "utf-8")
    query = RefillRequest(bgm=7, season=2, group="晨星", resolution="1080p", subtitle="chs")
    preview = await app.svc.preview(query)
    a, b = preview["items"]
    assert a["selected"] and not b["selected"] and preview["unavailable"] == [5, 6]
    with pytest.raises(RecheckRequired, match="重叠"):
        await app.svc.submit(confirm(preview, [a["id"], b["id"]], query))
    assert app.panel.writes == []


@pytest.mark.parametrize("change", ["source", "file", "job", "uid", "cookie", "panel", "query", "expired", "tamper", "repeat"])
@run_async
async def test_recheck_before_submit_and_token_is_single_use(app, change):
    preview = await app.svc.preview(QUERY)
    req = confirm(preview)
    if change == "source":
        app.releases.write_text(json.dumps({"items": [release(3)]}), "utf-8")
    elif change == "file":
        app.panel.tree[FOLDER].append(row("S02E06.mkv"))
    elif change == "job":
        await app.engine.kv.set("pending", [{**release(3), "series": NAME}])
    elif change == "uid":
        await app.engine.kv.set("cookie_info", {"uid": "other"})
    elif change == "cookie":
        await app.engine.kv.set("cookie", "updated")
    elif change == "panel":
        app.engine.panel_cache = "openlist"
    elif change == "query":
        req.season = 1
    elif change == "expired":
        app.svc._tokens[req.token] = (0, "")
    elif change == "tamper":
        req.ids = ["fake"]
    else:
        req.ids.append(req.ids[0])
    with pytest.raises(RecheckRequired):
        await app.svc.submit(req)
    with pytest.raises(RecheckRequired):
        await app.svc.submit(confirm(preview))
    assert not app.panel.writes and not app.engine.jobs.list_active_entries()


@run_async
async def test_two_clients_one_batch_no_duplicate_files_or_subscriptions(app):
    before = json.dumps(app.panel.tree)
    a, b = await asyncio.gather(app.svc.preview(QUERY), app.svc.preview(QUERY))
    results = await asyncio.gather(app.svc.submit(confirm(a)), app.svc.submit(confirm(b)), return_exceptions=True)
    assert len([x for x in results if isinstance(x, RecheckRequired)]) == 1
    assert app.panel.writes == [release(i)["torrent"] for i in range(3, 7)]
    assert len(app.engine.jobs.list_active_entries()) == 4
    assert json.dumps(app.panel.tree) == before
    assert not await app.engine.kv.get("subscriptions")


@run_async
async def test_ambiguous_submit_is_not_retried_but_rejection_can_be_rechecked(app):
    app.panel.failure = TimeoutError()
    preview = await app.svc.preview(QUERY)
    r = await app.svc.submit(confirm(preview, [preview["items"][0]["id"]]))
    assert r["uncertain"] == 1
    app.panel.failure = OfflineRejected("模拟明确失败")
    preview = await app.svc.preview(QUERY)
    assert preview["missing"] == [4, 5, 6] and preview["unknown"]
    failed_id = preview["items"][0]["id"]
    r = await app.svc.submit(confirm(preview, [failed_id]))
    assert r["failed"] == 1
    app.panel.failure = None
    r = await app.svc.submit(confirm(await app.svc.preview(QUERY), [failed_id]))
    assert r["submitted"] == 1
    assert app.panel.writes == [release(i)["torrent"] for i in [3, 4, 4]]


@run_async
async def test_partial_success_rechecks_only_remaining_resource(app, monkeypatch):
    send = AsyncMock(side_effect=["done-3", OfflineRejected("失败"), "done-5", "done-6", "done-4"])
    monkeypatch.setattr(app.panel, "add_offline", send)
    result = await app.svc.submit(confirm(await app.svc.preview(QUERY)))
    assert result["partial"] and result["submitted"] == 3 and result["failed"] == 1
    preview = await app.svc.preview(QUERY)
    assert preview["pending"] == [3, 5, 6]
    assert preview["missing"] == [4]
    assert (await app.svc.submit(confirm(preview)))["submitted"] == 1
    assert send.await_count == 5 and send.await_args.args[1] == [release(4)["torrent"]]


@run_async
async def test_at_most_30_resources_and_no_client_supplied_destinations(app):
    app.releases.write_text(json.dumps({"items": [release(i) for i in range(1, 37)]}), "utf-8")
    preview = await app.svc.preview(QUERY)
    assert len(preview["items"]) == 34 and len(confirm(preview).ids) == 30
    assert preview["total"] is None and preview["warnings"]
    with pytest.raises(ValidationError):
        confirm(preview, [r["id"] for r in preview["items"]])
    with pytest.raises(ValidationError):
        RefillSubmit(**confirm(preview).model_dump(), folder="/115/other")


@run_async
async def test_http_preview_submit_conflict_and_kill_switch(app, monkeypatch):
    web = FastAPI()
    web.include_router(build_router(app.engine))

    async def wait_job(client, job_id):
        for _ in range(200):
            payload = (await client.get(f"/refill/jobs/{job_id}")).json()
            if payload["state"] in ("done", "failed"):
                return payload
            await asyncio.sleep(0.02)
        raise AssertionError("后台补齐任务超时")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url="http://test") as c:
        response = await c.post("/refill/preview", json=QUERY.model_dump())
        assert response.status_code == 200
        assert response.json()["state"] in ("queued", "running", "done")
        preview_job = await wait_job(c, response.json()["id"])
        assert preview_job["state"] == "done"
        assert "fixture-only" not in response.text and "torrent" not in response.text
        req = confirm(preview_job["result"])
        app.panel.tree[FOLDER].append(row("S02E04.mp4"))
        submit_job = (await c.post("/refill/submit", json=req.model_dump())).json()
        failed = await wait_job(c, submit_job["id"])
        assert failed["state"] == "failed" and failed["code"] == "recheck"
        monkeypatch.setenv("ANIME115_REFILL_ENABLED", "0")
        assert (await c.post("/refill/preview", json=QUERY.model_dump())).status_code == 409
        assert (await c.post("/refill/submit", json=req.model_dump())).status_code == 409
        assert not app.panel.writes


@run_async
async def test_http_refill_background_submit_success(app):
    web = FastAPI()
    web.include_router(build_router(app.engine))

    async def wait_job(client, job_id):
        for _ in range(200):
            payload = (await client.get(f"/refill/jobs/{job_id}")).json()
            if payload["state"] in ("done", "failed"):
                return payload
            await asyncio.sleep(0.02)
        raise AssertionError("后台补齐任务超时")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url="http://test") as c:
        preview_job = await wait_job(c, (await c.post("/refill/preview", json=QUERY.model_dump())).json()["id"])
        assert preview_job["state"] == "done"
        req = confirm(preview_job["result"])
        submit_job = await wait_job(c, (await c.post("/refill/submit", json=req.model_dump())).json()["id"])
        assert submit_job["state"] == "done"
        assert submit_job["result"]["ok"] and submit_job["result"]["submitted"] == 4
    assert app.panel.writes == [release(i)["torrent"] for i in (3, 4, 5, 6)]


@run_async
async def test_background_preview_merges_inflight_requests(app, monkeypatch):
    from anime115.service import refill as refill_mod
    original = refill_mod._build
    started, gate = asyncio.Event(), asyncio.Event()

    async def slow_build(engine, req):
        started.set()
        await gate.wait()
        return await original(engine, req)

    monkeypatch.setattr(refill_mod, "_build", slow_build)
    first = await app.svc.enqueue_preview(QUERY)
    second = await app.svc.enqueue_preview(QUERY)
    assert first["id"] == second["id"]
    await asyncio.wait_for(started.wait(), 2)
    gate.set()
    for _ in range(100):
        job = app.svc.job_status(first["id"])
        if job["state"] in ("done", "failed"):
            break
        await asyncio.sleep(0.02)
    assert job["state"] == "done" and job["result"]["ok"]


@run_async
async def test_background_job_center_store_cancel_and_retry(app):
    jobs = app.engine.jobs
    queued = jobs.create_bg("refill_preview", {"bgm": 7, "season": 2})
    listing = jobs.list_bg(limit=10)
    assert listing["total"] == 1 and listing["items"][0]["id"] == queued
    assert jobs.cancel_bg(queued) is True
    assert jobs.cancel_bg(queued) is False
    assert jobs.get_bg(queued)["state"] == "canceled"

    failed_preview = jobs.create_bg("refill_preview", {"bgm": 7, "season": 2})
    jobs.finish_bg(failed_preview, state="failed", error="timeout", error_kind="timeout")
    assert jobs.reset_bg(failed_preview, ("refill_preview",)) is True
    assert jobs.get_bg(failed_preview)["state"] == "queued"

    failed_submit = jobs.create_bg("refill_submit", {"bgm": 7, "season": 2, "title": "x"})
    jobs.finish_bg(failed_submit, state="failed", error="recheck", error_kind="recheck")
    assert jobs.reset_bg(failed_submit, ("refill_preview",)) is False
    assert jobs.get_bg(failed_submit)["state"] == "failed"


@run_async
async def test_http_slow_actions_are_background_jobs(app, monkeypatch):
    calls = []
    async def fake_submit(**kwargs):
        calls.append(("submit", kwargs))
        return {"ok": True, "submitted": 1, "results": []}
    async def fake_subscribe(**kwargs):
        calls.append(("subscribe", kwargs))
        return {"ok": True, "saved": True, "transfer": {"ok": True, "submitted": 1}}
    async def fake_check(sid=None):
        calls.append(("check", sid))
        return {"ok": True, "checked": 1, "submitted": 0, "details": []}
    monkeypatch.setattr(app.engine, "submit", fake_submit)
    monkeypatch.setattr(app.engine, "subscribe", fake_subscribe)
    monkeypatch.setattr(app.engine, "check_subscription", fake_check)

    web = FastAPI()
    web.include_router(build_router(app.engine))
    async def wait_job(c, jid):
        for _ in range(200):
            data = (await c.get(f"/jobs/{jid}")).json()
            if data["state"] in ("done", "failed", "canceled"):
                return data
            await asyncio.sleep(0.02)
        raise AssertionError("后台任务超时")

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url="http://test") as c:
        # 旧同步接口保持原返回结构，不能被旧缓存页面误判成后台 job
        legacy_t = (await c.post("/transfer", json={"title": "深空列车", "torrent_url": "https://fixture.invalid/a.torrent", "season": 2})).json()
        assert legacy_t["ok"] is True and "kind" not in legacy_t and legacy_t["submitted"] == 1
        legacy_s = (await c.post("/subscribe", json={"rss_url": "https://fixture.invalid/rss", "title": "深空列车"})).json()
        assert legacy_s["saved"] is True and "kind" not in legacy_s
        legacy_c = (await c.post("/subscriptions/check", json={"id": "s1"})).json()
        assert legacy_c["checked"] == 1 and "kind" not in legacy_c

        r = await c.post("/transfer/async", json={"title": "深空列车", "torrent_url": "https://fixture.invalid/a.torrent", "season": 2})
        assert r.status_code == 200 and r.json()["kind"] == "transfer"
        done = await wait_job(c, r.json()["id"])
        assert done["state"] == "done" and done["result"]["submitted"] == 1
        r = await c.post("/subscribe/async", json={"rss_url": "https://fixture.invalid/rss", "title": "深空列车"})
        done = await wait_job(c, r.json()["id"])
        assert done["state"] == "done" and done["result"]["saved"] is True
        r = await c.post("/subscriptions/check/async", json={"id": "s1"})
        done = await wait_job(c, r.json()["id"])
        assert done["state"] == "done" and done["result"]["checked"] == 1
        listing = (await c.get("/jobs?limit=10")).json()
        assert listing["ok"] and listing["total"] >= 3
        assert any(x["id"] == r.json()["id"] for x in listing["items"])
    assert [x[0] for x in calls] == ["submit", "subscribe", "check", "submit", "subscribe", "check"]


@run_async
async def test_rules_test_import_export_and_backup_endpoints(app):
    web = FastAPI()
    web.include_router(build_router(app.engine))
    await app.engine.kv.set("cookie", "must-not-export")
    await app.engine.kv.set("notify_cfg", {"token": "secret", "chat_id": "1", "enabled": True})
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url="http://test") as c:
        saved = await c.post("/rules", json={
            "id": "r1", "name": "雪飘 1080p", "enabled": True, "groups": ["雪飘工作室"],
            "resolutions": ["1080p"], "subtitles": [], "exclude": ["预告"],
        })
        assert saved.status_code == 200
        tested = (await c.post("/rules/test", json={"titles": [
            "[雪飘工作室] 名侦探光之美少女！ - 46 [1080p][简繁日外挂]",
            "[其他组] 名侦探光之美少女！ - 46 [720p]",
        ]})).json()
        assert tested["items"][0]["matched"]["name"] == "雪飘 1080p"
        assert tested["items"][1]["matched"] is None
        exported = (await c.get("/rules/export")).json()
        assert exported["rules"][0]["id"] == "r1"
        imported = (await c.post("/rules/import", json={"rules": [{"name": "新规则", "groups": ["ANi"]}], "replace": False})).json()
        assert imported["imported"] == 1 and len(imported["items"]) == 2
        backup = (await c.get("/backup/export")).json()
        assert "cookie" not in backup["data"] and "notify_cfg" not in backup["data"]
        preview = (await c.post("/backup/import", json={"data": backup["data"], "apply": False})).json()
        assert preview["ok"] and not preview["applied"]
        bad = await c.post("/backup/import", json={"data": {"cookie": "x"}, "apply": True})
        assert bad.status_code == 400
        applied = (await c.post("/backup/import", json={"data": backup["data"], "apply": True})).json()
        assert applied["applied"] is True


@run_async
async def test_tasks_pagination_filters_and_cache(app):
    now = "2026-12-20 10:00:00"
    rows = [{"job_id": f"j{i}", "tid": f"t{i}", "title": f"[G] 深空列车 - {i % 24 + 1:02d}",
             "series": "深空列车", "season": 1, "episode": i % 24 + 1,
             "state": "done" if i % 2 else "failed", "done_at": now} for i in range(650)]
    await app.engine.kv.set("history", rows)
    first = await app.engine.tasks(limit=50, offset=0, state="all")
    assert len(first["items"]) == 50 and first["total"] == 650 and first["counts"]["all"] == 650
    second = await app.engine.tasks(limit=50, offset=50, state="all")
    assert len(second["items"]) == 50 and second["items"][0]["job_id"] != first["items"][0]["job_id"]
    done = await app.engine.tasks(limit=200, offset=0, state="done")
    assert done["total"] == 325 and all(x["state"] == "done" for x in done["items"])
    await app.engine.kv.set("history", rows[:10])
    refreshed = await app.engine.tasks(limit=20)
    assert refreshed["total"] == 10


@run_async
async def test_background_preview_does_not_block_health(app, monkeypatch):
    from anime115.service import refill as refill_mod
    original = refill_mod._build
    started, gate = asyncio.Event(), asyncio.Event()

    async def slow_build(engine, req):
        started.set()
        await gate.wait()
        return await original(engine, req)

    monkeypatch.setattr(refill_mod, "_build", slow_build)
    web = FastAPI()

    @web.get("/healthz")
    async def healthz():
        return {"ok": True}

    web.include_router(build_router(app.engine))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=web), base_url="http://test") as c:
        t0 = asyncio.get_running_loop().time()
        queued = await c.post("/refill/preview", json=QUERY.model_dump())
        assert queued.status_code == 200 and queued.json()["state"] in ("queued", "running")
        assert asyncio.get_running_loop().time() - t0 < 0.5
        await asyncio.wait_for(started.wait(), 2)
        t1 = asyncio.get_running_loop().time()
        health = await c.get("/healthz")
        assert health.status_code == 200 and asyncio.get_running_loop().time() - t1 < 0.2
        gate.set()


@run_async
async def test_panel_pages_and_direct_cloud_offsets(monkeypatch):
    panel = PanClient("alist", "http://test", "", "")
    request = AsyncMock(side_effect=[{"total": 2, "content": [row("A")]}, {"total": 2, "content": [row("B")]}])
    monkeypatch.setattr(panel, "_request", request)
    assert await panel.fs_list(ROOT) == [row("A"), row("B")]
    assert [c.kwargs["json_body"]["page"] for c in request.await_args_list] == [1, 2]
    pan = Pan115("fixture")
    get = AsyncMock(side_effect=[
        {"state": True, "count": "2", "offset": 0, "data": [{"cid": "11"}]},
        {"state": True, "count": "2", "offset": 1, "data": [{"fid": "11", "cid": "7"}]},
    ])
    monkeypatch.setattr(pan, "_get", get)
    assert len(await pan.list_dir("7")) == 2
    assert "&offset=1&" in get.await_args_list[1].args[0]


@pytest.mark.parametrize("last", [
    {"total": 2, "content": [row("A")]}, {"total": 2, "content": []},
    {"total": 1, "content": [row("B")]}, {"content": [row("B")]},
    {"total": 2, "content": None},
])
@run_async
async def test_panel_pagination_rejects_partial_or_changed_directory(monkeypatch, last):
    panel = PanClient("alist", "http://test", "", "")
    monkeypatch.setattr(panel, "_request", AsyncMock(side_effect=[{"total": 2, "content": [row("A")]}, last]))
    with pytest.raises(ServiceError):
        await panel.fs_list(ROOT)


@run_async
async def test_panel_pagination_accepts_empty_directory_with_null_content(monkeypatch):
    panel = PanClient("alist", "http://test", "", "")
    request = AsyncMock(return_value={"total": 0, "content": None})
    monkeypatch.setattr(panel, "_request", request)
    assert await panel.fs_list(ROOT) == []
    assert request.await_count == 1
