"""路径唯一来源：容器内所有读写路径都在这里派生，可由环境变量覆盖。

环境变量（全部可选，默认值即容器内约定）：
- ANIME115_STATE_DIR      运行状态目录，默认 /data/state
- ANIME115_WEB_DIR        前端静态产物目录，默认 /data/web
- ANIME115_SERVICES_FILE  外部服务凭据，默认 /data/secrets/services.json
- ANIME115_SETTINGS_FILE  应用设置，默认 <STATE_DIR>/app/settings.json
- ANIME115_ACCOUNT_DIR    账号/KV 目录，默认 <STATE_DIR>/app
"""
from __future__ import annotations

import os
from pathlib import Path


def _env_path(name: str, default: Path) -> Path:
    raw = (os.environ.get(name) or "").strip()
    return Path(raw) if raw else default


STATE_DIR = _env_path("ANIME115_STATE_DIR", Path("/data/state"))
WEB_DIR = _env_path("ANIME115_WEB_DIR", Path("/data/web"))
SERVICES_FILE = _env_path("ANIME115_SERVICES_FILE", Path("/data/secrets/services.json"))
ACCOUNT_DIR = _env_path("ANIME115_ACCOUNT_DIR", STATE_DIR / "app")
SETTINGS_FILE = _env_path("ANIME115_SETTINGS_FILE", ACCOUNT_DIR / "settings.json")

# 账号 / KV 数据文件
KV_FILE = ACCOUNT_DIR / "kv.json"
BANGUMI_FILE = ACCOUNT_DIR / "bangumi.json"

# 引擎与宿主机协作的标记文件（宿主机 systemd path unit 监听它们）
PANEL_FILE = STATE_DIR / "panel"
CLEANUP_FILE = STATE_DIR / "cleanup"
CLEANUP_LOG = STATE_DIR / "cleanup.log"

# 缓存与采集器产出的只读数据
POSTER_CACHE = STATE_DIR / "posters"
CACHE_DIR = STATE_DIR / "cache"
GROUP_RANK_FILE = CACHE_DIR / "group_rank.json"
TMDB_FILE = STATE_DIR / "tmdb"
TMDB_PREFS_FILE = STATE_DIR / "tmdb-prefs.json"
META_DIR = STATE_DIR / "meta"
RELEASES_DIR = STATE_DIR / "releases"
SCOPE_FILE = STATE_DIR / "scope.json"
ONDEMAND_DIR = STATE_DIR / "collector-requests"
FEEDBACK_DIR = STATE_DIR / "feedback"
COLLECTOR_STATUS = META_DIR / "collector-status.json"

# 内置更新：Web 与宿主机更新助手通过该目录交换请求/状态
UPDATE_DIR = STATE_DIR / "update"
UPDATE_PREFS_FILE = UPDATE_DIR / "prefs.json"
UPDATE_CHECK_FILE = UPDATE_DIR / "check.json"
UPDATE_STATUS_FILE = UPDATE_DIR / "status.json"
UPDATE_REQUEST_FILE = UPDATE_DIR / "request.json"
UPDATE_HELPER_FILE = UPDATE_DIR / "helper.json"