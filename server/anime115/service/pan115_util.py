"""115 / alist 云下载相关的无状态判定工具。"""

from __future__ import annotations

import re
from typing import Any


def describe_light(exc: Exception) -> str:
    """异常的一句话描述（空字符串时退化为类型名）。"""
    text = str(exc).strip()
    return text or type(exc).__name__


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