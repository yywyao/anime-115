"""手动补齐。只读预览，确认时重新核对目录、任务和可用的片源。"""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import time
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from . import naming
from .clients import ServiceError
from .textmatch import sanitize

MAX_EPISODES = 5000
MAX_BATCH = 30
PREVIEW_TTL = 300
EXTRA = re.compile(r"(?i)(?:^|[\s._\[-])(?:SP|OVA|OAD|NCOP|NCED|PV|OP|ED|sample)(?:\d|\b)")
# 现有解析器会把 5.5 解析成 5 或跨季合辑解析成第一集。补齐不能据此认定已覆盖。
AMBIGUOUS = re.compile(
    r"(?i)(?:(?:EP?|第\s*|\s-\s*|[\[【]|^)\d+\.\d+(?:[话話集]|v\d+)?(?=$|[\s\]】)])|"
    r"S\d{1,2}E\d+\s*[-~–—+]\s*S\d{1,2}E|\d+\s*\+\s*(?:EP?)?\d+)"
)
OTHER_VIDEO_EXT = {".m4v", ".wmv", ".mpg", ".mpeg", ".vob", ".mts", ".3gp", ".rm", ".ogv"}


class RefillRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    bgm: int = Field(gt=0)
    season: int = Field(ge=1, le=99)
    group: str = Field(default="", max_length=200)
    resolution: str = Field(default="", max_length=60)
    subtitle: str = Field(default="", max_length=60)


class RefillSubmit(RefillRequest):
    token: str = Field(min_length=1, max_length=128)
    ids: list[str] = Field(min_length=1, max_length=MAX_BATCH)


class RecheckRequired(ServiceError):
    """预览失效，尚未提交任何任务。"""


def _digest(data: Any) -> str:
    return hashlib.sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _number(value: Any) -> int | None:
    if len(str(value)) <= 5 and str(value).isdecimal() and 1 <= int(value) <= MAX_EPISODES:
        return int(value)
    return None


def _episodes(start: Any, end: Any = None) -> set[int]:
    first = _number(start)
    last = _number(end) if end is not None else first
    if not first or not last or last < first or last - first > 500:
        return set()
    return set(range(first, last + 1))


def _file_span(name: str) -> tuple[int | None, set[int]]:
    # 兼容 S02E03、[03]、第3集以及季目录里的裸集号。
    stem = PurePosixPath(name).stem
    if EXTRA.search(stem) or AMBIGUOUS.search(stem):
        return None, set()
    info = naming.parse_release(name)
    m = re.fullmatch(r"(?i)(?:EP?)?(\d{1,4})(?:[-~]E?(\d{1,4}))?", stem.strip("[]【】"))
    if m:
        return None, _episodes(*m.groups())
    if not info.episode:
        m = re.search(r"(?i)(?:^|[\s._\[-])EP?(\d{1,4})(?:[-~]E?(\d{1,4}))?(?!\d)", stem)
        if m:
            return info.season, _episodes(*m.groups())
    return info.season, _episodes(info.episode, info.episode_end)


@dataclass
class Inventory:
    folder: str
    season: int
    present: set[int] = field(default_factory=set)
    pending: set[int] = field(default_factory=set)
    done: set[int] = field(default_factory=set)
    prior: dict[int, set[str]] = field(default_factory=dict)
    unknown: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    # 无法判断具体集号则不能排除任何一集。只知道集号时，仅阻止这些集。
    blocked: set[int] = field(default_factory=set)
    incomplete: bool = False

    def uncertain(self, reason: str, episodes: set[int] | None = None) -> None:
        if len(self.unknown) < 30:
            self.unknown.append(reason)
        if episodes:
            self.blocked.update(episodes)
        else:
            self.incomplete = True

    def record_task(self, task: dict, *, completed: bool) -> None:
        title = task.get("title") or ""
        info = naming.parse_release(title)
        season = _number(task.get("season")) or info.season
        if season and season != self.season and info.season != self.season:
            return
        eps = set(task.get("refill_episodes") or []) or _episodes(
            task.get("episode") or info.episode, task.get("episode_end") or info.episode_end,
        )
        if not season or (info.season and season != info.season) or not eps:
            self.uncertain(f"任务季号或集号不明：{title}", eps)
            return
        if task.get("folder") and task["folder"] != self.folder:
            self.uncertain(f"历史任务的目标目录不同：{title}", eps)
        if task.get("state") in {"uncertain", "unknown", "rename_failed"}:
            self.uncertain(f"任务尚未核实或整理失败，请先检查任务：{title}", eps)
            return
        if completed:
            self.done.update(eps)
            for ep in eps:
                self.prior.setdefault(ep, set()).add(str(task.get("job_id") or task.get("tid") or title))
        else:
            self.pending.update(eps)


async def _scan(panel, inv: Inventory, aliases: set[str], same_season: bool) -> None:
    """只枚举配置根目录、当前作品和受限的下级目录。读取不全绝不按空目录处理。"""
    root, series = inv.folder.rsplit("/", 1)
    entries = await panel.fs_list(root, refresh=True)
    matches = [r for r in entries if sanitize(r["name"]).casefold() in aliases]
    if not matches:
        inv.warnings.append("尚无该作品目录。确认后将使用上方目标目录。")
        return
    if len(matches) != 1 or matches[0].get("is_dir") is not True or matches[0]["name"] != series:
        inv.uncertain("目录名称或归属不唯一，请先核对作品目录")
        return
    queue = [(inv.folder, None, 0)]
    unseasoned = []
    other_season = not same_season
    visited = 0
    while queue:
        path, season, depth = queue.pop()
        visited += 1
        if visited > 40:
            inv.uncertain("子目录过多，未能全部核对")
            return
        for row in await panel.fs_list(path, refresh=True):
            name = row["name"]
            if name in ("", ".", "..") or "/" in name or "\\" in name or type(row.get("is_dir")) is not bool:
                inv.uncertain("目录项无效，未能全部核对")
                return
            if row["is_dir"]:
                child_season = naming.season_from_title(name)
                if season is not None and child_season is not None and season != child_season:
                    inv.uncertain(f"上下级目录的季号不一致：{name}")
                    continue
                if child_season is not None and child_season != inv.season:
                    other_season = True
                    continue
                if depth >= 2:
                    inv.uncertain(f"未核对更深层目录：{name}")
                    continue
                queue.append((f"{path}/{name}", child_season or season, depth + 1))
                continue
            file = PurePosixPath(name)
            if not naming.is_video(name) and file.suffix.lower() not in OTHER_VIDEO_EXT:
                continue
            if EXTRA.search(file.stem):
                continue
            file_season, eps = _file_span(name)
            if season is not None and file_season is not None and season != file_season:
                inv.uncertain(f"目录和文件季号不符：{name}", eps)
            elif file_season == 0:
                continue
            elif (file_season or season) and (file_season or season) != inv.season:
                other_season = True
            elif not eps or row.get("size") in (0, "0"):
                inv.uncertain(f"无法核对视频：{name}", eps)
            elif not (file_season or season):
                unseasoned.append((name, eps))
            else:
                inv.present.update(eps)
    for name, eps in unseasoned:
        if other_season:
            inv.uncertain(f"季号不明：{name}", eps)
        else:
            inv.present.update(eps)


def _candidates(rows: list, req: RefillRequest, inv: Inventory, fallback: int | None) -> list[tuple]:
    candidates = []
    ignored = 0
    for row in rows:
        group = str(row.get("group") or "").strip()
        res = str(row.get("resolution") or "").strip()
        subs = {s.strip().upper() for s in re.split(r"[,/|]", row.get("subtitle") or "")}
        if ((req.group and req.group != group) or (req.resolution and req.resolution != res)
                or (req.subtitle and req.subtitle.upper() not in subs)):
            continue
        title, torrent = row.get("title"), row.get("torrent")
        if not title or not torrent:
            ignored += 1
            continue
        info = naming.parse_release(title)
        seasons = {s for s in (_number(row.get("season")), info.season) if s}
        if not seasons and fallback:
            seasons.add(fallback)
        eps = _episodes(row.get("episode") or info.episode, row.get("episode_end") or info.episode_end)
        if ((seasons != {req.season}) or not eps or info.season == 0 or
                EXTRA.search(title) or AMBIGUOUS.search(title) or
                (bool(row.get("is_batch") or info.is_batch) and len(eps) < 2) or
                (info.episode and info.episode != min(eps)) or
                (info.episode_end and info.episode_end != max(eps))):
            ignored += 1
            continue
        source_id = _digest([title, torrent, group, res, sorted(subs), sorted(eps), row.get("mikan")])
        candidates.append((source_id, row, eps))
    if ignored:
        inv.warnings.append(f"已跳过 {ignored} 条其他季或无法核实范围的片源。")
    return candidates


def _assemble(inv: Inventory, req: RefillRequest, candidates: list[tuple], total: int | None,
              panel: str) -> tuple[dict, dict]:
    available = set().union(*(eps for _, _, eps in candidates))
    if total and any(ep > total for ep in available | inv.present):
        inv.warnings.append("集号超出标注总集数，仅按可核实的集号展示，不推断连续范围。")
        total = None
    if total is None:
        inv.warnings.append("总集数或完结状态尚未确认，仅列出可核对的资源。")
    scope = set(range(1, total + 1)) if total else available | inv.done
    missing = scope - inv.present - inv.pending - inv.blocked if not inv.incomplete else set()
    if inv.incomplete:
        inv.warnings.append("目录或任务尚未核对完整，已暂停提交。")
    covered: set[int] = set()
    picked: set[int] = set()
    selected_count = 0
    targets = {}
    items = []
    # 优先选择单集。全集与单集、多个版本之间不能默认重叠提交。
    for source_id, row, eps in sorted(candidates, key=lambda x: (len(x[2]), min(x[2]))):
        if (not eps & missing or eps & (inv.pending | inv.blocked) or source_id in targets):
            continue
        overlap, restore = eps & inv.present, eps & missing & inv.done
        selected = not (overlap or restore or eps & picked) and selected_count < MAX_BATCH
        if selected:
            picked.update(eps)
            selected_count += 1
        covered.update(eps)
        # 单次明确的失败可以重试，已完成后再次删除则使用新键，保留旧任务记录。
        previous = {ep: sorted(inv.prior.get(ep, ())) for ep in sorted(eps)}
        restore_key = "refill:" + _digest([req.bgm, req.season, source_id, previous])
        targets[source_id] = {
            **row, "refill": True, "restore_key": restore_key, "bgm": req.bgm,
            "refill_episodes": sorted(eps), "refill_folder": inv.folder, "refill_panel": panel,
        }
        items.append({
            "id": source_id, "title": row["title"], "episodes": sorted(eps),
            "overlap": sorted(overlap), "restore": sorted(restore), "selected": selected,
            "size": int(row.get("size") or 0), "group": row.get("group") or "",
            "resolution": row.get("resolution") or "",
        })
    if len(items) > MAX_BATCH:
        inv.warnings.append("每批最多提交 30 条。提交后请重新核对，再选择余下的资源。")
    return {
        "ok": True, "folder": inv.folder, "season": req.season, "total": total,
        "present": sorted(inv.present), "pending": sorted(inv.pending), "missing": sorted(missing),
        "unavailable": sorted(missing - covered), "unknown": inv.unknown,
        "warnings": inv.warnings, "items": items,
    }, targets


async def _build(engine, req: RefillRequest) -> tuple[dict, dict, str]:
    root = await engine.root()
    root_text = (await engine.kv.get("root_input") or engine.config.root_path or "anime").strip("/")
    cookie = await engine.cookie()
    if not cookie or (await engine.cookie_health()).get("ok") is False:
        raise ServiceError("请先在设置中检查 115 登录状态")
    if (str(root.get("path") or "").strip("/") != root_text or "\\" in root_text
            or any(part in ("", ".", "..") for part in root_text.split("/"))):
        raise ServiceError("115 根目录配置不一致，请重新核对")
    panel_name = await engine.active_name()
    meta = engine._read_meta_file(req.bgm)
    if not meta or _number_id(meta.get("bgm", req.bgm)) != req.bgm:
        raise ServiceError("番剧元数据尚未就绪，请稍后重新核对")
    releases = await engine.releases(req.bgm)
    titles = [x for x in (meta.get("name_cn"), meta.get("name"), releases.get("title")) if x]
    if not titles:
        raise ServiceError("无法确定番剧名称")
    aliases = {sanitize(x).casefold() for x in titles}
    subs = await engine.kv.get("subscriptions") or []
    linked = [s for s in subs if _number_id(s.get("bgm")) == req.bgm]
    bound = {s["series"] for s in linked if s.get("series") and _number(s.get("season")) == req.season}
    series = next(iter(bound)) if len(bound) == 1 else sanitize(releases.get("title") or titles[0])
    if not series or sanitize(series) != series or series == "Unknown":
        raise ServiceError("无法确定安全的番剧目录")
    inv = Inventory(f"/115/{root_text}/{series}", req.season)
    aliases.add(series.casefold())
    if len(bound) > 1 or any(
        s.get("bgm") and _number_id(s["bgm"]) != req.bgm and s.get("series") == series
        and _number(s.get("season")) in (None, req.season) for s in subs
    ):
        inv.uncertain("同名作品或订阅目录冲突，请先检查订阅和季号")
    seasons = {naming.season_from_title(x) for x in titles}
    seasons.update(_number(s.get("season")) for s in linked)
    seasons.update(_number(t.get("season")) for t in meta.get("tmdb") or [] if isinstance(t, dict))
    seasons.discard(None)
    if seasons and req.season not in seasons:
        inv.uncertain("作品、订阅或 TMDB 季号与所选季不一致")
    if len(seasons) > 1:
        inv.warnings.append("该作品有关联的多个季度，仅核对季号明确的文件与片源。")
    fallback = req.season if seasons == {req.season} or (not seasons and req.season == 1) else None
    candidates = _candidates(releases.get("items") or [], req, inv, fallback)
    if not inv.incomplete:
        try:
            await _scan(await engine.active(), inv, aliases, fallback is not None)
        except (ServiceError, OSError, KeyError, TypeError, ValueError):
            inv.uncertain("无法完整读取 115 目录，请检查权限或稍后再试")
    active = engine.jobs.list_active_entries() + (await engine.kv.get("pending") or [])
    done = engine.jobs.done_entries(series, req.season) + [
        t for t in await engine.kv.get("history") or [] if t.get("state") == "done"
    ]
    for tasks, completed in ((active, False), (done, True)):
        for task in tasks:
            if (task.get("series") or "").casefold() in aliases or _number_id(task.get("bgm")) == req.bgm:
                if task.get("bgm") and _number_id(task["bgm"]) != req.bgm and _number(task.get("season")) in (None, req.season):
                    inv.uncertain("同名历史任务属于其他作品，无法安全确认目录")
                    continue
                inv.record_task(task, completed=completed)
    subject = meta.get("subject") or {}
    total = None
    if len(seasons) <= 1 and engine._bgm_finished(req.bgm) is True:
        total = _number(subject.get("eps")) or _number(subject.get("total_episodes"))
    preview, targets = _assemble(inv, req, candidates, total, panel_name)
    # 绑定账号、目录、来源、集数、历史和在途状态。客户端只回传所选标识。
    fingerprint = _digest([
        req.model_dump(include=set(RefillRequest.model_fields)), panel_name, root.get("cid"),
        (await engine.cookie_info()).get("uid"), cookie, preview,
        [t["restore_key"] for t in targets.values()],
    ])
    return preview, targets, fingerprint


def _number_id(value: Any) -> int | None:
    return int(value) if str(value).isdecimal() else None


class RefillService:
    """短期一次性预览凭证（仅驻留 Web 进程）与后台补齐任务队列。"""

    def __init__(self, engine, *, max_queue: int = 32):
        self.engine = engine
        self._tokens: dict[str, tuple[float, str]] = {}
        self._max_queue = max(1, int(max_queue))
        self._worker: asyncio.Task | None = None
        self._wake: asyncio.Event | None = None
        self._inflight_previews: dict[str, str] = {}
        self._recovered = False

    def _register_preview(self, preview: dict, fingerprint: str) -> dict:
        now = time.monotonic()
        self._tokens = {k: v for k, v in self._tokens.items() if v[0] > now}
        if len(self._tokens) >= 128:
            self._tokens.pop(next(iter(self._tokens)))
        token = secrets.token_urlsafe(24)
        self._tokens[token] = (now + PREVIEW_TTL, fingerprint)
        return {**preview, "token": token}

    async def preview(self, req: RefillRequest) -> dict:
        """Synchronous helper kept for tests/internal callers; HTTP uses enqueue_preview."""
        preview, _, fingerprint = await asyncio.wait_for(_build(self.engine, req), 45)
        return self._register_preview(preview, fingerprint)

    async def submit(self, req: RefillSubmit) -> dict:
        """Synchronous helper kept for tests/internal callers; HTTP uses enqueue_submit."""
        expiry, fingerprint = self._tokens.pop(req.token, (0, ""))
        if time.monotonic() >= expiry or len(set(req.ids)) != len(req.ids):
            raise RecheckRequired("预览已过期、已提交或包含重复项，请重新核对")
        async with self.engine._transfer_lock:
            try:
                preview, targets, latest = await asyncio.wait_for(_build(self.engine, req), 45)
            except (ServiceError, TimeoutError) as exc:
                raise RecheckRequired("未能复核目录或任务，请重新预览") from exc
            if latest != fingerprint or time.monotonic() >= expiry or not set(req.ids) <= targets.keys():
                raise RecheckRequired("目录、任务或可用资源发生变化，请重新核对后再提交")
            selected = [targets[key] for key in req.ids]
            covered: set[int] = set()
            for item in selected:
                eps = set(item["refill_episodes"])
                if covered & eps:
                    raise RecheckRequired("所选资源之间存在重叠，请重新核对")
                covered.update(eps)
            return await self.engine._submit_targets(
                selected, series=preview["folder"].rsplit("/", 1)[1], season=req.season,
                locked=True, allow_retry=True,
            )

    # ------------------------------------------------------------ background queue
    def _ensure_worker(self) -> None:
        if self._worker is not None and not self._worker.done():
            return
        if not self._recovered:
            self.engine.jobs.recover_bg()
            self._recovered = True
        self._wake = asyncio.Event()
        self._worker = asyncio.create_task(self._worker_loop())

    async def _worker_loop(self) -> None:
        while True:
            try:
                job = self.engine.jobs.claim_next_bg()
                if job is None:
                    self._wake.clear()
                    if self.engine.jobs.has_queued_bg():
                        continue
                    try:
                        await asyncio.wait_for(self._wake.wait(), 30)
                    except (asyncio.TimeoutError, TimeoutError):
                        pass
                    continue
                await self._run_bg(job)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                self.engine.log.warning("后台补齐队列异常：%s", type(exc).__name__)
                await asyncio.sleep(1)

    async def enqueue_preview(self, req: RefillRequest) -> dict:
        self._ensure_worker()
        self.engine.jobs.cleanup_bg(3600)
        key = _digest(req.model_dump(mode="json"))
        for k, job_id in list(self._inflight_previews.items()):
            job = self.engine.jobs.get_bg(job_id)
            if not job or job["state"] not in ("queued", "running"):
                self._inflight_previews.pop(k, None)
        existing = self._inflight_previews.get(key)
        if existing:
            return self.job_status(existing)
        if self.engine.jobs.active_bg_count() >= self._max_queue:
            raise ServiceError("后台任务较多，请稍后再试")
        job_id = self.engine.jobs.create_bg("refill_preview", req.model_dump(mode="json"))
        self._inflight_previews[key] = job_id
        if self._wake is not None:
            self._wake.set()
        return self.job_status(job_id)

    async def enqueue_submit(self, req: RefillSubmit) -> dict:
        """Consume the one-time preview token atomically, then let the worker recheck and submit."""
        self._ensure_worker()
        self.engine.jobs.cleanup_bg(3600)
        if self.engine.jobs.active_bg_count() >= self._max_queue:
            raise ServiceError("后台任务较多，请稍后再试")
        expiry, fingerprint = self._tokens.pop(req.token, (0, ""))
        if time.monotonic() >= expiry or len(set(req.ids)) != len(req.ids):
            raise RecheckRequired("预览已过期、已提交或包含重复项，请重新核对")
        payload = req.model_dump(mode="json", exclude={"token"})
        payload["fingerprint"] = fingerprint
        payload["expires_at"] = time.time() + max(0.0, expiry - time.monotonic())
        job_id = self.engine.jobs.create_bg("refill_submit", payload)
        if self._wake is not None:
            self._wake.set()
        return self.job_status(job_id)

    def job_status(self, job_id: str) -> dict:
        job = self.engine.jobs.get_bg(job_id)
        if not job:
            raise ServiceError("后台任务不存在或已清理")
        out: dict[str, Any] = {
            "ok": job["state"] == "done", "id": job["id"], "kind": job["kind"], "state": job["state"],
        }
        if job["state"] == "done":
            out["result"] = job.get("result")
        elif job["state"] in ("failed", "canceled"):
            out["error"] = job.get("error") or ("已取消" if job["state"] == "canceled" else "后台处理失败")
            out["code"] = job.get("error_kind") or ("canceled" if job["state"] == "canceled" else "internal")
        return out

    async def enqueue_action(self, kind: str, payload: dict[str, Any]) -> dict:
        """把订阅检查、首次订阅、单条转存等可能较慢的操作放入同一后台队列。"""
        self._ensure_worker()
        self.engine.jobs.cleanup_bg(3600)
        existing = self.engine.jobs.find_active_bg(kind, payload)
        if existing:
            return self.job_status(existing["id"])
        if self.engine.jobs.active_bg_count() >= self._max_queue:
            raise ServiceError("后台任务较多，请稍后再试")
        job_id = self.engine.jobs.create_bg(kind, payload)
        if self._wake is not None:
            self._wake.set()
        return self.job_status(job_id)

    def list_jobs(self, *, state: str = "", kind: str = "", limit: int = 20, offset: int = 0) -> dict:
        data = self.engine.jobs.list_bg(state=state, kind=kind, limit=limit, offset=offset)
        data["ok"] = True
        return data

    async def cancel_job(self, job_id: str) -> dict:
        job = self.engine.jobs.get_bg(job_id)
        if not job:
            raise ServiceError("后台任务不存在或已清理")
        if not self.engine.jobs.cancel_bg(job_id):
            raise ServiceError("任务已在运行或已结束，不能取消")
        return self.job_status(job_id)

    async def retry_job(self, job_id: str) -> dict:
        job = self.engine.jobs.get_bg(job_id)
        if not job:
            raise ServiceError("后台任务不存在或已清理")
        if job.get("kind") not in ("refill_preview", "subscription_check"):
            raise ServiceError("该任务不能自动重试，请重新发起")
        if not self.engine.jobs.reset_bg(job_id, ("refill_preview", "subscription_check")):
            raise ServiceError("只有失败的后台核对任务可以重试")
        self._ensure_worker()
        if self._wake is not None:
            self._wake.set()
        return self.job_status(job_id)

    async def _run_bg(self, job: dict) -> None:
        kind = job.get("kind")
        try:
            if kind == "refill_preview":
                req = RefillRequest(**job["payload"])
                preview, _, fingerprint = await asyncio.wait_for(_build(self.engine, req), 45)
                result = self._register_preview(preview, fingerprint)
            elif kind == "refill_submit":
                payload = dict(job["payload"])
                fingerprint = str(payload.pop("fingerprint", ""))
                expires_at = float(payload.pop("expires_at", 0) or 0)
                req = RefillSubmit(**payload, token="background-claimed")
                result = await self._run_submit_locked(req, fingerprint, expires_at)
            elif kind == "subscription_check":
                result = await self.engine.check_subscription(job["payload"].get("id"))
            elif kind == "subscribe":
                p = dict(job["payload"])
                result = await self.engine.subscribe(
                    rss_url=p.get("rss_url", ""), title=p.get("title", ""),
                    season=p.get("season"), limit=p.get("limit"), poster=p.get("poster"),
                    group=p.get("group"), resolution=p.get("resolution"), bgm=p.get("bgm"),
                    subtitle_tags=p.get("subtitle_tags"), subtitle_effect=p.get("subtitle_effect"),
                )
            elif kind == "transfer":
                p = dict(job["payload"])
                result = await self.engine.submit(
                    rss_url=p.get("rss_url"), torrent_url=p.get("torrent_url"),
                    title=p.get("title", ""), season=p.get("season"), limit=p.get("limit"),
                    source_title=p.get("source_title"),
                )
            else:
                raise ServiceError("未知后台任务类型")
            self.engine.jobs.finish_bg(job["id"], state="done", result=result)
        except RecheckRequired as exc:
            self.engine.jobs.finish_bg(job["id"], state="failed", error=str(exc), error_kind="recheck")
        except TimeoutError:
            self.engine.jobs.finish_bg(
                job["id"], state="failed", error="核对目录超时，请稍后再试", error_kind="timeout",
            )
        except ServiceError as exc:
            self.engine.jobs.finish_bg(job["id"], state="failed", error=str(exc), error_kind="service")
        except Exception as exc:  # noqa: BLE001
            self.engine.log.warning("后台任务失败：%s", type(exc).__name__)
            self.engine.jobs.finish_bg(
                job["id"], state="failed", error="后台处理失败，请稍后重试", error_kind="internal",
            )

    async def _run_submit_locked(self, req: RefillSubmit, fingerprint: str, expires_at: float) -> dict:
        async with self.engine._transfer_lock:
            if time.time() >= expires_at:
                raise RecheckRequired("预览已过期，请重新核对")
            try:
                preview, targets, latest = await asyncio.wait_for(_build(self.engine, req), 45)
            except (ServiceError, TimeoutError) as exc:
                raise RecheckRequired("未能复核目录或任务，请重新预览") from exc
            if latest != fingerprint or time.time() >= expires_at or not set(req.ids) <= targets.keys():
                raise RecheckRequired("目录、任务或可用资源发生变化，请重新核对后再提交")
            selected = [targets[key] for key in req.ids]
            covered: set[int] = set()
            for item in selected:
                eps = set(item["refill_episodes"])
                if covered & eps:
                    raise RecheckRequired("所选资源之间存在重叠，请重新核对")
                covered.update(eps)
            return await self.engine._submit_targets(
                selected, series=preview["folder"].rsplit("/", 1)[1], season=req.season,
                locked=True, allow_retry=True,
            )
