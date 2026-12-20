#!/usr/bin/env python3
"""anime115 元数据采集器（v3）

按 scope 采集 Bangumi 元数据、TMDB 四语言封面（票数/尺寸精选）、AniList 评分、蜜柑 RSS 与 releases 索引；
支持从旧采集库无损导入已有路径与图片，并支持独立 staging 目录重建后再切换。
"""
from __future__ import annotations

import argparse
import gzip
import html as html_lib
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path
from urllib.parse import quote
from xml.etree import ElementTree as ET

_COLLECTOR_DIR = Path(os.environ.get("ANIME115_COLLECTOR_DIR", "/data/collector"))
DB = Path(os.environ.get("ANIME115_COLLECTOR_DB", str(_COLLECTOR_DIR / "index.sqlite")))
STATE = Path(os.environ.get("ANIME115_STATE_DIR", "/data/state"))
META_DIR = Path(os.environ.get("ANIME115_META_DIR", str(STATE / "meta")))
SCOPE_FILE = STATE / "scope.json"
KEY_FILE = Path(os.environ.get("TMDB_KEY_FILE", str(STATE / "tmdb")))
RELEASES_DIR = STATE / "releases"
RSS_DIR = STATE / "rss"
CACHE_DIR = STATE / "cache"
LOCK = Path(os.environ.get("ANIME115_COLLECTOR_LOCK", str(_COLLECTOR_DIR / "lock-v3")))
ONDEMAND_DIR = STATE / "collector-requests"
LEGACY_DB = Path(os.environ["ANIME115_LEGACY_DB"]) if os.environ.get("ANIME115_LEGACY_DB") else None
LEGACY_META_DIR = Path(os.environ["ANIME115_LEGACY_META_DIR"]) if os.environ.get("ANIME115_LEGACY_META_DIR") else None
SEED_FILE = Path(os.environ.get("ANIME115_MAPPING_SEED", str(Path(__file__).resolve().parent / "seed" / "mapping.json.gz")))

BGM = "https://api.bgm.tv"
TMDB = "https://api.themoviedb.org/3/"
sys.path.insert(0, str(Path(__file__).resolve().parent))
import naming  # noqa: E402
import net as netlib  # noqa: E402

_RECENT_ERRORS: deque[str] = deque(maxlen=20)


def note_error(msg: str) -> None:
    """记录最近采集错误（脱敏由反馈报告统一执行），写入 collector-status.json 供诊断。"""
    try:
        line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), str(msg)[:240])
        _RECENT_ERRORS.append(line)
    except Exception:  # noqa: BLE001
        pass


def recent_errors() -> list[str]:
    return list(_RECENT_ERRORS)


UA = "anime115-collector/4.0 (+https://github.com/yywyao/anime-115)"
BGM_TTL = 24 * 3600
IMG_LANG = ("", "zh", "ja", "en")
IMG_CAT = ("poster", "backdrop")
META_TTL_AIRING = 7 * 86400      # 在播番：Bangumi 元数据一周刷一次
IMG_TTL_AIRING = 7 * 86400       # 在播番：TMDB 图片一周刷一次
CALENDAR_TTL = 7 * 86400         # 放送日历一周扫一次
WEEK_SECONDS = 7 * 86400
WINDOW_SECONDS = 72 * 3600       # 放送日起 72 小时窗口
POLL_BASE = 15 * 60              # 窗口内首次轮询间隔
POLL_MAX = 120 * 60
RSS_USER_REFRESH = 30 * 60       # 已导出、不在放送日历中的用户 scope 近期番：30 分钟兜底
RSS_RECENT_REFRESH = 6 * 3600    # 其他近期有发布的非日历番：6 小时兜底
RSS_RECENT_WINDOW = 45 * 86400   # “近期有发布”的判断窗口
MAP_RETRY_SECONDS = 1800          # 在播/按需作品缺少 Mikan 映射时的重试冷却
ENRICH_RETRY_SECONDS = 1800       # 按需补全已有 meta 的冷却
BACKFILL_RETRY_SECONDS = 7 * 86400  # 元数据完整性回填同一作品的冷却
REFRESH_BUDGET = 0.45            # 每轮最多 45% 时间用于刷新，其余给首次入库

SCHEMA = """
CREATE TABLE IF NOT EXISTS bgm_meta (
  bgm INTEGER, kind TEXT, payload TEXT, fetched_at INTEGER,
  PRIMARY KEY(bgm, kind)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS scope (
  bgm INTEGER PRIMARY KEY, source TEXT, updated_at INTEGER
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS mikan_bgm (
  bgm INTEGER PRIMARY KEY, mikan_id INTEGER, resolved_at INTEGER
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS library (
  bgm INTEGER PRIMARY KEY, source TEXT, added_at INTEGER
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS airing (
  bgm INTEGER PRIMARY KEY, weekday INTEGER, cal_at INTEGER
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS ratings (
  bgm INTEGER PRIMARY KEY,
  tmdb REAL, tmdb_votes INTEGER,
  mal REAL, mal_id INTEGER,
  anilist REAL, anilist_id INTEGER,
  updated_at INTEGER
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS watch (
  bgm INTEGER PRIMARY KEY,
  exported_at INTEGER,
  meta_at INTEGER,
  art_at INTEGER,
  last_rss_at INTEGER,
  last_pub_ts INTEGER,
  cycle_ts INTEGER,
  attempts INTEGER DEFAULT 0,
  found_at INTEGER DEFAULT 0
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS tmdb_genres (
  kind TEXT, tmdb_id INTEGER, payload TEXT, fetched_at INTEGER,
  PRIMARY KEY(kind, tmdb_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS paths (
  scope TEXT, category TEXT, lang TEXT, path TEXT, w INTEGER, h INTEGER,
  vote REAL DEFAULT 0, votes INTEGER DEFAULT 0,
  PRIMARY KEY(scope, category, lang, path)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS anilist_media (
  bgm INTEGER PRIMARY KEY,
  anilist_id INTEGER, score INTEGER,
  cover_url TEXT, banner_url TEXT,
  title_romaji TEXT, title_native TEXT, title_english TEXT,
  updated_at INTEGER
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS sync_progress (
  key TEXT PRIMARY KEY, value TEXT, updated_at INTEGER
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS tmdb_overview (
  kind TEXT, tmdb_id INTEGER, lang TEXT DEFAULT 'zh-CN', overview TEXT, fetched_at INTEGER,
  PRIMARY KEY(kind, tmdb_id, lang)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS summary_checks (
  bgm INTEGER PRIMARY KEY, checked_at INTEGER, result TEXT
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS summary_cache (
  bgm INTEGER PRIMARY KEY, summary_zh TEXT, source TEXT, updated_at INTEGER
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS art_checks (
  bgm INTEGER PRIMARY KEY, checked_at INTEGER
) WITHOUT ROWID;
"""

netlib.configure(
    ua=UA,
    cache_path=CACHE_DIR / "collector-http.sqlite",
    snapshot_path=CACHE_DIR / "collector-observability.json",
)


def _mark_progress(key: str, value: str) -> None:
    try:
        conn = db_rw()
        conn.execute(
            "INSERT INTO sync_progress(key,value,updated_at) VALUES(?,?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
            (key, value, int(time.time())),
        )
        conn.commit()
        conn.close()
    except (OSError, sqlite3.Error):
        pass


class Limiter:
    def __init__(self, interval: float) -> None:
        self.interval = interval
        self.lock = threading.Lock()
        self.last = 0.0

    def wait(self) -> None:
        with self.lock:
            gap = time.monotonic() - self.last
            if gap < self.interval:
                time.sleep(self.interval - gap)
            self.last = time.monotonic()


BGM_LIMIT = Limiter(0.0)  # 统一网络层已按上游限流

_HTTP_SOURCE = None


def _http_status_error(url: str, resp) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, int(resp.status), "HTTP Error", resp.headers, None)


def fetch(url: str, headers: dict | None = None, timeout: int = 25) -> bytes:
    resp = netlib.fetch_bytes(url, headers=headers, timeout=timeout)
    if resp.status >= 400:
        raise _http_status_error(url, resp)
    return resp.body


def post_json(url: str, payload: dict, headers: dict | None = None, timeout: int = 20):
    resp = netlib.post_json(url, payload, headers=headers, timeout=timeout)
    if resp.status >= 400:
        raise _http_status_error(url, resp)
    return json.loads(resp.body.decode("utf-8"))


def tmdb_auth() -> tuple[str, dict]:
    try:
        key = KEY_FILE.read_text("ascii").strip()
    except OSError:
        return "", {}
    if re.fullmatch(r"[A-Fa-f0-9]{32}", key):
        return "?api_key=" + key, {}
    if re.fullmatch(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+", key):
        return "", {"Authorization": "Bearer " + key}
    return "", {}


def _tmdb_url_with_auth(url: str, suffix: str) -> str:
    if not suffix:
        return url
    return url + ("&" if "?" in url else "?") + suffix.lstrip("?")


def db_ro() -> sqlite3.Connection:
    return sqlite3.connect("file:%s?mode=ro" % DB, uri=True, timeout=15)


def db_rw() -> sqlite3.Connection:
    conn = sqlite3.connect(DB, timeout=30)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    return conn


def load_scope(db: sqlite3.Connection) -> list[int]:
    """scope = 面板写入的 scope.json（订阅/详情访问，≤300）+ library（全量预存，不刷新）。"""
    ids: list[int] = []
    seen: set[int] = set()

    def add(v):
        try:
            v = int(v)
        except (TypeError, ValueError):
            return
        if v > 0 and v not in seen:
            seen.add(v)
            ids.append(v)

    try:
        raw = json.loads(SCOPE_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        raw = []
    if isinstance(raw, dict):
        raw = raw.get("bgm") or raw.get("items") or []
    for x in raw if isinstance(raw, list) else []:
        add(x)
    user_n = len(ids)
    for (v,) in db.execute("SELECT bgm FROM library ORDER BY bgm").fetchall():
        add(v)
    now = int(time.time())
    with db:
        db.execute("DELETE FROM scope")
        db.executemany(
            "INSERT OR REPLACE INTO scope(bgm, source, updated_at) VALUES(?,?,?)",
            [(v, "scope.json" if i < user_n else "library", now) for i, v in enumerate(ids)],
        )
    return ids


def _parse_pub(s) -> int:
    if not s:
        return 0
    from email.utils import parsedate_to_datetime

    try:
        return int(parsedate_to_datetime(str(s)).timestamp())
    except (TypeError, ValueError, IndexError):
        pass
    for fmt, n in (("%Y-%m-%dT%H:%M:%S", 19), ("%Y-%m-%d %H:%M:%S", 19)):
        try:
            return int(time.mktime(time.strptime(str(s)[:n], fmt)))
        except (ValueError, OverflowError):
            continue
    return 0


def refresh_calendar(db: sqlite3.Connection, now: int, force: bool = False) -> int:
    """每周扫一次 Bangumi 放送日历：在播番记 weekday，新番号补进 library（新番+新字幕组靠它的 RSS 自动带上）。"""
    row = db.execute("SELECT max(cal_at) FROM airing").fetchone()
    last = int(row[0] or 0) if row else 0
    n = db.execute("SELECT count(*) FROM airing").fetchone()[0]
    if not force and n and now - last < CALENDAR_TTL:
        return n
    try:
        days = json.loads(fetch(BGM + "/calendar", timeout=30))
    except Exception as exc:  # noqa: BLE001
        print("calendar failed: %s" % type(exc).__name__, flush=True)
        return n
    rows = []
    for day in days if isinstance(days, list) else []:
        wd = (day.get("weekday") or {}).get("id")
        try:
            wd = int(wd)
        except (TypeError, ValueError):
            continue
        for it in day.get("items") or []:
            try:
                bid = int(it.get("id"))
            except (TypeError, ValueError):
                continue
            rows.append((bid, wd, now))
    if not rows:
        return n
    with db:
        db.execute("DELETE FROM airing")
        db.executemany("INSERT OR REPLACE INTO airing(bgm, weekday, cal_at) VALUES(?,?,?)", rows)
        before = db.execute("SELECT count(*) FROM library").fetchone()[0]
        db.executemany(
            "INSERT OR IGNORE INTO library(bgm, source, added_at) VALUES(?,?,?)",
            [(b, "calendar", now) for b, _w, _t in rows],
        )
        after = db.execute("SELECT count(*) FROM library").fetchone()[0]
    print("calendar ok: airing %d, library +%d" % (len(rows), after - before), flush=True)
    return len(rows)


def seed_library(db: sqlite3.Connection) -> int:
    """蜜柑映射里的全部番号一次性预存进 library；导出一次后永久冻结，不再刷新。"""
    now = int(time.time())
    with db:
        db.execute(
            "INSERT OR IGNORE INTO library(bgm, source, added_at) "
            "SELECT DISTINCT bgm, 'mikan', ? FROM effective_mikan WHERE bgm IS NOT NULL",
            (now,),
        )
    return db.execute("SELECT count(*) FROM library").fetchone()[0]


_WATCH_KEYS = ("exported_at", "meta_at", "art_at", "last_rss_at", "last_pub_ts", "cycle_ts", "attempts", "found_at")


def _watch(db: sqlite3.Connection, bgm: int) -> dict | None:
    row = db.execute(
        "SELECT exported_at, meta_at, art_at, last_rss_at, last_pub_ts, cycle_ts, attempts, found_at "
        "FROM watch WHERE bgm=?",
        (bgm,),
    ).fetchone()
    if not row:
        return None
    return dict(zip(_WATCH_KEYS, [int(x or 0) for x in row]))


def _set_watch(db: sqlite3.Connection, bgm: int, **fields) -> None:
    cur = _watch(db, bgm) or {k: 0 for k in _WATCH_KEYS}
    cur.update(fields)
    with db:
        db.execute(
            "INSERT OR REPLACE INTO watch(bgm, exported_at, meta_at, art_at, last_rss_at, last_pub_ts, cycle_ts, attempts, found_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (bgm,) + tuple(cur[k] for k in _WATCH_KEYS),
        )


def _attempt_due(db: sqlite3.Connection, key: str, cooldown: int, now: int) -> bool:
    """基于 sync_progress.updated_at 的冷却判断；首次调用即记录本次尝试时间。"""
    try:
        row = db.execute("SELECT updated_at FROM sync_progress WHERE key=?", (key,)).fetchone()
        if row and now - int(row[0] or 0) < cooldown:
            return False
        with db:
            db.execute(
                "INSERT INTO sync_progress(key,value,updated_at) VALUES(?,?,?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
                (key, str(now), now),
            )
    except sqlite3.OperationalError:
        return False
    return True


def _rss_synced(res: dict | None, ids: list[int] | None) -> bool:
    """无字幕组映射或没有实际写出/抓到条目时，不应把本轮 RSS 记为成功。"""
    if not res or not ids:
        return False
    return bool(res.get("wrote") or int(res.get("newest") or 0))


def _air_cycle(weekday: int, now: int) -> int:
    """最近一次放送日 00:00（本地时区）的 epoch；weekday 1=周一 .. 7=周日。"""
    lt = time.localtime(now)
    today = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1)))
    back = (lt.tm_wday + 1 - weekday) % 7
    return today - back * 86400


def _rss_due(watch: dict, in_window: bool, now: int) -> bool:
    """在播番的 RSS 到期判断：拿到新集后重置退避而不是整周期停刷，窗口外每周兜底。"""
    last = int(watch.get("last_rss_at") or 0)
    if not in_window:
        return now - last >= WEEK_SECONDS
    gap = min(POLL_MAX, POLL_BASE * (2 ** min(int(watch.get("attempts") or 0), 3)))
    return now - last >= gap


def _nonair_refresh_policy(bgm: int, watch: dict, user_first: set[int], now: int) -> tuple[int, bool]:
    """非放送日历番的 RSS 刷新间隔：用户 scope 近期活跃优先，其余按近期/每周低频兜底。"""
    last_pub = int(watch.get("last_pub_ts") or 0)
    recent = bool(last_pub and now - last_pub <= RSS_RECENT_WINDOW)
    if recent and bgm in user_first:
        return RSS_USER_REFRESH, True
    if recent:
        return RSS_RECENT_REFRESH, True
    return WEEK_SECONDS, False


def _releases_newest(path: Path) -> int:
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return 0
    return max((_parse_pub(x.get("pub")) for x in data.get("items") or []), default=0)


def bgm_get(path: str) -> dict | list | None:
    BGM_LIMIT.wait()
    try:
        data = fetch(BGM + path)
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    try:
        return json.loads(data)
    except ValueError:
        return None


def save_meta(db: sqlite3.Connection, bgm: int, kind: str, payload) -> None:
    with db:
        db.execute(
            "INSERT OR REPLACE INTO bgm_meta(bgm, kind, payload, fetched_at) VALUES(?,?,?,?)",
            (bgm, kind, json.dumps(payload, ensure_ascii=False), int(time.time())),
        )


def meta_row(db: sqlite3.Connection, bgm: int, kind: str) -> tuple[str, int] | None:
    row = db.execute("SELECT payload, fetched_at FROM bgm_meta WHERE bgm=? AND kind=?", (bgm, kind)).fetchone()
    return (row[0], row[1]) if row else None


def tmdb_targets(db: sqlite3.Connection, bgm: int) -> list[dict]:
    rows = db.execute(
        "SELECT kind, tmdb, season FROM effective_subjects WHERE bgm=? ORDER BY kind, season", (bgm,)
    ).fetchall()
    out, seen = [], set()
    for kind, tid, season in rows:
        key = (kind, int(tid), int(season if season is not None else -1))
        if key in seen:
            continue
        seen.add(key)
        out.append({"kind": kind, "id": int(tid), "season": None if season is None else int(season)})
    return out


def mikan_ids(db: sqlite3.Connection, bgm: int) -> list[int]:
    rows = db.execute("SELECT id FROM effective_mikan WHERE bgm=? ORDER BY id", (bgm,)).fetchall()
    return [int(r[0]) for r in rows]


def _ensure_path_vote_columns(db: sqlite3.Connection) -> None:
    try:
        cols = {r[1] for r in db.execute("PRAGMA table_info(paths)").fetchall()}
        changed = False
        if "vote" not in cols:
            db.execute("ALTER TABLE paths ADD COLUMN vote REAL DEFAULT 0")
            changed = True
        if "votes" not in cols:
            db.execute("ALTER TABLE paths ADD COLUMN votes INTEGER DEFAULT 0")
            changed = True
        if changed:
            db.commit()
    except sqlite3.OperationalError:
        pass


def _art_key(cat: str, r) -> tuple:
    """同一语言内按：方向/宽高比 → 票数 → 尺寸面积 → 平均分 → 路径 排序（越小越优）。"""
    lang = r[0] or ""
    path = str(r[1] or "")
    w = int(r[2] or 0)
    h = int(r[3] or 0)
    vote = float(r[4] or 0) if len(r) > 4 else 0.0
    votes = int(r[5] or 0) if len(r) > 5 else 0
    lp = 0 if lang == "" else (1 if lang == "zh" else (2 if lang == "ja" else (3 if lang == "en" else 4)))
    if cat == "poster":
        orient = 0 if (w > 0 and h > 0 and h > w and h / w >= 1.15) else 1
    elif cat == "backdrop":
        orient = 0 if (w > 0 and h > 0 and w > h and w / h >= 1.4) else 1
    else:
        orient = 0 if w > 0 and h > 0 else 1
    return (lp, orient, -votes, -(w * h), -vote, path)


def _tmdb_images_url(t: dict, suffix: str) -> str:
    base = "%s%s/%d" % (TMDB, t["kind"], t["id"])
    if t["kind"] == "tv" and t.get("season") is not None and int(t["season"]) >= 1:
        return _tmdb_url_with_auth(
            "%s/season/%d/images?include_image_language=null,zh,ja,en" % (base, int(t["season"])), suffix
        )
    return _tmdb_url_with_auth("%s/images?include_image_language=null,zh,ja,en" % base, suffix)


def _tmdb_series_images_url(t: dict, suffix: str) -> str:
    return _tmdb_url_with_auth(
        "%s%s/%d/images?include_image_language=null,zh,ja,en" % (TMDB, t["kind"], t["id"]), suffix
    )


def _tmdb_season_details_url(t: dict, suffix: str) -> str:
    return _tmdb_url_with_auth(
        "%stv/%d/season/%d?language=zh-CN" % (TMDB, int(t["id"]), int(t["season"])), suffix
    )


def _collect_tmdb_imgs(obj: dict, cats: tuple, scope: str, keep: list) -> None:
    for cat in cats:
        for img in obj.get(cat + "s") or []:
            path = img.get("file_path")
            lang = img.get("iso_639_1") or ""
            if not isinstance(path, str) or lang not in IMG_LANG:
                continue
            if not re.fullmatch(r"/[A-Za-z0-9_-]{1,160}\.(?:jpe?g|png|svg|webp)", path, re.I):
                continue
            keep.append(
                (
                    scope,
                    cat,
                    lang,
                    path,
                    int(img.get("width") or 0),
                    int(img.get("height") or 0),
                    float(img.get("vote_average") or 0),
                    int(img.get("vote_count") or 0),
                )
            )


def tmdb_images(db: sqlite3.Connection, bgm: int, targets: list[dict], suffix: str, headers: dict) -> list[dict]:
    """tv 有 season>=1 时：竖图与横图都优先走该季接口，避免同剧不同季度共用横图。
    季接口成功时替换该季旧 poster/backdrop；季接口无横图才用整剧横图兜底；失败时保留旧图。"""
    _ensure_path_vote_columns(db)
    rows: list[dict] = []
    for t in targets:
        scope = "%s/%d" % (t["kind"], t["id"])
        if t["season"] is not None and t["season"] >= 0:
            scope += "/season/%d" % t["season"]
        season_tv = t["kind"] == "tv" and t.get("season") is not None and int(t["season"]) >= 1
        keep: list[tuple] = []

        def merge(wipe_scope: bool = False) -> None:
            with db:
                if wipe_scope:
                    db.execute("DELETE FROM paths WHERE scope=? AND category IN ('poster','backdrop','logo')", (scope,))
                if keep:
                    db.executemany(
                        "INSERT OR REPLACE INTO paths(scope,category,lang,path,w,h,vote,votes) VALUES(?,?,?,?,?,?,?,?)",
                        keep,
                    )

        if season_tv:
            season_rows: list[tuple] = []
            try:
                obj = json.loads(fetch(_tmdb_images_url(t, suffix), headers))
            except Exception as exc:  # noqa: BLE001
                print("art %s %s season failed: %s" % (t["kind"], t["id"], type(exc).__name__), flush=True)
                # 季接口不可用时保留旧图；若还没有任何图片，尝试整剧图作为兜底
                try:
                    obj2 = json.loads(fetch(_tmdb_series_images_url(t, suffix), headers))
                    fallback_rows: list[tuple] = []
                    _collect_tmdb_imgs(obj2, ("backdrop", "logo"), scope, fallback_rows)
                    have_bd = db.execute(
                        "SELECT 1 FROM paths WHERE scope=? AND category='backdrop' AND path IS NOT NULL LIMIT 1", (scope,)
                    ).fetchone()
                    keep.extend(r for r in fallback_rows if r[1] == "logo" or not have_bd)
                    merge()
                except Exception:
                    pass
                continue

            _collect_tmdb_imgs(obj, ("poster", "backdrop"), scope, season_rows)
            # TMDB 季图片接口只返回 posters；横图改用该季分集 still（16:9 剧照），保证不同季度横图不同。
            try:
                sd = json.loads(fetch(_tmdb_season_details_url(t, suffix), headers))
                stills = []
                for ep in sd.get("episodes") or []:
                    sp = ep.get("still_path")
                    if not isinstance(sp, str) or not re.fullmatch(r"/[A-Za-z0-9_-]{1,160}\.(?:jpe?g|png|webp)", sp, re.I):
                        continue
                    try:
                        vc = int(ep.get("vote_count") or 0)
                        va = float(ep.get("vote_average") or 0)
                    except (TypeError, ValueError):
                        vc, va = 0, 0.0
                    stills.append((vc, va, sp))
                stills.sort(key=lambda x: (x[0], x[1]), reverse=True)
                seen_stills: set[str] = set()
                for vc, va, sp in stills:
                    if sp in seen_stills:
                        continue
                    seen_stills.add(sp)
                    season_rows.append((scope, "backdrop", "", sp, 1920, 1080, va, vc))
                    if len(seen_stills) >= 30:
                        break
            except Exception as exc:  # noqa: BLE001
                print("art %s %s season details failed: %s" % (t["kind"], t["id"], type(exc).__name__), flush=True)
            has_season_backdrop = any(r[1] == "backdrop" for r in season_rows)
            try:
                has_logo = bool(
                    db.execute(
                        "SELECT 1 FROM paths WHERE scope=? AND category='logo' AND path IS NOT NULL LIMIT 1", (scope,)
                    ).fetchone()
                )
            except sqlite3.OperationalError:
                has_logo = False
            series_logos: list[tuple] = []
            series_backdrops: list[tuple] = []
            if not has_season_backdrop or not has_logo:
                try:
                    obj2 = json.loads(fetch(_tmdb_series_images_url(t, suffix), headers))
                    _collect_tmdb_imgs(obj2, ("logo",), scope, series_logos)
                    _collect_tmdb_imgs(obj2, ("backdrop",), scope, series_backdrops)
                except Exception as exc:  # noqa: BLE001
                    print("art %s %s series logos failed: %s" % (t["kind"], t["id"], type(exc).__name__), flush=True)

            poster_rows = [r for r in season_rows if r[1] == "poster"]
            backdrop_rows = [r for r in season_rows if r[1] == "backdrop"] or series_backdrops
            with db:
                if poster_rows:
                    db.execute("DELETE FROM paths WHERE scope=? AND category='poster'", (scope,))
                    db.executemany(
                        "INSERT OR REPLACE INTO paths(scope,category,lang,path,w,h,vote,votes) VALUES(?,?,?,?,?,?,?,?)",
                        poster_rows,
                    )
                if backdrop_rows:
                    db.execute("DELETE FROM paths WHERE scope=? AND category='backdrop'", (scope,))
                    db.executemany(
                        "INSERT OR REPLACE INTO paths(scope,category,lang,path,w,h,vote,votes) VALUES(?,?,?,?,?,?,?,?)",
                        backdrop_rows,
                    )
                if series_logos:
                    db.execute("DELETE FROM paths WHERE scope=? AND category='logo'", (scope,))
                    db.executemany(
                        "INSERT OR REPLACE INTO paths(scope,category,lang,path,w,h,vote,votes) VALUES(?,?,?,?,?,?,?,?)",
                        series_logos,
                    )
            kept_n = len(poster_rows) + len(backdrop_rows) + len(series_logos)
            rows.append({"kind": t["kind"], "id": t["id"], "season": t["season"], "images": kept_n})
            time.sleep(0.02)
            continue
        else:
            try:
                obj = json.loads(fetch(_tmdb_images_url(t, suffix), headers))
            except Exception as exc:  # noqa: BLE001
                print("art %s %s failed: %s" % (t["kind"], t["id"], type(exc).__name__), flush=True)
                continue
            _collect_tmdb_imgs(obj, IMG_CAT + ("logo",), scope, keep)

        # 仅成功请求才合并写入；缺失语言保留导入的旧路径，不清空既有图片
        merge()
        rows.append({"kind": t["kind"], "id": t["id"], "season": t["season"], "images": len(keep)})
        time.sleep(0.02)
    return rows


def load_meta_payload(db: sqlite3.Connection, bgm: int, kind: str):
    row = meta_row(db, bgm, kind)
    if not row:
        return None
    try:
        return json.loads(row[0])
    except ValueError:
        return None


RATINGS_TTL = 30 * 86400
_MAL_LAST = [0.0]
_ANILIST_LAST = [0.0]


def _round1(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, 1) if f > 0 else None


def _rating_row(db: sqlite3.Connection, bgm: int) -> dict | None:
    try:
        row = db.execute(
            "SELECT tmdb, tmdb_votes, mal, mal_id, anilist, anilist_id, updated_at FROM ratings WHERE bgm=?",
            (bgm,),
        ).fetchone()
    except sqlite3.OperationalError:
        return None
    if not row:
        return None
    return {
        "tmdb": row[0], "tmdb_votes": row[1], "mal": row[2], "mal_id": row[3],
        "anilist": row[4], "anilist_id": row[5], "updated_at": row[6],
    }


def ratings_payload(db: sqlite3.Connection, bgm: int, subject=None) -> dict:
    subj = subject if subject is not None else (load_meta_payload(db, bgm, "subject") or {})
    bgm_score = _round1((subj.get("rating") or {}).get("score"))
    row = _rating_row(db, bgm) or {}
    return {
        "bgm": bgm_score,
        "tmdb": _round1(row.get("tmdb")),
        "mal": _round1(row.get("mal")),
        "anilist": int(row["anilist"]) if row.get("anilist") else None,
    }


def _anilist_search(title: str, year: int) -> dict | None:
    if not title:
        return None
    query = (
        "query($s:String){Page(perPage:6){media(search:$s,type:ANIME){"
        "id idMal averageScore seasonYear startDate{year} "
        "title{romaji native english} coverImage{extraLarge large} bannerImage}}}"
    )
    data = None
    for attempt in range(3):
        gap = time.monotonic() - _ANILIST_LAST[0]
        if gap < 2.05:
            time.sleep(2.05 - gap)
        _ANILIST_LAST[0] = time.monotonic()
        try:
            data = post_json("https://graphql.anilist.co", {"query": query, "variables": {"s": title}})
            break
        except Exception:  # noqa: BLE001
            if attempt == 2:
                raise
            time.sleep(4 + attempt * 4)
    media = ((data or {}).get("data") or {}).get("Page") or {}
    media = media.get("media") or []
    best = None
    for m in media:
        y = m.get("seasonYear") or ((m.get("startDate") or {}).get("year"))
        try:
            dist = abs(int(y) - year) if (y and year) else 9
        except (TypeError, ValueError):
            dist = 9
        key = (dist, 0 if m.get("averageScore") else 1)
        if best is None or key < best[0]:
            best = (key, m)
    return best[1] if best else None


def _anilist_lookup(title: str, year: int) -> tuple[int | None, int | None, int | None]:
    """按标题在 AniList 找年份最接近的一部：返回 (anilist_id, id_mal, average_score)。"""
    m = _anilist_search(title, year)
    if not m:
        return None, None, None
    return m.get("id"), m.get("idMal"), m.get("averageScore")


def _anilist_media_row(db: sqlite3.Connection, bgm: int) -> dict:
    try:
        row = db.execute(
            "SELECT anilist_id, score, cover_url, banner_url, title_romaji, title_native, title_english, updated_at "
            "FROM anilist_media WHERE bgm=?", (bgm,)
        ).fetchone()
    except sqlite3.OperationalError:
        return {}
    if not row:
        return {}
    keys = ("anilist_id", "score", "cover_url", "banner_url", "title_romaji", "title_native", "title_english", "updated_at")
    return dict(zip(keys, row))


def _save_anilist_media(db: sqlite3.Connection, bgm: int, m: dict, now: int) -> None:
    titles = m.get("title") or {}
    cover = m.get("coverImage") or {}
    cover_url = cover.get("extraLarge") or cover.get("large") or ""
    banner_url = m.get("bannerImage") or ""
    try:
        with db:
            db.execute(
                "INSERT OR REPLACE INTO anilist_media(bgm, anilist_id, score, cover_url, banner_url, "
                "title_romaji, title_native, title_english, updated_at) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    bgm, m.get("id"), m.get("averageScore"),
                    cover_url if isinstance(cover_url, str) else "",
                    banner_url if isinstance(banner_url, str) else "",
                    titles.get("romaji") or "", titles.get("native") or "", titles.get("english") or "",
                    now,
                ),
            )
    except sqlite3.OperationalError:
        pass


def _mal_score(mal_id: int):
    """MAL 评分：Jikan 在本机不可达，直接抓 myanimelist.net 条目页里的 ratingValue。"""
    if not mal_id:
        return None
    try:
        html = fetch(
            "https://myanimelist.net/anime/%d" % int(mal_id),
            headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"},
            timeout=20,
        ).decode("utf-8", "ignore")
    except Exception:  # noqa: BLE001
        return None
    m = re.search(r'ratingValue[^>]*>\s*([0-9]+(?:\.[0-9]+)?)\s*<', html)
    if not m:
        return None
    try:
        return _round1(float(m.group(1)))
    except ValueError:
        return None


def collect_ratings(db: sqlite3.Connection, bgm: int, suffix: str, headers: dict, now: int, ttl: int = RATINGS_TTL, force: bool = False) -> dict:
    """采集 TMDB / AniList / MAL 评分（30 天缓存；失败保留旧值、不阻塞采集）。"""
    row = _rating_row(db, bgm) or {}
    if row and not force and ttl and row.get("updated_at"):
        age = now - int(row.get("updated_at") or 0)
        if age < ttl and (row.get("anilist") is not None or age < 86400) and _anilist_media_row(db, bgm).get("anilist_id"):
            return row
    tmdb = row.get("tmdb"); tmdb_votes = row.get("tmdb_votes")
    mal = row.get("mal"); mal_id = row.get("mal_id")
    anilist = row.get("anilist"); anilist_id = row.get("anilist_id")
    if (suffix or headers) and (tmdb is None or force):
        try:
            for t in tmdb_targets(db, bgm):
                url = _tmdb_url_with_auth("%s%s/%s" % (TMDB, t["kind"], t["id"]), suffix or "")
                data = json.loads(fetch(url, headers=headers, timeout=20))
                v = _round1(data.get("vote_average"))
                if v:
                    tmdb = v
                    tmdb_votes = int(data.get("vote_count") or 0)
                    break
        except Exception as exc:  # noqa: BLE001
            print("ratings tmdb %s failed: %s" % (bgm, type(exc).__name__), flush=True)
    subj = load_meta_payload(db, bgm, "subject") or {}
    title = subj.get("name") or subj.get("name_cn") or ""
    try:
        year = int((subj.get("date") or "0")[:4])
    except ValueError:
        year = 0
    amedia_before = _anilist_media_row(db, bgm)
    if (anilist is None or force or not amedia_before.get("anilist_id")) and title:
        variants = [title]
        for pat in (
            r"(第\s*\d+\s*[期季]|Season\s*\d+|S\d{1,2}|\s+(?:II|III|IV|V|2|3|4))\s*$",
            r"(?:II|III|IV|V|Ⅱ|Ⅲ)$",
        ):
            stripped = re.sub(pat, "", title).strip()
            if stripped and stripped not in variants:
                variants.append(stripped)
        cn = subj.get("name_cn")
        if cn and cn not in variants:
            variants.append(cn)
        for q in variants:
            try:
                media = _anilist_search(q, year)
                if media:
                    if media.get("id"):
                        anilist_id = media.get("id")
                    if media.get("idMal"):
                        mal_id = media.get("idMal")
                    if media.get("averageScore"):
                        anilist = int(media["averageScore"])
                    _save_anilist_media(db, bgm, media, now)
                if anilist is not None:
                    break
            except Exception as exc:  # noqa: BLE001
                print("ratings anilist %s failed: %s" % (bgm, type(exc).__name__), flush=True)
                break
    if mal_id and (mal is None or force):
        gap = time.monotonic() - _MAL_LAST[0]
        if gap < 0.6:
            time.sleep(0.6 - gap)
        _MAL_LAST[0] = time.monotonic()
        s = _mal_score(mal_id)
        if s:
            mal = s
    upd = now if (tmdb or mal or anilist) else 0
    db.execute(
        "INSERT OR REPLACE INTO ratings(bgm, tmdb, tmdb_votes, mal, mal_id, anilist, anilist_id, updated_at) VALUES(?,?,?,?,?,?,?,?)",
        (bgm, tmdb, tmdb_votes, mal, mal_id, anilist, anilist_id, upd),
    )
    db.commit()
    return {"tmdb": tmdb, "mal": mal, "anilist": anilist}


def _logo_lang_rank(lang: str) -> int:
    return 0 if lang == "ja" else (1 if lang == "en" else (2 if not lang else 3))


def _pick_logos(db: sqlite3.Connection, targets: list[dict]) -> list[dict]:
    """TMDB 标题 LOGO：日语优先（ja > en > 无语言 > 其他），同语言按票数、尺寸。"""
    _ensure_path_vote_columns(db)
    seen: dict[str, dict] = {}
    for t in targets or []:
        scope = "%s/%d" % (t["kind"], t["id"])
        if t.get("season") is not None and t["season"] >= 0:
            scope += "/season/%d" % t["season"]
        try:
            rows = db.execute(
                "SELECT lang, path, w, h, COALESCE(vote,0), COALESCE(votes,0) FROM paths WHERE scope=? AND category='logo'",
                (scope,),
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for lang, path, w, h, vote, votes in rows:
            if not path or path in seen:
                continue
            seen[path] = {
                "lang": lang or "",
                "path": path,
                "w": int(w or 0),
                "h": int(h or 0),
                "scope": scope,
                "vote": float(vote or 0),
                "votes": int(votes or 0),
            }
    rows = sorted(
        seen.values(),
        key=lambda r: (_logo_lang_rank(r["lang"]), -r["vote"], -r["votes"], -(r["w"] * r["h"])),
    )
    return [
        {"lang": r["lang"], "path": r["path"], "w": r["w"], "h": r["h"], "scope": r["scope"]}
        for r in rows[:6]
    ]


def build_group_rank(db: sqlite3.Connection | None = None) -> dict:
    """扫 state/releases/*.json 聚合字幕组 / 分辨率 / 字幕统计 → state/cache/group_rank.json。"""
    groups: dict[str, dict] = {}
    res_count: dict[str, int] = {}
    sub_count: dict[str, int] = {}
    total_releases = 0
    files = sorted(RELEASES_DIR.glob("*.json")) if RELEASES_DIR.exists() else []
    for path in files:
        if not path.stem.isdigit():
            continue
        try:
            data = json.loads(path.read_text("utf-8"))
        except (OSError, ValueError):
            continue
        seen_here = set()
        for it in data.get("items") or []:
            total_releases += 1
            res = str(it.get("resolution") or "").strip()
            # 规则只支持 1080p / 720p，其余分辨率不进入统计选项
            if res in ("1080p", "720p"):
                res_count[res] = res_count.get(res, 0) + 1
            for sub in str(it.get("subtitle") or "").split(","):
                tok = sub.strip().upper()
                if tok:
                    sub_count[tok] = sub_count.get(tok, 0) + 1
            g = (it.get("group") or "").strip()
            if not g:
                continue
            row = groups.setdefault(g, {"group": g, "series": 0, "releases": 0, "latest": 0})
            row["releases"] += 1
            seen_here.add(g)
            ts = _parse_pub(it.get("pub"))
            if ts > row["latest"]:
                row["latest"] = ts
        for g in seen_here:
            groups[g]["series"] += 1
    items = sorted(groups.values(), key=lambda r: (-r["series"], -r["releases"], r["group"]))
    resolutions = [{"value": k, "count": v} for k, v in sorted(res_count.items(), key=lambda kv: (-kv[1], kv[0]))]
    subtitles = [{"value": k, "count": v} for k, v in sorted(sub_count.items(), key=lambda kv: (-kv[1], kv[0]))]
    payload = {
        "generated_at": int(time.time()),
        "items": items,
        "resolutions": resolutions,
        "subtitles": subtitles,
        "total_releases": total_releases,
    }
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CACHE_DIR / ".group_rank.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, CACHE_DIR / "group_rank.json")
    return {"files": len(files), "groups": len(items)}


GENRE_ALLOW = {
    "热血", "冒险", "奇幻", "战斗", "喜剧", "搞笑", "恋爱", "校园", "科幻", "机战", "悬疑", "推理",
    "治愈", "日常", "运动", "音乐", "历史", "战争", "恐怖", "猎奇", "后宫", "百合", "乙女", "群像",
    "青春", "成长", "魔法", "超能力", "异世界", "穿越", "竞技", "偶像", "美食", "职场", "萌", "萌系",
    "少年", "少女", "青年", "儿童", "家庭", "剧情", "动作", "惊悚", "犯罪", "灾难", "军事", "政治",
    "温情", "催泪", "致郁", "沙雕", "泡面番", "励志", "都市", "古装", "武侠", "仙侠", "特摄", "短片",
    "竞技体育", "校园恋爱", "恋爱喜剧", "悬疑推理", "奇幻冒险", "治愈系", "黑暗", "黑暗奇幻", "青春校园",
    "action", "adventure", "comedy", "drama", "fantasy", "romance", "sci-fi", "science fiction",
    "slice of life", "sports", "supernatural", "mystery", "horror", "music", "mecha", "school",
    "shounen", "seinen", "shoujo", "josei", "historical", "military", "psychological", "thriller",
    "crime", "family", "kids", "ecchi", "harem", "isekai",
}
GENRE_BLOCK = {
    "动画", "动漫", "番剧", "アニメ", "animation", "anime", "日本", "日漫", "日本动画", "国产", "国漫",
    "中国", "欧美", "美国", "tv", "web", "ova", "oad", "剧场版", "电影", "漫画改", "小说改", "原创",
    "游戏改", "轻小说改", "影视改", "书籍", "三次元",
}


def _genre_norm(s) -> str:
    return re.sub(r"[\s\W_]+", "", str(s or "").lower(), flags=re.UNICODE)


def _bgm_genres(subject: dict) -> list[str]:
    """Bangumi 标签里挑出真正的「类型」（按热度降序，最多 3 个，过长/动画/人名等非类型过滤掉）。"""
    names = {_genre_norm(subject.get(k)) for k in ("name", "name_cn")} - {""}
    rows: list[tuple[int, str]] = []
    for t in subject.get("tags") or []:
        if not isinstance(t, dict):
            continue
        name = str(t.get("name") or "").strip()
        if not name or len(name) > 6:
            continue
        low = name.lower()
        if low in GENRE_BLOCK or _genre_norm(name) in names:
            continue
        if low not in GENRE_ALLOW:
            continue
        try:
            cnt = int(t.get("count") or 0)
        except (TypeError, ValueError):
            cnt = 0
        rows.append((cnt, name))
    rows.sort(key=lambda x: (-x[0], x[1]))
    out: list[str] = []
    for _, name in rows:
        if name not in out:
            out.append(name)
        if len(out) >= 3:
            break
    return out


def tmdb_genre_names(db: sqlite3.Connection, targets: list[dict], suffix: str, headers: dict) -> list[str]:
    """从 TMDB 详情接口读类型（zh-CN），按 (kind, id) 缓存 30 天。"""
    if not (suffix or headers):
        return []
    out: list[str] = []
    now = int(time.time())
    for t in targets or []:
        kind = str(t.get("kind") or "")
        try:
            tid = int(t.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if kind not in ("tv", "movie") or tid <= 0:
            continue
        names: list[str] = []
        try:
            row = db.execute("SELECT payload, fetched_at FROM tmdb_genres WHERE kind=? AND tmdb_id=?", (kind, tid)).fetchone()
        except sqlite3.OperationalError:
            row = None
        if row and now - int(row[1] or 0) < 30 * 86400:
            try:
                names = json.loads(row[0]) or []
            except (TypeError, ValueError):
                names = []
        else:
            try:
                obj = json.loads(fetch(_tmdb_url_with_auth("%s%s/%d?language=zh-CN" % (TMDB, kind, tid), suffix), headers))
                names = [
                    str(g.get("name") or "").strip()
                    for g in (obj.get("genres") or [])
                    if isinstance(g, dict) and g.get("name")
                ]
                with db:
                    db.execute(
                        "INSERT OR REPLACE INTO tmdb_genres(kind,tmdb_id,payload,fetched_at) VALUES(?,?,?,?)",
                        (kind, tid, json.dumps(names, ensure_ascii=False), now),
                    )
                time.sleep(0.04)
            except Exception:  # noqa: BLE001
                names = []
        for n in names:
            if not n or n.lower() in GENRE_BLOCK or n in out:
                continue
            out.append(n)
    return out


def genres_for(db: sqlite3.Connection, subject: dict, targets: list[dict]) -> list[str]:
    """类型来源：Bangumi 标签里筛出的类型优先；没有可用类型时回退 TMDB 类型（过滤「动画」）。"""
    bgm = _bgm_genres(subject)
    if bgm:
        return bgm
    suffix, headers = tmdb_auth()
    if not (suffix or headers):
        return []
    out: list[str] = []
    for n in tmdb_genre_names(db, targets, suffix, headers):
        n = str(n).strip()
        if n and n.lower() not in GENRE_BLOCK and n not in out:
            out.append(n)
        if len(out) >= 3:
            break
    return out


_ALLOW_SUMMARY_FETCH = True


def _primary_art_targets(targets: list[dict], subject: dict | None = None) -> list[dict]:
    """一部作品映射到多个 TMDB 季/电影时，封面只取主季，避免把不同季度候选混在一起。"""
    targets = [t for t in (targets or []) if t.get("kind") in ("tv", "movie")]
    if len(targets) <= 1:
        return targets
    wanted = None
    if isinstance(subject, dict):
        for text in (subject.get("name_cn"), subject.get("name")):
            wanted = _season_from_text(str(text or ""))
            if wanted:
                break
    tv = [t for t in targets if t["kind"] == "tv"]
    if wanted:
        for t in tv:
            if t.get("season") is not None and int(t["season"]) == wanted:
                return [t]
    tv_pos = sorted(
        (t for t in tv if t.get("season") is not None and int(t["season"]) >= 1),
        key=lambda t: int(t["season"]),
    )
    if tv_pos:
        return [tv_pos[0]]
    if tv:
        return [sorted(tv, key=lambda t: int(t.get("season") if t.get("season") is not None else 0))[0]]
    movies = [t for t in targets if t["kind"] == "movie"]
    return movies[:1]


def export_one(db: sqlite3.Connection, bgm: int, *, fetch_summary: bool | None = None) -> None:
    META_DIR.mkdir(parents=True, exist_ok=True)
    subject = load_meta_payload(db, bgm, "subject") or {}
    chars = load_meta_payload(db, bgm, "characters") or []
    persons = load_meta_payload(db, bgm, "persons") or []
    rels = load_meta_payload(db, bgm, "relations") or []
    targets = tmdb_targets(db, bgm)
    art_targets = _primary_art_targets(targets, subject)
    _ensure_path_vote_columns(db)
    images: dict[str, list[dict]] = {}
    for t in art_targets:
        scope = "%s/%d" % (t["kind"], t["id"])
        if t["season"] is not None and t["season"] >= 0:
            scope += "/season/%d" % t["season"]
        for cat in IMG_CAT:
            try:
                rows = db.execute(
                    "SELECT lang, path, w, h, COALESCE(vote,0), COALESCE(votes,0) FROM paths WHERE scope=? AND category=?",
                    (scope, cat),
                ).fetchall()
            except sqlite3.OperationalError:
                rows = []
            rows = sorted([r for r in rows if r[1]], key=lambda r: _art_key(cat, r))
            if rows:
                images.setdefault(cat, []).extend(
                    [
                        {"lang": r[0] or "", "path": r[1], "w": int(r[2] or 0), "h": int(r[3] or 0),
                         "vote": float(r[4] or 0), "votes": int(r[5] or 0), "scope": scope}
                        for r in rows
                    ]
                )
    logos = _pick_logos(db, art_targets)
    if logos:
        images["logo"] = logos
    cover_choices: dict[str, dict[str, list[dict]]] = {"poster": {}, "backdrop": {}}
    for cat in ("poster", "backdrop"):
        for x in sorted(
            images.get(cat) or [],
            key=lambda r: _art_key(cat, (r.get("lang", ""), r.get("path", ""), r.get("w", 0),
                                        r.get("h", 0), r.get("vote", 0), r.get("votes", 0))),
        ):
            lang = x.get("lang") or ""
            bucket = cover_choices[cat].setdefault(lang, [])
            if len(bucket) < 10:
                bucket.append({k: x.get(k) for k in ("path", "w", "h", "vote", "votes", "scope")})
    amedia = _anilist_media_row(db, bgm)
    suffix, headers = tmdb_auth()
    if fetch_summary is None:
        fetch_summary = _ALLOW_SUMMARY_FETCH
    summary_zh, summary_source = resolve_summary_zh(db, subject, targets, suffix, headers, fetch=fetch_summary)
    try:
        with db:
            db.execute(
                "INSERT OR REPLACE INTO summary_cache(bgm,summary_zh,source,updated_at) VALUES(?,?,?,?)",
                (bgm, summary_zh, summary_source, int(time.time())),
            )
    except sqlite3.OperationalError:
        pass
    payload = {
        "bgm": bgm,
        "updated_at": int(time.time()),
        "name": subject.get("name"),
        "name_cn": subject.get("name_cn"),
        "summary_zh": summary_zh,
        "summary_source": summary_source,
        "subject": subject,
        "characters": chars,
        "persons": persons,
        "relations": rels,
        "tmdb": targets,
        "mikan": mikan_ids(db, bgm),
        "images": images,
        "cover_choices": cover_choices,
        "genres": genres_for(db, subject, targets),
        "ratings": ratings_payload(db, bgm, subject),
        "anilist_id": amedia.get("anilist_id"),
        "poster_anilist": amedia.get("cover_url") or None,
        "backdrop_anilist": amedia.get("banner_url") or None,
    }
    path = META_DIR / ("%d.json" % bgm)
    tmp = META_DIR / (".%d.tmp" % bgm)
    tmp.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


_KANA_RE = re.compile(r"[\u3040-\u30ff\u31f0-\u31ff]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")


def _looks_chinese(text: str) -> bool:
    """判断文本是否已经是中文简介：有足够中文字符且没有日文假名。"""
    raw = (text or "").strip()
    if not raw:
        return False
    cjk = len(_CJK_RE.findall(raw))
    kana = len(_KANA_RE.findall(raw))
    if cjk < 4:
        return False
    return kana <= max(1, int(cjk * 0.03))


def _norm_summary(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def tmdb_overview_zh(db: sqlite3.Connection, targets: list[dict], suffix: str, headers: dict) -> str:
    """从 TMDB zh-CN 详情读取中文简介；结果（含无中文结果）缓存 30 天，失败由网络层退避。"""
    now = int(time.time())
    for t in targets or []:
        kind = str(t.get("kind") or "")
        try:
            tid = int(t.get("id") or 0)
        except (TypeError, ValueError):
            continue
        if kind not in ("tv", "movie") or tid <= 0:
            continue
        cached = None
        try:
            row = db.execute(
                "SELECT overview, fetched_at FROM tmdb_overview WHERE kind=? AND tmdb_id=? AND lang='zh-CN'",
                (kind, tid),
            ).fetchone()
            if row and now - int(row[1] or 0) < 30 * 86400:
                cached = row[0] or ""
        except sqlite3.OperationalError:
            cached = None
        if cached is None:
            if not (suffix or headers):
                continue
            try:
                obj = json.loads(fetch(_tmdb_url_with_auth("%s%s/%d?language=zh-CN" % (TMDB, kind, tid), suffix), headers))
                raw = str(obj.get("overview") or "").strip() if isinstance(obj, dict) else ""
                cached = raw if _looks_chinese(raw) else ""
                with db:
                    db.execute(
                        "INSERT OR REPLACE INTO tmdb_overview(kind,tmdb_id,lang,overview,fetched_at) VALUES(?,?,?,?,?)",
                        (kind, tid, "zh-CN", cached, now),
                    )
            except Exception:  # noqa: BLE001
                continue
        if cached and _looks_chinese(cached):
            return _norm_summary(cached)
    return ""


def resolve_summary_zh(db: sqlite3.Connection, subject: dict, targets: list[dict], suffix: str, headers: dict,
                       *, fetch: bool = True) -> tuple[str, str]:
    """返回 (中文简介, 来源)；没有中文来源时中文简介为空字符串，由前端回退原文。"""
    raw = _norm_summary(subject.get("summary") or "")
    if _looks_chinese(raw):
        return raw, "bangumi"
    zh = tmdb_overview_zh(db, targets, suffix if fetch else "", headers if fetch else {})
    if zh:
        return zh, "tmdb"
    return "", "original"


def _summary_needs_zh(subject: dict) -> bool:
    raw = _norm_summary(subject.get("summary") or "")
    return bool(raw) and not _looks_chinese(raw)


def backfill_summaries(db: sqlite3.Connection, suffix: str, headers: dict, *, limit: int = 60,
                       deadline: float | None = None) -> int:
    """为旧 metadata 分批补齐中文简介：优先 scope.json（用户最近访问）与在播番，再按 meta 修改时间倒序。"""
    if not (suffix or headers):
        return 0
    now = int(time.time())
    ordered: list[int] = []
    seen: set[int] = set()

    def add(v) -> None:
        try:
            v = int(v)
        except (TypeError, ValueError):
            return
        if v > 0 and v not in seen and (META_DIR / ("%d.json" % v)).is_file():
            seen.add(v)
            ordered.append(v)

    try:
        raw_scope = json.loads(SCOPE_FILE.read_text("utf-8"))
        if isinstance(raw_scope, dict):
            raw_scope = raw_scope.get("bgm") or raw_scope.get("items") or []
        for v in raw_scope if isinstance(raw_scope, list) else []:
            add(v)
    except (OSError, ValueError):
        pass
    try:
        for (v,) in db.execute("SELECT bgm FROM scope ORDER BY bgm").fetchall():
            add(v)
    except sqlite3.OperationalError:
        pass
    try:
        airing_ids = [int(r[0]) for r in db.execute("SELECT bgm FROM airing ORDER BY weekday, bgm").fetchall()]
    except sqlite3.OperationalError:
        airing_ids = []
    for v in airing_ids:
        add(v)
    try:
        files = sorted(META_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        files = []
    for p in files:
        if p.stem.isdigit():
            add(int(p.stem))
    changed = 0
    checked = 0
    for bgm in ordered:
        if changed >= limit or checked >= 160 or (deadline is not None and time.monotonic() > deadline):
            break
        try:
            row = db.execute("SELECT checked_at FROM summary_checks WHERE bgm=?", (bgm,)).fetchone()
            if row and now - int(row[0] or 0) < 30 * 86400:
                continue
            meta_path = META_DIR / ("%d.json" % bgm)
            payload = json.loads(meta_path.read_text("utf-8"))
            subject = payload.get("subject") or {}
            if payload.get("summary_zh") or not _summary_needs_zh(subject):
                continue
            checked += 1
            targets = tmdb_targets(db, bgm)
            zh = tmdb_overview_zh(db, targets, suffix, headers) if targets else ""
            with db:
                db.execute(
                    "INSERT OR REPLACE INTO summary_checks(bgm,checked_at,result) VALUES(?,?,?)",
                    (bgm, now, "zh" if zh else "none"),
                )
            if zh:
                export_one(db, bgm)
                changed += 1
        except (OSError, ValueError, sqlite3.Error):
            continue
    return changed


def _art_backfill_one(bgm: int, suffix: str, headers: dict, now: int) -> bool:
    try:
        conn = db_rw()
    except Exception:  # noqa: BLE001
        return False
    try:
        row = conn.execute("SELECT checked_at FROM art_checks WHERE bgm=?", (bgm,)).fetchone()
        if row and now - int(row[0] or 0) < IMG_TTL_AIRING:
            return False
        targets = tmdb_targets(conn, bgm)
        if targets:
            tmdb_images(conn, bgm, targets, suffix, headers)
            export_one(conn, bgm, fetch_summary=False)
        with conn:
            conn.execute("INSERT OR REPLACE INTO art_checks(bgm,checked_at) VALUES(?,?)", (bgm, now))
        return True
    except Exception as exc:  # noqa: BLE001
        print("art backfill %s failed: %s" % (bgm, type(exc).__name__), flush=True)
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def art_backfill(db: sqlite3.Connection, suffix: str, headers: dict, *, limit: int = 20,
                 deadline: float | None = None, workers: int = 1) -> int:
    """有 TMDB Key 时按 scope 分批刷新图片（合并写入，缺少语言保留旧路径）；无 Key 直接跳过。"""
    if not (suffix or headers):
        return 0
    now = int(time.time())
    processed = 0
    try:
        ids = [int(r[0]) for r in db.execute("SELECT bgm FROM scope ORDER BY bgm").fetchall()]
    except sqlite3.OperationalError:
        return 0
    if workers > 1 and limit > 0:
        from concurrent.futures import ThreadPoolExecutor, as_completed
        try:
            checked = {int(b): int(ts or 0) for b, ts in db.execute("SELECT bgm, checked_at FROM art_checks").fetchall()}
        except sqlite3.OperationalError:
            checked = {}
        todo = [b for b in ids if not (checked.get(b) and now - checked[b] < IMG_TTL_AIRING)][:limit]
        with ThreadPoolExecutor(max_workers=max(1, min(workers, 6))) as ex:
            futs = [ex.submit(_art_backfill_one, b, suffix, headers, now) for b in todo]
            for f in as_completed(futs):
                if deadline is not None and time.monotonic() > deadline:
                    break
                if f.result():
                    processed += 1
        return processed
    for bgm in ids:
        if processed >= limit or (deadline is not None and time.monotonic() > deadline):
            break
        if _art_backfill_one(bgm, suffix, headers, now):
            processed += 1
    return processed


def _art_fill_missing_one(bgm: int, suffix: str, headers: dict) -> bool:
    try:
        conn = db_rw()
    except Exception:  # noqa: BLE001
        return False
    try:
        targets = tmdb_targets(conn, bgm)
        if targets and (suffix or headers):
            tmdb_images(conn, bgm, targets, suffix, headers)
        export_one(conn, bgm, fetch_summary=False)
        return True
    except Exception as exc:  # noqa: BLE001
        print("art fill %s failed: %s" % (bgm, type(exc).__name__), flush=True)
        return False
    finally:
        try:
            conn.close()
        except Exception:
            pass


def art_fill_missing(db: sqlite3.Connection, suffix: str, headers: dict, *, limit: int = 200,
                     deadline: float | None = None, workers: int = 4) -> int:
    """只补齐缺失 poster/backdrop 的作品，避免全量重复刷新阻塞首次补齐。"""
    try:
        ids = [int(r[0]) for r in db.execute("SELECT bgm FROM scope ORDER BY bgm").fetchall()]
    except sqlite3.OperationalError:
        return 0
    missing: list[int] = []
    for bgm in ids:
        if len(missing) >= limit:
            break
        try:
            payload = json.loads((META_DIR / ("%d.json" % bgm)).read_text("utf-8"))
        except (OSError, ValueError):
            continue
        imgs = payload.get("images") if isinstance(payload.get("images"), dict) else {}
        has_p = bool(imgs.get("poster")) or bool(payload.get("poster_anilist"))
        has_b = bool(imgs.get("backdrop")) or bool(payload.get("backdrop_anilist"))
        if not has_p or not has_b:
            missing.append(bgm)
    if not missing:
        return 0
    from concurrent.futures import ThreadPoolExecutor, as_completed
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, min(workers, 6))) as ex:
        futs = [ex.submit(_art_fill_missing_one, b, suffix, headers) for b in missing]
        for f in as_completed(futs):
            if deadline is not None and time.monotonic() > deadline:
                break
            if f.result():
                done += 1
    return done


def _summary_fill_one(bgm: int, suffix: str, headers: dict, now: int) -> tuple[int, int]:
    try:
        conn = db_rw()
    except Exception:  # noqa: BLE001
        return 0, 0
    try:
        row = conn.execute("SELECT checked_at FROM summary_checks WHERE bgm=?", (bgm,)).fetchone()
        if row and now - int(row[0] or 0) < 30 * 86400:
            return 0, 0
        payload = json.loads((META_DIR / ("%d.json" % bgm)).read_text("utf-8"))
        subject = payload.get("subject") or {}
        if payload.get("summary_zh") or not _summary_needs_zh(subject):
            return 0, 0
        targets = tmdb_targets(conn, bgm)
        zh = tmdb_overview_zh(conn, targets, suffix, headers) if targets else ""
        with conn:
            conn.execute(
                "INSERT OR REPLACE INTO summary_checks(bgm,checked_at,result) VALUES(?,?,?)",
                (bgm, now, "zh" if zh else "none"),
            )
        if zh:
            export_one(conn, bgm)
            return 1, 1
        return 0, 1
    except Exception:  # noqa: BLE001
        return 0, 0
    finally:
        try:
            conn.close()
        except Exception:
            pass


def summaries_fill_missing(db: sqlite3.Connection, suffix: str, headers: dict, *, limit: int = 200,
                           deadline: float | None = None, workers: int = 6) -> tuple[int, int]:
    """并行为尚需中文简介且未检查的作品调用 TMDB zh-CN，直到补齐队列为空。"""
    if not (suffix or headers):
        return 0, 0
    now = int(time.time())
    try:
        ids = [int(r[0]) for r in db.execute("SELECT bgm FROM scope ORDER BY bgm").fetchall()]
        checked = {int(b): int(ts or 0) for b, ts in db.execute("SELECT bgm, checked_at FROM summary_checks").fetchall()}
        zh_done = {int(b) for (b,) in db.execute("SELECT bgm FROM summary_cache WHERE summary_zh != ''").fetchall()}
    except sqlite3.OperationalError:
        return 0, 0
    queue: list[int] = []
    for bgm in ids:
        if len(queue) >= limit:
            break
        if bgm in zh_done or (checked.get(bgm) and now - checked[bgm] < 30 * 86400):
            continue
        try:
            payload = json.loads((META_DIR / ("%d.json" % bgm)).read_text("utf-8"))
        except (OSError, ValueError):
            continue
        if payload.get("summary_zh"):
            continue
        if _summary_needs_zh(payload.get("subject") or {}):
            queue.append(bgm)
    if not queue:
        return 0, 0
    from concurrent.futures import ThreadPoolExecutor, as_completed
    changed = checked_n = 0
    with ThreadPoolExecutor(max_workers=max(1, min(workers, 8))) as ex:
        futs = [ex.submit(_summary_fill_one, b, suffix, headers, now) for b in queue]
        for f in as_completed(futs):
            if deadline is not None and time.monotonic() > deadline:
                break
            c, k = f.result()
            changed += c
            checked_n += k
    return changed, checked_n


def anilist_backfill(db: sqlite3.Connection, *, limit: int = 40, deadline: float | None = None) -> int:
    """为缺少 TMDB 海报/横图且尚无 AniList 媒体的作品补齐 AniList 同类型图片。"""
    done = 0
    try:
        ids = [int(r[0]) for r in db.execute("SELECT bgm FROM scope ORDER BY bgm").fetchall()]
    except sqlite3.OperationalError:
        return 0
    for bgm in ids:
        if done >= limit or (deadline is not None and time.monotonic() > deadline):
            break
        if _anilist_media_row(db, bgm).get("anilist_id"):
            continue
        try:
            payload = json.loads((META_DIR / ("%d.json" % bgm)).read_text("utf-8"))
        except (OSError, ValueError):
            continue
        imgs = payload.get("images") if isinstance(payload.get("images"), dict) else {}
        if imgs.get("poster") and imgs.get("backdrop"):
            continue
        subject = payload.get("subject") or {}
        title = subject.get("name") or subject.get("name_cn") or ""
        if not title:
            continue
        try:
            year = int((subject.get("date") or "0")[:4])
        except (TypeError, ValueError):
            year = 0
        try:
            media = _anilist_search(title, year)
            if media and media.get("id"):
                _save_anilist_media(db, bgm, media, int(time.time()))
                export_one(db, bgm, fetch_summary=False)
                done += 1
        except Exception as exc:  # noqa: BLE001
            print("anilist backfill %s failed: %s" % (bgm, type(exc).__name__), flush=True)
    return done


def catchup(seconds: int = 600) -> None:
    """一次性补齐（运维命令）：简介检查 + 图片刷新 + AniList 图片兜底直到全部检查完或无进展。"""
    db = db_rw()
    bootstrap_mapping(db)
    ensure_legacy_import(db)
    load_scope(db)
    suffix, headers = tmdb_auth()
    deadline = time.monotonic() + max(30, seconds)
    while time.monotonic() < deadline:
        art_done = art_fill_missing(db, suffix, headers, limit=200, deadline=deadline, workers=4) if (suffix or headers) else 0
        summary_done, summary_checked = summaries_fill_missing(db, suffix, headers, limit=400, deadline=deadline, workers=6)
        anilist_done = 0
        if time.monotonic() < deadline:
            anilist_done = anilist_backfill(db, limit=40, deadline=deadline)
        print("catchup summary_changed=%d checked=%d art=%d anilist=%d" % (
            summary_done, summary_checked, art_done, anilist_done), flush=True)
        if art_done == 0 and summary_done == 0 and summary_checked == 0 and anilist_done == 0:
            break
    export_index(db)
    print("catchup done", flush=True)


def _pick_art(db: sqlite3.Connection, targets: list[dict]) -> tuple[str | None, str | None, str | None, str | None]:
    """从 paths 表取竖图 / 横图（无语言优先，其次 TMDB 票数、方向、尺寸）。

    额外返回无字（lang=''）的竖图 / 横图路径，供 Hero / 详情页判断叠加标题 LOGO。
    """
    _ensure_path_vote_columns(db)
    best: dict[str, str | None] = {"poster": None, "backdrop": None}
    best_key: dict[str, tuple | None] = {"poster": None, "backdrop": None}
    tl: dict[str, str | None] = {"poster": None, "backdrop": None}
    tl_key: dict[str, tuple | None] = {"poster": None, "backdrop": None}
    for t in targets or []:
        scope = "%s/%d" % (t["kind"], t["id"])
        if t.get("season") is not None and t["season"] >= 0:
            scope += "/season/%d" % t["season"]
        try:
            rows = db.execute(
                "SELECT category, lang, path, w, h, COALESCE(vote,0), COALESCE(votes,0) FROM paths "
                "WHERE scope=? AND category IN ('poster','backdrop')",
                (scope,),
            ).fetchall()
        except sqlite3.OperationalError:
            rows = []
        for cat, lang, path, w, h, vote, votes in rows:
            if cat not in best or not path:
                continue
            key = _art_key(cat, (lang, path, w, h, vote, votes))
            if best_key[cat] is None or key < best_key[cat]:
                best_key[cat] = key
                best[cat] = path
            if (lang or "") == "":
                if tl_key[cat] is None or key < tl_key[cat]:
                    tl_key[cat] = key
                    tl[cat] = path
    return best["poster"], best["backdrop"], tl["poster"], tl["backdrop"]


def _subject_region(subject: dict) -> str:
    """按 Bangumi 标签/信息框判断作品地区。

    注意「中国风 / 中华风」是题材风格标签，不代表国产；同时部分非日漫条目会同时带
    用户误加的「国产」标签（如成龙历险记），因此按 日本 > 欧美 > 国产 的明确标签
    优先级判断，且使用精确标签而非子串匹配，避免误伤 / 误判。
    """
    names: set[str] = set()
    for t in subject.get("tags") or []:
        if isinstance(t, dict) and t.get("name"):
            names.add(str(t["name"]).strip())
        elif isinstance(t, str):
            names.add(t.strip())
    jp = {"日本", "日漫", "日本动画", "日本动漫", "日本动画片"}
    other = {"欧美", "美国", "美国动画", "美漫", "欧美动画", "西方剧集", "英国", "法国", "加拿大", "韩国", "迪士尼", "漫威"}
    cn = {"国产", "国漫", "国产动画", "中国大陆", "大陆", "中国动画", "中国"}
    info_texts: list[str] = []
    for item in subject.get("infobox") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip()
        if not any(k in key for k in ("地区", "国家", "制作公司", "动画制作")):
            continue
        val = item.get("value")
        if isinstance(val, list):
            info_texts.extend(str(x.get("v") if isinstance(x, dict) else x) for x in val)
        elif val is not None:
            info_texts.append(str(val))
    joined_info = " ".join(info_texts)
    if names & jp or any(k in joined_info for k in ("日本",)):
        return "jp"
    if names & other or any(k in joined_info for k in ("美国", "欧美", "英国", "法国", "加拿大")):
        return "us"
    if names & cn or any(k in joined_info for k in ("中国", "国产")):
        return "cn"
    return ""


def export_index(db: sqlite3.Connection) -> None:
    META_DIR.mkdir(parents=True, exist_ok=True)
    items = {}
    try:
        old = json.loads((META_DIR / "index.json").read_text("utf-8"))
        items = old.get("items") or {}
    except (OSError, ValueError):
        items = {}
    airing = {int(b): int(w) for b, w in db.execute("SELECT bgm, weekday FROM airing").fetchall()}
    now = int(time.time())
    try:
        summary_map = {
            int(r[0]): (r[1] or "")
            for r in db.execute("SELECT bgm, summary_zh FROM summary_cache").fetchall()
        }
    except sqlite3.OperationalError:
        summary_map = {}
    for (bgm,) in db.execute("SELECT bgm FROM scope ORDER BY bgm").fetchall():
        if not (META_DIR / ("%d.json" % bgm)).is_file():
            continue
        subject = load_meta_payload(db, bgm, "subject") or {}
        chars_count = len(load_meta_payload(db, bgm, "characters") or [])
        rels_count = len(load_meta_payload(db, bgm, "relations") or [])
        targets = tmdb_targets(db, bgm)
        art_targets = _primary_art_targets(targets, subject)
        poster, backdrop, poster_tl, backdrop_tl = _pick_art(db, art_targets)
        lang_maps: dict[str, dict[str, str]] = {"poster": {}, "backdrop": {}}
        lang_choices: dict[str, dict[str, list[str]]] = {"poster": {}, "backdrop": {}}
        for t in art_targets:
            scope = "%s/%d" % (t["kind"], t["id"])
            if t.get("season") is not None and int(t["season"]) >= 0:
                scope += "/season/%d" % t["season"]
            for cat in ("poster", "backdrop"):
                try:
                    rows = db.execute(
                        "SELECT lang, path, w, h, COALESCE(vote,0), COALESCE(votes,0) "
                        "FROM paths WHERE scope=? AND category=? AND path IS NOT NULL",
                        (scope, cat),
                    ).fetchall()
                except sqlite3.OperationalError:
                    rows = []
                # 每种语言按方向/票数/尺寸精选前 10 张作为候选；默认第 1 张
                for row in sorted(rows, key=lambda r: _art_key(cat, r)):
                    lang = row[0] or ""
                    path = row[1]
                    if not path:
                        continue
                    if lang not in lang_maps[cat]:
                        lang_maps[cat][lang] = path
                    bucket = lang_choices[cat].setdefault(lang, [])
                    if len(bucket) < 10 and path not in bucket:
                        bucket.append(path)
        simg = subject.get("images") or {}
        bgm_cover = simg.get("large") or simg.get("medium") or simg.get("common") or None
        if not (isinstance(bgm_cover, str) and bgm_cover.startswith("http")):
            bgm_cover = None
        amedia = _anilist_media_row(db, bgm)
        al_cover = amedia.get("cover_url") or None
        al_banner = amedia.get("banner_url") or None
        score = (subject.get("rating") or {}).get("score")
        try:
            score = round(float(score), 1) if score else None
        except (TypeError, ValueError):
            score = None
        tags = [t.get("name") for t in (subject.get("tags") or [])[:6] if t.get("name")]
        summary_orig = re.sub(r"\s+", " ", subject.get("summary") or "").strip()
        summary_zh = summary_map.get(bgm) or ""
        summary = (summary_zh or summary_orig)[:220]
        eps = subject.get("eps") or subject.get("total_episodes") or None
        try:
            eps = int(eps) if eps else None
        except (TypeError, ValueError):
            eps = None
        items[str(bgm)] = {
            "bgm": bgm,
            "name": subject.get("name"),
            "name_cn": subject.get("name_cn"),
            "date": subject.get("date"),
            "score": score,
            "ratings": ratings_payload(db, bgm, subject),
            "eps": eps,
            "tags": tags,
            "genres": genres_for(db, subject, targets),
            "summary": summary,
            "summary_zh": summary_zh[:220],
            "poster": poster or bgm_cover or al_cover,
            "poster_from": "tmdb" if poster else ("bgm" if bgm_cover else ("anilist" if al_cover else None)),
            "poster_bgm": bgm_cover,
            "poster_anilist": al_cover,
            "poster_langs": lang_maps["poster"],
            "backdrop_langs": lang_maps["backdrop"],
            "poster_choices": lang_choices["poster"],
            "backdrop_choices": lang_choices["backdrop"],
            "poster_tl": poster_tl,
            "backdrop": backdrop or al_banner,
            "backdrop_from": "tmdb" if backdrop else ("anilist" if al_banner else None),
            "backdrop_anilist": al_banner,
            "backdrop_tl": backdrop_tl,
            "anilist_id": amedia.get("anilist_id"),
            "region": _subject_region(subject),
            "air_weekday": airing.get(int(bgm)),
            "tmdb": targets,
            "mikan": mikan_ids(db, bgm),
            "has_res": bool(mikan_ids(db, bgm)),
            "characters_count": chars_count,
            "relations_count": rels_count,
            "logo": (_pick_logos(db, art_targets) or [{}])[0].get("path"),
            "updated_at": now,
        }
    payload = {"generated_at": now, "items": items}
    tmp = META_DIR / ".index.tmp"
    tmp.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, META_DIR / "index.json")
    try:
        (CACHE_DIR / "discover.json").unlink()
    except OSError:
        pass


META_KINDS = (
    ("subject", "/v0/subjects/%d"),
    ("characters", "/v0/subjects/%d/characters"),
    ("persons", "/v0/subjects/%d/persons"),
    ("relations", "/v0/subjects/%d/subjects"),
)


def _fetch_meta(db: sqlite3.Connection, bgm: int, ttl: int, now: int, kinds: tuple[str, ...] | None = None) -> int:
    got = 0
    for kind, tpl in META_KINDS:
        if kinds is not None and kind not in kinds:
            continue
        row = meta_row(db, bgm, kind)
        if row and ttl and now - row[1] < ttl:
            continue
        try:
            data = bgm_get(tpl % bgm)
        except Exception as exc:  # noqa: BLE001
            print("meta %s %s failed: %s" % (bgm, kind, type(exc).__name__), flush=True)
            note_error("meta %s %s 失败：%s" % (bgm, kind, type(exc).__name__))
            continue
        if data is None:
            continue
        save_meta(db, bgm, kind, data)
        got += 1
        print("meta %s %s ok" % (bgm, kind), flush=True)
    return got


MAPPING_DDL = """
CREATE TABLE IF NOT EXISTS mikan (id INTEGER PRIMARY KEY, bgm INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS subjects (
  bgm INTEGER, kind TEXT, tmdb INTEGER, season INTEGER,
  PRIMARY KEY(bgm, kind, tmdb, season)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS map_locks (
  provider TEXT, source INTEGER, bgm INTEGER, kind TEXT, target INTEGER,
  season INTEGER, ep INTEGER, evidence TEXT NOT NULL, changed INTEGER NOT NULL,
  PRIMARY KEY(provider, source)
);
CREATE VIEW IF NOT EXISTS effective_mikan AS
SELECT m.id, m.bgm FROM mikan m
WHERE NOT EXISTS(SELECT 1 FROM map_locks l WHERE l.provider='mikan' AND l.source=m.id)
UNION ALL SELECT source, bgm FROM map_locks WHERE provider='mikan' AND kind!='block';
CREATE VIEW IF NOT EXISTS effective_subjects AS
SELECT s.bgm, s.kind, s.tmdb, s.season FROM subjects s
WHERE NOT EXISTS(SELECT 1 FROM map_locks l WHERE l.provider='tmdb-work' AND l.source=s.bgm)
UNION ALL SELECT bgm, kind, target, season FROM map_locks WHERE provider='tmdb-work' AND kind!='block';
"""


def bootstrap_mapping(db: sqlite3.Connection) -> None:
    """全新安装：建最小映射表/视图，并从随包 seed 导入公开的 BGM↔Mikan / BGM↔TMDB ID。"""
    db.executescript(MAPPING_DDL)
    try:
        have_m = db.execute("SELECT count(*) FROM effective_mikan").fetchone()[0]
        have_s = db.execute("SELECT count(*) FROM effective_subjects").fetchone()[0]
    except sqlite3.OperationalError:
        have_m = have_s = 0
    if have_m and have_s:
        return
    if not SEED_FILE.is_file():
        print("mapping seed missing, auto-resolve only", flush=True)
        return
    try:
        with gzip.open(SEED_FILE, "rt", encoding="utf-8") as fh:
            seed = json.load(fh)
        mikan = [(int(x["id"]), int(x["bgm"])) for x in seed.get("mikan") or []]
        subjects = [
            (int(x["bgm"]), str(x["kind"]), int(x["tmdb"]), int(x.get("season", -1)))
            for x in seed.get("subjects") or []
        ]
        with db:
            if not have_m:
                db.executemany("INSERT OR IGNORE INTO mikan(id,bgm) VALUES(?,?)", mikan)
            if not have_s:
                db.executemany(
                    "INSERT OR IGNORE INTO subjects(bgm,kind,tmdb,season) VALUES(?,?,?,?)",
                    subjects,
                )
        print("mapping seed imported: mikan %d, subjects %d" % (len(mikan), len(subjects)), flush=True)
    except Exception as exc:  # noqa: BLE001
        print("mapping seed import failed: %s" % type(exc).__name__, flush=True)


LEGACY_TABLES = (
    "mikan", "subjects", "map_locks", "library", "ratings", "airing", "paths",
    "anilist_media", "tmdb_genres", "bgm_meta", "tmdb_overview", "summary_checks",
    "summary_cache", "watch", "mikan_bgm",
)


def ensure_legacy_import(db: sqlite3.Connection) -> int:
    """把旧采集库的映射、元数据、图片候选、简介缓存与旧 meta 文件无损导入 v3（幂等）。"""
    if not LEGACY_DB or not LEGACY_DB.is_file():
        return 0
    marker = None
    try:
        row = db.execute("SELECT value FROM sync_progress WHERE key='legacy_imported'").fetchone()
        marker = row[0] if row else None
    except sqlite3.OperationalError:
        marker = None
    if marker == str(LEGACY_DB):
        return 0
    if LEGACY_META_DIR and LEGACY_META_DIR.is_dir():
        META_DIR.mkdir(parents=True, exist_ok=True)
        for src in LEGACY_META_DIR.glob("*.json"):
            dst = META_DIR / src.name
            if not dst.exists():
                try:
                    shutil.copy2(src, dst)
                except OSError:
                    pass
    copied: dict[str, int] = {}
    try:
        lc = sqlite3.connect("file:%s?mode=ro" % LEGACY_DB, uri=True, timeout=30)
    except sqlite3.OperationalError:
        return 0
    try:
        for table in LEGACY_TABLES:
            try:
                lcols = [r[1] for r in lc.execute("PRAGMA table_info(%s)" % table).fetchall()]
                ncols = [r[1] for r in db.execute("PRAGMA table_info(%s)" % table).fetchall()]
            except sqlite3.OperationalError:
                continue
            cols = [c for c in ncols if c in lcols]
            if not cols:
                continue
            try:
                n = 0
                cur = lc.execute("SELECT %s FROM %s" % (",".join(cols), table))
                sql = "INSERT OR REPLACE INTO %s(%s) VALUES(%s)" % (
                    table, ",".join(cols), ",".join("?" for _ in cols)
                )
                with db:
                    while True:
                        chunk = cur.fetchmany(1000)
                        if not chunk:
                            break
                        db.executemany(sql, chunk)
                        n += len(chunk)
                copied[table] = n
            except sqlite3.OperationalError:
                continue
    finally:
        lc.close()
    # 复制旧库可能缺少的视图定义（bootstrap_mapping 已建立）
    bootstrap_mapping(db)
    with db:
        db.execute(
            "INSERT OR REPLACE INTO sync_progress(key,value,updated_at) VALUES('legacy_imported',?,?)",
            (str(LEGACY_DB), int(time.time())),
        )
    print("legacy imported: %s" % json.dumps({"meta_files": copied.get("bgm_meta", 0), "paths": copied.get("paths", 0),
                                              "summary_cache": copied.get("summary_cache", 0)}), flush=True)
    return 1


def _norm_title(v: str) -> str:
    return "".join(ch for ch in str(v or "").lower() if ch.isalnum())


def _mikan_search_one(title: str) -> int | None:
    """Mikan 搜索页按标题解析 Bangumi ID，候选标题需与查询规范化后互相包含。"""
    try:
        raw = fetch(
            "https://mikanani.me/Home/Search?searchstr=%s" % quote(title),
            headers={"User-Agent": UA},
            timeout=20,
        ).decode("utf-8", "ignore")
    except Exception:
        return None
    nq = _norm_title(title)
    if not nq:
        return None
    best = (0, None)
    for mid, label in re.findall(r'href="/Home/Bangumi/(\d+)"[^>]*>(.*?)</a>', raw, re.S | re.I):
        text = html_lib.unescape(re.sub(r"<[^>]+>", " ", label))
        nc = _norm_title(text)
        if not nc:
            continue
        if nc == nq:
            score = 100
        elif nq in nc or nc in nq:
            score = 80 - abs(len(nc) - len(nq))
        else:
            continue
        if score > best[0]:
            best = (score, int(mid))
    return best[1]


def _title_variants(subject: dict, amedia: dict) -> list[str]:
    out: list[str] = []
    for v in (
        subject.get("name_cn"), subject.get("name"),
        amedia.get("title_romaji"), amedia.get("title_native"), amedia.get("title_english"),
    ):
        s = str(v or "").strip()
        if s and s not in out:
            out.append(s)
    # Bangumi 信息框里的别名/英文名/日文名/中文名常含 TMDB 使用的正式标题（尤其非日漫）
    for item in subject.get("infobox") or []:
        if not isinstance(item, dict):
            continue
        key = str(item.get("key") or "").strip().lower()
        if not any(k in key for k in ("中文名", "别名", "英文名", "日文名", "罗马字", "外文名", "原名", "英文标题")):
            continue
        val = item.get("value")
        vals = val if isinstance(val, list) else [val]
        for x in vals:
            s = str(x.get("v") if isinstance(x, dict) else (x or "")).strip()
            if s and len(s) <= 120 and s not in out:
                out.append(s)
    extra: list[str] = []
    for s in out:
        stripped = re.sub(r"(第\s*[\d一二三四五六七八九十百零〇]+\s*[期季]|Season\s*\d+|S\d{1,2})\s*$", "", s, flags=re.I).strip()
        if stripped and stripped not in out and stripped not in extra:
            extra.append(stripped)
    return (out + extra)[:10]


_SEASON_CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}


def _season_from_text(text: str) -> int | None:
    t = str(text or "")
    m = re.search(r"第\s*([一二三四五六七八九十]{1,2}|\d{1,2})\s*[季期部]", t)
    if m:
        g = m.group(1)
        return int(g) if g.isdigit() else _SEASON_CN.get(g)
    m = re.search(r"(?i)(\d{1,2})(?:nd|rd|th)\s*season", t)
    if m:
        return int(m.group(1))
    m = re.search(r"(?i)season\s*(\d{1,2})(?!\d)", t)
    if m:
        return int(m.group(1))
    m = re.search(r"(?i)(?:^|[\s\[\]【】])S(\d{1,2})(?:v\d)?(?:[\s\]】]|$)", t)
    if m:
        return int(m.group(1))
    return None


def _tv_seasons(tv_id: int, suffix: str, headers: dict) -> list[dict]:
    try:
        url = _tmdb_url_with_auth("%stv/%d?language=zh-CN" % (TMDB, tv_id), suffix)
        obj = json.loads(fetch(url, headers=headers, timeout=20))
    except Exception:  # noqa: BLE001
        return []
    out = []
    for s in obj.get("seasons") or []:
        try:
            n = int(s.get("season_number"))
        except (TypeError, ValueError):
            continue
        if n >= 1:
            out.append({"season": n, "air_date": str(s.get("air_date") or "")})
    return out


def _resolve_tv_season(tv_id: int, subject: dict, titles: list[str], suffix: str, headers: dict) -> int:
    wanted = None
    for t in [subject.get("name_cn"), subject.get("name"), *titles]:
        wanted = _season_from_text(str(t or ""))
        if wanted:
            break
    seasons = _tv_seasons(tv_id, suffix, headers) if (suffix or headers) else []
    nums = {s["season"] for s in seasons}
    if wanted and wanted >= 1 and (not nums or wanted in nums):
        return wanted
    date = str(subject.get("date") or "")[:10]
    if date and seasons:
        dated = sorted((s for s in seasons if s["air_date"]), key=lambda s: s["air_date"][:10])
        eligible = [s for s in dated if s["air_date"][:10] <= date]
        if eligible:
            return eligible[-1]["season"]
        if dated:
            return dated[0]["season"]
    return 1


def reconcile_tv_season(db: sqlite3.Connection, bgm: int, subject: dict, suffix: str, headers: dict) -> bool:
    """标题明确写了第 N 季但映射仍为第 1 季时，校验 TMDB 季列表后修正映射，避免跨季共图。"""
    if not subject or not (suffix or headers):
        return False
    tv_targets = [t for t in tmdb_targets(db, bgm) if t["kind"] == "tv"]
    if not tv_targets:
        return False
    texts = [subject.get("name_cn"), subject.get("name")]
    try:
        am = _anilist_media_row(db, bgm)
        texts += [am.get("title_romaji"), am.get("title_native"), am.get("title_english")]
    except Exception:  # noqa: BLE001
        pass
    wanted = None
    for t in texts:
        wanted = _season_from_text(str(t or ""))
        if wanted:
            break
    if not wanted or wanted < 2:
        return False
    tid = tv_targets[0]["id"]
    if any(t["season"] == wanted for t in tv_targets):
        return False
    seasons = _tv_seasons(tid, suffix, headers)
    if seasons and wanted not in {s["season"] for s in seasons}:
        return False
    try:
        with db:
            lock = db.execute(
                "SELECT 1 FROM map_locks WHERE provider='tmdb-work' AND source=? AND kind!='block' LIMIT 1", (bgm,)
            ).fetchone()
            if lock:
                db.execute(
                    "UPDATE map_locks SET season=? WHERE provider='tmdb-work' AND source=? AND kind!='block' AND kind='tv'",
                    (wanted, bgm),
                )
            else:
                db.execute("DELETE FROM subjects WHERE bgm=? AND kind='tv' AND tmdb=?", (bgm, tid))
                db.execute(
                    "INSERT OR IGNORE INTO subjects(bgm,kind,tmdb,season) VALUES(?,?,?,?)",
                    (bgm, "tv", tid, wanted),
                )
    except sqlite3.Error:
        return False
    print("season reconcile %s -> season %s" % (bgm, wanted), flush=True)
    return True


def auto_resolve_mapping(db: sqlite3.Connection, bgm: int, subject: dict, suffix: str, headers: dict) -> None:
    """seed 外的新番：用 BGM + AniList 标题变体解析 Mikan 与 TMDB 映射，不覆盖人工锁定。"""
    if not subject:
        return
    amedia = _anilist_media_row(db, bgm)
    titles = _title_variants(subject, amedia)
    if not titles:
        return
    reconcile_tv_season(db, bgm, subject, suffix, headers)
    if not mikan_ids(db, bgm):
        for q in titles[:4]:
            try:
                mid = _mikan_search_one(q)
            except Exception:
                mid = None
            if mid and mid > 0:
                with db:
                    db.execute("INSERT OR IGNORE INTO mikan(id,bgm) VALUES(?,?)", (mid, bgm))
                print("auto mikan %s -> %s" % (bgm, mid), flush=True)
                break
            time.sleep(0.15)
    if not tmdb_targets(db, bgm) and (suffix or headers):
        try:
            auth_suffix, auth_headers = tmdb_auth()
            if not (auth_suffix or auth_headers):
                return
            for q in titles[:3]:
                for kind in ("tv", "movie"):
                    url = _tmdb_url_with_auth(
                        "%ssearch/%s?query=%s&language=zh-CN" % (TMDB, kind, quote(q)), auth_suffix
                    )
                    obj = json.loads(fetch(url, headers={**auth_headers, **(headers or {})}, timeout=20))
                    pick = None
                    norm = _norm_title(q)
                    for item in obj.get("results") or []:
                        names = [_norm_title(item.get("name") or ""), _norm_title(item.get("original_name") or "")]
                        if norm and norm in names:
                            pick = item
                            break
                    if pick and pick.get("id"):
                        if kind == "tv":
                            season = _resolve_tv_season(int(pick["id"]), subject, titles, auth_suffix, auth_headers)
                        else:
                            season = -1
                        with db:
                            db.execute(
                                "INSERT OR IGNORE INTO subjects(bgm,kind,tmdb,season) VALUES(?,?,?,?)",
                                (bgm, kind, int(pick["id"]), season),
                            )
                        print("auto tmdb %s -> %s/%s season %s" % (bgm, kind, pick["id"], season), flush=True)
                        return
                time.sleep(0.05)
        except Exception:
            pass


def initial_collect(db: sqlite3.Connection, bgm: int, suffix: str, headers: dict) -> None:
    """首次入库：先快速导出基础元数据，再补充评分、映射、TMDB 图与蜜柑 RSS。"""
    now = int(time.time())
    if quick_initial(db, bgm, now):
        export_one(db, bgm, fetch_summary=False)
    enrich_initial(db, bgm, suffix, headers, now)


def quick_initial(db: sqlite3.Connection, bgm: int, now: int | None = None) -> bool:
    """快速阶段：只抓 Bangumi 主体并立刻导出可用 meta（角色/关联留给补齐阶段）。"""
    now = now or int(time.time())
    _fetch_meta(db, bgm, 0, now, kinds=("subject",))
    if not meta_row(db, bgm, "subject"):
        return False
    export_one(db, bgm, fetch_summary=False)
    _mark_progress("quick_last_bgm", str(bgm))
    return True


def enrich_initial(db: sqlite3.Connection, bgm: int, suffix: str, headers: dict, now: int | None = None) -> None:
    """补充阶段：评分、自动映射、TMDB 分季图、蜜柑 RSS，再导出完整 meta。"""
    now = now or int(time.time())
    _fetch_meta(db, bgm, 0, now, kinds=("characters", "persons", "relations"))
    subject = load_meta_payload(db, bgm, "subject") or {}
    try:
        collect_ratings(db, bgm, suffix, headers, now)
    except Exception as exc:  # noqa: BLE001
        print("ratings %s failed: %s" % (bgm, type(exc).__name__), flush=True)
    try:
        auto_resolve_mapping(db, bgm, subject, suffix, headers)
    except Exception:
        pass
    try:
        reconcile_tv_season(db, bgm, subject, suffix, headers)
    except Exception:
        pass
    targets = tmdb_targets(db, bgm)
    if targets and (suffix or headers):
        try:
            got = tmdb_images(db, bgm, targets, suffix, headers)
            print("art %s %s" % (bgm, got), flush=True)
        except Exception as exc:  # noqa: BLE001
            print("art %s failed: %s" % (bgm, type(exc).__name__), flush=True)
    title = subject.get("name_cn") or ""
    newest = 0
    rss_ok = False
    try:
        res = export_releases(db, bgm, title or str(bgm), ttl=0)
        newest = int(res.get("newest") or 0)
        rss_ok = _rss_synced(res, mikan_ids(db, bgm))
    except Exception as exc:  # noqa: BLE001
        print("releases %s failed: %s" % (bgm, type(exc).__name__), flush=True)
    export_one(db, bgm)
    _set_watch(db, bgm, exported_at=now, meta_at=now, art_at=now, last_rss_at=now if rss_ok else 0, last_pub_ts=newest)


def _read_exported_meta(bgm: int) -> dict | None:
    try:
        data = json.loads((META_DIR / ("%d.json" % bgm)).read_text("utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def meta_needs_completion(db: sqlite3.Connection, bgm: int, payload: dict | None) -> bool:
    """已导出的 meta 是否缺少可补齐的字段（角色/关联、TMDB 映射或评分、在播字幕组）。"""
    if not isinstance(payload, dict) or not payload:
        return False
    if not (payload.get("characters") or []) or not (payload.get("relations") or []):
        return True
    targets = payload.get("tmdb") or []
    ratings = payload.get("ratings") or {}
    if not targets:
        return True
    if not ratings.get("tmdb"):
        return True
    try:
        airing = db.execute("SELECT 1 FROM airing WHERE bgm=?", (bgm,)).fetchone() is not None
    except sqlite3.OperationalError:
        airing = False
    if airing and not (payload.get("mikan") or []):
        return True
    return False


def complete_meta_one(db: sqlite3.Connection, bgm: int, suffix: str, headers: dict, now: int) -> bool:
    """为单个已导出作品补齐角色/关联、TMDB 映射与评分、图片和在播字幕组；返回是否完成导出。"""
    payload = _read_exported_meta(bgm)
    if payload is None:
        return False
    subject = load_meta_payload(db, bgm, "subject") or payload.get("subject") or {}
    if not isinstance(subject, dict) or not subject:
        return False
    chars = payload.get("characters") or []
    rels = payload.get("relations") or []
    if not chars or not rels or not payload.get("persons"):
        try:
            _fetch_meta(db, bgm, 0, now, kinds=("characters", "persons", "relations"))
        except Exception as exc:  # noqa: BLE001
            print("meta completion %s characters/relations failed: %s" % (bgm, type(exc).__name__), flush=True)
    try:
        airing = db.execute("SELECT 1 FROM airing WHERE bgm=?", (bgm,)).fetchone() is not None
    except sqlite3.OperationalError:
        airing = False
    targets = tmdb_targets(db, bgm)
    if (not targets or (airing and not mikan_ids(db, bgm))) and (suffix or headers):
        try:
            auto_resolve_mapping(db, bgm, subject, suffix, headers)
        except Exception as exc:  # noqa: BLE001
            print("meta completion %s mapping failed: %s" % (bgm, type(exc).__name__), flush=True)
    targets = tmdb_targets(db, bgm)
    if targets and (suffix or headers):
        try:
            collect_ratings(db, bgm, suffix, headers, now, ttl=0)
        except Exception as exc:  # noqa: BLE001
            print("meta completion %s ratings failed: %s" % (bgm, type(exc).__name__), flush=True)
        imgs = payload.get("images") if isinstance(payload.get("images"), dict) else {}
        if not imgs.get("poster") or not imgs.get("backdrop"):
            try:
                tmdb_images(db, bgm, targets, suffix, headers)
            except Exception as exc:  # noqa: BLE001
                print("meta completion %s art failed: %s" % (bgm, type(exc).__name__), flush=True)
    if airing and mikan_ids(db, bgm):
        try:
            export_releases(db, bgm, subject.get("name_cn") or "", ttl=0)
        except Exception as exc:  # noqa: BLE001
            print("meta completion %s releases failed: %s" % (bgm, type(exc).__name__), flush=True)
    export_one(db, bgm, fetch_summary=False)
    return True


def _ordered_scope_ids(db: sqlite3.Connection) -> list[int]:
    ordered: list[int] = []
    seen: set[int] = set()

    def add(v) -> None:
        try:
            n = int(v)
        except (TypeError, ValueError):
            return
        if n > 0 and n not in seen:
            seen.add(n)
            ordered.append(n)

    try:
        raw = json.loads(SCOPE_FILE.read_text("utf-8"))
        if isinstance(raw, dict):
            raw = raw.get("bgm") or raw.get("items") or []
        for v in raw if isinstance(raw, list) else []:
            add(v)
    except (OSError, ValueError):
        pass
    try:
        for (v,) in db.execute("SELECT bgm FROM airing ORDER BY weekday, bgm").fetchall():
            add(v)
        for (v,) in db.execute("SELECT bgm FROM scope ORDER BY bgm").fetchall():
            add(v)
    except sqlite3.OperationalError:
        pass
    return ordered


def backfill_meta(db: sqlite3.Connection, suffix: str, headers: dict, *, limit: int = 8,
                  deadline: float | None = None, force: bool = False) -> int:
    """元数据完整性回填：角色/关联为空、缺 TMDB 映射或评分、在播缺 Mikan 的旧作品。"""
    if not (suffix or headers):
        # 没有 TMDB/TMDB key 时仍可补 Bangumi 角色/关联，但无法完成 TMDB 映射；这里允许继续
        pass
    try:
        idx = json.loads((META_DIR / "index.json").read_text("utf-8"))
        items = idx.get("items") or {}
    except (OSError, ValueError):
        items = {}
    now = int(time.time())
    done = checked = 0
    for bgm in _ordered_scope_ids(db):
        if deadline is not None and time.monotonic() > deadline:
            break
        if limit and done >= limit:
            break
        it = items.get(str(bgm))
        payload = _read_exported_meta(bgm)
        if payload is None:
            continue
        # 先看轻量字段（index 存在时），否则直接检查 meta 内容
        suspect = True
        if isinstance(it, dict):
            suspect = (
                int(it.get("characters_count") or 0) == 0
                or int(it.get("relations_count") or 0) == 0
                or not (it.get("tmdb") or [])
                or not ((it.get("ratings") or {}).get("tmdb"))
                or (bool(it.get("air_weekday")) and not (it.get("mikan") or []))
            )
        if not suspect and not force:
            continue
        checked += 1
        if not force and not _attempt_due(db, "completeness:%d" % bgm, BACKFILL_RETRY_SECONDS, now):
            continue
        try:
            if complete_meta_one(db, bgm, suffix, headers, now):
                done += 1
                print("meta completion %s ok" % bgm, flush=True)
        except Exception as exc:  # noqa: BLE001
            print("meta completion %s failed: %s" % (bgm, type(exc).__name__), flush=True)
    return done


def refresh_airing_meta(db: sqlite3.Connection, bgm: int, suffix: str, headers: dict, now: int) -> None:
    """在播番：Bangumi 元数据 / AniList / TMDB 图按周刷新；尚未映射的条目尝试补映射。"""
    got = _fetch_meta(db, bgm, META_TTL_AIRING, now)
    watch = _watch(db, bgm) or {}
    art_at = int(watch.get("art_at") or 0)
    did_art = False
    if not mikan_ids(db, bgm):
        try:
            auto_resolve_mapping(db, bgm, load_meta_payload(db, bgm, "subject") or {}, suffix, headers)
            did_art = True
        except Exception:
            pass
    if now - art_at >= IMG_TTL_AIRING:
        targets = tmdb_targets(db, bgm)
        if targets and (suffix or headers):
            try:
                tmdb_images(db, bgm, targets, suffix, headers)
                did_art = True
            except Exception as exc:  # noqa: BLE001
                print("art %s failed: %s" % (bgm, type(exc).__name__), flush=True)
    did_ratings = False
    try:
        rrow = _rating_row(db, bgm)
        if not rrow or not rrow.get("updated_at") or now - int(rrow.get("updated_at") or 0) >= RATINGS_TTL or not _anilist_media_row(db, bgm).get("anilist_id"):
            collect_ratings(db, bgm, suffix, headers, now)
            did_ratings = True
    except Exception as exc:  # noqa: BLE001
        print("ratings %s failed: %s" % (bgm, type(exc).__name__), flush=True)
    if got or did_art or did_ratings:
        export_one(db, bgm)
    _set_watch(db, bgm, meta_at=now, art_at=now if did_art else art_at)


def _rss_fetch(mid: int) -> bytes | None:
    """带 ETag 的蜜柑 RSS 抓取；304 时复用本地 XML。"""
    RSS_DIR.mkdir(parents=True, exist_ok=True)
    xml_path = RSS_DIR / ("%d.xml" % mid)
    meta_path = RSS_DIR / ("%d.meta.json" % mid)
    meta = {}
    try:
        meta = json.loads(meta_path.read_text("utf-8"))
    except (OSError, ValueError):
        meta = {}
    headers = {"Accept": "application/rss+xml, application/xml, text/xml, */*"}
    if meta.get("etag"):
        headers["If-None-Match"] = meta["etag"]
    if meta.get("modified"):
        headers["If-Modified-Since"] = meta["modified"]
    url = "https://mikanani.me/RSS/Bangumi?bangumiId=%d" % mid
    try:
        resp = netlib.get_client("mikan").request(
            "GET", url, headers=headers, follow_redirects=True, use_cache=False,
        )
        if resp.status == 304 and xml_path.is_file():
            meta["at"] = int(time.time())
            meta_path.write_text(json.dumps(meta), "utf-8")
            return xml_path.read_bytes()
        if resp.status >= 400:
            if xml_path.is_file():
                return xml_path.read_bytes()
            return None
        data = resp.body
        hdrs = {k.lower(): v for k, v in resp.headers.items()}
        etag = hdrs.get("etag", "")
        modified = hdrs.get("last-modified", "")
    except Exception:  # noqa: BLE001
        if xml_path.is_file():
            return xml_path.read_bytes()
        return None
    if data:
        tmp = RSS_DIR / (".%d.tmp" % mid)
        tmp.write_bytes(data)
        os.replace(tmp, xml_path)
        meta_path.write_text(json.dumps({"etag": etag, "modified": modified, "at": int(time.time())}), "utf-8")
    return data or None


def _parse_mikan(data: bytes, bgm: int) -> list[dict]:
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        return []
    out: list[dict] = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        enc = item.find("enclosure")
        torrent = (enc.get("url") if enc is not None else "") or link
        size = 0
        if enc is not None:
            try:
                size = int(enc.get("length") or 0)
            except (TypeError, ValueError):
                size = 0
        pub = item.findtext("pubDate") or item.findtext(
            "{https://mikanani.me/0.1/}torrent/{https://mikanani.me/0.1/}pubDate"
        ) or ""
        if not title or not torrent:
            continue
        info = naming.parse_release(title)
        group = info.group or ""
        season = info.season
        out.append(
            {
                "bgm": bgm,
                "title": title,
                "torrent": torrent,
                "size": size,
                "pub": pub.strip(),
                "group": group,
                "episode": info.episode,
                "episode_end": info.episode_end,
                "is_batch": bool(info.is_batch),
                "resolution": info.resolution,
                "subtitle": ",".join(info.subs),
                "subtitle_tags": naming.classify_subtitles(title),
                "season": season,
                "rss_url": "https://mikanani.me/RSS/Search?searchstr=%s+%s"
                % (quote(group), quote(meta_title(bgm))),
            }
        )
    return out


def meta_title(bgm: int) -> str:
    return str(bgm)


def export_releases(db: sqlite3.Connection, bgm: int, title: str, ttl: int = 1800) -> dict:
    RELEASES_DIR.mkdir(parents=True, exist_ok=True)
    path = RELEASES_DIR / ("%d.json" % bgm)
    now = int(time.time())
    if ttl and path.is_file() and now - int(path.stat().st_mtime) < ttl:
        return {"wrote": False, "newest": _releases_newest(path), "groups": 0}
    ids = mikan_ids(db, bgm)
    items: list[dict] = []
    for mid in ids:
        data = _rss_fetch(mid)
        if not data:
            continue
        parsed = _parse_mikan(data, bgm)
        for row in parsed:
            row["rss_url"] = "https://mikanani.me/RSS/Search?searchstr=%s+%s" % (quote(row["group"]), quote(title))
        items.extend(parsed)
    if not items:
        return {"wrote": False, "newest": 0, "groups": 0}
    items.sort(key=lambda x: (_parse_pub(x.get("pub")), x.get("episode") or 0), reverse=True)
    groups = sorted({x.get("group") for x in items if x.get("group")})
    payload = {"bgm": bgm, "title": title, "generated_at": now, "groups": len(groups), "items": items[:600]}
    tmp = RELEASES_DIR / (".%d.tmp" % bgm)
    tmp.write_text(json.dumps(payload, ensure_ascii=False), "utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)
    newest = max((_parse_pub(x.get("pub")) for x in items), default=0)
    return {"wrote": True, "newest": newest, "groups": len(groups)}


def rebuild(db: sqlite3.Connection, suffix: str, headers: dict, *, limit: int = 0, summaries: int = 0,
            deadline: float | None = None, force: bool = False) -> dict:
    """导入旧数据后，对 scope 全量重导出（不删除旧路径/旧 meta），支持断点续跑。"""
    global _ALLOW_SUMMARY_FETCH
    t0 = int(time.time())
    ensure_legacy_import(db)
    load_scope(db)
    ids = [int(r[0]) for r in db.execute("SELECT bgm FROM scope ORDER BY bgm").fetchall()]
    old_fetch = _ALLOW_SUMMARY_FETCH
    _ALLOW_SUMMARY_FETCH = False
    ok = errors = processed = 0
    try:
        for bgm in ids:
            if limit and processed >= limit:
                break
            if deadline is not None and time.monotonic() > deadline:
                break
            key = "rebuild:%d" % bgm
            if not force:
                try:
                    if db.execute("SELECT 1 FROM sync_progress WHERE key=?", (key,)).fetchone():
                        continue
                except sqlite3.OperationalError:
                    pass
            try:
                subject = load_meta_payload(db, bgm, "subject")
                if subject:
                    export_one(db, bgm, fetch_summary=False)
                else:
                    initial_collect(db, bgm, suffix, headers)
                with db:
                    db.execute("INSERT OR REPLACE INTO sync_progress(key,value,updated_at) VALUES(?,?,?)",
                               (key, str(int(time.time())), int(time.time())))
                ok += 1
                processed += 1
                if processed % 200 == 0:
                    print("rebuild %d/%d" % (processed, len(ids)), flush=True)
            except Exception as exc:  # noqa: BLE001
                errors += 1
                print("rebuild %s failed: %s" % (bgm, type(exc).__name__), flush=True)
    finally:
        _ALLOW_SUMMARY_FETCH = old_fetch
    if summaries > 0:
        try:
            changed = backfill_summaries(db, suffix, headers, limit=summaries, deadline=deadline)
            if changed:
                print("summary backfill %d" % changed, flush=True)
        except Exception as exc:  # noqa: BLE001
            errors += 1
            print("summary backfill failed: %s" % type(exc).__name__, flush=True)
    export_index(db)
    try:
        build_group_rank(db)
    except Exception:  # noqa: BLE001
        pass
    meta_files = len([p for p in META_DIR.glob("*.json") if p.name not in ("index.json", "collector-status.json")]) if META_DIR.exists() else 0
    status = {
        "last_run": t0,
        "finished_at": int(time.time()),
        "ok": ok,
        "errors": errors,
        "scope": len(ids),
        "exported": meta_files,
        "initial": 0,
        "polled": 0,
        "refreshed": 0,
        "meta_files": meta_files,
        "rebuilt": processed,
        "mode": "rebuild",
        "tmdb": bool(suffix or headers),
        "tmdb_key": bool(suffix or headers),
        "legacy_paths_preserved": bool(
            LEGACY_DB or db.execute("SELECT 1 FROM sync_progress WHERE key='legacy_imported'").fetchone()
        ),
    }
    META_DIR.mkdir(parents=True, exist_ok=True)
    tmp = META_DIR / ".collector-status.tmp"
    tmp.write_text(json.dumps(status, ensure_ascii=False), "utf-8")
    os.chmod(tmp, 0o644)
    os.replace(tmp, META_DIR / "collector-status.json")
    return status


def _release_lock(lock) -> None:
    try:
        import fcntl

        fcntl.flock(lock, fcntl.LOCK_UN)
    except Exception:  # noqa: BLE001
        pass
    try:
        lock.close()
    except Exception:  # noqa: BLE001
        pass


def _acquire_lock(wait_lock: int = 0):
    """获取采集器进程锁；返回文件句柄，失败返回 None。"""
    try:
        import fcntl
    except ImportError:  # Windows 本地测试环境无 fcntl
        return LOCK.open("a")
    fh = LOCK.open("a")
    deadline = time.monotonic() + max(0, wait_lock)
    while True:
        try:
            fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fh
        except BlockingIOError:
            if time.monotonic() >= deadline:
                fh.close()
                return None
            time.sleep(2)


def _has_ondemand() -> bool:
    try:
        return ONDEMAND_DIR.is_dir() and any(ONDEMAND_DIR.glob("*.json"))
    except OSError:
        return False


def process_requests(limit: int = 8, ignore_lock: bool = False) -> int:
    """处理详情页写入的按需请求（目录内每部番一个文件，天然去重）。"""
    if not ONDEMAND_DIR.is_dir():
        return 0
    files = []
    for p in ONDEMAND_DIR.glob("*.json"):
        try:
            files.append((p.stat().st_mtime, p))
        except OSError:
            continue
    if not files:
        return 0
    files.sort(key=lambda x: x[0])
    lock = None if ignore_lock else _acquire_lock(0)
    if not ignore_lock and lock is None:
        return 0
    handled = 0
    try:
        db = db_rw()
        try:
            bootstrap_mapping(db)
            ensure_legacy_import(db)
            load_scope(db)
            suffix, headers = tmdb_auth()
            exported = {int(p.stem) for p in META_DIR.glob("*.json") if p.stem.isdigit()} if META_DIR.exists() else set()
            for _mtime, req in files[:limit]:
                try:
                    raw = json.loads(req.read_text("utf-8"))
                    bgm = int(raw.get("bgm") if isinstance(raw, dict) else raw)
                except (OSError, ValueError, TypeError):
                    bgm = int(req.stem) if req.stem.isdigit() else 0
                if bgm <= 0:
                    try:
                        req.unlink()
                    except OSError:
                        pass
                    continue
                meta_path = META_DIR / ("%d.json" % bgm)
                if bgm in exported or meta_path.is_file():
                    payload = _read_exported_meta(bgm)
                    if payload is None or not meta_needs_completion(db, bgm, payload):
                        try:
                            req.unlink()
                        except OSError:
                            pass
                        continue
                    now_ts = int(time.time())
                    if not _attempt_due(db, "ondemand_enrich:%d" % bgm, ENRICH_RETRY_SECONDS, now_ts):
                        try:
                            req.unlink()
                        except OSError:
                            pass
                        continue
                    try:
                        if complete_meta_one(db, bgm, suffix, headers, now_ts):
                            export_index(db)
                            handled += 1
                        req.unlink()
                    except Exception as exc:  # noqa: BLE001
                        print("ondemand enrich %s failed: %s" % (bgm, type(exc).__name__), flush=True)
                        try:
                            req.replace(req.with_suffix(".failed"))
                        except OSError:
                            pass
                    continue
                t0 = time.monotonic()
                try:
                    ok_quick = quick_initial(db, bgm)
                    if ok_quick:
                        exported.add(bgm)
                        print("ondemand quick %s %.2fs" % (bgm, time.monotonic() - t0), flush=True)
                        enrich_initial(db, bgm, suffix, headers)
                        export_index(db)
                        handled += 1
                    try:
                        req.unlink()
                    except OSError:
                        pass
                except Exception as exc:  # noqa: BLE001
                    if isinstance(exc, sqlite3.OperationalError) and "locked" in str(exc).lower():
                        print("ondemand %s busy, retry later" % bgm, flush=True)
                        continue
                    print("ondemand %s failed: %s" % (bgm, type(exc).__name__), flush=True)
                    note_error("按需处理 %s 失败：%s" % (bgm, type(exc).__name__))
                    try:
                        req.replace(req.with_suffix(".failed"))
                    except OSError:
                        pass
        finally:
            db.close()
    finally:
        if lock is not None:
            _release_lock(lock)
    return handled


def serve(seconds: int = 240, interval: int = 600) -> None:
    """常驻模式：主线程每秒检查按需请求；定时全量采集放到后台线程，互不阻塞。"""
    print("collector v3 serve start: interval=%ss seconds=%ss" % (interval, seconds), flush=True)
    next_full = 0.0
    full_thread = None
    while True:
        try:
            n = process_requests(ignore_lock=True)
            if n:
                continue
            if (
                time.monotonic() >= next_full
                and (full_thread is None or not full_thread.is_alive())
                and not _has_ondemand()
            ):
                full_thread = threading.Thread(target=run, args=(seconds, 0), daemon=True, name="collector-full")
                full_thread.start()
                next_full = time.monotonic() + max(60, interval)
            elif time.monotonic() >= next_full:
                next_full = time.monotonic() + 15
            time.sleep(1)
        except KeyboardInterrupt:
            break
        except Exception as exc:  # noqa: BLE001
            print("serve loop error: %s" % type(exc).__name__, flush=True)
            note_error("serve 主循环异常：%s" % type(exc).__name__)
            time.sleep(1)


def run(seconds: int, wait_lock: int = 0) -> None:
    lock = _acquire_lock(wait_lock)
    if lock is None:
        print("collector v3 already running")
        return
    try:
        db = db_rw()
        bootstrap_mapping(db)
        ensure_legacy_import(db)
        t0 = time.monotonic()
        now = int(time.time())
        refresh_calendar(db, now)
        ids = load_scope(db)
        if not ids:
            print("scope empty")
            return
        suffix, headers = tmdb_auth()
        print("scope %d, tmdb %s" % (len(ids), "on" if suffix or headers else "off"), flush=True)
        stop = t0 + max(10, seconds)
        refresh_stop = t0 + max(5, seconds * REFRESH_BUDGET)

        airing = {int(b): int(w) for b, w in db.execute("SELECT bgm, weekday FROM airing").fetchall()}
        try:
            seeded_mikan = {int(b) for (b,) in db.execute("SELECT DISTINCT bgm FROM effective_mikan").fetchall()}
        except sqlite3.OperationalError:
            seeded_mikan = set()
        exported = {int(p.stem) for p in META_DIR.glob("*.json") if p.stem.isdigit()} if META_DIR.exists() else set()
        user_first = {int(b) for (b,) in db.execute("SELECT bgm FROM scope WHERE source='scope.json'").fetchall()}
        if any((b in user_first and b not in exported) for b in ids):
            refresh_stop = t0  # 面板按需的番还没导出：跳过刷新阶段，先把它做出来

        ok = errors = 0
        polled = refreshed = initial = 0

        def fail(bgm, exc):
            nonlocal errors
            errors += 1
            print("bgm %s failed: %s" % (bgm, type(exc).__name__), flush=True)
            note_error("番剧 %s 处理失败：%s" % (bgm, type(exc).__name__))

        # 1a) 不在放送日历中的已导出番：用户 scope 近期活跃 30 分钟、其余近期 6 小时、旧番每周低频兜底。
        #     单独分配一小段预算并按最久未刷新优先，避免被在播番刷新挤占，也不集中请求 Mikan。
        nonair_stop = t0 + max(3, seconds * REFRESH_BUDGET * 0.35)
        if refresh_stop > t0:
            nonair_due = []
            for bgm in ids:
                if bgm in airing or bgm not in exported:
                    continue
                try:
                    watch = _watch(db, bgm)
                    if watch is None:
                        path = RELEASES_DIR / ("%d.json" % bgm)
                        ts = int(path.stat().st_mtime) if path.is_file() else now
                        watch = {k: 0 for k in _WATCH_KEYS}
                        watch.update(exported_at=ts, meta_at=ts, art_at=ts, last_rss_at=ts,
                                     last_pub_ts=_releases_newest(path) if path.is_file() else 0)
                    if bgm not in seeded_mikan:
                        continue
                    interval, recent = _nonair_refresh_policy(bgm, watch, user_first, now)
                    if now - watch["last_rss_at"] >= interval:
                        priority = 0 if (bgm in user_first and recent) else (1 if recent else 2)
                        nonair_due.append((priority, watch["last_rss_at"], bgm, interval))
                except Exception as exc:  # noqa: BLE001
                    fail(bgm, exc)
            nonair_due.sort()
            for _priority, _last_rss, bgm, interval in nonair_due:
                if time.monotonic() > nonair_stop or _has_ondemand():
                    break
                try:
                    watch = _watch(db, bgm)
                    if not watch:
                        continue
                    title = (load_meta_payload(db, bgm, "subject") or {}).get("name_cn") or ""
                    res = export_releases(db, bgm, title or str(bgm), ttl=0)
                    polled += 1
                    newest = int(res.get("newest") or 0)
                    rss_ok = _rss_synced(res, mikan_ids(db, bgm))
                    threshold = max(watch["last_pub_ts"], now - interval - 3600)
                    found = bool(newest and newest > threshold)
                    _set_watch(
                        db, bgm,
                        last_rss_at=now if rss_ok else watch["last_rss_at"],
                        last_pub_ts=max(newest, watch["last_pub_ts"]),
                    )
                    if found:
                        print("new episode %s newest=%d (off-calendar)" % (bgm, newest), flush=True)
                    ok += 1
                except Exception as exc:  # noqa: BLE001
                    fail(bgm, exc)

        # 1b) 在播番：放送日 72 小时窗口内退避轮询，拿到新集后重置退避继续跟到窗口结束；窗口外每周兜底一次；元数据/图按周刷
        for bgm in ids:
            if time.monotonic() > refresh_stop or _has_ondemand():
                break
            wd = airing.get(bgm)
            if not wd or bgm not in exported:
                continue
            try:
                watch = _watch(db, bgm)
                if watch is None:
                    path = RELEASES_DIR / ("%d.json" % bgm)
                    ts = int(path.stat().st_mtime) if path.is_file() else now
                    _set_watch(db, bgm, exported_at=ts, meta_at=ts, art_at=ts, last_rss_at=ts,
                               last_pub_ts=_releases_newest(path) if path.is_file() else 0)
                    watch = _watch(db, bgm)
                if not mikan_ids(db, bgm) and _attempt_due(db, "map_retry:%d" % bgm, MAP_RETRY_SECONDS, now):
                    try:
                        title = (load_meta_payload(db, bgm, "subject") or {}).get("name_cn") or ""
                        auto_resolve_mapping(db, bgm, load_meta_payload(db, bgm, "subject") or {}, suffix, headers)
                        if mikan_ids(db, bgm):
                            res_map = export_releases(db, bgm, title or str(bgm), ttl=0)
                            export_one(db, bgm, fetch_summary=False)
                            newest_map = int(res_map.get("newest") or 0)
                            _set_watch(
                                db, bgm,
                                last_rss_at=now if (res_map.get("wrote") or newest_map) else watch["last_rss_at"],
                                last_pub_ts=max(newest_map, watch["last_pub_ts"]),
                            )
                            watch = _watch(db, bgm) or watch
                            print("auto map %s -> %s" % (bgm, mikan_ids(db, bgm)), flush=True)
                    except Exception as exc:  # noqa: BLE001
                        print("auto map %s failed: %s" % (bgm, type(exc).__name__), flush=True)
                cycle = _air_cycle(wd, now)
                if watch["cycle_ts"] != cycle:
                    watch.update({"cycle_ts": cycle, "attempts": 0, "found_at": 0})
                    _set_watch(db, bgm, cycle_ts=cycle, attempts=0, found_at=0)
                in_window = cycle <= now < cycle + WINDOW_SECONDS
                due = _rss_due(watch, in_window, now)
                if due and not mikan_ids(db, bgm):
                    due = False
                if due:
                    title = (load_meta_payload(db, bgm, "subject") or {}).get("name_cn") or ""
                    res = export_releases(db, bgm, title or str(bgm), ttl=0)
                    polled += 1
                    newest = int(res.get("newest") or 0)
                    rss_ok = _rss_synced(res, mikan_ids(db, bgm))
                    threshold = max(watch["last_pub_ts"], cycle - 3600 if in_window else watch["last_pub_ts"])
                    found = bool(newest and newest > threshold)
                    _set_watch(
                        db, bgm,
                        last_rss_at=now if rss_ok else watch["last_rss_at"],
                        last_pub_ts=max(newest, watch["last_pub_ts"]),
                        attempts=0 if found else (watch["attempts"] + 1 if in_window else watch["attempts"]),
                        found_at=now if found else watch["found_at"],
                    )
                    if found:
                        print("new episode %s newest=%d" % (bgm, newest), flush=True)
                if now - watch["meta_at"] >= META_TTL_AIRING or now - watch["art_at"] >= IMG_TTL_AIRING:
                    refresh_airing_meta(db, bgm, suffix, headers, now)
                    refreshed += 1
                ok += 1
            except Exception as exc:  # noqa: BLE001
                fail(bgm, exc)

        # 2) 首次入库：先面板 scope.json（详情页 / 关联点击进来的番），再新番，再其余
        rest = [b for b in ids if b not in exported]
        user_first = {int(b) for (b,) in db.execute("SELECT bgm FROM scope WHERE source='scope.json'").fetchall()}
        rest.sort(key=lambda b: (
            0 if b in user_first else 1,
            0 if (b in seeded_mikan and b in airing) else 1,
            0 if b in airing else 1,
            0 if b in seeded_mikan else 1,
            -b,
        ))
        for bgm in rest:
            if time.monotonic() > stop or _has_ondemand():
                break
            try:
                initial_collect(db, bgm, suffix, headers)
                exported.add(bgm)
                initial += 1
                ok += 1
                _mark_progress("initial_last_bgm", str(bgm))
            except Exception as exc:  # noqa: BLE001
                fail(bgm, exc)

        bg_stop = time.monotonic() if _has_ondemand() else stop
        try:
            art_done = art_backfill(db, suffix, headers, limit=20, deadline=bg_stop)
            if art_done:
                print("art backfill %d" % art_done, flush=True)
        except Exception as exc:  # noqa: BLE001
            print("art backfill failed: %s" % type(exc).__name__, flush=True)
            note_error("海报补齐失败：%s" % type(exc).__name__)
        try:
            changed_summaries = backfill_summaries(db, suffix, headers, limit=60, deadline=bg_stop)
            if changed_summaries:
                print("summary backfill %d" % changed_summaries, flush=True)
        except Exception as exc:  # noqa: BLE001
            print("summary backfill failed: %s" % type(exc).__name__, flush=True)
        try:
            meta_done = backfill_meta(db, suffix, headers, limit=8, deadline=bg_stop)
            if meta_done:
                print("meta backfill %d" % meta_done, flush=True)
        except Exception as exc:  # noqa: BLE001
            print("meta backfill failed: %s" % type(exc).__name__, flush=True)
        export_index(db)
        try:
            build_group_rank(db)
        except Exception as exc:  # noqa: BLE001
            print("group_rank failed: %s" % type(exc).__name__, flush=True)
        try:
            mapped_mikan = db.execute(
                "SELECT count(*) FROM scope s WHERE EXISTS(SELECT 1 FROM effective_mikan m WHERE m.bgm=s.bgm)"
            ).fetchone()[0]
            mapped_anilist = db.execute(
                "SELECT count(*) FROM scope s WHERE EXISTS(SELECT 1 FROM anilist_media a WHERE a.bgm=s.bgm AND a.anilist_id IS NOT NULL)"
            ).fetchone()[0]
        except sqlite3.OperationalError:
            mapped_mikan = mapped_anilist = 0
        status = {
            "last_run": now,
            "finished_at": int(time.time()),
            "ok": ok,
            "errors": errors,
            "scope": len(ids),
            "exported": len(exported),
            "initial": initial,
            "polled": polled,
            "refreshed": refreshed,
            "meta_files": len([p for p in META_DIR.glob("*.json") if p.name not in ("index.json", "collector-status.json")]) if META_DIR.exists() else 0,
            "tmdb": bool(suffix or headers),
            "tmdb_key": bool(suffix or headers),
            "legacy_paths_preserved": bool(
                LEGACY_DB or db.execute("SELECT 1 FROM sync_progress WHERE key='legacy_imported'").fetchone()
            ),
            "mapped_mikan": mapped_mikan,
            "mapped_anilist": mapped_anilist,
            "unmapped": max(0, len(ids) - mapped_mikan),
            "recent_errors": recent_errors(),
        }
        tmp = META_DIR / ".collector-status.tmp"
        tmp.write_text(json.dumps(status, ensure_ascii=False), "utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, META_DIR / "collector-status.json")
        _mark_progress("last_run", str(status["finished_at"]))
        netlib.write_snapshot()
    finally:
        _release_lock(lock)


def status() -> None:
    db = db_rw()
    print(
        json.dumps(
            {
                "scope": [r[0] for r in db.execute("SELECT bgm FROM scope ORDER BY bgm")][:20],
                "scope_count": db.execute("SELECT count(*) FROM scope").fetchone()[0],
                "library": db.execute("SELECT source, count(*) FROM library GROUP BY source").fetchall(),
                "airing": db.execute("SELECT count(*) FROM airing").fetchone()[0],
                "watch": db.execute("SELECT count(*) FROM watch").fetchone()[0],
                "meta": db.execute("SELECT count(*), count(DISTINCT bgm) FROM bgm_meta").fetchone(),
                "paths": db.execute("SELECT category, count(*) FROM paths GROUP BY category").fetchall(),
                "tmdb_key": bool(KEY_FILE.exists()),
            },
            ensure_ascii=False,
        )
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "serve", "once", "status", "export", "reindex", "reart", "ratings", "seed", "calendar", "logos", "grouprank", "rebuild", "catchup", "complete"])
    ap.add_argument("--seconds", type=int, default=300)
    ap.add_argument("--interval", type=int, default=600)
    ap.add_argument("--wait-lock", type=int, default=0)
    ap.add_argument("--bgm", type=int)
    ap.add_argument("--force", action="store_true")
    ap.add_argument("--seasons-only", action="store_true")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--summaries", type=int, default=0)
    args = ap.parse_args()
    if args.cmd == "status":
        status()
        return
    if args.cmd == "catchup":
        catchup(args.seconds)
        return
    if args.cmd == "seed":
        db = db_rw()
        print("library", seed_library(db))
        return
    if args.cmd == "calendar":
        db = db_rw()
        print("airing", refresh_calendar(db, int(time.time()), force=True))
        return
    if args.cmd == "grouprank":
        print("grouprank", build_group_rank(db_rw()))
        return
    if args.cmd == "logos":
        db = db_rw()
        suffix, headers = tmdb_auth()
        _ensure_path_vote_columns(db)
        exported = sorted(int(p.stem) for p in META_DIR.glob("*.json") if p.stem.isdigit()) if META_DIR.exists() else []
        if args.bgm:
            exported = [args.bgm]
        n = skipped = 0
        for bgm in exported:
            if not args.force:
                try:
                    cur = json.loads((META_DIR / ("%d.json" % bgm)).read_text("utf-8"))
                    if (cur.get("images") or {}).get("logo"):
                        skipped += 1
                        continue
                except (OSError, ValueError):
                    pass
            targets = tmdb_targets(db, bgm)
            if not targets:
                continue
            try:
                tmdb_images(db, bgm, targets, suffix, headers)
                export_one(db, bgm)
                n += 1
                if n % 10 == 0:
                    print("logos", n, "/", len(exported), flush=True)
            except Exception as exc:  # noqa: BLE001
                print("logos %s failed: %s" % (bgm, type(exc).__name__), flush=True)
        export_index(db)
        print("logos done", n, "skipped", skipped, "of", len(exported))
        return
    if args.cmd == "reart":
        db = db_rw()
        suffix, headers = tmdb_auth()
        _ensure_path_vote_columns(db)
        exported = sorted(int(p.stem) for p in META_DIR.glob("*.json") if p.stem.isdigit()) if META_DIR.exists() else []
        if args.bgm:
            exported = [args.bgm]
        if args.seasons_only:
            exported = [
                b for b in exported
                if any(t["kind"] == "tv" and t.get("season") is not None and int(t["season"]) >= 1 for t in tmdb_targets(db, b))
            ]
        if args.limit:
            exported = exported[: args.limit]
        n = 0
        workers = max(1, min(int(args.workers or 1), 6))
        if workers > 1:
            from concurrent.futures import ThreadPoolExecutor, as_completed

            def one(b: int) -> bool:
                conn = db_rw()
                try:
                    subject = load_meta_payload(conn, b, "subject") or {}
                    try:
                        reconcile_tv_season(conn, b, subject, suffix, headers)
                    except Exception:
                        pass
                    targets = tmdb_targets(conn, b)
                    if not targets:
                        return False
                    tmdb_images(conn, b, targets, suffix, headers)
                    export_one(conn, b, fetch_summary=False)
                    return True
                except Exception as exc:  # noqa: BLE001
                    print("reart %s failed: %s" % (b, type(exc).__name__), flush=True)
                    return False
                finally:
                    try:
                        conn.close()
                    except Exception:
                        pass

            with ThreadPoolExecutor(max_workers=workers) as ex:
                futs = [ex.submit(one, b) for b in exported]
                for fut in as_completed(futs):
                    if fut.result():
                        n += 1
                        if n % 100 == 0:
                            print("reart %d / %d" % (n, len(exported)), flush=True)
        else:
            for bgm in exported:
                try:
                    subject = load_meta_payload(db, bgm, "subject") or {}
                    try:
                        reconcile_tv_season(db, bgm, subject, suffix, headers)
                    except Exception:
                        pass
                    targets = tmdb_targets(db, bgm)
                    if not targets:
                        continue
                    tmdb_images(db, bgm, targets, suffix, headers)
                    export_one(db, bgm)
                    n += 1
                    if n % 100 == 0:
                        print("reart %d / %d" % (n, len(exported)), flush=True)
                except Exception as exc:  # noqa: BLE001
                    print("reart %s failed: %s" % (bgm, type(exc).__name__), flush=True)
        export_index(db)
        print("reart done", n, "of", len(exported))
        return
    if args.cmd == "ratings":
        db = db_rw()
        suffix, headers = tmdb_auth()
        exported = sorted(int(p.stem) for p in META_DIR.glob("*.json") if p.stem.isdigit()) if META_DIR.exists() else []
        if args.bgm:
            exported = [args.bgm]
        n = 0
        now = int(time.time())
        for bgm in exported:
            try:
                collect_ratings(db, bgm, suffix, headers, now, ttl=0, force=bool(args.force))
                export_one(db, bgm)
                n += 1
                if n % 20 == 0:
                    print("ratings", n, "/", len(exported), flush=True)
            except Exception as exc:  # noqa: BLE001
                print("ratings %s failed: %s" % (bgm, type(exc).__name__), flush=True)
        export_index(db)
        print("ratings done", n, "of", len(exported))
        return
    if args.cmd == "complete":
        db = db_rw()
        bootstrap_mapping(db)
        ensure_legacy_import(db)
        suffix, headers = tmdb_auth()
        total = 0
        while True:
            cap = 20 if not args.limit else min(20, max(0, args.limit - total))
            if cap <= 0:
                break
            n_done = backfill_meta(db, suffix, headers, limit=cap, deadline=None, force=bool(args.force))
            if not n_done:
                break
            total += n_done
            print("complete", total, flush=True)
        export_index(db)
        print("complete done", total)
        return
    if args.cmd == "rebuild":
        db = db_rw()
        bootstrap_mapping(db)
        suffix, headers = tmdb_auth()
        out = rebuild(db, suffix, headers, limit=args.limit, summaries=args.summaries,
                      deadline=None, force=bool(args.force))
        print(json.dumps(out, ensure_ascii=False))
        return
    if args.cmd == "reindex":
        db = db_rw()
        bootstrap_mapping(db)
        ensure_legacy_import(db)
        load_scope(db)
        export_index(db)
        print("reindex done")
        return
    if args.cmd == "export":
        db = db_rw()
        load_scope(db)
        for (bgm,) in db.execute("SELECT bgm FROM scope").fetchall():
            export_one(db, bgm)
        export_index(db)
        return
    if args.cmd == "once":
        if not args.bgm:
            raise SystemExit("--bgm required")
        db = db_rw()
        with db:
            db.execute("INSERT OR REPLACE INTO scope VALUES(?,?,?)", (args.bgm, "cli", int(time.time())))
        suffix, headers = tmdb_auth()
        initial_collect(db, args.bgm, suffix, headers)
        export_index(db)
        return
    if args.cmd == "serve":
        serve(args.seconds, args.interval)
        return
    run(args.seconds, args.wait_lock)


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:  # noqa: BLE001
        print("collector v3 failed: %s" % type(exc).__name__, file=sys.stderr)
        raise