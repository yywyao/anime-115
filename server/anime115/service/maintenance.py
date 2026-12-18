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
from .. import net, paths
from .clients import ServiceError

UPDATE_DIR = paths.UPDATE_DIR
REPO = os.environ.get("ANIME115_UPDATE_REPO", "yywyao/anime-115")
API_BASE = (os.environ.get("ANIME115_GITHUB_API_BASE") or "https://api.github.com").rstrip("/")
CHECK_TTL = 600
CHECK_FAIL_RETRY = 3600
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


def _github_headers() -> dict[str, str]:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    token = (os.environ.get("ANIME115_UPDATE_TOKEN") or os.environ.get("ANIME115_GITHUB_TOKEN") or "").strip()
    if token:
        headers["Authorization"] = "Bearer " + token
    return headers


def _classify_github_error(message: str) -> str:
    text = str(message or "")
    if "限流" in text or "HTTP 429" in text:
        return "rate_limit"
    if "无法连接" in text or "超时" in text or "连接" in text:
        return "network"
    if "HTTP 5" in text:
        return "server"
    if "HTTP 404" in text:
        return "not_found"
    return "http"


async def _github_json(url: str) -> Any:
    headers = _github_headers()
    try:
        # 更新检查不能复用通用 GitHub 长缓存（6 小时）：新版本刚发布时，旧的 release/latest
        # 响应会让「检查更新」误报已是最新。频控由本地 update/check.json 的 10 分钟 TTL 负责。
        resp = await net.get_hub().get("github", url, headers=headers, use_cache=False)
    except httpx.HTTPError as exc:
        raise ServiceError("无法连接 GitHub（网络超时或连接被重置）") from exc
    if resp.status_code in (403, 429):
        remaining = resp.headers.get("x-ratelimit-remaining") or ""
        reset_at = resp.headers.get("x-ratelimit-reset") or ""
        body = ""
        try:
            body = resp.text or ""
        except Exception:  # noqa: BLE001
            body = ""
        if resp.status_code == 429 or remaining == "0" or "rate limit" in body.lower():
            extra = ""
            if reset_at.isdigit():
                try:
                    extra = "，预计 " + time.strftime("%H:%M", time.localtime(int(reset_at))) + " 恢复"
                except (OverflowError, OSError, ValueError):
                    extra = ""
            raise ServiceError(f"GitHub API 限流（未登录时每小时 60 次）{extra}，请稍后重试或配置 GitHub Token")
        raise ServiceError(f"GitHub 拒绝访问（HTTP {resp.status_code}，请检查仓库权限或 Token）")
    if resp.status_code >= 400:
        raise ServiceError(f"GitHub 返回 HTTP {resp.status_code}")
    try:
        return resp.json()
    except ValueError as exc:
        raise ServiceError("GitHub 返回了无法解析的数据") from exc


async def _fetch_latest_release() -> dict[str, Any]:
    api = f"{API_BASE}/repos/{REPO}"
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
    except ServiceError as exc:
        # 只有仓库没有 Release（404）时才回退 tags；网络/限流/5xx 应直接报告真实原因
        if "HTTP 404" not in str(exc):
            raise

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
    checked_at = int(check.get("checked_at") or 0)
    last_error = str(check.get("last_error") or "")
    last_error_at = int(check.get("last_error_at") or 0)
    next_retry_at = int(check.get("next_retry_at") or 0)
    if not next_retry_at and last_error_at:
        next_retry_at = last_error_at + CHECK_FAIL_RETRY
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
    stale = bool(checked_at and time.time() - checked_at > 2 * CHECK_TTL)
    return {
        "ok": True,
        "current": current,
        "latest": latest or None,
        "has_update": has_update,
        "release_name": str(check.get("release_name") or ""),
        "release_notes": str(check.get("release_notes") or ""),
        "release_url": str(check.get("release_url") or f"https://github.com/{REPO}/releases"),
        "published_at": str(check.get("published_at") or ""),
        "checked_at": checked_at,
        "stale": stale,
        "last_error": last_error,
        "last_error_at": last_error_at,
        "last_error_kind": str(check.get("last_error_kind") or ""),
        "next_retry_at": next_retry_at,
        "check_ttl": CHECK_TTL,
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
        "changed_files": int(result.get("changed_files") or 0),
        "skipped_files": int(result.get("skipped_files") or 0),
        "repo": REPO,
    }


async def check_update(force: bool = False) -> dict[str, Any]:
    check = _read_json("check.json")
    now = time.time()
    if not force:
        if now - float(check.get("checked_at") or 0) < CHECK_TTL:
            return await update_status()
        if check.get("last_error_at") and now - float(check.get("last_error_at") or 0) < CHECK_FAIL_RETRY:
            return await update_status()
    try:
        latest = await _fetch_latest_release()
    except ServiceError as exc:
        message = str(exc)
        failed = dict(check)
        failed.pop("latest", None)
        failed.update({
            "last_error": message,
            "last_error_at": int(now),
            "last_error_kind": _classify_github_error(message),
            "next_retry_at": int(now) + CHECK_FAIL_RETRY,
        })
        # 保留上次成功版本信息，避免一次网络失败把页面已有结果清空
        if check.get("latest"):
            failed["latest"] = check.get("latest")
            failed["release_name"] = check.get("release_name") or ""
            failed["release_notes"] = check.get("release_notes") or ""
            failed["release_url"] = check.get("release_url") or ""
            failed["published_at"] = check.get("published_at") or ""
        else:
            failed.pop("release_name", None)
            failed.pop("release_notes", None)
            failed.pop("release_url", None)
            failed.pop("published_at", None)
        _write_json("check.json", failed)
        return await update_status()
    except httpx.HTTPError:
        message = "无法连接 GitHub（网络超时或连接被重置）"
        failed = dict(check)
        failed.update({
            "last_error": message,
            "last_error_at": int(now),
            "last_error_kind": "network",
            "next_retry_at": int(now) + CHECK_FAIL_RETRY,
        })
        _write_json("check.json", failed)
        return await update_status()
    merged = {"checked_at": int(now), **latest, "last_error": "", "last_error_at": 0,
              "last_error_kind": "", "next_retry_at": 0}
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
