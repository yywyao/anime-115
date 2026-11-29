import json
import tempfile
import time
import unittest
from pathlib import Path

from mikan115.feed_sources import FeedSource
from mikan115.following import RSS
from mikan115.store import Store


class DummyConfig:
    mikan_url = 'https://mikan.example'
    rss_interval = 600


class DummyCatalog:
    def tmdb_scope(self, work):
        return None

    def work(self, ident):
        return {'id': str(ident), 'mikan_id': str(ident), 'title': 'Test Work'}


class DummyWorkflow:
    inventory = None


class AggregateFollowing(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.temp.name))
        with self.store.transaction() as db:
            db.execute("INSERT INTO users(username,password_hash,is_admin,created_at) VALUES('admin','x',1,?)", (time.time(),))
        self.user = self.store.one("SELECT * FROM users WHERE username='admin'")
        self.rss = RSS(self.store, DummyConfig(), DummyCatalog(), DummyWorkflow())
        source = FeedSource('mikan', DummyConfig.mikan_url + '/RSS/MyBangumi?token=token', 'personal')
        self.rss.feeds.normalize = lambda raw: source
        self.rss.feeds.entries = lambda _source: [
            {'key': 'item-a', 'title': '[Group] Work - 01 [1080p]', 'bangumi_id': '',
             'episode_path': '/Home/Episode/a', 'release': {'group_id': '7', 'group': 'Group', 'episodes': [1]}},
            {'key': 'item-b', 'title': '[Group] Unknown - 01', 'bangumi_id': '',
             'episode_path': '', 'release': {'group_id': '7', 'group': 'Group', 'episodes': [1]}},
        ]
        self.rss.identify = lambda item: {**item, 'bangumi_id': '236' if item['key'] == 'item-a' else '', 'release': dict(item['release'])}

    def tearDown(self):
        self.temp.cleanup()

    def test_preview_persists_confirmable_and_unknown_candidates(self):
        created = self.rss.aggregate_create(self.user, {'rss_url': DummyConfig.mikan_url + '/RSS/MyBangumi?token=token'})
        result = self.rss.aggregate_discover(self.user, created['id'])
        self.assertEqual(len(result['candidates']), 2)
        rows = self.rss.aggregate_candidates(self.user, created['id'])
        self.assertEqual({row['status'] for row in rows}, {'pending', 'review'})
        self.assertEqual(self.store.all('SELECT * FROM subscriptions'), [])

    def test_disabled_candidate_is_not_recreated_and_source_key_is_stable(self):
        first = self.rss.aggregate_create(self.user, {'rss_url': DummyConfig.mikan_url + '/RSS/MyBangumi?token=token'})
        second = self.rss.aggregate_create(self.user, {'rss_url': DummyConfig.mikan_url + '/RSS/MyBangumi?token=token'})
        self.assertTrue(second['existing'])
        self.rss.aggregate_discover(self.user, first['id'])
        with self.store.transaction() as db:
            db.execute('INSERT INTO aggregate_blocks VALUES(?,?,?,?,?)',(self.user['id'],first['id'],'mikan:236','7',time.time()))
        self.rss.aggregate_discover(self.user, first['id'])
        self.assertEqual(self.store.one('SELECT status FROM aggregate_candidates WHERE aggregate_id=? AND scope_key=?', (first['id'], 'mikan:236'))['status'], 'blocked')


if __name__ == '__main__':
    unittest.main()
