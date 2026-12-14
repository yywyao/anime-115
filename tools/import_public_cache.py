"""Import a verified public-cache exchange into an empty Anime115 data root.

The exchange directory is treated as untrusted input. The importer verifies
the manifest and privacy attestation, validates both SQLite databases, then
rebuilds the application's runtime resource cache with positive allowlists.
It never reads application credentials or private runtime state.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import zlib


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

from mikan115.resource_preview import PublicPreviewCache
from mikan115.rss_preview_local import (
    MAX_TOTAL as RSS_MAX_TOTAL,
    _clean as clean_rss,
)
from tools.export_public_cache import SAFE_OUTCOMES, _privacy_scan


SCHEMA_VERSION = 1
IMPORTER_VERSION = "public-cache-import-v2"
REQUIRED_FILES = frozenset((
    "artwork-index.jsonl",
    "catalog.sqlite",
    "garden-resources.jsonl",
    "resource-cache.sqlite",
    "source-provenance.json",
))
PRIVACY_TRUE = frozenset((
    "allowlisted_public_tables_only",
    "private_paths_excluded",
    "source_databases_opened_read_only",
    "source_databases_sha256_unchanged",
))
PRIVACY_FALSE = frozenset((
    "network_access_performed",
    "read_accounts",
    "read_credentials",
    "read_environment",
    "read_transfers_or_subscriptions",
))
SOURCE_ID = re.compile(r"^[1-9][0-9]{0,11}$")
SOURCE = frozenset(("mikan", "garden"))
WORK_ID = re.compile(r"^[\w.:~-]{1,200}$", re.UNICODE)
HEX40 = re.compile(r"^[0-9a-f]{40}$", re.I)
MAX_RSS_RAW = 1024 * 1024


def _json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"invalid JSON: {Path(path).name}") from error


def _number(value, *, default=None):
    if value is None and default is not None:
        return default
    if type(value) not in (int, float):
        raise ValueError("invalid numeric value")
    return float(value)


def _integer(value, *, default=None, minimum=None):
    if value is None and default is not None:
        return default
    if type(value) is not int:
        raise ValueError("invalid integer value")
    if minimum is not None and value < minimum:
        raise ValueError("integer below minimum")
    return value


def _safe_outcome(value, *, default="pending"):
    text = str(value or "").strip().casefold()
    return text if text in SAFE_OUTCOMES else default


def _relative_path(value):
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError("invalid manifest path")
    path = Path(value)
    if path.is_absolute() or any(part in ("", ".", "..") for part in path.parts):
        raise ValueError("unsafe manifest path")
    return value


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for chunk in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _verify_manifest(cache_root):
    raw_root = Path(cache_root).expanduser()
    if raw_root.is_symlink():
        raise ValueError("public cache root must be a real directory")
    root = raw_root.resolve()
    if not root.is_dir():
        raise ValueError("public cache root must be a real directory")
    manifest_path = root / "MANIFEST.json"
    if not manifest_path.is_file() or manifest_path.is_symlink():
        raise ValueError("MANIFEST.json is missing")
    manifest = _json(manifest_path)
    if not isinstance(manifest, dict):
        raise ValueError("invalid manifest")
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("unsupported public-cache schema")
    if manifest.get("exporter_version") != "public-cache-export-v1":
        raise ValueError("unsupported public-cache exporter")
    privacy = manifest.get("privacy_attestation")
    if not isinstance(privacy, dict):
        raise ValueError("missing privacy attestation")
    if any(privacy.get(key) is not True for key in PRIVACY_TRUE):
        raise ValueError("public-cache privacy attestation is incomplete")
    if any(privacy.get(key) is not False for key in PRIVACY_FALSE):
        raise ValueError("public-cache privacy attestation is not clean")
    counts = manifest.get("counts")
    if not isinstance(counts, dict):
        raise ValueError("missing public-cache counts")
    for key in (
        "works", "episode_mappings", "resource_snapshots", "resource_targets",
        "episode_targets", "rss_indexes", "garden_resources", "artwork_rows",
        "artwork_files", "artwork_files_missing", "artwork_files_mismatched",
    ):
        counts[key] = _integer(counts.get(key), minimum=0)

    entries = manifest.get("files")
    if not isinstance(entries, list):
        raise ValueError("invalid manifest file list")
    verified = {}
    for entry in entries:
        if not isinstance(entry, dict):
            raise ValueError("invalid manifest file entry")
        relative = _relative_path(entry.get("path"))
        if relative in verified:
            raise ValueError("duplicate manifest path")
        path = root / relative
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"manifest file is missing: {relative}")
        expected_bytes = _integer(entry.get("bytes"), minimum=0)
        if path.stat().st_size != expected_bytes:
            raise ValueError(f"manifest size mismatch: {relative}")
        expected_hash = str(entry.get("sha256") or "")
        if not re.fullmatch(r"[0-9a-f]{64}", expected_hash):
            raise ValueError(f"invalid manifest hash: {relative}")
        actual_hash = _sha256(path)
        if actual_hash != expected_hash:
            raise ValueError(f"manifest hash mismatch: {relative}")
        verified[relative] = {
            "bytes": expected_bytes,
            "sha256": actual_hash,
        }
    if not REQUIRED_FILES <= set(verified):
        raise ValueError("manifest is missing required files")
    actual_files = {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.is_file()
    }
    if any(path.is_symlink() for path in root.rglob("*")):
        raise ValueError("public cache contains a symbolic link")
    if actual_files != set(verified) | {"MANIFEST.json"}:
        raise ValueError("public cache contains unlisted files")
    return root, manifest, verified


@contextlib.contextmanager
def _readonly(path):
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file() or resolved.is_symlink():
        raise ValueError(f"missing SQLite database: {resolved.name}")
    database = sqlite3.connect(resolved.as_uri() + "?mode=ro", uri=True)
    database.row_factory = sqlite3.Row
    try:
        database.execute("PRAGMA query_only=ON")
        database.execute("PRAGMA busy_timeout=30000")
        database.execute("BEGIN")
        yield database
    finally:
        database.close()


def _quick_check(database, label):
    result = database.execute("PRAGMA quick_check").fetchone()[0]
    if result != "ok":
        raise ValueError(f"{label} failed SQLite quick_check")


def _columns(database, table):
    if not database.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone():
        return set()
    return {row["name"] for row in database.execute(f"PRAGMA table_info({table})")}


def _validate_catalog(path, expected_works):
    work_ids = set()
    with _readonly(path) as database:
        _quick_check(database, "catalog.sqlite")
        required = {"id", "payload", "year", "season", "weekday"}
        if not required <= _columns(database, "works"):
            raise ValueError("catalog.sqlite is missing the works seed schema")
        count = database.execute("SELECT COUNT(*) FROM works").fetchone()[0]
        if count != expected_works:
            raise ValueError("catalog work count does not match manifest")
        for row in database.execute("SELECT id,payload FROM works"):
            identity = str(row["id"] or "")
            if not identity:
                raise ValueError("catalog work has an empty identity")
            try:
                payload = json.loads(row["payload"])
            except (TypeError, ValueError) as error:
                raise ValueError("catalog work has invalid payload JSON") from error
            if not isinstance(payload, dict) or str(payload.get("id") or identity) != identity:
                raise ValueError("catalog work payload identity mismatch")
            work_ids.add(identity)
        mapping_count = 0
        if "episode_mappings" in {
            row[0] for row in database.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }:
            mapping_count = database.execute(
                "SELECT COUNT(*) FROM episode_mappings"
            ).fetchone()[0]
    return {
        "works": count,
        "episode_mappings": mapping_count,
        "work_ids": work_ids,
    }


def _scope(value):
    if value in (None, ""):
        return None
    try:
        parsed = json.loads(value)
    except (TypeError, ValueError) as error:
        raise ValueError("invalid public snapshot scope") from error
    if not isinstance(parsed, list):
        raise ValueError("public snapshot scope must be a JSON list")
    return parsed


def _validate_source(source, source_id):
    source = str(source or "")
    source_id = str(source_id or "")
    if source not in SOURCE or not SOURCE_ID.fullmatch(source_id):
        raise ValueError("invalid public source identity")
    return source, source_id


def _validate_resource_cache(path, manifest_counts, catalog_work_ids):
    cleaner = SimpleNamespace(preview_cache=PublicPreviewCache)
    targets = []
    snapshots = []
    episode_targets = []
    rss_indexes = {}
    with _readonly(path) as database:
        _quick_check(database, "resource-cache.sqlite")
        required = {
            "targets": {
                "key", "source", "source_id", "work_id", "priority", "dirty",
                "due", "last_outcome", "generation",
            },
            "snapshots": {
                "key", "source", "source_id", "work_id", "scope", "verified_at",
                "expires_at", "status", "item_count", "payload",
            },
            "episode_targets": {
                "key", "source", "source_id", "work_id", "scope", "cursor",
                "complete", "due", "last_outcome", "generation",
            },
            "mikan_rss_index": {
                "bid", "observed_at", "payload", "payload_bytes",
                "parser_version", "item_count",
            },
        }
        for table, columns in required.items():
            if not columns <= _columns(database, table):
                raise ValueError(f"resource-cache.sqlite is missing {table} schema")

        for row in database.execute(
            "SELECT key,source,source_id,work_id,priority,dirty,due,"
            "last_outcome,generation FROM targets ORDER BY source,source_id,key"
        ):
            source, source_id = _validate_source(row["source"], row["source_id"])
            key = str(row["key"] or "")
            if key != PublicPreviewCache.key(source, source_id):
                raise ValueError("target key does not match source identity")
            work_id = str(row["work_id"] or "")
            if work_id and not WORK_ID.fullmatch(work_id):
                raise ValueError("invalid target work identity")
            if work_id and work_id not in catalog_work_ids:
                raise ValueError("target work identity is absent from catalog")
            targets.append({
                "key": key,
                "source": source,
                "source_id": source_id,
                "work_id": work_id,
                "priority": _integer(row["priority"], default=0),
                "dirty": _integer(row["dirty"], default=1),
                "due": _number(row["due"], default=0.0),
                "last_outcome": _safe_outcome(row["last_outcome"]),
                "generation": _integer(row["generation"], default=0, minimum=0),
            })
        target_by_key = {row["key"]: row for row in targets}
        if len(target_by_key) != len(targets):
            raise ValueError("duplicate public target")
        if len(targets) != manifest_counts["resource_targets"]:
            raise ValueError("target count does not match manifest")

        for row in database.execute(
            "SELECT key,source,source_id,work_id,scope,verified_at,expires_at,"
            "status,item_count,payload FROM snapshots ORDER BY source,source_id,key"
        ):
            source, source_id = _validate_source(row["source"], row["source_id"])
            scope = _scope(row["scope"])
            key = str(row["key"] or "")
            if key != PublicPreviewCache.key(source, source_id, scope):
                raise ValueError("snapshot key does not match source scope")
            target = target_by_key.get(PublicPreviewCache.key(source, source_id))
            if not target or target["source"] != source or target["source_id"] != source_id:
                raise ValueError("snapshot has no matching target")
            work_id = str(row["work_id"] or "")
            if target["work_id"] != work_id:
                raise ValueError("snapshot work identity differs from target")
            try:
                value = json.loads(row["payload"])
            except (TypeError, ValueError) as error:
                raise ValueError("snapshot payload is not JSON") from error
            compact = PublicPreviewCache.compact(value, source)
            if compact.get("episode_scope") != scope:
                raise ValueError("snapshot payload scope does not match its key")
            item_count = _integer(row["item_count"], minimum=0)
            if len(compact["items"]) != item_count:
                raise ValueError("snapshot item count mismatch")
            raw = json.dumps(
                compact, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode("utf-8")
            if len(raw) > PublicPreviewCache.MAX_RAW:
                raise ValueError("public snapshot exceeds runtime limit")
            snapshots.append({
                "key": key,
                "source": source,
                "source_id": source_id,
                "work_id": work_id,
                "scope": scope,
                "verified": _number(row["verified_at"]),
                "raw": raw,
                "item_count": item_count,
            })
        if len(snapshots) != manifest_counts["resource_snapshots"]:
            raise ValueError("snapshot count does not match manifest")

        for row in database.execute(
            "SELECT key,source,source_id,work_id,scope,cursor,complete,due,"
            "last_outcome,generation FROM episode_targets "
            "ORDER BY source,source_id,key"
        ):
            source, source_id = _validate_source(row["source"], row["source_id"])
            scope = _scope(row["scope"])
            if scope is None:
                raise ValueError("episode target is missing scope")
            key = str(row["key"] or "")
            if key != PublicPreviewCache.key(source, source_id, scope):
                raise ValueError("episode target key does not match scope")
            work_id = str(row["work_id"] or "")
            if not WORK_ID.fullmatch(work_id):
                raise ValueError("invalid episode target work identity")
            if work_id not in catalog_work_ids:
                raise ValueError("episode target work identity is absent from catalog")
            base_target = target_by_key.get(PublicPreviewCache.key(source, source_id))
            if not base_target or base_target["work_id"] != work_id:
                raise ValueError("episode target has no matching base target")
            generation = _integer(row["generation"], default=0, minimum=0)
            if generation != base_target["generation"]:
                raise ValueError("episode target generation differs from base target")
            episode_targets.append({
                "key": key,
                "source": source,
                "source_id": source_id,
                "work_id": work_id,
                "scope": json.dumps(scope, separators=(",", ":")),
                "cursor": _integer(row["cursor"], default=1, minimum=1),
                "complete": _integer(row["complete"], default=0),
                "due": _number(row["due"], default=0.0),
                "last_outcome": _safe_outcome(row["last_outcome"]),
                "generation": generation,
            })
        if len(episode_targets) != manifest_counts["episode_targets"]:
            raise ValueError("episode target count does not match manifest")
        episode_target_by_key = {row["key"]: row for row in episode_targets}
        if len(episode_target_by_key) != len(episode_targets):
            raise ValueError("duplicate public episode target")
        for row in snapshots:
            if row["scope"] is None:
                continue
            target = episode_target_by_key.get(row["key"])
            if (
                not target
                or target["source"] != row["source"]
                or target["source_id"] != row["source_id"]
                or target["work_id"] != row.get("work_id", "")
            ):
                raise ValueError("scoped snapshot has no matching episode target")

        rss_rows = 0
        for row in database.execute(
            "SELECT bid,observed_at,payload,payload_bytes,item_count "
            "FROM mikan_rss_index ORDER BY bid"
        ):
            bid = str(row["bid"] or "")
            if bid.startswith("garden:"):
                source_id = bid[7:]
            else:
                source_id = bid
            if not SOURCE_ID.fullmatch(source_id):
                raise ValueError("invalid RSS identity")
            try:
                value = json.loads(row["payload"])
            except (TypeError, ValueError) as error:
                raise ValueError("RSS payload is not JSON") from error
            clean = clean_rss(cleaner, value, bid.startswith("garden:"))
            if not clean:
                raise ValueError("RSS payload has no verified public rows")
            item_count = _integer(row["item_count"], minimum=0)
            if len(clean) != item_count:
                raise ValueError("RSS item count mismatch")
            raw = json.dumps(
                clean, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            ).encode("utf-8")
            if len(raw) > MAX_RSS_RAW:
                raise ValueError("RSS payload exceeds runtime limit")
            rss_indexes[bid] = (_number(row["observed_at"]), raw)
            rss_rows += 1
        if rss_rows != manifest_counts["rss_indexes"]:
            raise ValueError("RSS index count does not match manifest")

    return targets, snapshots, episode_targets, rss_indexes


def _garden_indexes(path, expected_rows):
    cleaner = SimpleNamespace(preview_cache=PublicPreviewCache)
    grouped = {}
    observed = {}
    count = 0
    with Path(path).open("r", encoding="utf-8") as source:
        for line_number, line in enumerate(source, 1):
            if not line.strip():
                raise ValueError(f"blank garden JSONL row at line {line_number}")
            try:
                row = json.loads(line)
            except ValueError as error:
                raise ValueError(
                    f"invalid garden JSONL row at line {line_number}"
                ) from error
            if not isinstance(row, dict):
                raise ValueError("invalid garden resource row")
            subject = str(row.get("subject_id") or "")
            identity = str(row.get("infohash") or "").lower()
            if not SOURCE_ID.fullmatch(subject) or not HEX40.fullmatch(identity):
                raise ValueError("invalid garden resource identity")
            title = row.get("title")
            release = row.get("release")
            if not isinstance(title, str) or not isinstance(release, dict):
                raise ValueError("invalid garden resource fields")
            resource = {
                "resourceHash": identity,
                "infohash": identity,
                "title": title,
                "provider": "garden",
                "sources": ["garden"],
                "size_bytes": row.get("size_bytes"),
                "pubDate": str(row.get("published_at") or ""),
                "seeders": row.get("seeders"),
            }
            grouped.setdefault(subject, []).append({
                "resource": resource,
                "release": release,
            })
            verified = _number(row.get("verified_at"), default=0.0)
            observed[subject] = max(observed.get(subject, 0.0), verified)
            count += 1
    if count != expected_rows:
        raise ValueError("garden resource count does not match manifest")
    indexes = {}
    item_count = 0
    for subject, rows in sorted(grouped.items()):
        clean = clean_rss(cleaner, rows, True)
        if not clean:
            raise ValueError(f"garden subject {subject} has no verified resources")
        raw = json.dumps(
            clean, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        if len(raw) > MAX_RSS_RAW:
            raise ValueError(f"garden subject {subject} exceeds RSS runtime limit")
        indexes["garden:" + subject] = (observed[subject], raw)
        item_count += len(clean)
    return indexes, item_count


def _rss_identity(row):
    if not isinstance(row, dict):
        raise ValueError("invalid public RSS row")
    resource = row.get("resource")
    if not isinstance(resource, dict):
        raise ValueError("invalid public RSS resource")
    identity = str(
        resource.get("resourceHash")
        or resource.get("infohash")
        or row.get("key")
        or ""
    ).lower()
    if not HEX40.fullmatch(identity):
        raise ValueError("invalid public RSS resource identity")
    return identity


def _merge_rss_indexes(existing, garden_indexes):
    """Merge rebuilt Garden indexes without dropping prior successful rows."""
    merged = dict(existing)
    stats = {
        "overlap_indexes": 0,
        "preserved_existing_rows": 0,
        "garden_overrides": 0,
        "garden_added_rows": 0,
    }
    for bid, (garden_observed, garden_raw) in sorted(garden_indexes.items()):
        prior = merged.get(bid)
        if prior is None:
            merged[bid] = (garden_observed, garden_raw)
            stats["garden_added_rows"] += len(json.loads(garden_raw))
            continue
        stats["overlap_indexes"] += 1
        existing_observed, existing_raw = prior
        try:
            existing_rows = json.loads(existing_raw)
            garden_rows = json.loads(garden_raw)
        except (TypeError, ValueError) as error:
            raise ValueError("public RSS index is not valid JSON") from error
        if not isinstance(existing_rows, list) or not isinstance(garden_rows, list):
            raise ValueError("public RSS index must be a JSON list")

        garden_by_identity = {}
        for row in garden_rows:
            identity = _rss_identity(row)
            if identity in garden_by_identity:
                raise ValueError("duplicate Garden RSS resource identity")
            garden_by_identity[identity] = row
        combined = []
        consumed = set()
        for row in existing_rows:
            identity = _rss_identity(row)
            replacement = garden_by_identity.get(identity)
            if replacement is None:
                combined.append(row)
                stats["preserved_existing_rows"] += 1
            else:
                combined.append(replacement)
                consumed.add(identity)
                stats["garden_overrides"] += 1
        for row in garden_rows:
            identity = _rss_identity(row)
            if identity in consumed:
                continue
            combined.append(row)
            stats["garden_added_rows"] += 1
        raw = json.dumps(
            combined, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        if len(raw) > MAX_RSS_RAW:
            raise ValueError(f"merged RSS index {bid} exceeds runtime limit")
        merged[bid] = (max(existing_observed, garden_observed), raw)
    return merged, stats


def _write_runtime_cache(path, targets, snapshots, episode_targets, rss_indexes):
    cache = PublicPreviewCache(path)
    compressed_rss_bytes = 0
    with cache._db() as database:
        database.executemany(
            "INSERT INTO targets(key,source,source_id,work_id,priority,dirty,due,"
            "attempts,last_outcome,fingerprint,generation) "
            "VALUES(?,?,?,?,?,?,?,0,?,'',?)",
            (
                (
                    row["key"], row["source"], row["source_id"], row["work_id"],
                    row["priority"], row["dirty"], row["due"], row["last_outcome"],
                    row["generation"],
                )
                for row in targets
            ),
        )
        for row in snapshots:
            payload = zlib.compress(row["raw"], 6)
            if len(payload) > min(256 * 1024, cache.budget // 4):
                raise ValueError("public snapshot exceeds runtime payload limit")
            database.execute(
                "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?)",
                (
                    row["key"], row["source"], row["source_id"], row["verified"],
                    payload, len(row["raw"]), row["item_count"],
                ),
            )
        database.executemany(
            "INSERT INTO episode_targets VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                (
                    row["key"], row["source"], row["source_id"], row["work_id"],
                    row["scope"], row["cursor"], row["complete"], row["due"],
                    row["last_outcome"], row["generation"],
                )
                for row in episode_targets
            ),
        )
        database.execute(
            "CREATE TABLE IF NOT EXISTS mikan_rss_index("
            "bid TEXT PRIMARY KEY,ts REAL NOT NULL,data BLOB NOT NULL,"
            "size INTEGER NOT NULL)"
        )
        for bid, (observed, raw) in sorted(rss_indexes.items()):
            payload = zlib.compress(raw, 6)
            compressed_rss_bytes += len(payload)
            database.execute(
                "INSERT INTO mikan_rss_index VALUES(?,?,?,?)",
                (bid, observed, payload, len(payload)),
            )
        if compressed_rss_bytes > min(RSS_MAX_TOTAL, cache.budget // 2):
            raise ValueError("RSS index exceeds runtime cache budget")
        database.executemany(
            "INSERT INTO providers(source,next_allowed,failures) VALUES(?,0,0)",
            (("mikan",), ("garden",)),
        )
        database.execute("INSERT OR REPLACE INTO control VALUES('paused','0')")
    with contextlib.closing(sqlite3.connect(path)) as database:
        _quick_check(database, "runtime resource cache")


def _write_json(path, value):
    path = Path(path).expanduser().resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as target:
            json.dump(value, target, ensure_ascii=False, indent=2, sort_keys=True)
            target.write("\n")
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def import_public_cache(*, cache_root, data_dir, report=None):
    """Import a verified exchange into an empty application data directory."""
    root, manifest, files = _verify_manifest(cache_root)
    _privacy_scan(root)
    counts = manifest["counts"]
    catalog = _validate_catalog(root / "catalog.sqlite", counts["works"])
    if catalog["episode_mappings"] != counts["episode_mappings"]:
        raise ValueError("episode mapping count does not match manifest")
    targets, snapshots, episode_targets, rss_indexes = _validate_resource_cache(
        root / "resource-cache.sqlite", counts, catalog["work_ids"]
    )
    garden_indexes, garden_items = _garden_indexes(
        root / "garden-resources.jsonl", counts["garden_resources"]
    )
    source_rss_indexes = len(rss_indexes)
    rss_indexes, rss_merge = _merge_rss_indexes(rss_indexes, garden_indexes)
    result = {
        "schema_version": SCHEMA_VERSION,
        "importer_version": IMPORTER_VERSION,
        "source_revision": str(manifest.get("source_revision") or ""),
        "source_snapshot_time": str(manifest.get("source_snapshot_time") or ""),
        "manifest_sha256": _sha256(root / "MANIFEST.json"),
        "input_files": {
            name: {"bytes": files[name]["bytes"], "sha256": files[name]["sha256"]}
            for name in sorted(REQUIRED_FILES)
        },
        "imported": {
            "works": catalog["works"],
            "episode_mappings": catalog["episode_mappings"],
            "resource_snapshots": len(snapshots),
            "resource_targets": len(targets),
            "episode_targets": len(episode_targets),
            "rss_indexes": len(rss_indexes),
            "source_rss_indexes": source_rss_indexes,
            "garden_rss_indexes": len(garden_indexes),
            "garden_rss_items": garden_items,
            "garden_rss_merged_items": (
                garden_items + rss_merge["preserved_existing_rows"]
            ),
            "artwork_files": 0,
        },
        "rss_merge": rss_merge,
        "exchange_artwork_files_not_imported": counts["artwork_files"],
        "privacy": {
            "exchange_manifest_verified": True,
            "privacy_scan_passed": True,
            "positive_allowlists_applied": True,
            "application_credentials_read": False,
            "network_access_performed": False,
        },
    }

    raw_data = Path(data_dir).expanduser()
    if raw_data.is_symlink():
        raise ValueError("data directory must not be a symbolic link")
    data = raw_data.resolve()
    if data.exists() and not data.is_dir():
        raise ValueError("data directory must be a real directory")
    if data.exists() and any(data.iterdir()):
        raise ValueError("data directory must be empty")
    catalog_target = data / "private-catalog" / "catalog.sqlite"
    resource_target = data / "resource-previews.sqlite"
    for path in (catalog_target, resource_target):
        if path.exists() or path.is_symlink():
            raise FileExistsError(f"refusing to overwrite {path.name}")
    if report:
        report_path = Path(report).expanduser().resolve()
        if report_path.exists() or report_path.is_symlink():
            raise FileExistsError("refusing to overwrite import report")
    else:
        report_path = None

    data.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(tempfile.mkdtemp(prefix=".public-cache-import-", dir=data.parent))
    staged = temporary / "data"
    (staged / "private-catalog").mkdir(parents=True)
    try:
        shutil.copy2(root / "catalog.sqlite", staged / "private-catalog" / "catalog.sqlite")
        _write_runtime_cache(
            staged / "resource-previews.sqlite",
            targets,
            snapshots,
            episode_targets,
            rss_indexes,
        )
        published = False
        try:
            if data.exists():
                data.rmdir()
            os.replace(staged, data)
            published = True
            if report_path:
                _write_json(report_path, result)
        except Exception:
            if published:
                shutil.rmtree(data, ignore_errors=True)
            raise
    finally:
        shutil.rmtree(temporary, ignore_errors=True)

    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    result = import_public_cache(
        cache_root=args.cache,
        data_dir=args.data_dir,
        report=args.report,
    )
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))


if __name__ == "__main__":
    main()
