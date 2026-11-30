import unittest

from mikan115.catalog import Catalog


class DetailMetadataProjection(unittest.TestCase):
    def test_episode_projection_keeps_exact_season_and_tmdb_still(self):
        rows=[
            {'id':11,'season_number':1,'episode_number':1,'name':'第一集','air_date':'2026-01-01',
             'overview':'中文简介','still_path':'/still.jpg','runtime':24},
            {'id':12,'season_number':2,'episode_number':1,'name':'错误季度','still_path':'/wrong.jpg'},
            {'id':13,'season_number':2,'episode_number':2,'name':'第二集','still_path':'https://example.com/not-tmdb.jpg'},
        ]
        result=Catalog.detail_episodes(rows,2)
        self.assertEqual([item['episode_number'] for item in result],[1,2])
        self.assertEqual(result[-1]['still_url'],'')
        self.assertEqual(result[-1]['title_zh'],'第二集')

    def test_relation_is_linkable_only_when_exact_provider_id_is_local(self):
        catalog=Catalog.__new__(Catalog)
        catalog.all_works=lambda:[{'id':'catalog~1','provider_ids':{'tmdb':'77'},'title':'本地作品'}]
        result=catalog.detail_related([
            {'id':77,'name':'本地作品'},
            {'id':78,'name':'目录外作品','genre_ids':[16]},
            {'id':79,'name':'目录外真人影视','genre_ids':[18]},
        ],'recommendation')
        self.assertEqual(result[0]['id'],'catalog~1')
        self.assertEqual(result[1]['id'],'')
        self.assertEqual([item['provider_id'] for item in result],['77','78'])

    def test_character_voice_actor_is_retained_without_fuzzy_association(self):
        result=Catalog.detail_credits({'cast':[{
            'id':1,'name':'演员','character':'角色','profile_path':'/person.jpg',
            'voice_actors':[{'id':2,'name':'配音演员','profile_path':'/voice.jpg'}],
        }]})
        self.assertEqual(result['cast'][0]['voice_actors'][0]['name'],'配音演员')
        characters=Catalog.__new__(Catalog).detail_characters(result)
        self.assertEqual(characters[0]['name'],'角色')
        self.assertEqual(characters[0]['voice_actors'][0]['name'],'配音演员')

    def test_bangumi_role_order_and_voice_credit_use_public_values(self):
        from mikan115.public_presentation import PublicOverview
        catalog=Catalog.__new__(Catalog)
        catalog.public_overview=PublicOverview(None)
        roles=catalog.bangumi_characters([
            {'id':2,'name':'配角名','relation':'配角'},
            {'id':1,'name':'主角名','relation':'主角','actors':[{'id':10,'name':'配音名'}]},
        ])
        self.assertEqual([item['role'] for item in roles],['主角','配角'])
        self.assertEqual(roles[0]['voice_actors'][0]['name'],'配音名')


if __name__=='__main__':unittest.main()
