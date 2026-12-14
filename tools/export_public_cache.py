"""Export an allowlisted, credential-free public cache handoff.

This tool is intended for a trusted local operator. It opens explicit source
SQLite files read-only, copies only public cache tables and verified artwork
bytes, and never reads application settings, accounts, transfers or secrets.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import stat
import tempfile
import urllib.parse
import zlib


SCHEMA_VERSION = 1
EXPORTER_VERSION = "public-cache-export-v1"
MAX_RSS_RAW = 1024 * 1024
SAFE_PROVIDERS = {"tmdb", "bangumi", "anilist", "mal", "tvdb"}
SAFE_SOURCES = {"mikan", "garden"}
SAFE_OUTCOMES = {
    "pending", "ready", "empty", "fetch_failed", "budget_skipped", "paused",
    "backoff", "unmapped", "failed", "stale",
}
SAFE_ARTWORK_STATES = {"ready", "stale", "error", "candidate", "missing"}
SAFE_MEDIA_TYPES = {
    "series", "movie", "ova", "ona", "special", "tv", "music", "unknown",
}
SAFE_ID_RE = re.compile(r"^[\w.:~-]{1,200}$", re.UNICODE)
SAFE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,64}$")
SAFE_SOURCE_ID_RE = re.compile(r"^[1-9][0-9]{0,11}$")
SAFE_CACHE_KEY_RE = re.compile(r"^resource-preview:v3:[0-9a-f]{64}$")
FORBIDDEN_KEY_PARTS = (
    "password", "secret", "token", "cookie", "authorization", "api_key",
    "session", "account", "private", "credential", "subscription", "transfer",
    "inventory", "remote_path", "local_path",
)
PRIVATE_PATH_PREFIXES = ("/opt/", "/mnt/", "/data/", "/quest/", "\\\\")
PRIVATE_PATH_RE = re.compile(
    r"(?:^|[\s\"'=])(?:[A-Za-z]:[\\/]|/(?:Users|home|opt|mnt|data|var|tmp|quest)/|\\\\)",
    re.I,
)
PUBLIC_URL_RE = re.compile(r"://")
HEX40_RE = re.compile(r"^[0-9a-f]{40}$", re.I)
SNAPSHOT_ITEM_FIELDS = frozenset((
    "resourceHash", "infohash", "title", "size_bytes", "pubDate", "provider",
    "sources", "seeders", "mikan_reference", "quality_score", "size",
    "sizeBytes", "isBatch", "subgroupId", "subgroupName", "preview_page",
    "preview_group",
))
SNAPSHOT_RELEASE_FIELDS = frozenset((
    "group_id", "group", "version", "version_label", "resolution",
    "subtitle_mode", "codec", "profile", "season", "episodes",
    "explicit_season", "batch", "revision", "episode_review_reason",
))
IMAGE_RULES = {
    "image.tmdb.org": re.compile(
        r"^/t/p/(?:w92|w154|w185|w342|w500|w780|w1280|original)/[A-Za-z0-9_-]+\.(?:jpe?g|png|webp)$",
        re.I,
    ),
    "lain.bgm.tv": re.compile(
        r"^/pic/(?:cover|crt|person|prsn)/[a-z]/(?:[A-Za-z0-9_-]{1,40}/){0,4}[A-Za-z0-9_-]{1,120}\.(?:jpe?g|png|webp)$",
        re.I,
    ),
    "mikanani.me": re.compile(
        r"^/images/(?:Bangumi|Episode)/[A-Za-z0-9_./-]+\.(?:jpe?g|png|webp)$",
        re.I,
    ),
    "s4.anilist.co": re.compile(
        r"^/file/anilistcdn/(?:media|user)/[A-Za-z0-9_./-]+\.(?:jpe?g|png|webp)$",
        re.I,
    ),
}
CACHE_KEY_RE = re.compile(
    r"^(?P<kind>poster|backdrop|episode|person|other):"
    r"(?:(?P<provider>tv|movie):(?P<tmdb_id>[0-9]{1,12})"
    r"(?::s(?P<season>[0-9]{1,4}))?(?::e(?P<episode>[0-9]{1,5}))?"
    r"|bgm:(?P<bgm_kind>subject|character|person):(?P<bangumi_id>[0-9]{1,12}))"
    r"(?::src:[0-9a-f]{24})?$"
)
SAFE_BINARY = re.compile(r"^[0-9a-f]{64}\.(?:jpg|png|webp)$")


def _json(value, default):
    try:
        result = json.loads(value) if value else default
        return result
    except (TypeError, ValueError):
        return default


def _timestamp(value=None):
    if value:
        text = str(value).strip()
        try:
            datetime.datetime.fromisoformat(text.replace("Z", "+00:00"))
            return text
        except ValueError as error:
            raise ValueError("timestamp must be ISO-8601") from error
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def _readonly(path):
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(str(resolved))
    # A normal read transaction sees a consistent SQLite snapshot, including
    # a WAL.  immutable=1 can silently ignore WAL contents on a live database.
    uri = resolved.as_uri() + "?mode=ro"
    db = sqlite3.connect(uri, uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    db.execute("PRAGMA busy_timeout=30000")
    db.execute("BEGIN")
    return resolved, db


def _file_fingerprint(path):
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    stat_result = path.stat()
    return (stat_result.st_size, stat_result.st_mtime_ns, digest.hexdigest())


def _table_exists(db, name):
    return bool(db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
        (name,),
    ).fetchone())


def _columns(db, table):
    if not _table_exists(db, table):
        return set()
    return {row["name"] for row in db.execute(f"PRAGMA table_info({table})")}


def _quick_check(db, label):
    result = db.execute("PRAGMA quick_check").fetchone()[0]
    if result != "ok":
        raise RuntimeError(f"{label} failed SQLite quick_check: {result}")


def _forbidden_key(key):
    lowered = str(key).casefold()
    return any(part in lowered for part in FORBIDDEN_KEY_PARTS)


def _has_private_value(value):
    if not isinstance(value, str):
        return False
    text = value.strip()
    if not text:
        return False
    if _forbidden_key(text):
        return True
    return bool(
        text.startswith(PRIVATE_PATH_PREFIXES)
        or PRIVATE_PATH_RE.search(text)
        or text.casefold().startswith(("file://", "magnet:", "torrent:"))
    )


def _safe_text(value, *, maximum=4000):
    if value is None:
        return ""
    text = str(value).strip()
    if not text or len(text) > maximum:
        return ""
    if _has_private_value(text) or any(ord(char) < 32 for char in text):
        return ""
    return text


def _safe_identifier(value, *, maximum=200):
    text = _safe_text(value, maximum=maximum)
    if not text or not SAFE_ID_RE.fullmatch(text):
        return ""
    return text


def _safe_token(value, *, default=""):
    text = _safe_text(value, maximum=64)
    if not text or not SAFE_TOKEN_RE.fullmatch(text):
        return default
    return text


def _safe_source_id(value):
    text = str(value or "").strip()
    return text if SAFE_SOURCE_ID_RE.fullmatch(text) else ""


def _safe_source(value):
    text = str(value or "").strip().casefold()
    return text if text in SAFE_SOURCES else ""


def _safe_outcome(value, *, default="pending"):
    text = str(value or "").strip().casefold()
    return text if text in SAFE_OUTCOMES else default


def _safe_artwork_state(value, *, default="error"):
    text = str(value or "").strip().casefold()
    return text if text in SAFE_ARTWORK_STATES else default


def _safe_cache_key(value):
    text = str(value or "").strip()
    return text if SAFE_CACHE_KEY_RE.fullmatch(text) else ""


def _safe_scope(value):
    text = _safe_text(value, maximum=4000)
    if not text:
        return ""
    parsed = _json(text, None)
    if not isinstance(parsed, (dict, list)):
        return ""
    clean = _safe_public(parsed)
    if not isinstance(clean, (dict, list)):
        return ""
    return json.dumps(clean, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _safe_bool_int(value):
    return 1 if value in (1, True, "1", "true", "yes", "on") else 0


def _safe_int(value, *, default=0, minimum=None):
    number = _safe_number(value, default=default)
    if number is None:
        return default
    result = int(number)
    return result if minimum is None or result >= minimum else minimum


def _safe_number(value, *, default=None):
    if type(value) in (int, float) and value == value and value not in (float("inf"), float("-inf")):
        return value
    try:
        result = float(value)
        if result == result and result not in (float("inf"), float("-inf")):
            return int(result) if result.is_integer() else result
    except (TypeError, ValueError):
        pass
    return default


def _safe_provenance_url(value):
    if not isinstance(value, str):
        return ""
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except (UnicodeError, ValueError):
        return ""
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.fragment or port:
        return ""
    host = (parsed.hostname or "").casefold()
    if host == "mikanani.me":
        if re.fullmatch(
            r"/RSS/Bangumi\?bangumiId=[1-9][0-9]{0,11}", parsed.path + "?" + parsed.query
        ):
            return f"https://{host}{parsed.path}?{parsed.query}"
    if host == "api.animes.garden":
        if re.fullmatch(
            r"/feed\.xml\?subject=[1-9][0-9]{0,11}", parsed.path + "?" + parsed.query
        ):
            return f"https://{host}{parsed.path}?{parsed.query}"
    return ""


def _safe_scalar(value):
    if value is None or type(value) is bool:
        return value
    if type(value) in (int, float):
        return _safe_number(value)
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or _has_private_value(value):
        return ""
    if value.casefold().startswith(("magnet:", "torrent:", "file:")):
        return ""
    if PUBLIC_URL_RE.search(value):
        image = _image_parts(value)
        if not image:
            return ""
        return "https://" + (
            "image.tmdb.org" if image["provider"] == "tmdb" else
            "lain.bgm.tv" if image["provider"] == "bangumi" else
            "mikanani.me" if image["provider"] == "mikan" else
            "s4.anilist.co"
        ) + image["cdn_path"]
    return value[:4000]


def _safe_public(value, *, depth=0):
    if depth > 8:
        return None
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if _forbidden_key(key):
                continue
            clean = _safe_public(item, depth=depth + 1)
            if clean is not None:
                result[str(key)] = clean
        return result
    if isinstance(value, list):
        return [_safe_public(item, depth=depth + 1) for item in value[:1000]]
    return _safe_scalar(value)


def _compact_snapshot(value):
    if (
        not isinstance(value, dict) or value.get("source") not in {"mikan", "garden"}
        or value.get("page") != 1 or value.get("status")
        or not isinstance(value.get("items"), list)
    ):
        raise ValueError("invalid public snapshot")
    source = value["source"]

    def items(rows):
        result = []
        seen = set()
        for item in rows[:25]:
            if not isinstance(item, dict) or item.get("provider") != source:
                raise ValueError("invalid public snapshot item provider")
            identity = item.get("infohash") or item.get("resourceHash")
            if not isinstance(identity, str) or not HEX40_RE.fullmatch(identity):
                raise ValueError("invalid public snapshot release identity")
            identity = identity.lower()
            if identity in seen:
                continue
            seen.add(identity)
            clean = {
                key: _safe_public(item.get(key))
                for key in SNAPSHOT_ITEM_FIELDS
                if key in item
            }
            release = item.get("release") or {}
            if not isinstance(release, dict):
                raise ValueError("invalid public snapshot release labels")
            clean["release"] = {
                key: _safe_public(release.get(key))
                for key in SNAPSHOT_RELEASE_FIELDS
                if key in release
            }
            result.append(clean)
        return result

    data = {
        "items": items(value["items"]),
        "page": 1,
        "more": bool(value.get("more")),
        "status": {},
        "source": source,
        "groups": [
            {
                key: _safe_public(group.get(key))
                for key in ("id", "name", "more")
                if key in group
            }
            for group in value.get("groups", [])[:500]
            if isinstance(group, dict)
        ],
    }
    for flag in ("preview_rss", "preview_incomplete"):
        if flag in value:
            data[flag] = bool(value[flag])
    if "episode_scope" in value:
        data["episode_scope"] = _safe_public(value["episode_scope"])
        data["preview_complete"] = bool(value.get("preview_complete"))
        for name in ("episode_current_items", "episode_previous_items"):
            if isinstance(value.get(name), list):
                data[name] = items(value[name])
    return data


def _compact_rss(value, bid):
    if not isinstance(value, list):
        raise ValueError("invalid public RSS index")
    garden = str(bid).startswith("garden:")
    source = "garden" if garden else "mikan"
    result = []
    seen = set()
    for row in value[:512]:
        if not isinstance(row, dict) or not isinstance(row.get("resource"), dict):
            raise ValueError("invalid public RSS row")
        resource = {
            key: _safe_public(row["resource"].get(key))
            for key in SNAPSHOT_ITEM_FIELDS
            if key in row["resource"]
        }
        resource["provider"] = source
        resource["sources"] = [source]
        release = row.get("release") or {}
        if not isinstance(release, dict):
            raise ValueError("invalid public RSS release labels")
        release = {
            key: _safe_public(release.get(key))
            for key in SNAPSHOT_RELEASE_FIELDS
            if key in release
        }
        real = str(resource.get("infohash") or "").lower()
        reference = str(resource.get("mikan_reference") or "").lower()
        if garden:
            if not HEX40_RE.fullmatch(real) or resource.get("resourceHash") != real:
                continue
            identity = real
        else:
            if not HEX40_RE.fullmatch(reference) or (real and not HEX40_RE.fullmatch(real)):
                continue
            identity = real or hashlib.sha1(("mikan-ref:" + reference).encode()).hexdigest()
            if resource.get("resourceHash") != identity:
                continue
            resource["infohash"] = real or None
        if identity in seen:
            continue
        seen.add(identity)
        result.append({
            "key": identity,
            "title": _safe_scalar(row.get("title") or resource.get("title") or ""),
            "resource": resource,
            "release": release,
        })
    return result


def _provider_ids(value):
    if not isinstance(value, dict):
        return {}
    result = {}
    for key, item in value.items():
        name = str(key).casefold()
        text = str(item or "").strip()
        if name in SAFE_PROVIDERS and text.isdigit() and int(text) > 0:
            result[name] = text
    return result


def _image_parts(value):
    if not isinstance(value, str) or len(value) > 2048:
        return None
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except (UnicodeError, ValueError):
        return None
    if parsed.scheme != "https" or parsed.username or parsed.password or parsed.query or parsed.fragment or port:
        return None
    host = (parsed.hostname or "").casefold()
    rule = IMAGE_RULES.get(host)
    if not rule or not rule.fullmatch(parsed.path):
        return None
    provider = {
        "image.tmdb.org": "tmdb",
        "lain.bgm.tv": "bangumi",
        "mikanani.me": "mikan",
        "s4.anilist.co": "anilist",
    }[host]
    size_match = re.search(r"/t/p/(w[0-9]+|original)/", parsed.path)
    return {
        "provider": provider,
        "cdn_path": parsed.path,
        "url_size": size_match.group(1) if size_match else "",
    }


def _scope_parts(cache_key):
    match = CACHE_KEY_RE.fullmatch(str(cache_key or ""))
    if not match:
        return None
    kind = match.group("kind")
    if kind == "episode":
        kind = "still"
    elif kind == "other":
        return None
    if match.group("tmdb_id"):
        return {
            "kind": kind,
            "provider": "tmdb",
            "provider_id": match.group("tmdb_id"),
            "season": int(match.group("season")) if match.group("season") else None,
            "episode": int(match.group("episode")) if match.group("episode") else None,
        }
    if kind != "poster":
        return None
    return {
        "kind": kind,
        "provider": "bangumi",
        "provider_id": match.group("bangumi_id"),
        "season": None,
        "episode": None,
    }


def _normalized_episodes(episodes):
    result = []
    if not isinstance(episodes, list):
        return result
    for row in episodes:
        if not isinstance(row, dict):
            continue
        season = row.get("season_number")
        number = row.get("episode_number")
        try:
            season = int(season) if season is not None else None
            number = int(number) if number is not None else None
        except (TypeError, ValueError):
            continue
        if number is None or number < 1:
            continue
        item = {
            "season_number": season,
            "episode_number": number,
        }
        for key, maximum in (
            ("id", 200), ("title", 4000), ("title_zh", 4000),
            ("title_original", 4000), ("overview", 8000),
            ("overview_zh", 8000), ("air_date", 64),
        ):
            value = _safe_text(row.get(key), maximum=maximum)
            if value:
                item[key] = value
        still = _image_parts(row.get("still_url"))
        if still:
            item["still_url"] = "https://" + {
                "tmdb": "image.tmdb.org",
                "bangumi": "lain.bgm.tv",
                "mikan": "mikanani.me",
                "anilist": "s4.anilist.co",
            }[still["provider"]] + still["cdn_path"]
        provider_episode_id = _safe_token(row.get("provider_episode_id"))
        if provider_episode_id:
            item["provider_episode_id"] = provider_episode_id
        result.append(item)
    return result


def _work_payload(payload):
    result = {}
    for key, maximum in (
        ("title", 4000), ("title_zh", 4000), ("title_original", 4000),
        ("release_season", 64), ("status", 128), ("overview", 16000),
        ("media_type", 64), ("format", 64), ("air_date", 64),
    ):
        value = _safe_text(payload.get(key), maximum=maximum)
        if value:
            result[key] = value
    for key in ("image", "poster_url", "backdrop_url", "logo_url"):
        parts = _image_parts(payload.get(key))
        if parts:
            result[key] = "https://" + {
                "tmdb": "image.tmdb.org",
                "bangumi": "lain.bgm.tv",
                "mikan": "mikanani.me",
                "anilist": "s4.anilist.co",
            }[parts["provider"]] + parts["cdn_path"]
    for key in ("year", "air_weekday", "defaultSeason", "downloadSeason"):
        value = _safe_number(payload.get(key))
        if value is not None:
            result[key] = value
    if isinstance(payload.get("seasons"), list):
        result["seasons"] = _safe_public(payload["seasons"])
    if isinstance(payload.get("ratings"), dict):
        result["ratings"] = _safe_public(payload["ratings"])
    result["provider_ids"] = _provider_ids(payload.get("provider_ids"))
    result["episodes"] = _normalized_episodes(payload.get("episodes"))
    return result


def _create_catalog_schema(db):
    db.executescript("""
        CREATE TABLE works(
            id TEXT PRIMARY KEY, canonical_id TEXT NOT NULL, mikan_id TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '', title_original TEXT NOT NULL DEFAULT '',
            year INTEGER, release_season TEXT NOT NULL DEFAULT '',
            season TEXT NOT NULL DEFAULT '', weekday INTEGER,
            media_type TEXT NOT NULL DEFAULT 'series', provider_ids TEXT NOT NULL DEFAULT '{}',
            tmdb_mapping TEXT NOT NULL DEFAULT '{}', episodes TEXT NOT NULL DEFAULT '[]',
            payload TEXT NOT NULL DEFAULT '{}'
        );
        CREATE TABLE identities(
            id INTEGER PRIMARY KEY, source_type TEXT NOT NULL, source_id TEXT NOT NULL,
            title TEXT NOT NULL DEFAULT '', original_title TEXT NOT NULL DEFAULT '',
            year INTEGER, season TEXT NOT NULL DEFAULT '', canonical_id TEXT NOT NULL DEFAULT '',
            status TEXT NOT NULL DEFAULT 'existing', confidence REAL,
            source_image TEXT NOT NULL DEFAULT '', UNIQUE(source_type, source_id)
        );
        CREATE TABLE external_mappings(
            identity_id INTEGER NOT NULL, provider TEXT NOT NULL, external_id TEXT NOT NULL,
            confidence REAL, PRIMARY KEY(identity_id, provider, external_id)
        );
        CREATE TABLE provider_metadata(
            provider TEXT NOT NULL, external_id TEXT NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(provider, external_id)
        );
        CREATE TABLE season_artwork(cache_key TEXT PRIMARY KEY, payload TEXT NOT NULL);
        CREATE TABLE episode_mappings(
            work_id TEXT NOT NULL, bangumi_subject_id TEXT NOT NULL DEFAULT '',
            bangumi_episode_id TEXT NOT NULL DEFAULT '', bangumi_episode_number INTEGER,
            tmdb_id TEXT NOT NULL DEFAULT '', tmdb_season_number INTEGER,
            tmdb_episode_number INTEGER, source TEXT NOT NULL DEFAULT 'existing',
            confidence TEXT NOT NULL DEFAULT 'existing', manual INTEGER NOT NULL DEFAULT 0,
            updated_at REAL NOT NULL DEFAULT 0
        );
        CREATE INDEX works_mikan ON works(mikan_id);
        CREATE INDEX works_season ON works(year, release_season);
        CREATE INDEX works_air_season ON works(year, season, weekday);
        CREATE INDEX mappings_work ON episode_mappings(work_id);
    """)


def _read_works(source):
    table = "catalog_works" if _table_exists(source, "catalog_works") else "works"
    if not _table_exists(source, table):
        raise RuntimeError("catalog database has neither catalog_works nor works")
    cols = _columns(source, table)
    required = {"id", "payload"}
    if not required <= cols:
        raise RuntimeError(f"{table} is missing required public columns")
    selected = [name for name in (
        "id", "mikan_id", "title", "year", "season", "weekday", "payload"
    ) if name in cols]
    rows = []
    for row in source.execute(f"SELECT {','.join(selected)} FROM {table} ORDER BY id"):
        payload = _json(row["payload"], {})
        if not isinstance(payload, dict):
            payload = {}
        work_id = _safe_identifier(row["id"] or payload.get("id"))
        if not work_id:
            continue
        providers = _provider_ids(payload.get("provider_ids"))
        mikan_id = str(
            row["mikan_id"] if "mikan_id" in row.keys() and row["mikan_id"] is not None else
            payload.get("mikan_id") or payload.get("mikanBangumiId") or ""
        )
        if not mikan_id.isdigit():
            mikan_id = ""
        title = _safe_text(
            row["title"] if "title" in row.keys() and row["title"] else
            payload.get("title_zh") or payload.get("title") or ""
        )
        original = _safe_text(payload.get("title_original") or "")
        year = _safe_number(
            row["year"] if "year" in row.keys() and row["year"] is not None else payload.get("year")
        )
        season = _safe_text(
            row["season"] if "season" in row.keys() and row["season"] else
            payload.get("release_season") or ""
        )
        weekday = (
            row["weekday"] if "weekday" in row.keys() and row["weekday"] is not None
            else payload.get("air_weekday")
        )
        weekday = _safe_number(weekday)
        if weekday is not None:
            weekday = int(weekday)
        public = _work_payload(payload)
        rows.append({
            "id": work_id,
            "canonical_id": _safe_identifier(payload.get("canonical_id") or work_id) or work_id,
            "mikan_id": mikan_id,
            "title": title,
            "title_original": original,
            "year": int(year) if year is not None and 1000 <= int(year) <= 3000 else None,
            "release_season": season,
            "weekday": weekday,
            "media_type": (
                _safe_token(payload.get("media_type"), default="series").casefold()
                if _safe_token(payload.get("media_type"), default="series").casefold() in SAFE_MEDIA_TYPES
                else "series"
            ),
            "provider_ids": providers,
            "tmdb_mapping": {
                "id": providers.get("tmdb", ""),
                "default_season": _safe_number(payload.get("defaultSeason")),
                "download_season": _safe_number(payload.get("downloadSeason")),
            } if providers.get("tmdb") else {},
            "episodes": public["episodes"],
            "payload": public,
        })
    return rows


def _write_catalog(output, source, works):
    db = sqlite3.connect(output)
    try:
        _create_catalog_schema(db)
        identity_ids = {}
        for index, work in enumerate(works, 1):
            db.execute(
                "INSERT INTO works VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    work["id"], work["canonical_id"], work["mikan_id"], work["title"],
                    work["title_original"], work["year"], work["release_season"],
                    work["release_season"], work["weekday"],
                    work["media_type"], json.dumps(work["provider_ids"], sort_keys=True),
                    json.dumps(work["tmdb_mapping"], sort_keys=True),
                    json.dumps(work["episodes"], ensure_ascii=False),
                    json.dumps(work["payload"], ensure_ascii=False, sort_keys=True),
                ),
            )
            if work["mikan_id"]:
                identity_ids[work["id"]] = index
                image = ""
                for candidate in (work["payload"].get("poster_url"), work["payload"].get("image")):
                    if _image_parts(candidate):
                        image = candidate
                        break
                db.execute(
                    "INSERT INTO identities VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        index, "MIKAN_BANGUMI", work["mikan_id"], work["title"],
                        work["title_original"], work["year"], work["release_season"],
                        work["canonical_id"], "existing", 1.0, image,
                    ),
                )
                for provider, external_id in work["provider_ids"].items():
                    db.execute(
                        "INSERT INTO external_mappings VALUES(?,?,?,?)",
                        (index, provider.upper(), external_id, 1.0),
                    )
        if _table_exists(source, "episode_mappings"):
            cols = _columns(source, "episode_mappings")
            wanted = [
                "work_id", "bangumi_subject_id", "bangumi_episode_id",
                "bangumi_episode_number", "tmdb_id", "tmdb_season_number",
                "tmdb_episode_number", "source", "confidence", "manual", "updated_at",
            ]
            selected = [name for name in wanted if name in cols]
            order = " ORDER BY id" if "id" in cols else ""
            for row in source.execute(
                f"SELECT {','.join(selected)} FROM episode_mappings{order}"
            ):
                values = {name: row[name] for name in selected}
                work_id = _safe_identifier(values.get("work_id"))
                if not work_id:
                    continue
                values.update(
                    work_id=work_id,
                    bangumi_subject_id=_safe_source_id(values.get("bangumi_subject_id")),
                    bangumi_episode_id=_safe_source_id(values.get("bangumi_episode_id")),
                    bangumi_episode_number=_safe_number(values.get("bangumi_episode_number")),
                    tmdb_id=_safe_source_id(values.get("tmdb_id")),
                    tmdb_season_number=_safe_number(values.get("tmdb_season_number")),
                    tmdb_episode_number=_safe_number(values.get("tmdb_episode_number")),
                    source=_safe_token(values.get("source"), default="existing"),
                    confidence=_safe_token(values.get("confidence"), default="existing"),
                    manual=_safe_bool_int(values.get("manual")),
                    updated_at=_safe_number(values.get("updated_at"), default=0),
                )
                db.execute(
                    "INSERT INTO episode_mappings VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                    tuple(values.get(name) for name in wanted),
                )
        if _table_exists(source, "provider_metadata"):
            cols = _columns(source, "provider_metadata")
            if {"provider", "external_id", "payload"} <= cols:
                for row in source.execute(
                    "SELECT provider,external_id,payload FROM provider_metadata"
                ):
                    provider = str(row["provider"] or "").casefold()
                    external_id = _safe_source_id(row["external_id"])
                    payload = _safe_public(_json(row["payload"], {}))
                    if provider in SAFE_PROVIDERS and external_id and isinstance(payload, dict):
                        db.execute(
                            "INSERT OR REPLACE INTO provider_metadata VALUES(?,?,?)",
                            (provider, external_id, json.dumps(payload, ensure_ascii=False, sort_keys=True)),
                        )
        if _table_exists(source, "season_artwork"):
            cols = _columns(source, "season_artwork")
            if {"cache_key", "payload"} <= cols:
                for row in source.execute("SELECT cache_key,payload FROM season_artwork"):
                    cache_key = str(row["cache_key"] or "")
                    if not CACHE_KEY_RE.fullmatch(cache_key):
                        continue
                    payload = _safe_public(_json(row["payload"], {}))
                    if isinstance(payload, dict):
                        db.execute(
                            "INSERT OR REPLACE INTO season_artwork VALUES(?,?)",
                            (cache_key, json.dumps(payload, ensure_ascii=False, sort_keys=True)),
                        )
        db.commit()
        _quick_check(db, "exported catalog.sqlite")
    finally:
        db.close()


def _provider_work_index(works):
    result = {}
    for work in works:
        for provider, external_id in work["provider_ids"].items():
            result.setdefault((provider, str(external_id)), set()).add(work["id"])
    return result


def _artwork_from_works(works):
    rows = []
    for work in works:
        providers = work["provider_ids"]
        candidates = (
            ("poster", work["payload"].get("poster_url")),
            ("poster", work["payload"].get("image")),
            ("backdrop", work["payload"].get("backdrop_url")),
            ("logo", work["payload"].get("logo_url")),
        )
        seen = set()
        for kind, url in candidates:
            parts = _image_parts(url)
            if not parts or (kind, url) in seen:
                continue
            seen.add((kind, url))
            provider = parts["provider"]
            rows.append({
                "work_id": work["id"],
                "canonical_id": work["canonical_id"],
                "provider": provider,
                "provider_id": providers.get(provider, ""),
                "tmdb_season": None,
                "episode_number": None,
                "kind": kind,
                "cdn_path": parts["cdn_path"],
                "url_size": parts["url_size"],
                "language": "",
                "textless_status": "original" if provider in {"bangumi", "anilist", "mikan"} else "unverified",
                "width": None,
                "height": None,
                "verified_at": "",
                "status": "cdn-only",
                "local_cache_key": "",
                "local_file_name": "",
                "local_file_sha256": "",
                "local_file_bytes": None,
                "local_fetched_at": "",
            })
        for episode in work["episodes"]:
            url = episode.get("still_url")
            parts = _image_parts(url)
            if not parts:
                continue
            provider = parts["provider"]
            rows.append({
                "work_id": work["id"],
                "canonical_id": work["canonical_id"],
                "provider": provider,
                "provider_id": providers.get(provider, ""),
                "tmdb_season": episode.get("season_number"),
                "episode_number": episode.get("episode_number"),
                "kind": "still",
                "cdn_path": parts["cdn_path"],
                "url_size": parts["url_size"],
                "language": "",
                "textless_status": "not-applicable",
                "width": None,
                "height": None,
                "verified_at": "",
                "status": "cdn-only",
                "local_cache_key": "",
                "local_file_name": "",
                "local_file_sha256": "",
                "local_file_bytes": None,
                "local_fetched_at": "",
            })
    return rows


def _read_regular_file(path, root):
    """Read one regular file through a descriptor and reject links/races."""
    try:
        path.resolve().relative_to(root)
    except (OSError, ValueError):
        return None
    try:
        before = os.lstat(path)
    except OSError:
        return None
    if not stat.S_ISREG(before.st_mode) or before.st_nlink != 1:
        return None
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        descriptor = os.open(path, flags)
    except OSError:
        return None
    try:
        opened = os.fstat(descriptor)
        if (
            not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1
            or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)
        ):
            return None
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            raw = handle.read()
        completed = os.fstat(descriptor)
        if (
            completed.st_nlink != 1
            or completed.st_size != before.st_size
            or completed.st_mtime_ns != before.st_mtime_ns
            or len(raw) != before.st_size
        ):
            return None
        return raw
    except OSError:
        return None
    finally:
        os.close(descriptor)


def _clean_image(raw, mime_type, file_name):
    """Validate an image and return metadata-free bytes in its original format."""
    try:
        from PIL import Image, UnidentifiedImageError
    except ImportError as error:
        raise RuntimeError("Pillow is required to validate exported artwork") from error
    try:
        image = Image.open(io.BytesIO(raw))
        image.load()
    except (OSError, UnidentifiedImageError, ValueError):
        return None
    formats = {"JPEG": ("image/jpeg", "jpg"), "PNG": ("image/png", "png"), "WEBP": ("image/webp", "webp")}
    expected = formats.get(str(image.format or "").upper())
    if not expected or getattr(image, "is_animated", False):
        return None
    expected_mime, extension = expected
    if Path(file_name).suffix.lower().lstrip(".") != extension:
        return None
    declared = str(mime_type or "").strip().casefold()
    if declared and declared != expected_mime:
        return None
    # Re-encode through a fresh image object so EXIF/XMP/text chunks do not
    # travel with the public cache handoff.
    mode = "RGBA" if "A" in image.getbands() else "RGB"
    clean = image.convert(mode)
    output = io.BytesIO()
    if expected_mime == "image/jpeg":
        clean.save(output, format="JPEG", quality=95, optimize=True)
    elif expected_mime == "image/png":
        clean.save(output, format="PNG", optimize=True)
    else:
        clean.save(output, format="WEBP", quality=95, method=6)
    return output.getvalue(), expected_mime, image.width, image.height


def _artwork_rows(output, source, works, artwork_root):
    rows = _artwork_from_works(works)
    index = {
        (
            row["work_id"], row["provider"], row["provider_id"], row["kind"],
            row["tmdb_season"], row["episode_number"], row["cdn_path"],
        ): row
        for row in rows
    }
    work_index = _provider_work_index(works)
    copied = 0
    missing = 0
    mismatched = 0
    if _table_exists(source, "artwork_cache"):
        root = Path(artwork_root).expanduser().resolve() if artwork_root else None
        files_dir = output / "artwork-files"
        if root:
            files_dir.mkdir(parents=True, exist_ok=True)
        for cache_row in source.execute(
            """SELECT cache_key,kind,source_url,file_name,mime_type,size,sha256,
                      state,verified_textless,fetched_at
               FROM artwork_cache ORDER BY cache_key"""
        ):
            parts = _scope_parts(cache_row["cache_key"])
            image = _image_parts(cache_row["source_url"])
            if not parts or not image or parts["provider"] != image["provider"]:
                continue
            candidates = work_index.get((parts["provider"], parts["provider_id"]), set())
            work_id = next(iter(candidates)) if len(candidates) == 1 else ""
            work = next((item for item in works if item["id"] == work_id), {})
            row = {
                "work_id": work_id,
                "canonical_id": work.get("canonical_id", ""),
                "provider": parts["provider"],
                "provider_id": parts["provider_id"],
                "tmdb_season": parts["season"],
                "episode_number": parts["episode"],
                "kind": parts["kind"],
                "cdn_path": image["cdn_path"],
                "url_size": image["url_size"],
                "language": "",
                "textless_status": (
                    "not-applicable" if parts["kind"] == "still" else
                    "original" if parts["provider"] != "tmdb" else
                    "textless" if cache_row["verified_textless"] else "unverified"
                ),
                "width": None,
                "height": None,
                "verified_at": _safe_text(cache_row["fetched_at"], maximum=64),
                "status": _safe_artwork_state(cache_row["state"]),
                "local_cache_key": str(cache_row["cache_key"]),
                "local_file_name": "",
                "local_file_sha256": "",
                "local_file_bytes": None,
                "local_fetched_at": _safe_text(cache_row["fetched_at"], maximum=64),
            }
            file_name = str(cache_row["file_name"] or "")
            local = root / file_name if root and SAFE_BINARY.fullmatch(file_name) else None
            raw = _read_regular_file(local, root) if local else None
            if raw is not None:
                digest = hashlib.sha256(raw).hexdigest()
                size = len(raw)
                expected_size = _safe_int(cache_row["size"], default=-1)
                if digest != str(cache_row["sha256"] or "") or size != expected_size:
                    mismatched += 1
                else:
                    clean = _clean_image(raw, cache_row["mime_type"], file_name)
                    if clean is None:
                        mismatched += 1
                    else:
                        body, _, width, height = clean
                        target_name = hashlib.sha256(body).hexdigest() + Path(file_name).suffix.lower()
                        target = files_dir / target_name
                        target.write_bytes(body)
                        target.chmod(0o600)
                        if hashlib.sha256(target.read_bytes()).hexdigest() != hashlib.sha256(body).hexdigest():
                            raise RuntimeError("artwork output hash verification failed")
                        row.update(
                            local_file_name=f"artwork-files/{target_name}",
                            local_file_sha256=hashlib.sha256(body).hexdigest(),
                            local_file_bytes=len(body),
                            width=width,
                            height=height,
                        )
                        copied += 1
            elif cache_row["file_name"]:
                missing += 1
            key = (
                row["work_id"], row["provider"], row["provider_id"], row["kind"],
                row["tmdb_season"], row["episode_number"], row["cdn_path"],
            )
            if key in index:
                index[key].update({
                    "local_cache_key": row["local_cache_key"],
                    "local_file_name": row["local_file_name"],
                    "local_file_sha256": row["local_file_sha256"],
                    "local_file_bytes": row["local_file_bytes"],
                    "local_fetched_at": row["local_fetched_at"],
                    "width": row["width"],
                    "height": row["height"],
                    "verified_at": row["verified_at"],
                    "status": row["status"],
                    "textless_status": row["textless_status"],
                })
            else:
                rows.append(row)
                index[key] = row
    return rows, {"copied": copied, "missing": missing, "mismatched": mismatched}


def _write_jsonl(path, rows):
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(_safe_public(row), ensure_ascii=False, sort_keys=True) + "\n")


def _write_provenance(path, rows):
    cleaned = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        source = _safe_source(row.get("source"))
        original_url = _safe_provenance_url(row.get("original_url"))
        if not source or not original_url:
            continue
        cleaned.append({
            "source": source,
            "original_url": original_url,
            "request_kind": _safe_token(row.get("request_kind")),
            "requested_at": _safe_number(row.get("requested_at"), default=0),
            "response_status": _safe_int(row.get("response_status"), default=0),
            "content_type": _safe_text(row.get("content_type"), maximum=128),
            "etag_or_last_modified": _safe_text(row.get("etag_or_last_modified"), maximum=512),
            "parser_version": _safe_token(row.get("parser_version")),
            "item_count": _safe_int(row.get("item_count"), default=0, minimum=0),
            "success": bool(row.get("success")),
            "failure_code": _safe_token(row.get("failure_code")),
            "retry_after": _safe_text(row.get("retry_after"), maximum=128),
            "stale_after": _safe_number(row.get("stale_after"), default=0),
            "origin": _safe_token(row.get("origin")),
        })
    path.write_text(
        json.dumps(cleaned, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _decode_snapshot(row):
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(row["payload"], 512 * 1024 + 1)
        if (
            len(raw) > 512 * 1024 or not decoder.eof or decoder.unused_data
            or len(raw) != row["raw_bytes"]
        ):
            return None
        value = json.loads(raw)
    except (TypeError, ValueError, zlib.error):
        return None
    if (
        not isinstance(value, dict) or value.get("source") != row["source"]
        or value.get("page") != 1 or not isinstance(value.get("items"), list)
    ):
        return None
    try:
        return _compact_snapshot(value)
    except ValueError:
        return None


def _decode_rss(row):
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(row["data"], MAX_RSS_RAW + 1)
        if len(raw) > MAX_RSS_RAW or not decoder.eof or decoder.unused_data:
            return None
        value = json.loads(raw)
    except (TypeError, ValueError, zlib.error):
        return None
    try:
        return _compact_rss(value, row["bid"])
    except ValueError:
        return None


def _safe_rss_bid(value):
    text = str(value or "").strip()
    if text.startswith("garden:"):
        source_id = _safe_source_id(text[7:])
        return f"garden:{source_id}" if source_id else ""
    return _safe_source_id(text)


def _provenance_url(source, source_id):
    if source == "mikan":
        return _safe_provenance_url(
            f"https://mikanani.me/RSS/Bangumi?bangumiId={source_id}"
        )
    if source == "garden":
        return _safe_provenance_url(
            f"https://api.animes.garden/feed.xml?subject={source_id}"
        )
    return ""


def _write_resource_cache(output, source, now):
    db = sqlite3.connect(output)
    garden_rows = []
    provenance = []
    counts = {"snapshots": 0, "targets": 0, "episode_targets": 0, "rss": 0}
    try:
        db.executescript("""
            CREATE TABLE snapshots(
                key TEXT PRIMARY KEY, source TEXT NOT NULL, source_id TEXT NOT NULL,
                work_id TEXT NOT NULL DEFAULT '', scope TEXT NOT NULL DEFAULT '',
                verified_at REAL NOT NULL, expires_at REAL NOT NULL, status TEXT NOT NULL,
                item_count INTEGER NOT NULL, payload TEXT NOT NULL
            );
            CREATE TABLE targets(
                source TEXT NOT NULL, source_id TEXT NOT NULL, work_id TEXT NOT NULL DEFAULT '',
                priority INTEGER NOT NULL DEFAULT 0, dirty INTEGER NOT NULL DEFAULT 1,
                due REAL NOT NULL DEFAULT 0, last_outcome TEXT NOT NULL DEFAULT 'pending',
                generation INTEGER NOT NULL DEFAULT 0, key TEXT NOT NULL,
                PRIMARY KEY(source, source_id, key)
            );
            CREATE TABLE episode_targets(
                source TEXT NOT NULL, source_id TEXT NOT NULL, work_id TEXT NOT NULL,
                scope TEXT NOT NULL, cursor INTEGER NOT NULL DEFAULT 1,
                complete INTEGER NOT NULL DEFAULT 0, due REAL NOT NULL DEFAULT 0,
                last_outcome TEXT NOT NULL DEFAULT 'pending',
                generation INTEGER NOT NULL DEFAULT 0, key TEXT NOT NULL,
                PRIMARY KEY(source, source_id, key)
            );
            CREATE TABLE mikan_rss_index(
                bid TEXT PRIMARY KEY, observed_at REAL NOT NULL, payload TEXT NOT NULL,
                payload_bytes INTEGER NOT NULL, parser_version TEXT NOT NULL,
                item_count INTEGER NOT NULL
            );
            CREATE INDEX snapshots_source ON snapshots(source, source_id);
            CREATE INDEX targets_due ON targets(source, dirty, due, priority);
        """)
        target_rows = {}
        if _table_exists(source, "targets"):
            for row in source.execute(
                "SELECT key,source,source_id,work_id,priority,dirty,due,last_outcome,generation "
                "FROM targets ORDER BY source,source_id,key"
            ):
                source_name = _safe_source(row["source"])
                source_id = _safe_source_id(row["source_id"])
                key = _safe_cache_key(row["key"])
                if not source_name or not source_id or not key:
                    continue
                clean = {
                    "source": source_name,
                    "source_id": source_id,
                    "work_id": _safe_identifier(row["work_id"]),
                    "priority": _safe_int(row["priority"], default=0),
                    "dirty": _safe_bool_int(row["dirty"]),
                    "due": _safe_number(row["due"], default=0),
                    "last_outcome": _safe_outcome(row["last_outcome"]),
                    "generation": _safe_int(row["generation"], default=0, minimum=0),
                    "key": key,
                }
                target_rows[(source_name, source_id, key)] = clean
                db.execute(
                    "INSERT INTO targets VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        clean["source"], clean["source_id"], clean["work_id"],
                        clean["priority"], clean["dirty"], clean["due"],
                        clean["last_outcome"], clean["generation"], clean["key"],
                    ),
                )
                counts["targets"] += 1
        episode_rows = {}
        if _table_exists(source, "episode_targets"):
            for row in source.execute(
                "SELECT key,source,source_id,work_id,scope,cursor,complete,due,last_outcome,generation "
                "FROM episode_targets ORDER BY source,source_id,key"
            ):
                source_name = _safe_source(row["source"])
                source_id = _safe_source_id(row["source_id"])
                key = _safe_cache_key(row["key"])
                work_id = _safe_identifier(row["work_id"])
                scope = _safe_scope(row["scope"])
                if not source_name or not source_id or not key or not work_id or not scope:
                    continue
                clean = {
                    "source": source_name,
                    "source_id": source_id,
                    "work_id": work_id,
                    "scope": scope,
                    "cursor": _safe_int(row["cursor"], default=1, minimum=1),
                    "complete": _safe_bool_int(row["complete"]),
                    "due": _safe_number(row["due"], default=0),
                    "last_outcome": _safe_outcome(row["last_outcome"]),
                    "generation": _safe_int(row["generation"], default=0, minimum=0),
                    "key": key,
                }
                episode_rows[(source_name, source_id, key)] = clean
                db.execute(
                    "INSERT INTO episode_targets VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        clean["source"], clean["source_id"], clean["work_id"],
                        clean["scope"], clean["cursor"], clean["complete"],
                        clean["due"], clean["last_outcome"], clean["generation"],
                        clean["key"],
                    ),
                )
                counts["episode_targets"] += 1
        if _table_exists(source, "snapshots"):
            for row in source.execute(
                "SELECT key,source,source_id,verified,payload,raw_bytes,item_count "
                "FROM snapshots ORDER BY source,source_id,key"
            ):
                source_name = _safe_source(row["source"])
                source_id = _safe_source_id(row["source_id"])
                key = _safe_cache_key(row["key"])
                verified = _safe_number(row["verified"])
                value = _decode_snapshot(row) if source_name and source_id and key else None
                if value is None or verified is None:
                    continue
                target = (
                    episode_rows.get((source_name, source_id, key))
                    or target_rows.get((source_name, source_id, key))
                    or {}
                )
                scope = _safe_scope(target.get("scope")) if target.get("scope") else ""
                work_id = _safe_identifier(target.get("work_id"))
                item_count = len(value.get("items", []))
                lifetime = 7 * 86400 if item_count else 86400
                status = "ready" if item_count else "empty"
                payload = json.dumps(
                    value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                )
                db.execute(
                    "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        key, source_name, source_id, work_id, scope,
                        verified, verified + lifetime, status, item_count, payload,
                    ),
                )
                counts["snapshots"] += 1
                if source_name == "garden":
                    for item in value.get("items", []):
                        if not isinstance(item, dict):
                            continue
                        release = item.get("release") if isinstance(item.get("release"), dict) else {}
                        identity = str(item.get("infohash") or item.get("resourceHash") or "").lower()
                        if not HEX40_RE.fullmatch(identity):
                            continue
                        garden_rows.append({
                            "subject_id": source_id,
                            "work_id": work_id,
                            "resource_id": identity,
                            "infohash": identity,
                            "title": _safe_text(item.get("title"), maximum=4000),
                            "published_at": _safe_text(item.get("pubDate"), maximum=64),
                            "size_bytes": _safe_number(
                                item.get("size_bytes") or item.get("sizeBytes") or item.get("size")
                            ),
                            "seeders": _safe_number(item.get("seeders")),
                            "season": _safe_number(release.get("season")),
                            "episodes": _safe_public(release.get("episodes") or []),
                            "is_batch": bool(release.get("batch") or item.get("isBatch")),
                            "release": _safe_public(release),
                            "fetched_at": verified,
                            "verified_at": verified,
                            "expires_at": verified + lifetime,
                            "stale": False,
                            "failure_state": "",
                        })
                url = _provenance_url(source_name, source_id)
                if url:
                    provenance.append({
                        "source": source_name,
                        "original_url": url,
                        "request_kind": "cached-public-snapshot",
                        "requested_at": verified,
                        "response_status": 200,
                        "content_type": "application/json",
                        "etag_or_last_modified": "",
                        "parser_version": EXPORTER_VERSION,
                        "item_count": item_count,
                        "success": True,
                        "failure_code": "",
                        "retry_after": "",
                        "stale_after": verified + lifetime,
                        "origin": "local-cache-derived",
                    })
        if _table_exists(source, "mikan_rss_index"):
            for row in source.execute(
                "SELECT bid,ts,data,size FROM mikan_rss_index ORDER BY bid"
            ):
                bid = _safe_rss_bid(row["bid"])
                observed = _safe_number(row["ts"])
                value = _decode_rss({**dict(row), "bid": bid}) if bid else None
                if value is None or observed is None:
                    continue
                payload = json.dumps(
                    value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                )
                db.execute(
                    "INSERT INTO mikan_rss_index VALUES(?,?,?,?,?,?)",
                    (
                        bid, observed, payload, len(payload.encode("utf-8")),
                        EXPORTER_VERSION, len(value),
                    ),
                )
                counts["rss"] += 1
                source_name = "garden" if bid.startswith("garden:") else "mikan"
                source_id = bid.split(":", 1)[-1]
                url = _provenance_url(source_name, source_id)
                if url:
                    provenance.append({
                        "source": source_name,
                        "original_url": url,
                        "request_kind": "cached-rss-index",
                        "requested_at": observed,
                        "response_status": 200,
                        "content_type": "application/rss+xml",
                        "etag_or_last_modified": "",
                        "parser_version": EXPORTER_VERSION,
                        "item_count": len(value),
                        "success": True,
                        "failure_code": "",
                        "retry_after": "",
                        "stale_after": observed + 7 * 86400,
                        "origin": "local-cache-derived",
                    })
        db.commit()
        _quick_check(db, "exported resource-cache.sqlite")
    finally:
        db.close()
    unique = {}
    for row in garden_rows:
        unique.setdefault((row["subject_id"], row["infohash"], row["title"]), row)
    return list(unique.values()), provenance, counts


def _manifest(output, *, generated_at, source_revision, source_snapshot_time, counts, privacy):
    files = []
    for path in sorted(item for item in output.rglob("*") if item.is_file()):
        raw = path.read_bytes()
        files.append({
            "path": path.relative_to(output).as_posix(),
            "bytes": len(raw),
            "sha256": hashlib.sha256(raw).hexdigest(),
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "exporter_version": EXPORTER_VERSION,
        "generated_at": generated_at,
        "source_revision": source_revision,
        "source_snapshot_time": source_snapshot_time,
        "files": files,
        "counts": counts,
        "privacy_attestation": privacy,
    }


def _privacy_scan(output):
    markers = (
        "private_password", "private_api", "private_cookie", "private_token",
        "private_secret", "private_credential", "cookie_encrypted", "password",
        "authorization:", "api_key", "secret.key", "credential", "subscription",
        "transfer_id", "inventory_id", "account_id", "accountid", "session_id",
        "remote_path", "local_path",
    )
    forbidden = []

    def scan_text(text, location):
        lowered = text.casefold()
        for marker in markers:
            if marker in lowered:
                forbidden.append(f"{location}:{marker}")
        if (
            PRIVATE_PATH_RE.search(text)
            or text.strip().startswith(PRIVATE_PATH_PREFIXES)
            or lowered.startswith(("magnet:", "torrent:", "file://"))
        ):
            forbidden.append(f"{location}:private-or-download-value")
        for match in re.finditer(r"https?://[^\s\"'<>]+", text):
            candidate = match.group(0).rstrip("),.;]")
            if not (_image_parts(candidate) or _safe_provenance_url(candidate)):
                forbidden.append(f"{location}:non-public-url")

    for path in output.rglob("*"):
        if not path.is_file() or path.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}:
            continue
        location = path.relative_to(output).as_posix()
        if path.suffix.lower() == ".sqlite":
            with contextlib.closing(sqlite3.connect(path)) as db:
                db.row_factory = sqlite3.Row
                tables = [
                    row[0] for row in db.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
                    )
                ]
                for table in tables:
                    columns = [
                        row["name"] for row in db.execute(f"PRAGMA table_info({table})")
                    ]
                    for column in columns:
                        scan_text(column, f"{location}:{table}.column")
                    quoted_table = '"' + table.replace('"', '""') + '"'
                    for row in db.execute(f"SELECT * FROM {quoted_table}"):
                        for column in columns:
                            value = row[column]
                            if value is None:
                                continue
                            if isinstance(value, bytes):
                                try:
                                    value = value.decode("utf-8")
                                except UnicodeDecodeError:
                                    value = value.decode("latin-1")
                            scan_text(str(value), f"{location}:{table}.{column}")
        else:
            text = path.read_text(encoding="utf-8")
            if path.name == "MANIFEST.json":
                manifest = json.loads(text)
                manifest.pop("privacy_attestation", None)
                text = json.dumps(manifest, ensure_ascii=False, sort_keys=True)
            scan_text(text, location)
    if forbidden:
        raise RuntimeError("privacy scan failed: " + ", ".join(sorted(set(forbidden))))


@contextlib.contextmanager
def _exclusive_output_lock(output):
    output.parent.mkdir(parents=True, exist_ok=True)
    lock_path = output.parent / f".{output.name}.export.lock"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        descriptor = os.open(lock_path, flags, 0o600)
    except FileExistsError as error:
        raise FileExistsError(f"public-cache export already in progress: {lock_path}") from error
    try:
        os.write(descriptor, f"pid={os.getpid()}\n".encode("ascii"))
        if output.exists():
            raise FileExistsError(str(output))
        yield
    finally:
        os.close(descriptor)
        try:
            lock_path.unlink()
        except FileNotFoundError:
            pass


def export_public_cache(
    *,
    catalog_db,
    resource_db,
    artwork_root,
    output,
    source_revision,
    source_snapshot_time=None,
    generated_at=None,
):
    output = Path(output).expanduser().resolve()
    with _exclusive_output_lock(output):
        catalog_path, catalog = _readonly(catalog_db)
        resource_path, resource = _readonly(resource_db)
        generated = _timestamp(generated_at)
        snapshot_time = _timestamp(source_snapshot_time or generated)
        before = {
            catalog_path: _file_fingerprint(catalog_path),
            resource_path: _file_fingerprint(resource_path),
        }
        temporary = Path(tempfile.mkdtemp(prefix=f".{output.name}-", dir=output.parent))
        try:
            _quick_check(catalog, "source catalog")
            _quick_check(resource, "source resource cache")
            works = _read_works(catalog)
            _write_catalog(temporary / "catalog.sqlite", catalog, works)
            artwork_rows, artwork_counts = _artwork_rows(temporary, catalog, works, artwork_root)
            _write_jsonl(temporary / "artwork-index.jsonl", artwork_rows)
            garden_rows, provenance, resource_counts = _write_resource_cache(
                temporary / "resource-cache.sqlite", resource, generated
            )
            _write_jsonl(temporary / "garden-resources.jsonl", garden_rows)
            _write_provenance(temporary / "source-provenance.json", provenance)
            for path in temporary.iterdir():
                if path.is_file():
                    path.chmod(0o600)
            if (temporary / "artwork-files").is_dir():
                (temporary / "artwork-files").chmod(0o700)
            with contextlib.closing(sqlite3.connect(temporary / "catalog.sqlite")) as exported_catalog:
                episode_mapping_count = exported_catalog.execute(
                    "SELECT COUNT(*) FROM episode_mappings"
                ).fetchone()[0]
            counts = {
                "works": len(works),
                "episode_mappings": episode_mapping_count,
                "artwork_rows": len(artwork_rows),
                "artwork_files": artwork_counts["copied"],
                "artwork_files_missing": artwork_counts["missing"],
                "artwork_files_mismatched": artwork_counts["mismatched"],
                "resource_snapshots": resource_counts["snapshots"],
                "resource_targets": resource_counts["targets"],
                "episode_targets": resource_counts["episode_targets"],
                "rss_indexes": resource_counts["rss"],
                "garden_resources": len(garden_rows),
            }
            privacy = {
                "allowlisted_public_tables_only": True,
                "read_accounts": False,
                "read_credentials": False,
                "read_environment": False,
                "read_transfers_or_subscriptions": False,
                "source_databases_opened_read_only": True,
                "source_databases_sha256_unchanged": True,
                "private_paths_excluded": True,
                "network_access_performed": False,
            }
            manifest = _manifest(
                temporary,
                generated_at=generated,
                source_revision=source_revision,
                source_snapshot_time=snapshot_time,
                counts=counts,
                privacy=privacy,
            )
            (temporary / "MANIFEST.json").write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            (temporary / "MANIFEST.json").chmod(0o600)
            _privacy_scan(temporary)
            after = {
                catalog_path: _file_fingerprint(catalog_path),
                resource_path: _file_fingerprint(resource_path),
            }
            if before != after:
                raise RuntimeError("source database changed while exporting")
            if output.exists():
                raise FileExistsError(str(output))
            os.replace(temporary, output)
            return {"output": str(output), "counts": counts, "files": len(manifest["files"])}
        finally:
            catalog.close()
            resource.close()
            if temporary.exists():
                shutil.rmtree(temporary)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--catalog-db", type=Path, required=True)
    parser.add_argument("--resource-db", type=Path, required=True)
    parser.add_argument("--artwork-root", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--source-snapshot-time")
    parser.add_argument("--generated-at")
    args = parser.parse_args(argv)
    result = export_public_cache(
        catalog_db=args.catalog_db,
        resource_db=args.resource_db,
        artwork_root=args.artwork_root,
        output=args.output,
        source_revision=args.source_revision,
        source_snapshot_time=args.source_snapshot_time,
        generated_at=args.generated_at,
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
