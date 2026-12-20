"""转存 + 自动改名 + 面板联动（alist / openlist）。

数据放在本地 KV（paths.KV_FILE）：
- ``cookie`` / ``cookie_info``：115 CK 与账号信息
- ``root``：115 上的番剧根目录（cid + 路径）
- ``pending`` / ``history``：云下载任务与结果
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import random
from urllib.parse import quote
import re
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx

from .. import net, paths
from .. import rss as rss_mod
from .. import urlguard
from . import bencode, naming, textmatch
from . import cover_selection as cover_sel
from . import cover_prefs as cover_prefs_mod
from .cover_prefs import CoverPrefsStore
from .cover_service import CoverService
from .poster_cache import PosterCacheService
from .episodes import ep_spans
from .pan115_util import classify_offline_state, describe_light, pick_115_driver, split_root
from .jobs import UNCERTAIN, JobStore
from .rules_service import RuleService
from .clients import (
    Pan115,
    PanClient,
    OfflineRejected,
    ServiceError,
    normalize_cookie,
)

# 纯函数外提后的兼容别名：保持既有调用点与测试引用不变
_lev = textmatch.levenshtein
_fuzzy_score = textmatch.fuzzy_score
_search_norm = textmatch.search_norm
_norm_name = textmatch.norm_name
# 同一字幕组在不同站点常用中英文别名；整理仅在这些已知别名间放宽匹配，避免误改其他字幕组。
GROUP_ALIASES = {
    "雪飘工作室": {"flsnow"},
    "喵萌奶茶屋": {"nekomoekissaten", "nekomoe"},
    "樱都字幕组": {"sakurato"},
    "千夏字幕组": {"airota"},
    "北宇治字幕组": {"kitaujisub"},
    "星空字幕组": {"xksub"},
    "悠哈璃羽字幕社": {"uhawings"},
    "幻樱字幕组": {"hysub"},
    "天使动漫论坛": {"tsdm"},
    "字幕组": set(),
}
_is_jp_anime = textmatch.is_jp_anime
_str_tags = textmatch.str_tags
_looks_non_jp = textmatch.looks_non_jp
_same_group = textmatch.same_group
sanitize = textmatch.sanitize

MOUNT_PATH = "/115"          # alist/openlist 里 115 的挂载点
OFFLINE_TOOL = "115 Cloud"   # alist 115 驱动的云下载工具名
SECRETS_FILE = paths.SERVICES_FILE
MANAGED_REMARK = "anime115-managed"
PANEL_FILE = paths.PANEL_FILE        # 宿主机 systemd path unit 监听它来停/起容器
CLEANUP_FILE = paths.CLEANUP_FILE    # 触发宿主机把两个面板的 115 存储都清掉
CLEANUP_LOG = paths.CLEANUP_LOG
POSTER_CACHE = paths.POSTER_CACHE    # 封面图本地缓存（tmdb 在国内直连不通）
CACHE_DIR = paths.CACHE_DIR          # RSS/目录临时缓存
RSS_TTL = 600          # RSS 原文缓存 10 分钟
RSS_STALE_TTL = 7 * 86400
POSTER_TTL = 30 * 86400
POSTER_NEG_TTL = 1800
POSTER_CACHE_MAX_BYTES = int(float(os.environ.get("ANIME115_POSTER_CACHE_MB", "512")) * 1024 * 1024)
TRANSFER_CONCURRENCY = max(1, int(os.environ.get("ANIME115_TRANSFER_CONCURRENCY", "1")))
FOLDER_TTL = 300       # 目录大小缓存 5 分钟
FOLDER_MIN_GAP = 60    # 两次列目录之间至少 60 秒（防风控）
PANEL_LABEL = {"alist": "AList", "openlist": "OpenList"}
PANEL_NAMES = ("alist", "openlist")
SUB_CHECK_SECONDS = 900   # 订阅自动追新的检查间隔（秒）
SEASON_CHECK_GAP = 6 * 3600   # 续季自动追新检查间隔（秒）
GROUP_RANK_FILE = paths.GROUP_RANK_FILE   # 采集器生成的字幕组排行

_ILLEGAL = re.compile(r"[\\/:*?\"<>|\x00-\x1f]")
VIDEO_EXTS = (".mp4", ".mkv", ".avi", ".ts", ".rmvb", ".flv", ".mov", ".wmv", ".m4v", ".webm", ".mpg", ".mpeg")


class _RawHTTP:
    """给 urlguard.safe_get 用的适配器：保留统一网络层治理，但由调用方自己管理缓存。"""

    def __init__(self, upstream) -> None:
        self.upstream = upstream

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        kwargs["use_cache"] = False
        return await self.upstream.request("GET", url, **kwargs)


# ---------------------------------------------------------------- 受控模糊搜索
_SEARCH_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SEARCH_CACHE_MAX = 240
_SEARCH_API_TTL = 600
_SEARCH_API_EMPTY_TTL = 120
_SEARCH_API_TIMEOUT = 2.2
_SEARCH_LOCAL_ENOUGH = 6
COOKIE_PROBE_GAP = 1800   # 115 CK 主动探活间隔（秒）：低频，避免触发风控


def _cookie_auth_error(msg: str) -> bool:
    """115 明确拒绝 CK 的文案（区别于网络抖动）。"""
    text = msg or ""
    low = text.lower()
    return (
        any(k in text for k in ("拒绝了这次 CK", "CK 可能已失效", "重新登录", "CK 与 115", "UID 不匹配"))
        or "errno=401" in low
    )


def _submitted_count(result: dict[str, Any]) -> int:
    return sum(1 for r in result.get("results", []) if r.get("ok") and not r.get("duplicate"))


def _transfer_result(series: str, folder: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    """这里只统计网盘受理情况。完成、整理结果由轮询任务单独报告。"""
    submitted = _submitted_count({"results": results})
    uncertain = sum(1 for r in results if r.get("state") in ("uncertain", "unknown"))
    failed = sum(1 for r in results if r.get("state") in ("failed", "canceled", "rename_failed"))
    duplicates = sum(1 for r in results if r.get("duplicate") and r.get("ok"))
    message = [f"已提交 {submitted} 条"]
    if duplicates:
        message.append(f"重复 {duplicates} 条")
    if failed:
        message.append(f"失败 {failed} 条")
    if uncertain:
        message.append(f"待核对 {uncertain} 条")
    return {
        "ok": bool(results) and all(r.get("ok") for r in results),
        "series": series, "folder": folder, "results": results,
        "submitted": submitted, "duplicates": duplicates, "failed": failed, "uncertain": uncertain,
        "partial": bool(submitted and (failed or uncertain)), "message": "，".join(message),
    }


ALLOWED_POSTER_HOSTS = ("image.tmdb.org", "lain.bgm.tv", "mikanani.me", "api.bgm.tv", "anilist.co")


class Engine:
    def __init__(self, ctx) -> None:
        self.ctx = ctx
        self.log = ctx.log
        self.kv = ctx.kv
        self._task: asyncio.Task | None = None
        self._provision_task: asyncio.Task | None = None
        self._root_text: str = (self.config.root_path or "anime").strip()
        self._provision: dict[str, Any] = {"running": False, "steps": [], "ok": None,
                                           "started_at": None, "finished_at": None, "error": None}
        self._lock = asyncio.Lock()
        self._subs_lock = asyncio.Lock()   # 订阅表的读改写串行化（只包 KV 读改写，绝不跨网络 await）
        self._pending_lock = asyncio.Lock()  # 转存队列表的读改写串行化
        self._transfer_lock = asyncio.Lock()  # 复核补齐范围与新任务占位互斥
        self._poll_lock = asyncio.Lock()  # 轮询、取消和重新整理只允许一个写入者
        self._next_reconcile = 0.0
        self._reconcile_cursor = 0
        self._rss_refreshing: set[str] = set()
        self._rss_errors: dict[str, tuple[float, str]] = {}
        self._browse_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._folder_cache: dict[str, tuple[float, dict[str, int]]] = {}
        self._folder_last = 0.0
        self._size_task = None
        self._ep_lock = asyncio.Lock()     # 集号索引的读改写串行化
        self._secrets: dict[str, Any] | None = None
        self.rules = RuleService(self.kv)
        self._cover_store = CoverPrefsStore(lambda: self._cover_prefs_file())
        self.cover_service = CoverService(
            store=self._cover_store,
            tmdb_file=lambda: self.TMDB_FILE,
            tmdb_prefs_file=lambda: self.TMDB_PREFS_FILE,
            meta_dir=lambda: self.META_DIR,
            discover_cache=lambda: self.DISCOVER_CACHE,
            on_change=_SEARCH_CACHE.clear,
        )
        self.panel_cache: str | None = None
        self._cookie_probe_at = 0.0
        self._index_snapshot: tuple[tuple[Path, int, int, int], dict[str, Any]] | None = None
        self._search_index_cache: tuple[list[dict[str, Any]], dict[int, dict[str, Any]]] | None = None
        self._search_api_cache: dict[str, tuple[float, list[dict[str, Any]], float]] = {}
        # 持久化任务账本（与 kv.json 同目录，测试里也自动隔离）
        kv_path = Path(getattr(self.kv, "path", paths.KV_FILE))
        self.jobs = JobStore(kv_path.parent / "jobs.sqlite")
        self._job_locks: dict[str, asyncio.Lock] = {}
        self._job_runs_path = CACHE_DIR / "job-runs.json"
        self._job_runs: dict[str, dict[str, Any]] = self._load_job_runs()
        self._poster_inflight: dict[str, asyncio.Task[tuple[bytes, str]]] = {}
        self._transfer_sem = asyncio.Semaphore(TRANSFER_CONCURRENCY)
        self.poster_cache = PosterCacheService(
            lambda: POSTER_CACHE, default_limit_bytes=POSTER_CACHE_MAX_BYTES
        )

    def _load_job_runs(self) -> dict[str, dict[str, Any]]:
        try:
            raw = json.loads(self._job_runs_path.read_text("utf-8"))
            return raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save_job_runs(self) -> None:
        try:
            self._job_runs_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._job_runs_path.with_name(".job-runs.tmp")
            tmp.write_text(json.dumps(self._job_runs, ensure_ascii=False), "utf-8")
            os.replace(tmp, self._job_runs_path)
        except OSError:
            pass

    async def _run_job(self, name: str, fn) -> bool:
        """单个后台任务的互斥锁 + 最近运行结果持久化，避免重叠执行。"""
        lock = self._job_locks.setdefault(name, asyncio.Lock())
        if lock.locked():
            self.log.debug("后台任务 %s 仍在运行，跳过重叠执行", name)
            return False
        async with lock:
            started = time.time()
            try:
                await fn()
                prev = self._job_runs.get(name) or {}
                self._job_runs[name] = {
                    "last_run": started, "last_success": time.time(),
                    "last_error": "", "last_duration_ms": round((time.time() - started) * 1000, 1),
                    "last_success_ts": prev.get("last_success_ts", time.time()),
                }
                self._job_runs[name]["last_success_ts"] = self._job_runs[name]["last_success"]
                self._save_job_runs()
                return True
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                prev = self._job_runs.get(name) or {}
                self._job_runs[name] = {
                    **prev, "last_run": started, "last_error": describe_light(exc)[:200],
                    "last_duration_ms": round((time.time() - started) * 1000, 1),
                }
                self._save_job_runs()
                raise

    def job_runs(self) -> dict[str, Any]:
        return dict(self._job_runs)

    # ---------------------------------------------------------------- 基础
    @property
    def config(self):
        return self.ctx.config

    def secrets(self) -> dict[str, Any]:
        if self._secrets is None:
            if SECRETS_FILE.is_file():
                self._secrets = json.loads(SECRETS_FILE.read_text("utf-8"))
            else:
                raise ServiceError(f"缺少服务凭据文件 {SECRETS_FILE}")
        return self._secrets

    async def panel(self) -> str:
        """当前启用的面板：KV 优先（控制台里切换），否则用 settings.json 里的默认值。"""
        value = await self.kv.get("panel")
        if value in PANEL_NAMES:
            return value
        return self.config.panel if self.config.panel in PANEL_NAMES else "alist"

    async def paused_tasks(self) -> list[dict[str, Any]]:
        """属于另一个面板的任务（切走后无法继续下载/改名，需要提醒用户）。"""
        active = await self.panel()
        rows: list[dict[str, Any]] = []
        for bucket in ((await self.kv.get("pending") or []), (await self.kv.get("history") or [])):
            for entry in bucket:
                panel = entry.get("panel")
                if panel and panel != active:
                    rows.append(
                        {
                            "tid": entry.get("tid"),
                            "series": entry.get("series"),
                            "title": entry.get("title"),
                            "panel": panel,
                            "state": entry.get("state"),
                        }
                    )
        return rows

    def other_panel(self, name: str) -> str:
        return "openlist" if name == "alist" else "alist"

    async def set_panel(self, name: str, *, wait: bool = True) -> str:
        """切换面板：写状态文件 → 宿主机 systemd 停掉另一个、拉起这一个。"""
        if name not in PANEL_NAMES:
            raise ServiceError("面板只能是 alist 或 openlist")
        await self.kv.set("panel", name)
        try:
            PANEL_FILE.parent.mkdir(parents=True, exist_ok=True)
            PANEL_FILE.write_text(name, encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            raise ServiceError(f"无法写入面板状态文件（{PANEL_FILE}）：{exc}") from exc
        if not wait:
            return name
        # 等目标容器起来（宿主机切换是异步的，最长等 25 秒）
        client = self.pan(name)
        last: Exception | None = None
        for _ in range(25):
            try:
                await client.login()
                break
            except Exception as exc:  # noqa: BLE001
                last = exc
                await asyncio.sleep(1.0)
        else:
            raise ServiceError(f"{PANEL_LABEL[name]} 没有起来：{last}")
        # 切过去的面板如果还没有 115 存储（比如刚清过 CK），顺手挂上，免得多点一次「重新配置」
        cookie = await self.cookie()
        if cookie:
            try:
                mounted = any(s.get("mount_path") == MOUNT_PATH for s in await client.storages())
            except Exception:  # noqa: BLE001
                mounted = False
            if not mounted:
                try:
                    await asyncio.wait_for(self._mount_115(name, PANEL_LABEL[name], cookie), timeout=90)
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("anime115：切到 %s 后自动挂载 115 失败：%s", name, exc)
        return name

    async def active(self) -> PanClient:
        """当前面板的客户端（已登录）。"""
        name = self.panel_cache or await self.panel()
        client = self.pan(name)
        await client.login()
        self.panel_cache = name
        return client

    async def active_name(self) -> str:
        return self.panel_cache or await self.panel()

    def pan(self, which: str) -> PanClient:
        conf = self.secrets()[which]
        return PanClient(which, conf["url"], conf["username"], conf["password"])

    async def cookie(self) -> str | None:
        return await self.kv.get("cookie")

    async def cookie_info(self) -> dict[str, Any]:
        return await self.kv.get("cookie_info") or {}

    async def root(self) -> dict[str, Any]:
        return await self.kv.get("root") or {}

    def root_alist_path(self, *extra: str) -> str:
        return MOUNT_PATH + "/" + self.config.root_path.strip("/")

    async def cookie_health(self) -> dict[str, Any]:
        return await self.kv.get("cookie_health") or {}

    async def _set_cookie_health(self, ok: bool, msg: str = "") -> dict[str, Any]:
        st = {"ok": bool(ok), "at": time.strftime("%Y-%m-%d %H:%M:%S"), "msg": (msg or "")[:160]}
        await self.kv.set("cookie_health", st)
        # CK 失效时暂停转存/轮询，避免继续请求 115；恢复后自动解除
        await self.kv.set("jobs_paused", {"cookie": not bool(ok), "at": time.time(), "msg": (msg or "")[:160]})
        return st

    async def jobs_paused(self) -> dict[str, Any]:
        val = await self.kv.get("jobs_paused") or {}
        return val if isinstance(val, dict) else {}

    async def probe_cookie(self, *, force: bool = False) -> dict[str, Any] | None:
        """115 CK 探活：调一次最轻的 identity（my.115.com nav）。正常 30 分钟最多一次。"""
        cookie = await self.cookie()
        if not cookie:
            return None
        now = time.time()
        if not force and now - self._cookie_probe_at < COOKIE_PROBE_GAP:
            return await self.cookie_health()
        self._cookie_probe_at = now
        try:
            await asyncio.wait_for(Pan115(cookie).identity(), timeout=20)
        except Exception as exc:  # noqa: BLE001
            msg = describe_light(exc)
            if _cookie_auth_error(msg):
                prev = await self.cookie_health()
                st = await self._set_cookie_health(False, msg)
                if prev.get("ok") is not False:
                    self._notify_bg("cookie_invalid", title="ck", message=msg)
                return st
            self.log.debug("115 CK 探活遇到网络问题（不判定失效）：%s", msg)
            return await self.cookie_health()
        cur = await self.cookie_health()
        if cur.get("ok") is True:
            return cur
        return await self._set_cookie_health(True, "")

    # ---------------------------------------------------------------- 状态
    async def status(self) -> dict[str, Any]:
        out: dict[str, Any] = {"services": {}, "cookie": {}, "root": {}, "pending": [], "history": []}
        active = await self.panel()
        self.panel_cache = active
        # 只探测当前启用的那一个，另一个直接标记为已停用（二选一）
        for which in PANEL_NAMES:
            item = {"ok": False, "url": "", "detail": "", "driver": "", "storage": None,
                    "active": which == active, "label": PANEL_LABEL[which]}
            if which != active:
                item["detail"] = f"已停用（与 {PANEL_LABEL[active]} 二选一）"
                out["services"][which] = item
                continue
            try:
                conf = self.secrets()[which]
                item["url"] = conf.get("public_url") or conf["url"]
                client = self.pan(which)
                await client.login()
                drivers = await client.driver_names()
                driver = pick_115_driver(drivers)
                item["driver"] = driver
                for storage in await client.storages():
                    if storage.get("mount_path") == MOUNT_PATH:
                        item["storage"] = {
                            "id": storage.get("id"),
                            "status": storage.get("status"),
                            "driver": storage.get("driver"),
                        }
                item["ok"] = True
                item["detail"] = "已连接（使用中）" if item["storage"] else "已连接（使用中），尚未挂载 115"
            except Exception as exc:  # noqa: BLE001
                item["detail"] = str(exc)
            out["services"][which] = item

        return await self._finish_status(out)

    async def _finish_status(self, out: dict[str, Any]) -> dict[str, Any]:
        info = await self.cookie_info()
        out["cookie"] = {
            "set": bool(await self.cookie()),
            "uid": info.get("uid", ""),
            "name": info.get("name", ""),
            "updated_at": info.get("updated_at", ""),
        }
        health = await self.cookie_health()
        has_cookie = bool(out["cookie"]["set"])
        ok_val = health.get("ok")
        out["cookie_ok"] = (bool(ok_val) if ok_val is not None else None) if has_cookie else None
        out["cookie_error"] = (health.get("msg") or "") if (has_cookie and ok_val is False) else ""
        out["cookie_checked_at"] = (health.get("at") or "") if has_cookie else ""
        out["root"] = await self.root()
        out["pending"] = await self.kv.get("pending") or []
        out["history"] = (await self.kv.get("history") or [])[-20:]
        for entry in out["pending"] + out["history"]:
            entry.pop("before_names", None)
        out["provision"] = self.provision_state()
        active = self.panel_cache or await self.panel()
        out["panel"] = {"name": active, "label": PANEL_LABEL[active],
                        "other": PANEL_LABEL[self.other_panel(active)]}
        hint = await self.kv.get("pause_hint")
        out["hint"] = True if hint is None else bool(hint)
        paused = await self.paused_tasks()
        out["paused"] = paused
        out["paused_panel"] = PANEL_LABEL[paused[0]["panel"]] if paused else ""
        out["jobs_paused"] = await self.jobs_paused()
        out["job_runs"] = self.job_runs()
        out["config"] = {
            "panel": active,
            "root_path": self.config.root_path,
            "transfer_limit": self.config.transfer_limit,
            "auto_rename": self.config.auto_rename,
        }
        return out

    # ---------------------------------------------------------------- 目录
    async def ensure_dir(self, client: PanClient, path: str) -> None:
        if not path.startswith(MOUNT_PATH + "/"):
            raise ServiceError("目标目录必须位于 115 挂载点下")
        current = MOUNT_PATH
        for part in path[len(MOUNT_PATH) + 1:].split("/"):
            if part in ("", ".", "..") or "\\" in part:
                raise ServiceError("转存目录无效")
            rows = await client.fs_list(current)
            matches = [r for r in rows if str(r.get("name", "")).casefold() == part.casefold()]
            current = f"{current}/{part}"
            if not matches:
                await client.fs_mkdir(current)
            elif len(matches) != 1 or matches[0].get("name") != part or not matches[0].get("is_dir"):
                raise ServiceError(f"115 路径存在同名或不明确的目录：{part}")

    async def offline_tool(self, client: PanClient, path: str) -> str:
        """问 alist 该目录可用哪些云下载工具，取第一个（115 驱动下即 115 Cloud）。"""
        cached = await self.kv.get("offline_tool")
        if cached:
            return cached
        try:
            data = await client._request(
                "POST", "/api/fs/other", json_body={"path": path, "method": "offline_download_prepare"}
            )
            tools = [t.get("name") if isinstance(t, dict) else str(t) for t in (data or {}).get("tools") or []]
            tools = [t for t in tools if t]
            if tools:
                await self.kv.set("offline_tool", tools[0])
                return tools[0]
        except Exception as exc:  # noqa: BLE001
            self.log.debug("读取云下载工具失败，回退默认值：%s", exc)
        return OFFLINE_TOOL

    async def browse(self, cid: str = "0") -> dict[str, Any]:
        now = time.time()
        hit = self._browse_cache.get(cid)
        if hit and now - hit[0] < 45:
            cached = dict(hit[1])
            cached["cached"] = True
            return cached
        cookie = await self.cookie()
        if not cookie:
            raise ServiceError("还没有绑定 115 CK")
        pan = Pan115(cookie)
        rows = await pan.list_dir(cid)
        dirs = [
            {"name": str(r.get("n") or r.get("name") or ""), "cid": str(r.get("cid") or "")}
            for r in rows
            if not r.get("fid")
        ]
        dirs.sort(key=lambda d: d["name"])
        result = {"cid": cid, "dirs": dirs, "cached": False}
        if len(self._browse_cache) > 80:
            self._browse_cache.clear()
        self._browse_cache[cid] = (now, result)
        return dict(result)

    # ---------------------------------------------------------------- 配置 115
    # ---------------------------------------------------------------- 配置编排
    def provision_state(self) -> dict[str, Any]:
        return dict(self._provision, steps=list(self._provision.get("steps") or []))

    async def provision(self, cookie: str, root_path: str | None = None, *, whole: bool = True) -> dict[str, Any]:
        """一键配置：校验 CK → 建目录 → 挂载 alist/openlist。"""
        if self._provision.get("running"):
            return {"ok": True, "background": True, "running": True, "steps": self._provision["steps"]}

        cookie = normalize_cookie(cookie)
        root_text = (root_path or self.config.root_path or "anime").strip()
        path = split_root(root_text)
        self._provision = {
            "running": True,
            "ok": None,
            "steps": [],
            "started_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "finished_at": None,
            "error": None,
        }
        state = self._provision

        def step(name: str, ok: bool, message: str = "") -> None:
            state["steps"].append({"name": name, "ok": ok, "message": message})

        # 1. 校验 CK
        try:
            pan = Pan115(cookie)
            who = await asyncio.wait_for(pan.identity(), timeout=20)
            step("校验 115 CK", True, f"账号 {who['name']}（UID {who['uid']}）")
        except Exception as exc:  # noqa: BLE001
            step("校验 115 CK", False, str(exc))
            state.update({"running": False, "ok": False, "finished_at": time.strftime("%Y-%m-%d %H:%M:%S")})
            return {"ok": False, "steps": state["steps"]}

        await self.kv.set("cookie", cookie)
        await self.kv.set("root_input", root_text)
        self._root_text = root_text
        await self.kv.set(
            "cookie_info",
            {"uid": who["uid"], "name": who["name"], "updated_at": time.strftime("%Y-%m-%d %H:%M:%S")},
        )
        await self._set_cookie_health(True, "")

        # 2. 115 目录
        try:
            resolved = await asyncio.wait_for(pan.ensure_path(path), timeout=60)
            await self.kv.set("root", {"cid": resolved["cid"], "path": resolved["path"]})
            step("创建/复用 115 目录", True, resolved["path"])
        except Exception as exc:  # noqa: BLE001
            step("创建/复用 115 目录", False, str(exc))
            state.update({"running": False, "ok": False, "finished_at": time.strftime("%Y-%m-%d %H:%M:%S")})
            return {"ok": False, "steps": state["steps"]}

        if not whole:
            state.update({"running": False, "ok": True, "finished_at": time.strftime("%Y-%m-%d %H:%M:%S")})
            return {"ok": True, "steps": state["steps"]}

        # 3. 挂载放到后台，避免前端一直转圈
        self._provision_task = asyncio.create_task(self._provision_services(state))
        return {"ok": True, "background": True, "running": True, "steps": state["steps"]}

    async def clear_cookie(self) -> dict[str, Any]:
        """清空 CK：删掉当前面板里的 115 存储，并抹掉本地 KV 里的账号信息。"""
        notes: list[str] = []
        which = await self.panel()
        label = PANEL_LABEL[which]
        removed = 0
        try:
            client = self.pan(which)
            await client.login()
            for storage in await client.storages():
                if storage.get("mount_path") == MOUNT_PATH:
                    await client.delete_storage(int(storage["id"]))
                    removed += 1
        except Exception as exc:  # noqa: BLE001
            notes.append(f"清理 {label} 的 115 存储失败：{describe_light(exc)}")
        else:
            notes.append(f"已删除 {label} 的 115 存储 {removed} 个" if removed else f"{label} 里没有 115 存储")
        other = self.other_panel(which)
        notes.append(await self._cleanup_other_panel(other))
        for key in ("cookie", "cookie_info", "cookie_health", "root", "offline_tool"):
            try:
                await self.kv.delete(key)
            except Exception:  # noqa: BLE001
                await self.kv.set(key, None)
        self._root_text = (self.config.root_path or "anime").strip()
        self._provision = {"running": False, "steps": [], "ok": None,
                           "started_at": None, "finished_at": None, "error": None}
        self.log.info("anime115：已清除 115 CK（%s，删除存储 %d 个）", which, removed)
        return {"ok": True, "removed": removed, "message": "；".join(notes)}

    async def _cleanup_other_panel(self, other: str) -> str:
        """另一个面板停着，让宿主机临时拉起它、删掉 /115 存储再停回去。"""
        label = PANEL_LABEL[other]
        if not CLEANUP_FILE.parent.is_dir():
            return f"{label} 已停用，切过去时会用新 CK 重新挂载"
        try:
            try:
                CLEANUP_LOG.unlink()
            except FileNotFoundError:
                pass
            CLEANUP_FILE.write_text(str(int(time.time())), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            return f"{label} 的清理任务没能触发（{describe_light(exc)}），切过去时会用新 CK 重新挂载"
        # 宿主机脚本要临时起容器、登录、删存储、再停掉，最长给 90 秒
        for _ in range(90):
            await asyncio.sleep(1.0)
            try:
                text = CLEANUP_LOG.read_text("utf-8")
            except Exception:  # noqa: BLE001
                continue
            line = ""
            for candidate in text.splitlines():
                if candidate.startswith(f"{other}:"):
                    line = candidate.split(":", 1)[1].strip()
            if line:
                return f"{label}：{line}"
        return f"{label} 的清理超时，切过去时会用新 CK 重新挂载"

    async def reprovision(self) -> dict[str, Any]:
        """用已保存的 CK 重新跑一遍配置（不重新粘贴）。"""
        cookie = await self.cookie()
        if not cookie:
            raise ServiceError("还没有保存 115 CK，请先填写")
        root_text = await self.kv.get("root_input") or self.config.root_path
        return await self.provision(cookie, root_text, whole=True)

    async def _provision_services(self, state: dict[str, Any]) -> None:
        def step(name: str, ok: bool, message: str = "") -> None:
            state["steps"].append({"name": name, "ok": ok, "message": message})

        cookie = await self.kv.get("cookie")
        try:
            which = await self.panel()
            other = self.other_panel(which)
            # 二选一：先让宿主机把另一个容器停掉，再给当前面板挂 115
            try:
                await asyncio.wait_for(self.set_panel(which), timeout=40)
                step(f"切换面板 → {PANEL_LABEL[which]}", True,
                     f"{PANEL_LABEL[other]} 已停用（二选一，不占内存）")
            except Exception as exc:  # noqa: BLE001
                step(f"切换面板 → {PANEL_LABEL[which]}", False, describe_light(exc))
                raise
            try:
                await asyncio.wait_for(self._mount_115(which, PANEL_LABEL[which], cookie), timeout=90)
                step(f"配置 {PANEL_LABEL[which]}", True, f"115 存储已就绪（{MOUNT_PATH}），目录可访问")
            except Exception as exc:  # noqa: BLE001
                step(f"配置 {PANEL_LABEL[which]}", False, describe_light(exc))
        except Exception as exc:  # noqa: BLE001
            step("后台配置", False, str(exc))
        finally:
            state["ok"] = all(s["ok"] for s in state["steps"])
            state["running"] = False
            state["finished_at"] = time.strftime("%Y-%m-%d %H:%M:%S")

    async def _mount_115(self, which: str, label: str, cookie: str) -> None:
        client = self.pan(which)
        await client.login()
        drivers = await client.driver_names()
        driver = pick_115_driver(drivers)
        if not driver:
            raise ServiceError(f"{label} 没有 115 驱动，请升级镜像")
        payload = {
            "mount_path": MOUNT_PATH,
            "driver": driver,
            "cache_expiration": 1,
            "order_by": "name",
            "order_direction": "asc",
            "remark": MANAGED_REMARK,
            "disabled": False,
            "disable_index": True,
            "enable_sign": True,
            "web_proxy": True,
            "webdav_policy": "native_proxy",
            "addition": json.dumps(
                {
                    "cookie": cookie,
                    "root_folder_id": "0",
                    "page_size": 1000,
                    "limit_rate": 2,
                    "qrcode_token": "",
                }
            ),
        }
        existing = [s for s in await client.storages() if s.get("mount_path") == MOUNT_PATH]
        if existing:
            payload["id"] = int(existing[0]["id"])
            await client.update_storage(payload)
        else:
            await client.create_storage(payload)
        for _ in range(10):
            await asyncio.sleep(1.0)
            try:
                await client.fs_list(self.root_alist_path())
                return
            except ServiceError:
                continue
        raise ServiceError(f"{label} 存储已写入，但读取 115 目录超时")

    # ---------------------------------------------------------------- RSS
    @staticmethod
    def parse_rss(content: bytes) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        try:
            root = ET.fromstring(content)
        except ET.ParseError as exc:
            raise ServiceError("RSS 解析失败") from exc
        for node in root.iter("item"):
            title = (node.findtext("title") or "").strip()
            link = (node.findtext("link") or "").strip()
            enc = node.find("enclosure")
            torrent = (enc.get("url") if enc is not None else "") or link
            pub = (node.findtext("pubDate") or "").strip()
            size = 0
            if enc is not None:
                try:
                    size = int(enc.get("length") or 0)
                except (TypeError, ValueError):
                    size = 0
            if not title or not torrent:
                continue
            items.append({"title": title, "torrent": torrent, "pub": pub, "size": size})
        return items

    async def fetch_rss(self, url: str) -> list[dict[str, Any]]:
        """先返回本地旧数据，过期再后台刷新；只有从未抓过才阻塞。"""
        key = hashlib.sha1(url.encode()).hexdigest()
        path = CACHE_DIR / ("rss-%s.xml" % key)
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            if path.exists() and path.stat().st_size:
                items = self.parse_rss(path.read_bytes())
                if time.time() - path.stat().st_mtime > RSS_TTL and url not in self._rss_refreshing:
                    self._rss_refreshing.add(url)
                    asyncio.create_task(self._refresh_rss(url, path))
                return items
        except OSError:
            pass
        await self._download_rss(url, path)
        return self.parse_rss(path.read_bytes())

    async def _refresh_rss(self, url: str, path: Path) -> None:
        try:
            await self._download_rss(url, path)
            self._rss_errors.pop(url, None)
        except Exception as exc:  # noqa: BLE001
            self._rss_errors[url] = (time.time(), describe_light(exc)[:160])
        finally:
            self._rss_refreshing.discard(url)

    @staticmethod
    def _rss_error_text(raw: str) -> str:
        low = (raw or "").lower()
        if "timeout" in low or "timed out" in low:
            return "读取 RSS 超时，上游响应较慢，请稍后重试"
        return raw or "读取 RSS 失败"

    async def analyze_rss(self, url: str) -> dict[str, Any]:
        """RSS 解析接口：复用 fetch_rss 的磁盘缓存；无缓存时后台抓取并快速返回 pending。"""
        target = (url or "").strip()
        try:
            await asyncio.to_thread(urlguard.validate_url, target)
        except urlguard.UrlNotAllowed as exc:
            raise ServiceError(str(exc)) from exc
        key = hashlib.sha1(target.encode()).hexdigest()
        path = CACHE_DIR / ("rss-%s.xml" % key)

        def read_cached() -> dict[str, Any] | None:
            try:
                if not (path.exists() and path.stat().st_size):
                    return None
                data = rss_mod.parse_analysis(path.read_bytes())
            except Exception:  # noqa: BLE001
                return None
            data["ready"] = True
            data["cached"] = True
            try:
                stale = time.time() - path.stat().st_mtime > RSS_TTL
            except OSError:
                stale = False
            if stale and target not in self._rss_refreshing:
                self._rss_refreshing.add(target)
                asyncio.create_task(self._refresh_rss(target, path))
            return data

        cached = read_cached()
        if cached is not None:
            return cached

        err = self._rss_errors.get(target)
        if err and time.time() - err[0] < 20:
            raise ServiceError(self._rss_error_text(err[1]))
        if target not in self._rss_refreshing:
            self._rss_errors.pop(target, None)
            self._rss_refreshing.add(target)
            asyncio.create_task(self._refresh_rss(target, path))
        # 快网络（<1.2s）直接返回结果；慢网络先返回 pending，由前端轮询
        for _ in range(12):
            cached = read_cached()
            if cached is not None:
                return cached
            err = self._rss_errors.get(target)
            if err and time.time() - err[0] < 5:
                raise ServiceError(self._rss_error_text(err[1]))
            await asyncio.sleep(0.1)
        return {
            "ready": False,
            "pending": True,
            "official_title": "",
            "title_raw": "",
            "season": None,
            "poster_link": None,
            "group_name": None,
            "message": "正在解析 RSS，上游响应较慢，请稍候…",
        }

    async def _download_rss(self, url: str, path: Path) -> None:
        headers = {"Accept": "application/rss+xml, application/xml, text/xml, */*"}
        meta_path = path.with_name(path.name + ".meta.json")
        meta: dict[str, Any] = {}
        try:
            raw_meta = json.loads(meta_path.read_text("utf-8"))
            if isinstance(raw_meta, dict):
                meta = raw_meta
        except (OSError, ValueError):
            meta = {}
        try:
            if path.exists():
                if meta.get("etag"):
                    headers["If-None-Match"] = str(meta["etag"])
                if meta.get("last_modified"):
                    headers["If-Modified-Since"] = str(meta["last_modified"])
                else:
                    headers["If-Modified-Since"] = time.strftime(
                        "%a, %d %b %Y %H:%M:%S GMT", time.gmtime(path.stat().st_mtime)
                    )
        except OSError:
            pass
        upstream = net.get_hub().client("mikan")
        try:
            resp, _final = await urlguard.safe_get(_RawHTTP(upstream), url, headers=headers)
        except urlguard.UrlNotAllowed as exc:
            raise ServiceError(str(exc)) from exc
        except (httpx.HTTPError, OSError) as exc:
            raise ServiceError(f"读取 RSS 失败：{type(exc).__name__}") from exc
        if resp.status_code == 304:
            try:
                os.utime(path, None)
            except OSError:
                pass
            return
        if resp.status_code >= 400:
            raise ServiceError(f"读取 RSS 失败（HTTP {resp.status_code}）")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(resp.content)
            os.replace(tmp, path)
            new_meta = {
                "etag": resp.headers.get("etag") or meta.get("etag") or "",
                "last_modified": resp.headers.get("last-modified") or meta.get("last_modified") or "",
                "fetched_at": time.time(),
            }
            meta_tmp = meta_path.with_name(meta_path.name + ".tmp")
            meta_tmp.write_text(json.dumps(new_meta, ensure_ascii=False), "utf-8")
            os.replace(meta_tmp, meta_path)
        except OSError:
            pass

    async def folder_sizes(self, folder: str) -> dict[str, int]:
        """列一次番剧目录，拿到「文件名 → 字节」；缓存 5 分钟。"""
        now = time.time()
        hit = self._folder_cache.get(folder)
        if hit and now - hit[0] < FOLDER_TTL:
            return hit[1]
        panel = await self.active()
        rows = await panel.fs_list(folder)
        mapping: dict[str, int] = {}

        def take(items):
            for row in items:
                name = (row or {}).get("name") or ""
                if not name:
                    continue
                try:
                    size = int((row or {}).get("size") or 0)
                except (TypeError, ValueError):
                    size = 0
                if size:
                    mapping[name] = size

        take(rows)
        # 下载外壳是子目录，文件大小在子目录里；最多再进 3 个目录
        subs = [r for r in rows if (r or {}).get("is_dir")][:3]
        for sub in subs:
            sub_name = (sub or {}).get("name") or ""
            if not sub_name:
                continue
            try:
                inner = await panel.fs_list(folder.rstrip("/") + "/" + sub_name)
            except Exception:  # noqa: BLE001
                continue
            take(inner)
        eps: dict[tuple[int, int], int] = {}
        for name, size in mapping.items():
            try:
                info = naming.parse_release(name)
            except Exception:  # noqa: BLE001
                continue
            if info.episode is None:
                continue
            eps[(info.season or 1, int(info.episode))] = size
        self._folder_cache[folder] = (now, {"names": mapping, "eps": eps})
        return {"names": mapping, "eps": eps}

    # ---------------------------------------------------------------- 转存
    async def submit(
        self,
        *,
        rss_url: str | None = None,
        torrent_url: str | None = None,
        title: str,
        season: int | None = None,
        limit: int | None = None,
        source_title: str | None = None,
        resolution: str | None = None,
        group: str | None = None,
        retry: bool = False,
        priority: int = 100,
        subscription_id: str | None = None,
    ) -> dict[str, Any]:
        cookie = await self.cookie()
        if not cookie:
            raise ServiceError("请先在 115 控制台填写并保存 CK")
        health = await self.cookie_health()
        if health.get("ok") is False:
            raise ServiceError("115 CK 已失效，转存队列已暂停；请重新保存 CK 后重试")
        root = await self.root()
        if not root.get("path"):
            raise ServiceError("115 根目录尚未初始化，请先保存 CK")

        count = max(1, min(int(limit or self.config.transfer_limit), 30))
        series = sanitize(title)
        targets: list[dict[str, Any]] = []
        if torrent_url:
            targets = [{"title": source_title or title, "torrent": torrent_url}]
        elif rss_url:
            items = await self.fetch_rss(rss_url)
            for _x in items:
                _i = naming.parse_release(_x.get("title") or "")
                _x.setdefault("resolution", _i.resolution)
                _x.setdefault("group", _i.group)
            if not items:
                raise ServiceError("RSS 里没有可转存的资源")
            fresh = await self._subscription_candidates(
                items, series=series, season=season, group=group, resolution=resolution,
                sid=subscription_id, limit=count,
            )
            if not fresh:
                raise ServiceError("这一组的最新资源都已经转存过了（可在 115 控制台里查看队列）")
            targets = fresh[:count]
        else:
            raise ServiceError("缺少转存目标")

        return await self._submit_targets(targets, series=series, season=season, allow_retry=retry, priority=priority)

    async def _subscription_candidates(
        self, items, *, series, season, group, resolution, sid, limit
    ) -> list[dict[str, Any]]:
        matched = [x for x in items if (not resolution or x.get("resolution") == resolution)
                   and (not group or _same_group(group, x.get("title") or ""))]
        if sid:
            async with self._subs_lock:
                subs = await self.kv.get("subscriptions") or []
                rec = next((s for s in subs if s.get("id") == sid), None)
                if not rec:
                    return []
                # 首次订阅只选最新 N 条，定时追新不能一轮轮把更早的旧集全部下载。
                # 既有订阅无此字段，沿用原规则。主动补齐不读取此列表。
                if "initial_skipped" in rec and rec["initial_skipped"] is None and matched:
                    selected = {self._key(x["title"]) for x in matched[:limit]}
                    rec["initial_skipped"] = sorted({self._key(x["title"]) for x in matched[limit:]} - selected)
                    await self.kv.set("subscriptions", subs)
                skipped = set(rec.get("initial_skipped") or [])
            matched = [x for x in matched if self._key(x["title"]) not in skipped]
        return await self._fresh_items(matched, series=series, season=season)

    def _ep_spans(self, title: str, season: int | None) -> tuple[int, set[int]]:
        """季 + 集号集合（合集展开成区间）；实现见 episodes.ep_spans。"""
        return ep_spans(title, season)

    async def _ep_index_unlocked(self) -> dict[str, list[int]]:
        idx = await self.kv.get("ep_index")
        if idx is not None:
            return idx
        idx = {}
        buckets = list(await self.kv.get("pending") or []) + list(await self.kv.get("history") or [])
        for entry in buckets:
            title = entry.get("title") or ""
            if not title:
                continue
            sn, eps = self._ep_spans(title, entry.get("season"))
            key = f"{entry.get('series') or sanitize(title)}|{sn}"
            merged = set(idx.get(key) or [])
            merged |= eps
            idx[key] = sorted(merged)
        await self.kv.set("ep_index", idx)
        self.log.info("集号索引已回填：%s 条剧", len(idx))
        return idx

    async def _remember_eps(
        self,
        targets: list[dict[str, Any]],
        results: list[dict[str, Any]],
        *,
        series: str,
        season: int | None,
    ) -> None:
        async with self._ep_lock:
            idx = await self._ep_index_unlocked()
            changed = False
            for item, res in zip(targets, results):
                if not res.get("ok") or res.get("duplicate"):
                    continue
                sn, eps = self._ep_spans(item.get("title") or "", season)
                key = f"{series}|{sn}"
                merged = set(idx.get(key) or [])
                before = len(merged)
                merged |= eps
                idx[key] = sorted(merged)
                changed = changed or len(merged) != before
            if changed:
                await self.kv.set("ep_index", idx)

    async def _fresh_items(
        self,
        items: list[dict[str, Any]],
        *,
        series: str,
        season: int | None,
    ) -> list[dict[str, Any]]:
        """过滤掉标题重复的、以及集号已经下过的资源（合集按区间展开）。"""
        seen = await self._transferred_keys(series, season)
        async with self._ep_lock:
            idx = await self._ep_index_unlocked()
        fresh: list[dict[str, Any]] = []
        for item in items:
            if self._key(item["title"]) in seen:
                continue
            sn, eps = self._ep_spans(item["title"], season)
            taken = set(idx.get(f"{series}|{sn}") or [])
            if eps and eps <= taken:
                self.log.debug("跳过已转存的集：%s", item["title"])
                continue
            fresh.append(item)
        return fresh

    async def _submit_targets(
        self,
        targets: list[dict[str, Any]],
        *,
        series: str,
        season: int | None,
        allow_retry: bool = False,
        priority: int = 100,
        locked: bool = False,
    ) -> dict[str, Any]:
        root_text = (await self.kv.get("root_input") or self.config.root_path or "anime").strip("/")
        folder = f"{MOUNT_PATH}/{root_text}/{series}"
        active = await self.active_name()
        if any(t.get("refill") and (not locked or t.get("refill_folder") != folder
                or t.get("refill_panel") != active) for t in targets):
            raise ServiceError("补齐目标目录或面板已变化，请重新核对")
        panel = await self.active()
        await self.ensure_dir(panel, folder)
        # 只对提交前不存在的文件做整理。既有子目录整体排除，无需递归扫描整部作品。
        before = [r["name"].casefold() for r in await panel.fs_list(folder)]

        results: list[dict[str, Any]] = []
        for item in targets:
            info = naming.parse_release(item["title"])
            entry = {
                "key": self._key(item["title"]),
                "title": item["title"],
                "series": series,
                "season": season or info.season or 1,
                "episode": info.episode,
                "episode_end": info.episode_end,
                "group": info.group,
                "resolution": info.resolution,
                "size": int(item.get("size") or 0),
                "pub": item.get("pub") or "",
                "torrent": item.get("torrent") or "",
                "folder": folder,
                "before_names": before,
                "panel": active,
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            if item.get("refill"):
                entry.update({k: item[k] for k in ("refill", "restore_key", "bgm", "refill_episodes")})

            def claim():
                return self.jobs.claim_transfer(
                    series=series, season=entry["season"], key=entry.get("restore_key") or entry["key"],
                    entry=entry, allow_retry=allow_retry or bool(item.get("refill")), priority=priority,
                )

            if locked:
                job_id, existing = claim()
            else:
                async with self._transfer_lock:
                    job_id, existing = claim()
            if job_id is None:
                state = (existing or {}).get("state") or ""
                row = {"title": item["title"], "duplicate": True, "state": state,
                       "tid": (existing or {}).get("tid") or (existing or {}).get("id")}
                if state in ("failed", "rename_failed", "canceled"):
                    msg = "该任务已进入失败队列，请在任务页手动重试"
                    results.append({**row, "ok": False, "message": msg})
                elif state in ("uncertain", "unknown", "submitting"):
                    results.append({**row, "ok": False, "state": "uncertain", "message": UNCERTAIN})
                else:
                    results.append({**row, "ok": True, "message": "已存在相同任务，未重复提交"})
                    self.log.info("跳过重复转存：%s", item["title"])
                continue
            entry["job_id"] = job_id
            sent = False
            try:
                async with self._transfer_sem:
                    tool = await self.offline_tool(panel, folder)
                    target_url = await self._normalize_target_url(item["torrent"])
                    entry["url"] = target_url
                    if active != await self.active_name() or root_text != (
                        await self.kv.get("root_input") or self.config.root_path or "anime"
                    ).strip("/"):
                        raise ServiceError("转存目录或面板已变化，未提交")
                    sent = True
                    tid = await panel.add_offline(folder, [target_url], tool)
                    if not tid:
                        raise ServiceError("没有返回任务 ID")
                entry.update({"tid": tid, "state": "submitted"})
                self.jobs.mark_submitted(job_id, tid=tid, entry=entry)
                await self._append_pending(entry)
                results.append({"ok": True, "state": "submitted", "title": item["title"], "tid": tid})
                self.log.info("115 转存已提交：%s -> %s (%s)", item["title"], folder, tid)
            except asyncio.CancelledError:
                if sent:
                    self.jobs.mark_uncertain(job_id, entry)
                else:
                    self.jobs.mark_failed(job_id, error="请求在发送前取消", entry=entry)
                raise
            except Exception as exc:  # noqa: BLE001
                if sent and not isinstance(exc, OfflineRejected):
                    self.jobs.mark_uncertain(job_id, entry)
                    results.append({"ok": False, "state": "uncertain", "title": item["title"],
                                    "tid": entry.get("tid") or job_id, "message": UNCERTAIN})
                    self.log.warning("转存待核对：%s，%s", job_id, type(exc).__name__)
                    continue
                msg = str(exc).strip() or type(exc).__name__
                failed_entry = {**entry, "state": "failed", "message": msg}
                self.jobs.mark_failed(job_id, error=msg, entry=failed_entry)
                results.append({"ok": False, "state": "failed", "tid": job_id, "title": item["title"], "message": msg})
                self.log.warning("115 转存失败：%s -> %s", item["title"], exc)
                self._notify_bg(
                    "transfer_failed",
                    series=series,
                    episode=info.episode,
                    title=item["title"],
                    message=msg,
                )
        await self._remember_eps(targets, results, series=series, season=season)
        return _transfer_result(series, folder, results)

    async def _append_pending(self, entry: dict[str, Any]) -> None:
        async with self._pending_lock:
            pending = await self.kv.get("pending") or []
            if not any(p.get("tid") == entry["tid"] or p.get("job_id") == entry["job_id"] for p in pending):
                pending.append(entry)
                await self.kv.set("pending", pending)

    async def subscriptions(self) -> list[dict[str, Any]]:
        async with self._subs_lock:
            subs = [dict(s) for s in (await self.kv.get("subscriptions") or [])]
        pending = await self.kv.get("pending") or []
        history = await self.kv.get("history") or []
        for rec in subs:
            rec.pop("initial_skipped", None)
            series = rec.get("series")
            related = [t for t in (pending + history) if t.get("series") == series]
            if not related:
                continue
            latest = max(related, key=lambda t: (t.get("done_at") or t.get("created") or ""))
            info = naming.parse_release(latest.get("title") or "")
            if not rec.get("group"):
                rec["group"] = info.group
            rec["last_episode"] = latest.get("episode") or info.episode
            rec["last_episode_title"] = latest.get("title")
            rec["last_episode_at"] = latest.get("done_at") or latest.get("created")
        return subs

    # ---------------------------------------------------------------- 订阅状态 / 通知 / 初始化
    def _load_index(self) -> dict[str, Any]:
        """详情、订阅、发现、搜索共用一个只读快照。采集器原子替换后自动失效。"""
        path = self.META_DIR / "index.json"
        try:
            stat = path.stat()
            stamp = (path, stat.st_ino, stat.st_mtime_ns, stat.st_size)
            if self._index_snapshot and self._index_snapshot[0] == stamp:
                return self._index_snapshot[1]
            self._index_snapshot = None
            self._search_index_cache = None
            data = json.loads(path.read_bytes())
        except (OSError, ValueError):
            self._index_snapshot = None
            self._search_index_cache = None
            return {}
        items = data.get("items") if isinstance(data, dict) else None
        if not isinstance(items, dict):
            return {}
        if stat.st_size <= 32 * 1024 * 1024:
            self._index_snapshot = (stamp, items)
        return items

    def _read_meta_file(self, bgm: Any) -> dict[str, Any] | None:
        try:
            n = int(bgm)
        except (TypeError, ValueError):
            return None
        path = self._meta_path(n)
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text("utf-8"))
            return data if isinstance(data, dict) else None
        except (OSError, ValueError):
            return None

    @staticmethod
    def _meta_premiere_date(meta: dict[str, Any]) -> str:
        subject = meta.get("subject") if isinstance(meta.get("subject"), dict) else {}
        direct = str(subject.get("date") or "").strip()
        if direct:
            return direct[:10]
        for item in subject.get("infobox") or []:
            if not isinstance(item, dict):
                continue
            if str(item.get("key") or "").strip() not in ("放送开始", "放送日期", "首播", "上映日", "上映日期"):
                continue
            m = re.search(
                r"(\d{4})\s*(?:年|[./-])\s*(\d{1,2})(?:\s*(?:月|[./-])\s*(\d{1,2}))?",
                str(item.get("value") or ""),
            )
            if not m:
                continue
            try:
                year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3) or 1)
            except ValueError:
                continue
            if 1 <= month <= 12 and 1 <= day <= 31:
                return f"{year:04d}-{month:02d}-{day:02d}"
        return ""

    def _bgm_finished(self, bgm: Any) -> bool | None:
        """True=已完结（不在放送日历且已开播）；False=在播；None=未知或未开播。"""
        try:
            n = int(bgm)
        except (TypeError, ValueError):
            return None
        if n <= 0:
            return None
        meta = self._read_meta_file(n)
        if meta is None:
            return None
        item = self._load_index().get(str(n))
        if isinstance(item, dict) and "air_weekday" in item:
            wd = item.get("air_weekday")
        elif "air_weekday" in meta:
            wd = meta.get("air_weekday")
        else:
            return None
        if wd:
            return False
        premiere = self._meta_premiere_date(meta)
        if premiere:
            from datetime import date

            if premiere > date.today().isoformat():
                return None
            return True
        subject = meta.get("subject") if isinstance(meta.get("subject"), dict) else {}
        if subject and not subject.get("eps") and not subject.get("total_episodes"):
            return None
        return True

    async def group_rank(self, limit: int = 120) -> dict[str, Any]:
        try:
            data = json.loads(GROUP_RANK_FILE.read_text("utf-8"))
            items = data.get("items") or []
            gen = data.get("generated_at")
            resolutions = data.get("resolutions") or []
            subtitles = data.get("subtitles") or []
            total_releases = int(data.get("total_releases") or 0)
        except (OSError, ValueError):
            items, gen, resolutions, subtitles, total_releases = [], None, [], [], 0
        try:
            lim = max(1, min(int(limit or 120), 300))
        except (TypeError, ValueError):
            lim = 120
        return {
            "items": items[:lim],
            "total": len(items),
            "generated_at": gen,
            "resolutions": resolutions,
            "subtitles": subtitles,
            "total_releases": total_releases,
        }

    def _notify_bg(self, event: str, **fields: Any) -> None:
        """fire-and-forget：不阻塞转存/检查；失败只记日志。"""
        try:
            asyncio.create_task(self.notify_event(event, **fields))
        except RuntimeError:
            pass

    async def notify_event(self, event: str, **fields: Any) -> None:
        try:
            from . import notify as notify_mod

            cfg = notify_mod.load_config(await self.kv.get("notify_cfg") or {})
            if not cfg.get("configured"):
                return
            now = int(time.time())
            if not notify_mod.allow_event(cfg, event, now):
                return
            key = event + "|" + "|".join(str(fields.get(k) or "") for k in ("series", "episode", "title"))
            sent = await self.kv.get("notify_sent") or []
            if notify_mod.is_sent(sent, key, now):
                return
            text = notify_mod.render(event, **fields)
            ok, err = await notify_mod.send_telegram(cfg, text)
            if ok:
                await self.kv.set("notify_sent", notify_mod.mark_sent(sent, key, now))
            else:
                self.log.warning("TG 通知发送失败：%s", err)
        except Exception as exc:  # noqa: BLE001
            self.log.debug("TG 通知异常：%s", exc)

    async def notify_status(self) -> dict[str, Any]:
        from . import notify as notify_mod

        return notify_mod.status(await self.kv.get("notify_cfg") or {})

    async def notify_test(self) -> dict[str, Any]:
        from . import notify as notify_mod

        return notify_mod.dry_run(await self.kv.get("notify_cfg") or {})

    async def notify_test_send(self) -> dict[str, Any]:
        from . import notify as notify_mod

        try:
            return await notify_mod.test_send(await self.kv.get("notify_cfg") or {})
        except ValueError as exc:
            raise ServiceError(str(exc)) from exc

    def _match_size(self, cache: dict[str, Any], entry: dict[str, Any]) -> int:
        eps = (cache or {}).get("eps") or {}
        season = entry.get("season") or 1
        first = entry.get("episode")
        if isinstance(first, int):
            last = entry.get("episode_end") or first
            keys = [(season, k) for k in range(int(first), int(last) + 1) if (season, k) in eps]
            if keys:
                return sum(eps[k] for k in keys)
        names = (cache or {}).get("names") or {}
        for key in (entry.get("name_after"), entry.get("display_name")):
            if not key:
                continue
            stem = key.rsplit(".", 1)[0]
            for name, size in names.items():
                if name == key or name.rsplit(".", 1)[0] == stem:
                    return size
        return 0

    async def backfill_sizes(self, items: list[dict[str, Any]]) -> None:
        """每分钟最多列一个目录；补到缓存里，下一次 /tasks 就有大小了。"""
        if self._size_task and not self._size_task.done():
            return
        if time.time() - self._folder_last < FOLDER_MIN_GAP:
            return
        folders: list[str] = []
        for e in items:
            if e.get("size"):
                continue
            folder = e.get("folder") or ""
            if folder and folder not in folders:
                folders.append(folder)
        if not folders:
            return
        self._folder_last = time.time()
        folder = folders[0]

        async def run() -> None:
            try:
                await self.folder_sizes(folder)
                self.log.info("已补目录大小：%s", folder)
            except Exception as exc:  # noqa: BLE001
                self.log.debug("列目录失败 %s: %s", folder, exc)

        self._size_task = asyncio.create_task(run())

    def _tasks_page(self, data: dict[str, Any], *, limit: int, offset: int, state: str) -> dict[str, Any]:
        key = (state or "").strip().lower()
        def keep(e: dict[str, Any]) -> bool:
            if key in ("", "all"):
                return True
            if key == "pending":
                return e.get("kind") == "pending"
            if key == "done":
                return e.get("state") == "done"
            if key == "failed":
                return e.get("state") in ("failed", "rename_failed", "canceled")
            if key == "uncertain":
                return e.get("state") in ("uncertain", "unknown")
            if key == "paused":
                return bool(e.get("paused_other"))
            return str(e.get("state") or "") == key
        items = [e for e in data["items"] if keep(e)]
        size = max(1, min(int(limit or 300), 500))
        start = max(0, int(offset or 0))
        out = dict(data)
        out["items"] = items[start:start + size]
        out["total"] = len(items)
        out["limit"] = size
        out["offset"] = start
        return out

    async def tasks(self, *, limit: int = 300, offset: int = 0, state: str = "") -> dict[str, Any]:
        """转存任务聚合：任务行 + 按番分组 + 各状态计数；支持分页与状态筛选。"""
        pending = list(await self.kv.get("pending") or [])
        history = list(await self.kv.get("history") or [])
        active = await self.active_name()
        signature = hashlib.sha1(
            (json.dumps(pending, sort_keys=True, ensure_ascii=False)
             + "|" + json.dumps(history, sort_keys=True, ensure_ascii=False)
             + "|" + str(active)).encode("utf-8")
        ).hexdigest()
        cache = getattr(self, "_tasks_cache", None)
        if cache and cache[0] == signature:
            data = cache[1]
            return self._tasks_page(data, limit=limit, offset=offset, state=state)
        items: list[dict[str, Any]] = []
        for kind, bucket in (("pending", pending), ("history", history)):
            for raw in bucket:
                e = dict(raw)
                e.pop("before_names", None)
                info = naming.parse_release(e.get("title") or "")
                e["group"] = e.get("group") or info.group
                e["season"] = e.get("season") or info.season or 1
                if e.get("episode") is None:
                    e["episode"] = info.episode
                if not e.get("episode_end"):
                    e["episode_end"] = info.episode_end
                e["resolution"] = e.get("resolution") or info.resolution
                if not e.get("size"):
                    e["size"] = 0
                renamed = e.get("renamed") or []
                if isinstance(renamed, str):
                    renamed = [renamed]
                name_after = e.get("name_after") or (renamed[0] if renamed else "")
                if not name_after:
                    try:
                        name_after = naming.build_episode_name(
                            e.get("series") or info.title_hint or "", info, e.get("season")
                        )
                    except Exception:  # noqa: BLE001
                        name_after = ""
                e["name_after"] = name_after
                e["display_name"] = name_after or e.get("title") or ""
                e["kind"] = kind
                e["at"] = e.get("done_at") or e.get("created") or ""
                e["panel_label"] = PANEL_LABEL.get(e.get("panel") or "", e.get("panel") or "")
                e["paused_other"] = bool(kind == "pending" and e.get("panel") and e["panel"] != active)
                if not e.get("size"):
                    cached = self._folder_cache.get(e.get("folder") or "")
                    if cached and time.time() - cached[0] < FOLDER_TTL:
                        e["size"] = self._match_size(cached[1], e)
                items.append(e)
        # 并入仅有账本记录的任务（包含没有收到云端任务号的提交）。
        known_ids = {e.get("job_id") for e in items if e.get("job_id")}
        known_tids = {e.get("tid") for e in items if e.get("tid")}
        for f in self.jobs.list_active_entries() + self.jobs.failed():
            if (f.get("job_id") in known_ids) or (f.get("tid") and f.get("tid") in known_tids):
                continue
            e = dict(f)
            e.pop("before_names", None)
            info = naming.parse_release(e.get("title") or "")
            e["group"] = e.get("group") or info.group
            e["season"] = e.get("season") or info.season or 1
            if e.get("episode") is None:
                e["episode"] = info.episode
            if not e.get("episode_end"):
                e["episode_end"] = info.episode_end
            e["resolution"] = e.get("resolution") or info.resolution
            e["size"] = int(e.get("size") or 0)
            renamed = e.get("renamed") or []
            if isinstance(renamed, str):
                renamed = [renamed]
            name_after = e.get("name_after") or (renamed[0] if renamed else "")
            if not name_after:
                try:
                    name_after = naming.build_episode_name(
                        e.get("series") or info.title_hint or "", info, e.get("season")
                    )
                except Exception:  # noqa: BLE001
                    name_after = ""
            e["name_after"] = name_after
            e["display_name"] = name_after or e.get("title") or ""
            e["kind"] = "failed" if e["state"] in ("failed", "rename_failed", "canceled") else "pending"
            e["message"] = e.get("error") or e.get("message") or ""
            updated = float(e.get("updated_at") or 0)
            e["at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(updated)) if updated else (e.get("created") or "")
            e["panel_label"] = PANEL_LABEL.get(e.get("panel") or "", e.get("panel") or "")
            e["paused_other"] = False
            e.setdefault("tid", e.get("job_id") or "")
            items.append(e)

        items.sort(key=lambda x: x.get("at") or "", reverse=True)
        groups: dict[str, dict[str, Any]] = {}
        for e in items:
            key = e.get("series") or e.get("title") or "未命名"
            g = groups.get(key)
            if g is None:
                g = {
                    "series": key,
                    "latest_at": "",
                    "latest_episode": None,
                    "ok": 0,
                    "total": 0,
                    "panels": [],
                    "groups": [],
                }
                groups[key] = g
            g["total"] += 1
            if e.get("state") == "done":
                g["ok"] += 1
            if (e.get("at") or "") > (g["latest_at"] or ""):
                g["latest_at"] = e.get("at") or ""
            ep = e.get("episode")
            if isinstance(ep, int) and (g["latest_episode"] is None or ep > g["latest_episode"]):
                g["latest_episode"] = ep
            if e.get("panel") and e["panel"] not in g["panels"]:
                g["panels"].append(e["panel"])
            if e.get("group") and e["group"] not in g["groups"]:
                g["groups"].append(e["group"])

        paused = len([e for e in items if e.get("paused_other")])
        try:
            await self.backfill_sizes(items)
        except Exception:  # noqa: BLE001
            pass
        counts = {
            "all": len(items),
            "pending": len([e for e in items if e.get("kind") == "pending"]),
            "done": len([e for e in items if e.get("state") == "done"]),
            "failed": len(
                [e for e in items if e.get("state") in ("failed", "rename_failed", "canceled")]
            ),
            "uncertain": sum(e.get("state") in ("uncertain", "unknown") for e in items),
            "paused": paused,
        }
        panels = sorted({e.get("panel") for e in items if e.get("panel")})
        data = {
            "items": items,
            "groups": list(groups.values()),
            "counts": counts,
            "panel": active,
            "panels": panels,
        }
        self._tasks_cache = (signature, data)
        return self._tasks_page(data, limit=limit, offset=offset, state=state)

    async def subscribe(
        self,
        *,
        rss_url: str,
        title: str,
        season: int | None = None,
        limit: int | None = None,
        poster: str | None = None,
        group: str | None = None,
        resolution: str | None = None,
        bgm: int | None = None,
        auto: bool = False,
        from_bgm: int | None = None,
    ) -> dict[str, Any]:
        """订阅 = 立刻把最新 N 集转存到 115，并登记为持续追新（全程只用 115 离线下载，不经过本地下载器）。
        已完结的番（bgm 不在放送日历）只做一次性转存并标记 ended，之后不再自动检查。
        锁只包住 KV 读改写；RSS 抓取与 115 提交都在锁外执行，完成后按 id 合并回写。"""
        if not rss_url:
            raise ServiceError("缺少 RSS 地址")
        try:
            await asyncio.to_thread(urlguard.validate_url, rss_url)
        except urlguard.UrlNotAllowed as exc:
            raise ServiceError(str(exc)) from exc
        series = sanitize(title)
        try:
            bgm_id = int(bgm) if bgm else None
        except (TypeError, ValueError):
            bgm_id = None
        sid = hashlib.sha1(f"{rss_url}|{series}|{resolution or ''}".encode()).hexdigest()[:12]
        async with self._subs_lock:
            subs = await self.kv.get("subscriptions") or []
            rec = next(
                (
                    s
                    for s in subs
                    if s.get("rss_url") == rss_url
                    and s.get("series") == series
                    and (s.get("resolution") or "") == (resolution or "")
                ),
                None,
            )
            created = rec is None
            if created:
                rec = {
                    "id": sid,
                    "title": title,
                    "series": series,
                    "season": season or 1,
                    "rss_url": rss_url,
                    "limit": max(1, min(int(limit or self.config.transfer_limit), 30)),
                    "enabled": True,
                    "created": time.strftime("%Y-%m-%d %H:%M:%S"),
                    "last_check": None,
                    "total": 0,
                    "poster": poster or None,
                    "group": group or None,
                    "resolution": resolution or None,
                    "bgm": bgm_id,
                    "ended": False,
                    "auto": bool(auto),
                    "from_bgm": from_bgm,
                    "initial_skipped": None,
                    "followed_seasons": [],
                }
                subs.append(rec)
            else:
                sid = str(rec.get("id") or sid)
                rec["enabled"] = True
                if limit:
                    rec["limit"] = max(1, min(int(limit), 30))
                if season is not None:
                    rec["season"] = season
                if poster:
                    rec["poster"] = poster
                if group:
                    rec["group"] = group
                if resolution:
                    rec["resolution"] = resolution
                if bgm_id and not rec.get("bgm"):
                    rec["bgm"] = bgm_id
                if auto:
                    rec["auto"] = True
            rec["last_check"] = time.strftime("%Y-%m-%d %H:%M:%S")
            finished = self._bgm_finished(rec.get("bgm"))
            if finished is True:
                rec["ended"] = True
                rec.setdefault("ended_at", time.strftime("%Y-%m-%d %H:%M:%S"))
            elif finished is False:
                rec["ended"] = False
                rec.pop("ended_at", None)
            send_limit = rec["limit"]
            rec_group = rec.get("group")
            rec_resolution = rec.get("resolution")
            await self.kv.set("subscriptions", subs)
            snap = dict(rec)

        try:
            transfer = await self.submit(
                rss_url=rss_url,
                title=title,
                season=season,
                limit=send_limit,
                resolution=rec_resolution,
                group=rec_group,
                subscription_id=sid,
            )
        except Exception as exc:  # 已保存与提交是否成功分开返回
            transfer = {**_transfer_result(series, "", []), "failed": 1, "message": describe_light(exc)}

        ok_count = _submitted_count(transfer)
        async with self._subs_lock:
            subs = await self.kv.get("subscriptions") or []
            cur = next((s for s in subs if s.get("id") == sid), None)
            if cur is not None:
                if ok_count:
                    cur["total"] = int(cur.get("total") or 0) + ok_count
                    cur["last_submit"] = time.strftime("%Y-%m-%d %H:%M:%S")
                if transfer.get("ok"):
                    cur.pop("last_error", None)
                elif transfer.get("message"):
                    cur["last_error"] = str(transfer.get("message"))[:160]
                await self.kv.set("subscriptions", subs)
                snap = dict(cur)
            else:
                snap = dict(snap)
                snap["removed"] = True

        snap.pop("initial_skipped", None)
        if created and not snap.get("removed"):
            msg = "订阅已保存，" + (transfer.get("message") or f"已提交 {ok_count} 条")
            self._notify_bg("subscribe", series=series, title=series, message=msg)
        return {
            "ok": bool(transfer.get("ok")),
            "saved": not snap.get("removed", False),
            "created": created,
            "ended": bool(snap.get("ended")),
            "subscription": snap,
            "transfer": transfer,
        }

    async def toggle_subscription(self, sid: str, enabled: bool) -> dict[str, Any]:
        async with self._subs_lock:
            subs = await self.kv.get("subscriptions") or []
            hit = None
            for s in subs:
                if s.get("id") == sid:
                    s["enabled"] = bool(enabled)
                    hit = s
            if hit is None:
                raise ServiceError("订阅不存在")
            await self.kv.set("subscriptions", subs)
            return {"ok": True, "subscription": hit}

    async def remove_subscription(self, sid: str) -> dict[str, Any]:
        async with self._subs_lock:
            subs = await self.kv.get("subscriptions") or []
            kept = [s for s in subs if s.get("id") != sid]
            await self.kv.set("subscriptions", kept)
            return {"ok": len(kept) != len(subs), "count": len(kept)}

    # ---------------------------------------------------------------- Bangumi 联动
    async def subscription_by_bgm(self, bgm: int) -> dict[str, Any] | None:
        """按 bgm id 找订阅（一个番可能有多条不同字幕组/分辨率的订阅，这里返回第一条）。"""
        for rec in await self.kv.get("subscriptions") or []:
            try:
                if int(rec.get("bgm") or 0) == int(bgm):
                    return rec
            except (TypeError, ValueError):
                continue
        return None

    async def bgm_set_subscription_state(self, bgm: int, action: str) -> dict[str, Any]:
        """Bangumi 收藏动作落到订阅：pause 暂停 / stop 停止追新 / drop 弃番 / resume 恢复。"""
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        async with self._subs_lock:
            subs = await self.kv.get("subscriptions") or []
            hits: list[dict[str, Any]] = []
            for rec in subs:
                try:
                    if int(rec.get("bgm") or 0) != int(bgm):
                        continue
                except (TypeError, ValueError):
                    continue
                if action == "pause":
                    # 已结束（stop/drop）的订阅不再叠 pause 状态，保持语义一致
                    if rec.get("ended") or rec.get("closed_by"):
                        continue
                    rec["enabled"] = False
                    rec["paused_by"] = "bangumi"
                    rec["paused_at"] = stamp
                    hits.append(rec)
                elif action in ("stop", "drop"):
                    rec["enabled"] = False
                    rec["ended"] = True
                    rec["ended_at"] = rec.get("ended_at") or stamp
                    rec["closed_by"] = "bangumi"
                    rec["closed_at"] = stamp
                    if action == "drop":
                        rec["dropped"] = True
                    hits.append(rec)
                elif action == "resume":
                    rec["enabled"] = True
                    rec["ended"] = False
                    for key in ("ended_at", "paused_by", "paused_at", "closed_by", "closed_at", "dropped"):
                        rec.pop(key, None)
                    hits.append(rec)
            if hits:
                await self.kv.set("subscriptions", subs)
        return {"ok": True, "count": len(hits), "ids": [r.get("id") for r in hits]}

    async def check_subscriptions(self) -> dict[str, Any]:
        """定时遍历订阅：抓 RSS，把没下过的新集直接投给 115 云下载；已完结的自动停追。
        锁只用于快照订阅列表与最后合并回写，RSS 抓取/115 提交都在锁外进行。"""
        health = await self.cookie_health()
        if health.get("ok") is False:
            self.log.debug("115 CK 已失效，暂停本轮订阅转存")
            return {"checked": 0, "submitted": 0, "ended": [], "paused": True}
        return await self._check_subscriptions(sid=None, automatic=True)

    async def subscription(self, sid: str) -> dict[str, Any]:
        for rec in await self.kv.get("subscriptions") or []:
            if rec.get("id") == sid:
                return rec
        raise ServiceError("订阅不存在")

    async def subscription_episodes(self, sid: str) -> dict[str, Any]:
        """单个订阅已经转存过的集号（详情页集网格用）。"""
        rec = await self.subscription(sid)
        key = f"{rec.get('series')}|{int(rec.get('season') or 1)}"
        async with self._ep_lock:
            idx = await self._ep_index_unlocked()
        return {
            "ok": True,
            "id": sid,
            "series": rec.get("series"),
            "season": rec.get("season"),
            "episodes": sorted(set(idx.get(key) or [])),
            "total": rec.get("total") or 0,
            "enabled": rec.get("enabled", True),
            "limit": rec.get("limit"),
            "last_check": rec.get("last_check"),
            "last_submit": rec.get("last_submit"),
            "last_error": rec.get("last_error"),
        }

    async def update_subscription(
        self,
        sid: str,
        *,
        limit: int | None = None,
        season: int | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any]:
        async with self._subs_lock:
            subs = await self.kv.get("subscriptions") or []
            hit = next((s for s in subs if s.get("id") == sid), None)
            if hit is None:
                raise ServiceError("订阅不存在")
            if limit is not None:
                hit["limit"] = max(1, min(int(limit), 30))
            if season is not None:
                hit["season"] = max(0, int(season))
            if enabled is not None:
                hit["enabled"] = bool(enabled)
            await self.kv.set("subscriptions", subs)
            return {"ok": True, "subscription": hit}

    async def check_subscription(self, sid: str | None = None) -> dict[str, Any]:
        """立刻检查一次订阅；sid 为空则检查所有启用的订阅。
        锁只用于读取订阅快照与最后合并回写，逐条检查（网络）在锁外执行。"""
        return await self._check_subscriptions(sid=sid, automatic=False)

    async def _check_subscriptions(self, *, sid: str | None, automatic: bool) -> dict[str, Any]:
        async with self._subs_lock:
            subs = await self.kv.get("subscriptions") or []
            picked = [dict(r) for r in subs if r.get("id") == sid] if sid else [
                dict(r) for r in subs if r.get("enabled", True) and not (automatic and r.get("ended"))
            ]
        if sid and not picked:
            raise ServiceError("订阅不存在")
        ended = []
        details = []
        for rec in picked:
            item = {"id": rec["id"], "series": rec["series"], "checked": False, "submitted": 0}
            details.append(item)
            finished = automatic and self._bgm_finished(rec.get("bgm")) is True
            try:
                items = await self.fetch_rss(rec["rss_url"])
                item["checked"] = True
                for row in items:
                    if not row.get("resolution"):
                        row["resolution"] = naming.parse_release(row.get("title") or "").resolution
                limit = max(1, min(int(rec.get("limit") or self.config.transfer_limit), 30))
                fresh = await self._subscription_candidates(
                    items, series=rec["series"], season=rec.get("season"), group=rec.get("group"),
                    resolution=rec.get("resolution"), sid=rec["id"], limit=limit,
                )
                if fresh:
                    res = await self._submit_targets(
                        fresh[:limit], series=rec["series"], season=rec.get("season"), priority=10,
                    )
                    item["submitted"] = _submitted_count(res)
                    for field in ("uncertain", "failed", "duplicates"):
                        item[field] = res.get(field, 0)
                    if not res.get("ok"):
                        item["error"] = res.get("message") or "转存未全部提交"
            except Exception as exc:  # 一条订阅失败不阻塞其余订阅
                item.update(error=describe_light(exc)[:160], failed=1)
            async with self._subs_lock:
                subs = await self.kv.get("subscriptions") or []
                cur = next((row for row in subs if row.get("id") == rec["id"]), None)
                if not cur:
                    continue
                now = time.strftime("%Y-%m-%d %H:%M:%S")
                if item["checked"]:
                    cur.update(last_check=now, last_scan=len(items))
                if item["submitted"]:
                    cur["total"] = int(cur.get("total") or 0) + item["submitted"]
                    cur["last_submit"] = now
                if item.get("error"):
                    cur["last_error"] = item["error"]
                else:
                    cur.pop("last_error", None)
                    if finished and not cur.get("ended"):
                        cur.update(ended=True, ended_at=now)
                        ended.append(cur["series"])
                await self.kv.set("subscriptions", subs)

        for title in ended:
            self._notify_bg("ended", series=title, title=title, message="已完结，停止追新")
        counters = {k: sum(item.get(k, 0) for item in details)
                    for k in ("checked", "submitted", "failed", "duplicates", "uncertain")}
        return {"ok": not any(x.get("error") for x in details), **counters, "ended": ended, "items": details}

    async def check_seasons(self, push: bool = True) -> dict[str, Any]:
        """追过的番出现「续集」且续集已开播 → 自动建下一季订阅（继承字幕组/分辨率，按 bgm 去重）。"""
        subs = await self.kv.get("subscriptions") or []
        known: set[int] = set()
        for s in subs:
            try:
                if s.get("bgm"):
                    known.add(int(s.get("bgm")))
            except (TypeError, ValueError):
                pass
        idx = self._load_index()
        created: list[dict[str, Any]] = []
        links: list[tuple[str, int, str, int]] = []  # (parent_id, parent_bgm, child_id, child_bgm)
        pushed: list[int] = []
        for rec in list(subs):
            try:
                bgm = int(rec.get("bgm"))
            except (TypeError, ValueError):
                continue
            if bgm <= 0:
                continue
            meta = self._read_meta_file(bgm)
            if not meta:
                continue
            followed: set[int] = set()
            for x in rec.get("followed_seasons") or []:
                try:
                    followed.add(int(x))
                except (TypeError, ValueError):
                    pass
            for rel in meta.get("relations") or []:
                if not isinstance(rel, dict) or rel.get("type") != 2:
                    continue
                if str(rel.get("relation") or "") not in ("续集", "续作"):
                    continue
                try:
                    tid = int(rel.get("id"))
                except (TypeError, ValueError):
                    continue
                if tid <= 0 or tid == bgm or tid in known or tid in followed:
                    continue
                tmeta = self._read_meta_file(tid)
                item = idx.get(str(tid)) if isinstance(idx, dict) else None
                if tmeta is None or not isinstance(item, dict):
                    if push:
                        try:
                            await self.push_scope(tid)
                            pushed.append(tid)
                        except Exception:  # noqa: BLE001
                            pass
                    continue
                if not item.get("air_weekday"):
                    continue  # 还没开播（或已完结）→ 不建订阅
                mids = tmeta.get("mikan") or item.get("mikan") or []
                if not mids:
                    continue
                try:
                    mid = int(mids[0])
                except (TypeError, ValueError):
                    continue
                rss_url = "https://mikanani.me/RSS/Bangumi?bangumiId=%d" % mid
                title = tmeta.get("name_cn") or tmeta.get("name") or str(tid)
                simg = (tmeta.get("subject") or {}).get("images") or {}
                poster = simg.get("large") or simg.get("medium") or simg.get("common")
                if not isinstance(poster, str) or not poster.startswith("http"):
                    poster = None
                # 父订阅可能没记录字幕组/分辨率（早期按 RSS 搜索建的）→ 从已转存任务反推，避免续季订阅变成「全部字幕组」
                pg = rec.get("group") or None
                pr = rec.get("resolution") or None
                if not pg or not pr:
                    pseries = rec.get("series") or rec.get("title") or ""
                    for bucket in ("history", "pending"):
                        for e in reversed(await self.kv.get(bucket) or []):
                            if (e.get("series") or "") != pseries:
                                continue
                            info = naming.parse_release(e.get("title") or "")
                            if not pg:
                                pg = e.get("group") or info.group or None
                            if not pr:
                                pr = e.get("resolution") or info.resolution or None
                            if pg and pr:
                                break
                        if pg and pr:
                            break
                try:
                    res = await self.subscribe(
                        rss_url=rss_url,
                        title=title,
                        season=int(rec.get("season") or 1) + 1,
                        limit=rec.get("limit"),
                        poster=poster,
                        group=pg,
                        resolution=pr,
                        bgm=tid,
                        auto=True,
                        from_bgm=bgm,
                    )
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("自动追新续季失败 %s: %s", tid, exc)
                    continue
                known.add(tid)
                followed.add(tid)
                child_id = str((res.get("subscription") or {}).get("id") or "")
                if child_id:
                    links.append((str(rec.get("id") or ""), bgm, child_id, tid))
                if res.get("created"):
                    created.append({"id": child_id, "bgm": tid, "title": title, "from": bgm})
                    self._notify_bg(
                        "auto_season",
                        series=title,
                        title=title,
                        message="发现续作已开播，自动开始追新（S%d）" % (int(rec.get("season") or 1) + 1),
                    )
        if links:
            async with self._subs_lock:
                fresh = await self.kv.get("subscriptions") or []
                by_id = {s.get("id"): s for s in fresh}
                for parent_id, parent_bgm, child_id, child_bgm in links:
                    parent = by_id.get(parent_id)
                    if parent is None:
                        parent = next((s for s in fresh if s.get("bgm") == parent_bgm), None)
                    if parent is not None:
                        fs = set(parent.get("followed_seasons") or [])
                        fs.add(child_bgm)
                        parent["followed_seasons"] = sorted(fs)
                    child = by_id.get(child_id)
                    if child is not None and not child.get("bgm"):
                        child["bgm"] = child_bgm
                await self.kv.set("subscriptions", fresh)
        return {"ok": True, "created": created, "pushed": sorted(set(pushed))}

    TMDB_FILE = paths.TMDB_FILE
    TMDB_PREFS_FILE = paths.TMDB_PREFS_FILE
    TMDB_LANGS = ("none", "zh", "ja", "en")

    def _has_tmdb_key(self) -> bool:
        return self.cover_service.has_tmdb_key()

    def _prefs_customized(self) -> bool:
        return self.cover_service.prefs_customized()

    def _tmdb_prefs(self) -> dict[str, str]:
        return self.cover_service.tmdb_prefs()

    _pick_lang_art = staticmethod(cover_sel.pick_lang_art)
    _pick_lang_art_rank = staticmethod(cover_sel.pick_lang_art_rank)
    _stable_pick_index = staticmethod(cover_sel.stable_pick_index)
    _default_selection_cell = staticmethod(cover_sel.default_selection_cell)
    _default_selection = staticmethod(cover_sel.default_selection)
    _selection_ranks = staticmethod(cover_sel.selection_ranks)
    _candidate_map = staticmethod(cover_sel.candidate_map)
    _normalize_override_map = staticmethod(cover_sel.normalize_override_map)

    def _pick_lang_art_selected(
        self,
        candidates: dict[str, list[str]],
        pref: str,
        selection: dict[str, Any],
        *,
        key: str,
        cat: str,
    ) -> str | None:
        return cover_sel.pick_lang_art_selected(candidates, pref, selection, key=key, cat=cat)

    def _normalize_selection_cell(self, raw: Any, *, strict: bool = False) -> dict[str, Any]:
        return cover_sel.normalize_selection_cell(raw, strict=strict)

    def _normalize_selection(
        self,
        raw_sel: Any,
        raw_ranks: Any = None,
        *,
        strict: bool = False,
        apply_ranks_override: bool = False,
    ) -> dict[str, dict[str, dict[str, Any]]]:
        return cover_sel.normalize_selection(
            raw_sel, raw_ranks, strict=strict, apply_ranks_override=apply_ranks_override
        )

    def _cover_prefs_file(self) -> Path:
        return cover_prefs_mod.cover_prefs_path(self.TMDB_PREFS_FILE)

    @classmethod
    def _cover_prefs_default(cls) -> dict[str, Any]:
        return cover_prefs_mod.cover_prefs_default()

    def _normalize_cover_data(self, raw: Any, *, strict: bool = False, apply_ranks_override: bool = False) -> dict[str, Any]:
        return cover_prefs_mod.normalize_cover_data(raw, strict=strict, apply_ranks_override=apply_ranks_override)

    def cover_prefs(self) -> dict[str, Any]:
        return self.cover_service.cover_prefs()

    def _save_cover_prefs(self, data: dict[str, Any]) -> None:
        self.cover_service.save_cover_prefs(data)

    def _resolve_image(
        self,
        item: dict[str, Any],
        cat: str,
        prefs: dict[str, str],
        *,
        images: dict[str, Any] | None = None,
        bgm_fallback: str = "",
        cover: dict[str, Any] | None = None,
    ) -> tuple[str, str | None]:
        return self.cover_service.resolve_image(
            item, cat, prefs, images=images, bgm_fallback=bgm_fallback, cover=cover
        )

    def _apply_image_prefs(
        self,
        item: dict[str, Any],
        prefs: dict[str, str] | None = None,
        cover: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        return self.cover_service.apply_image_prefs(item, prefs, cover)

    async def tmdb_status(self) -> dict[str, Any]:
        return await self.cover_service.tmdb_status()

    async def set_tmdb_prefs(self, poster_lang: str | None, backdrop_lang: str | None) -> dict[str, Any]:
        return await self.cover_service.set_tmdb_prefs(poster_lang, backdrop_lang)

    def collection_posters(self, items: list[tuple[int, str]]) -> dict[int, str]:
        return self.cover_service.collection_posters(items)

    async def cover_candidates(self, bgm: int) -> dict[str, Any]:
        return await self.cover_service.cover_candidates(bgm)

    async def cover_search(self, q: str) -> dict[str, Any]:
        return await self.cover_service.cover_search(q)

    async def set_cover_ranks(self, ranks: Any) -> dict[str, Any]:
        return await self.cover_service.set_cover_ranks(ranks)

    async def set_cover_selection(self, selection: Any) -> dict[str, Any]:
        return await self.cover_service.set_cover_selection(selection)

    async def set_collection_cover_source(self, use_tmdb: Any) -> dict[str, Any]:
        return await self.cover_service.set_collection_cover_source(use_tmdb)

    async def set_cover_override(self, bgm: int, poster: Any = None, backdrop: Any = None) -> dict[str, Any]:
        return await self.cover_service.set_cover_override(bgm, poster=poster, backdrop=backdrop)

    async def save_cover_scheme(self, name: str) -> dict[str, Any]:
        return await self.cover_service.save_cover_scheme(name)

    async def apply_cover_scheme(self, name: str) -> dict[str, Any]:
        return await self.cover_service.apply_cover_scheme(name)

    async def delete_cover_scheme(self, name: str) -> dict[str, Any]:
        return await self.cover_service.delete_cover_scheme(name)

    async def reset_cover_prefs(self) -> dict[str, Any]:
        return await self.cover_service.reset_cover_prefs()

    async def set_tmdb_key(self, value: str) -> dict[str, Any]:
        return await self.cover_service.set_tmdb_key(value)

    META_DIR = paths.META_DIR
    RELEASES_DIR = paths.RELEASES_DIR
    SCOPE_FILE = paths.SCOPE_FILE
    ONDEMAND_DIR = paths.ONDEMAND_DIR

    def _request_ondemand(self, bgm: int) -> None:
        """元数据尚未导出或已导出但明显不完整时写入按需采集请求；同 bgm 文件名天然去重。"""
        try:
            meta_path = self._meta_path(bgm)
            if meta_path.is_file():
                try:
                    data = json.loads(meta_path.read_text("utf-8"))
                except (OSError, ValueError):
                    return
                if not data:
                    return
                chars = data.get("characters") or []
                rels = data.get("relations") or []
                targets = data.get("tmdb") or []
                ratings = data.get("ratings") or {}
                incomplete = (
                    not chars or not rels
                    or not targets
                    or bool(targets and not ratings.get("tmdb"))
                )
                # 仅在 meta 没有 Mikan 映射时才读取大索引确认是否在播缺映射，避免每次详情请求重复解析 index.json
                if not incomplete and not (data.get("mikan") or []):
                    it = self._load_index().get(str(bgm)) or {}
                    mikan = it.get("mikan") if isinstance(it.get("mikan"), list) else (data.get("mikan") or [])
                    airing = bool(it.get("air_weekday") if "air_weekday" in it else data.get("air_weekday"))
                    if airing and not mikan:
                        incomplete = True
                if not incomplete:
                    return
            self.ONDEMAND_DIR.mkdir(parents=True, exist_ok=True)
            try:
                if (self.ONDEMAND_DIR.stat().st_mode & 0o777) != 0o777:
                    os.chmod(self.ONDEMAND_DIR, 0o777)
            except OSError:
                pass
            target = self.ONDEMAND_DIR / ("%d.json" % bgm)
            if target.is_file():
                return
            tmp = self.ONDEMAND_DIR / (".%d.%d.tmp" % (bgm, os.getpid()))
            tmp.write_text(json.dumps({"bgm": bgm, "ts": int(time.time())}, ensure_ascii=False), "utf-8")
            os.chmod(tmp, 0o644)
            os.replace(tmp, target)
        except OSError:
            pass

    def _meta_path(self, bgm: int) -> Path:
        return self.META_DIR / ("%d.json" % bgm)

    async def subs_for_meta(self, data: dict[str, Any]) -> list[dict[str, Any]]:
        """这部番已有的订阅（按中文名 / 原名归一化匹配订阅的 series/title）。"""
        names = {_norm_name(data.get(k)) for k in ("name_cn", "name")} - {""}
        if not names:
            return []
        out: list[dict[str, Any]] = []
        for s in (await self.subscriptions()):
            cand = {_norm_name(s.get("series")), _norm_name(s.get("title"))} - {""}
            if names & cand:
                out.append(
                    {
                        "id": s.get("id"),
                        "group": s.get("group"),
                        "resolution": s.get("resolution"),
                        "enabled": s.get("enabled", True),
                        "limit": s.get("limit"),
                        "season": s.get("season"),
                        "total": s.get("total") or 0,
                        "last_submit": s.get("last_submit"),
                        "last_check": s.get("last_check"),
                        "last_error": s.get("last_error"),
                        "ended": bool(s.get("ended")),
                        "auto": bool(s.get("auto")),
                    }
                )
        return out

    async def bgm_meta(self, bgm: int) -> dict[str, Any]:
        path = self._meta_path(bgm)
        if not path.is_file():
            raise ServiceError("元数据还没准备好")
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError) as exc:
            raise ServiceError("元数据读取失败") from exc
        try:
            it = self._load_index().get(str(bgm)) or {}
            if it.get("air_weekday") is not None:
                data["air_weekday"] = it.get("air_weekday")
            if isinstance(it.get("genres"), list):
                data["genres"] = list(it["genres"])
            for k in ("poster_tl", "backdrop_tl"):
                if it.get(k):
                    data[k] = it.get(k)
            for k in ("poster_anilist", "backdrop_anilist", "anilist_id"):
                if it.get(k):
                    data[k] = it.get(k)
            if "region" in it:
                data["region"] = it.get("region")
            if isinstance(it.get("mikan"), list):
                data["mikan"] = list(it["mikan"])
            if "has_res" in it:
                data["has_res"] = bool(it.get("has_res"))
            prefs = self._tmdb_prefs()
            cover = self.cover_prefs()
            images = data.get("images") if isinstance(data.get("images"), dict) else {}
            merged = dict(it)
            for cat in ("poster", "backdrop"):
                if not merged.get(cat + "_langs") and isinstance(images.get(cat), list):
                    lm: dict[str, str] = {}
                    for x in images.get(cat):
                        if isinstance(x, dict) and x.get("path"):
                            lang = str(x.get("lang") or "")
                            if lang not in lm:
                                lm[lang] = str(x["path"])
                    merged[cat + "_langs"] = lm
            for key in ("poster_anilist", "backdrop_anilist"):
                if not merged.get(key) and data.get(key):
                    merged[key] = data.get(key)
            if data.get("poster_bgm"):
                merged.setdefault("poster_bgm", data.get("poster_bgm"))
            if not merged.get("poster_bgm") and isinstance(data.get("subject"), dict):
                simg = data["subject"].get("images") if isinstance(data["subject"].get("images"), dict) else {}
                merged["poster_bgm"] = simg.get("large") or simg.get("medium") or simg.get("common") or ""
            pp, pfrom = self._resolve_image(merged, "poster", prefs, cover=cover)
            bb, bfrom = self._resolve_image(merged, "backdrop", prefs, cover=cover)
            data["preferred_poster"] = pp
            data["preferred_backdrop"] = bb
            data["preferred_poster_from"] = pfrom
            data["preferred_backdrop_from"] = bfrom
            if "has_res" in it and "has_res" not in data:
                data["has_res"] = it.get("has_res")
            if not isinstance(data.get("ratings"), dict) and isinstance(it.get("ratings"), dict):
                data["ratings"] = dict(it["ratings"])
            data["poster_lang"] = prefs["poster_lang"]
            data["backdrop_lang"] = prefs["backdrop_lang"]
        except (OSError, ValueError):
            pass
        zh_summary = str(data.get("summary_zh") or "").strip()
        if zh_summary:
            data["summary"] = zh_summary
            if isinstance(data.get("subject"), dict):
                data["subject"] = {**data["subject"], "summary_zh": zh_summary}
        rels = data.get("relations")
        if isinstance(rels, list):
            out_rels = []
            for r in rels:
                if isinstance(r, dict) and str(r.get("id", "")).isdigit():
                    r = dict(r, ready=self._meta_path(int(r["id"])).is_file())
                out_rels.append(r)
            data["relations"] = out_rels
        try:
            data["subs"] = await self.subs_for_meta(data)
        except Exception:  # noqa: BLE001
            data["subs"] = []
        return data

    async def push_scope(self, bgm: int) -> dict[str, Any]:
        if not isinstance(bgm, int) or bgm <= 0:
            raise ServiceError("bgm 不合法")
        items: list[int] = []
        try:
            raw = json.loads(self.SCOPE_FILE.read_text("utf-8"))
            if isinstance(raw, dict):
                raw = raw.get("bgm") or []
            if isinstance(raw, list):
                for x in raw:
                    try:
                        v = int(x)
                    except (TypeError, ValueError):
                        continue
                    if v > 0 and v != bgm and v not in items:
                        items.append(v)
        except (OSError, ValueError):
            items = []
        items.insert(0, bgm)
        items = items[:300]
        payload = json.dumps({"bgm": items}, ensure_ascii=False)
        try:
            if self.SCOPE_FILE.is_file() and self.SCOPE_FILE.read_text("utf-8") == payload:
                self._request_ondemand(bgm)
                return {"ok": True, "scope": items}
        except OSError:
            pass
        self.SCOPE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.SCOPE_FILE.parent / ".scope.tmp"
        tmp.write_text(payload, "utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, self.SCOPE_FILE)
        self._request_ondemand(bgm)
        return {"ok": True, "scope": items}

    async def remove_scope(self, bgm: int) -> dict[str, Any]:
        """把某个 bgm 从采集器追番范围里移除（保留其余条目）。"""
        try:
            target = int(bgm)
        except (TypeError, ValueError) as exc:
            raise ServiceError("bgm 不合法") from exc
        items: list[int] = []
        try:
            raw = json.loads(self.SCOPE_FILE.read_text("utf-8"))
            if isinstance(raw, dict):
                raw = raw.get("bgm") or []
            if isinstance(raw, list):
                for x in raw:
                    try:
                        v = int(x)
                    except (TypeError, ValueError):
                        continue
                    if v > 0 and v != target and v not in items:
                        items.append(v)
        except (OSError, ValueError):
            items = []
        payload = json.dumps({"bgm": items}, ensure_ascii=False)
        existed = False
        try:
            if self.SCOPE_FILE.is_file():
                before = json.loads(self.SCOPE_FILE.read_text("utf-8"))
                b = before.get("bgm") if isinstance(before, dict) else before
                existed = isinstance(b, list) and target in [int(x) for x in b if str(x).isdigit()]
        except (OSError, ValueError):
            pass
        self.SCOPE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.SCOPE_FILE.parent / ".scope.tmp"
        tmp.write_text(payload, "utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, self.SCOPE_FILE)
        return {"ok": True, "removed": existed, "scope": items}

    async def bangumi_follow(self, bgm: int) -> dict[str, Any]:
        """Bangumi「在看」→ 确保该番有启用的订阅：已有则恢复，没有则按全局订阅规则自动选源并订阅。"""
        try:
            bgm = int(bgm)
        except (TypeError, ValueError):
            return {"ok": False, "action": "error", "message": "bgm 不合法"}
        existing = await self.subscription_by_bgm(bgm)
        if existing is not None:
            sid = str(existing.get("id") or "")
            await self.bgm_set_subscription_state(bgm, "resume")
            try:
                await self.check_subscription(sid)
                return {"ok": True, "action": "resumed", "subscription_id": sid, "message": "已恢复原有订阅"}
            except Exception as exc:  # noqa: BLE001
                return {"ok": True, "action": "resumed", "subscription_id": sid,
                        "message": f"已恢复原有订阅（检查失败：{describe_light(exc)}）"}
        meta = self._read_meta_file(bgm)
        if meta is None:
            await self.push_scope(bgm)
            return {"ok": False, "action": "pending", "message": "元数据未就绪，已加入追番范围，稍后自动重试"}
        sug = await self.suggest(bgm)
        if not sug.get("rule") or sug.get("reason") in ("no_rules", "invalid_bgm"):
            return {"ok": False, "action": "no_rule",
                    "message": "没有启用的订阅规则，已跳过自动追番；请到「订阅规则」页配置并启用规则"}
        group = str(sug.get("group") or "")
        resolution = str(sug.get("resolution") or "")
        rel = await self.releases(bgm)
        items = rel.get("items") or []
        pick = None
        for it in items:
            if str(it.get("group") or "") == group and (not resolution or str(it.get("resolution") or "") == resolution):
                pick = it
                break
        if pick is None:
            for it in items:
                if str(it.get("group") or "") == group:
                    pick = it
                    break
        title = meta.get("name_cn") or meta.get("name") or str(bgm)
        rss_url = str((pick or {}).get("rss_url") or "")
        try:
            season = int((pick or {}).get("season") or 1)
        except (TypeError, ValueError):
            season = 1
        fallback = False
        if not rss_url:
            # 尚无该组资源（新番未开播/无 releases）：按规则首选字幕组 + 标题构造蜜柑搜索 RSS
            fallback = True
            term = (quote(group) + "+" if group else "") + quote(title)
            rss_url = "https://mikanani.me/RSS/Search?searchstr=%s" % term
        poster = ""
        simg = ((meta.get("subject") or {}).get("images") or {}) if isinstance(meta.get("subject"), dict) else {}
        for k in ("large", "medium", "common"):
            if simg.get(k):
                poster = str(simg[k])
                break
        lim = 1
        if sug.get("limit_mode") == "recent_n":
            try:
                lim = max(1, min(30, int(sug.get("recent_n") or 1)))
            except (TypeError, ValueError):
                lim = 1
        try:
            res = await self.subscribe(
                rss_url=rss_url,
                title=title,
                season=season,
                limit=lim,
                poster=poster or None,
                group=group or None,
                resolution=resolution or None,
                bgm=bgm,
                auto=True,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "action": "failed", "message": describe_light(exc)}
        rec = res.get("subscription") or {}
        sid = str(rec.get("id") or "")
        if sid:
            async with self._subs_lock:
                subs = await self.kv.get("subscriptions") or []
                for s in subs:
                    if s.get("id") == sid:
                        s["auto_by"] = "bangumi"
                await self.kv.set("subscriptions", subs)
        await self.push_scope(bgm)
        rule_desc = f"{group or '任意字幕组'} / {resolution or '任意分辨率'}"
        if res.get("ok"):
            base_msg = (f"已按规则首选（{rule_desc}）创建搜索订阅，暂无匹配片源，开播后自动转存"
                        if fallback else f"已按规则订阅（{rule_desc}）")
            return {"ok": True, "action": "subscribed", "subscription_id": sid, "message": base_msg}
        tmsg = str(((res.get("transfer") or {}).get("message")) or "")[:120]
        if sid and (("没有可转存" in tmsg) or ("都已经转存过" in tmsg)):
            base_msg = (f"已按规则首选（{rule_desc}）创建搜索订阅，暂无新集，开播后自动转存"
                        if fallback else f"已按规则订阅（{rule_desc}），暂无新集")
            return {"ok": True, "action": "subscribed", "subscription_id": sid, "message": base_msg}
        return {"ok": False, "action": "subscribed", "subscription_id": sid,
                "message": f"订阅已创建，但首次转存失败：{tmsg}" if tmsg else "订阅已创建，但首次转存未成功"}

    def _load_search_index(self) -> tuple[list[dict[str, Any]], dict[int, dict[str, Any]]]:
        """搜索衍生数据与 _load_index 的原始快照同步失效。"""
        items = self._load_index()
        if self._search_index_cache is not None:
            return self._search_index_cache
        entries: list[dict[str, Any]] = []
        by: dict[int, dict[str, Any]] = {}
        if isinstance(items, dict):
            for it in items.values():
                if not isinstance(it, dict) or not it.get("bgm"):
                    continue
                try:
                    bid = int(it.get("bgm"))
                except (TypeError, ValueError):
                    continue
                if bid <= 0:
                    continue
                tags = _str_tags(it.get("tags"))
                names = [it.get("name"), it.get("name_cn")]
                row = {
                    "bgm": bid,
                    "name": it.get("name"),
                    "name_cn": it.get("name_cn"),
                    "date": it.get("date"),
                    "score": it.get("score"),
                    "poster": it.get("poster"),
                    "summary": (it.get("summary") or "")[:200],
                    "tags": tags,
                }
                if isinstance(it.get("ratings"), dict):
                    row["ratings"] = dict(it["ratings"])
                elif row.get("score"):
                    row["ratings"] = {"bgm": row["score"], "tmdb": None, "mal": None, "anilist": None}
                entries.append(
                    {
                        "bid": bid,
                        "row": row,
                        "raw": it,
                        "tags": tags,
                        "name_norms": tuple(_search_norm(n) for n in names if n),
                        "tag_set": frozenset(_search_norm(t) for t in tags if t),
                    }
                )
                by[bid] = row
        if self._index_snapshot:
            self._search_index_cache = (entries, by)
        return entries, by

    def _remember_search(self, nq: str, result: dict[str, Any]) -> None:
        if len(_SEARCH_CACHE) >= _SEARCH_CACHE_MAX and nq not in _SEARCH_CACHE:
            oldest = min(_SEARCH_CACHE, key=lambda k: _SEARCH_CACHE[k][0])
            _SEARCH_CACHE.pop(oldest, None)
        _SEARCH_CACHE[nq] = (time.time(), result)

    async def _fetch_bangumi_search(self, keyword: str, nq: str) -> list[dict[str, Any]]:
        now = time.time()
        cached = self._search_api_cache.get(nq)
        if cached and now - cached[0] < cached[2]:
            return [dict(x) for x in cached[1]]
        url = "https://api.bgm.tv/search/subject/%s?type=2&responseGroup=medium&max_results=20" % quote(keyword)
        rows: list[dict[str, Any]] = []
        ok = False
        try:
            resp = await net.get_hub().get(
                "bangumi", url, headers={"Accept": "application/json"},
                cache_ttl=_SEARCH_API_TTL, negative_ttl=300, stale_ttl=86400,
            )
            if resp.status_code < 400:
                ok = True
                data = resp.json()
                for it in data.get("list") or []:
                    images = it.get("images") or {}
                    rows.append(
                        {
                            "bgm": it.get("id"),
                            "name": it.get("name"),
                            "name_cn": it.get("name_cn"),
                            "date": it.get("date"),
                            "score": (it.get("rating") or {}).get("score"),
                            "poster": images.get("large") or images.get("common") or images.get("medium"),
                            "summary": (it.get("summary") or "")[:200],
                            "tags": _str_tags(it.get("tags")),
                        }
                    )
        except Exception as exc:  # noqa: BLE001
            ok = False
            logging.getLogger("anime115").warning(
                "Bangumi 搜索接口失败（%s）：%s", type(exc).__name__, str(exc)[:160]
            )
        if ok:
            ttl = _SEARCH_API_TTL if rows else _SEARCH_API_EMPTY_TTL
            if len(self._search_api_cache) >= _SEARCH_CACHE_MAX and nq not in self._search_api_cache:
                oldest = min(self._search_api_cache, key=lambda k: self._search_api_cache[k][0])
                self._search_api_cache.pop(oldest, None)
            self._search_api_cache[nq] = (now, rows, ttl)
        return [dict(x) for x in rows]

    async def search_bgm(self, q: str) -> dict[str, Any]:
        keyword = (q or "").strip()
        if not keyword:
            return {"items": []}
        nq = _search_norm(keyword)
        if not nq:
            return {"items": []}
        now = time.time()
        hit_cache = _SEARCH_CACHE.get(nq)
        if hit_cache and now - hit_cache[0] < _SEARCH_API_TTL:
            return hit_cache[1]

        entries, by = self._load_search_index()
        merged: dict[int, dict[str, Any]] = {}
        raw_sources: dict[int, dict[str, Any]] = {}
        local_hits = 0
        for ent in entries:
            sc = max((_fuzzy_score(nq, n) for n in ent["name_norms"]), default=0)
            if sc <= 0 and nq not in ent["tag_set"]:
                continue
            row = dict(ent["row"])
            row["tags"] = list(ent["tags"])
            merged[ent["bid"]] = row
            if isinstance(ent.get("raw"), dict):
                raw_sources[ent["bid"]] = ent["raw"]
            local_hits += 1

        # 本地命中充足时直接返回，不等待外部接口；不足时短暂等待 API 补充，失败/超时仅用本地结果。
        if local_hits < _SEARCH_LOCAL_ENOUGH:
            try:
                api_rows = await asyncio.wait_for(
                    self._fetch_bangumi_search(keyword, nq),
                    timeout=_SEARCH_API_TIMEOUT + 0.4,
                )
            except (asyncio.TimeoutError, httpx.HTTPError, ValueError):
                api_rows = []
            for row in api_rows:
                try:
                    bid = int(row.get("bgm") or 0)
                except (TypeError, ValueError):
                    continue
                if bid <= 0:
                    continue
                hit = by.get(bid)
                if hit:
                    if isinstance(hit.get("ratings"), dict):
                        row["ratings"] = hit["ratings"]
                    if hit.get("tags"):
                        row["tags"] = _str_tags(hit.get("tags"))
                    if hit.get("poster"):
                        row["poster"] = row.get("poster") or hit.get("poster")
                if "ratings" not in row and row.get("score"):
                    row["ratings"] = {"bgm": row.get("score"), "tmdb": None, "mal": None, "anilist": None}
                if bid not in merged:
                    merged[bid] = row

        prefs = self._tmdb_prefs()
        cover = self.cover_prefs()
        scored: list[tuple[int, float, dict[str, Any]]] = []
        for row in merged.values():
            row_tags = _str_tags(row.get("tags"))
            if _looks_non_jp(row_tags):
                continue
            names = [row.get("name"), row.get("name_cn")]
            sc = max((_fuzzy_score(nq, _search_norm(n)) for n in names if n), default=0)
            if sc <= 0:
                # 别名/常见称呼在 Bangumi 标签里（如 航海王 的「海贼王」标签）：仅在精确命中标签时采纳
                if any(_search_norm(t) == nq for t in row_tags if t):
                    sc = 66
            if sc <= 0:
                continue
            try:
                score = float(row.get("score") or 0)
            except (TypeError, ValueError):
                score = 0.0
            row.pop("tags", None)
            try:
                bid = int(row.get("bgm") or 0)
            except (TypeError, ValueError):
                bid = 0
            src = raw_sources.get(bid)
            src = dict(src) if isinstance(src, dict) else dict(row)
            if not src.get("poster_bgm") and row.get("poster"):
                src["poster_bgm"] = row.get("poster")
            poster, _pfrom = self._resolve_image(src, "poster", prefs, cover=cover)
            if poster:
                row["poster"] = poster
            scored.append((sc, score, row))
        scored.sort(key=lambda x: (-x[0], -x[1], int(x[2].get("bgm") or 0)))
        result = {"items": [x[2] for x in scored[:24]], "query": keyword}
        self._remember_search(nq, result)
        return result

    # ---------------------------------------------------------------- 全局订阅规则
    # ---------------------------------------------------------------- 全局订阅规则
    # 规则实现见 rules_service.RuleService；这里只保留薄委托，避免调用方改动。

    @staticmethod
    def _norm_rule(raw: dict[str, Any], idx: int = 0) -> dict[str, Any]:
        return RuleService.norm_rule(raw, idx)

    @staticmethod
    def _validate_rule_patterns(rec: dict[str, Any]) -> None:
        RuleService.validate_patterns(rec)

    @staticmethod
    def _pick_from_rule(items: list[dict[str, Any]], rule: dict[str, Any]) -> tuple[str, str] | None:
        return RuleService.pick_from_rule(items, rule)

    async def get_rules(self) -> list[dict[str, Any]]:
        return await self.rules.get_rules()

    async def save_rule(self, body: dict[str, Any]) -> dict[str, Any]:
        return await self.rules.save_rule(body)

    async def delete_rule(self, rid: str) -> dict[str, Any]:
        return await self.rules.delete_rule(rid)

    async def reorder_rules(self, ids: list[str]) -> dict[str, Any]:
        return await self.rules.reorder_rules(ids)

    async def suggest(self, bgm: int) -> dict[str, Any]:
        """按全局订阅规则给这部剧推荐字幕组 / 分辨率（供订阅抽屉默认预选 / 一键按规则订阅）。
        片源尚未出现或没有命中规则时，回退到启用规则的首选字幕组/分辨率（fallback=True），
        供自动追番构造蜜柑搜索 RSS 订阅。"""
        out: dict[str, Any] = {"bgm": bgm, "rule": None, "group": None, "resolution": None,
                               "limit_mode": "new", "recent_n": 1, "auto_subscribe": False, "subtitles": [],
                               "subtitle_tags": [], "subtitle_effect": "", "include": [], "exclude": [], "fallback": False, "reason": ""}
        if not isinstance(bgm, int) or bgm <= 0:
            out["reason"] = "invalid_bgm"
            return out
        rules = [r for r in await self.get_rules() if r.get("enabled")]
        if not rules:
            out["reason"] = "no_rules"
            return out
        try:
            rel = await self.releases(bgm)
        except Exception:  # noqa: BLE001
            rel = {"items": []}
        items = rel.get("items") or []
        air_wd = (self._load_index().get(str(bgm)) or {}).get("air_weekday")
        if items:
            for rule in rules:
                if rule.get("airing_only") and not air_wd:
                    continue
                hit = self._pick_from_rule(items, rule)
                if not hit:
                    continue
                group, res = hit
                out.update({
                    "rule": {"id": rule.get("id"), "name": rule.get("name")},
                    "group": group or None,
                    "resolution": res or None,
                    "limit_mode": rule.get("limit_mode") or "new",
                    "recent_n": rule.get("recent_n") or 1,
                    "auto_subscribe": bool(rule.get("auto_subscribe")),
                    "subtitles": rule.get("subtitles") or [],
                    "subtitle_tags": rule.get("subtitle_tags") or [],
                    "subtitle_effect": rule.get("subtitle_effect") or "",
                    "include": rule.get("include") or [],
                    "exclude": rule.get("exclude") or [],
                })
                return out
        # 回退：按启用规则（已按 priority 排序）的首选字幕组 / 分辨率
        rule = rules[0]
        groups = [str(g).strip() for g in (rule.get("groups") or []) if str(g).strip()]
        resolutions = [str(r).strip() for r in (rule.get("resolutions") or []) if str(r).strip()]
        out.update({
            "rule": {"id": rule.get("id"), "name": rule.get("name")},
            "group": groups[0] if groups else None,
            "resolution": resolutions[0] if resolutions else None,
            "limit_mode": rule.get("limit_mode") or "new",
            "recent_n": rule.get("recent_n") or 1,
            "auto_subscribe": bool(rule.get("auto_subscribe")),
            "subtitles": rule.get("subtitles") or [],
            "subtitle_tags": rule.get("subtitle_tags") or [],
            "subtitle_effect": rule.get("subtitle_effect") or "",
            "include": rule.get("include") or [],
            "exclude": rule.get("exclude") or [],
            "fallback": True,
            "reason": "暂无匹配片源，已按规则首选字幕组/分辨率生成搜索订阅",
        })
        return out

    @staticmethod
    def _enrich_release_item(it: dict[str, Any]) -> None:
        title = str(it.get("title") or "")
        if not isinstance(it.get("subtitle_tags"), list):
            it["subtitle_tags"] = naming.classify_subtitles(title)
        info = naming.parse_release(title)
        ep, ep_end = it.get("episode"), it.get("episode_end")
        if isinstance(ep, int) and isinstance(ep_end, int) and ep_end > ep:
            it["is_batch"] = True
        else:
            it["is_batch"] = bool(info.is_batch)
        if info.episode is not None and ep is None:
            it["episode"] = info.episode
        if info.episode_end and (
            (info.episode is None) or (info.episode_end > info.episode)
        ):
            cur = it.get("episode_end")
            if not isinstance(cur, int) or cur <= int(it.get("episode") or 0):
                it["episode_end"] = info.episode_end

    async def releases(self, bgm: int) -> dict[str, Any]:
        meta = await self.bgm_meta(bgm)
        cached = self.RELEASES_DIR / ("%d.json" % bgm)
        if cached.is_file():
            try:
                data = json.loads(cached.read_text("utf-8"))
                items = data.get("items") or []
                for it in items:
                    if isinstance(it, dict):
                        self._enrich_release_item(it)
                return {
                    "items": items,
                    "groups": sorted({x.get("group") for x in items if x.get("group")}),
                    "mikan": meta.get("mikan") or [],
                    "title": data.get("title") or meta.get("name_cn") or meta.get("name"),
                    "cached": True,
                    "pending": False,
                }
            except (OSError, ValueError):
                pass
        ids = [int(x) for x in (meta.get("mikan") or [])]
        title = meta.get("name_cn") or meta.get("name") or ""
        airing = bool(meta.get("air_weekday"))
        has_res = bool(meta.get("has_res") or ids)
        out: list[dict[str, Any]] = []
        for mid in ids:
            url = "https://mikanani.me/RSS/Bangumi?bangumiId=%d" % mid
            try:
                items = await self.fetch_rss(url)
            except Exception:  # noqa: BLE001
                continue
            for it in items:
                info = naming.parse_release(it.get("title") or "")
                group = info.group or ""
                out.append(
                    {
                        "mikan": mid,
                        "title": it.get("title"),
                        "torrent": it.get("torrent"),
                        "size": it.get("size") or 0,
                        "pub": it.get("pub") or "",
                        "group": group,
                        "episode": info.episode,
                        "episode_end": info.episode_end,
                        "is_batch": bool(info.is_batch),
                        "resolution": info.resolution,
                        "subtitle": ",".join(info.subs),
                        "subtitle_tags": naming.classify_subtitles(it.get("title") or ""),
                        "season": info.season,
                        "rss_url": "https://mikanani.me/RSS/Search?searchstr=%s+%s"
                        % (quote(group or ""), quote(title)),
                    }
                )
        out.sort(key=lambda x: (x.get("pub") or "", x.get("episode") or 0), reverse=True)
        groups = sorted({r["group"] for r in out if r["group"]})
        pending = bool(airing and (not out or (not has_res and not ids)))
        return {"items": out[:200], "groups": groups, "mikan": ids, "title": title, "pending": pending}

    COLLECTOR_STATUS = paths.COLLECTOR_STATUS

    DISCOVER_CACHE = CACHE_DIR / "discover.json"
    DISCOVER_TTL = 600

    def _discover_build(self) -> dict[str, Any]:
        from datetime import date

        def _score(it: dict[str, Any]) -> float:
            try:
                return float(it.get("score") or 0)
            except (TypeError, ValueError):
                return 0.0

        def _bgm(it: dict[str, Any]) -> int:
            try:
                return int(it.get("bgm") or 0)
            except (TypeError, ValueError):
                return 0

        items: list[dict[str, Any]] = []
        week_map: dict[int, list[dict[str, Any]]] = {w: [] for w in range(1, 8)}
        week_seen: set[int] = set()
        prefs = self._tmdb_prefs()
        cover = self.cover_prefs()
        for raw_it in self._load_index().values():
            if not (
                isinstance(raw_it, dict)
                and raw_it.get("bgm")
                and (raw_it.get("name_cn") or raw_it.get("name"))
                and (raw_it.get("poster") or raw_it.get("backdrop"))
            ):
                continue
            it = self._apply_image_prefs(raw_it, prefs, cover=cover)
            if it.get("has_res") is True:
                items.append(it)
            if not _is_jp_anime(it):
                continue
            try:
                wd_item = int(it.get("air_weekday") or 0)
            except (TypeError, ValueError):
                wd_item = 0
            bgm_id = _bgm(it)
            if 1 <= wd_item <= 7 and bgm_id and bgm_id not in week_seen:
                week_seen.add(bgm_id)
                week_map[wd_item].append(it)

        today = date.today()
        wd = today.isoweekday()

        week = [
            {
                "weekday": day,
                "items": sorted(week_map[day], key=lambda it: (-_score(it), -_bgm(it))),
            }
            for day in range(1, 8)
        ]

        hero = sorted(
            [it for it in items if it.get("backdrop") and it.get("air_weekday")],
            key=lambda it: (-_score(it), -_bgm(it)),
        )[:8]

        today_items = sorted(
            [it for it in items if it.get("air_weekday") == wd],
            key=lambda it: (-_score(it), -_bgm(it)),
        )[:24]

        sm = ((today.month - 1) // 3) * 3 + 1
        s_start = "%04d-%02d-01" % (today.year, sm)
        if sm == 10:
            s_end = "%04d-01-01" % (today.year + 1)
        else:
            s_end = "%04d-%02d-01" % (today.year, sm + 3)
        season = sorted(
            [it for it in items if s_start <= (it.get("date") or "") < s_end],
            key=lambda it: ((it.get("date") or ""), _score(it)),
            reverse=True,
        )[:24]

        def _anilist(it: dict[str, Any]) -> float:
            try:
                return float(((it.get("ratings") or {}).get("anilist")) or 0)
            except (TypeError, ValueError):
                return 0.0

        top_pool = [it for it in items if _score(it) >= 6.0 or _anilist(it) > 0]
        top = sorted(
            top_pool,
            key=lambda it: (-(_anilist(it) or 0), -_score(it), -_bgm(it)),
        )[:24]

        related: list[dict[str, Any]] = []
        if hero:
            by_id = {_bgm(it): it for it in items}
            seen = {_bgm(it) for it in hero}
            roots = hero[:8]
            franchise_counts: dict[str, int] = {}

            def _franchise(x: dict[str, Any]) -> str:
                nm = _norm_name(x.get("name_cn") or x.get("name"))
                if "航海王" in nm or "海贼王" in nm or "onepiece" in nm:
                    return "onepiece"
                return nm[:4] or str(_bgm(x))

            buckets: list[list[dict[str, Any]]] = []
            for head in roots:
                bucket: list[dict[str, Any]] = []
                try:
                    meta = json.loads(self._meta_path(_bgm(head)).read_text("utf-8"))
                except (OSError, ValueError):
                    meta = {}
                for rel in meta.get("relations") or []:
                    if not isinstance(rel, dict) or rel.get("type") != 2:
                        continue
                    try:
                        rid = int(rel.get("id"))
                    except (TypeError, ValueError):
                        continue
                    if rid in by_id and rid not in seen and all(_bgm(x) != rid for x in bucket):
                        item = dict(by_id[rid])
                        item["relation"] = rel.get("relation") or ""
                        bucket.append(item)
                    if len(bucket) >= 2:
                        break
                if bucket:
                    buckets.append(bucket)
            while len(related) < 8 and any(buckets):
                for bucket in buckets:
                    if bucket and len(related) < 8:
                        item = bucket.pop(0)
                        fk = _franchise(item)
                        if franchise_counts.get(fk, 0) >= 2:
                            continue
                        franchise_counts[fk] = franchise_counts.get(fk, 0) + 1
                        seen.add(_bgm(item))
                        related.append(item)
            if len(related) < 8:
                for it in top:
                    if _bgm(it) in seen:
                        continue
                    fk = _franchise(it)
                    if franchise_counts.get(fk, 0) >= 2:
                        continue
                    franchise_counts[fk] = franchise_counts.get(fk, 0) + 1
                    extra = dict(it)
                    extra["relation"] = ""
                    related.append(extra)
                    seen.add(_bgm(it))
                    if len(related) >= 8:
                        break

        return {
            "ver": 6,
            "generated_at": int(time.time()),
            "weekday": wd,
            "hero": hero,
            "today": today_items,
            "season": season,
            "top": top,
            "related": related,
            "week": week,
            "airing_total": len(week_seen),
            "total": len(items),
        }

    async def discover(self) -> dict[str, Any]:
        now = time.time()
        try:
            if self.DISCOVER_CACHE.is_file() and now - self.DISCOVER_CACHE.stat().st_mtime < self.DISCOVER_TTL:
                cached = json.loads(self.DISCOVER_CACHE.read_text("utf-8"))
                if isinstance(cached, dict) and "hero" in cached and cached.get("ver") == 6:
                    return cached
        except (OSError, ValueError):
            pass
        payload = self._discover_build()
        try:
            self.DISCOVER_CACHE.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.DISCOVER_CACHE.parent / ".discover.tmp"
            tmp.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
            os.chmod(tmp, 0o644)
            os.replace(tmp, self.DISCOVER_CACHE)
        except OSError:
            pass
        return payload

    async def collector_status(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        try:
            out = json.loads(self.COLLECTOR_STATUS.read_text("utf-8"))
        except (OSError, ValueError):
            out = {}
        try:
            raw = json.loads(self.SCOPE_FILE.read_text("utf-8"))
            out["scope_count"] = len(raw.get("bgm") or []) if isinstance(raw, dict) else 0
        except (OSError, ValueError):
            out["scope_count"] = int(out.get("scope") or 0)
        try:
            out["meta_files"] = len([p for p in self.META_DIR.glob("*.json") if p.name not in ("index.json", "collector-status.json")])
        except OSError:
            out["meta_files"] = 0
        return out

    @staticmethod
    def _poster_host_ok(url: str) -> str:
        """封面地址白名单校验：仅 http/https，且主机（含重定向后的每一跳）都在白名单内。"""
        from urllib.parse import urlparse

        try:
            parsed = urlparse(url)
        except ValueError:
            return ""
        if parsed.scheme not in ("http", "https"):
            return ""
        host = (parsed.hostname or "").lower()
        if not host or parsed.username or parsed.password:
            return ""
        if not any(host == h or host.endswith("." + h) for h in ALLOWED_POSTER_HOSTS):
            return ""
        return host

    async def fetch_poster(self, url: str, width: int = 780) -> tuple[bytes, str]:
        """把封面拉到本地缓存再回给浏览器（tmdb 在国内直连不通）。

        持久化图片缓存 + TTL + 负缓存 + 并发单飞 + 容量 LRU + 过期兜底。
        """
        host = self._poster_host_ok(url)
        if not host:
            raise ServiceError("不支持的封面来源")

        size = max(92, min(int(width or 780), 1280))
        fetch_url = url
        if host == "image.tmdb.org":
            fetch_url = re.sub(r"/t/p/w\d+/", "/t/p/w%d/" % size, url)

        cache_dir = self.poster_cache.path()
        cache_dir.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha1(fetch_url.encode()).hexdigest()
        neg_path = cache_dir / (key + ".neg")
        try:
            if neg_path.exists() and float(neg_path.read_text("ascii").strip() or 0) > time.time():
                raise ServiceError("封面不存在（已缓存失败结果）")
        except ValueError:
            pass
        except OSError:
            pass

        cached_path: Path | None = None
        cached_mime = "image/jpeg"
        for ext, mime in ((".jpg", "image/jpeg"), (".png", "image/png"), (".webp", "image/webp"), (".svg", "image/svg+xml")):
            candidate = cache_dir / (key + ext)
            if candidate.exists() and candidate.stat().st_size > 0:
                cached_path, cached_mime = candidate, mime
                break
        try:
            if cached_path is not None and time.time() - cached_path.stat().st_mtime <= POSTER_TTL:
                return cached_path.read_bytes(), cached_mime
        except OSError:
            cached_path = None

        running = self._poster_inflight.get(key)
        if running is not None and not running.done():
            return await asyncio.shield(running)
        task = asyncio.create_task(self._download_poster(fetch_url, host, key, cached_path, cached_mime))
        self._poster_inflight[key] = task
        try:
            return await task
        finally:
            if self._poster_inflight.get(key) is task:
                self._poster_inflight.pop(key, None)

    async def _download_poster(self, fetch_url: str, host: str, key: str,
                               cached_path: Path | None, cached_mime: str) -> tuple[bytes, str]:
        cache_dir = self.poster_cache.path()
        cache_dir.mkdir(parents=True, exist_ok=True)
        upstream = net.get_hub().client("image")
        target = fetch_url
        resp: httpx.Response | None = None
        try:
            for _hop in range(3):
                if not self._poster_host_ok(target):
                    raise ServiceError("不支持的封面来源")
                resp = await upstream.get(
                    target, headers={"Accept": "image/avif,image/webp,image/*,*/*;q=0.8"},
                    follow_redirects=False, use_cache=False,
                )
                if resp.status_code in (301, 302, 303, 307, 308):
                    loc = resp.headers.get("location") or ""
                    if not loc:
                        break
                    target = str(httpx.URL(target).join(loc))
                    continue
                break
        except ServiceError:
            raise
        except (httpx.HTTPError, OSError) as exc:
            if cached_path is not None:
                try:
                    return cached_path.read_bytes(), cached_mime
                except OSError:
                    pass
            raise ServiceError(f"封面下载失败：{type(exc).__name__}") from exc

        if resp is None:
            if cached_path is not None:
                try:
                    return cached_path.read_bytes(), cached_mime
                except OSError:
                    pass
            raise ServiceError("封面下载失败")

        if resp.status_code in (404, 410):
            if cached_path is not None:
                try:
                    return cached_path.read_bytes(), cached_mime
                except OSError:
                    pass
            try:
                neg_path = cache_dir / (key + ".neg")
                tmp = neg_path.with_name(neg_path.name + ".tmp")
                tmp.write_text(str(time.time() + POSTER_NEG_TTL), "ascii")
                os.replace(tmp, neg_path)
            except OSError:
                pass
            raise ServiceError("封面下载失败 HTTP %s" % resp.status_code)
        if resp.status_code != 200:
            if cached_path is not None:
                try:
                    return cached_path.read_bytes(), cached_mime
                except OSError:
                    pass
            raise ServiceError("封面下载失败 HTTP %s" % resp.status_code)

        ctype = (resp.headers.get("content-type") or "image/jpeg").split(";")[0].strip()
        if not ctype.startswith("image/"):
            ctype = "image/jpeg"
        ext = {"image/png": ".png", "image/webp": ".webp", "image/svg+xml": ".svg"}.get(ctype, ".jpg")
        target_path = cache_dir / (key + ext)
        try:
            tmp = target_path.with_name(target_path.name + ".tmp")
            tmp.write_bytes(resp.content)
            os.replace(tmp, target_path)
            # 顺手移除旧扩展名文件，避免同一 key 多份冗余
            for old_ext in (".jpg", ".png", ".webp", ".svg"):
                old = cache_dir / (key + old_ext)
                if old != target_path and old.exists():
                    try:
                        old.unlink()
                    except OSError:
                        pass
            try:
                neg = cache_dir / (key + ".neg")
                if neg.exists():
                    neg.unlink()
            except OSError:
                pass
            self.poster_cache.cleanup("lru")
        except OSError:
            pass
        return resp.content, ctype

    def _prune_poster_cache(self) -> dict[str, Any]:
        """兼容旧调用名：按运行时上限清理一次。"""
        return self.poster_cache.cleanup("lru")

    async def _refresh_poster_cache_limit(self) -> int:
        return await self.poster_cache.load_limit(self.kv)

    async def poster_cache_status(self) -> dict[str, Any]:
        await self._refresh_poster_cache_limit()
        return {"ok": True, **self.poster_cache.status()}

    async def set_poster_cache_limit(self, limit_mb: Any) -> dict[str, Any]:
        await self.poster_cache.save_limit(self.kv, limit_mb)
        cleaned = self.poster_cache.cleanup("lru")
        return {"ok": True, "cleaned": cleaned, "status": self.poster_cache.status()}

    async def cleanup_poster_cache(self, mode: str = "lru") -> dict[str, Any]:
        await self._refresh_poster_cache_limit()
        res = self.poster_cache.cleanup(mode)
        return {"ok": True, **res, "status": self.poster_cache.status()}

    async def set_subscription_poster(self, sid: str, poster: str) -> dict:
        async with self._subs_lock:
            subs = await self.kv.get("subscriptions") or []
            hit = next((s for s in subs if s.get("id") == sid), None)
            if hit is None:
                raise ServiceError("订阅不存在")
            hit["poster"] = poster
            await self.kv.set("subscriptions", subs)
            return {"ok": True, "subscription": hit}

    async def reorganize(self, tid: str | None = None, force: bool = False) -> dict[str, Any]:
        """对已完成/改名失败的任务重跑一次改名（不会重新下载）。"""
        async with self._poll_lock:
            return await self._reorganize(tid, force)

    async def _reorganize(self, tid: str | None, force: bool) -> dict[str, Any]:
        alist = await self.active()
        active = await self.active_name()
        history = await self.kv.get("history") or []
        done: list[dict[str, Any]] = []
        for entry in history:
            if entry.get("state") not in {"done", "rename_failed"}:
                continue
            if tid and entry.get("tid") != tid:
                continue
            if "before_names" not in entry:
                if tid:
                    done.append({"tid": tid, "ok": False, "message": "旧任务缺少提交前的文件清单，无法安全整理"})
                continue
            if entry.get("panel") and entry["panel"] != active:
                done.append({"tid": entry.get("tid"), "ok": False,
                             "message": f"该任务由 {PANEL_LABEL[entry['panel']]} 提交，请先切回再改名"})
                continue
            if not tid and entry.get("state") == "done" and not force:
                continue
            try:
                newly = await self.organize(entry, alist)
                previous = entry.get("renamed") or []
                if isinstance(previous, str):
                    previous = [previous]
                merged = list(dict.fromkeys([*previous, *newly]))
                entry["renamed"] = merged
                if merged and not entry.get("name_after"):
                    entry["name_after"] = merged[0]
                entry["state"] = "done"
                entry.pop("message", None)
                self.jobs.update_by_tid(str(entry.get("tid") or ""), "done", entry=entry)
                done.append({"tid": entry.get("tid"), "ok": True, "renamed": newly})
            except Exception as exc:  # noqa: BLE001
                entry["state"] = "rename_failed"
                entry["message"] = str(exc).strip() or type(exc).__name__
                self.jobs.update_by_tid(
                    str(entry.get("tid") or ""), "rename_failed", entry=entry,
                    error=entry["message"],
                )
                done.append({"tid": entry.get("tid"), "ok": False, "message": entry["message"]})
        await self.kv.set("history", history[-200:])
        return {"ok": all(d["ok"] for d in done) if done else False, "results": done}

    async def drop_task(self, tid: str) -> dict[str, Any]:
        """取消云下载任务并从队列里移除（失败/卡住时可以重来）。"""
        async with self._poll_lock:
            return await self._drop_task(tid)

    async def _drop_task(self, tid: str) -> dict[str, Any]:
        if not tid:
            raise ServiceError("缺少任务号")
        job = self.jobs.get_by_tid(tid)
        if job and job.get("state") in {"submitting", "unknown", "uncertain"}:
            raise ServiceError("任务状态待核对，不能直接移除")
        pending = await self.kv.get("pending") or []
        target = next((e for e in pending if e.get("tid") == tid), None)
        if target:
            if target.get("state") == "unknown" or target.get("panel") not in (None, await self.active_name()):
                raise ServiceError("请先确认原面板中的任务状态")
            alist = await self.active()
            await alist.cancel_task(tid)
        async with self._pending_lock:
            pending = await self.kv.get("pending") or []
            keep = [p for p in pending if p.get("tid") != tid]
            removed = len(pending) - len(keep)
            if removed:
                await self.kv.set("pending", keep)
        history = await self.kv.get("history") or []
        removed += sum(h.get("tid") == tid for h in history)
        history = [h for h in history if h.get("tid") != tid]
        await self.kv.set("history", history)
        self.jobs.delete_by_tid(tid)
        return {"ok": bool(removed or job), "removed": removed or int(bool(job))}

    async def retry_task(self, tid: str) -> dict[str, Any]:
        """仅重试明确失败的步骤，网盘受理情况不明时禁止重发。"""
        async with self._poll_lock:
            return await self._retry_task(tid)

    async def _retry_task(self, tid: str) -> dict[str, Any]:
        if not tid:
            raise ServiceError("缺少任务号")
        pending = list(await self.kv.get("pending") or [])
        history = list(await self.kv.get("history") or [])
        old = None
        old_in_history = False
        for bucket, is_hist in ((pending, False), (history, True)):
            for entry in bucket:
                if entry.get("tid") == tid:
                    old, old_in_history = entry, is_hist
                    break
            if old is not None:
                break
        job_only = False
        if old is None:
            job = self.jobs.get_by_tid(tid)
            if job and job["state"] in ("uncertain", "unknown", "submitting"):
                raise ServiceError(UNCERTAIN)
            if job and job.get("state") in ("failed", "rename_failed", "canceled"):
                old = dict(job.get("entry") or {})
                old["state"] = job.get("state")
                old_in_history = True
                job_only = True
        if old is None:
            raise ServiceError("任务不存在")
        state = old.get("state") or ""
        if state == "done":
            raise ServiceError("该任务已完成，无需重试")
        if state == "rename_failed":
            if job_only:
                self.jobs.update_by_tid(tid, "rename_failed", error="任务不在活动队列中")
                raise ServiceError("该任务不在活动队列中，无法改名重试")
            res = await self._reorganize(tid, False)
            row = (res.get("results") or [{}])[0]
            if row.get("ok"):
                return {"ok": True, "action": "rename", "tid": tid, "message": "已重新改名"}
            raise ServiceError(row.get("message") or "改名仍失败")
        if state in ("uncertain", "unknown", "submitting"):
            raise ServiceError(UNCERTAIN)
        if not old_in_history or state not in ("failed", "canceled"):
            raise ServiceError("任务还在进行中，无需重试")
        if old.get("refill"):
            raise ServiceError("补齐任务须先复核网盘文件，请在片源页重新预览并提交失败项")
        key = old.get("key") or self._key(old.get("title") or "")
        for bucket in (pending, history):
            for e in bucket:
                if e is old:
                    continue
                if (e.get("series") == old.get("series") and e.get("season") == old.get("season")
                        and (e.get("key") or "") == key and (e.get("state") == "done" or e in pending)):
                    raise ServiceError("这一集已有任务（已完成或进行中），不重复提交")
        url = old.get("url") or old.get("torrent") or ""
        title = old.get("title") or ""
        if not url:
            raise ServiceError("这条任务缺少原始下载链接，无法重试")
        if not title:
            raise ServiceError("这条任务缺少标题，无法重试")
        series = old.get("series") or sanitize(title)
        res = await self.submit(
            torrent_url=url,
            title=series,
            season=old.get("season"),
            limit=1,
            source_title=title,
            retry=True,
        )
        if not res.get("ok") or not _submitted_count(res):
            msg = ""
            for r in res.get("results") or []:
                if not r.get("ok"):
                    msg = r.get("message") or ""
                    break
            raise ServiceError(msg or "重新提交失败")
        new_tid = ""
        for r in res.get("results") or []:
            if r.get("ok"):
                new_tid = r.get("tid") or ""
                break
        if old_in_history and not job_only:
            history = [h for h in history if h.get("tid") != tid]
            await self.kv.set("history", history[-200:])
        return {"ok": True, "action": "resubmit", "tid": new_tid, "message": "已重新提交"}

    async def _normalize_target_url(self, url: str) -> str:
        """mikan 的 .torrent 地址 115 经常抓不到，改成磁力链（含 infohash + tracker）再提交。"""
        if url.startswith("magnet:") or not url.lower().startswith("http"):
            return url
        try:
            resp, _final = await urlguard.safe_get(
                _RawHTTP(net.get_hub().client("mikan")), url, headers={"Accept": "application/x-bittorrent, */*"}
            )
            if resp.status_code < 400 and resp.content[:1] == b"d":
                magnet = bencode.torrent_to_magnet(resp.content)
                self.log.info("已把 torrent 转成磁力链：%s", magnet[:80])
                return magnet
            if resp.status_code < 400:
                return url
        except urlguard.UrlNotAllowed as exc:
            raise ServiceError(f"不支持的下载地址：{exc}") from exc
        except Exception as exc:  # noqa: BLE001
            self.log.debug("torrent 转磁力失败，沿用原地址：%s", exc)
        return url

    @staticmethod
    def _key(title: str) -> str:
        info = naming.parse_release(title)
        return f"{sanitize(info.title_hint).lower()}|{info.season}|{info.episode}|{info.episode_end}"

    async def _transferred_keys(self, series: str, season: int | None) -> set[str]:
        keys = set()
        for row in (await self.kv.get("history") or []) + (await self.kv.get("pending") or []):
            if (row.get("key") and row.get("series") == series and
                    (row.get("season") or 1) == (season or 1)):
                keys.add(row["key"])
        return keys

    # ---------------------------------------------------------------- 轮询
    async def poll_once(self) -> None:
        async with self._poll_lock:
            await self._poll_once()

    async def _reconcile_uncertain(self) -> None:
        """限频核对未返回任务号的转存。只认新增、同源同名且大小一致的单个视频。"""
        if time.monotonic() < self._next_reconcile:
            return
        active = await self.active_name()
        candidates = [e for e in self.jobs.list_active_entries()
                      if e["state"] == "uncertain" and e.get("panel") == active
                      and "before_names" in e and e.get("size") and e.get("folder")]
        if not candidates:
            return
        self._next_reconcile = time.monotonic() + FOLDER_MIN_GAP
        entry = candidates[self._reconcile_cursor % len(candidates)]
        self._reconcile_cursor += 1
        info = naming.parse_release(entry["title"])
        if info.is_batch or info.episode is None:
            return
        base = (await self.kv.get("root_input") or self.config.root_path or "anime").strip("/")
        if entry["folder"] != f"{MOUNT_PATH}/{base}/{entry['series']}":
            return
        panel = await self.active()
        matches = [row for row in await panel.fs_list(entry["folder"])
                   if not row["is_dir"] and naming.is_video(row["name"])
                   and naming.parse_release(row["name"]).stem == info.stem]
        if len(matches) != 1:
            return
        name = matches[0]["name"]
        if name.casefold() in entry["before_names"] or int(matches[0].get("size") or 0) != entry["size"]:
            return
        entry.update(state="done", done_at=time.strftime("%Y-%m-%d %H:%M:%S"),
                     name_after=name, message="已核对新增文件，保留原名", reconciled=True)
        if self.jobs.confirm_file(entry["job_id"], entry):
            history = await self.kv.get("history") or []
            await self.kv.set("history", (history + [entry])[-200:])
            await self._remember_eps([entry], [{"ok": True}], series=entry["series"], season=entry["season"])

    async def _poll_once(self) -> None:
        health = await self.cookie_health()
        if health.get("ok") is False:
            self.log.debug("115 CK 已失效，跳过本轮转存轮询（队列已暂停）")
            return
        try:
            await self._reconcile_uncertain()
        except Exception as exc:
            self.log.debug("待核对任务暂未确认：%s", type(exc).__name__)
        pending = await self.kv.get("pending") or []
        if not pending:
            return
        alist = await self.active()
        active = await self.active_name()
        history = await self.kv.get("history") or []
        old_pending = json.dumps(pending, sort_keys=True, ensure_ascii=False)
        old_history = json.dumps(history[-200:], sort_keys=True, ensure_ascii=False)
        job_updates: list[tuple[str, str, dict[str, Any] | None, str]] = []
        keep: list[dict[str, Any]] = []
        polled = {p.get("tid") for p in pending}
        for entry in pending:
            tid = entry.get("tid")
            if entry.get("panel") and entry["panel"] != active:
                entry["state_text"] = (
                    f"暂停：该任务由 {PANEL_LABEL[entry['panel']]} 提交，切回后继续"
                )
                keep.append(entry)
                continue
            try:
                info = await alist.task_info(tid)
            except Exception as exc:  # noqa: BLE001
                entry["state"] = "unknown"
                entry["message"] = str(exc)
                if _cookie_auth_error(str(exc)):
                    prev = await self.cookie_health()
                    await self._set_cookie_health(False, str(exc))
                    if prev.get("ok") is not False:
                        self._notify_bg("cookie_invalid", title="ck", message=str(exc))
                keep.append(entry)
                continue
            raw_state = info.get("state")
            entry.pop("message", None)
            status_text = str(info.get("status") or "")
            state = classify_offline_state(raw_state, status_text)
            entry["state"] = state
            entry["state_text"] = status_text
            entry["progress"] = info.get("progress")
            try:
                total = int(info.get("total_bytes") or 0)
            except (TypeError, ValueError):
                total = 0
            if total:
                entry["size"] = total
            if state == "done":
                try:
                    entry["renamed"] = await self.organize(entry, alist)
                    entry["state"] = "done"
                    renamed = entry.get("renamed") or []
                    if isinstance(renamed, str):
                        renamed = [renamed]
                    entry["name_after"] = renamed[0] if renamed else ""
                except Exception as exc:  # noqa: BLE001
                    entry["state"] = "rename_failed"
                    entry["message"] = str(exc)
                entry["done_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                history.append(entry)
                job_updates.append((
                    str(tid or ""), entry["state"], entry, str(entry.get("message") or ""),
                ))
                if entry.get("state") == "done":
                    renamed = entry.get("renamed") or []
                    if isinstance(renamed, str):
                        renamed = [renamed]
                    self._notify_bg(
                        "transfer_done",
                        series=entry.get("series") or "",
                        episode=entry.get("episode"),
                        title=(renamed[0] if renamed else entry.get("title") or ""),
                    )
                else:
                    self._notify_bg(
                        "transfer_failed",
                        series=entry.get("series") or "",
                        episode=entry.get("episode"),
                        title=entry.get("title") or "",
                        message=entry.get("message") or "改名失败",
                    )
            elif state in {"failed", "canceled"}:
                entry["state"] = state
                entry["message"] = str(info.get("error") or info.get("message") or "")
                entry["done_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                history.append(entry)
                job_updates.append((str(tid or ""), state, entry, str(entry.get("message") or state)))
                self._notify_bg(
                    "transfer_failed",
                    series=entry.get("series") or "",
                    episode=entry.get("episode"),
                    title=entry.get("title") or "",
                    message=entry.get("message") or state,
                )
            else:
                job_updates.append((
                    str(tid or ""),
                    state if state in ("running", "organizing", "submitted") else "submitted",
                    None, "",
                ))
                keep.append(entry)
        self.jobs.update_many(job_updates)
        # 轮询期间还会有提交完成，不用旧快照覆盖这些新任务。
        async with self._pending_lock:
            keep.extend(e for e in await self.kv.get("pending") or [] if e.get("tid") not in polled)
            if json.dumps(keep, sort_keys=True, ensure_ascii=False) != old_pending:
                await self.kv.set("pending", keep)
        trimmed_history = history[-200:]
        if json.dumps(trimmed_history, sort_keys=True, ensure_ascii=False) != old_history:
            await self.kv.set("history", trimmed_history)

    async def organize(self, entry: dict[str, Any], alist: PanClient) -> list[str]:
        """任务完成后在 115 上把新增文件改成规范名（直接改名，不复制、不覆盖）。"""
        folder = entry["folder"]
        renamed: list[str] = []
        if not self.config.auto_rename:
            return renamed
        if "before_names" not in entry:
            raise ServiceError("缺少提交前的文件清单，已保留原文件，请手动核对")
        before = {str(x).casefold() for x in (entry.get("before_names") or [])}
        entry_info = naming.parse_release(entry.get("title") or "")
        season = entry.get("season") or entry_info.season or 1
        expected = set(entry.get("refill_episodes") or self._ep_spans(entry["title"], season)[1])
        raw_group = entry_info.group or ""
        entry_group = _norm_name(raw_group)
        titles = {_norm_name(v) for v in (entry["series"], entry_info.title_hint) if v}
        # 发布标题里的多语言标题（如 “海盗战记 / Vinland Saga”）拆开纳入标题匹配。
        for part in re.split(r"[/／|｜]", entry.get("title") or ""):
            hint = naming.parse_release(part.strip()).title_hint
            if hint:
                titles.add(_norm_name(hint))
        titles = {t for t in titles if t}

        def group_parts(value: str) -> set[str]:
            return {p for p in (_norm_name(x) for x in re.split(r"[&/+＋、,，×|｜\s]+", value or "")) if len(p) >= 4}

        def groups_compatible(a: str, b: str) -> bool:
            na, nb = _norm_name(a), _norm_name(b)
            if not na or not nb:
                return False
            if (na == nb or nb in GROUP_ALIASES.get(na, set())
                    or na in GROUP_ALIASES.get(nb, set())):
                return True
            # 联合字幕组（如 “豌豆字幕组&LoliHouse” / “BeanSub&LoliHouse”）共享一个有效组名。
            return bool(group_parts(a) & group_parts(b))

        def title_matches(hint: str) -> bool:
            c = _norm_name(hint)
            if not c:
                return False
            for t in titles:
                if c == t or (len(c) >= 4 and (c in t or t in c)):
                    return True
            return False

        def owned(name: str, *, subtitle: bool = False) -> bool:
            clean = name.strip()
            if not clean or "/" in clean or "\\" in clean or clean in {".", ".."}:
                return False
            info = naming.parse_release(clean)
            if info.season and info.season != season:
                return False
            if info.resolution and entry_info.resolution and info.resolution != entry_info.resolution:
                return False
            if not subtitle and info.stem == entry_info.stem:
                return True
            eps = self._ep_spans(clean, season)[1]
            same_group = groups_compatible(raw_group, info.group)
            same_title = title_matches(info.title_hint)
            if same_group and (same_title or (eps and eps <= expected)):
                if subtitle and not eps:
                    return True  # 仅允许下面的唯一视频匹配
                return True
            if same_title and not info.group and eps and eps <= expected:
                return True
            return False

        def archive_label(name: str) -> str | None:
            low = name.lower()
            if not any(low.endswith(ext) for ext in (".zip", ".rar", ".7z", ".tar", ".gz")):
                return None
            probe = re.sub(r"^\s*[\[【][^\]】]*[\]】]", "", name)
            if re.search(r"(?i)subtitle|(?<![a-z])subs?(?![a-z])|字幕", probe):
                return "Subtitles"
            if re.search(r"(?i)font|字体|字體", probe):
                return "Fonts"
            return None

        def safe_dir(name: str) -> bool:
            return bool(name) and "/" not in name and "\\" not in name and name not in {".", ".."}

        list_cache: dict[str, list[dict[str, Any]]] = {folder: await alist.fs_list(folder)}

        async def list_cached(path: str) -> list[dict[str, Any]]:
            if path not in list_cache:
                list_cache[path] = await alist.fs_list(path)
            return list_cache[path]

        async def videos_below(rows: list[dict[str, Any]], base: str, depth: int = 1) -> list[Any]:
            infos = [naming.parse_release(r["name"]) for r in rows
                     if not r.get("is_dir") and naming.is_video(r["name"])]
            if depth > 0:
                for r in rows:
                    if r.get("is_dir") and safe_dir(r["name"]):
                        sub = await list_cached(f"{base}/{r['name']}")
                        infos.extend(await videos_below(sub, f"{base}/{r['name']}", depth - 1))
            return infos

        async def collection_dir_owned(name: str, rows: list[dict[str, Any]], path: str) -> bool:
            """新增外层目录名不标准时，按目录内视频的组/集号/标题与本任务交叉确认归属。"""
            if not expected:
                return False
            info = naming.parse_release(name)
            if not (groups_compatible(raw_group, info.group) or title_matches(info.title_hint)
                    or title_matches(name)):
                return False
            vinfos = await videos_below(rows, path, 1)
            if not vinfos:
                return False
            eps = [i.episode for i in vinfos]
            if any(ep is None for ep in eps):
                return False
            vset = set(eps)
            if not vset or not vset <= expected:
                return False
            if not entry_info.is_batch and len(vset) > 1:
                return False
            resolutions = {i.resolution for i in vinfos if i.resolution}
            if entry_info.resolution and resolutions and entry_info.resolution not in resolutions:
                return False
            return True

        # 只处理提交时不存在的路径。外层新增目录先按名称/别名识别；名称不标准时
        # 再校验内容（本任务集号范围 + 字幕组/标题），避免触碰其他作品或旧目录。
        directories: list[tuple[str, list[dict[str, Any]], bool]] = [(folder, list_cache[folder], False)]
        seen_dirs = {folder}
        root_rows = list_cache[folder]
        for row in root_rows:
            name = row["name"]
            if not (row.get("is_dir") and safe_dir(name) and name.casefold() not in before):
                continue
            path = f"{folder}/{name}"
            if path in seen_dirs:
                continue
            seen_dirs.add(path)
            rows = await list_cached(path)
            accepted = (owned(name) or bool(re.fullmatch(r"[0-9a-fA-F]{40}", name))
                        or await collection_dir_owned(name, rows, path))
            if not accepted:
                continue
            queue: list[tuple[str, list[dict[str, Any]], int]] = [(path, rows, 0)]
            while queue:
                cur_path, cur_rows, depth = queue.pop(0)
                directories.append((cur_path, cur_rows, depth == 0))
                if depth >= 2:
                    continue
                for child in cur_rows:
                    cname = child["name"]
                    if not (child.get("is_dir") and safe_dir(cname)):
                        continue
                    cpath = f"{cur_path}/{cname}"
                    if cpath in seen_dirs:
                        continue
                    seen_dirs.add(cpath)
                    queue.append((cpath, await list_cached(cpath), depth + 1))

        for rel_dir, rows, in_new_dir in directories:
            existing = {r["name"].casefold() for r in rows}
            files = [r["name"] for r in rows if not r.get("is_dir")
                     and (rel_dir != folder or r["name"].casefold() not in before)]
            video_names = [f for f in files if naming.is_video(f)]
            video_targets: list[tuple[int | None, str, str]] = []
            video_renames: list[tuple[str, str]] = []
            all_video_eps: set[int | None] = set()
            for name in video_names:
                info = naming.parse_release(name)
                all_video_eps.add(info.episode)
                if not owned(name):
                    continue
                if info.episode is None and len(video_names) > 1:
                    continue  # 多文件合集里无法解析集号的视频保留原名，避免互相覆盖
                target = name
                if not (re.search(r"S\d{2}E\d{2}(?:-E\d{2})?", name) and " - " in name):
                    build_info = naming.parse_release(name)
                    if entry_info.group:
                        build_info.group = entry_info.group  # 统一使用任务侧已知的字幕组显示名
                    if not build_info.subs and entry_info.subs:
                        build_info.subs = list(entry_info.subs)
                    if not build_info.resolution and entry_info.resolution:
                        build_info.resolution = entry_info.resolution
                    target = naming.build_episode_name(entry["series"], build_info, season)
                if target != name:
                    if target.casefold() in existing or "/" in target or "\\" in target:
                        raise ServiceError(f"文件名冲突或无效，保留原文件：{name}")
                    existing.add(target.casefold())
                    video_renames.append((name, target))
                video_targets.append((info.episode, target, info.resolution))

            for old, new in video_renames:
                await alist.fs_rename(f"{rel_dir}/{old}", new)
                renamed.append(new)

            subtitles = [f for f in files if naming.is_subtitle(f) and owned(f, subtitle=True)]
            if subtitles and video_targets:

                def match_video(sub_name: str):
                    sinfo = naming.parse_release(sub_name)
                    ep = sinfo.episode
                    cands = [v for v in video_targets if v[0] == ep] if ep is not None else []
                    if not cands and ep is None:
                        if len(all_video_eps) == 1 and None not in all_video_eps and video_targets:
                            cands = list(video_targets)
                    if not cands:
                        return None
                    if len(cands) > 1 and sinfo.resolution:
                        by_res = [v for v in cands if v[2] == sinfo.resolution]
                        if len(by_res) == 1:
                            return by_res[0]
                    return cands[0] if len(cands) == 1 else None

                # 按目标视频归类字幕；同一原文名（仅扩展名不同，如 idx+sub）视为一组
                plans: dict[str, list[tuple[str, str, str]]] = {}
                for name in subtitles:
                    hit = match_video(name)
                    if not hit:
                        continue
                    target_video = hit[1]
                    stem = target_video.rsplit(".", 1)[0] if "." in target_video else target_video
                    ext = "." + name.rsplit(".", 1)[1].lower()
                    # 已经与视频同名前缀（含带语言后缀的版本）直接跳过，保证重复执行幂等
                    if name.lower() == (stem + ext).lower() or name.startswith(stem + "."):
                        continue
                    logical = name[: -len(ext)].lower()
                    plans.setdefault(stem, []).append((name, ext, logical))

                for stem, sub_rows in plans.items():
                    logicals = sorted({r[2] for r in sub_rows})
                    single = len(logicals) == 1
                    tags: dict[str, str] = {}
                    if not single:
                        used: set[str] = set()
                        for logical in logicals:
                            sample = next(r[0][: -len(r[1])] for r in sub_rows if r[2] == logical)
                            base = naming.subtitle_lang_tag(sample) or "sub"
                            tag, n = base, 2
                            while tag.lower() in used:
                                tag = f"{base}-{n}"
                                n += 1
                            used.add(tag.lower())
                            tags[logical] = tag
                    for name, ext, logical in sub_rows:
                        target = f"{stem}{ext}" if single else f"{stem}.{tags[logical]}{ext}"
                        if target == name:
                            continue
                        if target.casefold() in existing:
                            raise ServiceError(f"字幕文件名冲突，保留原文件：{name}")
                        await alist.fs_rename(f"{rel_dir}/{name}", target)
                        renamed.append(target)
                        existing.add(target.casefold())

            # torrent 自带外层目录：单集用视频 stem；合集用“番剧 + SxxE开始-E结束”规范名。
            if in_new_dir and video_targets:
                dir_name = rel_dir.rsplit("/", 1)[1]
                if len(video_targets) == 1 and not entry_info.is_batch:
                    dir_stem = video_targets[0][1].rsplit(".", 1)[0] if "." in video_targets[0][1] else video_targets[0][1]
                else:
                    eps = [v[0] for v in video_targets if v[0] is not None]
                    first_ep, last_ep = (min(eps), max(eps)) if eps else (None, None)
                    dir_info = naming.ReleaseInfo(
                        raw=entry.get("title") or "",
                        group=entry_info.group,
                        season=season,
                        episode=first_ep,
                        episode_end=last_ep if last_ep and first_ep and last_ep > first_ep else None,
                        resolution=entry_info.resolution or next((v[2] for v in video_targets if v[2]), ""),
                        subs=list(entry_info.subs or []),
                        ext="",
                    )
                    dir_stem = naming.build_episode_name(entry["series"], dir_info, season)

                archive_files: list[tuple[str, str]] = []
                for name in files:
                    label = archive_label(name)
                    if not label:
                        continue
                    ainfo = naming.parse_release(name)
                    if not (owned(name) or groups_compatible(raw_group, ainfo.group)):
                        continue
                    ext = "." + name.rsplit(".", 1)[1].lower()
                    archive_files.append((name, f"{dir_stem} - {label}{ext}"))

                for old, new in archive_files:
                    if new == old:
                        continue
                    if new.casefold() in existing or "/" in new or "\\" in new:
                        raise ServiceError(f"字幕/字体压缩包冲突或无效，保留原文件：{old}")
                    await alist.fs_rename(f"{rel_dir}/{old}", new)
                    renamed.append(new)
                    existing.add(new.casefold())

                if dir_stem != dir_name:
                    occupied = {r["name"].casefold() for r in await list_cached(folder)}
                    if dir_stem.casefold() in occupied:
                        raise ServiceError(f"目录名冲突，保留原目录：{dir_name}")
                    await alist.fs_rename(rel_dir, dir_stem)
                    renamed.append(dir_stem + "/")

        return list(dict.fromkeys(renamed))

    async def _flatten(self, entry: dict[str, Any], alist: PanClient,
                       sources: list[str], renamed: list[str]) -> list[str]:
        """只移动本轮已安全改名的文件，遇重名保留两份，不删除目录或重复件。"""
        target = entry["folder"]
        occupied = {r["name"].casefold() for r in await alist.fs_list(target)}
        moved = []
        for path in sources:
            names = [r["name"] for r in await alist.fs_list(path)
                     if not r.get("is_dir") and r["name"] in renamed]
            if any(n.casefold() in occupied for n in names):
                raise ServiceError("目标目录存在同名文件，原件与新文件均已保留")
            if names:
                await alist.fs_move(path, target, names)
                occupied.update(n.casefold() for n in names)
                moved.extend(names)
        return moved

    # ---------------------------------------------------------------- 后台任务
    async def _loop(self) -> None:
        await asyncio.sleep(15 + random.uniform(0, 5))
        last_subs = time.time() - SUB_CHECK_SECONDS + 60
        last_probe = 0.0
        last_seasons = time.time() - SEASON_CHECK_GAP + 300
        last_cache_cleanup = 0.0

        async def job_poll() -> None:
            await self.poll_once()

        async def job_subs() -> None:
            await self.check_subscriptions()

        async def job_seasons() -> None:
            result = await self.check_seasons()
            if result.get("created"):
                self.log.info("续季自动追新：%d 部", len(result["created"]))

        async def job_probe() -> None:
            await self.probe_cookie(force=True)

        async def job_cache() -> None:
            await self._refresh_poster_cache_limit()
            res = await asyncio.to_thread(self.poster_cache.cleanup, "lru")
            if res.get("removed"):
                self.log.info("封面缓存清理：移除 %d 个文件，释放 %d 字节", res["removed"], res["freed_bytes"])

        while True:
            try:
                await self._run_job("poll", job_poll)
            except Exception as exc:  # noqa: BLE001
                self.log.warning("转存轮询出错：%s", exc)
            now = time.time()
            if now - last_subs >= SUB_CHECK_SECONDS:
                last_subs = now
                try:
                    await self._run_job("subscriptions", job_subs)
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("订阅检查出错：%s", exc)
            if now - last_seasons >= SEASON_CHECK_GAP:
                last_seasons = now
                try:
                    await self._run_job("seasons", job_seasons)
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("续季检查出错：%s", exc)
            if now - last_probe >= COOKIE_PROBE_GAP:
                last_probe = now
                try:
                    await self._run_job("cookie_probe", job_probe)
                except Exception as exc:  # noqa: BLE001
                    self.log.debug("115 CK 探活出错：%s", exc)
            if now - last_cache_cleanup >= 86400:
                last_cache_cleanup = now
                try:
                    await self._run_job("poster_cache", job_cache)
                except Exception as exc:  # noqa: BLE001
                    self.log.warning("封面缓存清理出错：%s", exc)
            await asyncio.sleep(20 + random.uniform(0, 5))

    async def start(self) -> None:
        await self._refresh_poster_cache_limit()
        saved_root = await self.kv.get("root_input")
        if saved_root:
            self._root_text = saved_root
        try:
            self.jobs.recover_interrupted(startup=True)
            # 在云端受理落账后、KV 镜像写入前重启时恢复已有任务号，不再提交。
            for entry in self.jobs.list_active_entries():
                if entry.get("state") not in {"uncertain", "submitting"} and entry["tid"] != entry["job_id"]:
                    await self._append_pending(entry)
            added = self.jobs.migrate_entries(
                await self.kv.get("pending") or [], await self.kv.get("history") or []
            )
            if added:
                self.log.info("已迁移旧任务到持久化队列：%s 条", added)
        except Exception as exc:  # noqa: BLE001
            self.log.warning("迁移旧任务队列失败：%s", exc)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None
