import datetime
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest import mock
from zoneinfo import ZoneInfo

from mikan115.catalog import Catalog
from mikan115.config import Config
from mikan115.errors import AppError,ProviderError
from mikan115.store import Store

_REAL_DATETIME = datetime.datetime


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
            catalog.metadata.status=lambda:{'tmdb_configured':True}
            catalog.artwork_cache.candidate_url=lambda *_:''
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
            store.cache_set('tmdb:v3:tv:441:2',{'poster_url':work['poster_url'],'backdrop_url':work['backdrop_url']},60)
            result=catalog.browse_season()
            items={row['id']:row for row in result['works']}
            verified=items['catalog~89']
            self.assertEqual(verified['backdrop_url'],'')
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
                      'provider_ids':{'bangumi':'100','tmdb':'55','mal':'555','anilist':'777'},
                      'tmdb_mapping':{'type':'tv','season':1},
                      'ratings':{'bangumi':8.2,'tmdb':8.5,'mal':9.3,'anilist':8.8},
                      'rating_details':{'bangumi':{'provider_id':'100'},'mal':{'provider_id':'999'},
                                        'anilist':{'provider_id':'777'}},
                      'backdrop_url':'https://image.tmdb.org/t/p/original/parent.jpg'}
            first={**template,'id':'catalog~1'}
            duplicate={**template,'id':'mikan:42'}
            second={**template,'id':'catalog~2','tmdb_mapping':{'type':'tv','season':2},
                    'provider_ids':{**template['provider_ids'],'bangumi':'200','anilist':'778'}}
            store.cache_set('tmdb:artwork:v1:tv:55',{'backdrops':['/parent.jpg']},60)
            self.assertEqual([row['id'] for row in catalog.browse_unique([duplicate,first,second])],['catalog~1','catalog~2'])
            catalog.save_works([first,second])
            def upstream(*args,**kwargs):self.fail('local cards requested an upstream resource')
            catalog.fetch=upstream
            items=catalog.browse_cards(['catalog~2','catalog~1','42','unknown'])['works']
            self.assertEqual([row['id'] for row in items],['catalog~2','catalog~1'])
            self.assertEqual(items[0]['ratings'],{})
            self.assertEqual(items[0]['backdrop_url'],'')
            self.assertEqual(items[1]['ratings'],{'bangumi':8.2,'tmdb':8.5,'anilist':8.8})
            self.assertEqual(items[1]['tmdb_id'],55)
            self.assertEqual(items[1]['external_url'],'https://anilist.co/anime/777')
            self.assertNotIn('provider_ids',items[1])
            with self.assertRaises(AppError):catalog.browse_cards(['catalog~1']*51)
            catalog.close()

    def test_browse_unifies_two_confirmed_catalogue_ids_but_keeps_conflicting_seasons(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);catalog=Catalog(Store(root/'state'),Config(root=root,data=root/'state'))
            ids={'bangumi':'513878','anilist':'195539'}
            seasonal={'id':'mikan:4120','tmdb_id':105248,'provider_ids':ids,'title':'赛博朋克：边缘行者 2',
                      'tmdb_mapping':{'status':'linked','type':'tv','id':105248,'season':2}}
            unverified={'id':'catalog~195539','provider_ids':{**ids,'tmdb':'326788'}}
            other_season={**unverified,'tmdb_id':105248,'provider_ids':{**ids,'tmdb':'105248'},
                          'tmdb_mapping':{**seasonal['tmdb_mapping'],'season':3}}
            self.assertEqual(catalog.browse_unique([seasonal,unverified]),[seasonal])
            conflicted={**unverified,'tmdb_link_conflict':True}
            self.assertEqual(catalog.browse_unique([seasonal,conflicted]),[seasonal])
            conflicting_subject={**conflicted,'provider_ids':{'bangumi':ids['bangumi']}}
            self.assertEqual(catalog.browse_unique([seasonal,conflicting_subject]),[seasonal,conflicting_subject])
            self.assertEqual(catalog.browse_unique([seasonal,other_season]),[seasonal,other_season])
            self.assertEqual(catalog.home_title(seasonal),seasonal['title'])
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

    def test_browse_does_not_require_the_mikan_schedule_feed(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);catalog=Catalog(Store(root/'state'),Config(root=root,data=root/'state'))
            current=catalog.current()
            catalog.save_works([{'id':'local-work','title':'本地目录作品','year':current['year'],
                                 'release_season':current['season'],'provider_ids':{},'media_type':'series'},
                                {'id':'live-action','title':'真人剧','year':current['year'],
                                 'release_season':current['season'],'provider_ids':{},'format':'LIVE_ACTION'}])
            catalog.schedule=lambda *args,**kwargs: (_ for _ in ()).throw(AssertionError('browse must not call schedule'))
            result=catalog.browse_season(current['year'],current['season'])
            self.assertEqual(result['source'],'catalog')
            self.assertEqual([row['id'] for row in result['works']],['local-work'])
            catalog.close()

    def test_browse_facts_keep_explicit_episode_and_source_popularity(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);catalog=Catalog(Store(root/'state'),Config(root=root,data=root/'state'))
            catalog.tmdb_scope=lambda work: ('tv','77',2,None)
            catalog.public_tmdb_data=lambda *args: {'status':'Returning Series','popularity':42.5,
                'seasons':[{'season_number':2,'episode_count':12}],
                'episodes':[{'season_number':2,'episode_number':1,'air_date':'2026-11-20'},
                            {'season_number':2,'episode_number':2,'air_date':'2026-12-02'}]}
            catalog.public_bangumi_data=lambda *args: {'collection':{'collect':99}}
            with mock.patch('mikan115.catalog.datetime.datetime') as clock:
                clock.now.return_value=_REAL_DATETIME(2026,12,1,tzinfo=ZoneInfo('Asia/Tokyo'))
                facts=catalog.browse_facts({'provider_ids':{'bangumi':'100'},'status':'NOT_YET_RELEASED',
                                            'air_date':'2026-11-01'})
            self.assertEqual(facts['aired_episodes'],1)
            self.assertEqual(facts['total_episodes'],12)
            self.assertEqual(facts['latest_air_date'],'2026-11-20')
            self.assertEqual(facts['popularity'],{'bangumi_collections':99})
            self.assertEqual(facts['status'],'UNKNOWN')
            catalog.close()

    def test_browse_facts_use_exact_last_episode_for_sparse_snapshot(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);catalog=Catalog(Store(root/'state'),Config(root=root,data=root/'state'))
            catalog.tmdb_scope=lambda work: ('tv','77',2,None)
            catalog.public_tmdb_data=lambda *args: {'seasons':[{'season_number':2,'episode_count':12}],
                'episodes':[{'season_number':2,'episode_number':2,'air_date':'2026-11-20'}],
                'last_episode_to_air':{'season_number':2,'episode_number':4,'air_date':'2026-11-25'}}
            catalog.public_bangumi_data=lambda *args: {}
            facts=catalog.browse_facts({'status':'HIATUS'})
            self.assertEqual(facts['aired_episodes'],4)
            self.assertEqual(facts['latest_air_date'],'2026-11-25')
            self.assertEqual(facts['status'],'HIATUS')
            catalog.close()

    def test_long_series_episode_endpoint_keeps_provider_page_bounded(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);catalog=Catalog(Store(root/'state'),Config(root=root,data=root/'state'))
            catalog.work=lambda ident,include_episodes=True: {
                'id':ident,'provider_ids':{'bangumi':'975'},'episodes':[]}
            catalog.tmdb_scope=lambda work: None
            catalog.browse_facts=lambda work: {'total_episodes':1200}
            def fetch(ident,offset,limit):
                self.assertEqual((ident,offset,limit),('975',984,24))
                catalog.store.cache_set(catalog.public_overview.episode_page_key(ident,offset,limit),{
                    'id':975,'offset':offset,'limit':limit,'total':1200,
                    'episodes':[{'episode_number':offset+1,'title':'第 '+str(offset+1)+' 集'}]},60)
            catalog.public_overview.fetch_episode_page=fetch
            initial=catalog.work_episodes('catalog~one-piece',page=42,page_size=24)
            self.assertTrue(initial['refreshing'])
            self.assertEqual(initial['total'],1200)
            self.assertTrue(initial['has_more'])
            self.assertTrue(initial['incomplete'])
            self.assertEqual(initial['episodes'],[])
            catalog.close()
            result=catalog.work_episodes('catalog~one-piece',page=42,page_size=24)
            self.assertEqual(result['episodes'][0]['episode_number'],985)
            self.assertEqual(result['total'],1200)
            self.assertTrue(result['has_more'])
            self.assertEqual(result['source'],'bangumi')

    def test_long_series_without_cached_count_reports_unknown_and_refresh_state(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);catalog=Catalog(Store(root/'state'),Config(root=root,data=root/'state'))
            catalog.work=lambda ident,include_episodes=True:{'id':ident,'provider_ids':{'bangumi':'975'},'episodes':[]}
            catalog.tmdb_scope=lambda work:None
            catalog.browse_facts=lambda work:{}
            def unavailable(*args,**kwargs):raise ProviderError('UPSTREAM_UNAVAILABLE','暂不可用')
            catalog.public_overview.fetch_episode_page=unavailable
            pending=catalog.work_episodes('catalog~one-piece',page=1,page_size=24)
            self.assertIsNone(pending['total'])
            self.assertTrue(pending['refreshing'])
            self.assertTrue(pending['has_more'])
            self.assertTrue(pending['incomplete'])
            self.assertEqual(pending['episodes'],[])
            catalog.close()
            unavailable_result=catalog.work_episodes('catalog~one-piece',page=1,page_size=24)
            self.assertIsNone(unavailable_result['total'])
            self.assertFalse(unavailable_result['refreshing'])
            self.assertFalse(unavailable_result['has_more'])
            self.assertTrue(unavailable_result['incomplete'])
            self.assertEqual(unavailable_result['episodes'],[])

    def test_long_series_refetches_empty_cached_v0_page_when_subject_has_larger_count(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);store=Store(root/'state');catalog=Catalog(store,Config(root=root,data=root/'state'))
            catalog.work=lambda ident,include_episodes=True:{'id':ident,'provider_ids':{'bangumi':'975'},'episodes':[]}
            catalog.tmdb_scope=lambda work:None
            catalog.browse_facts=lambda work:{'total_episodes':1155}
            store.cache_set(catalog.public_overview.detail_key('975'),{'id':975,'eps_count':1155},3600)
            store.cache_set(catalog.public_overview.episode_page_key('975',0,24),{
                'id':975,'offset':0,'limit':24,'total':0,'source':'v0','episodes':[]},3600)
            store.cache_set('bangumi:episodes-backoff:975',True,900)
            def refresh(ident,offset,limit,**kwargs):
                self.assertEqual((ident,offset,limit,kwargs.get('minimum')),('975',0,24,1155))
                store.cache_set(catalog.public_overview.episode_page_key(ident,offset,limit),{
                    'id':975,'offset':offset,'limit':limit,'total':1155,'source':'v0',
                    'episodes':[{'episode_number':n,'title':f'第 {n} 集'} for n in range(1,25)]},3600)
            catalog.public_overview.fetch_episode_page=refresh
            pending=catalog.work_episodes('catalog~one-piece',page=1,page_size=24)
            self.assertEqual(pending['total'],1155)
            self.assertTrue(pending['has_more'])
            self.assertTrue(pending['refreshing'])
            self.assertTrue(pending['incomplete'])
            catalog.close()
            result=catalog.work_episodes('catalog~one-piece',page=1,page_size=24)
            self.assertEqual(result['total'],1155)
            self.assertEqual([row['episode_number'] for row in result['episodes']],list(range(1,25)))
            self.assertFalse(result['refreshing'])
            self.assertFalse(result['incomplete'])

    def test_long_series_keeps_continuation_beyond_truncated_legacy_index(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);catalog=Catalog(Store(root/'state'),Config(root=root,data=root/'state'))
            catalog.work=lambda ident,include_episodes=True:{'id':ident,'provider_ids':{'bangumi':'975'}}
            overview=catalog.public_overview
            overview.store.cache_set(overview.episode_page_key('975',984,24),{'id':975,'total':1000,
                'episodes':[{'episode_number':number} for number in range(985,1001)]},60)
            overview.store.cache_set(overview.episode_page_key('975',1008,24),{'id':975,'total':1155,'episodes':[]},60)
            overview.store.cache_set('bangumi:episodes-backoff:975',True,60)
            partial=catalog.work_episodes('catalog~one-piece',page=42,page_size=24)
            self.assertTrue(partial['incomplete'])
            self.assertTrue(partial['has_more'])
            self.assertEqual((partial['episodes'][-1]['episode_number'],partial['total']),(1000,1155))
            catalog.close()


if __name__=='__main__':unittest.main()
