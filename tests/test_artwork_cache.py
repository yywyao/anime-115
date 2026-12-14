import io
import hashlib
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest import mock
from PIL import Image

def _image(color="black", format="PNG"):
    output = io.BytesIO()
    Image.new("RGB", (1, 1), color).save(output, format=format)
    return output.getvalue()

_IMAGE = _image()
_OTHER_IMAGE = _image("white")
import socket
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from mikan115.artwork_cache import ArtworkCache, _PinnedHTTPSConnection, _RejectArtworkRedirect
from mikan115.errors import AppError, ProviderError
from mikan115.store import Store


class _Response:
    def __init__(self, body, mime="image/png"):
        from email.message import Message
        self.headers = Message()
        self.headers["Content-Type"] = mime
        self._body = body

    def __enter__(self): return self
    def __exit__(self, *_): return False
    def read(self, limit=-1): return self._body[:limit]


class _HTTP:
    def __init__(self, body=_IMAGE, mime="image/png"):
        self.body, self.mime, self.urls = body, mime, []

    def open(self, method, url, **kwargs):
        self.urls.append(url)
        return _Response(self.body, self.mime)


class ArtworkCacheTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.store = Store(self.root / "state")
        self.http = _HTTP()
        self.cache = ArtworkCache(self.store, http=self.http, budgets={"episode": 80}, max_bytes=100)

    def tearDown(self):
        self.cache.close()
        self.temp.cleanup()

    def test_only_tmdb_https_paths_are_allowed(self):
        good = "https://image.tmdb.org/t/p/w500/poster.jpg"
        self.assertEqual(ArtworkCache.allowed_url(good), good)
        for value in ["http://image.tmdb.org/t/p/w500/a.jpg",
                      "https://image.tmdb.org.evil/t/p/w500/a.jpg",
                      "https://image.tmdb.org@evil.test/t/p/w500/a.jpg",
                      "https://image.tmdb.org/t/p/w500/a.jpg?token=x",
                      "https://mikanani.me/t/p/w500/a.jpg",
                      "https://image.tmdb.org/t/p/original/a.svg",
                      "https://image.tmdb.org/t/p/w500/../a.jpg"]:
            self.assertEqual(ArtworkCache.allowed_url(value), "")

    def test_requires_explicit_textless_review_and_does_not_store_bad_url(self):
        with self.assertRaises(AppError) as error:
            self.cache.put("tv:77:s2", "poster", "https://image.tmdb.org/t/p/w500/poster.jpg")
        self.assertEqual(error.exception.code, "ARTWORK_REVIEW_REQUIRED")
        with self.assertRaises(AppError):
            self.cache.put("tv:77:s2", "poster", "https://example.com/poster.jpg", verified_textless=True)
        self.assertEqual(self.http.urls, [])

    def test_exact_episode_stills_do_not_require_poster_textless_review(self):
        row = self.cache.put("tv:77:s2:e1", "episode", "https://image.tmdb.org/t/p/w780/still.jpg")
        self.assertEqual(row["state"], "ready")
        self.assertTrue(self.cache.open_binary("episode:tv:77:s2:e1"))

    def test_decodes_supported_images_and_rejects_magic_only_or_truncated_payloads(self):
        self.cache.max_bytes = 4096
        for format, mime in (("PNG", "image/png"), ("JPEG", "image/jpeg"), ("WEBP", "image/webp")):
            with self.subTest(format=format):
                body = _image(format=format)
                self.assertEqual(self.cache._validate_body(body, mime), mime)
                for corrupt in (body[:16], body[:len(body)//2]):
                    with self.assertRaises(ProviderError) as error:
                        self.cache._validate_body(corrupt, mime)
                    self.assertEqual(error.exception.code, "ARTWORK_INVALID_IMAGE")

    def test_invalid_image_refresh_preserves_decodable_bytes_and_records_retry(self):
        url = "https://image.tmdb.org/t/p/w500/decoded.jpg"
        previous = self.cache.store_candidate("tv:77:s2", "poster", url)
        self.http.body = b"\x89PNG\r\n\x1a\n" + b"garbage"
        with self.assertRaises(ProviderError) as error:
            self.cache.store_candidate("tv:77:s2", "poster", url)
        self.assertEqual(error.exception.code, "ARTWORK_INVALID_IMAGE")
        retained = self.cache.open_binary(previous["cache_key"])
        self.assertEqual(retained["sha256"], previous["sha256"])
        self.assertEqual(retained["state"], "stale")
        self.assertGreater(retained["next_retry"], retained["updated_at"])

    def test_restart_revalidates_old_magic_only_cache_entries(self):
        url = "https://image.tmdb.org/t/p/w500/legacy.jpg"
        previous = self.cache.store_candidate("tv:77:s2", "poster", url)
        invalid = b"\x89PNG\r\n\x1a\n" + b"x" * (len(_IMAGE)-8)
        previous["path"].write_bytes(invalid)
        with self.store.transaction() as db:
            db.execute("UPDATE artwork_cache SET sha256=? WHERE cache_key=?",
                       (hashlib.sha256(invalid).hexdigest(), previous["cache_key"]))
        self.cache.close()
        self.cache = ArtworkCache(self.store, http=self.http, max_bytes=100)
        self.assertIsNone(self.cache.open_binary(previous["cache_key"]))
        with mock.patch.object(self.cache, "_queue_fetch") as queue:
            self.assertEqual(self.cache.candidate_url("tv:77:s2", "poster", url), "")
            queue.assert_called_once()

    def test_unchanged_shared_binary_is_decoded_once_and_mutation_is_rejected(self):
        url = "https://image.tmdb.org/t/p/w500/fingerprint.jpg"
        row = self.cache.store_candidate("tv:77:s2", "poster", url)
        self.cache._validated_files.clear()
        with mock.patch.object(self.cache, "_validate_body", wraps=self.cache._validate_body) as validate:
            for _ in range(4):self.assertTrue(self.cache.open_binary(row["cache_key"]))
            validate.assert_called_once()
        row["path"].write_bytes(_OTHER_IMAGE)
        self.assertIsNone(self.cache.open_binary(row["cache_key"]))
        repaired = self.cache.store_candidate("tv:77:s2", "poster", url)
        self.assertEqual(repaired["path"].read_bytes(), _IMAGE)
        self.assertTrue(self.cache.open_binary(row["cache_key"]))

    def test_excessive_dimensions_are_rejected_before_pixel_decode(self):
        import struct
        import zlib
        header = struct.pack(">IIBBBBB", 5000, 5000, 8, 2, 0, 0, 0)
        body = _IMAGE[:8] + struct.pack(">I", len(header)) + b"IHDR" + header + struct.pack(">I", zlib.crc32(b"IHDR"+header)) + _IMAGE[33:]
        with self.assertRaises(ProviderError) as error:
            self.cache._validate_body(body, "image/png")
        self.assertEqual(error.exception.code, "ARTWORK_INVALID_IMAGE")

    def test_background_retry_resumes_failed_exact_candidate_after_restart(self):
        scope = "tv:77:s2"
        url = "https://image.tmdb.org/t/p/w500/persisted.jpg"
        key = self.cache._candidate_key(scope, "poster", url)
        with mock.patch.object(self.http, "open", side_effect=ProviderError("UPSTREAM_UNAVAILABLE")):
            with self.assertRaises(ProviderError):self.cache.store_candidate(scope, "poster", url)
        self.cache.close()
        self.cache = ArtworkCache(self.store, http=self.http)
        with mock.patch.object(self.cache, "_queue_fetch") as queue:
            self.cache.retry_failed()
            queue.assert_not_called()
        with self.store.transaction() as db:
            db.execute("UPDATE artwork_retries SET next_retry=0 WHERE cache_key=?", (key,))
        with mock.patch.object(self.cache, "_queue_fetch", side_effect=self.cache._refresh_candidate) as queue:
            self.cache.retry_failed()
            queue.assert_called_once()
        self.assertTrue(self.cache.open_binary(key))
        self.assertEqual(self.http.urls, [url])

    def test_rejects_same_host_redirect_to_non_allowlisted_path(self):
        class RedirectResponse(_Response):
            def geturl(self):
                return "https://image.tmdb.org/t/p/original/private.jpg"
        class Redirecting:
            def open(self, *args, **kwargs):
                return RedirectResponse(b"\xff\xd8\xff" + b"a" * 20)
        self.cache.http = Redirecting()
        with self.assertRaises(ProviderError) as error:
            self.cache.put("tv:77:s2:e1", "episode", "https://image.tmdb.org/t/p/w780/still.jpg")
        self.assertEqual(error.exception.code, "ARTWORK_REDIRECT")
        self.assertIsNone(self.cache.open_binary("episode:tv:77:s2:e1"))

    def test_persists_binary_and_metadata_and_evicts_lru(self):
        url = "https://image.tmdb.org/t/p/w780/still.jpg"
        first = self.cache.put("tv:77:s2:e1", "episode", url, verified_textless=True)
        self.assertEqual(first["mime_type"], "image/png")
        self.assertTrue(first["path"].is_file())
        self.assertEqual(first["sha256"], hashlib.sha256(first["path"].read_bytes()).hexdigest())
        second = self.cache.get("tv:77:s2:e1", "episode")
        self.assertEqual(second["cache_key"], "episode:tv:77:s2:e1")
        self.assertEqual(self.cache.stats()["episode"]["items"], 1)
        self.cache.put("tv:77:s2:e2", "episode", url, verified_textless=True)
        self.assertLessEqual(sum(item["bytes"] for item in self.cache.stats().values()), 80)

    def test_stale_entry_survives_fetch_failure_with_bounded_retry(self):
        url = "https://image.tmdb.org/t/p/w780/still.jpg"
        self.cache.put("tv:77:s2:e1", "episode", url, verified_textless=True)
        class Failing:
            def open(self, *args, **kwargs): raise ProviderError("UPSTREAM_UNAVAILABLE", "暂时不可用")
        self.cache.http = Failing()
        with self.assertRaises(ProviderError):
            self.cache.put("tv:77:s2:e1", "episode", url, verified_textless=True)
        row = self.cache.get("tv:77:s2:e1", "episode")
        self.assertTrue(row and row["state"] in {"ready", "stale"})
        self.assertEqual(row["error_code"], "UPSTREAM_UNAVAILABLE")

    def test_candidate_is_not_public_until_explicitly_approved(self):
        url = "https://image.tmdb.org/t/p/w500/poster.jpg"
        candidate = self.cache.register_candidate("tv:77:s2", "poster", url)
        self.assertEqual(candidate["state"], "candidate")
        self.assertTrue(candidate["candidate_id"])
        self.assertEqual(self.cache.review_candidates(scope="tv:77:s2")[0]["cache_key"], "poster:tv:77:s2")
        self.assertIsNone(self.cache.open_binary("poster:tv:77:s2"))
        approved = self.cache.approve_candidate_id(candidate["candidate_id"])
        self.assertEqual(approved["verified_textless"], 1)
        self.assertEqual(self.cache.public_entry(approved)["cache_key"], "poster:tv:77:s2")

    def test_public_projection_does_not_expose_path(self):
        row = self.cache.put("tv:77:s2", "poster", "https://image.tmdb.org/t/p/w500/poster.jpg", verified_textless=True)
        public = self.cache.public_entry(row)
        self.assertNotIn("path", public)
        self.assertNotIn("root", public)
        self.assertTrue(public["verified_textless"])

    def test_budget_settings_and_clear_keep_candidates(self):
        self.cache.register_candidate("tv:77:s2", "poster", "https://image.tmdb.org/t/p/w500/poster.jpg")
        self.cache.put("tv:77:s2:e1", "episode", "https://image.tmdb.org/t/p/w780/still.jpg")
        stats = self.cache.configure_budget("episode", 1024 * 1024)
        self.assertEqual(stats["budget"], 1024 * 1024)
        self.cache.clear("episode")
        self.assertIsNone(self.cache.open_binary("episode:tv:77:s2:e1"))
        self.assertEqual(len(self.cache.review_candidates(kind="poster")), 1)

    def test_exact_poster_fallback_is_persistent_without_granting_textless_review(self):
        approved_url = "https://image.tmdb.org/t/p/w500/approved.jpg"
        fallback_url = "https://image.tmdb.org/t/p/w500/japanese.jpg"
        approved = self.cache.put("tv:77:s2", "poster", approved_url, verified_textless=True)
        fallback = self.cache.store_candidate("tv:77:s2", "poster", fallback_url)
        self.assertEqual(fallback["verified_textless"], 0)
        self.assertEqual(fallback["path"], approved["path"])
        self.cache.register_candidate("tv:77:s2", "poster", fallback_url)
        restored = ArtworkCache(self.store, http=self.http)
        self.addCleanup(restored.close)
        self.assertEqual(restored.open_binary(approved["cache_key"])["source_url"], approved_url)
        self.assertEqual(restored.candidate_url("tv:77:s2", "poster", fallback_url), "/api/artwork/" + fallback["cache_key"])
        self.assertEqual(restored.open_binary(fallback["cache_key"])["source_url"], fallback_url)

    def test_character_and_voice_cache_are_independent_and_share_identical_bytes(self):
        portrait = "https://lain.bgm.tv/pic/crt/m/19/db/123_abc.jpg"
        cover = "https://lain.bgm.tv/pic/cover/l/ff/12/50_abc.jpg"
        character = self.cache.store_candidate("bgm:character:123", "person", portrait)
        actor = self.cache.store_candidate("bgm:person:123", "person", portrait)
        poster = self.cache.store_candidate("bgm:subject:50", "poster", cover)
        self.assertNotEqual(character["cache_key"], actor["cache_key"])
        self.assertEqual(self.http.urls, [portrait, cover])
        with self.assertRaises(AppError):
            self.cache.store_candidate("bgm:person:123", "person", cover)
        self.cache.clear("person")
        self.assertTrue(self.cache.open_binary(poster["cache_key"])["path"].is_file())

    def test_exact_candidate_retains_bytes_and_source_during_retry(self):
        url = "https://image.tmdb.org/t/p/w1280/stage2.jpg"
        prior = self.cache.store_candidate("tv:77:s2", "backdrop", url)

        class Offline:
            def open(self, *args, **kwargs):
                raise ProviderError("UPSTREAM_UNAVAILABLE", "暂时不可用")

        self.cache.http = Offline()
        with self.assertRaises(ProviderError):
            self.cache.store_candidate("tv:77:s2", "backdrop", url)
        self.assertEqual(self.cache.candidate_url("tv:77:s2", "backdrop", url), "/api/artwork/" + prior["cache_key"])
        self.assertEqual(self.cache.open_binary(prior["cache_key"])["state"], "stale")

    def test_assert_public_host_allows_fake_ip_and_blocks_private_routes(self):
        from unittest import mock
        with mock.patch("urllib.request.getproxies", return_value={}):
            with mock.patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("198.18.0.80", 443))]):
                ArtworkCache._assert_public_host("image.tmdb.org")
            for ip in ("127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254"):
                with mock.patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", (ip, 443))]):
                    with self.assertRaises(AppError) as ctx:
                        ArtworkCache._assert_public_host("image.tmdb.org")
                    self.assertEqual(ctx.exception.code, "ARTWORK_PRIVATE_ROUTE")

    def test_private_dns_is_rejected_even_with_proxy_and_no_proxy_environment(self):
        with mock.patch("urllib.request.getproxies", return_value={"https": "http://proxy.invalid:8080", "no": "*"}):
            for ip in ("::1", "fc00::1", "fec0::1", "fe80::1", "ff02::1", "::", "::ffff:127.0.0.1",
                       "::ffff:10.0.0.1", "64:ff9b::7f00:1", "64:ff9b::a00:1", "64:ff9b:1::a00:1",
                       "2002:7f00:1::", "100.64.0.1", "192.0.2.1", "198.17.255.255", "198.20.0.0"):
                family = socket.AF_INET6 if ":" in ip else socket.AF_INET
                # Adjacent public addresses are outside the Fake-IP exception.
                expected_block = ip not in {"198.17.255.255", "198.20.0.0"}
                answers = [(family, socket.SOCK_STREAM, 6, "", (ip, 443))]
                with self.subTest(ip=ip), mock.patch("socket.getaddrinfo", return_value=answers):
                    if expected_block:
                        with self.assertRaises(AppError) as error:
                            ArtworkCache._assert_public_host("image.tmdb.org")
                        self.assertEqual(error.exception.code, "ARTWORK_PRIVATE_ROUTE")
                    else:
                        self.assertEqual(ArtworkCache._assert_public_host("image.tmdb.org"), tuple(answers))

    def test_dns_rejects_empty_mixed_and_invalid_answers(self):
        for answers in ([], [(2, 1, 6, "", ("invalid", 443))],
                        [(2, 1, 6, "", ("1.1.1.1", 443)), (2, 1, 6, "", ("127.0.0.1", 443))]):
            with self.subTest(answers=answers), mock.patch("socket.getaddrinfo", return_value=answers):
                with self.assertRaises(AppError):
                    ArtworkCache._assert_public_host("image.tmdb.org")
        for ip in ("198.18.0.0", "198.19.255.255", "::ffff:198.18.0.80", "2606:4700:4700::1111"):
            answers = [(socket.AF_INET6 if ":" in ip else socket.AF_INET, 1, 6, "", (ip, 443))]
            with self.subTest(ip=ip), mock.patch("socket.getaddrinfo", return_value=answers):
                self.assertEqual(ArtworkCache._assert_public_host("image.tmdb.org"), tuple(answers))

    def test_direct_connection_uses_vetted_socket_and_original_tls_hostname(self):
        host = "image.tmdb.org"
        answers = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("1.1.1.1", 443))]
        context = mock.Mock()
        with mock.patch("socket.getaddrinfo", return_value=answers) as resolve:
            vetted = ArtworkCache._assert_public_host(host)
            resolve.side_effect = AssertionError("DNS must not be resolved twice")
            with mock.patch("socket.socket") as create_socket:
                connection = _PinnedHTTPSConnection(host, origin=host, addresses=vetted, timeout=7, context=context)
                connection.connect()
                create_socket.return_value.connect.assert_called_once_with(("1.1.1.1", 443))
                create_socket.return_value.settimeout.assert_called_once_with(7)
                context.wrap_socket.assert_called_once_with(create_socket.return_value, server_hostname=host)
                self.assertEqual(resolve.call_count, 1)

    def test_pinned_connection_falls_back_only_to_other_vetted_addresses(self):
        answers = [(socket.AF_INET6, 1, 6, "", ("2606:4700:4700::1111", 443, 0, 0)),
                   (socket.AF_INET, 1, 6, "", ("1.1.1.1", 443))]
        first, second = mock.Mock(), mock.Mock()
        first.connect.side_effect = OSError("simulated unavailable family")
        with mock.patch("socket.socket", side_effect=[first, second]), mock.patch("socket.getaddrinfo") as resolve:
            connection = _PinnedHTTPSConnection("image.tmdb.org", origin="image.tmdb.org", addresses=answers)
            self.assertIs(connection._create_connection(("image.tmdb.org", 443)), second)
            first.close.assert_called_once()
            second.connect.assert_called_once_with(("1.1.1.1", 443))
            resolve.assert_not_called()

    def test_environment_proxy_transport_is_retained_as_an_explicit_trust_boundary(self):
        with mock.patch("socket.create_connection") as connect:
            connection = _PinnedHTTPSConnection("proxy.invalid:8080", origin="image.tmdb.org", addresses=[])
            connection._create_connection(("proxy.invalid", 8080), 7)
            connect.assert_called_once_with(("proxy.invalid", 8080), 7, None)

    def test_redirects_are_closed_without_reading_or_requesting_the_location(self):
        from email.message import Message
        for code in (301, 302, 303, 307, 308):
            handler = _RejectArtworkRedirect()
            handler.parent = mock.Mock()
            response = mock.Mock()
            headers = Message()
            headers["Location"] = "/t/p/original/other.jpg"
            with self.subTest(code=code), self.assertRaises(ProviderError) as error:
                getattr(handler, "http_error_" + str(code))(
                    urllib.request.Request("https://image.tmdb.org/t/p/w500/a.jpg"), response, code, "Redirect", headers)
            self.assertEqual(error.exception.code, "ARTWORK_REDIRECT")
            handler.parent.open.assert_not_called()
            response.read.assert_not_called()
            response.close.assert_called_once()

    def test_byte_limit_is_exact_and_failed_refresh_retains_valid_bytes(self):
        url = "https://image.tmdb.org/t/p/w500/bounded.jpg"
        self.assertEqual(self.cache.max_bytes, 100)
        self.http.body = _IMAGE + b"a" * (100 - len(_IMAGE))
        row = self.cache.store_candidate("tv:77:s2", "poster", url)
        self.assertEqual(row["size"], 100)
        self.http.body += b"a"
        with self.assertRaises(ProviderError) as error:
            self.cache.store_candidate("tv:77:s2", "poster", url)
        self.assertEqual(error.exception.code, "ARTWORK_TOO_LARGE")
        retained = self.cache.open_binary(row["cache_key"])
        self.assertEqual(retained["sha256"], row["sha256"])
        self.assertEqual(retained["state"], "stale")
        self.assertEqual(retained["path"].stat().st_size, 100)

    def test_oversized_declared_length_is_rejected_without_reading_the_body(self):
        response = _Response(b"unused")
        response.headers["Content-Length"] = "101"
        response.read = mock.Mock(side_effect=AssertionError("oversized body must not be read"))
        self.http.open = mock.Mock(return_value=response)
        with self.assertRaises(ProviderError) as error:
            self.cache.store_candidate("tv:77:s2", "poster", "https://image.tmdb.org/t/p/w500/large.jpg")
        self.assertEqual(error.exception.code, "ARTWORK_TOO_LARGE")
        response.read.assert_not_called()

    def test_truncated_body_with_valid_magic_preserves_the_cached_image(self):
        url = "https://image.tmdb.org/t/p/w500/complete.jpg"
        row = self.cache.store_candidate("tv:77:s2", "poster", url)
        response = _Response(b"\xff\xd8\xffx")
        response.headers["Content-Length"] = "9"
        self.http.open = mock.Mock(return_value=response)
        with self.assertRaises(ProviderError) as error:
            self.cache.store_candidate("tv:77:s2", "poster", url)
        self.assertEqual(error.exception.code, "ARTWORK_FETCH_FAILED")
        retained = self.cache.open_binary(row["cache_key"])
        self.assertEqual((retained["state"], retained["sha256"]), ("stale", row["sha256"]))

    def test_missing_length_reads_at_most_one_byte_over_limit(self):
        response = _Response(b"\xff\xd8\xff" + b"a" * 200)
        response.read = mock.Mock(wraps=response.read)
        self.http.open = mock.Mock(return_value=response)
        with self.assertRaises(ProviderError) as error:
            self.cache.store_candidate("tv:77:s2", "poster", "https://image.tmdb.org/t/p/w500/large.jpg")
        self.assertEqual(error.exception.code, "ARTWORK_TOO_LARGE")
        response.read.assert_called_once_with(101)

    def test_path_rejects_traversal_absolute_names_and_windows_streams(self):
        for name in ("", ".", "..", "../private", "a/b.jpg", "a\\b.jpg", "C:secret", "a.jpg:secret", "/tmp/x", None):
            with self.subTest(name=name), self.assertRaises(AppError) as error:
                self.cache._path(name)
            self.assertEqual(error.exception.code, "INVALID_ARTWORK_PATH")

    def test_symlink_file_is_neither_served_nor_followed_by_write_or_clear(self):
        url = "https://image.tmdb.org/t/p/w500/link.jpg"
        row = self.cache.store_candidate("tv:77:s2", "poster", url)
        target = self.root / "outside.jpg"
        expected = row["path"].read_bytes()
        target.write_bytes(expected)
        row["path"].unlink()
        try:
            row["path"].symlink_to(target)
        except OSError as error:
            self.skipTest("OS does not permit fixture symlinks: " + str(error.errno))
        self.assertIsNone(self.cache.open_binary(row["cache_key"]))
        with self.assertRaises(AppError):
            self.cache.store_candidate("tv:77:s2", "poster", url)
        self.cache.clear("poster")
        self.assertEqual(target.read_bytes(), expected)

    def test_symlink_root_is_rejected_before_initialization(self):
        target = self.root / "outside"
        target.mkdir()
        link = self.root / "linked-cache"
        try:
            link.symlink_to(target, target_is_directory=True)
        except OSError as error:
            self.skipTest("OS does not permit fixture symlinks: " + str(error.errno))
        with self.assertRaises(AppError) as error:
            ArtworkCache(self.store, root=link, http=self.http)
        self.assertEqual(error.exception.code, "INVALID_ARTWORK_PATH")
        self.assertEqual(list(target.iterdir()), [])

    def test_index_returns_isolated_snapshots_and_survives_parallel_alias_changes(self):
        url = "https://image.tmdb.org/t/p/w500/parallel.jpg"
        row = self.cache.store_candidate("tv:77:s2", "poster", url)
        snapshot = self.cache._indexed_row(row["cache_key"])
        snapshot["state"] = "error"
        self.assertEqual(self.cache.open_binary(row["cache_key"])["state"], "ready")
        def store(scope):
            entry = self.cache.store_candidate(scope, "poster", url)
            self.assertEqual(self.cache.open_binary(entry["cache_key"])["source_url"], url)
            return entry["cache_key"]
        with ThreadPoolExecutor(max_workers=4) as pool:
            keys = list(pool.map(store, ["tv:77:s" + str(index) for index in range(3, 15)]))
        self.assertEqual(self.cache.stats()["poster"]["bytes"], len(self.http.body))
        self.cache.clear("poster")
        self.assertTrue(all(self.cache.open_binary(key) is None for key in keys))

    def test_lru_evicts_shared_aliases_and_keeps_other_kind_files(self):
        self.cache.budgets["poster"] = 80
        shared = "https://image.tmdb.org/t/p/w500/shared.jpg"
        first = self.cache.store_candidate("tv:77:s2", "poster", shared)
        alias = self.cache.store_candidate("tv:77:s3", "poster", shared)
        background = self.cache.store_candidate("tv:77:s2", "backdrop", shared)
        self.assertEqual(first["path"], alias["path"])
        self.http.body = _OTHER_IMAGE
        newest = self.cache.store_candidate("tv:77:s4", "poster", "https://image.tmdb.org/t/p/w500/new.jpg")
        self.assertIsNone(self.cache.open_binary(first["cache_key"]))
        self.assertIsNone(self.cache.open_binary(alias["cache_key"]))
        self.assertTrue(self.cache.open_binary(background["cache_key"])["path"].exists())
        self.assertTrue(self.cache.open_binary(newest["cache_key"])["path"].exists())
        self.assertLessEqual(self.cache.stats()["poster"]["bytes"], 80)

    def test_urls_with_control_characters_or_excessive_length_are_rejected(self):
        for value in ("https://image.tmdb.org/t/p/w500/a\nb.jpg", " https://image.tmdb.org/t/p/w500/a.jpg",
                      "https://image.tmdb.org/t/p/w500/" + "a" * 2048 + ".jpg"):
            self.assertEqual(ArtworkCache.allowed_url(value), "")
        self.assertEqual(ArtworkCache.candidate_source("bgm:person:123", "person", "https://lain.bgm.tv/pic/prsn/m/a\nb.jpg"), "")

    def test_link_checks_are_enforced_when_fixture_os_cannot_create_links(self):
        row = self.cache.store_candidate("tv:77:s2", "poster", "https://image.tmdb.org/t/p/w500/link-check.jpg")
        original = Path.is_symlink
        def linked(path):
            return path == row["path"] or original(path)
        with mock.patch.object(Path, "is_symlink", linked):
            self.assertIsNone(self.cache.open_binary(row["cache_key"]))
            with self.assertRaises(AppError):
                self.cache._write(row["file_name"], b"replacement")
        with mock.patch.object(Path, "is_symlink", return_value=True), mock.patch.object(Path, "mkdir") as mkdir:
            with self.assertRaises(AppError):
                ArtworkCache(self.store, root=self.root / "linked-root", http=self.http)
            mkdir.assert_not_called()

    def test_locked_evicted_file_is_retried_and_crash_orphan_is_recovered(self):
        row = self.cache.store_candidate("tv:77:s2", "poster", "https://image.tmdb.org/t/p/w500/locked.jpg")
        with mock.patch.object(Path, "unlink", side_effect=PermissionError("simulated open Windows response")):
            self.cache.clear("poster")
        self.assertTrue(row["path"].exists())
        self.assertIn(row["file_name"], self.cache._pending_deletes)
        self.cache.evict("poster")
        self.assertFalse(row["path"].exists())
        self.assertEqual(self.cache._pending_deletes, set())
        orphan = self.cache.root / ("a" * 64 + ".jpg")
        unrelated = self.cache.root / "keep.txt"
        orphan.write_bytes(b"orphan")
        os.utime(orphan, (1, 1))
        unrelated.write_bytes(b"unrelated")
        restored = ArtworkCache(self.store, http=self.http)
        self.addCleanup(restored.close)
        self.assertFalse(orphan.exists())
        self.assertEqual(unrelated.read_bytes(), b"unrelated")

    def test_incomplete_upstream_response_preserves_stale_entry_and_backs_off(self):
        import http.client
        url = "https://image.tmdb.org/t/p/w500/incomplete.jpg"
        row = self.cache.store_candidate("tv:77:s2", "poster", url)
        response = _Response(b"")
        response.read = mock.Mock(side_effect=http.client.IncompleteRead(b"partial", 100))
        self.http.open = mock.Mock(return_value=response)
        with self.assertRaises(ProviderError) as error:
            self.cache.store_candidate("tv:77:s2", "poster", url)
        self.assertEqual(error.exception.code, "ARTWORK_FETCH_FAILED")
        retained = self.cache.open_binary(row["cache_key"])
        self.assertEqual(retained["state"], "stale")
        self.assertGreater(retained["next_retry"], retained["updated_at"])
        self.assertEqual(retained["sha256"], row["sha256"])

    def test_private_route_failure_does_not_bypass_backoff_when_catalog_is_read(self):
        url = "https://image.tmdb.org/t/p/w500/blocked.jpg"
        key = self.cache._candidate_key("tv:77:s2", "poster", url)
        self.cache._failure(key, "poster", url, "ARTWORK_PRIVATE_ROUTE")
        with mock.patch.object(self.cache._workers, "submit") as submit:
            self.assertEqual(self.cache.candidate_url("tv:77:s2", "poster", url), "")
            submit.assert_not_called()

    def test_explicit_http_subclass_keeps_its_local_only_policy(self):
        from mikan115.http_client import HTTP
        class LocalOnly(HTTP):
            def open(self, *args, **kwargs):
                raise ProviderError("LOCAL_ONLY_TEST", "fixture transport blocked")
        self.cache.http = LocalOnly()
        with mock.patch("socket.getaddrinfo", side_effect=AssertionError("adapter must control network")):
            with self.assertRaises(ProviderError) as error:
                self.cache.store_candidate("tv:77:s2", "poster", "https://image.tmdb.org/t/p/w500/adapter.jpg")
        self.assertEqual(error.exception.code, "LOCAL_ONLY_TEST")

    def test_reduced_limit_does_not_serve_or_reuse_oversized_existing_bytes(self):
        url = "https://image.tmdb.org/t/p/w500/reduced-limit.jpg"
        self.cache.max_bytes = 200
        self.http.body = _IMAGE + b"a" * (150 - len(_IMAGE))
        previous = self.cache.store_candidate("tv:77:s2", "poster", url)
        self.cache.max_bytes = 100
        self.assertIsNone(self.cache.open_binary(previous["cache_key"]))
        with self.assertRaises(ProviderError) as error:
            self.cache.store_candidate("tv:77:s3", "poster", url)
        self.assertEqual(error.exception.code, "ARTWORK_TOO_LARGE")
        self.assertEqual(len(self.http.urls), 2)

    def test_disk_write_failure_keeps_previous_binary_and_backs_off(self):
        url = "https://image.tmdb.org/t/p/w500/write-failure.jpg"
        previous = self.cache.store_candidate("tv:77:s2", "poster", url)
        self.http.body = _OTHER_IMAGE
        with mock.patch.object(self.cache, "_write", side_effect=OSError("simulated full disk")):
            with self.assertRaises(ProviderError) as error:
                self.cache.store_candidate("tv:77:s2", "poster", url)
        self.assertEqual(error.exception.code, "ARTWORK_WRITE_FAILED")
        retained = self.cache.open_binary(previous["cache_key"])
        self.assertEqual(retained["sha256"], previous["sha256"])
        self.assertEqual(retained["state"], "stale")
        self.assertGreater(retained["next_retry"], retained["updated_at"])

    def test_production_opener_uses_pinned_handler_and_verified_tls_context(self):
        from mikan115.http_client import HTTP
        self.cache.http = HTTP()
        response = _Response(self.http.body)
        response.code, response.msg = 200, "OK"
        response.info = lambda: response.headers
        addresses = ((socket.AF_INET, 1, 6, "", ("1.1.1.1", 443)),)
        with mock.patch("urllib.request.getproxies", return_value={}), \
             mock.patch.object(self.cache, "_assert_public_host", return_value=addresses) as validate, \
             mock.patch("urllib.request.AbstractHTTPHandler.do_open", return_value=response) as do_open:
            row = self.cache.store_candidate("tv:77:s2", "poster", "https://image.tmdb.org/t/p/w500/production.jpg")
        self.assertEqual(row["state"], "ready")
        validate.assert_called_once_with("image.tmdb.org")
        factory, request = do_open.call_args.args
        context = do_open.call_args.kwargs["context"]
        connection = factory(request.host, context=context)
        self.assertIsInstance(connection, _PinnedHTTPSConnection)
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, __import__("ssl").CERT_REQUIRED)
        self.assertEqual(request.host, "image.tmdb.org")
        self.assertFalse(request.has_header("Cookie"))
        self.assertFalse(request.has_header("Authorization"))

    def test_production_opener_rejects_redirect_before_a_second_transport_call(self):
        from mikan115.http_client import HTTP
        self.cache.http = HTTP()
        response = _Response(b"")
        response.code, response.msg = 302, "Redirect"
        response.info = lambda: response.headers
        response.headers["Location"] = "/t/p/original/other.jpg"
        response.close, response.read = mock.Mock(), mock.Mock()
        with mock.patch("urllib.request.getproxies", return_value={}), \
             mock.patch.object(self.cache, "_assert_public_host", return_value=()), \
             mock.patch("urllib.request.AbstractHTTPHandler.do_open", return_value=response) as do_open:
            with self.assertRaises(ProviderError) as error:
                self.cache.store_candidate("tv:77:s2", "poster", "https://image.tmdb.org/t/p/w500/redirect.jpg")
        self.assertEqual(error.exception.code, "ARTWORK_REDIRECT")
        self.assertEqual(do_open.call_count, 1)
        response.close.assert_called_once()
        response.read.assert_not_called()

    def test_clear_discards_inflight_success_and_failure_without_waiting_for_network(self):
        url = "https://image.tmdb.org/t/p/w500/inflight.jpg"
        for fail in (False, True):
            with self.subTest(fail=fail):
                entered, release = threading.Event(), threading.Event()

                def open_source(*args, **kwargs):
                    entered.set()
                    if not release.wait(5):
                        raise AssertionError("fixture did not release network")
                    if fail:
                        raise ProviderError("UPSTREAM_UNAVAILABLE", "fixture failure")
                    return _Response(self.http.body)

                with mock.patch.object(self.http, "open", side_effect=open_source):
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        fetch = pool.submit(self.cache.put, "tv:77:s2", "poster", url, verified_textless=True)
                        try:
                            self.assertTrue(entered.wait(3))
                            # A separate future makes a lock-across-network
                            # regression fail deterministically instead of hang.
                            pool.submit(self.cache.clear, "poster").result(timeout=3)
                        finally:
                            release.set()
                        if fail:
                            with self.assertRaises(ProviderError):
                                fetch.result(timeout=3)
                        else:
                            self.assertIsNone(fetch.result(timeout=3))
                self.assertIsNone(self.store.one("SELECT 1 FROM artwork_cache WHERE kind='poster'"))
                self.assertEqual(list(self.cache.root.glob("*.jpg")), [])
                self.assertEqual(self.cache.stats()["poster"]["items"], 0)

    def test_clear_invalidates_queued_work_before_reuse_and_allows_a_new_queue(self):
        url = "https://image.tmdb.org/t/p/w500/queued.jpg"
        self.cache.store_candidate("tv:77:s2", "backdrop", url)
        with mock.patch.object(self.cache._workers, "submit") as submit:
            self.assertEqual(self.cache.candidate_url("tv:77:s2", "poster", url), "")
            old_job = submit.call_args.args
            self.cache.clear("poster")
            self.assertEqual(self.cache.candidate_url("tv:77:s2", "poster", url), "")
            new_job = submit.call_args.args
            self.assertEqual(submit.call_count, 2)
        old_job[0](*old_job[1:])
        self.assertIsNone(self.store.one("SELECT 1 FROM artwork_cache WHERE kind='poster'"))
        self.assertEqual(len(self.http.urls), 1)
        # Finishing the old generation must not remove the new queue token.
        with mock.patch.object(self.cache._workers, "submit") as submit:
            self.cache.candidate_url("tv:77:s2", "poster", url)
            submit.assert_not_called()
        new_job[0](*new_job[1:])
        self.assertEqual(self.cache.stats()["poster"]["items"], 1)
        self.assertEqual(len(self.http.urls), 1)

    def test_approved_selection_rewarms_exact_source_after_clear_and_restart(self):
        approved_url = "https://image.tmdb.org/t/p/w500/approved-selection.jpg"
        other_url = "https://image.tmdb.org/t/p/w500/unapproved-selection.jpg"
        candidate = self.cache.register_candidate("tv:77:s2", "poster", approved_url)
        self.cache.approve_candidate_id(candidate["candidate_id"])
        self.cache.register_candidate("tv:77:s2", "poster", other_url)
        self.cache.clear("poster")
        self.cache.close()
        self.cache = ArtworkCache(self.store, http=self.http, max_bytes=100)
        with mock.patch.object(self.cache._workers, "submit") as submit:
            self.assertIsNone(self.cache.get("tv:77:s3", "poster"))
            self.assertIsNone(self.cache.get("tv:77:s2", "backdrop"))
            submit.assert_not_called()
            self.assertIsNone(self.cache.get("tv:77:s2", "poster"))
            self.assertIsNone(self.cache.get("tv:77:s2", "poster"))
            submit.assert_called_once()
            job = submit.call_args.args
            self.assertEqual(self.http.urls, [approved_url])
        job[0](*job[1:])
        restored = self.cache.get("tv:77:s2", "poster")
        self.assertEqual(restored["source_url"], approved_url)
        self.assertEqual(restored["verified_textless"], 1)
        self.assertEqual(self.http.urls, [approved_url, approved_url])

    def test_approved_selection_rewarms_after_lru_eviction(self):
        approved_url = "https://image.tmdb.org/t/p/w500/approved-lru.jpg"
        self.cache.budgets["poster"] = 80
        previous = self.cache.put("tv:77:s2", "poster", approved_url, verified_textless=True)
        self.http.body = _OTHER_IMAGE
        self.cache.store_candidate("tv:77:s3", "poster", "https://image.tmdb.org/t/p/w500/new-lru.jpg")
        self.assertIsNone(self.cache.open_binary(previous["cache_key"]))
        self.http.body = _IMAGE
        with mock.patch.object(self.cache._workers, "submit") as submit:
            self.assertIsNone(self.cache.get("tv:77:s2", "poster"))
            submit.assert_called_once()
            job = submit.call_args.args
        job[0](*job[1:])
        restored = self.cache.get("tv:77:s2", "poster")
        self.assertEqual((restored["source_url"], restored["verified_textless"]), (approved_url, 1))
        self.assertLessEqual(self.cache.stats()["poster"]["bytes"], 80)

    def test_retry_due_persists_exact_scope_kind_source_and_boundary(self):
        url = "https://image.tmdb.org/t/p/w500/cooldown.jpg"
        for kind, scope in (("poster", "tv:77:s2"), ("episode", "tv:77:s2:e3")):
            key = self.cache.key(scope, kind) if kind == "episode" else self.cache._candidate_key(scope, kind, url)
            with mock.patch("mikan115.artwork_cache.time.time", return_value=1000):
                self.cache._failure(key, kind, url, "UPSTREAM_UNAVAILABLE")
        self.cache.close()
        self.cache = ArtworkCache(self.store, http=self.http, max_bytes=100)
        for kind, scope in (("poster", "tv:77:s2"), ("episode", "tv:77:s2:e3")):
            with self.subTest(kind=kind):
                self.assertFalse(self.cache.retry_due(scope, kind, url, now=1899))
                self.assertTrue(self.cache.retry_due(scope, kind, url, now=1900))
                self.assertTrue(self.cache.retry_due(scope, kind, url, now=1901))
                self.assertTrue(self.cache.retry_due(scope + (":e4" if kind == "poster" else "0"), kind, url, now=1001))
                self.assertTrue(self.cache.retry_due(scope, kind, url.replace("cooldown", "different"), now=1001))
                self.assertFalse(self.cache.retry_due(scope, kind, "https://example.com/a.jpg", now=1001))
        self.assertTrue(self.cache.retry_due("tv:77:s2", "backdrop", url, now=1001))

    def test_external_queue_ticket_is_invalidated_only_for_cleared_kind(self):
        url = "https://image.tmdb.org/t/p/w780/deferred.jpg"
        old = self.cache.generation("episode")
        poster = self.cache.generation("poster")
        self.cache.clear("episode")
        self.assertEqual(self.cache.generation("poster"), poster)
        self.assertNotEqual(self.cache.generation("episode"), old)
        self.assertIsNone(self.cache.put("tv:77:s2:e1", "episode", url, generation=old))
        self.assertEqual(self.http.urls, [])
        self.assertIsNotNone(self.cache.put("tv:77:s2:e1", "episode", url, generation=self.cache.generation("episode")))

    def test_retry_due_tracks_failed_new_source_while_retaining_old_bytes_after_restart(self):
        old_url = "https://image.tmdb.org/t/p/w780/old-still.jpg"
        new_url = "https://image.tmdb.org/t/p/w780/new-still.jpg"
        previous = self.cache.put("tv:77:s2:e1", "episode", old_url)
        with mock.patch.object(self.http, "open", side_effect=ProviderError("UPSTREAM_UNAVAILABLE", "fixture failure")), \
             mock.patch("mikan115.artwork_cache.time.time", return_value=1000):
            with self.assertRaises(ProviderError):
                self.cache.put("tv:77:s2:e1", "episode", new_url)
        self.cache.close()
        self.cache = ArtworkCache(self.store, http=self.http, max_bytes=100)
        retained = self.cache.get("tv:77:s2:e1", "episode")
        self.assertEqual((retained["source_url"], retained["sha256"]), (old_url, previous["sha256"]))
        self.assertFalse(self.cache.retry_due("tv:77:s2:e1", "episode", new_url, now=1001))
        self.assertTrue(self.cache.retry_due("tv:77:s2:e1", "episode", old_url, now=1001))
        self.assertTrue(self.cache.retry_due("tv:77:s2:e1", "episode", new_url, now=1900))
        self.cache.put("tv:77:s2:e1", "episode", new_url)
        self.assertTrue(self.cache.retry_due("tv:77:s2:e1", "episode", new_url, now=1001))

    def test_upgrade_preserves_review_and_existing_retry_metadata(self):
        url = "https://image.tmdb.org/t/p/w500/upgrade.jpg"
        self.cache.put("tv:77:s2", "poster", url, verified_textless=True)
        with mock.patch("mikan115.artwork_cache.time.time", return_value=1000):
            self.cache._failure("episode:tv:77:s2:e1", "episode", url, "UPSTREAM_UNAVAILABLE")
        self.cache.close()
        with self.store.transaction() as connection:
            connection.execute("DROP TABLE artwork_approved")
            connection.execute("DROP TABLE artwork_retries")
        self.cache = ArtworkCache(self.store, http=self.http, max_bytes=100)
        self.assertFalse(self.cache.retry_due("tv:77:s2:e1", "episode", url, now=1001))
        self.cache.clear("poster")
        with mock.patch.object(self.cache._workers, "submit") as submit:
            self.assertIsNone(self.cache.get("tv:77:s2", "poster"))
            submit.assert_called_once()
            job = submit.call_args.args
        job[0](*job[1:])
        self.assertEqual(self.cache.get("tv:77:s2", "poster")["source_url"], url)

    def test_queued_rewarm_cannot_replace_a_newer_approved_selection(self):
        old_url = "https://image.tmdb.org/t/p/w500/old-approved.jpg"
        new_url = "https://image.tmdb.org/t/p/w500/new-approved.jpg"
        self.cache.put("tv:77:s2", "poster", old_url, verified_textless=True)
        self.cache.clear("poster")
        with mock.patch.object(self.cache._workers, "submit") as submit:
            self.assertIsNone(self.cache.get("tv:77:s2", "poster"))
            old_job = submit.call_args.args
        self.cache.put("tv:77:s2", "poster", new_url, verified_textless=True)
        old_job[0](*old_job[1:])
        self.assertEqual(self.http.urls, [old_url, new_url])
        self.assertEqual(self.cache.get("tv:77:s2", "poster")["source_url"], new_url)


if __name__ == "__main__": unittest.main()
