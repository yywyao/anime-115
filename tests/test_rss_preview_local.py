import hashlib
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock
import zlib

from mikan115.batch import Batch
from mikan115.errors import ProviderError
from mikan115.feed_sources import FeedSources
from mikan115.resource_finder import ResourceFinder
from mikan115.store import Store
from mikan115 import rss_preview_local as rss


def xml(*entries):
    items=[]
    for reference,title,btih in entries:
        items.append(f'''<item><title>{title}</title>
            <link>https://mikanani.me/Home/Episode/{reference}</link>
            <enclosure url="https://mikanani.me/Download/{reference}.torrent" length="1234" />
            {f'<infoHash>{btih}</infoHash>' if btih else ''}</item>''')
    return ('<rss><channel>'+''.join(items)+'</channel></rss>').encode()


class RSSPreviewTest(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.store=Store(Path(temporary.name));self.catalog=Mock();self.http=Mock();self.batch=Mock()
        self.catalog.config=SimpleNamespace(mikan_url='https://mikanani.me')
        self.work={'id':'work','mikan_id':'42','provider_ids':{'bangumi':'77'},'year':2026,'release_season':'秋'}
        self.catalog.local_work.return_value=self.work
        self.catalog.browse_subject.return_value='77'
        self.catalog.tmdb_scope.return_value=('tv','99',1,None)
        self.catalog.all_works.return_value=[self.work]
        self.catalog.current.return_value={'year':2026,'season':'秋'}
        self.catalog.fetch.return_value=xml(('a'*40,'[组] 动画 S01E01',None))
        self.catalog.mikan_resource_snapshot.return_value=([],[],'fresh')
        self.batch.candidates_from_groups.side_effect=Batch.candidates_from_groups
        self.finder=ResourceFinder(self.store,self.catalog,self.batch,self.http)
        self.finder.preview_cache.interval=0;self.addCleanup(self.finder.close)

    def drain(self):
        for _ in range(12):
            with self.finder._state_lock:pending=[f for _,f in self.finder._inflight.values()]
            if not pending:return
            for future in pending:future.result(timeout=3)
        self.fail('pending preview reads')

    def episode(self,number=1):
        return self.finder.search('work',None,'mikan',1,'',episode=number,season=1)

    def settled_episode(self):
        for _ in range(8):
            result=self.episode()
            if result.get('preview_complete'):return result
            self.drain()
        self.fail('episode scan did not complete')

    def garden_feed(self,*items):
        xml='<rss xmlns:animegarden="https://animes.garden"><channel>'
        for subject,identity,title in items:
            xml+=f'<item><animegarden:subjectId>{subject}</animegarden:subjectId><title>{title}</title>'
            xml+=f'<enclosure url="magnet:?xt=urn:btih:{identity*40}" length="3000"/></item>'
        self.http.bytes.return_value=(xml+'</channel></rss>').encode()

    def test_garden_native_subject_episode_dedupe_and_no_side_effect(self):
        self.garden_feed(('77','a','[甲] 动画 S01E01'),('77','a','[重复] 动画 S01E01'),
                         ('88','b','[异作] 动画 S01E01'),('77','c','[乙] 动画 S02E01'),
                         ('77','d','[甲] 动画 01-12'))
        self.finder.reconcile_public_previews()
        self.assertEqual(self.finder.warm_public_previews(source='garden')['ready'],1)
        self.assertEqual(self.http.bytes.call_args.args[1],'https://api.animes.garden/feed.xml?subject=77')
        self.assertEqual(len(self.finder.search('work',None,'garden',1,'')['items']),3)
        hits=self.finder.search('work',None,'garden',1,'',episode=1,season=1)
        self.assertEqual([r['infohash'] for r in hits['items']],['a'*40])
        self.assertNotIn('magnet:',str(hits))
        self.http.bytes.assert_called_once()
        self.http.json.assert_not_called()
        self.assertFalse(self.store.one('SELECT 1 FROM transfers'))
        with self.finder.preview_cache._db() as db:
            due=db.execute("SELECT due FROM targets WHERE source='garden'").fetchone()[0]
        self.assertAlmostEqual(due,rss.load(self.finder,'garden:77')[1]+900,delta=2)

    def test_garden_native_new_group_restart_and_failure_retention(self):
        self.garden_feed(('77','e','[甲] 动画 S01E01'))
        self.finder.search('work',None,'garden',1,'')
        self.garden_feed(('77','f','[乙] 动画 S01E02'))
        self.finder.search('work',None,'garden',1,'',refresh=True)
        other=ResourceFinder(self.store,self.catalog,self.batch,self.http)
        self.addCleanup(other.close)
        self.assertEqual(len(other.search('work',None,'garden',1,'')['items']),2)
        self.assertEqual(other.search('work',None,'garden',1,'',episode=2,season=1)['items'][0]['infohash'],'f'*40)
        error=ProviderError();error.provider_status=429;error.retry_after='1800'
        self.http.bytes.side_effect=error
        failed=other.search('work',None,'garden',1,'',refresh=True)
        self.assertEqual(failed['preview_outcome'],'fetch_failed')
        self.assertEqual(len(failed['items']),2)
        self.assertGreater(other.preview_cache.retry_delay('garden'),1790)
        self.http.json.assert_not_called()

    def test_garden_empty_feed_uses_original_exact_search(self):
        self.garden_feed(('88','a','[组] 同名动画 S01E01'))
        self.http.json.return_value={'status':'OK','resources':[],'pagination':{'page':1,'complete':True}}
        result=self.finder.search('work',None,'garden',1,'')
        self.assertEqual(result['preview_outcome'],'empty')
        self.assertIn('subject=77',self.http.json.call_args.args[1])
        self.assertFalse(rss.load(self.finder,'garden:77')[0])

    def test_episode_rss_second_page_is_local_and_never_repeats_first_page(self):
        self.catalog.fetch.return_value=xml(*[(f'{i:040x}',f'[组{i}] 动画 S01E01',None) for i in range(31)])
        rss.warm(self.finder,self.work,'42')
        self.finder.preview_cache.set_paused(True)
        first=self.episode()
        second=self.finder.search('work',None,'mikan',2,'',episode=1,season=1)
        self.assertTrue(first['more'])
        self.assertFalse(second['more'])
        self.assertEqual(len({r['resourceHash'] for r in first['items']+second['items']}),31)
        self.catalog.fetch.assert_called_once()

    def test_url_reference_is_not_btih_and_only_whole_rss_is_fetched(self):
        result=self.finder.search('work',None,'mikan',1,'')
        row=result['items'][0]
        self.assertIsNone(row['infohash']);self.assertEqual(row['mikan_reference'],'a'*40)
        self.assertEqual(row['resourceHash'],hashlib.sha1(('mikan-ref:'+'a'*40).encode()).hexdigest())
        self.assertNotIn('torrentUrl',row);self.assertNotIn('magnetUrl',row)
        self.catalog.fetch.assert_called_once_with('/RSS/Bangumi?bangumiId=42',binary=True)
        self.catalog.mikan_detail.assert_not_called()

    def test_explicit_hash_cross_source_identity_and_no_title_based_dedupe(self):
        self.catalog.fetch.return_value=xml(('a'*40,'[组] 动画 S01E01','b'*40),('c'*40,'[组] 动画 S01E01',None))
        result=self.finder.search('work',None,'mikan',1,'')
        self.assertEqual(len(result['items']),2)
        self.assertEqual(result['items'][0]['infohash'],'b'*40)
        self.assertEqual(result['items'][0]['resourceHash'],'b'*40)

    def test_mikan_and_garden_same_btih_merge_in_public_and_episode_previews(self):
        identity='a'*40
        self.catalog.fetch.return_value=xml((identity,'[组] 动画 S01E01',identity))
        rss.warm(self.finder,self.work,'42')
        self.garden_feed(('77','a','[园] 动画 S01E01'))
        rss.warm_garden(self.finder,self.work,'77')

        public=self.finder.search('work',None,'all',1,'')
        episode=self.finder.search('work',None,'all',1,'',episode=1,season=1)
        for result in (public,episode):
            self.assertEqual(len(result['items']),1)
            self.assertEqual(result['items'][0]['infohash'],identity)
            self.assertEqual(result['items'][0]['sources'],['mikan','garden'])

    def test_unknown_group_never_guessed_and_ambiguous_names_stay_unbound(self):
        reader=FeedSources(self.catalog.config,self.catalog);feed=reader.search(self.work,'mikan')
        rows=rss.release_rows(self.finder,'42',feed,raw=self.catalog.fetch.return_value)
        self.assertEqual(rows[0]['resource']['subgroupId'],'')
        with self.store.transaction() as db:
            db.executemany('INSERT INTO work_groups VALUES(?,?,?,?)', [('42','10','组',1),('42','11','组',1)])
        rows=rss.release_rows(self.finder,'42',feed,raw=self.catalog.fetch.return_value)
        self.assertEqual(rows[0]['resource']['subgroupId'],'')
        unknown=reader.search(self.work,'mikan','12')
        with self.assertRaises(ProviderError):rss.release_rows(self.finder,'42',unknown,raw=self.catalog.fetch.return_value)

    def test_existing_index_schema_sanitized_and_shared_with_episode_after_restart(self):
        rss.warm(self.finder,self.work,'42');rows,stamp=rss.load(self.finder,'42')
        rows[0]['resource']['cookie']='private';rows[0]['resource']['torrentUrl']='private'
        with self.finder.preview_cache._db() as db:
            data=zlib.compress(json.dumps(rows).encode())
            db.execute('INSERT OR REPLACE INTO mikan_rss_index VALUES(?,?,?,?)',('42',stamp,data,len(data)))
        self.finder.close();self.finder=ResourceFinder(self.store,self.catalog,self.batch,self.http)
        self.finder.preview_cache.interval=0;self.addCleanup(self.finder.close)
        self.catalog.fetch.reset_mock()
        result=self.episode();self.assertTrue(result['items']);self.assertTrue(result['preview_rss'])
        self.drain();result=self.settled_episode()
        self.assertTrue(result['preview_complete']);self.assertNotIn('cookie',result['items'][0])
        self.catalog.fetch.assert_not_called()

    def test_new_episode_and_group_updates_preserve_old_history_and_invalidate_episode(self):
        self.assertTrue(self.settled_episode()['preview_complete'])
        with self.store.transaction() as db:db.execute('INSERT INTO work_groups VALUES(?,?,?,?)',('42','10','组',1))
        self.catalog.fetch.return_value=xml(('b'*40,'[组] 动画 S01E02',None),('a'*40,'[组] 动画 S01E01',None))
        rss.warm(self.finder,self.work,'42')
        rows,_=rss.load(self.finder,'42');self.assertEqual(len(rows),2)
        self.assertEqual({r['resource']['subgroupId'] for r in rows},{'10'})
        result=self.episode();self.assertFalse(result['preview_complete']);self.assertTrue(result['items'])
        self.drain();self.assertTrue(self.settled_episode()['preview_complete'])

    def test_rss_change_invalidates_completed_episode_even_without_old_index(self):
        target=self.finder.preview_cache.episode_target('mikan','42','work',['episode-v1',1,1,1,[]])
        self.finder.preview_cache.episode_progress(target,complete=True,outcome='ready')
        self.catalog.fetch.return_value=xml(('a'*40,'[组] 动画 S01E01',None))
        rss.warm(self.finder,self.work,'42')
        with self.finder.preview_cache._db() as db:
            row=db.execute("SELECT complete,last_outcome FROM episode_targets WHERE source='mikan' AND source_id='42'").fetchone()
        self.assertEqual(row['complete'],0)
        self.assertEqual(row['last_outcome'],'pending')

    def test_mikan_reference_gaining_btih_invalidates_completed_episode(self):
        self.catalog.fetch.return_value=xml(('a'*40,'[组] 动画 S01E01',None))
        rss.warm(self.finder,self.work,'42')
        target=self.finder.preview_cache.episode_target('mikan','42','work',['episode-v1',1,1,1,[]])
        self.finder.preview_cache.episode_progress(target,complete=True,outcome='ready')
        self.catalog.fetch.return_value=xml(('a'*40,'[组] 动画 S01E01','b'*40))
        rss.warm(self.finder,self.work,'42')
        with self.finder.preview_cache._db() as db:
            row=db.execute("SELECT complete,last_outcome FROM episode_targets WHERE source='mikan' AND source_id='42'").fetchone()
        self.assertEqual(row['complete'],0)
        self.assertEqual(row['last_outcome'],'pending')

    def test_empty_truncated_and_429_never_overwrite_old_success(self):
        rss.warm(self.finder,self.work,'42');old,_=rss.load(self.finder,'42')
        for raw in (b'<rss><channel></channel></rss>',b'<rss>truncated'):
            self.catalog.fetch.return_value=raw
            with self.assertRaises(ProviderError):rss.warm(self.finder,self.work,'42')
            self.assertEqual(rss.load(self.finder,'42')[0],old)
        error=ProviderError();error.provider_status=429;error.retry_after='3600'
        self.catalog.fetch.side_effect=error
        result=self.finder.search('work',None,'mikan',1,'',refresh=True)
        self.assertEqual(result['preview_outcome'],'fetch_failed')
        self.assertEqual(result['items'][0]['mikan_reference'],'a'*40)
        self.assertGreaterEqual(self.finder.preview_cache.retry_delay('mikan'),3598)
        self.assertEqual(rss.load(self.finder,'42')[0],old)

    def test_oversized_feed_preserves_old_snapshot(self):
        rss.warm(self.finder,self.work,'42');old,_=rss.load(self.finder,'42')
        self.catalog.fetch.return_value=xml(*[
            (f'{index:040x}',f'[组] 动画 S01E{index:04d}',None) for index in range(1001)])
        with self.assertRaises(ProviderError) as caught:rss.warm(self.finder,self.work,'42')
        self.assertEqual(caught.exception.code,'RSS_INCOMPLETE')
        self.assertEqual(rss.load(self.finder,'42')[0],old)

    def test_clean_enforces_hard_cap_at_chunk_boundaries(self):
        def rows(count):
            result=[]
            for index in range(count):
                reference=f'{index:040x}'
                identity=hashlib.sha1(('mikan-ref:'+reference).encode()).hexdigest()
                result.append({'title':f'[组] 动画 - {index:04d}','resource':{
                    'resourceHash':identity,'mikan_reference':reference,'provider':'mikan',
                    'sources':['mikan'],'infohash':None},'release':{}})
            return result

        for count in (511,512,513,525,526,1000):
            clean=rss._clean(self.finder,rows(count))
            self.assertEqual(len(clean),min(count,rss.CAP),count)
            self.assertEqual(clean[-1]['resource']['mikan_reference'],f'{min(count,rss.CAP)-1:040x}',count)

    def test_preview_acceptance_distinguishes_cache_hit_upstream_error_and_true_empty(self):
        # A fresh RSS snapshot is a cache hit: it is visibly cached and does not
        # repeat the whole-work RSS request.
        self.catalog.fetch.return_value=xml(('a'*40,'[组] 动画 S01E01',None))
        rss.warm(self.finder,self.work,'42')
        self.catalog.fetch.reset_mock()
        hit=self.finder.search('work',None,'mikan',1,'')
        self.assertEqual(hit['preview_outcome'],'ready')
        self.assertTrue(hit['preview_cached'])
        self.assertEqual(hit['items'][0]['mikan_reference'],'a'*40)
        self.catalog.fetch.assert_not_called()

        # A forced refresh that reaches an upstream error keeps the cached item
        # but reports the failure and the provider backoff separately.
        error=ProviderError();error.provider_status=429;error.retry_after='1200'
        self.catalog.fetch.side_effect=error
        failed=self.finder.search('work',None,'mikan',1,'',refresh=True)
        self.assertEqual(failed['preview_outcome'],'fetch_failed')
        self.assertEqual(failed['items'],hit['items'])
        self.assertEqual(failed['status'],{'mikan':'使用缓存'})
        self.assertGreaterEqual(self.finder.preview_cache.retry_delay('mikan'),1198)

        # A valid empty Garden feed falls back to the exact public search; only
        # a complete empty result is reported as an authoritative empty.
        self.garden_feed(('88','b','[异作] 动画 S01E01'))
        self.http.json.return_value={'status':'OK','resources':[],'pagination':{'page':1,'complete':True}}
        empty=self.finder.search('work',None,'garden',1,'')
        self.assertEqual(empty['preview_outcome'],'empty')
        self.assertEqual(empty['items'],[])
        self.assertFalse(empty['preview_cached'])
        self.assertEqual(empty['status'],{})

    def test_fresh_local_rss_hit_never_calls_failing_http_garden(self):
        self.garden_feed(('77','a','[园] 动画 S01E01'))
        rss.warm_garden(self.finder,self.work,'77')
        self.http.reset_mock()
        failure=ProviderError('GARDEN_UNAVAILABLE','资源暂不可用')
        self.http.bytes.side_effect=failure
        self.http.json.side_effect=failure

        result=self.finder.search('work',None,'garden',1,'')

        self.assertEqual(result['preview_outcome'],'ready')
        self.assertTrue(result['preview_cached'])
        self.assertEqual(result['items'][0]['infohash'],'a'*40)
        self.assertEqual(self.http.bytes.call_count,0)
        self.assertEqual(self.http.json.call_count,0)

    def test_fresh_local_rss_hit_never_calls_failing_upstream_mikan(self):
        self.catalog.fetch.return_value=xml(('a'*40,'[组] 动画 S01E01',None))
        rss.warm(self.finder,self.work,'42')
        self.catalog.fetch.reset_mock()
        self.http.reset_mock()
        failure=ProviderError('MIKAN_UNAVAILABLE','资源暂不可用')
        self.catalog.fetch.side_effect=failure
        self.http.bytes.side_effect=failure
        self.http.json.side_effect=failure

        result=self.finder.search('work',None,'mikan',1,'')

        self.assertEqual(result['preview_outcome'],'ready')
        self.assertTrue(result['preview_cached'])
        self.assertEqual(result['items'][0]['mikan_reference'],'a'*40)
        self.assertEqual(self.catalog.fetch.call_count,0)
        self.assertEqual(self.http.bytes.call_count,0)
        self.assertEqual(self.http.json.call_count,0)

    def test_failed_rss_refresh_returns_old_garden_snapshot(self):
        self.garden_feed(('77','a','[园] 动画 S01E01'))
        rss.warm_garden(self.finder,self.work,'77')
        old,old_stamp=rss.load(self.finder,'garden:77')
        self.http.reset_mock()
        self.http.bytes.side_effect=ProviderError('GARDEN_UNAVAILABLE','资源暂不可用')

        result=self.finder.search('work',None,'garden',1,'',refresh=True)

        self.assertEqual(result['preview_outcome'],'fetch_failed')
        self.assertTrue(result['preview_cached'])
        self.assertEqual(result['status'],{'garden':'使用缓存'})
        self.assertEqual(result['items'][0]['infohash'],'a'*40)
        self.assertEqual(self.http.bytes.call_count,1)
        current,current_stamp=rss.load(self.finder,'garden:77')
        self.assertEqual(current,old)
        self.assertEqual(current_stamp,old_stamp)
        self.assertGreater(self.finder.preview_cache.retry_delay('garden'),0)

    def test_failed_rss_refresh_returns_old_mikan_snapshot(self):
        self.catalog.fetch.return_value=xml(('a'*40,'[组] 动画 S01E01',None))
        rss.warm(self.finder,self.work,'42')
        old,old_stamp=rss.load(self.finder,'42')
        self.catalog.fetch.reset_mock()
        self.catalog.fetch.side_effect=ProviderError('MIKAN_UNAVAILABLE','资源暂不可用')

        result=self.finder.search('work',None,'mikan',1,'',refresh=True)

        self.assertEqual(result['preview_outcome'],'fetch_failed')
        self.assertTrue(result['preview_cached'])
        self.assertEqual(result['status'],{'mikan':'使用缓存'})
        self.assertEqual(result['items'][0]['mikan_reference'],'a'*40)
        self.assertEqual(self.catalog.fetch.call_count,1)
        current,current_stamp=rss.load(self.finder,'42')
        self.assertEqual(current,old)
        self.assertEqual(current_stamp,old_stamp)
        self.assertGreater(self.finder.preview_cache.retry_delay('mikan'),0)

    def test_priority_hot_new_next_then_recent_history_and_15_minute_refresh(self):
        works=[self.work,{**self.work,'id':'next','mikan_id':'43','year':2027,'release_season':'冬'},
               {**self.work,'id':'hot','mikan_id':'44','year':2000,'popularity':1000},
               {**self.work,'id':'recent','mikan_id':'45','year':2020},
               {**self.work,'id':'old','mikan_id':'46','year':1990}]
        self.catalog.all_works.return_value=works;self.finder.reconcile_public_previews()
        due=self.finder.preview_cache.due(source='mikan',limit=10)
        self.assertEqual([r['source_id'] for r in due],['44','43','42','45','46'])
        self.finder.warm_public_previews(source='mikan')
        # Worker warmed the hottest source, whole-work RSS, at most one request.
        self.catalog.fetch.assert_called_once()
        with self.finder.preview_cache._db() as db:
            row=db.execute("SELECT due FROM targets WHERE source='mikan' AND source_id='44'").fetchone()
        self.assertLessEqual(row['due']-self.finder.preview_cache.clock(),900)

    def test_single_episode_excludes_batches_cross_season_and_rss_absence_is_partial(self):
        self.catalog.fetch.return_value=xml(('a'*40,'[组] 动画 S01E01-E12',None),('b'*40,'[组] 动画 S02E01',None))
        rss.warm(self.finder,self.work,'42')
        self.assertIsNone(rss.visible(self.finder,'42',self.finder.episode_selection(self.work,1,1)))
        self.assertTrue(rss.visible(self.finder,'42')['preview_incomplete'])

    def test_rss_payload_uses_public_allowlist_and_reports_actual_compressed_bytes(self):
        rss.warm(self.finder,self.work,'42');rows,_=rss.load(self.finder,'42')
        rows[0]['resource'].update(cookie='PRIVATE_COOKIE',magnetUrl='PRIVATE_MAGNET',torrentUrl='PRIVATE_TORRENT')
        rows[0]['credential']='PRIVATE_CREDENTIAL'
        self.assertTrue(rss.save(self.finder,'42',rows))
        with self.finder.preview_cache._db() as db:
            row=db.execute('SELECT data,size FROM mikan_rss_index').fetchone()
        decoded=zlib.decompress(row['data'])
        self.assertNotIn(b'PRIVATE_',decoded)
        stats=self.finder.preview_cache.stats()
        self.assertEqual(stats['rss_compressed_bytes'],len(row['data']))
        self.assertLessEqual(stats['disk_bytes'],stats['budget_bytes'])

    def test_positive_rss_continues_bounded_history_without_losing_group_cursor(self):
        groups=[{'subgroupId':gid,'subgroupName':'组'+gid,'expandable':True,
                 'resources':[{'resourceHash':(str(index+3)*40),'title':'动画 S01E12'}]}
                for index,gid in enumerate(('10','11'))]
        def snapshot(bid,group,**kwargs):
            if not group:return groups,groups,'fresh'
            entry=next(g for g in groups if g['subgroupId']==group)
            older={**entry,'resources':[{'resourceHash':('b' if group=='10' else 'c')*40,'title':'动画 S01E01'}]}
            return [older],groups,'fresh'
        self.catalog.mikan_resource_snapshot.side_effect=snapshot
        result=self.settled_episode()
        self.assertEqual(len(result['items']),3)
        self.catalog.fetch.assert_called_once()
        self.assertEqual(self.catalog.mikan_resource_snapshot.call_count,3)


if __name__=='__main__':unittest.main()
