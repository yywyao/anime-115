import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from mikan115.public_mapping import (PublicEvidence, PublicMappingSidecar, apply_public_mapping,
                                    apply_public_mappings, assess as assess_raw, digest)
from tools.public_mapping import main


def work():
    return {'id': 'public:anilist:42', 'title': '公開作品 第二季', 'title_original': 'Public Show 2',
            'aliases': ['公 開 作 品 第 二 季'], 'air_date': '2026-04-03', 'year': 2026,
            'release_season': '春', 'format': 'TV', 'total_episodes': 12,
            'tmdb_season': 2, 'provider_ids': {'anilist': '42'}}


def candidate(source='mikan', ident='123'):
    row = {**work(), 'source': source, 'source_id': ident,
           'source_url': ('https://mikanani.me/Home/Bangumi/' if source == 'mikan'
                          else 'https://animes.garden/subject/') + ident}
    proof = {'provider_ids': {'anilist': '42'}, 'source_ids': {source: ident}}
    row['evidence'] = [{'url': 'https://raw.githubusercontent.com/Rhilip/BangumiExtLinker/main/data/anime_map.json',
                        'record': proof, 'sha256': digest(proof)}]
    return row


def evidence():
    rows = [candidate()['evidence'][0]['record'], candidate(ident='124')['evidence'][0]['record'],
            candidate('garden', '456')['evidence'][0]['record']]
    return PublicEvidence([(candidate()['evidence'][0]['url'], json.dumps(rows).encode())])


def assess(*args):
    return assess_raw(*args, evidence_index=evidence())


class PublicMappingTests(unittest.TestCase):
    def test_exact_evidence_and_season_accept(self):
        self.assertEqual(assess(work(), [candidate()], 'mikan')['status'], 'accepted')

    def test_titles_alone_never_accept_even_model_confidence(self):
        row = candidate()
        row.update(evidence=[], confidence=1.0, model_rank=1)
        self.assertEqual(assess(work(), [row], 'mikan')['status'], 'pending')

    def test_self_asserted_hash_url_cannot_authorize_a_mapping(self):
        self.assertEqual(assess_raw(work(), [candidate()], 'mikan')['status'], 'pending')
        wrong = PublicEvidence([(candidate()['evidence'][0]['url'], b'[]')])
        self.assertEqual(assess_raw(work(), [candidate()], 'mikan', evidence_index=wrong)['status'], 'pending')

    def test_evidence_checksum_crosswalk_and_source_url_are_required(self):
        for field, value in [('sha256', '0' * 64), ('record', {}), ('url', 'https://example.com/public')]:
            with self.subTest(field=field):
                row = candidate()
                row['evidence'][0][field] = value
                self.assertEqual(assess(work(), [row], 'mikan')['status'], 'pending')
        row = candidate()
        row['source_url'] = 'https://mikanani.me/Home/Bangumi/999'
        self.assertEqual(assess(work(), [row], 'mikan')['status'], 'pending')

    def test_cross_season_type_range_and_id_conflicts_stay_pending(self):
        for field, value in [('air_date', '2026-10-03'), ('format', 'MOVIE'),
                             ('total_episodes', 24), ('tmdb_season', 1),
                             ('provider_ids', {'anilist': '43'}), ('release_season', '秋')]:
            with self.subTest(field=field):
                row = candidate()
                row[field] = value
                self.assertEqual(assess(work(), [row], 'mikan')['status'], 'pending')

    def test_missing_metadata_and_ambiguous_candidates_stay_pending(self):
        for field in ('air_date', 'format', 'total_episodes'):
            row = work()
            row.pop(field)
            self.assertEqual(assess(row, [candidate()], 'mikan')['status'], 'pending')
        self.assertEqual(assess(work(), [candidate(), candidate(ident='124')], 'mikan')['status'], 'pending')
        self.assertEqual(assess(work(), [candidate(), candidate()], 'mikan')['status'], 'accepted')

    def test_known_mapping_and_known_conflict_keep_legacy_priority(self):
        row = {**work(), 'mikan_id': '999'}
        self.assertEqual(assess(row, [candidate()], 'mikan')['source_id'], '999')
        row = {**work(), 'tmdb_link_conflict': True}
        self.assertEqual(assess(row, [candidate()], 'mikan')['status'], 'pending')

    def test_resume_persistence_readonly_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'sidecar.sqlite'
            with PublicMappingSidecar(path, readonly=False) as db:
                self.assertFalse(db.process(work(), [candidate()], 'mikan', evidence_index=evidence())['resumed'])
            with PublicMappingSidecar(path, readonly=False) as db:
                self.assertTrue(db.process(work(), [candidate()], 'mikan', evidence_index=evidence())['resumed'])
                self.assertEqual(db.lookup(work(), 'mikan'), '123')
                result = db.process(work(), [candidate(ident='124')], 'mikan', evidence_index=evidence())
                self.assertEqual(result['status'], 'pending')
                self.assertEqual(result['source_id'], '123')
                self.assertEqual(db.lookup(work(), 'mikan'), '')
            with PublicMappingSidecar(path) as db:
                with self.assertRaises(ValueError):
                    db.process(work(), [candidate()], 'mikan')

    def test_apply_is_optional_and_never_mutates_inputs(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'sidecar.sqlite'
            original = work()
            before = copy.deepcopy(original)
            self.assertIs(apply_public_mapping(original, path), original)
            self.assertFalse(path.exists())
            with PublicMappingSidecar(path, readonly=False) as db:
                db.process(original, [candidate()], 'mikan', evidence_index=evidence())
                db.process(original, [candidate('garden', '456')], 'garden', evidence_index=evidence())
            result = apply_public_mapping(original, path)
            self.assertEqual(result['mikan_id'], '123')
            self.assertEqual(result['provider_ids']['bangumi'], '456')
            self.assertEqual(original, before)
            self.assertEqual(apply_public_mappings([original] * 10, path), [result] * 10)
            with patch('mikan115.public_mapping.sqlite3.connect', wraps=sqlite3.connect) as connect:
                self.assertEqual(apply_public_mappings([original] * 10, path), [result] * 10)
                self.assertEqual(connect.call_count, 1)
                self.assertEqual(connect.call_args.kwargs['timeout'], 0)
            original['mikan_id'] = '999'
            self.assertEqual(apply_public_mapping(original, path)['mikan_id'], '999')

    def test_changed_work_corrupt_sidecar_and_no_credentials_persisted(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'sidecar.sqlite'
            row = candidate()
            row['cookie'] = 'PRIVATE_SENTINEL_DO_NOT_PERSIST'
            with PublicMappingSidecar(path, readonly=False) as db:
                db.process(work(), [row], 'mikan', evidence_index=evidence())
            self.assertNotIn(b'PRIVATE_SENTINEL_DO_NOT_PERSIST', path.read_bytes())
            changed = {**work(), 'air_date': '2026-10-03'}
            self.assertIs(apply_public_mapping(changed, path), changed)
            path.write_bytes(b'corrupt')
            self.assertIs(apply_public_mapping(changed, path), changed)

    def test_cli_small_batch_resumes_after_restart_without_network(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            works_path, candidates_path, db_path = [folder / p for p in ('works.json', 'candidates.json', 'mapping.sqlite')]
            second = {**work(), 'id': 'second'}
            works_path.write_text(json.dumps([work(), second]), encoding='utf-8')
            candidates_path.write_text(json.dumps([candidate()]), encoding='utf-8')
            snapshot_path = folder / 'public-crosswalk.json'
            snapshot_path.write_text(json.dumps([candidate()['evidence'][0]['record']]), encoding='utf-8')
            args = ['--works', str(works_path), '--candidates', str(candidates_path), '--sidecar', str(db_path),
                    '--source', 'mikan', '--limit', '1', '--public-snapshot',
                    candidate()['evidence'][0]['url'] + '=' + str(snapshot_path)]
            with patch('socket.socket', side_effect=AssertionError('Network prohibited')):
                with patch('builtins.print') as output:
                    self.assertEqual(main(args), 0)
                    self.assertEqual(json.loads(output.call_args.args[0])['processed'], 1)
                    self.assertEqual(main(args), 0)
                    self.assertEqual(json.loads(output.call_args.args[0])['resumed'], 1)
            with PublicMappingSidecar(db_path) as db:
                self.assertEqual(db.lookup(second, 'mikan'), '123')


if __name__ == '__main__':
    unittest.main()
