import copy
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from mikan115.catalog_sync import PublicFeeds, update_cross_references
from mikan115.public_episode_index import episode_mappings, install_episode_index, rollback_episode_index
from mikan115.store import Store


def payload(targets=None, subject=22, episode=101):
    return {'schemaVersion':1,'episodes':[{'bangumiId':subject,'bangumiEpisodeId':episode,
        'targets':targets if targets is not None else [{'type':'tv','id':33,'season':2,'episode':7}]}]}


def manifest(data, commit='a', verified=True):
    return {'schemaVersion':1,'sourceCommit':commit*40,'sourceDirty':False,'onlineVerified':verified,
        'generatedAt':'2026-11-30T00:00:00Z','counts':{'episodes':len(data['episodes'])},
        'files':{'episodes.json':{'sha256':hashlib.sha256(json.dumps(data).encode()).hexdigest()}}}


class EpisodeIndexTest(unittest.TestCase):
    def setUp(self):
        temporary=tempfile.TemporaryDirectory();self.addCleanup(temporary.cleanup)
        self.root=Path(temporary.name);self.store=Store(self.root/'state')

    def test_exact_subject_and_episode_lookup_preserves_provenance(self):
        data=payload();release=manifest(data)
        install_episode_index(self.store,data,release)
        result=episode_mappings(self.store,'22',[101])
        self.assertEqual(result['source_commit'],'a'*40)
        self.assertEqual(result['episodes_sha256'],release['files']['episodes.json']['sha256'])
        self.assertEqual(result['episodes'][0]['targets'][0]['season'],2)
        self.assertEqual(result['episodes'][0]['status'],'verified')
        self.assertEqual(episode_mappings(self.store,'23',[101])['episodes'],[])
        self.assertEqual(episode_mappings(self.store,'22',[102])['episodes'],[])

    def test_offline_release_never_confirms_single_target(self):
        data=payload();install_episode_index(self.store,data,manifest(data,verified=False))
        row=episode_mappings(self.store,'22')['episodes'][0]
        self.assertEqual(row['status'],'unverified');self.assertFalse(row['verified'])
        self.assertEqual(row['targets'],data['episodes'][0]['targets'])

    def test_ordered_multiple_targets_and_explicit_exclusions_are_not_single(self):
        targets=[{'type':'tv','id':33,'season':2,'episode':8},{'type':'tv','id':33,'season':2,'episode':7}]
        data=payload(targets);data['episodes'].extend(payload([],22,102)['episodes'])
        install_episode_index(self.store,data,manifest(data))
        rows=episode_mappings(self.store,'22')['episodes']
        self.assertEqual(rows[0]['targets'],targets);self.assertEqual(rows[0]['status'],'multiple_targets')
        self.assertEqual(rows[1]['status'],'excluded');self.assertEqual(rows[1]['targets'],[])

    def test_movie_target_preserved_without_fabricating_episode_numbers(self):
        data=payload([{'type':'movie','id':33}]);install_episode_index(self.store,data,manifest(data))
        self.assertEqual(episode_mappings(self.store,'22')['episodes'][0]['targets'],[{'type':'movie','id':33}])

    def test_failed_late_row_rolls_back_and_preserves_active_data(self):
        old=payload();install_episode_index(self.store,old,manifest(old))
        malformed=payload();malformed['episodes'].extend(payload([{'type':'tv','id':99}],23,102)['episodes'])
        with self.assertRaises(ValueError):install_episode_index(self.store,malformed,manifest(malformed,'b'))
        self.assertEqual(episode_mappings(self.store,'22')['source_commit'],'a'*40)
        self.assertEqual(self.store.one('SELECT COUNT(*) n FROM public_episode_releases')['n'],1)

    def test_duplicate_episode_and_conflicting_target_ownership_are_rejected(self):
        for conflict in [payload(subject=23,episode=101),payload(subject=23,episode=102)]:
            data=payload();data['episodes'].extend(conflict['episodes'])
            with self.subTest(conflict=conflict),self.assertRaises(ValueError):
                install_episode_index(self.store,data,manifest(data))
        self.assertEqual(episode_mappings(self.store,'22'),{})

    def test_invalid_ids_ranges_and_dirty_release_fail_closed(self):
        for targets in [[{'type':'tv','id':33,'season':2,'episode':0}],
                        [{'type':'tv','id':33,'season':True,'episode':1}],
                        [{'type':'tv','id':33,'season':2,'episode':1,'episodeEnd':3}],
                        [{'type':'movie','id':'33'}]]:
            data=payload(targets)
            with self.subTest(targets=targets),self.assertRaises(ValueError):
                install_episode_index(self.store,data,manifest(data))
        data=payload();release=manifest(data);release['sourceDirty']=True
        with self.assertRaises(ValueError):install_episode_index(self.store,data,release)

    def test_same_commit_is_cached_and_cannot_change_release_identity(self):
        data=payload();release=manifest(data)
        self.assertTrue(install_episode_index(self.store,data,release)['changed'])
        self.assertFalse(install_episode_index(self.store,data,release)['changed'])
        release=copy.deepcopy(release);release['files']['episodes.json']['sha256']='f'*64
        with self.assertRaises(ValueError):install_episode_index(self.store,data,release)

    def test_retains_one_previous_version_and_explicit_rollback(self):
        for number,commit in enumerate('abc'):
            data=payload(episode=101+number);install_episode_index(self.store,data,manifest(data,commit))
        self.assertEqual(self.store.one('SELECT COUNT(*) n FROM public_episode_releases')['n'],2)
        self.assertTrue(rollback_episode_index(self.store))
        self.assertEqual(episode_mappings(self.store,'22')['source_commit'],'b'*40)
        self.assertEqual(episode_mappings(self.store,'22')['episodes'][0]['bangumi_episode_id'],'102')

    def test_new_release_removes_deleted_public_rows_without_touching_manual_data(self):
        with self.store.transaction() as db:
            db.execute("INSERT INTO catalog_metadata_overrides(work_id,payload,updated_at) VALUES('manual','{}',0)")
        data=payload();install_episode_index(self.store,data,manifest(data))
        changed=payload(subject=23,episode=102);install_episode_index(self.store,changed,manifest(changed,'b'))
        self.assertEqual(episode_mappings(self.store,'22')['episodes'],[])
        self.assertEqual(self.store.one("SELECT payload FROM catalog_metadata_overrides WHERE work_id='manual'")['payload'],'{}')

    def test_import_queries_use_subject_episode_primary_key(self):
        data=payload();install_episode_index(self.store,data,manifest(data))
        plan=self.store.all('EXPLAIN QUERY PLAN SELECT targets_json FROM public_episode_targets WHERE source_commit=? AND bangumi_id=? AND bangumi_episode_id=?',('a'*40,'22','101'))
        self.assertIn('INDEX',str(plan));self.assertNotIn('SCAN public_episode_targets',str(plan))

    def test_feed_load_pins_episodes_to_manifest_commit_and_checksum(self):
        feed=PublicFeeds(self.root/'feeds');data=payload();release=manifest(data)
        with patch.object(feed,'get',return_value=data) as get:
            self.assertEqual(feed.load_episodes(release),data)
            args=get.call_args.args
            self.assertIn('/data-'+('a'*40)+'/episodes.json',args[1])
            self.assertEqual(args[2],release['files']['episodes.json']['sha256'])

    def test_checksum_verified_local_asset_is_reused_without_network(self):
        feed=PublicFeeds(self.root/'feeds');raw=json.dumps(payload()).encode()
        (feed.folder/'mapping-episodes.json').write_bytes(raw)
        with patch('urllib.request.build_opener') as opener:
            self.assertEqual(feed.get('mapping-episodes.json','https://github.com/unneeded',hashlib.sha256(raw).hexdigest()),payload())
            opener.assert_not_called()

    def test_checksum_failure_does_not_replace_cached_asset_or_active_index(self):
        data=payload();install_episode_index(self.store,data,manifest(data))
        feed=PublicFeeds(self.root/'feeds');path=feed.folder/'mapping-episodes.json';path.write_bytes(b'old-cache')
        response=Mock();response.read.return_value=b'wrong-public-content'
        opener=Mock();opener.open.return_value.__enter__=Mock(return_value=response)
        opener.open.return_value.__exit__=Mock(return_value=False)
        with patch('urllib.request.build_opener',return_value=opener),self.assertRaises(ValueError):
            feed.get(path.name,'https://github.com/open-ani/bangumi-tmdb/releases/download/data-'+('b'*40)+'/episodes.json','f'*64)
        self.assertEqual(path.read_bytes(),b'old-cache')
        self.assertEqual(episode_mappings(self.store,'22')['source_commit'],'a'*40)

    def test_cross_reference_update_installs_companion_index(self):
        catalog=Mock();catalog.store=self.store;catalog.all_works.return_value=[]
        data=payload();feed=Mock();feed.load.return_value=({'items':[]},[],{'subjects':[]},manifest(data))
        feed.load_episodes.return_value=data
        stats=update_cross_references(catalog,feed)
        self.assertEqual(stats['episode_index']['count'],1)
        self.assertEqual(episode_mappings(self.store,'22')['episodes'][0]['status'],'verified')


if __name__=='__main__':unittest.main()
