"""Focused flat-directory naming checks against the isolated 115/local harness."""
import hashlib
from pathlib import Path

from mikan115 import releases
from tests.mock_services import COOKIE, PAYLOAD
from tests.test_workflow import Harness


TITLE = 'Series Name'


class FlatNaming13(Harness):
    def setUp(self):
        super().setUp()
        self.bind()
        self.assertEqual(self.request('POST', '/api/settings/connection/verify', {'cookie': COOKIE})[0], 200)
        self.assertEqual(self.request('POST', '/api/settings/connection/directory', {'name': 'anime'})[0], 200)
        self.app.sonarr.status = lambda: {'configured': False}
        self.app.sonarr.verify = lambda *args: None
        self.work = {
            'id': 'mikan:913', 'mikan_id': '913', 'title': '源作品标题',
            'tmdb_id': 9913, 'tmdb_season': 1, 'media_type': 'tv',
            'tmdb_mapping': {'status': 'linked', 'type': 'tv', 'id': 9913, 'season': 1},
            'provider_ids': {'tmdb': '9913'},
            'episodes': [{'season_number': 1, 'episode_number': ep} for ep in range(1, 5)],
        }
        self.catalog.work = lambda *args, **kwargs: dict(self.work)
        self.catalog.public_tmdb_data = lambda kind, ident: (
            {'tmdb_id': 9913, 'name': TITLE} if (kind, str(ident)) == ('tv', '9913') else {}
        )

    def _publish_and_read(self, source_title, file_names, *, work_id='913', release=None):
        release = release or releases.parse(source_title)
        job = self.app.workflow.create(
            self.user, 'magnet:?xt=urn:btih:' + ('c' * 40), source_title, work_id,
            enqueue_only=True,
            naming={'work_id': work_id, 'release': release, 'rules': releases.rules({'season': 1})},
        )
        self.app.workflow.tick()
        task = self.store.one('SELECT * FROM transfers WHERE id=?', (job['id'],))
        self.state.complete(task['alist_task_id'])
        self.state.files[task['task_cid']] = [
            {'name': name, 'size': len(PAYLOAD), 'is_dir': False, 'fid': str(10000 + i)}
            for i, name in enumerate(file_names, 1)
        ]
        self.app.workflow.poll(job['id'], True)
        self.app.organizer.tick()
        self.app.layout.tick()
        layout = self.app.layout.row(job['id'])
        if layout is None:
            self.fail(f"layout missing; transfer={self.app.workflow.get(self.user, job['id'])}; "
                      f"naming={self.store.one('SELECT * FROM transfer_naming WHERE transfer_id=?', (job['id'],))}; "
                      f"logs={self.store.all('SELECT event,details FROM diagnostic_logs ORDER BY created_at DESC LIMIT 5')}")
        self.assertEqual(layout['status'], 'PUBLISHED', layout)
        cloud_names = {item['name'] for item in self.state.files[layout['target_cid']]}
        self.assertEqual(cloud_names, {row['name'] for row in self.store.all(
            'SELECT name FROM transfer_files WHERE transfer_id=?', (job['id'],))})
        library_job = self.app.library.request(self.user, job['id'])
        self.assertEqual(library_job['status'], 'queued')
        self.app.library.tick()
        local_rows = self.store.all('SELECT target_path FROM library_items WHERE library_task_id=?',
                                    (library_job['task_id'],))
        self.assertTrue(local_rows)
        expected_series = TITLE if work_id == '913' else 'Ave Mujica'
        for row in local_rows:
            path = Path(row['target_path'])
            self.assertEqual(path.relative_to(self.app.library.root).parts[:2], ('anime', expected_series))
            self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), hashlib.sha256(PAYLOAD).digest())
        return job['id'], layout, cloud_names, [Path(row['target_path']) for row in local_rows]

    def test_single_episode_is_flat_and_keeps_external_subtitle_tracks(self):
        source = '[Group] Work S01E01 [CHS-JP] [1080p].mkv'
        tracks = ['[Group] Work S01E01 [CHS-JP] [1080p].chs-jp.ass',
                  '[Group] Work S01E01 [CHS-JP] [1080p].cht-jp.ass']
        _, layout, cloud_names, local_paths = self._publish_and_read(source, [source, *tracks])
        expected_base = f'{TITLE} - S01E01 [Group] [CHS-JP] [1080p]'
        expected = {expected_base + '.mkv', expected_base + '.chs-jp.ass', expected_base + '.cht-jp.ass'}
        self.assertEqual(cloud_names, expected)
        self.assertEqual(layout['target_path'], TITLE)
        self.assertEqual({path.name for path in local_paths}, expected)
        self.assertTrue(all(path.parent.name == TITLE and path.parent.parent.name == 'anime' for path in local_paths))

    def test_combined_episodes_are_flat_and_keep_external_subtitle_tracks(self):
        source = '[Group] Work S01E02-E03 [CHS-JP] [1080p].mkv'
        tracks = ['[Group] Work S01E02-E03 [CHS-JP] [1080p].chs-jp.ass',
                  '[Group] Work S01E02-E03 [CHS-JP] [1080p].cht-jp.ass']
        _, layout, cloud_names, local_paths = self._publish_and_read(source, [source, *tracks])
        expected_base = f'{TITLE} - S01E02-E03 [Group] [CHS-JP] [1080p]'
        expected = {expected_base + '.mkv', expected_base + '.chs-jp.ass', expected_base + '.cht-jp.ass'}
        self.assertEqual(cloud_names, expected)
        self.assertEqual(layout['target_path'], TITLE)
        self.assertEqual({path.name for path in local_paths}, expected)
        self.assertTrue(all(path.parent.name == TITLE and path.parent.parent.name == 'anime' for path in local_paths))

    def test_confirmed_movie_keeps_mp4_without_fabricated_season_or_episode(self):
        self.work.update({
            'id': 'mikan:914', 'mikan_id': '914', 'title': '源电影标题',
            'media_type': 'movie', 'tmdb_id': 9914, 'tmdb_season': None,
            'tmdb_mapping': {'status': 'linked', 'type': 'movie', 'id': 9914},
            'provider_ids': {'tmdb': '9914'}, 'episodes': [],
        })
        self.catalog.public_tmdb_data = lambda kind, ident: (
            {'tmdb_id': 9914, 'title': 'Ave Mujica'} if (kind, str(ident)) == ('movie', '9914') else {}
        )
        source = '[Group] Film [1080p].mp4'
        tid, layout, cloud_names, local_paths = self._publish_and_read(
            source, [source], work_id='914', release=releases.parse(source),
        )
        expected = {'Ave Mujica [Group] [1080p].mp4'}
        self.assertEqual(cloud_names, expected)
        self.assertEqual(layout['target_path'], 'Ave Mujica')
        self.assertEqual({path.name for path in local_paths}, expected)
        self.assertTrue(all(path.parent.name == 'Ave Mujica' and path.parent.parent.name == 'anime' for path in local_paths))
        episode_rows = self.store.all('SELECT * FROM transfer_episode_numbers WHERE file_id IN '
                                      '(SELECT id FROM transfer_files WHERE transfer_id=?)',
                                      (tid,))
        self.assertEqual(episode_rows, [])

    def test_confirmed_movie_keeps_external_subtitle_language_suffix_without_episode_number(self):
        self.work.update({
            'id': 'mikan:914', 'mikan_id': '914', 'title': '源电影标题',
            'media_type': 'movie', 'tmdb_id': 9914, 'tmdb_season': None,
            'tmdb_mapping': {'status': 'linked', 'type': 'movie', 'id': 9914},
            'provider_ids': {'tmdb': '9914'}, 'episodes': [],
        })
        self.catalog.public_tmdb_data = lambda kind, ident: (
            {'tmdb_id': 9914, 'title': 'Ave Mujica'} if (kind, str(ident)) == ('movie', '9914') else {}
        )
        source = '[Group] Film [1080p].mp4'
        tracks = ['[Group] Film [1080p].chs-jp.ass', '[Group] Film [1080p].cht-jp.ass']
        tid, layout, cloud_names, local_paths = self._publish_and_read(
            source, [source, *tracks], work_id='914', release=releases.parse(source),
        )
        base = 'Ave Mujica [Group] [1080p]'
        expected = {base + '.mp4', base + '.chs-jp.ass', base + '.cht-jp.ass'}
        self.assertEqual(cloud_names, expected)
        self.assertEqual(layout['target_path'], 'Ave Mujica')
        self.assertEqual({path.name for path in local_paths}, expected)
        for path in local_paths:
            self.assertNotRegex(path.name, r'(?i)\bS\d{2}E\d{2}\b')
        self.assertTrue(all(path.parent.name == 'Ave Mujica' for path in local_paths))
        episode_rows = self.store.all('SELECT * FROM transfer_episode_numbers WHERE file_id IN '
                                      '(SELECT id FROM transfer_files WHERE transfer_id=?)',
                                      (tid,))
        self.assertEqual(episode_rows, [])
