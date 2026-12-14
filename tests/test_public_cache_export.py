import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import tempfile
import threading
import time
import unittest
from unittest import mock
import zlib

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from mikan115.resource_preview import PublicPreviewCache


def image_bytes():
    output = io.BytesIO()
    info = PngInfo()
    info.add_text("Comment", "PRIVATE_IMAGE_METADATA")
    Image.new("RGB", (3, 2), (12, 34, 56)).save(
        output, format="PNG", pnginfo=info
    )
    return output.getvalue()


def page(source, identities):
    items = []
    for index, identity in enumerate(identities):
        items.append({
            "resourceHash": identity,
            "infohash": identity,
            "provider": source,
            "sources": [source],
            "title": f"[Group] Public Anime S01E{index + 2:02d} [1080p]",
            "sizeBytes": 123456 + index,
            "subgroupId": "10" if source == "mikan" else None,
            "subgroupName": (
                "PRIVATE_API_ALLOWED_FIELD" if source == "mikan" else "Group"
            ),
            "release": {
                "group_id": "10",
                "group": "Group",
                "season": 1,
                "episodes": [index + 2],
                "resolution": "1080p",
                "version_label": (
                    "PRIVATE_TOKEN_ALLOWED_FIELD" if source == "mikan" else "v1"
                ),
                "batch": False,
            },
        })
    return {
        "items": items,
        "more": False,
        "status": {},
        "source": source,
        "groups": [],
    }


class PublicCacheExportTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.script = Path(__file__).resolve().parents[1] / "tools/export_public_cache.py"
        spec = importlib.util.spec_from_file_location(
            "public_cache_export_test", self.script
        )
        self.module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.module)
        self.catalog = self.root / "mikan115.sqlite"
        self.resources = self.root / "resource-previews.sqlite"
        self.artwork = self.root / "artwork-cache"
        self.artwork.mkdir()
        self.output = self.root / "public-cache"
        self.image_body = image_bytes()
        digest = hashlib.sha256(self.image_body).hexdigest()
        self.binary_name = digest + ".png"
        (self.artwork / self.binary_name).write_bytes(self.image_body)

        with contextlib.closing(sqlite3.connect(self.catalog)) as db:
            db.executescript("""
                CREATE TABLE catalog_works(
                    id TEXT PRIMARY KEY,mikan_id TEXT,title TEXT,year INTEGER,season TEXT,
                    weekday INTEGER,payload TEXT NOT NULL,updated_at REAL NOT NULL
                );
                CREATE TABLE episode_mappings(
                    id INTEGER PRIMARY KEY,work_id TEXT,bangumi_subject_id TEXT,
                    bangumi_episode_id TEXT,bangumi_episode_number INTEGER,tmdb_id TEXT,
                    tmdb_season_number INTEGER,tmdb_episode_number INTEGER,source TEXT,
                    confidence TEXT,manual INTEGER,updated_at REAL
                );
                CREATE TABLE artwork_cache(
                    cache_key TEXT PRIMARY KEY,kind TEXT,source_url TEXT,file_name TEXT,
                    mime_type TEXT,size INTEGER,sha256 TEXT,state TEXT,error_code TEXT,
                    fetched_at REAL,last_accessed REAL,next_retry REAL,updated_at REAL,
                    verified_textless INTEGER,reviewed_at REAL
                );
                CREATE TABLE users(username TEXT,password_hash TEXT,cookie_encrypted TEXT);
                CREATE TABLE settings(key TEXT,value TEXT);
                CREATE TABLE transfers(id TEXT,title TEXT);
            """)
            payload = {
                "id": "series:77",
                "canonical_id": "series:77",
                "mikan_id": "1001",
                "title": "Public Anime",
                "title_original": "Public Anime",
                "year": 2026,
                "release_season": "Fall",
                "media_type": "series",
                "provider_ids": {"tmdb": "77", "bangumi": "1001", "anilist": "88"},
                "poster_url": "https://image.tmdb.org/t/p/w500/poster.jpg",
                "backdrop_url": "https://lain.bgm.tv/pic/cover/l/aa/bb/subject.jpg",
                "episodes": [{
                    "season_number": 1,
                    "episode_number": 2,
                    "title": "Episode 2",
                    "still_url": "https://image.tmdb.org/t/p/w780/still.jpg",
                }],
                "api_key": "PRIVATE_API_MUST_NOT_COPY",
            }
            db.execute(
                "INSERT INTO catalog_works VALUES(?,?,?,?,?,?,?,?)",
                (
                    "series:77", "1001", "Public Anime", 2026, "Fall", 4,
                    json.dumps(payload, ensure_ascii=False), 1.0,
                ),
            )
            db.execute(
                "INSERT INTO episode_mappings VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    1, "series:77", "1001", "2002", 2, "77", 1, 2,
                    "exact", "verified", 0, 1.0,
                ),
            )
            db.execute(
                "INSERT INTO episode_mappings VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                (2, "series:77", None, None, None, None, None, None,
                 None, None, None, None),
            )
            db.execute(
                "INSERT INTO artwork_cache VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "poster:tv:77:s1", "poster",
                    "https://image.tmdb.org/t/p/w500/poster.jpg", self.binary_name,
                    "image/png", len(self.image_body), digest, "ready", "", 2.0, 2.0,
                    0.0, 2.0, 1, 2.0,
                ),
            )
            db.execute(
                "INSERT INTO users VALUES(?,?,?)",
                ("private-user", "PRIVATE_PASSWORD_MUST_NOT_COPY", "PRIVATE_COOKIE"),
            )
            db.execute("INSERT INTO settings VALUES(?,?)", ("token", "PRIVATE_TOKEN"))
            db.execute(
                "INSERT INTO transfers VALUES(?,?)",
                ("private", "PRIVATE_TRANSFER"),
            )
            db.commit()

        cache = PublicPreviewCache(self.resources, clock=lambda: 1000.0)
        cache.reconcile([
            {"source": "mikan", "source_id": "1001", "work_id": "series:77"},
            {"source": "garden", "source_id": "77", "work_id": "series:77"},
        ])
        cache.put("mikan", "1001", page("mikan", ["a" * 40]))
        cache.put("garden", "77", page("garden", ["b" * 40]))
        with contextlib.closing(sqlite3.connect(self.resources)) as db:
            row = db.execute(
                "SELECT key,payload,raw_bytes FROM snapshots WHERE source='mikan'"
            ).fetchone()
            snapshot = json.loads(zlib.decompress(row[1]))
            snapshot["items"][0].update({
                "magnetUrl": "magnet:?xt=urn:btih:" + "a" * 40,
                "torrentUrl": (
                    "https://private.example/torrent?token=PRIVATE_SNAPSHOT_TOKEN"
                ),
                "download_token": "PRIVATE_SNAPSHOT_TOKEN",
            })
            snapshot["items"][0]["release"].update({
                "private_path": "C:\\private\\snapshot.mkv",
                "download_url": (
                    "https://private.example/download?token=PRIVATE_SNAPSHOT_TOKEN"
                ),
            })
            snapshot["groups"] = [{
                "id": "10", "name": "Group", "more": False,
                "cookie": "PRIVATE_COOKIE",
            }]
            raw_snapshot = json.dumps(snapshot, ensure_ascii=False).encode()
            db.execute(
                "UPDATE snapshots SET payload=?,raw_bytes=? WHERE key=?",
                (zlib.compress(raw_snapshot, 6), len(raw_snapshot), row[0]),
            )
            db.execute(
                "CREATE TABLE mikan_rss_index("
                "bid TEXT PRIMARY KEY,ts REAL,data BLOB,size INTEGER)"
            )
            rss = [{
                "key": "a" * 40,
                "title": "[Group] Public Anime S01E02 [1080p]",
                "resource": {
                    "resourceHash": "a" * 40,
                    "infohash": "a" * 40,
                    "mikan_reference": "a" * 40,
                    "provider": "mikan",
                    "sources": ["mikan"],
                    "title": "[Group] Public Anime S01E02 [1080p]",
                    "subgroupId": "10",
                    "subgroupName": "PRIVATE_API_ALLOWED_FIELD",
                    "magnetUrl": "magnet:?xt=urn:btih:" + "a" * 40,
                    "torrentUrl": (
                        "https://private.example/torrent?token=PRIVATE_SNAPSHOT_TOKEN"
                    ),
                },
                "release": {
                    "episodes": [2],
                    "resolution": "1080p",
                    "group_id": "10",
                    "version_label": "PRIVATE_TOKEN_ALLOWED_FIELD",
                    "private_path": "C:\\private\\rss.mkv",
                },
            }]
            raw = json.dumps(rss, ensure_ascii=False, separators=(",", ":")).encode()
            payload = zlib.compress(raw, 6)
            db.execute(
                "INSERT INTO mikan_rss_index VALUES(?,?,?,?)",
                ("1001", 1000.0, payload, len(payload)),
            )
            db.commit()

    def export(self, output=None, catalog=None, resources=None):
        return self.module.export_public_cache(
            catalog_db=catalog or self.catalog,
            resource_db=resources or self.resources,
            artwork_root=self.artwork,
            output=output or self.output,
            source_revision="synthetic-revision",
            source_snapshot_time="2026-12-14T12:00:00+08:00",
            generated_at="2026-12-14T12:01:00+08:00",
        )

    def sqlite_text(self, path):
        chunks = []
        with contextlib.closing(sqlite3.connect(path)) as db:
            tables = [
                row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            ]
            for table in tables:
                quoted = '"' + table.replace('"', '""') + '"'
                for row in db.execute(f"SELECT * FROM {quoted}"):
                    for value in row:
                        if isinstance(value, bytes):
                            value = value.decode("utf-8", errors="replace")
                        chunks.append(str(value))
        return "\n".join(chunks)

    def test_exports_only_public_allowlisted_data_with_checksums(self):
        before = {
            path: self.module._file_fingerprint(path)
            for path in (self.catalog, self.resources)
        }
        result = self.export()
        self.assertEqual(result["counts"]["works"], 1)
        self.assertEqual(result["counts"]["episode_mappings"], 2)
        self.assertEqual(result["counts"]["artwork_files"], 1)
        self.assertEqual(result["counts"]["resource_snapshots"], 2)
        self.assertEqual(result["counts"]["garden_resources"], 1)
        self.assertEqual(result["counts"]["rss_indexes"], 1)

        manifest = json.loads(
            (self.output / "MANIFEST.json").read_text(encoding="utf-8")
        )
        self.assertTrue(
            manifest["privacy_attestation"]["source_databases_opened_read_only"]
        )
        self.assertTrue(
            manifest["privacy_attestation"][
                "source_databases_sha256_unchanged"
            ]
        )
        for entry in manifest["files"]:
            path = self.output / entry["path"]
            self.assertEqual(
                hashlib.sha256(path.read_bytes()).hexdigest(), entry["sha256"]
            )

        with contextlib.closing(
            sqlite3.connect(self.output / "catalog.sqlite")
        ) as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            tables = {
                row[0] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            self.assertNotIn("users", tables)
            self.assertNotIn("settings", tables)
            self.assertNotIn("transfers", tables)
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM episode_mappings").fetchone()[0],
                2,
            )
            null_mapping = db.execute(
                "SELECT bangumi_subject_id,tmdb_id,source,confidence,manual,updated_at "
                "FROM episode_mappings WHERE bangumi_subject_id=''"
            ).fetchone()
            self.assertEqual(null_mapping, ("", "", "existing", "existing", 0, 0))
            seed_row = db.execute(
                "SELECT id,payload,year,season,weekday FROM works"
            ).fetchone()
            self.assertEqual(seed_row[0], "series:77")
            self.assertEqual(seed_row[2:], (2026, "Fall", 4))
            self.assertEqual(json.loads(seed_row[1])["release_season"], "Fall")

        with contextlib.closing(
            sqlite3.connect(self.output / "resource-cache.sqlite")
        ) as db:
            self.assertEqual(db.execute("PRAGMA quick_check").fetchone()[0], "ok")
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM snapshots").fetchone()[0], 2
            )
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM mikan_rss_index").fetchone()[0],
                1,
            )
            snapshot_payload = db.execute(
                "SELECT payload FROM snapshots WHERE source='mikan'"
            ).fetchone()[0]
            snapshot_item = json.loads(snapshot_payload)["items"][0]
            self.assertEqual(snapshot_item["sources"], ["mikan"])
            self.assertEqual(snapshot_item["release"]["episodes"], [2])
            self.assertEqual(snapshot_item["subgroupName"], "")
            self.assertEqual(snapshot_item["release"]["version_label"], "")
            rss_payload = db.execute(
                "SELECT payload FROM mikan_rss_index"
            ).fetchone()[0]

        exported = b"".join(
            path.read_bytes()
            for path in self.output.rglob("*")
            if path.is_file()
            and path.suffix not in {".png", ".jpg", ".jpeg", ".webp", ".sqlite"}
        )
        exported += self.sqlite_text(self.output / "catalog.sqlite").encode()
        exported += self.sqlite_text(self.output / "resource-cache.sqlite").encode()
        for secret in (
            b"PRIVATE_PASSWORD",
            b"PRIVATE_API",
            b"PRIVATE_COOKIE",
            b"PRIVATE_TOKEN",
            b"PRIVATE_TRANSFER",
            b"PRIVATE_SNAPSHOT_TOKEN",
            b"private.example",
            b"C:\\\\private",
            b"magnet:?xt=urn:btih",
        ):
            self.assertNotIn(secret, exported)

        provenance = json.loads(
            (self.output / "source-provenance.json").read_text(encoding="utf-8")
        )
        self.assertIsInstance(provenance, list)
        self.assertEqual(len(provenance), 3)
        urls = {row["original_url"] for row in provenance}
        self.assertIn(
            "https://mikanani.me/RSS/Bangumi?bangumiId=1001", urls
        )
        self.assertIn(
            "https://api.animes.garden/feed.xml?subject=77", urls
        )

        artwork = [
            json.loads(line)
            for line in (self.output / "artwork-index.jsonl").read_text(
                encoding="utf-8"
            ).splitlines()
        ]
        poster = next(
            row for row in artwork
            if row["kind"] == "poster"
            and row["provider"] == "tmdb"
            and row["local_file_name"]
        )
        self.assertEqual(poster["tmdb_season"], 1)
        self.assertEqual(poster["cdn_path"], "/t/p/w500/poster.jpg")
        self.assertEqual((poster["width"], poster["height"]), (3, 2))
        exported_image = self.output / poster["local_file_name"]
        exported_bytes = exported_image.read_bytes()
        self.assertEqual(
            hashlib.sha256(exported_bytes).hexdigest(),
            poster["local_file_sha256"],
        )
        self.assertEqual(len(exported_bytes), poster["local_file_bytes"])
        self.assertNotEqual(exported_bytes, self.image_body)
        self.assertNotIn(b"PRIVATE_IMAGE_METADATA", exported_bytes)
        with Image.open(io.BytesIO(exported_bytes)) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, (3, 2))
            self.assertEqual(image.convert("RGB").getpixel((0, 0)), (12, 34, 56))

        after = {
            path: self.module._file_fingerprint(path)
            for path in (self.catalog, self.resources)
        }
        self.assertEqual(before, after)

    def test_episode_mapping_schema_without_id_is_supported(self):
        catalog = self.root / "catalog-no-id.sqlite"
        shutil.copy2(self.catalog, catalog)
        with contextlib.closing(sqlite3.connect(catalog)) as db:
            db.execute("ALTER TABLE episode_mappings RENAME TO old_mappings")
            db.execute("""
                CREATE TABLE episode_mappings(
                    work_id TEXT,bangumi_subject_id TEXT,bangumi_episode_id TEXT,
                    bangumi_episode_number INTEGER,tmdb_id TEXT,
                    tmdb_season_number INTEGER,tmdb_episode_number INTEGER,
                    source TEXT,confidence TEXT,manual INTEGER,updated_at REAL
                )
            """)
            db.execute(
                "INSERT INTO episode_mappings VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                ("series:77", "1001", "2002", 2, "77", 1, 2,
                 "exact", "verified", 0, 1.0),
            )
            db.execute("DROP TABLE old_mappings")
            db.commit()
        output = self.root / "public-cache-no-id"
        result = self.export(output=output, catalog=catalog)
        self.assertEqual(result["counts"]["episode_mappings"], 1)
        with contextlib.closing(sqlite3.connect(output / "catalog.sqlite")) as db:
            self.assertEqual(
                db.execute("SELECT COUNT(*) FROM episode_mappings").fetchone()[0],
                1,
            )

    def test_snapshot_limit_deduplicates_before_counting(self):
        with contextlib.closing(sqlite3.connect(self.resources)) as db:
            row = db.execute(
                "SELECT key,payload,raw_bytes FROM snapshots WHERE source='mikan'"
            ).fetchone()
            snapshot = json.loads(zlib.decompress(row[1]))
            template = snapshot["items"][0]
            items = []
            for index in range(25):
                item = json.loads(json.dumps(template))
                identity = f"{index + 1:040x}"
                item["resourceHash"] = identity
                item["infohash"] = identity
                item["title"] = f"[Group] Public Anime S01E{index + 2:02d}"
                item["release"]["episodes"] = [index + 2]
                items.append(item)
            items[1] = json.loads(json.dumps(items[0]))
            extra = json.loads(json.dumps(template))
            extra["resourceHash"] = "f" * 40
            extra["infohash"] = "f" * 40
            items.append(extra)
            snapshot["items"] = items
            raw = json.dumps(snapshot, ensure_ascii=False).encode()
            db.execute(
                "UPDATE snapshots SET payload=?,raw_bytes=? WHERE key=?",
                (zlib.compress(raw, 6), len(raw), row[0]),
            )
            db.commit()
        self.export()
        with contextlib.closing(
            sqlite3.connect(self.output / "resource-cache.sqlite")
        ) as db:
            item_count, payload = db.execute(
                "SELECT item_count,payload FROM snapshots WHERE source='mikan'"
            ).fetchone()
        items = json.loads(payload)["items"]
        identities = {
            item.get("infohash") or item.get("resourceHash") for item in items
        }
        self.assertEqual(item_count, 24)
        self.assertEqual(len(items), 24)
        self.assertEqual(len(identities), 24)
        self.assertNotIn("f" * 40, identities)

    def test_hardlinked_artwork_is_rejected(self):
        link = self.artwork / "second-link.png"
        try:
            os.link(self.artwork / self.binary_name, link)
        except OSError as error:
            self.skipTest(f"hardlinks unavailable: {error}")
        try:
            result = self.export()
        finally:
            link.unlink()
        self.assertEqual(result["counts"]["artwork_files"], 0)
        self.assertEqual(result["counts"]["artwork_files_missing"], 1)

    def test_symlinked_artwork_is_rejected_when_supported(self):
        target = self.root / "outside.png"
        target.write_bytes(self.image_body)
        path = self.artwork / self.binary_name
        path.unlink()
        try:
            os.symlink(target, path)
        except OSError as error:
            self.skipTest(f"symlinks unavailable: {error}")
        result = self.export()
        self.assertEqual(result["counts"]["artwork_files"], 0)
        self.assertEqual(result["counts"]["artwork_files_missing"], 1)

    def test_wrong_mime_type_is_rejected(self):
        with contextlib.closing(sqlite3.connect(self.catalog)) as db:
            db.execute(
                "UPDATE artwork_cache SET mime_type='image/jpeg'"
            )
            db.commit()
        result = self.export()
        self.assertEqual(result["counts"]["artwork_files"], 0)
        self.assertEqual(result["counts"]["artwork_files_mismatched"], 1)

    def test_non_image_bytes_are_rejected(self):
        body = b"not an image"
        digest = hashlib.sha256(body).hexdigest()
        name = digest + ".png"
        (self.artwork / name).write_bytes(body)
        with contextlib.closing(sqlite3.connect(self.catalog)) as db:
            db.execute(
                "UPDATE artwork_cache SET file_name=?,size=?,sha256=?",
                (name, len(body), digest),
            )
            db.commit()
        result = self.export()
        self.assertEqual(result["counts"]["artwork_files"], 0)
        self.assertEqual(result["counts"]["artwork_files_mismatched"], 1)

    def test_privacy_scan_reads_sqlite_text_and_json_values(self):
        bad = self.root / "bad-output"
        bad.mkdir()
        with contextlib.closing(sqlite3.connect(bad / "bad.sqlite")) as db:
            db.execute("CREATE TABLE payload(value TEXT)")
            db.execute(
                "INSERT INTO payload VALUES(?)",
                ('{"api_key":"PRIVATE_API_KEY","path":"C:\\\\private"}',),
            )
            db.commit()
        with self.assertRaises(RuntimeError):
            self.module._privacy_scan(bad)

    def test_refuses_to_overwrite_existing_output(self):
        self.output.mkdir()
        with self.assertRaises(FileExistsError):
            self.export()

    def test_concurrent_export_uses_exclusive_no_clobber_lock(self):
        original = self.module._read_works

        def slow_read(source):
            time.sleep(0.15)
            return original(source)

        barrier = threading.Barrier(3)
        results = []

        def run():
            barrier.wait()
            try:
                results.append(("ok", self.export()))
            except Exception as error:
                results.append(("error", error))

        with mock.patch.object(self.module, "_read_works", side_effect=slow_read):
            threads = [threading.Thread(target=run) for _ in range(2)]
            for thread in threads:
                thread.start()
            barrier.wait()
            for thread in threads:
                thread.join(5)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(sum(result[0] == "ok" for result in results), 1)
        errors = [result[1] for result in results if result[0] == "error"]
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], FileExistsError)
        self.assertTrue((self.output / "MANIFEST.json").is_file())


if __name__ == "__main__":
    unittest.main()
