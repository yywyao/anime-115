"""转存 + 自动改名 + 面板联动（alist / openlist）。

数据放在本地 KV（paths.KV_FILE）：
- ``cookie`` / ``cookie_info``：115 CK 与账号信息
- ``root``：115 上的番剧根目录（cid + 路径）
- ``pending`` / ``history``：云下载任务与结果
"""

from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import logging
import os
import random
from urllib.parse import quote
import re
import time
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import httpx

from .. import net, paths
from .. import rss as rss_mod
from .. import urlguard
from . import bencode, naming
from .jobs import JobStore
from .clients import (
    Pan115,
    PanClient,
    ServiceError,
    normalize_cookie,
)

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


def describe_light(exc: Exception) -> str:
    text = str(exc).strip()
    return text or type(exc).__name__


class _RawHTTP:
    """给 urlguard.safe_get 用的适配器：保留统一网络层治理，但由调用方自己管理缓存。"""

    def __init__(self, upstream) -> None:
        self.upstream = upstream

    async def get(self, url: str, **kwargs: Any) -> httpx.Response:
        kwargs["use_cache"] = False
        return await self.upstream.request("GET", url, **kwargs)


def sanitize(name: str) -> str:
    name = _ILLEGAL.sub(" ", name or "")
    name = re.sub(r"\s{2,}", " ", name).strip(" .")
    return name[:150] or "Unknown"


def _same_group(want: str, title: str) -> bool:
    """RSS 标题解析出的字幕组是否等于订阅指定的字幕组（忽略空白与大小写）。"""
    try:
        got = naming.parse_release(title or "").group or ""
    except Exception:  # noqa: BLE001
        got = ""
    norm = lambda v: "".join(str(v or "").split()).lower()  # noqa: E731
    return norm(got) == norm(want)


def _norm_name(v: Any) -> str:
    return "".join(ch for ch in str(v or "").lower() if ch.isalnum())


# ---------------------------------------------------------------- 受控模糊搜索
_SEARCH_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_SEARCH_CACHE_MAX = 240
_SEARCH_API_TTL = 600
_SEARCH_API_EMPTY_TTL = 120
_SEARCH_API_TIMEOUT = 2.2
_SEARCH_LOCAL_ENOUGH = 6
_NON_JP_TAGS = {"国产", "国漫", "中国大陆", "大陆", "欧美", "美国", "法国", "迪士尼", "漫威"}
_JP_TAGS = {"日本", "日漫", "日本动画", "日本动漫"}
_JP_REGIONS = {"jp", "cn", "us", "other"}


def _is_jp_anime(it: dict[str, Any]) -> bool:
    region = str(it.get("region") or "").lower()
    if region in _JP_REGIONS:
        return region == "jp"
    tags = _str_tags(it.get("tags"))
    if _looks_non_jp(tags):
        return False
    return True


def _search_norm(v: Any) -> str:
    s = unicodedata.normalize("NFKC", str(v or "")).lower()
    return re.sub(r"[\s\W_]+", "", s, flags=re.UNICODE)


def _lev(a: str, b: str) -> int:
    if a == b:
        return 0
    if len(a) < len(b):
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, cb in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb))
        prev = cur
    return prev[-1]


def _fuzzy_score(q: str, name: str) -> int:
    """受控匹配：精确/前缀/子串优先；模糊只允许极小的编辑距离或高覆盖率，宁缺毋滥。"""
    if not q or not name:
        return 0
    if name == q:
        return 100
    if name.startswith(q):
        return 92
    if q in name:
        return 84 - min(10, (len(name) - len(q)) // 2)
    if len(q) >= 3 and name in q:
        return 70
    if len(q) < 3:
        return 0
    maxd = 1 if len(q) <= 5 else 2
    # 先做低成本字符重叠预筛：编辑距离 <= maxd 的必要条件是至少共享 len(q)-maxd 个字符。
    # 这能跳过大盘里绝大多数无关长标题，避免逐窗口编辑距离/SequenceMatcher 拖慢搜索。
    q_set = set(q)
    shared = sum(min(q.count(ch), name.count(ch)) for ch in q_set)
    if abs(len(name) - len(q)) <= maxd and shared >= len(q) - maxd:
        d = _lev(q, name)
        if d <= maxd:
            return 78 - d * 4
    if shared >= len(q) - maxd and len(name) <= len(q) * 3 + 8:
        for wl in (len(q) - 1, len(q), len(q) + 1):
            if wl < 2 or wl > len(name) or abs(wl - len(q)) > maxd:
                continue
            best_d = maxd + 1
            for i in range(0, len(name) - wl + 1):
                d = _lev(q, name[i:i + wl])
                if d < best_d:
                    best_d = d
                if best_d == 0:
                    break
            if best_d <= maxd:
                return 72 - best_d * 4
    if len(name) <= len(q) * 1.8 and shared >= int(len(q) * 0.8):
        sm = difflib.SequenceMatcher(None, q, name)
        matched = sum(b.size for b in sm.get_matching_blocks())
        cov = matched / len(q)
        if matched >= 2 and cov >= 0.8:
            return 60 + int(cov * 10)
    return 0


def _str_tags(v: Any) -> list[str]:
    out: list[str] = []
    if isinstance(v, list):
        for t in v:
            if isinstance(t, str) and t.strip():
                out.append(t.strip())
            elif isinstance(t, dict) and t.get("name"):
                out.append(str(t["name"]).strip())
    return out


def _looks_non_jp(tags: list[str]) -> bool:
    s = set(tags)
    return bool(s & _NON_JP_TAGS) and not bool(s & _JP_TAGS)


COOKIE_PROBE_GAP = 1800   # 115 CK 主动探活间隔（秒）：低频，避免触发风控


def _cookie_auth_error(msg: str) -> bool:
    """115 明确拒绝 CK 的文案（区别于网络抖动）。"""
    text = msg or ""
    low = text.lower()
    return (
        any(k in text for k in ("拒绝了这次 CK", "CK 可能已失效", "重新登录", "CK 与 115", "UID 不匹配"))
        or "errno=401" in low
    )


def classify_offline_state(raw: Any, text: str) -> str:
    """alist 的云下载 state 是数字枚举，status 才是人话，两个都认。"""
    if raw in (2, "2"):
        return "done"
    if raw in (3, "3"):
        return "failed"
    if raw in (4, "4"):
        return "canceled"
    if raw in (0, "0"):
        return "pending"
    if raw in (1, "1"):
        return "downloading"
    low = (text or "").lower()
    if any(k in low for k in ("完成", "成功", "succeed", "success", "completed")):
        return "done"
    if any(k in low for k in ("失败", "错误", "error", "failed")):
        return "failed"
    if any(k in low for k in ("取消", "cancel")):
        return "canceled"
    return "pending"


def pick_115_driver(names: list[str]) -> str:
    """挑出基于 Cookie 的 115 驱动（115 Open 需要开放平台授权，不适用）。"""
    for candidate in ("115 Cloud", "115Cloud", "115"):
        if candidate in names:
            return candidate
    for name in names:
        if "115" in name and "Open" not in name and "Share" not in name:
            return name
    return ""


def split_root(root_path: str) -> list[str]:
    return [p for p in re.split(r"[\\/]+", (root_path or "anime").strip()) if p and p != "."]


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
        self._rss_refreshing: set[str] = set()
        self._rss_errors: dict[str, tuple[float, str]] = {}
        self._browse_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self._folder_cache: dict[str, tuple[float, dict[str, int]]] = {}
        self._folder_last = 0.0
        self._size_task = None
        self._ep_lock = asyncio.Lock()     # 集号索引的读改写串行化
        self._secrets: dict[str, Any] | None = None
        self.panel_cache: str | None = None
        self._cookie_probe_at = 0.0
        self._search_index_cache: tuple[tuple[int, int], list[dict[str, Any]], dict[int, dict[str, Any]]] | None = None
        self._search_api_cache: dict[str, tuple[float, list[dict[str, Any]], float]] = {}
        # 持久化任务账本（与 kv.json 同目录，测试里也自动隔离）
        kv_path = Path(getattr(self.kv, "path", paths.KV_FILE))
        self.jobs = JobStore(kv_path.parent / "jobs.sqlite")
        self._job_locks: dict[str, asyncio.Lock] = {}
        self._job_runs_path = CACHE_DIR / "job-runs.json"
        self._job_runs: dict[str, dict[str, Any]] = self._load_job_runs()
        self._poster_inflight: dict[str, asyncio.Task[tuple[bytes, str]]] = {}
        self._transfer_sem = asyncio.Semaphore(TRANSFER_CONCURRENCY)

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
        parts = [p for p in path.split("/") if p]
        current = ""
        for part in parts:
            current = f"{current}/{part}"
            try:
                rows = await client.fs_list(current)
                if rows is not None:
                    continue
            except ServiceError:
                pass
            await client.fs_mkdir(current)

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
            fresh = await self._fresh_items(items, series=series, season=season)
            if resolution:
                fresh = [x for x in fresh if (x.get("resolution") or "") == resolution]
            if group:
                fresh = [x for x in fresh if _same_group(group, x.get("title") or "")]
            if not fresh:
                raise ServiceError("这一组的最新资源都已经转存过了（可在 115 控制台里查看队列）")
            targets = fresh[:count]
        else:
            raise ServiceError("缺少转存目标")

        return await self._submit_targets(targets, series=series, season=season, allow_retry=retry, priority=priority)

    def _ep_spans(self, title: str, season: int | None) -> tuple[int, set[int]]:
        """从一个发布标题里取出「季 + 集号集合」，合集（E02-E03 / [14-22]）展开成区间。"""
        info = naming.parse_release(title)
        sn = info.season or season or 1
        eps: set[int] = set()
        if info.episode is not None:
            end = info.episode_end or info.episode
            if end >= info.episode and end - info.episode <= 200:
                eps = set(range(info.episode, end + 1))
            else:
                eps = {info.episode}
        return sn, eps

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
                if not res.get("ok"):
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
        seen = await self._transferred_keys()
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
    ) -> dict[str, Any]:
        root_text = (await self.kv.get("root_input") or self.config.root_path or "anime").strip("/")
        folder = f"{MOUNT_PATH}/{root_text}/{series}"
        active = await self.active_name()
        panel = await self.active()
        await self.ensure_dir(panel, folder)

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
                "created": time.strftime("%Y-%m-%d %H:%M:%S"),
            }
            # 先落持久化账本并占用幂等键，再调用 115；重复/并发请求不会再次转存
            job_id, existing = self.jobs.claim_transfer(
                series=series, season=entry["season"], key=entry["key"],
                entry=entry, allow_retry=allow_retry, priority=priority,
            )
            if job_id is None:
                state = (existing or {}).get("state") or ""
                if state in ("failed", "rename_failed", "canceled"):
                    msg = "该任务已进入失败队列，请在任务页手动重试"
                    results.append({"ok": False, "title": item["title"], "duplicate": True, "message": msg})
                else:
                    results.append({
                        "ok": True, "title": item["title"], "duplicate": True,
                        "tid": (existing or {}).get("tid") or "", "message": "已存在相同任务，未重复提交",
                    })
                    self.log.info("跳过重复转存：%s", item["title"])
                continue
            entry["job_id"] = job_id
            try:
                async with self._transfer_sem:
                    tool = await self.offline_tool(panel, folder)
                    target_url = await self._normalize_target_url(item["torrent"])
                    entry["url"] = target_url
                    entry["panel"] = active
                    tid = await panel.add_offline(folder, [target_url], tool)
                entry.update({"tid": tid, "state": "submitted"})
                # 锁内只做队列读改写，避免并发转存丢任务记录
                async with self._pending_lock:
                    pending = await self.kv.get("pending") or []
                    if not any(
                        p.get("tid") == tid or (p.get("job_id") == job_id)
                        for p in pending
                    ):
                        pending.append(entry)
                    await self.kv.set("pending", pending)
                self.jobs.mark_submitted(job_id, tid=tid, entry=entry)
                results.append({"ok": True, "title": item["title"], "tid": tid})
                self.log.info("115 转存已提交：%s -> %s (%s)", item["title"], folder, tid)
            except Exception as exc:  # noqa: BLE001
                msg = str(exc).strip() or type(exc).__name__
                failed_entry = {**entry, "state": "failed", "message": msg}
                self.jobs.mark_failed(job_id, error=msg, entry=failed_entry)
                results.append({"ok": False, "title": item["title"], "message": msg})
                self.log.warning("115 转存失败：%s -> %s", item["title"], exc)
                self._notify_bg(
                    "transfer_failed",
                    series=series,
                    episode=info.episode,
                    title=item["title"],
                    message=msg,
                )
        await self._remember_eps(targets, results, series=series, season=season)
        return {"ok": any(r["ok"] for r in results), "series": series, "folder": folder, "results": results}

    async def subscriptions(self) -> list[dict[str, Any]]:
        async with self._subs_lock:
            subs = [dict(s) for s in (await self.kv.get("subscriptions") or [])]
        pending = await self.kv.get("pending") or []
        history = await self.kv.get("history") or []
        for rec in subs:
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
        try:
            data = json.loads((self.META_DIR / "index.json").read_text("utf-8"))
            return data.get("items") or {} if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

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
            key = event + "|" + "|".join(str(fields.get(k) or "") for k in ("series", "episode", "title"))
            sent = await self.kv.get("notify_sent") or []
            now = int(time.time())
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

    async def tasks(self) -> dict[str, Any]:
        """转存任务聚合：任务行 + 按番分组 + 各状态计数。"""
        pending = list(await self.kv.get("pending") or [])
        history = list(await self.kv.get("history") or [])
        active = await self.active_name()
        items: list[dict[str, Any]] = []
        dirty_hist = False
        for kind, bucket in (("pending", pending), ("history", history)):
            for raw in bucket:
                e = dict(raw)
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
                        if e["size"] and kind == "history":
                            raw["size"] = e["size"]
                            dirty_hist = True
                items.append(e)
        items.sort(key=lambda x: x.get("at") or "", reverse=True)
        # 并入持久化失败队列（提交阶段失败、尚未生成 115 任务号的任务也能在任务页看到并手动重试）
        known = {(e.get("job_id") or "", e.get("tid") or "") for e in items}
        known_ids = {e.get("job_id") for e in items if e.get("job_id")}
        known_tids = {e.get("tid") for e in items if e.get("tid")}
        for f in self.jobs.failed():
            if (f.get("job_id") in known_ids) or (f.get("tid") and f.get("tid") in known_tids):
                continue
            e = dict(f)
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
            e["kind"] = "failed"
            e["state"] = "failed"
            e["message"] = e.get("error") or e.get("message") or "转存失败"
            updated = float(e.get("updated_at") or 0)
            e["at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(updated)) if updated else (e.get("created") or "")
            e["panel_label"] = PANEL_LABEL.get(e.get("panel") or "", e.get("panel") or "")
            e["paused_other"] = False
            e.setdefault("tid", e.get("job_id") or "")
            items.append(e)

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

        if dirty_hist:
            await self.kv.set("history", history[-200:])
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
                [e for e in items if e.get("state") in ("failed", "rename_failed", "canceled", "unknown")]
            ),
            "paused": paused,
        }
        panels = sorted({e.get("panel") for e in items if e.get("panel")})
        return {
            "items": items[:300],
            "groups": list(groups.values()),
            "counts": counts,
            "panel": active,
            "panels": panels,
        }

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
            if finished is True:
                send_limit = max(int(send_limit or 3), 30)   # 已完结：一次性把 RSS 能拿到的都补上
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
            )
        except ServiceError as exc:
            transfer = {"ok": False, "series": series, "folder": "", "results": [], "message": str(exc)}

        ok_count = len([r for r in transfer.get("results", []) if r.get("ok")]) if transfer.get("ok") else 0
        async with self._subs_lock:
            subs = await self.kv.get("subscriptions") or []
            cur = next((s for s in subs if s.get("id") == sid), None)
            if cur is not None:
                if transfer.get("ok"):
                    cur["total"] = int(cur.get("total") or 0) + ok_count
                    cur["last_submit"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    cur.pop("last_error", None)
                elif transfer.get("message"):
                    cur["last_error"] = str(transfer.get("message"))[:160]
                await self.kv.set("subscriptions", subs)
                snap = dict(cur)
            else:
                snap = dict(snap)
                snap["removed"] = True

        if created and not snap.get("removed"):
            msg = f"已加入，一次性转存 {int(snap.get('total') or 0)} 集" if finished else "已订阅"
            self._notify_bg("subscribe", series=series, title=series, message=msg)
        return {
            "ok": bool(transfer.get("ok")),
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
        async with self._subs_lock:
            subs = await self.kv.get("subscriptions") or []
            enabled = [dict(s) for s in subs if s.get("enabled", True) and not s.get("ended")]
        if not enabled:
            return {"checked": 0, "submitted": 0, "ended": []}
        checked = 0
        submitted = 0
        updates: dict[str, dict[str, Any]] = {}
        for rec in enabled:
            sid = str(rec.get("id") or "")
            if not sid:
                continue
            up: dict[str, Any] = {}
            finished = self._bgm_finished(rec.get("bgm"))
            try:
                items = await self.fetch_rss(rec["rss_url"])
            except Exception as exc:  # noqa: BLE001
                up["last_error"] = describe_light(exc)[:160]
                updates[sid] = up
                continue
            for _x in items:
                _i = naming.parse_release(_x.get("title") or "")
                _x.setdefault("resolution", _i.resolution)
                _x.setdefault("group", _i.group)
            checked += 1
            up["last_check"] = time.strftime("%Y-%m-%d %H:%M:%S")
            up["last_scan"] = len(items)
            try:
                fresh = await self._fresh_items(items, series=rec["series"], season=rec.get("season"))
            except Exception as exc:  # noqa: BLE001
                up["last_error"] = describe_light(exc)[:160]
                updates[sid] = up
                continue
            want = rec.get("resolution")
            if want:
                fresh = [x for x in fresh if (x.get("resolution") or "") == want]
            want_g = rec.get("group")
            if want_g:
                fresh = [x for x in fresh if _same_group(want_g, x.get("title") or "")]
            if finished is True:
                up["ended"] = True
            if not fresh:
                up["clear_error"] = True
                updates[sid] = up
                continue
            cap = 30 if finished is True else max(1, min(int(rec.get("limit") or self.config.transfer_limit), 30))
            try:
                res = await self._submit_targets(fresh[:cap], series=rec["series"], season=rec.get("season"), priority=10)
            except Exception as exc:  # noqa: BLE001
                up["last_error"] = describe_light(exc)[:160]
                updates[sid] = up
                continue
            ok_count = len([r for r in res.get("results", []) if r.get("ok")])
            if ok_count:
                submitted += ok_count
                up["add_total"] = ok_count
                up["last_submit"] = time.strftime("%Y-%m-%d %H:%M:%S")
                up["clear_error"] = True
                self.log.info("订阅自动转存：%s 新增 %s 集", rec.get("series"), ok_count)
            updates[sid] = up

        finished_now: list[str] = []
        async with self._subs_lock:
            subs = await self.kv.get("subscriptions") or []
            changed = False
            for rec in subs:
                sid = str(rec.get("id") or "")
                up = updates.get(sid)
                if not up:
                    continue
                changed = True
                if "last_check" in up:
                    rec["last_check"] = up["last_check"]
                if "last_scan" in up:
                    rec["last_scan"] = up["last_scan"]
                if up.get("add_total"):
                    rec["total"] = int(rec.get("total") or 0) + int(up["add_total"])
                if up.get("last_submit"):
                    rec["last_submit"] = up["last_submit"]
                if up.get("clear_error"):
                    rec.pop("last_error", None)
                if "last_error" in up:
                    rec["last_error"] = up["last_error"]
                if up.get("ended") and not rec.get("ended"):
                    rec["ended"] = True
                    rec["ended_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
                    finished_now.append(rec.get("series") or "")
            if changed:
                await self.kv.set("subscriptions", subs)
        for series in finished_now:
            self._notify_bg("ended", series=series, title=series, message="已完结，停止追新")
        return {"checked": checked, "submitted": submitted, "ended": finished_now}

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
        async with self._subs_lock:
            subs = await self.kv.get("subscriptions") or []
            if sid and not any(s.get("id") == sid for s in subs):
                raise ServiceError("订阅不存在")
            if sid:
                picked = [dict(s) for s in subs if s.get("id") == sid]
            else:
                picked = [dict(s) for s in subs if s.get("enabled", True)]
        checked = 0
        submitted = 0
        details: list[dict[str, Any]] = []
        updates: dict[str, dict[str, Any]] = {}
        for rec in picked:
            rec_id = str(rec.get("id") or "")
            item: dict[str, Any] = {
                "id": rec_id,
                "series": rec.get("series"),
                "checked": False,
                "submitted": 0,
            }
            up: dict[str, Any] = {}
            try:
                items = await self.fetch_rss(rec["rss_url"])
            except Exception as exc:  # noqa: BLE001
                msg = describe_light(exc)[:160]
                up["last_error"] = msg
                updates[rec_id] = up
                item["error"] = msg
                details.append(item)
                continue
            for _x in items:
                _i = naming.parse_release(_x.get("title") or "")
                _x.setdefault("resolution", _i.resolution)
                _x.setdefault("group", _i.group)
            checked += 1
            item["checked"] = True
            up["last_check"] = time.strftime("%Y-%m-%d %H:%M:%S")
            up["last_scan"] = len(items)
            try:
                fresh = await self._fresh_items(items, series=rec["series"], season=rec.get("season"))
            except Exception as exc:  # noqa: BLE001
                msg = describe_light(exc)[:160]
                up["last_error"] = msg
                updates[rec_id] = up
                item["error"] = msg
                details.append(item)
                continue
            want_r = rec.get("resolution")
            if want_r:
                fresh = [x for x in fresh if (x.get("resolution") or "") == want_r]
            want_g = rec.get("group")
            if want_g:
                fresh = [x for x in fresh if _same_group(want_g, x.get("title") or "")]
            if not fresh:
                up["clear_error"] = True
                updates[rec_id] = up
                details.append(item)
                continue
            cap = max(1, min(int(rec.get("limit") or self.config.transfer_limit), 30))
            try:
                res = await self._submit_targets(fresh[:cap], series=rec["series"], season=rec.get("season"), priority=10)
            except Exception as exc:  # noqa: BLE001
                msg = describe_light(exc)[:160]
                up["last_error"] = msg
                updates[rec_id] = up
                item["error"] = msg
                details.append(item)
                continue
            ok_count = len([r for r in res.get("results", []) if r.get("ok")])
            item["submitted"] = ok_count
            submitted += ok_count
            if ok_count:
                up["add_total"] = ok_count
                up["last_submit"] = time.strftime("%Y-%m-%d %H:%M:%S")
                up["clear_error"] = True
            updates[rec_id] = up
            details.append(item)

        if updates:
            async with self._subs_lock:
                subs = await self.kv.get("subscriptions") or []
                changed = False
                for rec in subs:
                    rid = str(rec.get("id") or "")
                    up = updates.get(rid)
                    if not up:
                        continue
                    changed = True
                    if "last_check" in up:
                        rec["last_check"] = up["last_check"]
                    if "last_scan" in up:
                        rec["last_scan"] = up["last_scan"]
                    if up.get("add_total"):
                        rec["total"] = int(rec.get("total") or 0) + int(up["add_total"])
                    if up.get("last_submit"):
                        rec["last_submit"] = up["last_submit"]
                    if up.get("clear_error"):
                        rec.pop("last_error", None)
                    if "last_error" in up:
                        rec["last_error"] = up["last_error"]
                if changed:
                    await self.kv.set("subscriptions", subs)
        return {"ok": True, "checked": checked, "submitted": submitted, "items": details}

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
        try:
            return bool(self.TMDB_FILE.read_text("ascii").strip())
        except OSError:
            return False

    def _prefs_customized(self) -> bool:
        return self.TMDB_PREFS_FILE.is_file()

    def _tmdb_prefs(self) -> dict[str, str]:
        out = {"poster_lang": "none", "backdrop_lang": "none"}
        try:
            raw = json.loads(self.TMDB_PREFS_FILE.read_text("utf-8"))
            if isinstance(raw, dict):
                for k in out:
                    v = raw.get(k)
                    if v in self.TMDB_LANGS:
                        out[k] = v
        except (OSError, ValueError):
            pass
        return out

    @staticmethod
    def _pick_lang_art(mapping: Any, pref: str) -> str | None:
        if not isinstance(mapping, dict):
            return None
        want = "" if pref == "none" else pref
        if pref == "none":
            order = ["", "ja", "zh"]
        else:
            order = [want] + [x for x in ("", "ja", "zh") if x != want]
        for lang in order:
            val = mapping.get(lang)
            if isinstance(val, str) and val:
                return val
        return None

    @staticmethod
    def _pick_lang_art_rank(candidates: dict[str, list[str]], pref: str, rank: int = 1) -> str | None:
        if pref == "none":
            order = ["", "ja", "zh"]
        else:
            want = "" if pref == "none" else pref
            order = [want] + [x for x in ("", "ja", "zh") if x != want]
        idx = max(1, min(10, int(rank or 1))) - 1
        for lang in order:
            lst = candidates.get(lang) or []
            if lst:
                return lst[min(idx, len(lst) - 1)]
        return None

    @staticmethod
    def _stable_pick_index(key: str, count: int) -> int:
        if count <= 1:
            return 0
        digest = hashlib.sha256(key.encode("utf-8")).digest()
        return int.from_bytes(digest[:8], "big") % count

    def _pick_lang_art_selected(
        self,
        candidates: dict[str, list[str]],
        pref: str,
        selection: dict[str, Any],
        *,
        key: str,
        cat: str,
    ) -> str | None:
        if pref == "none":
            order = ["", "ja", "zh"]
        else:
            want = "" if pref == "none" else pref
            order = [want] + [x for x in ("", "ja", "zh") if x != want]
        cell = (selection.get(cat) or {}).get(pref) or self._default_selection_cell()
        for lang in order:
            lst = candidates.get(lang) or []
            if not lst:
                continue
            n = len(lst)
            mode = cell.get("mode") or "fixed"
            if mode == "top_random":
                top = max(1, min(10, int(cell.get("top") or 10)))
                pool = lst[: min(top, n)]
                return pool[self._stable_pick_index(f"{key}:{cat}:{lang}", len(pool))]
            if mode == "custom_random":
                picks = [int(p) for p in (cell.get("picks") or []) if isinstance(p, int) and 1 <= p <= n]
                if picks:
                    pool = [lst[p - 1] for p in picks]
                    return pool[self._stable_pick_index(f"{key}:{cat}:{lang}", len(pool))]
                return lst[0]
            rank = max(1, min(10, int(cell.get("rank") or 1)))
            return lst[min(rank, n) - 1]
        return None

    @staticmethod
    def _default_selection_cell() -> dict[str, Any]:
        return {"mode": "fixed", "rank": 1, "top": 10, "picks": []}

    @classmethod
    def _default_selection(cls) -> dict[str, dict[str, dict[str, Any]]]:
        return {
            cat: {lang: cls._default_selection_cell() for lang in ("none", "zh", "ja", "en")}
            for cat in ("poster", "backdrop")
        }

    @staticmethod
    def _selection_ranks(selection: dict[str, Any]) -> dict[str, dict[str, int]]:
        return {
            cat: {
                lang: int(((selection.get(cat) or {}).get(lang) or {}).get("rank") or 1)
                for lang in ("none", "zh", "ja", "en")
            }
            for cat in ("poster", "backdrop")
        }

    def _normalize_selection_cell(self, raw: Any, *, strict: bool = False) -> dict[str, Any]:
        default = self._default_selection_cell()
        if raw is None:
            return default
        if not isinstance(raw, dict):
            if strict:
                raise ServiceError("封面选择策略不合法")
            return default
        mode = raw.get("mode") if isinstance(raw.get("mode"), str) else "fixed"
        if mode not in ("fixed", "top_random", "custom_random"):
            if strict:
                raise ServiceError("封面选择模式不合法")
            mode = "fixed"

        def _int_field(name: str, default_value: int, lo: int, hi: int, label: str) -> int:
            value = raw.get(name, default_value)
            if value is None or value == "":
                value = default_value
            if isinstance(value, bool) or not isinstance(value, (int, str)) or (isinstance(value, str) and not value.strip().isdigit()):
                if strict:
                    raise ServiceError(f"封面{label}需为 {lo}-{hi} 的整数")
                return default_value
            try:
                num = int(value.strip() if isinstance(value, str) else value)
            except (TypeError, ValueError):
                if strict:
                    raise ServiceError(f"封面{label}需为 {lo}-{hi} 的整数")
                return default_value
            if num < lo or num > hi:
                if strict:
                    raise ServiceError(f"封面{label}需为 {lo}-{hi} 的整数")
                return max(lo, min(hi, num))
            return num

        rank = _int_field("rank", 1, 1, 10, "排名")
        top = _int_field("top", 10, 1, 10, "随机数量")
        raw_picks = raw.get("picks", [])
        picks: list[int] = []
        if raw_picks is not None:
            if not isinstance(raw_picks, list):
                if strict:
                    raise ServiceError("自选候选需为列表")
            else:
                for item in raw_picks:
                    if isinstance(item, bool) or not isinstance(item, (int, str)) or (isinstance(item, str) and not item.strip().isdigit()):
                        if strict:
                            raise ServiceError("自选候选排名需为 1-10 的整数")
                        continue
                    try:
                        num = int(item.strip() if isinstance(item, str) else item)
                    except (TypeError, ValueError):
                        if strict:
                            raise ServiceError("自选候选排名需为 1-10 的整数")
                        continue
                    if num < 1 or num > 10:
                        if strict:
                            raise ServiceError("自选候选排名需为 1-10 的整数")
                        continue
                    if num not in picks:
                        picks.append(num)
        picks.sort()
        if mode == "custom_random" and not picks:
            if strict:
                raise ServiceError("自选随机至少选择 1 张候选图")
            mode = "fixed"
            rank = 1
        return {"mode": mode, "rank": rank, "top": top, "picks": picks}

    def _normalize_selection(
        self,
        raw_sel: Any,
        raw_ranks: Any = None,
        *,
        strict: bool = False,
        apply_ranks_override: bool = False,
    ) -> dict[str, dict[str, dict[str, Any]]]:
        out = self._default_selection()
        sel = raw_sel if isinstance(raw_sel, dict) else {}
        ranks = raw_ranks if isinstance(raw_ranks, dict) else {}
        for cat in ("poster", "backdrop"):
            cat_sel = sel.get(cat) if isinstance(sel.get(cat), dict) else {}
            cat_ranks = ranks.get(cat) if isinstance(ranks.get(cat), dict) else {}
            for lang in ("none", "zh", "ja", "en"):
                has_sel = isinstance(cat_sel, dict) and lang in cat_sel
                cell = self._normalize_selection_cell(cat_sel.get(lang), strict=strict) if has_sel else self._default_selection_cell()
                if lang in cat_ranks:
                    rv = cat_ranks.get(lang)
                    if isinstance(rv, bool) or not isinstance(rv, (int, str)) or (isinstance(rv, str) and not rv.strip().isdigit()):
                        if strict:
                            raise ServiceError("候选排名只能是 1-10")
                        rv_num = None
                    else:
                        try:
                            rv_num = int(rv.strip() if isinstance(rv, str) else rv)
                        except (TypeError, ValueError):
                            rv_num = None
                    if rv_num is None:
                        pass
                    elif rv_num < 1 or rv_num > 10:
                        if strict:
                            raise ServiceError("候选排名只能是 1-10")
                        rv_num = max(1, min(10, rv_num))
                    if rv_num is not None and (not has_sel or (apply_ranks_override and rv_num != cell.get("rank"))):
                        cell = {"mode": "fixed", "rank": rv_num, "top": int(cell.get("top") or 10), "picks": list(cell.get("picks") or [])}
                out[cat][lang] = cell
        return out

    def _normalize_override_map(self, raw: Any) -> dict[str, dict[str, str]]:
        overrides = raw if isinstance(raw, dict) else {}
        cleaned: dict[str, dict[str, str]] = {}
        for bgm, val in overrides.items():
            if not str(bgm).isdigit() or not isinstance(val, dict):
                continue
            rec = {}
            for cat in ("poster", "backdrop"):
                p = val.get(cat)
                if isinstance(p, str) and p and len(p) <= 600 and (p.startswith("/") or p.startswith("http://") or p.startswith("https://")):
                    rec[cat] = p
            if rec:
                cleaned[str(bgm)] = rec
        return cleaned

    def _cover_prefs_file(self) -> Path:
        # 状态根目录由 Web 容器可写（meta 目录归采集器所有，权限隔离）
        return self.TMDB_PREFS_FILE.parent / "cover-prefs.json"

    @classmethod
    def _cover_prefs_default(cls) -> dict[str, Any]:
        selection = cls._default_selection()
        return {
            "version": 2,
            "selection": selection,
            "ranks": cls._selection_ranks(selection),
            "overrides": {},
            "schemes": {},
            "active_scheme": "",
            "collection_use_tmdb": False,
        }

    def _normalize_cover_data(
        self,
        raw: Any,
        *,
        strict: bool = False,
        apply_ranks_override: bool = False,
    ) -> dict[str, Any]:
        out = self._cover_prefs_default()
        if not isinstance(raw, dict):
            return out
        selection = self._normalize_selection(
            raw.get("selection"), raw.get("ranks"), strict=strict, apply_ranks_override=apply_ranks_override
        )
        out["selection"] = selection
        out["ranks"] = self._selection_ranks(selection)
        out["overrides"] = self._normalize_override_map(raw.get("overrides"))
        raw_schemes = raw.get("schemes") if isinstance(raw.get("schemes"), dict) else {}
        schemes: dict[str, dict[str, Any]] = {}
        for name, scheme in raw_schemes.items():
            nm = str(name or "").strip()
            if not nm or len(nm) > 60 or not isinstance(scheme, dict):
                continue
            sc_selection = self._normalize_selection(scheme.get("selection"), scheme.get("ranks"))
            sc_out: dict[str, Any] = {
                "selection": sc_selection,
                "ranks": self._selection_ranks(sc_selection),
                "overrides": self._normalize_override_map(scheme.get("overrides")),
            }
            if isinstance(scheme.get("updated_at"), (int, float)) and not isinstance(scheme.get("updated_at"), bool):
                sc_out["updated_at"] = int(scheme.get("updated_at"))
            schemes[nm] = sc_out
        out["schemes"] = schemes
        raw_active = raw.get("active_scheme")
        out["active_scheme"] = str(raw_active)[:60] if isinstance(raw_active, str) and raw_active in schemes else ""
        out["collection_use_tmdb"] = raw.get("collection_use_tmdb") if isinstance(raw.get("collection_use_tmdb"), bool) else False
        return out

    def cover_prefs(self) -> dict[str, Any]:
        try:
            raw = json.loads(self._cover_prefs_file().read_text("utf-8"))
        except (OSError, ValueError):
            return self._cover_prefs_default()
        return self._normalize_cover_data(raw)

    def _save_cover_prefs(self, data: dict[str, Any]) -> None:
        normalized = self._normalize_cover_data(data, apply_ranks_override=True)
        path = self._cover_prefs_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.parent / ".cover-prefs.tmp"
        tmp.write_text(json.dumps(normalized, ensure_ascii=False), "utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
        try:
            self.DISCOVER_CACHE.unlink()
        except OSError:
            pass

    @staticmethod
    def _candidate_map(item: dict[str, Any], cat: str, images: dict[str, Any] | None = None) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        choices = item.get(cat + "_choices")
        if isinstance(choices, dict):
            for lang, arr in choices.items():
                if not isinstance(arr, list):
                    continue
                paths: list[str] = []
                for x in arr:
                    p = x.get("path") if isinstance(x, dict) else x
                    if isinstance(p, str) and p and p not in paths:
                        paths.append(p)
                    if len(paths) >= 10:
                        break
                if paths:
                    out[str(lang or "")] = paths
        elif images:
            lst = images.get(cat) if isinstance(images.get(cat), list) else []
            for x in lst:
                if not isinstance(x, dict) or not x.get("path"):
                    continue
                lang = str(x.get("lang") or "")
                bucket = out.setdefault(lang, [])
                p = str(x["path"])
                if len(bucket) < 10 and p not in bucket:
                    bucket.append(p)
        lang_map = item.get(cat + "_langs")
        if isinstance(lang_map, dict):
            for lang, p in lang_map.items():
                if isinstance(p, str) and p:
                    bucket = out.setdefault(str(lang or ""), [])
                    if p not in bucket:
                        bucket.insert(0, p)
                        del bucket[10:]
        if not out and isinstance(item.get(cat), str) and str(item[cat]).startswith("/"):
            out[""] = [str(item[cat])]
        return out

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
        """统一图片解析：同类型同尺寸回退，不跨 poster/backdrop 裁切。
        顺序：单作品覆盖 → TMDB（所选语言 → 无字 → 日文 → 中文，按语言策略取候选）→ AniList 同类型 → BGM（仅海报）→ 占位。
        首次安装无 TMDB Key 且未自定义偏好时默认优先 BGM。
        """
        images = images or {}
        cover = cover or self.cover_prefs()
        try:
            bgm_key = str(int(item.get("bgm") or 0) or "")
        except (TypeError, ValueError):
            bgm_key = ""
        if bgm_key:
            ov = (cover.get("overrides") or {}).get(bgm_key, {}).get(cat)
            if isinstance(ov, str) and ov:
                return ov, "custom"
        candidates = self._candidate_map(item, cat, images)
        lang_pref = prefs.get(cat + "_lang", "none")
        anilist = item.get(cat + "_anilist")
        if not (isinstance(anilist, str) and anilist):
            anilist = ""
        bgm = bgm_fallback
        if cat == "poster" and not bgm:
            bgm = item.get("poster_bgm") if isinstance(item.get("poster_bgm"), str) else ""
        if not bgm and cat == "poster" and isinstance(item.get("subject"), dict):
            simg = item["subject"].get("images") if isinstance(item["subject"].get("images"), dict) else {}
            bgm = simg.get("large") or simg.get("medium") or simg.get("common") or ""
        # 首次安装/升级无 TMDB Key 且未自定义偏好：默认优先 BGM 图片
        if cat == "poster" and not self._has_tmdb_key() and not self._prefs_customized() and bgm:
            return str(bgm), "bgm"
        p = self._pick_lang_art_selected(
            candidates,
            lang_pref,
            cover.get("selection") or {},
            key=bgm_key or "anon",
            cat=cat,
        )
        if p:
            return p, "tmdb"
        if anilist:
            return str(anilist), "anilist"
        if cat == "poster" and bgm:
            return str(bgm), "bgm"
        return "", None

    def _apply_image_prefs(
        self,
        item: dict[str, Any],
        prefs: dict[str, str] | None = None,
        cover: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """按统一图片解析器选择竖图/横图（同尺寸回退，不裁切、不跨类型）。"""
        prefs = prefs or self._tmdb_prefs()
        cover = cover or self.cover_prefs()
        out = dict(item)
        poster, pfrom = self._resolve_image(item, "poster", prefs, cover=cover)
        backdrop, bfrom = self._resolve_image(item, "backdrop", prefs, cover=cover)
        out["poster"] = poster
        out["backdrop"] = backdrop
        out["poster_from"] = pfrom
        out["backdrop_from"] = bfrom
        return out

    async def tmdb_status(self) -> dict[str, Any]:
        try:
            ok = self.TMDB_FILE.is_file() and bool(self.TMDB_FILE.read_text("ascii").strip())
        except OSError:
            ok = False
        return {"set": ok, "prefs": self._tmdb_prefs()}

    async def set_tmdb_prefs(self, poster_lang: str | None, backdrop_lang: str | None) -> dict[str, Any]:
        cur = self._tmdb_prefs()
        p = poster_lang if poster_lang in self.TMDB_LANGS else cur["poster_lang"]
        b = backdrop_lang if backdrop_lang in self.TMDB_LANGS else cur["backdrop_lang"]
        if poster_lang is not None and poster_lang not in self.TMDB_LANGS:
            raise ServiceError("竖封面语言不合法")
        if backdrop_lang is not None and backdrop_lang not in self.TMDB_LANGS:
            raise ServiceError("横图语言不合法")
        payload = {"poster_lang": p, "backdrop_lang": b}
        self.TMDB_PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.TMDB_PREFS_FILE.parent / ".tmdb-prefs.tmp"
        tmp.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, self.TMDB_PREFS_FILE)
        try:
            self.DISCOVER_CACHE.unlink()
        except OSError:
            pass
        return {"ok": True, "prefs": payload}

    async def cover_candidates(self, bgm: int) -> dict[str, Any]:
        path = self._meta_path(bgm)
        if not path.is_file():
            raise ServiceError("元数据还没准备好")
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError) as exc:
            raise ServiceError("元数据读取失败") from exc
        choices: dict[str, Any] = {}
        try:
            idx = json.loads((self.META_DIR / "index.json").read_text("utf-8"))
            it = (idx.get("items") or {}).get(str(bgm)) or {}
        except (OSError, ValueError):
            it = {}
        images = data.get("images") if isinstance(data.get("images"), dict) else {}
        for cat in ("poster", "backdrop"):
            raw_cat = data.get("cover_choices", {}).get(cat) if isinstance(data.get("cover_choices"), dict) else None
            result: dict[str, list[dict[str, Any]]] = {}
            if isinstance(raw_cat, dict):
                for lang, arr in raw_cat.items():
                    if not isinstance(arr, list):
                        continue
                    items = []
                    for x in arr:
                        if isinstance(x, dict) and isinstance(x.get("path"), str) and x["path"]:
                            items.append({k: x.get(k) for k in ("path", "w", "h", "vote", "votes")})
                        elif isinstance(x, str) and x:
                            items.append({"path": x, "w": 0, "h": 0, "vote": 0, "votes": 0})
                    if items:
                        result[str(lang or "")] = items[:10]
            if not result:
                for lang, paths in self._candidate_map(it, cat, images).items():
                    result[lang] = [{"path": p, "w": 0, "h": 0, "vote": 0, "votes": 0} for p in paths[:10]]
            choices[cat] = result
        cover = self.cover_prefs()
        return {
            "ok": True,
            "bgm": bgm,
            "name": data.get("name_cn") or data.get("name") or str(bgm),
            "candidates": choices,
            "override": (cover.get("overrides") or {}).get(str(bgm), {}),
            "prefs": cover,
        }

    async def set_cover_ranks(self, ranks: Any) -> dict[str, Any]:
        if not isinstance(ranks, dict):
            raise ServiceError("封面排名配置不合法")
        data = self.cover_prefs()
        for cat in ("poster", "backdrop"):
            src = ranks.get(cat)
            if src is None:
                continue
            if not isinstance(src, dict):
                raise ServiceError("封面排名配置不合法")
            for lang in ("none", "zh", "ja", "en"):
                if lang not in src:
                    continue
                v = src.get(lang)
                if isinstance(v, bool) or not isinstance(v, int) or v < 1 or v > 10:
                    raise ServiceError("候选排名只能是 1-10")
                cell = dict(data["selection"][cat][lang])
                cell["mode"] = "fixed"
                cell["rank"] = v
                data["selection"][cat][lang] = cell
                data["ranks"][cat][lang] = v
        self._save_cover_prefs(data)
        return {"ok": True, "prefs": self.cover_prefs()}

    async def set_cover_selection(self, selection: Any) -> dict[str, Any]:
        if not isinstance(selection, dict):
            raise ServiceError("封面选择策略配置不合法")
        data = self.cover_prefs()
        for cat in ("poster", "backdrop"):
            src = selection.get(cat)
            if src is None:
                continue
            if not isinstance(src, dict):
                raise ServiceError("封面选择策略配置不合法")
            for lang in ("none", "zh", "ja", "en"):
                if lang not in src:
                    continue
                data["selection"][cat][lang] = self._normalize_selection_cell(src.get(lang), strict=True)
        data["ranks"] = self._selection_ranks(data["selection"])
        self._save_cover_prefs(data)
        return {"ok": True, "prefs": self.cover_prefs()}

    async def set_collection_cover_source(self, use_tmdb: Any) -> dict[str, Any]:
        if not isinstance(use_tmdb, bool):
            raise ServiceError("开关参数需为布尔值")
        data = self.cover_prefs()
        data["collection_use_tmdb"] = use_tmdb
        self._save_cover_prefs(data)
        return {"ok": True, "collection_use_tmdb": use_tmdb, "prefs": self.cover_prefs()}

    def collection_posters(self, items: list[tuple[int, str]]) -> dict[int, str]:
        """按统一图片解析器为收藏列表解析海报；未开启开关时返回空映射。"""
        cover = self.cover_prefs()
        if not cover.get("collection_use_tmdb"):
            return {}
        prefs = self._tmdb_prefs()
        try:
            idx = json.loads((self.META_DIR / "index.json").read_text("utf-8"))
            idx_items = idx.get("items") if isinstance(idx.get("items"), dict) else {}
        except (OSError, ValueError):
            idx_items = {}
        out: dict[int, str] = {}
        for bgm, original in items:
            it = idx_items.get(str(bgm))
            if not isinstance(it, dict):
                continue
            merged = dict(it)
            if original and not merged.get("poster_bgm"):
                merged["poster_bgm"] = original
            poster, _ = self._resolve_image(merged, "poster", prefs, cover=cover)
            if poster:
                out[int(bgm)] = poster
        return out

    async def cover_search(self, q: str) -> dict[str, Any]:
        keyword = (q or "").strip()
        if not keyword or len(keyword) > 60:
            raise ServiceError("请输入 1-60 字的作品名称")
        try:
            idx = json.loads((self.META_DIR / "index.json").read_text("utf-8"))
            idx_items = idx.get("items") if isinstance(idx.get("items"), dict) else {}
        except (OSError, ValueError):
            idx_items = {}
        needle = _norm_name(keyword)
        results: list[tuple[int, dict[str, Any]]] = []
        for key, it in idx_items.items():
            if not isinstance(it, dict):
                continue
            names = [it.get("name"), it.get("name_cn")]
            if isinstance(it.get("aliases"), list):
                names.extend(it.get("aliases") or [])
            if isinstance(it.get("tmdb_titles"), list):
                names.extend(it.get("tmdb_titles") or [])
            norm_names = [_norm_name(x) for x in names if isinstance(x, str) and x.strip()]
            if not any(needle in n for n in norm_names if n):
                continue
            try:
                bgm = int(it.get("bgm") or key)
            except (TypeError, ValueError):
                continue
            exact = any(needle == n for n in norm_names)
            starts = any(n.startswith(needle) for n in norm_names)
            rank_score = 0 if exact else (1 if starts else 2)
            try:
                score = float(it.get("score") or 0)
            except (TypeError, ValueError):
                score = 0.0
            date = str(it.get("date") or "")
            targets = it.get("tmdb") if isinstance(it.get("tmdb"), list) else []
            tmdb_refs = []
            for t in targets:
                if isinstance(t, dict) and t.get("kind") and t.get("id"):
                    tmdb_refs.append({"kind": str(t.get("kind")), "id": int(t.get("id")), "season": t.get("season")})
            row = {
                "bgm": bgm,
                "name": it.get("name") or "",
                "name_cn": it.get("name_cn") or "",
                "year": date[:4] if date else "",
                "date": date,
                "score": score or None,
                "poster": it.get("poster") or "",
                "mapped": bool(targets),
                "tmdb": tmdb_refs,
            }
            results.append((rank_score, row))
        results.sort(key=lambda pair: (pair[0], -(pair[1].get("score") or 0), -pair[1]["bgm"]))
        return {"ok": True, "items": [row for _, row in results[:20]]}

    async def set_cover_override(self, bgm: int, poster: Any = None, backdrop: Any = None) -> dict[str, Any]:
        try:
            bgm = int(bgm)
        except (TypeError, ValueError) as exc:
            raise ServiceError("bgm 不合法") from exc
        if bgm <= 0:
            raise ServiceError("bgm 不合法")
        cand = await self.cover_candidates(bgm)
        valid: dict[str, set[str]] = {
            cat: {x["path"] for arr in (cand["candidates"].get(cat) or {}).values() for x in arr if x.get("path")}
            for cat in ("poster", "backdrop")
        }
        data = self.cover_prefs()
        rec = dict((data.get("overrides") or {}).get(str(bgm)) or {})
        for cat, val in (("poster", poster), ("backdrop", backdrop)):
            if val is None:
                continue
            if val == "":
                rec.pop(cat, None)
                continue
            if not isinstance(val, str) or val not in valid[cat]:
                raise ServiceError("只能选择该作品的候选图片")
            rec[cat] = val
        if rec:
            data["overrides"][str(bgm)] = rec
        else:
            data["overrides"].pop(str(bgm), None)
        data["active_scheme"] = ""
        self._save_cover_prefs(data)
        return {"ok": True, "bgm": bgm, "override": rec, "prefs": data}

    async def save_cover_scheme(self, name: str) -> dict[str, Any]:
        nm = (name or "").strip()
        if not nm or len(nm) > 40:
            raise ServiceError("方案名称需为 1-40 个字")
        data = self.cover_prefs()
        data["schemes"][nm] = {
            "selection": json.loads(json.dumps(data["selection"])),
            "ranks": json.loads(json.dumps(data["ranks"])),
            "overrides": json.loads(json.dumps(data["overrides"])),
            "updated_at": int(time.time()),
        }
        data["active_scheme"] = nm
        self._save_cover_prefs(data)
        return {"ok": True, "name": nm, "prefs": self.cover_prefs()}

    async def apply_cover_scheme(self, name: str) -> dict[str, Any]:
        nm = (name or "").strip()
        data = self.cover_prefs()
        scheme = data["schemes"].get(nm)
        if not isinstance(scheme, dict):
            raise ServiceError("方案不存在")
        selection = self._normalize_selection(scheme.get("selection"), scheme.get("ranks"))
        data["selection"] = selection
        data["ranks"] = self._selection_ranks(selection)
        data["overrides"] = json.loads(json.dumps(scheme.get("overrides") or {}))
        data["active_scheme"] = nm
        self._save_cover_prefs(data)
        return {"ok": True, "prefs": self.cover_prefs()}

    async def delete_cover_scheme(self, name: str) -> dict[str, Any]:
        nm = (name or "").strip()
        data = self.cover_prefs()
        if nm not in data["schemes"]:
            raise ServiceError("方案不存在")
        data["schemes"].pop(nm, None)
        if data.get("active_scheme") == nm:
            data["active_scheme"] = ""
        self._save_cover_prefs(data)
        return {"ok": True, "prefs": self.cover_prefs()}

    async def reset_cover_prefs(self) -> dict[str, Any]:
        data = self._cover_prefs_default()
        self._save_cover_prefs(data)
        return {"ok": True, "prefs": self.cover_prefs()}

    async def set_tmdb_key(self, value: str) -> dict[str, Any]:
        key = (value or "").strip()
        if not (re.fullmatch(r"[A-Fa-f0-9]{32}", key) or re.fullmatch(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", key)):
            raise ServiceError("格式不对：需要 32 位 API Key 或 v4 读取令牌")
        suffix = "?api_key=" + key if len(key) == 32 else ""
        headers = {} if suffix else {"Authorization": "Bearer " + key}
        try:
            resp = await net.get_hub().get(
                "tmdb", "https://api.themoviedb.org/3/authentication" + suffix,
                headers=headers, use_cache=False, cache_ttl=0,
            )
        except httpx.HTTPError as exc:
            raise ServiceError(f"TMDB 校验请求失败：{type(exc).__name__}") from exc
        if resp.status_code >= 400:
            raise ServiceError("TMDB 校验未通过（HTTP %s）" % resp.status_code)
        try:
            ok = bool((resp.json() or {}).get("success"))
        except ValueError:
            ok = False
        if not ok:
            raise ServiceError("TMDB 校验未通过")
        self.TMDB_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.TMDB_FILE.parent / (".tmdb-" + str(os.getpid()))
        tmp.write_text(key + "\n", encoding="ascii")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.TMDB_FILE)
        # 首次填写 Key 且用户尚未自定义偏好：自动默认日文竖封面 + 无字横版
        if not self._prefs_customized():
            self.TMDB_PREFS_FILE.parent.mkdir(parents=True, exist_ok=True)
            p_tmp = self.TMDB_PREFS_FILE.parent / ".tmdb-prefs.tmp"
            p_tmp.write_text(json.dumps({"poster_lang": "ja", "backdrop_lang": "none"}, ensure_ascii=False), "utf-8")
            os.chmod(p_tmp, 0o644)
            os.replace(p_tmp, self.TMDB_PREFS_FILE)
        try:
            self.DISCOVER_CACHE.unlink()
        except OSError:
            pass
        return {"ok": True}

    META_DIR = paths.META_DIR
    RELEASES_DIR = paths.RELEASES_DIR
    SCOPE_FILE = paths.SCOPE_FILE
    ONDEMAND_DIR = paths.ONDEMAND_DIR

    def _request_ondemand(self, bgm: int) -> None:
        """元数据尚未导出时写入按需采集请求；同 bgm 文件名天然去重。"""
        try:
            if self._meta_path(bgm).is_file():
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
            idx = json.loads((self.META_DIR / "index.json").read_text("utf-8"))
            it = (idx.get("items") or {}).get(str(bgm)) or {}
            if it.get("air_weekday") is not None:
                data["air_weekday"] = it.get("air_weekday")
            if isinstance(it.get("genres"), list):
                data["genres"] = it.get("genres")
            for k in ("poster_tl", "backdrop_tl"):
                if it.get(k):
                    data[k] = it.get(k)
            for k in ("poster_anilist", "backdrop_anilist", "anilist_id", "region"):
                if it.get(k):
                    data[k] = it.get(k)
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
                data["ratings"] = it.get("ratings")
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
        """按 index.json 的 mtime/size 缓存本地搜索索引，避免每次请求重新解析大 JSON。"""
        path = self.META_DIR / "index.json"
        try:
            st = path.stat()
        except OSError:
            return [], {}
        stamp = (st.st_mtime_ns, st.st_size)
        if self._search_index_cache and self._search_index_cache[0] == stamp:
            return self._search_index_cache[1], self._search_index_cache[2]
        entries: list[dict[str, Any]] = []
        by: dict[int, dict[str, Any]] = {}
        try:
            data = json.loads(path.read_text("utf-8"))
            items = data.get("items") or {}
        except (OSError, ValueError):
            items = {}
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
                    row["ratings"] = it["ratings"]
                elif row.get("score"):
                    row["ratings"] = {"bgm": row["score"], "tmdb": None, "mal": None, "anilist": None}
                entries.append(
                    {
                        "bid": bid,
                        "row": row,
                        "tags": tags,
                        "name_norms": tuple(_search_norm(n) for n in names if n),
                        "tag_set": frozenset(_search_norm(t) for t in tags if t),
                    }
                )
                by[bid] = row
        self._search_index_cache = (stamp, entries, by)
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
        local_hits = 0
        for ent in entries:
            sc = max((_fuzzy_score(nq, n) for n in ent["name_norms"]), default=0)
            if sc <= 0 and nq not in ent["tag_set"]:
                continue
            row = dict(ent["row"])
            row["tags"] = list(ent["tags"])
            merged[ent["bid"]] = row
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
            scored.append((sc, score, row))
        scored.sort(key=lambda x: (-x[0], -x[1], int(x[2].get("bgm") or 0)))
        result = {"items": [x[2] for x in scored[:24]], "query": keyword}
        self._remember_search(nq, result)
        return result

    # ---------------------------------------------------------------- 全局订阅规则
    @staticmethod
    def _norm_rule(raw: dict[str, Any], idx: int = 0) -> dict[str, Any]:
        def str_list(v):
            if isinstance(v, str):
                v = [x.strip() for x in v.split(",") if x.strip()]
            if not isinstance(v, list):
                return []
            out: list[str] = []
            for x in v:
                t = str(x).strip()
                if t and t not in out:
                    out.append(t)
            return out

        def pattern_list(v):
            if isinstance(v, str):
                v = v.splitlines()
            if not isinstance(v, list):
                return []
            out: list[str] = []
            for x in v:
                t = str(x).strip()
                if t and len(t) <= 200 and t not in out:
                    out.append(t)
                if len(out) >= 50:
                    break
            return out

        name = str(raw.get("name") or "").strip() or "未命名规则"
        mode = raw.get("limit_mode") if raw.get("limit_mode") in ("new", "recent_n") else "new"
        try:
            recent_n = max(1, min(int(raw.get("recent_n") or 1), 30))
        except (TypeError, ValueError):
            recent_n = 1
        try:
            priority = int(raw.get("priority") if raw.get("priority") is not None else idx + 1)
        except (TypeError, ValueError):
            priority = idx + 1
        rid = str(raw.get("id") or "").strip() or hashlib.sha1(f"{name}|{time.time()}".encode()).hexdigest()[:10]
        # 规则分辨率只保留 1080p / 720p（移除 2160p、480p 等）
        res_canon = {"1080p": "1080p", "720p": "720p"}
        resolutions = []
        for x in str_list(raw.get("resolutions")):
            c = res_canon.get(x.lower())
            if c and c not in resolutions:
                resolutions.append(c)
        return {
            "id": rid,
            "name": name[:40],
            "enabled": bool(raw.get("enabled", True)),
            "priority": priority,
            "airing_only": bool(raw.get("airing_only", False)),
            "groups": str_list(raw.get("groups")),
            "resolutions": resolutions,
            "subtitles": [x.upper() for x in str_list(raw.get("subtitles"))],
            "subtitle_tags": [x for x in str_list(raw.get("subtitle_tags")) if x in naming.SUBTITLE_ALL_TAGS],
            "subtitle_effect": "ass" if str(raw.get("subtitle_effect") or "").lower() == "ass" else "",
            "include": pattern_list(raw.get("include")),
            "exclude": pattern_list(raw.get("exclude")),
            "limit_mode": mode,
            "recent_n": recent_n,
            "auto_subscribe": bool(raw.get("auto_subscribe", True)),
        }

    async def get_rules(self) -> list[dict[str, Any]]:
        raw = await self.kv.get("rules") or []
        if not isinstance(raw, list):
            return []
        rules = [self._norm_rule(r, i) for i, r in enumerate(raw) if isinstance(r, dict)]
        rules.sort(key=lambda r: (int(r.get("priority") or 0), r.get("name") or ""))
        return rules

    @staticmethod
    def _validate_rule_patterns(rec: dict[str, Any]) -> None:
        for label, key in (("包含", "include"), ("排除", "exclude")):
            for pattern in rec.get(key) or []:
                try:
                    re.compile(str(pattern), re.IGNORECASE)
                except re.error as exc:
                    raise ServiceError(f"{label}正则无效「{pattern}」：{exc.msg}") from exc

    async def save_rule(self, body: dict[str, Any]) -> dict[str, Any]:
        rules = await self.get_rules()
        rid = str(body.get("id") or "").strip()
        rec = self._norm_rule(dict(body), len(rules))
        self._validate_rule_patterns(rec)
        hit = next((i for i, r in enumerate(rules) if r.get("id") == rid), None) if rid else None
        if hit is None:
            base = rec["priority"]
            if any(r.get("priority") == base for r in rules):
                base = max([int(r.get("priority") or 0) for r in rules] + [0]) + 1
                rec["priority"] = base
            rules.append(rec)
        else:
            rec["priority"] = int(body.get("priority") if body.get("priority") is not None else rules[hit].get("priority") or rec["priority"])
            rules[hit] = rec
        rules.sort(key=lambda r: (int(r.get("priority") or 0), r.get("name") or ""))
        await self.kv.set("rules", rules)
        return {"ok": True, "rule": rec, "items": rules}

    async def delete_rule(self, rid: str) -> dict[str, Any]:
        rules = await self.get_rules()
        keep = [r for r in rules if r.get("id") != rid]
        await self.kv.set("rules", keep)
        return {"ok": len(keep) != len(rules), "items": keep}

    async def reorder_rules(self, ids: list[str]) -> dict[str, Any]:
        rules = await self.get_rules()
        order = {str(x): i + 1 for i, x in enumerate(ids or [])}
        for r in rules:
            if r.get("id") in order:
                r["priority"] = order[r["id"]]
        rules.sort(key=lambda r: (int(r.get("priority") or 0), r.get("name") or ""))
        await self.kv.set("rules", rules)
        return {"ok": True, "items": rules}

    @staticmethod
    def _pick_from_rule(items: list[dict[str, Any]], rule: dict[str, Any]) -> tuple[str, str] | None:
        groups = [str(g).strip() for g in (rule.get("groups") or []) if str(g).strip()]
        resolutions = [str(r).strip() for r in (rule.get("resolutions") or []) if str(r).strip()]
        subs = [str(x).upper() for x in (rule.get("subtitles") or []) if str(x).strip()]
        sub_tags = [str(x) for x in (rule.get("subtitle_tags") or []) if str(x).strip()]
        sub_effect = str(rule.get("subtitle_effect") or "").lower()

        def compiled(values) -> list[re.Pattern[str]]:
            out: list[re.Pattern[str]] = []
            for value in values or []:
                try:
                    out.append(re.compile(str(value), re.IGNORECASE))
                except re.error:
                    continue
            return out

        includes = compiled(rule.get("include"))
        excludes = compiled(rule.get("exclude"))
        low_res = [r.lower() for r in resolutions]

        def ok(it: dict[str, Any]) -> bool:
            title = str(it.get("title") or "")
            if includes and not any(rx.search(title) for rx in includes):
                return False
            if excludes and any(rx.search(title) for rx in excludes):
                return False
            if resolutions and str(it.get("resolution") or "").lower() not in low_res:
                return False
            rtags = it.get("subtitle_tags")
            if not isinstance(rtags, list):
                rtags = naming.classify_subtitles(title)
            if sub_tags and not any(t in rtags for t in sub_tags):
                return False
            if sub_effect == "ass" and "ASS" not in rtags:
                return False
            if subs:
                got = [x.strip().upper() for x in str(it.get("subtitle") or "").split(",") if x.strip()]
                if not any(x in got for x in subs):
                    return False
            return True

        def pick_res(rows: list[dict[str, Any]]) -> str:
            have = [str(x.get("resolution") or "") for x in rows if x.get("resolution")]
            have_low = {h.lower(): h for h in have}
            for want in resolutions:
                if want.lower() in have_low:
                    return have_low[want.lower()]
            if resolutions:
                return resolutions[0]
            return have[0] if have else ""

        pool = [it for it in items if ok(it)]
        if not pool:
            return None
        if groups:
            for g in groups:
                gn = g.lower()
                gs = [it for it in pool if str(it.get("group") or "").strip().lower() == gn]
                if gs:
                    return str(gs[0].get("group") or g), pick_res(gs)
            return None
        top = sorted(pool, key=lambda x: (str(x.get("pub") or ""), int(x.get("episode") or 0)), reverse=True)[0]
        return str(top.get("group") or ""), pick_res(pool)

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
        air_wd = None
        try:
            idx = json.loads((self.META_DIR / "index.json").read_text("utf-8"))
            air_wd = ((idx.get("items") or {}).get(str(bgm)) or {}).get("air_weekday")
        except (OSError, ValueError):
            pass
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
                }
            except (OSError, ValueError):
                pass
        ids = [int(x) for x in (meta.get("mikan") or [])]
        title = meta.get("name_cn") or meta.get("name") or ""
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
        return {"items": out[:200], "groups": groups, "mikan": ids, "title": title}

    COLLECTOR_STATUS = paths.COLLECTOR_STATUS

    DISCOVER_CACHE = CACHE_DIR / "discover.json"
    DISCOVER_TTL = 600

    def _discover_build(self) -> dict[str, Any]:
        from datetime import date

        try:
            raw = json.loads((self.META_DIR / "index.json").read_text("utf-8"))
        except (OSError, ValueError):
            raw = {}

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
        for raw_it in (raw.get("items") or {}).values():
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

        POSTER_CACHE.mkdir(parents=True, exist_ok=True)
        key = hashlib.sha1(fetch_url.encode()).hexdigest()
        neg_path = POSTER_CACHE / (key + ".neg")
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
            candidate = POSTER_CACHE / (key + ext)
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
                neg_path = POSTER_CACHE / (key + ".neg")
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
        target_path = POSTER_CACHE / (key + ext)
        try:
            tmp = target_path.with_name(target_path.name + ".tmp")
            tmp.write_bytes(resp.content)
            os.replace(tmp, target_path)
            # 顺手移除旧扩展名文件，避免同一 key 多份冗余
            for old_ext in (".jpg", ".png", ".webp", ".svg"):
                old = POSTER_CACHE / (key + old_ext)
                if old != target_path and old.exists():
                    try:
                        old.unlink()
                    except OSError:
                        pass
            try:
                neg = POSTER_CACHE / (key + ".neg")
                if neg.exists():
                    neg.unlink()
            except OSError:
                pass
            self._prune_poster_cache()
        except OSError:
            pass
        return resp.content, ctype

    @staticmethod
    def _prune_poster_cache() -> None:
        """封面缓存超过容量上限时按最久未使用淘汰到 80%。"""
        if POSTER_CACHE_MAX_BYTES <= 0:
            return
        try:
            files = [p for p in POSTER_CACHE.iterdir() if p.is_file() and p.suffix != ".neg"]
        except OSError:
            return
        total = 0
        entries: list[tuple[float, int, Path]] = []
        for p in files:
            try:
                st = p.stat()
            except OSError:
                continue
            total += st.st_size
            entries.append((st.st_mtime, st.st_size, p))
        if total <= POSTER_CACHE_MAX_BYTES:
            return
        target = int(POSTER_CACHE_MAX_BYTES * 0.8)
        entries.sort(key=lambda x: x[0])
        for _mtime, size, p in entries:
            if total <= target:
                break
            try:
                p.unlink()
                total -= size
            except OSError:
                continue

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
        alist = await self.active()
        active = await self.active_name()
        pending = await self.kv.get("pending") or []
        history = await self.kv.get("history") or []
        done: list[dict[str, Any]] = []
        for bucket in (pending, history):
            for entry in bucket:
                if tid and entry.get("tid") != tid:
                    continue
                if entry.get("panel") and entry["panel"] != active:
                    done.append({"tid": entry.get("tid"), "ok": False,
                                 "message": f"该任务由 {PANEL_LABEL[entry['panel']]} 提交，请先切回再改名"})
                    continue
                if not tid and entry.get("state") == "done" and not force:
                    continue
                try:
                    entry["renamed"] = await self.organize(entry, alist)
                    entry["state"] = "done"
                    entry.pop("message", None)
                    self.jobs.update_by_tid(str(entry.get("tid") or ""), "done", entry=entry)
                    done.append({"tid": entry.get("tid"), "ok": True, "renamed": entry["renamed"]})
                except Exception as exc:  # noqa: BLE001
                    entry["state"] = "rename_failed"
                    entry["message"] = str(exc).strip() or type(exc).__name__
                    self.jobs.update_by_tid(
                        str(entry.get("tid") or ""), "rename_failed", entry=entry,
                        error=entry["message"],
                    )
                    done.append({"tid": entry.get("tid"), "ok": False, "message": entry["message"]})
        await self.kv.set("pending", pending)
        await self.kv.set("history", history[-200:])
        return {"ok": all(d["ok"] for d in done) if done else False, "results": done}

    async def drop_task(self, tid: str) -> dict[str, Any]:
        """取消云下载任务并从队列里移除（失败/卡住时可以重来）。"""
        try:
            alist = await self.active()
            await alist.cancel_task(tid)
        except Exception as exc:  # noqa: BLE001
            self.log.debug("取消 115 任务失败（可能已结束）：%s", exc)
        pending = await self.kv.get("pending") or []
        keep = [p for p in pending if p.get("tid") != tid]
        removed = len(pending) - len(keep)
        await self.kv.set("pending", keep)
        history = await self.kv.get("history") or []
        history = [h for h in history if h.get("tid") != tid]
        await self.kv.set("history", history)
        self.jobs.delete_by_tid(tid)
        return {"ok": removed > 0, "removed": removed}

    async def retry_task(self, tid: str) -> dict[str, Any]:
        """重试失败任务：改名失败 → 重跑改名；失败/取消/未知 → 用原链接重新提交这一集。"""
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
            res = await self.reorganize(tid)
            row = (res.get("results") or [{}])[0]
            if row.get("ok"):
                return {"ok": True, "action": "rename", "tid": tid, "message": "已重新改名"}
            raise ServiceError(row.get("message") or "改名仍失败")
        if not old_in_history:
            raise ServiceError("任务还在进行中，无需重试")
        key = old.get("key") or self._key(old.get("title") or "")
        for bucket in (pending, history):
            for e in bucket:
                if e is old:
                    continue
                if (e.get("key") or "") == key and (e.get("state") == "done" or e in pending):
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
        if not res.get("ok"):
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

    async def _transferred_keys(self) -> set[str]:
        keys = set()
        for row in (await self.kv.get("history") or []) + (await self.kv.get("pending") or []):
            if row.get("key"):
                keys.add(row["key"])
        return keys

    # ---------------------------------------------------------------- 轮询
    async def poll_once(self) -> None:
        health = await self.cookie_health()
        if health.get("ok") is False:
            self.log.debug("115 CK 已失效，跳过本轮转存轮询（队列已暂停）")
            return
        pending = await self.kv.get("pending") or []
        if not pending:
            return
        alist = await self.active()
        active = await self.active_name()
        history = await self.kv.get("history") or []
        keep: list[dict[str, Any]] = []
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
                self.jobs.update_by_tid(
                    str(tid or ""), entry["state"], entry=entry,
                    error=str(entry.get("message") or ""),
                )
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
                self.jobs.update_by_tid(
                    str(tid or ""), state, entry=entry, error=str(entry.get("message") or state),
                )
                self._notify_bg(
                    "transfer_failed",
                    series=entry.get("series") or "",
                    episode=entry.get("episode"),
                    title=entry.get("title") or "",
                    message=entry.get("message") or state,
                )
            else:
                self.jobs.update_by_tid(str(tid or ""), state if state in ("running", "organizing", "submitted") else "submitted")
                keep.append(entry)
        await self.kv.set("pending", keep)
        await self.kv.set("history", history[-200:])

    async def organize(self, entry: dict[str, Any], alist: PanClient) -> list[str]:
        """任务完成后在 115 上把文件改成规范名（直接改名，不复制）。"""
        folder = entry["folder"]
        renamed: list[str] = []
        if not self.config.auto_rename:
            return renamed
        entry_info = naming.parse_release(entry.get("title") or "")
        entry_ep = entry_info.episode
        async for rel_dir, files in self._walk(alist, folder):
            video_targets: list[tuple[int | None, str, str]] = []
            video_renames: list[tuple[str, str]] = []
            all_video_eps: set[int | None] = set()
            for name in files:
                if not naming.is_video(name):
                    continue
                # 已经是规范名（含 SxxEyy）就别再动，避免和其他任务的成果打架
                canonical = bool(re.search(r"S\d{2}E\d{2}(?:-E\d{2})?", name)) and " - " in name
                info = naming.parse_release(name)
                if canonical:
                    target = name
                else:
                    if info.episode is None:
                        # 文件名里没集数时（例如被上一轮改懵了），回退用任务标题里的集数
                        info.episode = entry_info.episode
                        info.episode_end = entry_info.episode_end
                        if info.season is None:
                            info.season = entry_info.season
                    info.group = info.group or self._group_from(entry["title"])
                    if entry_ep and info.episode and info.episode != entry_ep:
                        all_video_eps.add(info.episode)
                        continue  # 同一目录里别的集，不属于这次任务
                    target = naming.build_episode_name(entry["series"], info, entry.get("season"))
                    if target != name:
                        video_renames.append((name, target))
                all_video_eps.add(info.episode)
                video_targets.append((info.episode, target, info.resolution))

            existing = {str(f).lower() for f in files}
            for old, new in video_renames:
                await alist.fs_rename(f"{rel_dir}/{old}".replace("//", "/"), new)
                renamed.append(new)
                existing.discard(old.lower())
                existing.add(new.lower())

            subtitles = [f for f in files if naming.is_subtitle(f)]
            if not subtitles or not video_targets:
                continue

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
                return cands[0]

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

            for stem, rows in plans.items():
                logicals = sorted({r[2] for r in rows})
                single = len(logicals) == 1
                tags: dict[str, str] = {}
                if not single:
                    used: set[str] = set()
                    for logical in logicals:
                        sample = next(r[0][: -len(r[1])] for r in rows if r[2] == logical)
                        base = naming.subtitle_lang_tag(sample) or "sub"
                        tag, n = base, 2
                        while tag.lower() in used:
                            tag = f"{base}-{n}"
                            n += 1
                        used.add(tag.lower())
                        tags[logical] = tag
                for name, ext, logical in rows:
                    target = f"{stem}{ext}" if single else f"{stem}.{tags[logical]}{ext}"
                    if target == name:
                        continue
                    if target.lower() in existing and target.lower() != name.lower():
                        self.log.warning("字幕目标已存在，跳过改名：%s -> %s", name, target)
                        continue
                    try:
                        await alist.fs_rename(f"{rel_dir}/{name}".replace("//", "/"), target)
                    except Exception as exc:  # noqa: BLE001
                        self.log.warning("字幕改名失败：%s（%s）", name, exc)
                        continue
                    renamed.append(target)
                    existing.discard(name.lower())
                    existing.add(target.lower())
        try:
            renamed.extend(await self._flatten(entry))
        except Exception as exc:  # noqa: BLE001
            self.log.warning("扁平化目录失败：%s", exc)
        renamed = list(dict.fromkeys(renamed))  # 去重：同一文件可能被改名+扁平化各命中一次
        return renamed

    async def _flatten(self, entry: dict[str, Any]) -> list[str]:
        """115 会把单文件种子下到一个「种子名.mp4」外壳目录里。

        这里用 115 自己的 files/move 把文件搬到剧目录（服务端移动，不复制不重传），
        再删掉空壳；如果目标位置已有同名文件，直接删掉外壳里的重复件。
        """
        cookie = await self.cookie()
        if not cookie:
            return []
        pan = Pan115(cookie)
        parts = split_root(await self.kv.get("root_input") or self.config.root_path)
        parts.append(entry["series"])
        root = await pan.ensure_path(parts)
        cid = root["cid"]
        moved: list[str] = []
        items = await pan.list_dir(cid)
        files_at_root = {str(it.get("n")) for it in items if it.get("fid")}
        for item in items:
            if item.get("fid"):
                continue
            name = str(item.get("n") or "")
            lower = name.lower()
            if not (lower.endswith(VIDEO_EXTS) or re.fullmatch(r"[0-9a-fA-F]{40}", name)):
                continue
            wrapper_cid = str(item.get("cid") or "")
            if not wrapper_cid:
                continue
            inner = await pan.list_dir(wrapper_cid)
            if any(not x.get("fid") for x in inner):
                continue  # 里面还有目录，说明是真目录，别动
            to_move: list[str] = []
            to_delete: list[str] = []
            for child in inner:
                fid = str(child.get("fid") or "")
                if not fid:
                    continue
                child_name = str(child.get("n") or "")
                if child_name in files_at_root:
                    to_delete.append(fid)      # 顶层已有同名文件，删重复
                else:
                    to_move.append(fid)
                    files_at_root.add(child_name)
            if to_move:
                await pan.move_items(to_move, cid)
                moved.extend(
                    str(x.get("n")) for x in inner if str(x.get("fid")) in to_move
                )
            if to_delete:
                await pan.delete_items(to_delete)
            try:
                await pan.delete_items([wrapper_cid])
            except ServiceError as exc:
                self.log.debug("删除空壳目录失败：%s", exc)
        return moved

    @staticmethod
    def _group_from(title: str) -> str:
        info = naming.parse_release(title)
        return info.group

    async def _walk(self, alist: PanClient, folder: str, depth: int = 0):
        yield folder, [row.get("name", "") for row in await alist.fs_list(folder) if not row.get("is_dir")]
        if depth >= 2:
            return
        for row in await alist.fs_list(folder):
            if row.get("is_dir"):
                async for item in self._walk(alist, f"{folder}/{row['name']}", depth + 1):
                    yield item

    # ---------------------------------------------------------------- 后台任务
    async def _loop(self) -> None:
        await asyncio.sleep(15 + random.uniform(0, 5))
        last_subs = time.time() - SUB_CHECK_SECONDS + 60
        last_probe = 0.0
        last_seasons = time.time() - SEASON_CHECK_GAP + 300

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
            await asyncio.sleep(20 + random.uniform(0, 5))

    async def start(self) -> None:
        saved_root = await self.kv.get("root_input")
        if saved_root:
            self._root_text = saved_root
        try:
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
