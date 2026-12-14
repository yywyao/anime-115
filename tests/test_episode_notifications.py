"""Episode notices use temporary state and a fake sender; no external services."""
import json
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from mikan115 import releases
from mikan115.following import RSS
from mikan115.library import Library
from mikan115.notifications import Notifications
from mikan115.store import Store
from tests.test_library import Catalog, Workflow


class EpisodeNotificationTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store=Store(Path(self.temp.name)/'state')
        self.sender=Mock(return_value=True)
        self.notices=Notifications(self.store,sender=self.sender)
        self.notices.configure({'channel':'inbox','enabled':True,'events':['following_episode','local_ready']})
        self.rss=RSS.__new__(RSS)
        self.rss.store=self.store
        self.rss.inventory=SimpleNamespace(context=lambda *a,**kw: {
            'scope_key':'tmdb:tv:77:s2','season':2,'mikan_id':'236','work':{'id':'fixture'}})
        self.rss.catalog=SimpleNamespace(browse_subject=lambda _: '101',tmdb_scope=lambda _:('tv','77',2,None))
        self.sub={'id':'fixture-sub','user_id':7,'work_id':'fixture','bangumi_id':'236',
                  'scope_key':'tmdb:tv:77:s2','title':'测试动漫','rules_json':json.dumps(releases.rules({'season':2}))}

    def items(self):return self.notices.inbox()['items']

    def release(self,episode,group='7',provider='mikan',season=2):
        return {'key':f'{provider}-{group}-{season}-{episode}', 'bangumi_id':'236',
                'provider':provider,'garden_subject_id':'101',
                'release':releases.parse(f'[Fixture] Test S{season:02}E{episode:02} [1080p]',group)}

    def observe(self,item,baseline=False):
        with self.store.transaction() as db:
            self.rss.episode_notice(db,self.sub,item,baseline=baseline)

    def test_baseline_cross_group_cross_source_and_restart_never_replay(self):
        self.observe(self.release(1),baseline=True)
        self.observe(self.release(1,'8'))
        self.observe(self.release(2))
        self.observe(self.release(2,'8','garden'))
        self.assertEqual(len(self.items()),1)
        self.assertEqual(self.items()[0]['message'],'追番有新集\n测试动漫 · 第 2 季 · 第 2 集')
        # Delivery history expires, but episode receipts survive a restart.
        with self.store.transaction() as db:db.execute('DELETE FROM notification_events')
        self.rss.store=Store(self.store.data)
        self.observe(self.release(1,'9','garden'))
        self.observe(self.release(2,'9'))
        self.assertEqual(self.items(),[])
        self.observe(self.release(3))
        self.assertEqual(len(self.items()),1)

    def test_unconfirmed_or_cross_season_identity_is_silent(self):
        for item in [self.release(1,season=3),{**self.release(1),'bangumi_id':'999'},
                     {**self.release(1,'7','garden'),'garden_subject_id':'999'},
                     {**self.release(1),'binding_error':'作品或季度不匹配'}]:
            self.observe(item)
        self.assertEqual(self.items(),[])
        self.observe(self.release(1))
        self.assertEqual(len(self.items()),1)

    def test_existing_numbering_review_prevents_notification(self):
        with patch('mikan115.following.evaluate_numbering',return_value={'state':'review','reason':'分割季度需核对'}):
            self.observe(self.release(1))
        self.assertEqual(self.items(),[])

    def test_independent_switches_and_mock_telegram_delivery(self):
        self.notices.configure({'channel':'inbox','enabled':True,'events':['local_ready']})
        self.observe(self.release(1))
        self.assertEqual(self.items(),[])
        self.notices.configure({'channel':'telegram','enabled':True,'events':['following_episode'],
                                'secret':'123456789:fixture_token_for_offline_test','chat_id':'-1001234567890'})
        self.observe(self.release(1,'8'))
        self.observe(self.release(2))
        self.notices.tick(time.time()+1)
        self.sender.assert_called_once()
        payload=self.sender.call_args.args[1]
        self.assertEqual(payload['_message'],'追番有新集\n测试动漫 · 第 2 季 · 第 2 集')
        self.assertNotIn(str(self.temp.name),json.dumps(payload))

    def test_poll_baselines_unknown_and_historical_dates_but_not_future_episode(self):
        stamp=time.time()-10
        with self.store.transaction() as db:
            db.execute('INSERT INTO users(id,username,password_hash,created_at) VALUES(7,?,?,?)',('fixture','disabled',stamp))
            db.execute('''INSERT INTO subscriptions(id,user_id,work_id,bangumi_id,title,rules_json,scope_key,accept_after,subgroup_id)
                          VALUES(?,?,?,?,?,?,?,?,?)''', tuple(self.sub[k] for k in ('id','user_id','work_id','bangumi_id','title','rules_json','scope_key'))+(stamp,'0'))
        self.rss.lock=threading.RLock()
        self.rss.settings=lambda: {'paused':False}
        self.rss.automation=SimpleNamespace(active=lambda _:True,options_for=lambda _:None)
        self.rss.set_collection_progress=lambda *a:None
        self.rss.maintain_season=lambda *a:True
        entries=[{**self.release(1,'8'),'legacy_key':'variant','published_at':stamp+1},
                 {**self.release(1),'legacy_key':'old','published_at':stamp-100},
                 {**self.release(2),'legacy_key':'unknown','published_at':None},
                 {**self.release(3),'legacy_key':'new','published_at':stamp+1}]
        self.rss.read=lambda _:entries
        self.rss.poll(self.sub)
        self.rss.poll(self.sub)
        self.assertEqual([item['message'] for item in self.items()],['追番有新集\n测试动漫 · 第 2 季 · 第 3 集'])

    def test_new_group_of_known_historical_episode_is_a_baseline(self):
        self.rss.inventory.context=lambda *a,**kw: {
            'scope_key':'tmdb:tv:77:s2','season':2,'mikan_id':'236','work':{'episodes':[
                {'season_number':2,'episode_number':1,'air_date':'2020-01-01'}]}}
        with self.store.transaction() as db:
            self.rss.episode_notice(db,self.sub,self.release(1),started_at=time.time())
        self.assertEqual(self.items(),[])

    def test_uncertain_rss_hook_keeps_source_reference_and_original_item(self):
        self.rss.pending_imports=SimpleNamespace(ingest_rss=Mock(return_value='pending-fixture'))
        item=self.release(1)
        reference={'subscription_id':self.sub['id'],'item_key':item['key']}
        self.rss.pending_candidate({'id':7},item,'季度不符',reference,destination='vps')
        self.rss.pending_imports.ingest_rss.assert_called_once_with(
            {'id':7},item,'季度不符',destination='vps',source_reference=reference)

    def library(self):
        with self.store.transaction() as db:
            db.execute('''INSERT INTO transfers(id,account_uid,infohash,magnet,title,state,created_at,updated_at)
                          VALUES('transfer-1','7',?,'fixture','测试动漫','FILES_READY',0,0)''',('a'*40,))
            db.execute('INSERT INTO transfer_naming(transfer_id,metadata,auto_rename,status,updated_at) VALUES(?,?,?,?,0)',
                       ('transfer-1',json.dumps({'bangumi_id':'236','naming_identity':{'name':'测试动漫'}}),0,'PENDING'))
        workflow=Workflow([{'id':'f1','name':'Test.S01E01.mkv','size':3}],{'f1':b'one'})
        library=Library(self.store,workflow,catalog=Catalog())
        ident=library.enqueue({'id':7,'is_admin':False},'transfer-1',{'file_ids':['f1']})['task_id']
        return library,ident

    def test_local_notice_requires_verified_readable_media_not_complete_label(self):
        library,ident=self.library()
        self.assertEqual(self.items(),[])
        library._finish(ident,'COMPLETE')
        self.assertEqual(self.items(),[])
        with self.store.transaction() as db:db.execute("UPDATE library_tasks SET status='QUEUED' WHERE id=?",(ident,))
        self.assertEqual(library.run(ident)['status'],'complete')
        self.assertEqual([item['message'] for item in self.items()],['本地入库完成\n测试动漫 · 第 1 季 · 第 1 集'])
        library._finish(ident,'COMPLETE')
        self.assertEqual(len(self.items()),1)
        with self.store.transaction() as db:
            db.execute('DELETE FROM notification_episode_seen')
            db.execute('DELETE FROM notification_events')
        path=Path(self.store.one('SELECT target_path FROM library_items')['target_path'])
        original=path.read_bytes()
        with patch('builtins.open',side_effect=PermissionError('fixture')):
            library._finish(ident,'COMPLETE')
        self.assertEqual(self.items(),[])
        path.unlink();path.write_bytes(original)
        library._finish(ident,'COMPLETE')
        self.assertEqual(self.items(),[])

    def test_strm_cloud_events_do_not_trigger_physical_notice(self):
        from mikan115.notifications import emit
        for event in ('strm_ready','cloud_ready','vps_ready'):
            emit(self.store,event,'fixture')
        self.assertEqual(self.items(),[])


if __name__=='__main__':unittest.main()
