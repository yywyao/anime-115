"""运行上下文：应用设置（Settings）与引擎依赖（Ctx）。"""
from __future__ import annotations

import json
import logging
from dataclasses import asdict, dataclass, fields
from pathlib import Path

from . import paths


@dataclass
class Settings:
    """应用设置，持久化在 <ACCOUNT_DIR>/settings.json；缺省值即线上默认。"""

    root_path: str = "anime"
    transfer_limit: int = 1
    auto_rename: bool = True
    panel: str = "alist"

    @classmethod
    def load(cls, path: Path | None = None) -> "Settings":
        target = path or paths.SETTINGS_FILE
        conf = cls()
        try:
            raw = json.loads(target.read_text("utf-8"))
        except (OSError, ValueError):
            return conf
        if not isinstance(raw, dict):
            return conf
        for item in fields(cls):
            if item.name in raw and raw[item.name] is not None:
                try:
                    current = getattr(conf, item.name)
                    setattr(conf, item.name, type(current)(raw[item.name]))
                except (TypeError, ValueError):
                    pass
        return conf

    def to_dict(self) -> dict:
        return asdict(self)


class Ctx:
    """引擎运行所需的三个依赖：KV、设置、日志。"""

    def __init__(self, kv, config: Settings | None = None, log: logging.Logger | None = None) -> None:
        self.kv = kv
        self.config = config or Settings()
        self.log = log or logging.getLogger("anime115")