import unittest
import tempfile
from pathlib import Path

from mikan115.episode_mapping import can_join, merge, mapping_record, normalize
from mikan115.catalog import Catalog
from mikan115.store import Store


class ExactEpisodeMapping(unittest.TestCase):
    def test_same_season_and_date_can_merge_without_title_matching(self):
        tmdb = {'season_number': 2, 'episode_number': 3, 'air_date': '2026-02-03',
                'still_url': 'https://image.tmdb.org/t/p/w780/still.jpg'}
        bangumi = {'id': 7003, 'episode_number': 3, 'air_date': '2026-02-03',
                   'title_zh': '完全不同的中文标题'}
        self.assertTrue(can_join(tmdb, bangumi, season=2))
        rows = merge([tmdb], [bangumi], season=2)
        self.assertEqual(rows[0]['still_url'], tmdb['still_url'])
        self.assertEqual(rows[0]['title_zh'], bangumi['title_zh'])

    def test_conflicting_dates_are_not_joined(self):
        self.assertFalse(can_join(
            {'season_number': 1, 'episode_number': 1, 'air_date': '2026-01-01'},
            {'episode_number': 1, 'air_date': '2027-01-01'}, season=1))

    def test_mapping_record_requires_exact_episode_number(self):
        self.assertIsNone(mapping_record('work~1', '100',
            {'id': 1, 'episode_number': 2, 'air_date': '2026-01-02'},
            {'episode_number': 3, 'season_number': 1, 'tmdb_id': '50'}))
        record = mapping_record('work~1', '100',
            {'id': 1, 'episode_number': 2, 'air_date': '2026-01-02'},
            {'episode_number': 2, 'season_number': 1, 'tmdb_id': '50'})
        self.assertEqual(record['tmdb_season_number'], 1)

    def test_normalize_infers_only_the_selected_season(self):
        self.assertEqual(normalize({'episode_number': '2'}, season=3)['season_number'], 3)
        self.assertIsNone(normalize({'season_number': 2, 'episode_number': 2}, season=3))

    def test_manual_metadata_override_survives_catalog_refresh(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = Catalog.__new__(Catalog)
            catalog.store = Store(Path(directory))
            work = {'id': 'catalog~1', 'provider_ids': {'bangumi': '100', 'tmdb': '50'},
                    'tmdb_mapping': {'type': 'tv', 'id': 50, 'season': 1, 'status': 'linked'}}
            catalog.local_work = lambda ident: dict(work)
            saved = catalog.update_metadata_mapping('catalog~1', {
                'provider_ids': {'bangumi': '100', 'tmdb': '55', 'mal': '700'},
                'tmdb_mapping': {'type': 'tv', 'id': 55, 'season': 2, 'status': 'linked'},
                'episodes': [{'bangumi_episode_id': '9001', 'bangumi_episode_number': 1,
                              'tmdb_id': '55', 'tmdb_season_number': 2, 'tmdb_episode_number': 1}],
            })
            self.assertEqual(saved['provider_ids']['tmdb'], '55')
            self.assertEqual(saved['episodes'][0]['tmdb_season_number'], 2)
            self.assertEqual(saved['episodes'][0]['manual'], 1)

    def test_manual_mapping_allows_explicit_episode_offset(self):
        with tempfile.TemporaryDirectory() as directory:
            catalog = Catalog.__new__(Catalog)
            catalog.store = Store(Path(directory))
            work = {'id': 'catalog~offset', 'provider_ids': {'bangumi': '100', 'tmdb': '55'},
                    'tmdb_mapping': {'type': 'tv', 'id': 55, 'season': 2, 'status': 'linked'}}
            catalog.local_work = lambda ident: dict(work)
            saved = catalog.update_metadata_mapping('catalog~offset', {
                'provider_ids': {'bangumi': '100', 'tmdb': '55'},
                'tmdb_mapping': {'type': 'tv', 'id': 55, 'season': 2, 'status': 'linked'},
                'episodes': [{'bangumi_episode_id': '9100', 'bangumi_episode_number': 25,
                              'tmdb_id': '55', 'tmdb_season_number': 2, 'tmdb_episode_number': 1}],
            })
            self.assertEqual(saved['episodes'][0]['bangumi_episode_number'], 25)
            self.assertEqual(catalog.apply_manual_episode_mappings('catalog~offset', [
                {'episode_number': 1, 'tmdb_id': '55'}], 2)[0]['bangumi_episode_number'], 25)

    def test_manual_offset_drives_paged_projection_without_renumbering_tmdb(self):
        projected = Catalog._merge_episode_page(
            [{'season_number': 2, 'episode_number': 1, 'tmdb_id': '55',
              'still_url': 'https://image.tmdb.org/t/p/w780/offset.jpg'}],
            [{'episode_number': 25, 'season_number': 2, 'air_date': '2026-02-01',
              'title_zh': '连续编号第 25 集'}],
            2,
            [{'bangumi_episode_number': 25, 'tmdb_id': '55',
              'tmdb_season_number': 2, 'tmdb_episode_number': 1,
              'manual': 1}],
        )
        self.assertEqual(len(projected), 1)
        self.assertEqual(projected[0]['episode_number'], 1)
        self.assertEqual(projected[0]['bangumi_episode_number'], 25)
        self.assertIn('offset.jpg', projected[0]['still_url'])


if __name__ == '__main__':
    unittest.main()
