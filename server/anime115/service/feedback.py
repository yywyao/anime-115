"""内置日志反馈：生成脱敏诊断报告与 GitHub 新建 Issue 链接。"""
from __future__ import annotations

import json
import platform
import re
import time
from typing import Any
from urllib.parse import quote

from .. import __version__ as APP_VERSION
from .. import logbuf
from . import maintenance

REPO = maintenance.REPO
MAX_URL = 7800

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
    return {k: st.get(k) for k in keys if k in st}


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
        update = {k: u.get(k) for k in ("current", "latest", "has_update", "auto_update", "helper_installed", "state")}
        update["latest"] = redact_text(update.get("latest") or "", 40)
    except Exception:  # noqa: BLE001
        update = {}
    server_errors = [redact_text(x, 400) for x in logbuf.recent_errors(15)]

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
        f"- 采集器：`{json.dumps(collector, ensure_ascii=False)}`",
        f"- 更新状态：`{json.dumps(update, ensure_ascii=False)}`",
    ]
    if browser_errors:
        lines += ["", "### 前端错误摘要"]
        lines += [f"- {x}" for x in browser_errors]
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
        "server_errors": server_errors,
        "full_markdown": full_markdown,
    }
    return {
        "ok": True,
        "repo": repo,
        "generated_at": generated_at,
        "title": issue_title,
        "issue_url": url,
        "issue_body": issue_body,
        "full_markdown": full_markdown,
        "full_json": json.dumps(full_obj, ensure_ascii=False, indent=2),
        "truncated": truncated,
        "redacted": True,
    }