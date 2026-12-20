"""业务 REST 路由：挂载在 /api/v1/anime115（旧前缀 /api/v1/plugins/anime115 作兼容别名），
整组要求有效登录会话（由 server.py 的 include_router dependencies 统一施加）。"""

from __future__ import annotations

import hashlib
import os
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from .clients import ServiceError
from .refill import RecheckRequired, RefillRequest, RefillService, RefillSubmit
from . import feedback, maintenance
from .. import observability


def describe(exc: Exception) -> str:
    text = str(exc).strip()
    return text or f"{type(exc).__name__}"


class PosterCacheLimitBody(BaseModel):
    limit_mb: Any = Field(description="缓存上限 MB；0 表示不限制，其余 64-20480")


class PosterCacheCleanupBody(BaseModel):
    mode: str = Field(default="lru", description="lru 按上限清理到 80%，all 清空缓存")


class CookieBody(BaseModel):
    cookie: str = Field(description="115 浏览器 Cookie")
    root_path: str | None = Field(default=None, description="番剧根目录，可多级，如 anime")


class TransferBody(BaseModel):
    rss_url: str | None = None
    torrent_url: str | None = None
    title: str
    season: int | None = None
    limit: int | None = None
    source_title: str | None = None


class TaskRetryBody(BaseModel):
    tid: str


class SubscribeBody(BaseModel):
    rss_url: str
    title: str
    season: int | None = None
    limit: int | None = None
    poster: str | None = None
    group: str | None = None
    resolution: str | None = None
    subtitle_tags: list[str] | None = Field(default=None, max_length=8)
    subtitle_effect: str | None = None
    bgm: int | None = None


class NotifyConfigBody(BaseModel):
    enabled: bool = True
    token: str = ""
    chat_id: str = ""
    clear: bool = False
    events: list[str] | None = None
    quiet_start: str = ""
    quiet_end: str = ""


class SeasonCheckBody(BaseModel):
    push: bool = True


class SubscriptionPosterBody(BaseModel):
    id: str
    poster: str


class SubscriptionBody(BaseModel):
    id: str
    enabled: bool = True


class SubscriptionUpdateBody(BaseModel):
    id: str
    limit: int | None = None
    season: int | None = None
    enabled: bool | None = None
    group: str | None = None
    resolution: str | None = None
    subtitle_tags: list[str] | None = Field(default=None, max_length=8)
    subtitle_effect: str | None = None


class SubscriptionCheckBody(BaseModel):
    id: str | None = None


class PanelBody(BaseModel):
    name: str = Field(description="alist 或 openlist（二选一，切换后另一个会被停掉）")


class HintBody(BaseModel):
    enabled: bool = Field(description="false = 以后不再提醒切换面板导致的暂停")


class ScopeBody(BaseModel):
    bgm: int


class RuleBody(BaseModel):
    id: str | None = None
    name: str
    enabled: bool = True
    priority: int | None = None
    airing_only: bool = False
    groups: list[str] = Field(default_factory=list)
    resolutions: list[str] = Field(default_factory=list)
    subtitles: list[str] = Field(default_factory=list)
    subtitle_tags: list[str] = Field(default_factory=list)
    subtitle_effect: str = ""
    include: list[str] = Field(default_factory=list)
    exclude: list[str] = Field(default_factory=list)
    limit_mode: str = "new"
    recent_n: int = 1
    auto_subscribe: bool = True


class RuleIdBody(BaseModel):
    id: str


class ReorderBody(BaseModel):
    ids: list[str] = Field(default_factory=list)


class RuleTestBody(BaseModel):
    titles: list[str] = Field(default_factory=list, max_length=50)


class RuleImportBody(BaseModel):
    rules: list[dict[str, Any]] = Field(default_factory=list)
    replace: bool = False


class BackupImportBody(BaseModel):
    data: dict[str, Any] = Field(default_factory=dict)
    apply: bool = False


class SuggestBody(BaseModel):
    bgm: int


class TmdbBody(BaseModel):
    key: str


class UpdatePrefsBody(BaseModel):
    auto_update: bool = False


class UpdateApplyBody(BaseModel):
    target_version: str | None = None


class FeedbackConfigBody(BaseModel):
    token: str = ""
    clear: bool = False


class FeedbackBody(BaseModel):
    category: str = "bug"
    title: str = ""
    description: str = ""
    steps: str = ""
    expected: str = ""
    contact: str = ""
    page_url: str = ""
    user_agent: str = ""
    browser_errors: list[str] = Field(default_factory=list)


def build_router(engine) -> APIRouter:
    router = APIRouter()
    refill = RefillService(engine)

    @router.post("/refill/preview")
    async def refill_preview(body: RefillRequest) -> dict[str, Any]:
        if os.environ.get("ANIME115_REFILL_ENABLED") == "0":
            raise HTTPException(status_code=409, detail="补齐功能已暂停")
        try:
            return await refill.enqueue_preview(body)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/refill/submit")
    async def refill_submit(body: RefillSubmit) -> dict[str, Any]:
        if os.environ.get("ANIME115_REFILL_ENABLED") == "0":
            raise HTTPException(status_code=409, detail="补齐功能已暂停")
        try:
            return await refill.enqueue_submit(body)
        except RecheckRequired as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/refill/jobs/{job_id}")
    async def refill_job(job_id: str) -> dict[str, Any]:
        try:
            return refill.job_status(job_id)
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get("/jobs")
    async def jobs_list(state: str = "", kind: str = "", limit: int = 20, offset: int = 0) -> dict[str, Any]:
        return refill.list_jobs(state=state, kind=kind, limit=limit, offset=offset)

    @router.get("/jobs/{job_id}")
    async def job_detail(job_id: str) -> dict[str, Any]:
        try:
            return refill.job_status(job_id)
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/jobs/{job_id}/cancel")
    async def job_cancel(job_id: str) -> dict[str, Any]:
        try:
            return await refill.cancel_job(job_id)
        except ServiceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.post("/jobs/{job_id}/retry")
    async def job_retry(job_id: str) -> dict[str, Any]:
        try:
            return await refill.retry_job(job_id)
        except ServiceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc

    @router.get("/status")
    async def status() -> dict[str, Any]:
        return await engine.status()

    @router.get("/observability")
    async def observability_status() -> dict[str, Any]:
        return await observability.snapshot(engine)

    @router.post("/cookie")
    async def save_cookie(body: CookieBody) -> dict[str, Any]:
        try:
            return await engine.provision(body.cookie, body.root_path)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"配置失败：{describe(exc)}") from exc

    @router.post("/cookie/clear")
    async def clear_cookie() -> dict[str, Any]:
        try:
            return await engine.clear_cookie()
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"清除失败：{describe(exc)}") from exc

    @router.post("/panel")
    async def switch_panel(body: PanelBody) -> dict[str, Any]:
        name = body.name.strip().lower()
        if name not in ("alist", "openlist"):
            raise HTTPException(status_code=400, detail="面板只能是 alist 或 openlist")
        try:
            await engine.set_panel(name)
            engine.panel_cache = name
            return {"ok": True, "panel": name,
                    "message": f"已切换到 {'AList' if name == 'alist' else 'OpenList'}，另一个已停用"}
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"切换失败：{describe(exc)}") from exc

    @router.post("/hint")
    async def set_hint(body: HintBody) -> dict[str, Any]:
        await engine.kv.set("pause_hint", bool(body.enabled))
        return {"ok": True, "enabled": bool(body.enabled)}

    @router.post("/reprovision")
    async def reprovision() -> dict[str, Any]:
        try:
            return await engine.reprovision()
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"配置失败：{describe(exc)}") from exc

    @router.post("/reorganize")
    async def reorganize(tid: str | None = None, force: bool = False) -> dict[str, Any]:
        try:
            return await engine.reorganize(tid, force)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=describe(exc)) from exc

    @router.post("/queue/drop")
    async def queue_drop(tid: str) -> dict[str, Any]:
        return await engine.drop_task(tid)

    @router.get("/browse")
    async def browse(cid: str = "0") -> dict[str, Any]:
        try:
            return await engine.browse(cid)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/transfer")
    async def transfer(body: TransferBody) -> dict[str, Any]:
        """旧同步接口：保持原返回结构，兼容已加载旧页面的缓存客户端。"""
        try:
            return await engine.submit(
                rss_url=body.rss_url,
                torrent_url=body.torrent_url,
                title=body.title,
                season=body.season,
                limit=body.limit,
                source_title=body.source_title,
            )
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"转存失败：{describe(exc)}") from exc

    @router.post("/transfer/async")
    async def transfer_async(body: TransferBody) -> dict[str, Any]:
        """新前端使用的后台转存入口：立即返回后台 job。"""
        try:
            payload = body.model_dump()
            if not (payload.get("rss_url") or payload.get("torrent_url")):
                raise ServiceError("缺少 RSS 或 torrent 地址")
            return await refill.enqueue_action("transfer", payload)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/rss/analysis")
    async def rss_analysis(body: dict[str, Any]) -> dict[str, Any]:
        url = str(body.get("url") or "").strip()
        if not url:
            raise HTTPException(status_code=400, detail="缺少 RSS 地址")
        try:
            return await engine.analyze_rss(url)
        except ServiceError as exc:
            msg = describe(exc)
            status = 504 if "超时" in msg else 400
            raise HTTPException(status_code=status, detail=msg) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"解析 RSS 失败：{type(exc).__name__}") from exc

    @router.get("/subscriptions")
    async def subscriptions() -> dict[str, Any]:
        return {"items": await engine.subscriptions()}

    @router.post("/subscribe")
    async def subscribe(body: SubscribeBody) -> dict[str, Any]:
        """旧同步接口：保持原返回结构，兼容已加载旧页面的缓存客户端。"""
        try:
            return await engine.subscribe(
                rss_url=body.rss_url,
                title=body.title,
                season=body.season,
                limit=body.limit,
                poster=body.poster,
                group=body.group,
                resolution=body.resolution,
                bgm=body.bgm,
                subtitle_tags=body.subtitle_tags,
                subtitle_effect=body.subtitle_effect,
            )
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"订阅失败：{describe(exc)}") from exc

    @router.post("/subscribe/async")
    async def subscribe_async(body: SubscribeBody) -> dict[str, Any]:
        """新前端使用的后台订阅入口。"""
        try:
            return await refill.enqueue_action("subscribe", body.model_dump())
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/subscriptions/toggle")
    async def subscriptions_toggle(body: SubscriptionBody) -> dict[str, Any]:
        try:
            return await engine.toggle_subscription(body.id, body.enabled)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/subscriptions/remove")
    async def subscriptions_remove(body: SubscriptionBody) -> dict[str, Any]:
        return await engine.remove_subscription(body.id)

    @router.get("/subscriptions/{sid}/episodes")
    async def subscriptions_episodes(sid: str) -> dict[str, Any]:
        try:
            return await engine.subscription_episodes(sid)
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/subscriptions/update")
    async def subscriptions_update(body: SubscriptionUpdateBody) -> dict[str, Any]:
        try:
            return await engine.update_subscription(
                body.id,
                limit=body.limit,
                season=body.season,
                enabled=body.enabled,
                group=body.group,
                resolution=body.resolution,
                subtitle_tags=body.subtitle_tags,
                subtitle_effect=body.subtitle_effect,
            )
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/subscriptions/check")
    async def subscriptions_check(body: SubscriptionCheckBody) -> dict[str, Any]:
        """旧同步接口：返回原有 CheckResult。"""
        try:
            return await engine.check_subscription(body.id)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/subscriptions/check/async")
    async def subscriptions_check_async(body: SubscriptionCheckBody) -> dict[str, Any]:
        """新前端使用的后台检查入口。"""
        try:
            payload = {"id": body.id} if body.id else {}
            return await refill.enqueue_action("subscription_check", payload)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/tmdb")
    async def tmdb_status() -> dict[str, Any]:
        return await engine.tmdb_status()

    @router.post("/tmdb")
    async def tmdb_set(body: TmdbBody) -> dict[str, Any]:
        try:
            return await engine.set_tmdb_key(body.key)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(status_code=500, detail=f"保存失败：{describe(exc)}") from exc

    @router.get("/tmdb/prefs")
    async def tmdb_prefs_get() -> dict[str, Any]:
        return {"ok": True, "prefs": engine._tmdb_prefs()}

    @router.post("/tmdb/prefs")
    async def tmdb_prefs_set(body: dict[str, Any]) -> dict[str, Any]:
        try:
            return await engine.set_tmdb_prefs(body.get("poster_lang"), body.get("backdrop_lang"))
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/covers/prefs")
    async def covers_prefs_get() -> dict[str, Any]:
        return {"ok": True, "prefs": engine.cover_prefs()}

    @router.post("/covers/ranks")
    async def covers_ranks_set(body: dict[str, Any]) -> dict[str, Any]:
        try:
            return await engine.set_cover_ranks(body.get("ranks"))
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/covers/selection")
    async def covers_selection_set(body: dict[str, Any]) -> dict[str, Any]:
        try:
            return await engine.set_cover_selection(body.get("selection"))
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/covers/collection-source")
    async def covers_collection_source(body: dict[str, Any]) -> dict[str, Any]:
        try:
            return await engine.set_collection_cover_source(body.get("use_tmdb"))
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/covers/search")
    async def covers_search(q: str) -> dict[str, Any]:
        try:
            return await engine.cover_search(q)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/covers/candidates/{bgm}")
    async def covers_candidates(bgm: int) -> dict[str, Any]:
        try:
            return await engine.cover_candidates(bgm)
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/covers/override")
    async def covers_override(body: dict[str, Any]) -> dict[str, Any]:
        try:
            return await engine.set_cover_override(
                body.get("bgm"), poster=body.get("poster"), backdrop=body.get("backdrop")
            )
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/covers/schemes/save")
    async def covers_scheme_save(body: dict[str, Any]) -> dict[str, Any]:
        try:
            return await engine.save_cover_scheme(str(body.get("name") or ""))
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/covers/schemes/apply")
    async def covers_scheme_apply(body: dict[str, Any]) -> dict[str, Any]:
        try:
            return await engine.apply_cover_scheme(str(body.get("name") or ""))
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/covers/schemes/delete")
    async def covers_scheme_delete(body: dict[str, Any]) -> dict[str, Any]:
        try:
            return await engine.delete_cover_scheme(str(body.get("name") or ""))
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/covers/reset")
    async def covers_reset() -> dict[str, Any]:
        return await engine.reset_cover_prefs()

    @router.get("/collector")
    async def collector() -> dict[str, Any]:
        return await engine.collector_status()

    @router.get("/discover")
    async def discover() -> dict[str, Any]:
        return await engine.discover()

    @router.get("/rules")
    async def rules() -> dict[str, Any]:
        return {"items": await engine.get_rules()}

    @router.post("/rules")
    async def save_rule(body: RuleBody) -> dict[str, Any]:
        return await engine.save_rule(body.model_dump())

    @router.post("/rules/delete")
    async def delete_rule(body: RuleIdBody) -> dict[str, Any]:
        return await engine.delete_rule(body.id)

    @router.post("/rules/reorder")
    async def reorder_rules(body: ReorderBody) -> dict[str, Any]:
        return await engine.reorder_rules(body.ids)

    @router.post("/rules/test")
    async def test_rules(body: RuleTestBody) -> dict[str, Any]:
        return await engine.rules.test_titles(body.titles)

    @router.get("/rules/export")
    async def export_rules() -> dict[str, Any]:
        return await engine.rules.export_rules()

    @router.post("/rules/import")
    async def import_rules(body: RuleImportBody) -> dict[str, Any]:
        try:
            return await engine.rules.import_rules(body.rules, replace=body.replace)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/backup/export")
    async def backup_export() -> dict[str, Any]:
        keys = ("subscriptions", "rules", "pending", "history", "ep_index",
                "root_input", "pause_hint", "poster_cache_limit_mb")
        data = {k: await engine.kv.get(k) for k in keys}
        return {"ok": True, "version": 1, "data": {k: v for k, v in data.items() if v is not None}}

    @router.post("/backup/import")
    async def backup_import(body: BackupImportBody) -> dict[str, Any]:
        allowed = {"subscriptions", "rules", "pending", "history", "ep_index",
                   "root_input", "pause_hint", "poster_cache_limit_mb"}
        data = body.data or {}
        if set(data) - allowed:
            raise HTTPException(status_code=400, detail="备份包含不支持或敏感的字段")
        if len(str(data)) > 2_000_000:
            raise HTTPException(status_code=400, detail="备份文件过大")
        if "rules" in data:
            rules = data["rules"]
            if not isinstance(rules, list) or len(rules) > 100:
                raise HTTPException(status_code=400, detail="规则数据无效")
            for raw in rules:
                if not isinstance(raw, dict):
                    raise HTTPException(status_code=400, detail="规则项无效")
                try:
                    engine._validate_rule_patterns(engine._norm_rule(raw))
                except ServiceError as exc:
                    raise HTTPException(status_code=400, detail=str(exc)) from exc
        if "subscriptions" in data and (not isinstance(data["subscriptions"], list)
                                        or len(data["subscriptions"]) > 1000):
            raise HTTPException(status_code=400, detail="订阅数据无效")
        preview = {
            "keys": sorted(data.keys()),
            "rules": len(data.get("rules") or []) if isinstance(data.get("rules"), list) else 0,
            "subscriptions": len(data.get("subscriptions") or []) if isinstance(data.get("subscriptions"), list) else 0,
        }
        if not body.apply:
            return {"ok": True, "preview": preview, "applied": False}
        snapshot = {k: await engine.kv.get(k) for k in allowed}
        await engine.kv.set("_restore_snapshot", snapshot)
        for key, value in data.items():
            await engine.kv.set(key, value)
        return {"ok": True, "preview": preview, "applied": True}

    @router.post("/subscriptions/suggest")
    async def suggest(body: SuggestBody) -> dict[str, Any]:
        return await engine.suggest(body.bgm)

    @router.get("/meta/{bgm}")
    async def meta(bgm: int) -> dict[str, Any]:
        try:
            return await engine.bgm_meta(bgm)
        except ServiceError as exc:
            if "还没准备好" in str(exc):
                # 未入库作品返回 200 pending，前端进入准备态轮询；避免浏览器控制台与诊断日志出现
                # 大量预期中的 404 报错（真正需要抓取时会由 push_scope 写入按需请求）。
                return {"bgm": bgm, "pending": True}
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.post("/scope")
    async def scope(body: ScopeBody) -> dict[str, Any]:
        try:
            return await engine.push_scope(body.bgm)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/search2")
    async def search2(q: str) -> dict[str, Any]:
        try:
            return await engine.search_bgm(q)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/releases")
    async def releases(bgm: int) -> dict[str, Any]:
        try:
            return await engine.releases(bgm)
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @router.get("/poster")
    async def poster(url: str, w: int = 780, request: Request = None) -> Response:
        try:
            data, mime = await engine.fetch_poster(url, w)
        except ServiceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        etag = '"%s"' % hashlib.sha1(data).hexdigest()
        headers = {
            "Cache-Control": "public, max-age=604800, stale-while-revalidate=86400",
            "ETag": etag,
            "X-Content-Type-Options": "nosniff",
        }
        if request is not None and request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers=headers)
        return Response(content=data, media_type=mime, headers=headers)

    @router.get("/cache/poster/status")
    async def poster_cache_status() -> dict[str, Any]:
        return await engine.poster_cache_status()

    @router.put("/cache/poster/limit")
    async def poster_cache_limit(body: PosterCacheLimitBody) -> dict[str, Any]:
        try:
            return await engine.set_poster_cache_limit(body.limit_mb)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=describe(exc)) from exc

    @router.post("/cache/poster/cleanup")
    async def poster_cache_cleanup(body: PosterCacheCleanupBody | None = None) -> dict[str, Any]:
        mode = (body.mode if body else "lru") or "lru"
        try:
            return await engine.cleanup_poster_cache(mode)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=describe(exc)) from exc

    @router.post("/subscriptions/poster")
    async def subscriptions_poster(body: SubscriptionPosterBody) -> dict[str, Any]:
        try:
            return await engine.set_subscription_poster(body.id, body.poster)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/groups/rank")
    async def groups_rank(limit: int = 120) -> dict[str, Any]:
        return await engine.group_rank(limit)

    @router.get("/notify")
    async def notify_status() -> dict[str, Any]:
        return await engine.notify_status()

    @router.post("/notify/test")
    async def notify_test() -> dict[str, Any]:
        return await engine.notify_test()

    @router.post("/notify/test-send")
    async def notify_test_send() -> dict[str, Any]:
        try:
            return await engine.notify_test_send()
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/notify/config")
    async def notify_config(body: NotifyConfigBody) -> dict[str, Any]:
        if body.clear:
            await engine.kv.set("notify_cfg", {})
        else:
            cur = await engine.kv.get("notify_cfg") or {}
            token = body.token.strip() or str(cur.get("token") or "")
            chat_id = body.chat_id.strip() or str(cur.get("chat_id") or "")
            events = body.events if body.events is not None else cur.get("events")
            await engine.kv.set(
                "notify_cfg",
                {"enabled": bool(body.enabled), "token": token, "chat_id": chat_id,
                 "events": events, "quiet_start": body.quiet_start, "quiet_end": body.quiet_end},
            )
        return await engine.notify_status()

    @router.post("/subscriptions/seasons/check")
    async def seasons_check(body: SeasonCheckBody | None = None) -> dict[str, Any]:
        return await engine.check_seasons(push=True if body is None else bool(body.push))

    @router.get("/tasks")
    async def tasks(limit: int = 300, offset: int = 0, state: str = "") -> dict[str, Any]:
        return await engine.tasks(limit=limit, offset=offset, state=state)

    @router.post("/tasks/retry")
    async def tasks_retry(body: TaskRetryBody) -> dict[str, Any]:
        try:
            return await engine.retry_task(body.tid)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=describe(exc)) from exc

    @router.get("/system/update")
    async def system_update() -> dict[str, Any]:
        return await maintenance.update_status()

    @router.post("/system/update/check")
    async def system_update_check() -> dict[str, Any]:
        try:
            return await maintenance.check_update(force=True)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/system/update/prefs")
    async def system_update_prefs(body: UpdatePrefsBody) -> dict[str, Any]:
        return await maintenance.set_update_prefs(body.auto_update)

    @router.post("/system/update/apply")
    async def system_update_apply(body: UpdateApplyBody | None = None) -> dict[str, Any]:
        try:
            return await maintenance.request_update("update", body.target_version if body else None)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/system/update/rollback")
    async def system_update_rollback() -> dict[str, Any]:
        try:
            return await maintenance.request_update("rollback")
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.post("/feedback")
    async def feedback_create(body: FeedbackBody) -> dict[str, Any]:
        return await feedback.build_feedback(engine, body.model_dump())

    @router.post("/feedback/submit")
    async def feedback_submit(body: FeedbackBody) -> dict[str, Any]:
        return await feedback.submit_feedback(engine, body.model_dump())

    @router.get("/feedback/config")
    async def feedback_config() -> dict[str, Any]:
        return await feedback.feedback_config(engine)

    @router.post("/feedback/config")
    async def feedback_config_save(body: FeedbackConfigBody) -> dict[str, Any]:
        try:
            return await feedback.set_feedback_config(engine, body.token, body.clear)
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=describe(exc)) from exc

    @router.get("/feedback/reports")
    async def feedback_reports() -> dict[str, Any]:
        return {"items": feedback.list_reports(15)}

    @router.get("/feedback/reports/{report_id}")
    async def feedback_report(report_id: str) -> dict[str, Any]:
        data = feedback.get_report(report_id)
        if data is None:
            raise HTTPException(status_code=404, detail="诊断报告不存在")
        return data

    @router.post("/poll")
    async def poll() -> dict[str, Any]:
        try:
            await engine.poll_once()
            return {"ok": True}
        except ServiceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    return router
