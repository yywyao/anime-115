"""封面偏好存储：路径、默认值、清洗、原子写入与 mtime 内存缓存。

文件位置与 JSON 结构保持原有行为（`<TMDB_PREFS_FILE.parent>/cover-prefs.json`）。
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any

from . import cover_selection as sel


def cover_prefs_path(tmdb_prefs_file: Path) -> Path:
    # 状态根目录由 Web 容器可写（meta 目录归采集器所有，权限隔离）
    return Path(tmdb_prefs_file).parent / "cover-prefs.json"


def cover_prefs_default() -> dict[str, Any]:
    selection = sel.default_selection()
    return {
        "version": 2,
        "selection": selection,
        "ranks": sel.selection_ranks(selection),
        "overrides": {},
        "schemes": {},
        "active_scheme": "",
        "collection_use_tmdb": False,
    }


def normalize_cover_data(
    raw: Any,
    *,
    strict: bool = False,
    apply_ranks_override: bool = False,
) -> dict[str, Any]:
    out = cover_prefs_default()
    if not isinstance(raw, dict):
        return out
    selection = sel.normalize_selection(
        raw.get("selection"), raw.get("ranks"), strict=strict, apply_ranks_override=apply_ranks_override
    )
    out["selection"] = selection
    out["ranks"] = sel.selection_ranks(selection)
    out["overrides"] = sel.normalize_override_map(raw.get("overrides"))
    raw_schemes = raw.get("schemes") if isinstance(raw.get("schemes"), dict) else {}
    schemes: dict[str, dict[str, Any]] = {}
    for name, scheme in raw_schemes.items():
        nm = str(name or "").strip()
        if not nm or len(nm) > 60 or not isinstance(scheme, dict):
            continue
        sc_selection = sel.normalize_selection(scheme.get("selection"), scheme.get("ranks"))
        sc_out: dict[str, Any] = {
            "selection": sc_selection,
            "ranks": sel.selection_ranks(sc_selection),
            "overrides": sel.normalize_override_map(scheme.get("overrides")),
        }
        if isinstance(scheme.get("updated_at"), (int, float)) and not isinstance(scheme.get("updated_at"), bool):
            sc_out["updated_at"] = int(scheme.get("updated_at"))
        schemes[nm] = sc_out
    out["schemes"] = schemes
    raw_active = raw.get("active_scheme")
    out["active_scheme"] = str(raw_active)[:60] if isinstance(raw_active, str) and raw_active in schemes else ""
    out["collection_use_tmdb"] = raw.get("collection_use_tmdb") if isinstance(raw.get("collection_use_tmdb"), bool) else False
    return out


class CoverPrefsStore:
    """按路径读取封面偏好，基于 (path, mtime_ns, size) 做进程内缓存。"""

    def __init__(self, path_getter) -> None:
        self._path_getter = path_getter
        self._lock = threading.Lock()
        self._cache_key: tuple[str, int, int] | None = None
        self._cache_json: str | None = None

    def path(self) -> Path:
        return Path(self._path_getter())

    def invalidate(self) -> None:
        with self._lock:
            self._cache_key = None
            self._cache_json = None

    def _file_key(self, path: Path) -> tuple[str, int, int]:
        st = path.stat()
        return (str(path), st.st_mtime_ns, st.st_size)

    def load(self) -> dict[str, Any]:
        path = self.path()
        try:
            key = self._file_key(path)
        except OSError:
            self.invalidate()
            return cover_prefs_default()
        with self._lock:
            if self._cache_key == key and self._cache_json is not None:
                # 缓存规范化的 JSON 串并按次反序列化：比 deepcopy 快约 3-4 倍，同时隔离调用方修改
                return json.loads(self._cache_json)
        try:
            raw = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            return cover_prefs_default()
        data = normalize_cover_data(raw)
        encoded = json.dumps(data, ensure_ascii=False)
        with self._lock:
            self._cache_key = key
            self._cache_json = encoded
        return data

    def save(self, data: Any, *, discover_cache: Path | None = None) -> dict[str, Any]:
        normalized = normalize_cover_data(data, apply_ranks_override=True)
        path = self.path()
        tmp = path.parent / ".cover-prefs.tmp"
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(normalized, ensure_ascii=False), "utf-8")
            os.chmod(tmp, 0o644)
            os.replace(tmp, path)
            try:
                key = self._file_key(path)
            except OSError:
                key = None
            if key is not None:
                self._cache_key = key
                self._cache_json = json.dumps(normalized, ensure_ascii=False)
            else:
                self._cache_key = None
                self._cache_json = None
        if discover_cache is not None:
            try:
                Path(discover_cache).unlink()
            except OSError:
                pass
        return normalized