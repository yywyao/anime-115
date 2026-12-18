"""封面图片缓存的空间管理：容量上限、状态统计、LRU 清理与过期临时文件清理。

上限来源：KV 设置 `poster_cache_limit_mb`（0 表示不限制），未设置时回退环境变量默认值。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from .clients import ServiceError

LIMIT_KEY = "poster_cache_limit_mb"
MIN_LIMIT_MB = 64
MAX_LIMIT_MB = 20480
MB = 1024 * 1024


def valid_limit_mb(value: Any) -> bool:
    if isinstance(value, bool) or not isinstance(value, int):
        return False
    return value == 0 or (MIN_LIMIT_MB <= value <= MAX_LIMIT_MB)


def parse_limit_mb(value: Any) -> int:
    if not valid_limit_mb(value):
        raise ServiceError(f"缓存上限需为 0（不限制）或 {MIN_LIMIT_MB}-{MAX_LIMIT_MB} MB 的整数")
    return int(value)


def _negative_expired(path: Path, now: float) -> bool:
    try:
        until = float(path.read_text("ascii").strip() or 0)
    except (OSError, ValueError):
        return True
    return until <= now


class PosterCacheService:
    def __init__(self, path_getter, *, default_limit_bytes: int) -> None:
        self._path_getter = path_getter
        self._default_limit_bytes = max(0, int(default_limit_bytes))
        self._limit_bytes = self._default_limit_bytes
        self._lock = threading.Lock()
        self._last_cleanup_at: float | None = None

    def path(self) -> Path:
        return Path(self._path_getter())

    @property
    def default_limit_mb(self) -> int:
        return int(round(self._default_limit_bytes / MB))

    @property
    def limit_bytes(self) -> int:
        return self._limit_bytes

    def set_limit_bytes(self, limit_bytes: int) -> None:
        self._limit_bytes = max(0, int(limit_bytes))

    async def load_limit(self, kv: Any) -> int:
        raw = await kv.get(LIMIT_KEY)
        if valid_limit_mb(raw):
            mb = int(raw)
        else:
            mb = self.default_limit_mb
        self.set_limit_bytes(mb * MB)
        return mb

    async def save_limit(self, kv: Any, limit_mb: Any) -> int:
        mb = parse_limit_mb(limit_mb)
        await kv.set(LIMIT_KEY, mb)
        self.set_limit_bytes(mb * MB)
        return mb

    def _scan(self, now: float) -> dict[str, Any]:
        directory = self.path()
        try:
            entries = list(directory.iterdir())
        except OSError:
            return {"posters": [], "negatives": [], "temps": [], "used_bytes": 0, "files": 0, "neg_count": 0}
        posters: list[tuple[float, int, Path]] = []
        negatives: list[tuple[float, int, Path, bool]] = []
        temps: list[tuple[float, int, Path]] = []
        used = 0
        for p in entries:
            try:
                if p.is_symlink() or not p.is_file():
                    continue
                st = p.stat()
            except OSError:
                continue
            used += st.st_size
            if p.suffix == ".neg":
                negatives.append((st.st_mtime, st.st_size, p, _negative_expired(p, now)))
            elif p.suffix == ".tmp":
                temps.append((st.st_mtime, st.st_size, p))
            else:
                posters.append((st.st_mtime, st.st_size, p))
        return {
            "posters": posters,
            "negatives": negatives,
            "temps": temps,
            "used_bytes": used,
            "files": len(posters),
            "neg_count": len(negatives),
        }

    def status(self) -> dict[str, Any]:
        with self._lock:
            scan = self._scan(time.time())
            return {
                "used_bytes": scan["used_bytes"],
                "limit_bytes": self._limit_bytes,
                "limit_mb": int(round(self._limit_bytes / MB)),
                "files": scan["files"],
                "negatives": scan["neg_count"],
                "last_cleanup_at": self._last_cleanup_at,
            }

    def cleanup(self, mode: str = "lru", *, now: float | None = None) -> dict[str, Any]:
        if mode not in ("lru", "all"):
            raise ServiceError("清理模式只能是 lru 或 all")
        now = float(now if now is not None else time.time())
        with self._lock:
            scan = self._scan(now)
            removed = 0
            freed = 0

            def unlink(entry_path: Path, size: int) -> None:
                nonlocal removed, freed
                try:
                    entry_path.unlink()
                    removed += 1
                    freed += size
                except OSError:
                    pass

            # 过期负缓存 & 超过 1 小时的临时文件始终清理
            for _mtime, size, p, expired in scan["negatives"]:
                if expired:
                    unlink(p, size)
            for mtime, size, p in scan["temps"]:
                if now - mtime > 3600:
                    unlink(p, size)

            if mode == "all":
                for _mtime, size, p in scan["posters"]:
                    unlink(p, size)
                for _mtime, size, p, expired in scan["negatives"]:
                    if not expired:
                        unlink(p, size)
                for _mtime, size, p in scan["temps"]:
                    if now - _mtime <= 3600:
                        unlink(p, size)
            elif self._limit_bytes > 0:
                total = sum(size for _m, size, _p in scan["posters"])
                if total > self._limit_bytes:
                    target = int(self._limit_bytes * 0.8)
                    for _mtime, size, p in sorted(scan["posters"], key=lambda x: (x[0], x[2].name)):
                        if total <= target:
                            break
                        try:
                            p.unlink()
                            removed += 1
                            freed += size
                            total -= size
                        except OSError:
                            continue

            self._last_cleanup_at = now
            return {"mode": mode, "removed": removed, "freed_bytes": freed}