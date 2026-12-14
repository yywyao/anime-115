import contextlib
import hashlib
import json
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock
import zlib

from mikan115 import rss_preview_local
from mikan115.resource_preview import PublicPreviewCache
from tools import import_public_cache as importer
from tools import verify_public_cache_import as verifier


def digest(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def json_bytes(value):
    return json.dumps(
        value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def mikan_item(identity="a" * 40, reference="b" * 40):
    return {
        "resourceHash": identity,
        "infohash": identity,
        "mikan_reference": reference,
        "provider": "mikan",
        "sources": ["mikan"],
        "title": "[Group] Public Anime S01E01 [1080p]",
        "sizeBytes": 123456,
        "subgroupId": "11",
        "subgroupName": "Group",
        "release": {
            "group_id": "11",
            "group": "Group",
            "episodes": [1],
            "resolution": "1080p",
            "batch": False,
        },
    }


def garden_item(identity="c" * 40):
    return {
        "resourceHash": identity,
        "infohash": identity,
        "provider": "garden",
        "sources": ["garden"],
        "title": "[Garden] Public Anime S01E01 [1080p]",
        "size_bytes": 654321,
        "pubDate": "2026-12-14T00:00:00+00:00",
        "release": {
            "group_id": "garden:abcdef0123456789",
            "group": "Garden",
            "episodes": [1],
            "resolution": "1080p",
            "batch": False,
        },
    }


class PublicCacheImportTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cache = self.root / "public-cache"
        self.data = self.root / "app-data"
        self.report = self.root / "import-report.json"
        self.cache.mkdir()
        self.now = time.time()
        self.work_id = "public:bangumi:100"
        self.scope = ["episode-v1", 1, 1, 1, []]
        self.scope_text = json.dumps(self.scope, separators=(",", ":"))
        self.manifest = None
        self._write_catalog()
        self._write_resources()
        (self.cache / "artwork-index.jsonl").write_text("", encoding="utf-8")
        (self.cache / "garden-resources.jsonl").write_text(
            json.dumps(
                {
                    "subject_id": "20",
                    "work_id": self.work_id,
                    "resource_id": "c" * 40,
                    "infohash": "c" * 40,
                    "title": "[Garden] Public Anime S01E01 [1080p]",
                    "published_at": "2026-12-14T00:00:00+00:00",
                    "size_bytes": 654321,
                    "seeders": 4,
                    "release": garden_item()["release"],
                    "verified_at": self.now,
                },
                ensure_ascii=False,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        (self.cache / "source-provenance.json").write_text(
            "[]\n", encoding="utf-8"
        )
        self._write_manifest()

    def _write_catalog(self):
        path = self.cache / "catalog.sqlite"
        with contextlib.closing(sqlite3.connect(path)) as database:
            database.executescript(
                """
                CREATE TABLE works(
                    id TEXT PRIMARY KEY,payload TEXT NOT NULL,
                    year INTEGER,season TEXT,weekday INTEGER
                );
                CREATE TABLE episode_mappings(
                    work_id TEXT,bangumi_subject_id TEXT,bangumi_episode_id TEXT,
                    bangumi_episode_number INTEGER,tmdb_id TEXT,
                    tmdb_season_number INTEGER,tmdb_episode_number INTEGER,
                    source TEXT,confidence TEXT,manual INTEGER,updated_at REAL
                );
                """
            )
            payload = {
                "id": self.work_id,
                "canonical_id": self.work_id,
                "title": "Public Anime",
                "mikan_id": "10",
                "provider_ids": {"bangumi": "100", "mikan": "10"},
                "release_season": "Fall",
                "year": 2026,
            }
            database.execute(
                "INSERT INTO works VALUES(?,?,?,?,?)",
                (self.work_id, json.dumps(payload, ensure_ascii=False), 2026, "Fall", 1),
            )
            database.execute(
                "INSERT INTO episode_mappings VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    self.work_id, "100", "1001", 1, "77", 1, 1,
                    "exact", "verified", 0, self.now,
                ),
            )
            database.commit()

    def _write_resources(self):
        path = self.cache / "resource-cache.sqlite"
        path.unlink(missing_ok=True)
        mikan_target = PublicPreviewCache.key("mikan", "10")
        garden_target = PublicPreviewCache.key("garden", "20")
        mikan_scoped = PublicPreviewCache.key("mikan", "10", self.scope)
        with contextlib.closing(sqlite3.connect(path)) as database:
            database.executescript(
                """
                CREATE TABLE snapshots(
                    key TEXT PRIMARY KEY,source TEXT NOT NULL,source_id TEXT NOT NULL,
                    work_id TEXT NOT NULL DEFAULT '',scope TEXT NOT NULL DEFAULT '',
                    verified_at REAL NOT NULL,expires_at REAL NOT NULL,
                    status TEXT NOT NULL,item_count INTEGER NOT NULL,payload TEXT NOT NULL
                );
                CREATE TABLE targets(
                    source TEXT NOT NULL,source_id TEXT NOT NULL,
                    work_id TEXT NOT NULL DEFAULT '',priority INTEGER NOT NULL DEFAULT 0,
                    dirty INTEGER NOT NULL DEFAULT 1,due REAL NOT NULL DEFAULT 0,
                    last_outcome TEXT NOT NULL DEFAULT 'pending',
                    generation INTEGER NOT NULL DEFAULT 0,key TEXT NOT NULL,
                    PRIMARY KEY(source,source_id,key)
                );
                CREATE TABLE episode_targets(
                    source TEXT NOT NULL,source_id TEXT NOT NULL,work_id TEXT NOT NULL,
                    scope TEXT NOT NULL,cursor INTEGER NOT NULL DEFAULT 1,
                    complete INTEGER NOT NULL DEFAULT 0,due REAL NOT NULL DEFAULT 0,
                    last_outcome TEXT NOT NULL DEFAULT 'pending',
                    generation INTEGER NOT NULL DEFAULT 0,key TEXT NOT NULL,
                    PRIMARY KEY(source,source_id,key)
                );
                CREATE TABLE mikan_rss_index(
                    bid TEXT PRIMARY KEY,observed_at REAL NOT NULL,payload TEXT NOT NULL,
                    payload_bytes INTEGER NOT NULL,parser_version TEXT NOT NULL,
                    item_count INTEGER NOT NULL
                );
                """
            )
            database.execute(
                "INSERT INTO targets VALUES(?,?,?,?,?,?,?,?,?)",
                ("mikan", "10", self.work_id, 100, 0, 0, "ready", 2, mikan_target),
            )
            database.execute(
                "INSERT INTO targets VALUES(?,?,?,?,?,?,?,?,?)",
                ("garden", "20", self.work_id, 50, 0, 0, "ready", 0, garden_target),
            )
            database.execute(
                "INSERT INTO episode_targets VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    "mikan", "10", self.work_id, self.scope_text, 1, 1,
                    self.now, "ready", 2, mikan_scoped,
                ),
            )
            mikan_page = {
                "items": [mikan_item()],
                "status": {},
                "source": "mikan",
                "page": 1,
                "more": False,
                "groups": [],
                "episode_scope": self.scope,
                "preview_complete": True,
            }
            garden_page = {
                "items": [garden_item()],
                "status": {},
                "source": "garden",
                "page": 1,
                "more": False,
                "groups": [],
            }
            database.execute(
                "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    mikan_scoped, "mikan", "10", self.work_id, self.scope_text,
                    self.now, self.now + 86400, "ready", 1,
                    json.dumps(mikan_page, ensure_ascii=False, separators=(",", ":")),
                ),
            )
            database.execute(
                "INSERT INTO snapshots VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    garden_target, "garden", "20", self.work_id, "",
                    self.now, self.now + 86400, "ready", 1,
                    json.dumps(garden_page, ensure_ascii=False, separators=(",", ":")),
                ),
            )
            rss = [{
                "key": "a" * 40,
                "title": "[Group] Public Anime S01E01 [1080p]",
                "resource": mikan_item(),
                "release": mikan_item()["release"],
            }]
            rss_text = json.dumps(rss, ensure_ascii=False, separators=(",", ":"))
            database.execute(
                "INSERT INTO mikan_rss_index VALUES(?,?,?,?,?,?)",
                (
                    "10", self.now, rss_text, len(rss_text.encode("utf-8")),
                    "public-cache-export-v1", len(rss),
                ),
            )
            database.commit()

    def _write_manifest(self):
        counts = {
            "works": 1,
            "episode_mappings": 1,
            "artwork_rows": 0,
            "artwork_files": 0,
            "artwork_files_missing": 0,
            "artwork_files_mismatched": 0,
            "resource_snapshots": 2,
            "resource_targets": 2,
            "episode_targets": 1,
            "rss_indexes": 1,
            "garden_resources": 1,
        }
        files = []
        for name in sorted(importer.REQUIRED_FILES):
            path = self.cache / name
            files.append({
                "path": name,
                "bytes": path.stat().st_size,
                "sha256": digest(path),
            })
        manifest = {
            "schema_version": 1,
            "exporter_version": "public-cache-export-v1",
            "generated_at": "2026-12-14T00:00:00+00:00",
            "source_revision": "synthetic-revision",
            "source_snapshot_time": "2026-12-14T00:00:00+00:00",
            "files": files,
            "counts": counts,
            "privacy_attestation": {
                "allowlisted_public_tables_only": True,
                "private_paths_excluded": True,
                "source_databases_opened_read_only": True,
                "source_databases_sha256_unchanged": True,
                "network_access_performed": False,
                "read_accounts": False,
                "read_credentials": False,
                "read_environment": False,
                "read_transfers_or_subscriptions": False,
            },
        }
        self.manifest = manifest
        (self.cache / "MANIFEST.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def _refresh_manifest(self):
        for entry in self.manifest["files"]:
            path = self.cache / entry["path"]
            entry["bytes"] = path.stat().st_size
            entry["sha256"] = digest(path)
        (self.cache / "MANIFEST.json").write_text(
            json.dumps(self.manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    def test_imports_real_runtime_shape_and_rebuilds_garden_rss(self):
        result = importer.import_public_cache(
            cache_root=self.cache,
            data_dir=self.data,
            report=self.report,
        )
        self.assertEqual(result["imported"]["works"], 1)
        self.assertEqual(result["imported"]["resource_snapshots"], 2)
        self.assertEqual(result["imported"]["episode_targets"], 1)
        self.assertEqual(result["imported"]["garden_rss_indexes"], 1)
        self.assertEqual(result["imported"]["garden_rss_items"], 1)
        self.assertEqual(result["imported"]["garden_rss_merged_items"], 1)
        self.assertEqual(result["imported"]["rss_indexes"], 2)
        self.assertEqual(result["imported"]["source_rss_indexes"], 1)
        self.assertEqual(result["rss_merge"]["overlap_indexes"], 0)
        self.assertEqual(
            (self.data / "private-catalog" / "catalog.sqlite").read_bytes(),
            (self.cache / "catalog.sqlite").read_bytes(),
        )
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(report, result)
        self.assertFalse(report["privacy"]["application_credentials_read"])
        self.assertFalse(report["privacy"]["network_access_performed"])

        runtime = self.data / "resource-previews.sqlite"
        cache = PublicPreviewCache(runtime)
        scoped = cache.get("mikan", "10", scope=self.scope)
        self.assertEqual(scoped["items"][0]["provider"], "mikan")
        garden = cache.get("garden", "20")
        self.assertEqual(garden["items"][0]["provider"], "garden")
        finder = SimpleNamespace(preview_cache=cache)
        mikan_rows, mikan_ts = rss_preview_local.load(finder, "10")
        garden_rows, garden_ts = rss_preview_local.load(finder, "garden:20")
        self.assertEqual(len(mikan_rows), 1)
        self.assertEqual(len(garden_rows), 1)
        self.assertAlmostEqual(mikan_ts, self.now)
        self.assertAlmostEqual(garden_ts, self.now)
        with contextlib.closing(sqlite3.connect(runtime)) as database:
            self.assertEqual(database.execute("PRAGMA quick_check").fetchone()[0], "ok")
            payload, raw_bytes = database.execute(
                "SELECT payload,raw_bytes FROM snapshots WHERE source='garden'"
            ).fetchone()
            self.assertEqual(len(zlib.decompress(payload)), raw_bytes)
            self.assertEqual(
                database.execute("SELECT COUNT(*) FROM targets").fetchone()[0], 2
            )
            self.assertEqual(
                database.execute(
                    "SELECT value FROM control WHERE key='paused'"
                ).fetchone()[0],
                "0",
            )
        checked = verifier.verify_import(self.data, self.report)
        self.assertEqual(checked["status"], "passed")
        self.assertEqual(checked["runtime"]["snapshots"], 2)
        self.assertEqual(checked["snapshots"]["scoped_snapshots"], 1)
        self.assertEqual(checked["rss"]["mikan_indexes"], 1)
        self.assertEqual(checked["rss"]["garden_indexes"], 1)
        self.assertEqual(checked["rss"]["garden_rows"], 1)

    def test_garden_rss_overlap_preserves_existing_successful_rows(self):
        path = self.cache / "resource-cache.sqlite"
        preserved = garden_item("d" * 40)
        existing = [{
            "key": "d" * 40,
            "title": preserved["title"],
            "resource": preserved,
            "release": preserved["release"],
        }, {
            "key": "c" * 40,
            "title": "stale Garden row",
            "resource": garden_item("c" * 40),
            "release": garden_item("c" * 40)["release"],
        }]
        existing_text = json.dumps(
            existing, ensure_ascii=False, separators=(",", ":")
        )
        with contextlib.closing(sqlite3.connect(path)) as database:
            database.execute(
                "INSERT INTO mikan_rss_index VALUES(?,?,?,?,?,?)",
                (
                    "garden:20", self.now - 60, existing_text,
                    len(existing_text.encode("utf-8")),
                    "public-cache-export-v1", len(existing),
                ),
            )
            database.commit()
        self.manifest["counts"]["rss_indexes"] = 2
        self._refresh_manifest()

        result = importer.import_public_cache(
            cache_root=self.cache,
            data_dir=self.data,
            report=self.report,
        )
        self.assertEqual(result["imported"]["rss_indexes"], 2)
        self.assertEqual(result["imported"]["source_rss_indexes"], 2)
        self.assertEqual(result["rss_merge"]["overlap_indexes"], 1)
        self.assertEqual(result["rss_merge"]["preserved_existing_rows"], 1)
        self.assertEqual(result["rss_merge"]["garden_overrides"], 1)
        self.assertEqual(result["rss_merge"]["garden_added_rows"], 0)
        self.assertEqual(result["imported"]["garden_rss_items"], 1)
        self.assertEqual(result["imported"]["garden_rss_merged_items"], 2)
        cache = PublicPreviewCache(self.data / "resource-previews.sqlite")
        finder = SimpleNamespace(preview_cache=cache)
        rows, _ = rss_preview_local.load(finder, "garden:20")
        self.assertEqual({row["key"] for row in rows}, {"c" * 40, "d" * 40})
        self.assertTrue(all(row["resource"]["provider"] == "garden" for row in rows))
        checked = verifier.verify_import(self.data, self.report)
        self.assertEqual(checked["rss"]["garden_rows"], 2)

    def test_rejects_hash_mismatch_before_writing(self):
        path = self.cache / "catalog.sqlite"
        path.write_bytes(path.read_bytes() + b"x")
        with self.assertRaisesRegex(ValueError, "manifest size mismatch"):
            importer.import_public_cache(cache_root=self.cache, data_dir=self.data)
        self.assertFalse(self.data.exists())

    def test_rejects_unlisted_file(self):
        (self.cache / "unlisted.txt").write_text("public\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "unlisted files"):
            importer.import_public_cache(cache_root=self.cache, data_dir=self.data)

    def test_rejects_unsafe_manifest_path(self):
        self.manifest["files"][0]["path"] = "../outside.sqlite"
        (self.cache / "MANIFEST.json").write_text(
            json.dumps(self.manifest), encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "unsafe manifest path"):
            importer.import_public_cache(cache_root=self.cache, data_dir=self.data)

    def test_rejects_invalid_scope_and_source(self):
        path = self.cache / "resource-cache.sqlite"
        with contextlib.closing(sqlite3.connect(path)) as database:
            database.execute(
                "UPDATE episode_targets SET scope='{}' WHERE source='mikan'"
            )
            database.commit()
        self._refresh_manifest()
        with self.assertRaisesRegex(ValueError, "scope must be a JSON list"):
            importer.import_public_cache(cache_root=self.cache, data_dir=self.data)

    def test_normalizes_unknown_outcomes_and_rejects_orphan_work_ids(self):
        path = self.cache / "resource-cache.sqlite"
        with contextlib.closing(sqlite3.connect(path)) as database:
            database.execute(
                "UPDATE targets SET last_outcome='PRIVATE_UNKNOWN' WHERE source='mikan'"
            )
            database.execute(
                "UPDATE episode_targets SET last_outcome='PRIVATE_UNKNOWN'"
            )
            database.commit()
        self._refresh_manifest()
        importer.import_public_cache(
            cache_root=self.cache, data_dir=self.data, report=self.report
        )
        with contextlib.closing(
            sqlite3.connect(self.data / "resource-previews.sqlite")
        ) as database:
            self.assertEqual(
                database.execute(
                    "SELECT last_outcome FROM targets WHERE source='mikan'"
                ).fetchone()[0],
                "pending",
            )
            self.assertEqual(
                database.execute(
                    "SELECT last_outcome FROM episode_targets"
                ).fetchone()[0],
                "pending",
            )

        other = self.root / "orphan-data"
        with contextlib.closing(sqlite3.connect(path)) as database:
            database.execute(
                "UPDATE targets SET work_id='public:bangumi:999999' WHERE source='garden'"
            )
            database.commit()
        self._refresh_manifest()
        with self.assertRaisesRegex(ValueError, "absent from catalog"):
            importer.import_public_cache(cache_root=self.cache, data_dir=other)
        self.assertFalse(other.exists())

        self._write_resources()
        with contextlib.closing(sqlite3.connect(path)) as database:
            database.execute(
                "UPDATE targets SET source='other' WHERE source='garden'"
            )
            database.commit()
        self._refresh_manifest()
        with self.assertRaisesRegex(ValueError, "invalid public source identity"):
            importer.import_public_cache(cache_root=self.cache, data_dir=self.data)

    def test_rejects_scoped_snapshot_without_episode_target(self):
        path = self.cache / "resource-cache.sqlite"
        with contextlib.closing(sqlite3.connect(path)) as database:
            database.execute("DELETE FROM episode_targets")
            database.commit()
        self.manifest["counts"]["episode_targets"] = 0
        self._refresh_manifest()
        with self.assertRaisesRegex(ValueError, "no matching episode target"):
            importer.import_public_cache(cache_root=self.cache, data_dir=self.data)

    def test_rejects_private_fields_in_exchange(self):
        path = self.cache / "resource-cache.sqlite"
        with contextlib.closing(sqlite3.connect(path)) as database:
            row = database.execute(
                "SELECT payload FROM snapshots WHERE source='garden'"
            ).fetchone()
            value = json.loads(row[0])
            value["private_password"] = "PRIVATE_PASSWORD"
            database.execute(
                "UPDATE snapshots SET payload=? WHERE source='garden'",
                (json.dumps(value),),
            )
            database.commit()
        self._refresh_manifest()
        with self.assertRaisesRegex(RuntimeError, "privacy scan failed"):
            importer.import_public_cache(cache_root=self.cache, data_dir=self.data)

    def test_refuses_to_overwrite_runtime_or_report(self):
        self.data.mkdir()
        (self.data / "resource-previews.sqlite").write_bytes(b"existing")
        with self.assertRaisesRegex(ValueError, "data directory must be empty"):
            importer.import_public_cache(cache_root=self.cache, data_dir=self.data)
        (self.data / "resource-previews.sqlite").unlink()
        self.report.write_text("existing\n", encoding="utf-8")
        with self.assertRaises(FileExistsError):
            importer.import_public_cache(
                cache_root=self.cache, data_dir=self.data, report=self.report
            )

    def test_refuses_nonempty_data_directory(self):
        self.data.mkdir()
        (self.data / "unrelated.txt").write_text("public\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "data directory must be empty"):
            importer.import_public_cache(cache_root=self.cache, data_dir=self.data)
        self.assertEqual(
            (self.data / "unrelated.txt").read_text(encoding="utf-8"), "public\n"
        )

    def test_report_failure_rolls_back_runtime_files(self):
        with mock.patch.object(importer, "_write_json", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                importer.import_public_cache(
                    cache_root=self.cache,
                    data_dir=self.data,
                    report=self.report,
                )
        self.assertFalse((self.data / "private-catalog" / "catalog.sqlite").exists())
        self.assertFalse((self.data / "resource-previews.sqlite").exists())
        self.assertFalse(self.report.exists())


if __name__ == "__main__":
    unittest.main()
