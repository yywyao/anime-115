"""文件版 KV 存储：接口为 await get / set / delete，0600 原子写。

数据文件：paths.KV_FILE（默认 /data/state/app/kv.json）。
"""
from __future__ import annotations

import asyncio
import copy
import json
import os
from pathlib import Path


class FileKV:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self._lock = asyncio.Lock()
        self._data: dict = self._load()

    def _load(self) -> dict:
        try:
            data = json.loads(self.path.read_text("utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _flush(self) -> None:
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False), "utf-8")
        os.chmod(tmp, 0o600)
        os.replace(tmp, self.path)

    async def get(self, key: str, default=None):
        async with self._lock:
            if key not in self._data:
                return default
            return copy.deepcopy(self._data[key])

    async def set(self, key: str, value) -> None:
        async with self._lock:
            self._data[key] = copy.deepcopy(value)
            self._flush()

    async def delete(self, key: str) -> None:
        async with self._lock:
            if key in self._data:
                del self._data[key]
                self._flush()