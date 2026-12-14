import unittest

from mikan115.search import build_index, search


class SearchFilterTests(unittest.TestCase):
    def setUp(self):
        self.index = build_index([
            {'id': 'a', 'title': '甲番', 'year': 2026, 'release_season': '夏',
             'format': 'TV', 'status': 'RELEASING', 'genres': ['动作', '奇幻'],
             'tags': ['原创'], 'ratings': {'bangumi': 8.4}},
            {'id': 'b', 'title': '乙番', 'year': 2025, 'release_season': '冬',
             'format': 'MOVIE', 'status': 'FINISHED', 'genres': ['剧情'],
             'tags': ['漫画改'], 'ratings': {'bangumi': 7.2}},
            {'id': 'c', 'title': '丙番', 'year': 2026, 'release_season': '夏',
             'format': 'TV', 'status': 'RELEASING', 'genres': ['喜剧'],
             'tags': ['原创'], 'ratings': {}},
        ])

    def test_empty_query_with_filters_browses_catalogue(self):
        rows = search(self.index, '', options={'year': '2026', 'format': 'TV'})
        self.assertEqual({row['id'] for row in rows}, {'a', 'c'})

    def test_filters_are_combined_and_score_is_bangumi_only(self):
        rows = search(self.index, '', options={
            'season': 'summer', 'status': 'airing', 'genre': '动作', 'min_score': 8,
        })
        self.assertEqual([row['id'] for row in rows], ['a'])
        self.assertEqual(search(self.index, '', options={'min_score': 8}), [self.index[0][0]])

    def test_sort_rating_does_not_invent_missing_scores(self):
        rows = search(self.index, '', options={'sort': 'rating'})
        self.assertEqual([row['id'] for row in rows], ['a', 'b', 'c'])


if __name__ == '__main__':
    unittest.main()
