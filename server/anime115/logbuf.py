"""最近日志环形缓冲：供内置日志反馈读取少量告警/错误摘要。"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque

_LINES: deque[str] = deque(maxlen=120)
_API_ERRORS: deque[str] = deque(maxlen=80)
_LOCK = threading.Lock()


class _RingHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            if record.levelno < logging.WARNING:
                return
            msg = record.getMessage()
            if len(msg) > 600:
                msg = msg[:600] + "…"
            line = f"{time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(record.created))} {record.levelname} {record.name}: {msg}"
            with _LOCK:
                _LINES.append(line)
        except Exception:  # noqa: BLE001
            pass


def install(root_logger: logging.Logger | None = None) -> None:
    target = root_logger or logging.getLogger("anime115")
    with _LOCK:
        if any(isinstance(h, _RingHandler) for h in target.handlers):
            return
    handler = _RingHandler(level=logging.WARNING)
    target.addHandler(handler)


def recent_errors(limit: int = 20) -> list[str]:
    with _LOCK:
        rows = list(_LINES)
    return rows[-max(1, min(int(limit or 20), 60)):]


def record_api_error(method: str, path: str, status: int, duration_ms: float, request_id: str = "") -> None:
    """记录失败的 API 请求（不含查询串/请求体），供诊断报告使用。"""
    if status < 400:
        return
    line = "%s %s -> HTTP %d (%.0fms)%s" % (
        str(method or "GET").upper(), str(path or "/")[:200], int(status), float(duration_ms or 0),
        (" id=" + request_id) if request_id else "",
    )
    with _LOCK:
        _API_ERRORS.append(line)
    if status >= 500:
        logging.getLogger("anime115").warning("API 请求失败: %s", line)


def recent_api_errors(limit: int = 20) -> list[str]:
    with _LOCK:
        rows = list(_API_ERRORS)
    return rows[-max(1, min(int(limit or 20), 40)):]