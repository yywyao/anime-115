import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from mikan115.catalog import Catalog
from mikan115.config import Config
from mikan115.errors import AppError,ProviderError
from mikan115.store import Store


class FrontendAndCatalog(unittest.TestCase):
    def test_relative_mikan_original_cover_uses_the_provider_origin(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);catalog=Catalog(Store(root/'state'),Config(root=root,data=root/'state'))
            result=catalog.decorate({'mikan_id':'42','image':'/images/Bangumi/202501/source.jpg?width=400&height=400'})
            self.assertEqual(result['poster_url'],'https://mikanani.me/images/Bangumi/202501/source.jpg?width=400')
            self.assertEqual(result['mikan_poster_url'],result['poster_url'])

    def test_mikan_square_thumbnail_keeps_original_poster_aspect_ratio(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);catalog=Catalog(Store(root/'state'),Config(root=root,data=root/'state'))
            item={'bangumiId':'9988','title':'测试作品','image':'https://mikanani.me/images/Bangumi/202610/poster.jpg?width=400&height=400&format=webp'}
            result=catalog.decorate(item)
            self.assertEqual(result['image'],'https://mikanani.me/images/Bangumi/202610/poster.jpg?width=400&format=webp')
            self.assertEqual(result['poster_url'],result['image'])
            self.assertIn('height=400',item['image'])
            foreign='https://image.tmdb.org/t/p/w500/poster.jpg?height=400'
            self.assertEqual(catalog.decorate({'image':foreign})['image'],foreign)

    def test_browse_reuses_public_material_without_exposing_whole_work_records(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);store=Store(root/'state');catalog=Catalog(store,Config(root=root,data=root/'state'))
            current=catalog.current();year,season=current['year'],current['season']
            store.cache_set(f'schedule:v2:{year}:{season}',{**current,'bangumis':[],'days':[],'source':'live'},60)
            work={'id':'catalog~89','title':'第二季','year':year,'release_season':season,
                  'air_date':f'{year}-04-12','status':'RELEASING','overview':'这里是经过确认的中文简介',
                  'provider_ids':{'tmdb':'441'},'tmdb_mapping':{'type':'tv','season':2},
                  'tmdb_id':441,'tmdb_season':2,'genres':['动画'],
                  'poster_url':'https://image.tmdb.org/t/p/w500/cover.jpg',
                  'backdrop_url':'https://image.tmdb.org/t/p/original/horizontal.jpg'}
            catalog.save_works([work,{**work,'id':'catalog~90','tmdb_link_conflict':True,'overview':'Japanese description only'}])
            store.cache_set('tmdb:artwork:v1:tv:441',{'backdrops':['https://image.tmdb.org/t/p/w1280/blocked.jpg'],
                            'excluded_backdrops':['https://image.tmdb.org/t/p/w1280/blocked.jpg']},60)
            result=catalog.browse_season()
            items={row['id']:row for row in result['works']}
            verified=items['catalog~89']
            self.assertEqual(verified['backdrop_url'],'https://image.tmdb.org/t/p/w1280/horizontal.jpg')
            self.assertEqual(verified['overviewZh'],work['overview'])
            self.assertEqual(verified['homePoster'],work['poster_url'])
            self.assertNotIn('provider_ids',verified)
            self.assertEqual(items['catalog~90']['backdrop_url'],'')
            self.assertEqual(items['catalog~90']['overviewZh'],'')
            self.assertEqual(items['catalog~90']['homePoster'],'')
            catalog.close()

    def test_local_cards_keep_exact_scope_and_validate_independent_scores(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);store=Store(root/'state');catalog=Catalog(store,Config(root=root,data=root/'state'))
            template={'title':'同名作品','mikan_id':'42','tmdb_id':55,
                      'provider_ids':{'bangumi':'100','tmdb':'55','mal':'555'},
                      'tmdb_mapping':{'type':'tv','season':1},
                      'ratings':{'bangumi':8.2,'tmdb':8.5,'mal':9.3},
                      'rating_details':{'bangumi':{'provider_id':'100'},'mal':{'provider_id':'999'}},
                      'backdrop_url':'https://image.tmdb.org/t/p/original/parent.jpg'}
            first={**template,'id':'catalog~1'}
            duplicate={**template,'id':'mikan:42'}
            second={**template,'id':'catalog~2','tmdb_mapping':{'type':'tv','season':2},
                    'provider_ids':{**template['provider_ids'],'bangumi':'200'}}
            store.cache_set('tmdb:artwork:v1:tv:55',{'backdrops':['/parent.jpg']},60)
            self.assertEqual([row['id'] for row in catalog.browse_unique([duplicate,first,second])],['catalog~1','catalog~2'])
            catalog.save_works([first,second])
            def upstream(*args,**kwargs):self.fail('local cards requested an upstream resource')
            catalog.fetch=upstream
            items=catalog.browse_cards(['catalog~2','catalog~1','42','unknown'])['works']
            self.assertEqual([row['id'] for row in items],['catalog~2','catalog~1'])
            self.assertEqual(items[0]['ratings'],{})
            self.assertEqual(items[0]['backdrop_url'],'')
            self.assertEqual(items[1]['ratings'],{'bangumi':8.2,'tmdb':8.5})
            with self.assertRaises(AppError):catalog.browse_cards(['catalog~1']*51)
            catalog.close()

    def test_seed_fallback_does_not_guess_unknown_weekday(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);(root/'seed').mkdir();store=Store(root/'state');config=Config(root=root,data=root/'state')
            catalog=Catalog(store,config);current=catalog.current()
            c=sqlite3.connect(root/'seed/catalog.sqlite');c.execute('CREATE TABLE works(id,mikan_id,title,year,season,weekday,payload)')
            for ident,day in [('known',4),('unknown',None)]:
                payload={'id':ident,'title':ident,'air_weekday':day}
                c.execute('INSERT INTO works VALUES(?,?,?,?,?,?,?)',(ident,'',ident,current['year'],current['season'],day,json.dumps(payload)))
            c.commit();c.close()
            def offline(*args,**kwargs):raise ProviderError()
            catalog.fetch=offline
            result=catalog.schedule();self.assertEqual(result['source'],'snapshot_fallback');self.assertTrue(result['source_notice'])
            self.assertEqual(sum(len(x['items']) for x in result['days']),1)
            self.assertEqual(len(result['bangumis']),2);self.assertEqual(result['unknownItems'][0]['id'],'unknown')


if __name__=='__main__':unittest.main()
