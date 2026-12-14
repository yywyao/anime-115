"""Clock-controlled scheduled increments; synthetic local data only."""
import datetime
import itertools
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from mikan115.catalog import Catalog
from mikan115.catalog_background import (DAILY_LEASE, DAILY_PROGRESS, catalog_daily_schedule,
    daily_slot, metadata_source_status, run_daily_increment)
from mikan115.config import Config
from mikan115.errors import AppError, ProviderError
from mikan115.store import Store


def stamp(value): return datetime.datetime.fromisoformat(value).timestamp()


class LocalHTTP:
    def __init__(self): self.calls = 0
    def json(self, *args, **kwargs):
        self.calls += 1
        return {'ok': True}


class DailyCatalogue(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.config = Config(root=root, data=root/'data', catalog_auto_update=True)
        self.store = Store(self.config.data)
        self.now = stamp('2026-12-07T02:59:59+08:00')
        self.http = LocalHTTP()
        self.catalog = Catalog(self.store, self.config, self.http, clock=lambda: self.now)
        self.catalog.metadata.http = self.http
    def tearDown(self):
        self.catalog.close()
        self.temp.cleanup()
    def tick(self, jobs=None): return run_daily_increment(self.catalog, jobs or {})
    def finish(self):
        with patch('mikan115.catalog_background.DAILY_BATCH_LIMIT', 1): return self.tick()

    def test_time_validation_persists_and_exact_threshold_month_rollover(self):
        self.assertEqual(catalog_daily_schedule(self.store)['time'], '03:00')
        for value in ({}, {'time':'3:00'}, {'time':'24:00'}, {'time':'03:60'}, {'time':3}, {'time':'03:00','extra':1}):
            with self.assertRaises(AppError): catalog_daily_schedule(self.store, value)
        catalog_daily_schedule(self.store, {'time':'04:15'})
        self.assertEqual(catalog_daily_schedule(Store(self.config.data))['time'], '04:15')
        schedule = {'time':'03:00'}
        self.assertEqual(daily_slot(self.now, schedule)[0], '2026-12-06')
        self.assertEqual(daily_slot(self.now+1, schedule)[0], '2026-12-07')
        self.assertEqual(daily_slot(stamp('2027-01-01T03:00:00+08:00'), schedule)[0], '2027-01-01')
        self.assertEqual(daily_slot(stamp('2027-01-01T02:59:59+08:00'), schedule)[0], '2026-12-31')

    def test_bootstrap_latest_missed_slot_only_and_restart_does_not_repeat_completed_slot(self):
        first = self.finish()
        self.assertEqual(first['slot'], '2026-12-06')
        self.assertEqual(first['state'], 'complete')
        self.catalog.close()
        self.catalog = Catalog(Store(self.config.data), self.config, self.http, clock=lambda: self.now)
        self.assertEqual(self.tick(), first)
        self.now = stamp('2026-12-15T05:00:00+08:00')
        latest = self.finish()
        self.assertEqual(latest['slot'], '2026-12-15')
        self.assertEqual(latest['batches'], 1)
        self.assertEqual(self.finish(), latest)

    def test_partial_restart_keeps_spent_budget_and_coalesces_missed_days(self):
        first = self.tick({'bangumi':(lambda:self.catalog.public_overview.http.json('GET','synthetic'),)})
        self.assertEqual(first['sources']['bangumi']['requests'], 1)
        self.catalog.close()
        self.now = stamp('2027-01-03T05:00:00+08:00')
        self.catalog = Catalog(Store(self.config.data), self.config, self.http, clock=lambda:self.now)
        second = self.tick({'bangumi':(lambda:self.catalog.public_overview.http.json('GET','synthetic'),)})
        self.assertEqual(second['slot'], '2027-01-03')
        self.assertEqual(second['batches'], 2)
        self.assertEqual(second['sources']['bangumi']['requests'], 2)
        self.assertEqual(second['sources']['tmdb']['reason'], 'no_key')

    def test_actual_per_source_requests_are_capped_before_send_and_page_requests_are_independent(self):
        def many():
            for _ in range(5): self.catalog.public_overview.http.json('GET','synthetic')
        with patch('mikan115.catalog_background.DAILY_BUDGETS', {'bangumi':2,'tmdb':1}), \
             patch('mikan115.catalog_background.time.monotonic', side_effect=itertools.count(10, 2)):
            state = self.tick({'bangumi':(many,)})
        self.assertEqual(self.http.calls, 2)
        self.assertEqual(state['sources']['bangumi']['requests'], 2)
        self.assertEqual(state['sources']['bangumi']['reason'], 'request_budget')
        self.assertEqual(state['state'], 'complete')
        self.catalog.public_overview.http.json('GET','synthetic-page')
        self.assertEqual(self.http.calls, 3)
        self.assertEqual(json.loads(self.store.setting(DAILY_PROGRESS))['sources']['bangumi']['requests'], 2)

    def test_single_instance_lease_prevents_overlapping_threads_then_releases(self):
        entered, release = threading.Event(), threading.Event()
        def hold():
            entered.set()
            release.wait(3)
        worker = threading.Thread(target=lambda:self.tick({'bangumi':(hold,)}))
        worker.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.tick()['state'], 'busy')
        finally:
            release.set()
            worker.join(3)
        self.assertIsNone(self.store.setting(DAILY_LEASE))
        self.assertEqual(self.tick()['batches'], 2)

    def test_backfill_resumes_after_daily_limit_and_skips_disabled_sources(self):
        self.now=stamp('2026-12-07T03:00:00+08:00')
        events=[]
        jobs={'bangumi':(lambda:events.append('discover'),),
              'tmdb':(lambda:self.fail('unexpected TMDB'),),
              'backfill':{'bangumi':(lambda:events.append('cover'),),
                          'tmdb':(lambda:events.append('no_key_request'),)}}
        with patch('mikan115.catalog_background.DAILY_BATCH_LIMIT', 1):
            first=self.tick(jobs)
        self.assertEqual(first['state'],'complete')
        self.assertEqual(first['sources']['tmdb']['reason'],'no_key')
        self.now+=179
        self.assertEqual(self.tick(jobs),first)
        self.now+=1
        self.assertEqual(self.tick(jobs)['backfill_batches'],1)
        self.assertEqual(events,['discover','cover'])
        self.now+=86400
        self.assertEqual(self.tick(jobs)['batches'],1)
        self.assertEqual(events,['discover','cover','discover'])

    def test_missing_poster_preserves_checkpoint_on_rate_limit(self):
        from mikan115.catalog_background import update_missing_cover, BANGUMI_COOLDOWN
        self.catalog.save_works([{'id':'public:bangumi:77','year':2026,'provider_ids':{'bangumi':'77'}}])
        error=ProviderError('UPSTREAM_HTTP_ERROR')
        error.provider_status=429
        error.retry_after='90'
        with patch.object(self.catalog.public_overview,'fetch',side_effect=error) as fetch:
            for _ in range(2):
                self.assertEqual(update_missing_cover(self.catalog)['artwork_result'],'rate_limited')
            fetch.assert_called_once()
        self.assertIsNone(self.store.setting('bangumi:cover-cursor:v1'))
        self.assertTrue(Store(self.config.data).cache_get(BANGUMI_COOLDOWN))

    def test_failure_keeps_cached_data_and_lease_expires_after_crash(self):
        self.store.cache_set('verified-local-record', {'episode':1,'date':'2026-12-07'}, 0)
        self.store.set_setting(DAILY_LEASE, json.dumps({'owner':'crashed','until':self.now+600}))
        self.assertEqual(self.tick()['state'], 'busy')
        self.now += 601
        def fail(): raise ProviderError()
        result = self.tick({'bangumi':(fail,)})
        self.assertEqual(result['sources']['bangumi']['reason'], 'temporary_failure')
        self.assertEqual(self.store.cache_get('verified-local-record', stale=True)['date'], '2026-12-07')
        status = metadata_source_status(self.store, self.config)
        self.assertEqual(status['anilist:incremental']['reason'], 'no_eligible_source')
        self.assertEqual(status['daily']['timezone'], 'Asia/Hong_Kong')


if __name__ == '__main__': unittest.main()
