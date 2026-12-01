import io
import hashlib
from pathlib import Path
import tempfile
import unittest

from mikan115.artwork_cache import ArtworkCache
from mikan115.errors import AppError, ProviderError
from mikan115.store import Store


class _Response:
    def __init__(self, body, mime="image/jpeg"):
        from email.message import Message
        self.headers = Message()
        self.headers["Content-Type"] = mime
        self._body = body

    def __enter__(self): return self
    def __exit__(self, *_): return False
    def read(self, limit=-1): return self._body[:limit]


class _HTTP:
    def __init__(self, body=b"\xff\xd8\xff" + b"a" * 20, mime="image/jpeg"):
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
        self.cache = ArtworkCache(self.store, http=self.http, budgets={"episode": 30}, max_bytes=100)

    def tearDown(self):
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
        self.assertEqual(first["mime_type"], "image/jpeg")
        self.assertTrue(first["path"].is_file())
        self.assertEqual(first["sha256"], hashlib.sha256(first["path"].read_bytes()).hexdigest())
        second = self.cache.get("tv:77:s2:e1", "episode")
        self.assertEqual(second["cache_key"], "episode:tv:77:s2:e1")
        self.assertEqual(self.cache.stats()["episode"]["items"], 1)
        self.cache.put("tv:77:s2:e2", "episode", url, verified_textless=True)
        self.assertLessEqual(sum(item["bytes"] for item in self.cache.stats().values()), 30)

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


if __name__ == "__main__": unittest.main()
