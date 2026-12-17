"""内置更新状态、GitHub 版本检查与宿主机更新助手请求队列。"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

from .. import __version__ as APP_VERSION
from .. import paths
from .clients import ServiceError

UPDATE_DIR = paths.UPDATE_DIR
REPO = os.environ.get("ANIME115_UPDATE_REPO", "yywyao/anime-115")
CHECK_TTL = 600
REQUEST_STALE = 1800


def _dir() -> Path:
    UPDATE_DIR.mkdir(parents=True, exist_ok=True)
    return UPDATE_DIR


def _read_json(name: str) -> dict[str, Any]:
    try:
        data = json.loads((UPDATE_DIR / name).read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(name: str, payload: dict[str, Any]) -> None:
    _dir()
    target = UPDATE_DIR / name
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
    try:
        os.chmod(tmp, 0o644)
    except OSError:
        pass
    os.replace(tmp, target)


def parse_version(value: Any) -> tuple[int, int, int] | None:
    text = str(value or "").strip().lstrip("vV")
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$", text)
    if not m:
        return None
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def _clean_notes(text: Any) -> str:
    raw = str(text or "").strip()
    return raw[:4000]


async def _github_json(url: str) -> Any:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "anime115-updater/1.0",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(6.0), follow_redirects=True) as client:
        resp = await client.get(url, headers=headers)
    if resp.status_code >= 400:
        raise ServiceError(f"GitHub 返回 HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError as exc:
        raise ServiceError("GitHub 返回了无法解析的数据") from exc


async def _fetch_latest_release() -> dict[str, Any]:
    api = f"https://api.github.com/repos/{REPO}"
    try:
        data = await _github_json(f"{api}/releases/latest")
        if isinstance(data, dict) and parse_version(data.get("tag_name")):
            return {
                "latest": str(data.get("tag_name") or "").strip().lstrip("vV"),
                "release_name": str(data.get("name") or data.get("tag_name") or ""),
                "release_notes": _clean_notes(data.get("body")),
                "release_url": str(data.get("html_url") or f"https://github.com/{REPO}/releases"),
                "published_at": str(data.get("published_at") or ""),
            }
    except ServiceError:
        pass

    # 没有 Release 时回退 tags
    tags = await _github_json(f"{api}/tags?per_page=40")
    versions: list[tuple[tuple[int, int, int], str]] = []
    if isinstance(tags, list):
        for row in tags:
            name = str((row or {}).get("name") or "") if isinstance(row, dict) else ""
            ver = parse_version(name)
            if ver:
                versions.append((ver, name))
    if not versions:
        raise ServiceError("没有找到有效的版本标签")
    versions.sort(reverse=True)
    _, tag = versions[0]
    return {
        "latest": tag.lstrip("vV"),
        "release_name": tag,
        "release_notes": "",
        "release_url": f"https://github.com/{REPO}/releases/tag/{tag}",
        "published_at": "",
    }


async def update_status() -> dict[str, Any]:
    prefs = _read_json("prefs.json")
    check = _read_json("check.json")
    result = _read_json("status.json")
    helper = _read_json("helper.json")
    request = _read_json("request.json")
    current = APP_VERSION
    latest = str(check.get("latest") or "")
    cur_v = parse_version(current)
    lat_v = parse_version(latest) if latest else None
    has_update = bool(cur_v and lat_v and lat_v > cur_v)
    req_id = str(request.get("id") or "")
    result_id = str(result.get("request_id") or "")
    pending = bool(req_id and req_id != result_id)
    state = str(result.get("state") or "idle")
    if pending and state not in ("running", "updating", "rolling_back"):
        state = "pending"
    busy = pending or state in ("pending", "running", "updating", "rolling_back")
    message = str(result.get("message") or "")
    if pending and state == "pending":
        message = "已提交，等待宿主机更新助手执行"
    action = str(request.get("action") or "") if pending else str(result.get("action") or request.get("action") or "")
    return {
        "ok": True,
        "current": current,
        "latest": latest or None,
        "has_update": has_update,
        "release_name": str(check.get("release_name") or ""),
        "release_notes": str(check.get("release_notes") or ""),
        "release_url": str(check.get("release_url") or f"https://github.com/{REPO}/releases"),
        "published_at": str(check.get("published_at") or ""),
        "checked_at": int(check.get("checked_at") or 0),
        "auto_update": bool(prefs.get("auto_update", False)),
        "helper_installed": bool(helper.get("installed")),
        "helper_updated_at": int(helper.get("updated_at") or 0),
        "state": state,
        "busy": busy,
        "action": action,
        "message": message,
        "error": str(result.get("error") or ""),
        "request_id": req_id or result_id,
        "target_version": str(request.get("target_version") or result.get("target_version") or ""),
        "previous_version": str(result.get("previous_version") or helper.get("previous_version") or ""),
        "current_version_on_disk": str(result.get("current_version") or helper.get("current_version") or ""),
        "started_at": int(result.get("started_at") or 0),
        "finished_at": int(result.get("finished_at") or 0),
        "log_tail": str(result.get("log_tail") or "")[:2000],
        "repo": REPO,
    }


async def check_update(force: bool = False) -> dict[str, Any]:
    check = _read_json("check.json")
    now = time.time()
    if not force and now - float(check.get("checked_at") or 0) < CHECK_TTL:
        return await update_status()
    try:
        latest = await _fetch_latest_release()
    except ServiceError as exc:
        raise ServiceError(f"检查更新失败：{exc}") from exc
    except httpx.HTTPError as exc:
        raise ServiceError("检查更新失败：无法连接 GitHub") from exc
    merged = {"checked_at": int(now), **latest}
    _write_json("check.json", merged)
    return await update_status()


async def set_update_prefs(auto_update: bool) -> dict[str, Any]:
    prefs = _read_json("prefs.json")
    prefs["auto_update"] = bool(auto_update)
    prefs["updated_at"] = int(time.time())
    _write_json("prefs.json", prefs)
    return await update_status()


async def request_update(action: str, target_version: str | None = None) -> dict[str, Any]:
    if action not in ("update", "rollback"):
        raise ServiceError("不支持的更新操作")
    helper = _read_json("helper.json")
    if not helper.get("installed"):
        raise ServiceError("未检测到宿主机更新助手，请按文档安装 deploy/update-helper 后再试")
    current = await update_status()
    if current.get("busy"):
        raise ServiceError("已有更新任务正在进行，请等待完成")
    req_path = UPDATE_DIR / "request.json"
    if req_path.exists():
        try:
            if time.time() - req_path.stat().st_mtime < REQUEST_STALE:
                raise ServiceError("已有更新请求等待宿主机助手处理")
        except OSError:
            pass
    target = (target_version or "").strip().lstrip("vV")
    if action == "update":
        if not target:
            target = str(current.get("latest") or "")
        if not parse_version(target):
            raise ServiceError("目标版本无效")
        if not current.get("has_update") and target == current.get("current"):
            raise ServiceError("当前已是最新版本")
    else:
        target = ""
        if not current.get("previous_version"):
            raise ServiceError("没有可回退的上一版本")
    payload = {
        "id": uuid.uuid4().hex,
        "action": action,
        "target_version": target,
        "created_at": int(time.time()),
    }
    _write_json("request.json", payload)
    return await update_status()