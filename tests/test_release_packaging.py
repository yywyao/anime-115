import unittest
from pathlib import Path

from mikan115.distribution_policy import LOCAL_SEED_FILES,may_distribute_seed
from mikan115.updater import managed_path


ROOT=Path(__file__).resolve().parents[1]


class ReleasePackagingPolicy(unittest.TestCase):
    def test_unreviewed_seed_payloads_are_not_distributable(self):
        self.assertTrue(may_distribute_seed('seed/update-manifest.json'))
        for name in LOCAL_SEED_FILES:
            path='seed/'+name
            self.assertFalse(may_distribute_seed(path),path)
            self.assertFalse(managed_path(path),path)

    def test_docker_and_source_archives_exclude_seed_payloads(self):
        dockerignore=(ROOT/'.dockerignore').read_text(encoding='utf-8')
        attributes=(ROOT/'.gitattributes').read_text(encoding='utf-8')
        dockerfile=(ROOT/'Dockerfile').read_text(encoding='utf-8')
        self.assertIn('seed/**',dockerignore)
        self.assertIn('seed/* export-ignore',attributes)
        self.assertIn('seed/update-manifest.json -export-ignore',attributes)
        self.assertNotIn('COPY ', '\n'.join(line for line in dockerfile.splitlines() if 'seed/' in line))


if __name__=='__main__':unittest.main()
