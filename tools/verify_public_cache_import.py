"""Verify an imported public cache without reading application credentials."""
import argparse
from contextlib import contextmanager
from datetime import datetime
import hashlib
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
from types import SimpleNamespace
import zlib


ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT)]

from mikan115.resource_preview import PublicPreviewCache
from mikan115.rss_preview_local import MAX_TOTAL, load as load_rss


class VerificationError(RuntimeError):
    pass


def _sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def _readonly(path):
    path = Path(path).resolve()
    connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    connection.execute("BEGIN")
    try:
        yield connection
    finally:
        connection.rollback()
        connection.close()


def _quick_check(database, label):
    row = database.execute("PRAGMA quick_check").fetchone()
    if not row or row[0] != "ok":
        raise VerificationError(f"{label} failed SQLite quick_check")


def _count(database, table):
    return int(database.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def _decode_snapshot(row, budget):
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(row["payload"], PublicPreviewCache.MAX_RAW + 1)
        if (
            len(raw) > PublicPreviewCache.MAX_RAW
            or len(raw) != row["raw_bytes"]
            or not decoder.eof
            or decoder.unused_data
        ):
            raise VerificationError("snapshot payload failed bounded zlib validation")
        data = json.loads(raw)
        compact = PublicPreviewCache.compact(data, row["source"])
    except (TypeError, ValueError, zlib.error) as error:
        raise VerificationError("snapshot payload is not valid runtime JSON") from error
    if (
        not isinstance(data, dict)
        or data.get("source") != row["source"]
        or data.get("page") != 1
        or len(compact["items"]) != row["item_count"]
    ):
        raise VerificationError("snapshot payload does not match its runtime row")
    scope = data.get("episode_scope")
    expected = PublicPreviewCache.key(row["source"], row["source_id"], scope)
    if expected != row["key"]:
        raise VerificationError("snapshot key does not match its source and scope")
    if len(row["payload"]) > min(256 * 1024, budget // 4):
        raise VerificationError("snapshot exceeds the runtime compressed payload limit")
    return {
        "raw_bytes": len(raw),
        "compressed_bytes": len(row["payload"]),
        "item_count": row["item_count"],
        "scoped": scope is not None,
    }


def _load_report(path):
    try:
        report = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise VerificationError("import report is unavailable or invalid") from error
    if (
        report.get("schema_version") != 1
        or report.get("importer_version") != "public-cache-import-v2"
        or not isinstance(report.get("imported"), dict)
        or report.get("privacy", {}).get("privacy_scan_passed") is not True
        or report.get("privacy", {}).get("application_credentials_read") is not False
        or report.get("privacy", {}).get("network_access_performed") is not False
    ):
        raise VerificationError("import report does not prove the required privacy contract")
    return report


def verify_import(data_dir, report_path, *, generated_at=None):
    data = Path(data_dir).resolve()
    report_path = Path(report_path).resolve()
    catalog_path = data / "private-catalog" / "catalog.sqlite"
    runtime_path = data / "resource-previews.sqlite"
    for path in (catalog_path, runtime_path, report_path):
        if not path.is_file() or path.is_symlink():
            raise VerificationError(f"required import output is missing: {path.name}")

    report = _load_report(report_path)
    imported = report["imported"]
    with _readonly(catalog_path) as database:
        _quick_check(database, "catalog.sqlite")
        works = _count(database, "works")
        episode_mappings = _count(database, "episode_mappings")
        work_sources = {
            row["prefix"]: row["count"]
            for row in database.execute(
                "SELECT CASE "
                "WHEN id LIKE 'public:bangumi:%' THEN 'public:bangumi' "
                "WHEN id LIKE 'mikan:%' THEN 'mikan' ELSE 'other' END AS prefix, "
                "COUNT(*) AS count FROM works GROUP BY prefix ORDER BY prefix"
            )
        }
    if works != imported.get("works") or episode_mappings != imported.get("episode_mappings"):
        raise VerificationError("catalog counts do not match the import report")

    cache = PublicPreviewCache(runtime_path)
    snapshot_stats = {
        "snapshots": 0,
        "scoped_snapshots": 0,
        "raw_bytes": 0,
        "compressed_bytes": 0,
        "max_raw_bytes": 0,
        "max_compressed_bytes": 0,
    }
    with _readonly(runtime_path) as database:
        _quick_check(database, "resource-previews.sqlite")
        counts = {
            "targets": _count(database, "targets"),
            "snapshots": _count(database, "snapshots"),
            "episode_targets": _count(database, "episode_targets"),
            "rss_indexes": _count(database, "mikan_rss_index"),
            "providers": _count(database, "providers"),
        }
        expected = {
            "targets": imported.get("resource_targets"),
            "snapshots": imported.get("resource_snapshots"),
            "episode_targets": imported.get("episode_targets"),
            "rss_indexes": imported.get("rss_indexes"),
            "providers": 2,
        }
        if counts != expected:
            raise VerificationError("runtime cache counts do not match the import report")
        paused = database.execute(
            "SELECT value FROM control WHERE key='paused'"
        ).fetchone()
        if not paused or paused[0] != "0":
            raise VerificationError("runtime public cache is unexpectedly paused")
        for row in database.execute(
            "SELECT key,source,source_id,payload,raw_bytes,item_count "
            "FROM snapshots ORDER BY key"
        ):
            decoded = _decode_snapshot(row, cache.budget)
            snapshot_stats["snapshots"] += 1
            snapshot_stats["scoped_snapshots"] += int(decoded["scoped"])
            snapshot_stats["raw_bytes"] += decoded["raw_bytes"]
            snapshot_stats["compressed_bytes"] += decoded["compressed_bytes"]
            snapshot_stats["max_raw_bytes"] = max(
                snapshot_stats["max_raw_bytes"], decoded["raw_bytes"]
            )
            snapshot_stats["max_compressed_bytes"] = max(
                snapshot_stats["max_compressed_bytes"], decoded["compressed_bytes"]
            )

        rss_rows = database.execute(
            "SELECT bid,size,data FROM mikan_rss_index ORDER BY bid"
        ).fetchall()
        compressed_rss_bytes = sum(int(row["size"]) for row in rss_rows)
        if any(len(row["data"]) != row["size"] for row in rss_rows):
            raise VerificationError("RSS compressed size metadata is inconsistent")

    finder = SimpleNamespace(preview_cache=cache)
    rss_stats = {
        "mikan_indexes": 0,
        "mikan_rows": 0,
        "garden_indexes": 0,
        "garden_rows": 0,
        "compressed_bytes": compressed_rss_bytes,
        "max_compressed_bytes": max((int(row["size"]) for row in rss_rows), default=0),
        "budget_bytes": min(MAX_TOTAL, cache.budget // 2),
    }
    for row in rss_rows:
        clean, observed = load_rss(finder, row["bid"])
        if not clean or observed is None:
            raise VerificationError(f"local RSS load failed for {row['bid']}")
        if row["bid"].startswith("garden:"):
            rss_stats["garden_indexes"] += 1
            rss_stats["garden_rows"] += len(clean)
        else:
            rss_stats["mikan_indexes"] += 1
            rss_stats["mikan_rows"] += len(clean)
    if (
        rss_stats["mikan_indexes"] == 0
        or rss_stats["mikan_rows"] == 0
        or rss_stats["garden_indexes"] != imported.get("garden_rss_indexes")
        or rss_stats["garden_rows"] != imported.get("garden_rss_merged_items")
        or rss_stats["compressed_bytes"] > rss_stats["budget_bytes"]
    ):
        raise VerificationError("local RSS indexes do not satisfy the runtime contract")
    merge = report.get("rss_merge")
    if (
        not isinstance(merge, dict)
        or imported.get("source_rss_indexes")
        != imported.get("rss_indexes") - imported.get("garden_rss_indexes")
        + merge.get("overlap_indexes")
        or imported.get("garden_rss_merged_items")
        != imported.get("garden_rss_items") + merge.get("preserved_existing_rows")
        or any(
            type(merge.get(name)) is not int or merge[name] < 0
            for name in (
                "overlap_indexes",
                "preserved_existing_rows",
                "garden_overrides",
                "garden_added_rows",
            )
        )
    ):
        raise VerificationError("RSS merge accounting is inconsistent")
    if snapshot_stats["scoped_snapshots"] != counts["episode_targets"]:
        raise VerificationError("scoped snapshot count does not match episode targets")

    return {
        "schema_version": 1,
        "generated_at": generated_at or datetime.now().astimezone().isoformat(timespec="seconds"),
        "status": "passed",
        "source_revision": report.get("source_revision"),
        "source_snapshot_time": report.get("source_snapshot_time"),
        "manifest_sha256": report.get("manifest_sha256"),
        "import_report_sha256": _sha256(report_path),
        "catalog": {
            "bytes": catalog_path.stat().st_size,
            "sha256": _sha256(catalog_path),
            "works": works,
            "episode_mappings": episode_mappings,
            "work_sources": work_sources,
        },
        "runtime": {
            "bytes": runtime_path.stat().st_size,
            "sha256": _sha256(runtime_path),
            **counts,
            "paused": False,
        },
        "snapshots": snapshot_stats,
        "rss": rss_stats,
        "rss_merge": merge,
        "privacy": {
            "exchange_privacy_scan_passed": True,
            "application_credentials_read": False,
            "network_access_performed": False,
        },
        "checks": [
            "catalog_sqlite_quick_check_ok",
            "runtime_sqlite_quick_check_ok",
            "catalog_counts_match_import_report",
            "runtime_counts_match_import_report",
            "all_snapshot_payloads_decode_within_bounds",
            "snapshot_keys_match_source_and_scope",
            "all_mikan_and_garden_rss_indexes_load_locally",
            "garden_subject_rss_rebuilt",
            "garden_rss_overlap_preserves_existing_rows",
            "rss_compressed_bytes_within_runtime_budget",
            "public_cache_not_paused",
        ],
    }


def _write_report(path, report):
    target = Path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=target.parent, delete=False
    ) as output:
        temporary = Path(output.name)
        json.dump(report, output, ensure_ascii=False, indent=2)
        output.write("\n")
    try:
        temporary.replace(target)
    except Exception:
        temporary.unlink(missing_ok=True)
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        result = verify_import(args.data_dir, args.report)
        if args.output:
            _write_report(args.output, result)
    except VerificationError as error:
        print(json.dumps({"status": "failed", "detail": str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
