"""最近日志环形缓冲：供内置日志反馈读取少量告警/错误摘要。"""
from __future__ import annotations

import logging
import threading
import time
from collections import deque

_LINES: deque[str] = deque(maxlen=120)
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