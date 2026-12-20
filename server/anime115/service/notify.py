"""anime115 Telegram 通知。

- 配置来自本地 KV 的 ``notify_cfg``：``enabled`` / ``token`` / ``chat_id`` / 可选 ``template``，
  由设置页 ``POST /api/v1/anime115/notify/config`` 写入；
- 发送失败只返回错误文本，不抛出，调用方 fire-and-forget；
- ``dry_run`` 只渲染预览文本，不实际发送。
"""

from __future__ import annotations

import html
import time
from typing import Any

from .. import net

EVENT_TITLES = {
    "subscribe": "订阅已建立",
    "transfer_done": "转存完成",
    "transfer_failed": "转存失败",
    "auto_season": "自动追新",
    "ended": "已完结",
    "cookie_invalid": "115 CK 失效",
}
EVENTS = list(EVENT_TITLES.keys())
NOTIFY_SENT_TTL = 6 * 3600   # 同一事件去重时间窗（秒）
NOTIFY_SENT_MAX = 200


def _valid_events(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return list(EVENTS)
    picked = [str(x) for x in raw if str(x) in EVENT_TITLES]
    return picked if picked else list(EVENTS)


def _valid_clock(raw: Any) -> str:
    text = str(raw or "").strip()
    if not text:
        return ""
    try:
        h, m = text.split(":", 1)
        if 0 <= int(h) <= 23 and 0 <= int(m) <= 59:
            return f"{int(h):02d}:{int(m):02d}"
    except (TypeError, ValueError):
        pass
    return ""


def load_config(kv_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """读取通知配置（含明文，不要直接回前端）。"""
    kv_cfg = kv_cfg if isinstance(kv_cfg, dict) else {}
    token = str(kv_cfg.get("token") or "").strip()
    chat_id = str(kv_cfg.get("chat_id") or "").strip()
    if kv_cfg.get("enabled") and token and chat_id:
        return {
            "configured": True,
            "source": "kv",
            "enabled": True,
            "token": token,
            "chat_id": chat_id,
            "template": str(kv_cfg.get("template") or ""),
            "events": _valid_events(kv_cfg.get("events")),
            "quiet_start": _valid_clock(kv_cfg.get("quiet_start")),
            "quiet_end": _valid_clock(kv_cfg.get("quiet_end")),
        }
    return {"configured": False, "source": None, "enabled": False}


def allow_event(cfg: dict[str, Any], event: str, now: float | None = None) -> bool:
    if event not in _valid_events(cfg.get("events")):
        return False
    start, end = cfg.get("quiet_start") or "", cfg.get("quiet_end") or ""
    if start and end:
        lt = time.localtime(now if now is not None else time.time())
        minute = lt.tm_hour * 60 + lt.tm_min
        a = int(start[:2]) * 60 + int(start[3:])
        b = int(end[:2]) * 60 + int(end[3:])
        if a < b and a <= minute < b:
            return False
        if a > b and (minute >= a or minute < b):
            return False
    return True


def status(kv_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """对前端的安全状态（不含 token / chat_id）。"""
    cfg = load_config(kv_cfg)
    return {
        "configured": bool(cfg.get("configured")),
        "source": cfg.get("source"),
        "enabled": bool(cfg.get("enabled")),
        "events": EVENTS,
        "event_titles": EVENT_TITLES,
        "enabled_events": _valid_events(cfg.get("events")),
        "quiet_start": cfg.get("quiet_start") or "",
        "quiet_end": cfg.get("quiet_end") or "",
    }


def _esc(v: Any) -> str:
    return html.escape(str(v if v is not None else ""), quote=False)


def render(event: str, **fields: Any) -> str:
    """生成 HTML 文本（Telegram parse_mode=HTML）：标题 + 状态 + 详情短消息。"""
    title = EVENT_TITLES.get(event, event)
    series = str(fields.get("series") or "").strip()
    ep = fields.get("episode")
    name = str(fields.get("title") or "").strip()
    message = str(fields.get("message") or "").strip()
    lines = ["<b>[Anime115] %s</b>" % _esc(title)]
    if series:
        lines.append("系列：%s" % _esc(series))
    if ep not in (None, ""):
        try:
            ep_i = int(ep)
            lines.append("集数：第 %d 集" % ep_i)
        except (TypeError, ValueError):
            lines.append("集数：%s" % _esc(ep))
    if name and name != series:
        lines.append("名称：%s" % _esc(name))
    if message:
        lines.append("说明：%s" % _esc(message))
    return "\n".join(lines)


async def send_telegram(cfg: dict[str, Any], text: str) -> tuple[bool, str]:
    """调 Telegram Bot API；超时 8 秒，不抛异常。"""
    token = str(cfg.get("token") or "").strip()
    chat_id = str(cfg.get("chat_id") or "").strip()
    if not token or not chat_id:
        return False, "未配置 Telegram token / chat_id"
    url = "https://api.telegram.org/bot%s/sendMessage" % token
    payload = {
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
    }
    try:
        resp = await net.get_hub().post(
            "notify", url, json=payload, follow_redirects=False, use_cache=False, timeout=8.0
        )
        if resp.status_code == 200:
            try:
                ok = bool((resp.json() or {}).get("ok"))
            except ValueError:
                ok = True
            return (True, "") if ok else (False, "Telegram 返回失败")
        return False, "HTTP %s" % resp.status_code
    except Exception as exc:  # noqa: BLE001
        return False, "%s" % (str(exc).strip() or type(exc).__name__)


def dry_run(kv_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """不实际发送：只按当前配置判断是否可发，并给出一条示例预览。"""
    cfg = load_config(kv_cfg)
    preview = render(
        "transfer_done",
        series="示例番剧",
        episode=1,
        title="[示例字幕组] 示例番剧 - S01E01 [1080p].mp4",
    )
    return {
        "ok": True,
        "dry_run": True,
        "configured": bool(cfg.get("configured")),
        "source": cfg.get("source"),
        "sent": False,
        "preview": preview,
        "note": "仅生成预览，不实际发送；在设置页保存 Telegram 配置后，转存等事件会真实推送。",
    }


def _sent_entries(raw: Any, now: int | None = None, ttl: int = NOTIFY_SENT_TTL) -> list[list[Any]]:
    """解析 notify_sent：兼容旧版纯字符串列表，统一为 [[key, ts], ...] 并过滤过期项。"""
    now_i = int(time.time()) if now is None else int(now)
    out: list[list[Any]] = []
    for item in raw if isinstance(raw, list) else []:
        key: str | None = None
        ts: int = now_i
        if isinstance(item, str):
            key = item
        elif isinstance(item, (list, tuple)) and len(item) >= 2 and isinstance(item[0], str):
            key = item[0]
            try:
                ts = int(item[1] or 0)
            except (TypeError, ValueError):
                ts = 0
        elif isinstance(item, dict) and isinstance(item.get("key"), str):
            key = item["key"]
            try:
                ts = int(item.get("ts") or 0)
            except (TypeError, ValueError):
                ts = 0
        if not key:
            continue
        if ttl > 0 and now_i - ts >= ttl:
            continue
        out.append([key, ts])
    return out


def is_sent(raw: Any, key: str, now: int | None = None, ttl: int = NOTIFY_SENT_TTL) -> bool:
    return any(k == key for k, _ in _sent_entries(raw, now=now, ttl=ttl))


def mark_sent(raw: Any, key: str, now: int | None = None, ttl: int = NOTIFY_SENT_TTL) -> list[list[Any]]:
    now_i = int(time.time()) if now is None else int(now)
    entries = [e for e in _sent_entries(raw, now=now_i, ttl=ttl) if e[0] != key]
    entries.append([key, now_i])
    return entries[-NOTIFY_SENT_MAX:]


async def test_send(kv_cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """设置页真实测试发送：未配置/未启用抛 ValueError，发送结果返回 ok/error。"""
    cfg = load_config(kv_cfg)
    if not cfg.get("configured"):
        raise ValueError("请先配置并启用 Telegram 通知")
    text = render(
        "transfer_done",
        series="Telegram 提醒测试",
        episode=1,
        title="[测试] anime115 Telegram 提醒测试",
        message="这是一条来自 anime115 设置页的真实测试消息，收到即代表 Telegram 提醒通道正常。",
    )
    ok, err = await send_telegram(cfg, text)
    if ok:
        return {"ok": True, "dry_run": False, "configured": True, "sent": True}
    return {"ok": False, "dry_run": False, "configured": True, "sent": False, "error": err}
