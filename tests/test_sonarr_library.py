import json
from pathlib import Path
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from mikan115.config import Config
from mikan115.errors import AppError, ProviderError
from mikan115.library import Library
from mikan115.library_paths import register_root
from mikan115.sonarr import Sonarr, sonarr_path
from mikan115.sonarr_library import ManagedSonarrLibrary
from mikan115.store import Store


class SonarrAPI:
    def __init__(self, root):
        self.root = root
        self.runtime_config = SimpleNamespace(sonarr_library_path='')
        self.calls = []
        self.series = []
        self.files = []
        self.episodes = [{
            'id': 15, 'tvdbId': 1101, 'seriesId': 4, 'episodeFileId': 0,
            'seasonNumber': 1, 'episodeNumber': 13, 'airDate': '2024-07-04',
        }, {
            'id': 16, 'tvdbId': 1102, 'seriesId': 4, 'episodeFileId': 0,
            'seasonNumber': 1, 'episodeNumber': 14, 'airDate': '2024-07-11',
        }]
        self.commands = []
        self.refreshing = False
        self.managed = True
        self.failed = False
        self.visible = True
        self.uncertain_create = False
        self.lock = threading.RLock()

    def config(self):
        return {'managed': self.managed}

    def enforce_scan_policy(self):
        pass

    def _local(self, path):
        mount = self.runtime_config.sonarr_library_path
        if not mount:
            return Path(path)
        return self.root.joinpath(*sonarr_path(path).relative_to(sonarr_path(mount)).parts)

    def _remote(self, path):
        mount = self.runtime_config.sonarr_library_path
        return str(sonarr_path(mount).joinpath(*path.relative_to(self.root).parts)) if mount else str(path)

    def make_series(self, path, **fields):
        return {'id': 4, 'tvdbId': 123, 'path': str(path), 'added': '2026-12-03T00:00:00Z',
                'monitored': False, 'monitorNewItems': 'none', 'seasons': [], 'qualityProfileId': 1, **fields}

    def finish(self):
        command = self.commands[-1]
        command['status'] = 'completed'
        for file in command['body']['files']:
            file_id = 11 + len(self.files)
            self.files.append({'id': file_id, 'seriesId': 4, 'path': file['path'],
                               'size': self._local(file['path']).stat().st_size})
            for episode in self.episodes:
                if episode['id'] in file['episodeIds']:
                    episode['episodeFileId'] = file_id

    def managed_call(self, method, path, body=None, query=None, *, series_path=None):
        self.calls.append((method, path, body, query))
        if self.failed:
            raise ProviderError('SONARR_UNAVAILABLE')
        if path == '/filesystem':
            parent = self._local(query['path'])
            if not self.visible or not parent.is_dir():
                return {'directories': [], 'files': []}
            return {'directories': [{'path': self._remote(child)} for child in parent.iterdir() if child.is_dir()],
                    'files': [{'path': self._remote(child), 'size': child.stat().st_size}
                              for child in parent.iterdir() if child.is_file()]}
        if path == '/series/lookup':
            return [{'tvdbId': 123, 'title': 'Exact Series', 'seasons': [{'seasonNumber': 1, 'monitored': True}]}]
        if path == '/series' and method == 'GET':
            return self.series
        if path == '/series' and method == 'POST':
            self.series = [self.make_series(**body)]
            if self.uncertain_create:
                raise ProviderError('SONARR_UNAVAILABLE', uncertain=True)
            return self.series[0]
        if path == '/series/4' and method == 'PUT':
            old = sonarr_path(self.series[0]['path'])
            new = sonarr_path(body['path'])
            self.series = [body]
            for file in self.files:
                file['path'] = str(new / sonarr_path(file['path']).relative_to(old))
            return body
        if path == '/qualityprofile':
            return [{'id': 2, 'name': 'HD-1080p'}, {'id': 1, 'name': 'Any'}]
        if path == '/command' and method == 'GET':
            if self.refreshing:
                return [{'name': 'RefreshSeries', 'status': 'started', 'body': {'seriesIds': [4]}}]
            return self.commands
        if path == '/command' and method == 'POST':
            command = {'name': 'ManualImport', 'id': 7 + len(self.commands), 'status': 'started', 'body': body}
            self.commands.append(command)
            return command
        if path.startswith('/command/'):
            return next(row for row in self.commands if row['id'] == int(path.split('/')[-1]))
        if path == '/episodefile':
            return self.files
        if path == '/episode':
            return self.episodes
        raise AssertionError((method, path))


class ManagedSonarrLibraryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = Store(Path(self.temp.name) / 'state')
        layout = SimpleNamespace(row=lambda _: {
            'status': 'PUBLISHED', 'directory_mode': 'series', 'series_name': 'Exact Series',
        })
        self.library = Library(self.store, SimpleNamespace(layout=layout))
        self.directory = self.library.root / 'anime' / 'Exact Series'
        self.directory.mkdir(parents=True)
        self.video = self.directory / 'Exact Series - S02E01.mp4'
        self.video.write_bytes(b'video')
        with self.store.transaction() as db:
            db.execute("INSERT INTO transfers(id,account_uid,infohash,magnet,title,work_id,state,created_at,updated_at) VALUES('t','1','hash','','Exact Series','catalog~1','FILES_READY',1,1)")
            db.execute("INSERT INTO library_tasks(id,transfer_id,owner_user_id,status,root_path,metadata,expected_episodes,episodes,missing_episodes,created_at,updated_at) VALUES('l','t',1,'COMPLETE',?,'{}','[1]','[1]','[]',1,1)", (str(self.directory),))
        self.record_file('i', 'f', self.video, 1)
        self.work = {'id': 'catalog~1', 'tmdb_id': 77, 'provider_ids': {'tvdb': '123', 'tmdb': '77', 'bangumi': '22'},
                     'tvdb_mapping': {'id': '123', 'season': 1, 'tmdb_id': 77, 'tmdb_season': 2},
                     'episodes': [{'season_number': 2, 'episode_number': 1, 'air_date': '2024-07-04'},
                                  {'season_number': 2, 'episode_number': 2, 'air_date': '2024-07-11'}]}
        self.catalog = SimpleNamespace(local_work=lambda _: self.work, enrich=lambda work: work,
                                       public_tmdb_data=lambda *args: {}, tmdb_scope=lambda work: ('tv', '77', 2, None),
                                       public_overview=SimpleNamespace(cached_detail=lambda _: {}))
        self.api = SonarrAPI(self.library.root)
        self.manager = ManagedSonarrLibrary(self.store, self.api, self.library, self.catalog)

    def record_file(self, item, file, path, episode):
        with self.store.transaction() as db:
            db.execute("INSERT INTO library_items VALUES(?,'l',?,?,5,?,'COMPLETE','')", (item, file, path.name, str(path)))
            db.execute("INSERT INTO library_verified VALUES(?,?)", (item, self.library._file_identity(path)))
            db.execute("INSERT INTO transfer_files(id,transfer_id,path,name,size) VALUES(?,'t',?,?,5)", (file, '/cloud/' + path.name, path.name))
            db.execute("INSERT INTO transfer_episode_numbers(file_id,season,episodes) VALUES(?,2,?)", (file, json.dumps([episode])))

    def due(self):
        with self.store.transaction() as db:
            db.execute('UPDATE sonarr_library_jobs SET due_at=0')

    def job(self):
        return self.store.one("SELECT * FROM sonarr_library_jobs WHERE task_id='l'")

    def writes(self, method, path):
        return [call for call in self.api.calls if call[:2] == (method, path)]

    def initialize(self):
        self.manager.tick()
        self.due()
        self.manager.tick()

    def test_legacy_job_reconciles_existing_verified_import(self):
        self.api.series=[self.api.make_series(self.directory)]
        self.api.files=[{'id':81,'seriesId':4,'path':str(self.video),'size':5}]
        self.api.episodes[0]['episodeFileId']=81
        with self.store.transaction() as db:
            db.execute("INSERT INTO sonarr_library_jobs(task_id,state,fingerprint,series_id,command_id,updated_at) VALUES('l','DONE','legacy',4,23,2)")
        self.manager.tick()
        self.assertEqual(self.job()['state'],'DONE')
        self.assertTrue(self.job()['service_key'])
        self.assertFalse(self.writes('POST','/command'))

    def test_uncertain_import_reconciles_exact_command_without_reposting(self):
        self.api.series=[self.api.make_series(self.directory)]
        managed_call=self.api.managed_call
        def interrupted(method,path,*args,**kwargs):
            result=managed_call(method,path,*args,**kwargs)
            if method=='POST' and path=='/command':raise ProviderError('SONARR_UNAVAILABLE',uncertain=True)
            return result
        self.api.managed_call=interrupted
        self.manager.tick()
        self.assertEqual(self.job()['state'],'SUBMITTING')
        self.assertEqual(len(self.writes('POST','/command')),1)
        self.api.commands[0]['status']='completed'
        self.due();self.manager.tick()
        self.assertEqual(self.job()['error_code'],'SONARR_IMPORT_UNMATCHED')
        self.assertEqual(self.job()['command_id'],self.api.commands[0]['id'])
        self.due();self.manager.tick()
        self.assertEqual(len(self.writes('POST','/command')),1)
        self.api.files=[{'id':81,'seriesId':4,'path':str(self.video),'size':5}]
        self.api.episodes[0]['episodeFileId']=81
        self.due();self.manager.tick()
        self.assertEqual(self.job()['state'],'DONE')

    def test_task_extension_keeps_completed_but_unconfirmed_import_receipt(self):
        self.api.series=[self.api.make_series(self.directory)]
        self.manager.tick()
        original=self.job()['command_id']
        self.api.commands[0]['status']='completed'
        later=self.directory/'Exact Series - S02E02.mp4'
        later.write_bytes(b'video')
        self.record_file('next','second',later,2)
        self.due();self.manager.tick()
        self.assertEqual(self.job()['command_id'],original)
        self.assertEqual(self.job()['error_code'],'SONARR_IMPORT_UNMATCHED')
        self.assertEqual(len(self.writes('POST','/command')),1)

    def test_import_uses_confirmed_tvdb_episode_without_renaming_the_canonical_file(self):
        self.manager.tick()
        series = self.api.series[0]
        initial = Path(series['path'])
        self.assertEqual(initial.parent, self.library.root)
        self.assertEqual(list(initial.iterdir()), [])
        self.assertFalse(series['monitored'])
        self.assertEqual(series['monitorNewItems'], 'none')
        self.assertFalse(series['seasons'][0]['monitored'])
        self.assertEqual(series['qualityProfileId'], 1)
        self.assertEqual(series['addOptions'], {'monitor': 'none', 'searchForMissingEpisodes': False,
                                               'searchForCutoffUnmetEpisodes': False})
        self.api.refreshing = True
        self.due()
        self.manager.tick()
        self.assertEqual(self.writes('PUT', '/series/4'), [])
        self.api.refreshing = False
        self.due()
        ManagedSonarrLibrary(self.store, self.api, self.library, self.catalog).tick()
        updates = self.writes('PUT', '/series/4')
        self.assertEqual(updates[0][2]['path'], str(self.directory))
        self.assertEqual(updates[0][3], {'moveFiles': 'false'})
        command, = self.writes('POST', '/command')
        self.assertEqual(command[2]['name'], 'ManualImport')
        self.assertEqual(command[2]['importMode'], 'copy')
        self.assertEqual(command[2]['files'][0]['episodeIds'], [15])
        self.assertEqual(command[2]['files'][0]['path'], str(self.video))
        self.assertNotIn('downloadId', command[2]['files'][0])
        self.due()
        self.manager.tick()
        self.assertEqual(len(self.writes('POST', '/command')), 1)
        self.api.finish()
        self.due()
        self.manager.tick()
        self.assertEqual(self.job()['state'], 'DONE')
        self.assertEqual(self.api.episodes[0]['episodeNumber'], 13)
        self.assertEqual(self.library.episodes_for('f', self.video.name), {(2, 1)})
        self.assertEqual(self.video.read_bytes(), b'video')
        self.assertFalse(initial.exists())
        self.assertFalse(any(call[1] in ('/downloadclient', '/indexer', '/rootfolder') for call in self.api.calls))

    def test_external_sonarr_never_receives_requests(self):
        self.api.managed = False
        self.manager.tick()
        self.assertEqual(self.api.calls, [])
        self.assertEqual(self.store.all('SELECT * FROM sonarr_library_jobs'), [])

    def test_a_later_completed_file_on_the_same_download_is_imported_by_itself(self):
        self.initialize()
        self.api.finish()
        self.due()
        self.manager.tick()
        second = self.directory / 'Exact Series - S02E02.mp4'
        second.write_bytes(b'other')
        self.record_file('i2', 'f2', second, 2)
        with self.store.transaction() as db:
            db.execute("UPDATE library_tasks SET updated_at=? WHERE id='l'", (10**12,))
        self.manager.tick()
        commands = self.writes('POST', '/command')
        self.assertEqual(len(commands), 2)
        self.assertEqual(commands[1][2]['files'][0]['episodeIds'], [16])
        self.assertEqual(len(commands[1][2]['files']), 1)

    def test_equal_size_replacement_after_dispatch_is_rejected(self):
        self.initialize()
        self.video.unlink()
        self.video.write_bytes(b'other')
        self.due()
        self.api.calls.clear()
        self.manager.tick()
        self.assertEqual(self.api.calls, [])
        self.assertEqual(self.job()['error_code'], 'SONARR_FILE_CHANGED')

    def test_different_existing_series_path_is_not_overwritten(self):
        self.api.series = [self.api.make_series(self.library.root / 'private-series')]
        self.manager.tick()
        self.assertEqual(self.job()['error_code'], 'SONARR_PATH_CONFLICT')
        self.assertFalse(any(call[0] in ('PUT', 'POST') for call in self.api.calls))
        self.assertEqual(self.video.read_bytes(), b'video')

    def test_incomplete_cloud_or_unknown_tvdb_does_not_contact_sonarr(self):
        with self.store.transaction() as db:
            db.execute("UPDATE transfers SET state='CLOUD_DOWNLOADING'")
        self.manager.tick()
        self.assertEqual(self.api.calls, [])
        with self.store.transaction() as db:
            db.execute("UPDATE transfers SET state='FILES_READY'")
        self.work['provider_ids'].pop('tvdb')
        self.due()
        self.manager.tick()
        self.assertEqual(self.api.calls, [])
        self.assertEqual(self.job()['error_code'], 'SONARR_TVDB_REQUIRED')

    def test_service_failure_is_durable_and_completed_download_remains_complete(self):
        self.api.failed = True
        self.manager.tick()
        self.assertEqual(self.job()['error_code'], 'SONARR_UNAVAILABLE')
        self.assertGreater(self.job()['due_at'], 0)
        self.assertEqual(self.store.one("SELECT status FROM library_tasks WHERE id='l'")['status'], 'COMPLETE')
        self.api.failed = False
        self.due()
        self.initialize()
        self.assertEqual(self.job()['state'], 'IMPORTING')

    def test_uncertain_create_resumes_from_the_owned_empty_path(self):
        self.api.uncertain_create = True
        self.manager.tick()
        self.assertEqual(self.job()['error_code'], 'SONARR_UNAVAILABLE')
        self.api.uncertain_create = False
        self.due()
        self.manager.tick()
        self.assertEqual(len(self.writes('POST', '/series')), 1)
        self.assertEqual(self.job()['state'], 'IMPORTING')

    def test_ambiguous_date_stops_import_even_when_the_episode_number_looks_right(self):
        self.api.episodes.append({**self.api.episodes[0], 'id': 17, 'tvdbId': 1103, 'episodeNumber': 1})
        self.initialize()
        self.assertEqual(self.job()['error_code'], 'SONARR_EPISODE_MISMATCH')
        self.assertEqual(self.writes('POST', '/command'), [])

    def test_verified_bangumi_episode_can_supply_the_missing_canonical_date(self):
        self.work['episodes'] = []
        self.catalog.public_overview.cached_detail = lambda _: {
            'id': 22, 'episodes': [{'id': 505, 'episode_number': 3, 'air_date': '2024-07-04'}],
        }
        with self.store.transaction() as db:
            db.execute('''INSERT INTO episode_mappings(work_id,bangumi_subject_id,bangumi_episode_id,
                bangumi_episode_number,tmdb_id,tmdb_season_number,tmdb_episode_number,confidence,updated_at)
                VALUES('catalog~1','22','505',3,'77',2,1,'verified',1)''')
        self.initialize()
        self.assertEqual(self.writes('POST', '/command')[0][2]['files'][0]['episodeIds'], [15])

    def test_registered_custom_root_is_mapped_to_the_sonarr_container(self):
        root = self.library.root / 'custom'
        root.mkdir()
        selected = register_root(self.library, 'custom', default=False)
        directory = root / self.directory.name
        self.directory.rename(directory)
        actual = directory / self.video.name
        with self.store.transaction() as db:
            db.execute("UPDATE library_tasks SET root_path=?,metadata=?",
                       (str(directory), json.dumps({'vps_root_id': selected['id']})))
            db.execute("UPDATE library_items SET target_path=?", (str(actual),))
        self.api.runtime_config.sonarr_library_path = '/media/anime115'
        self.initialize()
        self.assertEqual(self.api.series[0]['path'], '/media/anime115/custom/Exact Series')
        file = self.writes('POST', '/command')[0][2]['files'][0]
        self.assertEqual(file['path'], '/media/anime115/custom/Exact Series/' + actual.name)

    def test_unavailable_container_mount_blocks_registration(self):
        self.api.visible = False
        self.manager.tick()
        self.assertEqual(self.job()['error_code'], 'SONARR_PATH_INVISIBLE')
        self.assertEqual(self.writes('POST', '/series'), [])

    def test_app_owned_registration_follows_a_proven_library_root_rename(self):
        self.initialize()
        self.api.finish()
        self.due()
        self.manager.tick()
        self.assertEqual(self.job()['state'], 'DONE')
        self.store.set_setting('cloud_root_name', 'Series Archive')
        self.library.migrate_root()
        self.manager.tick()
        expected = self.library.root / 'Series Archive' / self.directory.name
        self.assertEqual(self.api.series[0]['path'], str(expected))
        self.assertEqual(self.writes('PUT', '/series/4')[-1][3], {'moveFiles': 'false'})
        self.assertEqual((expected / self.video.name).read_bytes(), b'video')
        self.assertEqual(self.job()['state'], 'DONE')
        self.assertEqual(len(self.writes('POST', '/command')), 1)

    def test_existing_episode_links_are_not_reassigned(self):
        self.api.episodes[0]['episodeFileId'] = 99
        self.initialize()
        self.assertEqual(self.job()['error_code'], 'SONARR_FILE_CONFLICT')
        self.assertEqual(self.writes('POST', '/command'), [])

    def test_managed_transport_rejects_file_moves_downloads_and_external_mutations(self):
        config = Config(Path(self.temp.name), self.store.data, sonarr_managed=True,
                        sonarr_url='http://sonarr:8989', sonarr_api_key='fixture-key')
        http = Mock()
        sonarr = Sonarr(self.store, config=config, http=http)
        for command in ({'name': 'SeriesSearch', 'seriesId': 4}, {'name': 'RescanSeries', 'seriesId': 4},
                        {'name': 'ManualImport', 'importMode': 'move', 'files': []}):
            with self.assertRaises(AppError):
                sonarr.managed_call('POST', '/command', command)
        with self.assertRaises(AppError):
            sonarr.managed_call('PUT', '/series/4', self.api.make_series(self.directory), query={'moveFiles': 'true'})
        with self.assertRaises(AppError):
            sonarr.managed_call('POST', '/series', {'tvdbId': 123, 'monitored': True})
        self.store.set_setting('sonarr_credentials', self.store.encrypt(json.dumps({
            'url': 'http://external', 'api_key': 'fixture-key', 'api_version': 'v3',
        })))
        with self.assertRaises(AppError) as error:
            sonarr.managed_call('POST', '/command', {'name': 'ManualImport', 'importMode': 'copy', 'files': []})
        self.assertEqual(error.exception.code, 'SONARR_NOT_MANAGED')
        http.json.assert_not_called()

    def test_read_only_check_preserves_both_numbering_systems(self):
        config = Config(Path(self.temp.name), self.store.data, sonarr_managed=True,
                        sonarr_url='http://sonarr:8989', sonarr_api_key='fixture-key')
        http = Mock()
        http.json.side_effect = [
            [{'tvdbId': 123}], {'series': {'tvdbId': 123, 'id': 4},
                               'parsedEpisodeInfo': {'seasonNumber': 2, 'episodeNumbers': [1]}},
            self.api.episodes,
        ]
        result = Sonarr(self.store, config=config, http=http).verify(self.video.name, self.work, 2, 1)
        self.assertEqual((result['canonical_season'], result['canonical_episode']), (2, 1))
        self.assertEqual((result['season'], result['episode']), (1, 13))
        self.assertTrue(all(call.args[0] == 'GET' for call in http.json.call_args_list))


if __name__ == '__main__':
    unittest.main()
