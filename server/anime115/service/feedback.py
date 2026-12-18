"""内置日志反馈：生成脱敏诊断报告、本地保存报告，并可选通过 GitHub Token 直接创建 Issue。"""
from __future__ import annotations

import json
import os
import platform
import re
import time
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

from .. import __version__ as APP_VERSION
from .. import logbuf, net, paths
from . import maintenance
from .clients import ServiceError

REPO = maintenance.REPO
API_BASE = (os.environ.get("ANIME115_GITHUB_API_BASE") or "https://api.github.com").rstrip("/")
REPORTS_DIR = paths.FEEDBACK_DIR
REPORTS_KEEP = 20
MAX_URL = 7800
_REPORT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)\b(?:UID=\d+;\s*)?CID=[^;\s;]+;\s*SEID=[^;\s;]+"), "UID=***; CID=***; SEID=***"),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]+"), "Bearer ***"),
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"), "<TOKEN>"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"), "<TOKEN>"),
    (re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{20,}\b"), "<TOKEN>"),
    (
        re.compile(
            r"(?i)\b(password|passwd|pwd|secret|client_secret|token|access_token|refresh_token|api[_-]?key|apikey|"
            r"authorization|cookie|session|seid|cid|chat_id|username|account)\b\s*([:=：])\s*([^\s,;，；\"'<>]+)"
        ),
        r"\1\2***",
    ),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "<EMAIL>"),
    (re.compile(r"https?://[^\s<>\"'）)\]]+"), "<URL>"),
    (re.compile(r"\b(?:\d{1,3}\.){3}\d{1,3}\b"), "<IP>"),
    (re.compile(r"[A-Za-z]:\\[^\s\"'<>]+"), "<PATH>"),
    (re.compile(r"(?<![\w:])/(?:data|opt|home|var|srv|app|tmp|Users|root|etc|usr|proc)(?:/[^\s\"'<>),]+)+"), "<PATH>"),
    (re.compile(r"\b[A-Za-z0-9_%+/=-]{40,}\b"), "<TOKEN>"),
]


def redact_text(value: Any, limit: int = 4000) -> str:
    text = str(value if value is not None else "")
    for pattern, repl in _PATTERNS:
        text = pattern.sub(repl, text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if limit and len(text) > limit:
        text = text[:limit] + "\n…（已截断）"
    return text


def _category_label(category: str) -> str:
    return {"bug": "Bug", "feature": "功能建议"}.get(category, "反馈")


def _issue_prefix(category: str) -> str:
    return {"bug": "[Bug]", "feature": "[Feature]"}.get(category, "[Feedback]")


def _collector_summary(st: dict[str, Any]) -> dict[str, Any]:
    keys = ("last_run", "finished_at", "ok", "errors", "scope", "exported", "initial", "polled", "refreshed",
            "meta_files", "tmdb", "mapped_mikan", "mapped_anilist", "unmapped", "scope_count")
    out = {k: st.get(k) for k in keys if k in st}
    recent = st.get("recent_errors")
    if isinstance(recent, list):
        out["recent_errors"] = [redact_text(x, 300) for x in recent[-20:]]
    return out


def _reports_dir() -> Path:
    return Path(REPORTS_DIR)


def _prune_reports(keep: int = REPORTS_KEEP) -> None:
    root = _reports_dir()
    try:
        files = sorted(root.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for old in files[max(1, keep):]:
        for suffix in (".md", ".json"):
            try:
                old.with_suffix(suffix).unlink()
            except OSError:
                pass


def save_report(full_markdown: str, full_obj: dict[str, Any], *, category: str = "other") -> str:
    """把脱敏报告落到 state/feedback 下，保留最近 20 份；写失败不影响反馈主流程。"""
    root = _reports_dir()
    report_id = time.strftime("%Y%m%d-%H%M%S") + "-" + uuid.uuid4().hex[:6]
    try:
        root.mkdir(parents=True, exist_ok=True)
        md_path = root / f"{report_id}.md"
        js_path = root / f"{report_id}.json"
        meta = dict(full_obj)
        meta.update({"id": report_id, "category": category})
        tmp_md = root / f".{report_id}.md.tmp"
        tmp_js = root / f".{report_id}.json.tmp"
        tmp_md.write_text(full_markdown, encoding="utf-8")
        tmp_js.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        for p in (tmp_md, tmp_js):
            try:
                os.chmod(p, 0o644)
            except OSError:
                pass
        os.replace(tmp_md, md_path)
        os.replace(tmp_js, js_path)
        _prune_reports()
    except OSError:
        return ""
    return report_id


def list_reports(limit: int = 10) -> list[dict[str, Any]]:
    root = _reports_dir()
    rows: list[dict[str, Any]] = []
    try:
        files = sorted(root.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        files = []
    for p in files[:max(1, min(int(limit or 10), 30))]:
        try:
            data = json.loads(p.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict):
            continue
        rows.append({
            "id": str(data.get("id") or p.stem),
            "generated_at": str(data.get("generated_at") or ""),
            "category": str(data.get("category") or "other"),
            "title": str(data.get("title") or "使用问题反馈"),
            "version": str(data.get("version") or ""),
            "submitted": bool(data.get("submitted")),
            "issue_url": str(data.get("issue_url_created") or data.get("issue_url") or ""),
        })
    return rows


def get_report(report_id: str) -> dict[str, Any] | None:
    rid = str(report_id or "").strip()
    if not _REPORT_ID_RE.fullmatch(rid):
        return None
    root = _reports_dir()
    try:
        markdown = (root / f"{rid}.md").read_text("utf-8")
        data = json.loads((root / f"{rid}.json").read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        data = {}
    return {"id": rid, "markdown": markdown, "report": data}


async def build_feedback(engine, body: dict[str, Any]) -> dict[str, Any]:
    title = redact_text(body.get("title") or "", 120) or "使用问题反馈"
    description = redact_text(body.get("description") or "", 3500)
    steps = redact_text(body.get("steps") or "", 1800)
    expected = redact_text(body.get("expected") or "", 900)
    contact = redact_text(body.get("contact") or "", 160)
    page_url = redact_text(body.get("page_url") or "", 200)
    user_agent = redact_text(body.get("user_agent") or "", 240)
    category = str(body.get("category") or "bug").strip().lower()
    if category not in ("bug", "feature", "other"):
        category = "other"
    browser_errors = [redact_text(x, 300) for x in (body.get("browser_errors") or [])[:10] if str(x).strip()]

    collector: dict[str, Any] = {}
    try:
        collector = _collector_summary(await engine.collector_status())
    except Exception:  # noqa: BLE001
        collector = {}
    update: dict[str, Any] = {}
    try:
        u = await maintenance.update_status()
        update = {k: u.get(k) for k in ("current", "latest", "has_update", "auto_update", "helper_installed", "state",
                                         "error", "last_error", "checked_at")}
        update["latest"] = redact_text(update.get("latest") or "", 40)
    except Exception:  # noqa: BLE001
        update = {}
    server_errors = [redact_text(x, 400) for x in logbuf.recent_errors(15)]
    api_errors = [redact_text(x, 300) for x in logbuf.recent_api_errors(15)]

    generated_at = time.strftime("%Y-%m-%d %H:%M:%S %z")
    label = _category_label(category)
    lines: list[str] = [
        f"## {label}：{title}",
        "",
        "### 问题描述",
        description or "（未填写）",
    ]
    if steps:
        lines += ["", "### 复现步骤", steps]
    if expected:
        lines += ["", "### 期望结果", expected]
    if contact:
        lines += ["", "### 联系方式", contact]
    lines += [
        "",
        "### 运行环境",
        f"- 应用版本：{APP_VERSION}",
        f"- 页面：{page_url or '（未提供）'}",
        f"- 浏览器：{user_agent or '（未提供）'}",
        f"- 系统：{platform.system()} {platform.release()}",
        f"- 生成时间：{generated_at}",
        f"- 采集器：`{redact_text(json.dumps(collector, ensure_ascii=False), 2400)}`",
        f"- 更新状态：`{redact_text(json.dumps(update, ensure_ascii=False), 800)}`",
    ]
    if browser_errors:
        lines += ["", "### 前端错误摘要"]
        lines += [f"- {x}" for x in browser_errors]
    if api_errors:
        lines += ["", "### 最近失败的 API 请求（已脱敏）"]
        lines += [f"- {x}" for x in api_errors]
    if server_errors:
        lines += ["", "### 服务端最近告警/错误（已脱敏）"]
        lines += ["```", *server_errors, "```"]
    lines += [
        "",
        "---",
        "由 anime115 内置反馈生成；已自动隐藏密码、Cookie、Token、邮箱、域名、IP 与服务器路径，提交前请再次确认内容。",
    ]
    full_markdown = "\n".join(lines).strip() + "\n"
    issue_title = f"{_issue_prefix(category)} {title}"
    issue_body = full_markdown
    repo = REPO

    def issue_url_for(text: str) -> str:
        return (
            f"https://github.com/{repo}/issues/new"
            f"?title={quote(issue_title, safe='')}&body={quote(text, safe='')}"
        )

    url = issue_url_for(issue_body)
    truncated = False
    if len(url) > MAX_URL:
        truncated = True
        suffix = "\n\n（内容较长，完整报告请在应用内复制或下载后附到 Issue。）"
        lo, hi = 0, len(issue_body)
        best = suffix
        while lo <= hi:
            mid = (lo + hi) // 2
            candidate = issue_body[:mid].rstrip() + suffix
            if len(issue_url_for(candidate)) <= MAX_URL:
                best = candidate
                lo = mid + 1
            else:
                hi = mid - 1
        issue_body = best
        url = issue_url_for(issue_body)

    full_obj = {
        "generated_at": generated_at,
        "version": APP_VERSION,
        "category": category,
        "title": title,
        "description": description,
        "steps": steps,
        "expected": expected,
        "contact": contact,
        "page_url": page_url,
        "user_agent": user_agent,
        "collector": collector,
        "update": update,
        "browser_errors": browser_errors,
        "api_errors": api_errors,
        "server_errors": server_errors,
        "full_markdown": full_markdown,
    }
    report_id = save_report(full_markdown, full_obj, category=category)
    return {
        "ok": True,
        "repo": repo,
        "report_id": report_id,
        "saved": bool(report_id),
        "generated_at": generated_at,
        "category": category,
        "title": issue_title,
        "issue_url": url,
        "issue_body": issue_body,
        "full_markdown": full_markdown,
        "full_json": json.dumps(full_obj, ensure_ascii=False, indent=2),
        "truncated": truncated,
        "redacted": True,
    }


def _token_from(cfg: dict[str, Any] | None) -> tuple[str, str]:
    token = str((cfg or {}).get("token") or "").strip()
    if token:
        return token, "settings"
    env_token = (os.environ.get("ANIME115_GITHUB_FEEDBACK_TOKEN") or "").strip()
    if env_token:
        return env_token, "env"
    return "", ""


async def feedback_config(engine) -> dict[str, Any]:
    try:
        cfg = await engine.kv.get("feedback_cfg") or {}
    except Exception:  # noqa: BLE001
        cfg = {}
    token, source = _token_from(cfg if isinstance(cfg, dict) else {})
    return {
        "repo": REPO,
        "configured": bool(token),
        "source": source,
        "token_hint": ("…" + token[-4:]) if token else "",
    }


async def _github_request(method: str, url: str, token: str, payload: dict[str, Any] | None = None) -> httpx.Response:
    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "Authorization": "Bearer " + token,
        "User-Agent": "anime115-feedback",
    }
    return await net.get_hub().request(
        "github", method.upper(), url, headers=headers, json_body=payload,
        use_cache=False, cache_ttl=0,
    )


async def set_feedback_config(engine, token: str, clear: bool = False) -> dict[str, Any]:
    if clear:
        await engine.kv.set("feedback_cfg", {})
        return {**await feedback_config(engine), "ok": True, "verified": False, "message": "已清除保存的 GitHub Token"}
    value = (token or "").strip()
    if len(value) < 20 or len(value) > 200 or any(ch.isspace() for ch in value):
        raise ServiceError("GitHub Token 格式不正确，请填写拥有 Issues 读写权限的 PAT")
    verified = False
    message = "已保存，但当前无法连接 GitHub，未能验证 Token"
    try:
        resp = await _github_request("GET", f"{API_BASE}/user", value)
    except httpx.HTTPError:
        resp = None
    if resp is not None:
        if resp.status_code == 401:
            raise ServiceError("GitHub Token 无效或已过期")
        if resp.status_code >= 400:
            detail = redact_text(resp.text or "", 160)
            raise ServiceError(f"GitHub 校验失败（HTTP {resp.status_code}）：{detail}")
        verified = True
        message = "GitHub Token 校验通过，已保存"
    cfg = await engine.kv.get("feedback_cfg") or {}
    cfg = dict(cfg) if isinstance(cfg, dict) else {}
    cfg["token"] = value
    await engine.kv.set("feedback_cfg", cfg)
    return {**await feedback_config(engine), "ok": True, "verified": verified, "message": message}


async def submit_feedback(engine, body: dict[str, Any]) -> dict[str, Any]:
    built = await build_feedback(engine, body)
    try:
        cfg = await engine.kv.get("feedback_cfg") or {}
    except Exception:  # noqa: BLE001
        cfg = {}
    token, _source = _token_from(cfg if isinstance(cfg, dict) else {})
    if not token:
        return {
            **built,
            "submitted": False,
            "reason": "not_configured",
            "message": "未配置 GitHub Token；诊断报告已保存到本地，可复制/下载，或打开预填页面手动提交",
        }
    url = f"{API_BASE}/repos/{REPO}/issues"
    try:
        resp = await _github_request("POST", url, token, {"title": built["title"], "body": built["full_markdown"]})
    except httpx.HTTPError:
        return {
            **built,
            "submitted": False,
            "reason": "network",
            "message": "无法连接 GitHub；诊断报告已保存到本地，可稍后重试或手动提交",
        }
    if resp.status_code in (200, 201):
        try:
            data = resp.json()
        except ValueError:
            data = {}
        issue_url = str((data or {}).get("html_url") or "")
        number = (data or {}).get("number")
        _mark_report_submitted(built.get("report_id") or "", issue_url, number)
        return {
            **built,
            "submitted": True,
            "reason": "created",
            "issue_url_created": issue_url,
            "issue_number": number,
            "message": f"已创建 GitHub Issue{' #' + str(number) if number else ''}",
        }
    detail = redact_text(resp.text or "", 240)
    if resp.status_code == 401:
        msg = "GitHub Token 无效或已过期"
        reason = "unauthorized"
    elif resp.status_code == 403:
        if resp.headers.get("x-ratelimit-remaining") == "0" or "rate limit" in detail.lower():
            msg = "GitHub API 限流，请稍后重试或配置有效 Token"
            reason = "rate_limited"
        else:
            msg = "GitHub 拒绝创建 Issue（权限不足或仓库未开启 Issues）"
            reason = "forbidden"
    elif resp.status_code == 404:
        msg = "GitHub 仓库不存在或 Issues 未开启"
        reason = "not_found"
    else:
        msg = f"GitHub 创建 Issue 失败（HTTP {resp.status_code}）"
        reason = f"http_{resp.status_code}"
    return {
        **built,
        "submitted": False,
        "reason": reason,
        "message": msg + ("；诊断报告已保存到本地，可手动提交" if built.get("saved") else ""),
        "github_detail": detail,
    }


def _mark_report_submitted(report_id: str, issue_url: str, number: Any) -> None:
    if not report_id or not _REPORT_ID_RE.fullmatch(report_id):
        return
    root = _reports_dir()
    path = root / f"{report_id}.json"
    try:
        data = json.loads(path.read_text("utf-8"))
        if not isinstance(data, dict):
            return
        data["submitted"] = True
        data["issue_url_created"] = issue_url
        data["issue_number"] = number
        tmp = root / f".{report_id}.json.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except (OSError, ValueError):
        pass
