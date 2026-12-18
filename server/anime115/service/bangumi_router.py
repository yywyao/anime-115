"""Bangumi 业务路由：账号状态、自动化设置、收藏读写与同步。

OAuth 应用凭据（App ID / App Secret / 回调地址）改由部署侧环境变量提供，界面与接口不再读写。
挂载在 /api/v1/anime115/bangumi/*（旧前缀 /api/v1/plugins/anime115/bangumi/* 兼容别名），
整组要求有效登录会话（由 server.py 的 include_router dependencies 统一施加）。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from ..bangumi import TYPE_LABELS, BangumiError


class SettingsBody(BaseModel):
    auto_mode: str | None = None
    auto_since: str | None = None
    baseline_apply: bool | None = None
    actions: dict[str, str] | None = None


class CollectionBody(BaseModel):
    bgm: int
    type: int | None = None
    rate: int | None = None


def build_bangumi_router(svc) -> APIRouter:
    router = APIRouter()

    @router.get("/account")
    async def account() -> dict[str, Any]:
        return svc.snapshot()

    @router.post("/unbind")
    async def unbind() -> dict[str, Any]:
        svc.unbind()
        return {"ok": True, "account": svc.snapshot()}

    @router.post("/settings")
    async def settings(body: SettingsBody) -> dict[str, Any]:
        try:
            svc.update_settings(body.model_dump())
        except BangumiError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, "account": svc.snapshot()}

    @router.get("/collections")
    async def collections(type: int | None = None) -> dict[str, Any]:
        if type is not None and type not in TYPE_LABELS:
            raise HTTPException(status_code=400, detail="收藏状态只能是 1-5")
        out = svc.list_collections(type)
        out["bound"] = svc.is_bound()
        return out

    @router.get("/collections/status-map")
    async def collection_status_map() -> dict[str, Any]:
        out = svc.collection_status_map()
        out["bound"] = svc.is_bound()
        return out

    @router.get("/collections/{bgm}")
    async def collection(bgm: int) -> dict[str, Any]:
        return svc.get_collection(bgm)

    @router.post("/collections")
    async def set_collection(body: CollectionBody) -> dict[str, Any]:
        try:
            res = await svc.set_collection(body.bgm, type=body.type, rate=body.rate)
        except BangumiError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"ok": True, **res}

    @router.post("/sync")
    async def sync() -> dict[str, Any]:
        res = await svc.pull()
        if res.get("ok"):
            pushed, _total = await svc.sync_outbox()
            res["pushed_now"] = pushed
            res["account"] = svc.snapshot()
        return res

    return router