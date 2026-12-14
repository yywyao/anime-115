"""Private UI preview using artificial fixtures. Never talks to real providers."""
import argparse,datetime,json,pathlib,sqlite3,sys,tempfile,threading,time,urllib.parse
root=pathlib.Path(__file__).resolve().parents[1];sys.path.insert(0,str(root))
from mikan115.alist import Alist
from mikan115.catalog import Catalog
from mikan115.config import Config
from mikan115.pan115 import Pan115
from mikan115.server import Application,Server,Handler
from mikan115.store import Store
from tests.mock_services import State,MockServer,LocalOnlyHTTP,COOKIE

FIXTURE_IMAGES={
    '/ui-fixture/poster.svg':b'''<svg xmlns="http://www.w3.org/2000/svg" width="600" height="900" viewBox="0 0 600 900">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#111827"/><stop offset=".55" stop-color="#4338ca"/><stop offset="1" stop-color="#c026d3"/></linearGradient></defs>
<rect width="600" height="900" fill="url(#g)"/><circle cx="470" cy="170" r="190" fill="#f0abfc" opacity=".18"/>
<path d="M80 650L300 250L520 650Z" fill="#e0e7ff" opacity=".12"/><text x="60" y="735" fill="#fff" font-family="sans-serif" font-size="54" font-weight="700">AVE</text>
<text x="60" y="800" fill="#fff" font-family="sans-serif" font-size="54" font-weight="700">MUJICA</text><text x="62" y="850" fill="#ddd6fe" font-family="sans-serif" font-size="24">ISOLATED ARTWORK FIXTURE</text>
</svg>''',
    '/ui-fixture/backdrop.svg':b'''<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop stop-color="#020617"/><stop offset=".55" stop-color="#312e81"/><stop offset="1" stop-color="#86198f"/></linearGradient></defs>
<rect width="1280" height="720" fill="url(#g)"/><circle cx="1040" cy="150" r="280" fill="#f0abfc" opacity=".16"/>
<circle cx="210" cy="650" r="360" fill="#818cf8" opacity=".12"/><path d="M0 620L420 80L760 620Z" fill="#fff" opacity=".05"/>
<text x="74" y="560" fill="#fff" font-family="sans-serif" font-size="72" font-weight="700">AVE MUJICA</text>
<text x="78" y="612" fill="#e9d5ff" font-family="sans-serif" font-size="28">LOCAL BACKDROP / NO RESOURCE REQUIRED</text>
</svg>''',
    '/ui-fixture/still.svg':b'''<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="720" viewBox="0 0 1280 720">
<rect width="1280" height="720" fill="#111827"/><rect x="80" y="80" width="1120" height="560" rx="24" fill="#1f2937"/>
<circle cx="640" cy="340" r="128" fill="#a21caf" opacity=".7"/><path d="M380 560L640 220L900 560Z" fill="#e9d5ff" opacity=".24"/>
<text x="400" y="625" fill="#f5f3ff" font-family="sans-serif" font-size="38" font-weight="700">EPISODE STILL FIXTURE</text>
</svg>'''
}

CACHED_WORK_ID='catalog~213805'
CACHED_MIKAN_ID='4098'
MOVIE_WORK_ID='catalog~movie-ave-mujica'
MOVIE_MIKAN_ID='914'
CACHED_HOME_BACKDROP='https://image.tmdb.org/t/p/original/ht6WUmez8cFbwlrFmGdjbYyn3RG.jpg'
CACHED_DETAIL_BACKDROP='https://image.tmdb.org/t/p/w1280/ht6WUmez8cFbwlrFmGdjbYyn3RG.jpg'
CACHED_POSTER='https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/bx186497-uwPrNPphXvjP.jpg'
CACHED_EPISODE_STILL='https://artworks.thetvdb.com/banners/v4/episode/11367454/screencap/69cbb8bdaf313.jpg'

class PreviewCatalog(Catalog):
    """Inject same-origin synthetic artwork after the real presentation chain."""
    def __init__(self,store,config,http=None,metadata=None,*,clock=None,cached_resource_demo=False,
                 movie_demo=False,artwork_timeout_demo=False):
        super().__init__(store,config,http,metadata,clock=clock)
        self.cached_resource_demo=cached_resource_demo
        self.movie_demo=movie_demo
        self.artwork_timeout_demo=artwork_timeout_demo

    def current(self):
        if self.cached_resource_demo:return {'year':2026,'season':'秋'}
        return super().current()

    def _fixture(self,work):
        if self.movie_demo:
            return str((work or {}).get('id') or '').startswith(MOVIE_WORK_ID)
        if self.cached_resource_demo:
            return str((work or {}).get('id') or '').startswith(CACHED_WORK_ID)
        return str((work or {}).get('id') or '').startswith('catalog~fixture')

    def _with_fixture_art(self,data,*,detail=False):
        if self.movie_demo:
            posters=['/ui-fixture/poster.svg']
            backdrops=['/ui-fixture/backdrop.svg']
        elif self.cached_resource_demo:
            posters=['/ui-fixture/missing-poster.svg',CACHED_POSTER]
            backdrops=['/ui-fixture/missing-backdrop.svg',CACHED_DETAIL_BACKDROP if detail else CACHED_HOME_BACKDROP]
        elif self.artwork_timeout_demo:
            posters=['/ui-fixture/missing-poster.svg','/ui-fixture/poster.svg']
            backdrops=['/ui-fixture/hang-backdrop.svg','/ui-fixture/backdrop.svg']
        else:
            posters=['/ui-fixture/missing-poster.svg','/ui-fixture/poster.svg']
            backdrops=['/ui-fixture/missing-backdrop.svg','/ui-fixture/slow-backdrop.svg']
        poster_state={**(data.get('textlessPosterState') or {}),'candidate_urls':posters,
                      'candidate_sources':{posters[-1]:'ISOLATED_PREVIEW_FIXTURE'}}
        backdrop_state={**(data.get('textlessBackdropState') or {}),'candidate_urls':backdrops,
                        'candidate_sources':{backdrops[-1]:'ISOLATED_PREVIEW_FIXTURE'}}
        detail={**(data.get('detail_artwork') or {}),'backdrops':backdrops}
        return {**data,'homePoster':posters[0],'homePosterFallback':posters[-1],
                'poster_candidates':posters,'backdrop_candidates':backdrops,
                'backdrop_url':backdrops[0],'textlessBackdrop':backdrops[0],
                'textlessPosterState':poster_state,
                'textlessBackdropState':backdrop_state,'detail_artwork':detail}

    def home_presentation(self,work,*args,**kwargs):
        data=super().home_presentation(work,*args,**kwargs)
        return self._with_fixture_art(data) if self._fixture(work) else data

    def detail_artwork(self,work):
        data=super().detail_artwork(work)
        return self._with_fixture_art(data,detail=True) if self._fixture(work) else data

    def present_detail(self,work,*,include_episodes=True):
        data=super().present_detail(work,include_episodes=include_episodes)
        return self._with_fixture_art(data,detail=True) if self._fixture(data) else data

    def episode_artwork_projection(self,work,episodes):
        data=super().episode_artwork_projection(work,episodes)
        if self.artwork_timeout_demo and self._fixture(work):
            result=[]
            for item in data:
                value=dict(item)
                if value.get('season_number')==2 and value.get('episode_number')==1:
                    value.update(still_candidates=['/ui-fixture/hang-still.svg','/ui-fixture/still.svg'],
                                 still_url='',still_state='UNFETCHED',still_is_episode=True,
                                 still_source='isolated_preview_fixture')
                result.append(value)
            return result
        if not (self.cached_resource_demo and self._fixture(work)):return data
        result=[]
        for item in data:
            value=dict(item)
            if value.get('season_number')==1 and value.get('episode_number')==1:
                value.update(still_candidates=['/ui-fixture/missing-still.svg',CACHED_EPISODE_STILL],
                             still_url='',still_state='UNFETCHED',still_is_episode=True,
                             still_source='tvdb_anizip_public_sample')
            else:
                value.update(still_candidates=[],still_url='',still_state='NO_STILL',
                             still_is_episode=False,still_source='')
            result.append(value)
        return result

p=argparse.ArgumentParser()
p.add_argument('--port',type=int,default=18788)
p.add_argument('--test-account',action='store_true')
p.add_argument('--fail-config-once',action='store_true')
p.add_argument('--following-demo',action='store_true')
p.add_argument('--resource-demo',action='store_true')
p.add_argument('--cached-resource-demo',action='store_true')
p.add_argument('--combined-episode-demo',action='store_true')
p.add_argument('--movie-demo',action='store_true')
p.add_argument('--rss-state-demo',action='store_true')
p.add_argument('--artwork-timeout-demo',action='store_true')
p.add_argument('--calendar-artwork-demo',action='store_true')
p.add_argument('--interaction-demo',action='store_true')
a=p.parse_args()
cached_demo=a.cached_resource_demo or a.combined_episode_demo or a.movie_demo
cached_title=('[公开缓存测试组] Ave Mujica [CHS-JP] [1080p]'
              if a.movie_demo else
              '[公开缓存测试组] 冰之城墙 S01E02-E03 [简日][1080p]'
              if a.combined_episode_demo else
              '[公开缓存测试组] 冰之城墙 S01E01 [简日][1080p]')
cached_reference='e'*40 if a.movie_demo else 'd'*40
cached_mikan_id=MOVIE_MIKAN_ID if a.movie_demo else CACHED_MIKAN_ID
with tempfile.TemporaryDirectory(prefix='mikan115-ui-',dir=root.parent) as temp:
    state=State();mock=MockServer(state).start()
    state.following_demo=a.following_demo or a.resource_demo or cached_demo
    state.resource_demo=a.resource_demo
    if a.resource_demo or cached_demo:state.rss_items=[]
    if cached_demo:
        state.bangumi_pages['/Home/Bangumi/'+cached_mikan_id]=(
            '<p class="bangumi-title">'+('Ave Mujica' if a.movie_demo else '冰之城墙')+'</p>'
            '<div class="subgroup-text" id="7"><a class="text-muted">公开缓存测试组</a>'
            '<table><tr data-magnet="magnet:?xt=urn:btih:'+cached_reference+'">'
            '<td><a class="magnet-link-wrap" href="/Home/Episode/'+cached_reference+'">'
            +cached_title+'</a></td>'
            '<td>1 MB</td><td>2026/11/26</td></tr></table></div>'
        )
    if a.following_demo:state.rss_items=[{'hash':'a'*40,'title':'[测试字幕组] 测试动漫 S02E01 [简日][1080p]'}]
    config=Config(root=root,data=pathlib.Path(temp),mikan_url=mock.base,alist_url=mock.base,
                  alist_password='artificial-alist-password',setup_token='ui-preview-setup-token',
                  alist_managed=True,sonarr_managed=True,sonarr_url=mock.base,
                  sonarr_api_key='artificial-sonarr-api-key-123456')
    store=Store(config.data);alist=Alist(config,store,LocalOnlyHTTP(3))
    catalog=PreviewCatalog(store,config,LocalOnlyHTTP(3),cached_resource_demo=cached_demo,
                           movie_demo=a.movie_demo,artwork_timeout_demo=a.artwork_timeout_demo)
    catalog.seed=pathlib.Path(temp)/'nonexistent-seed.sqlite'
    pan=lambda ck:Pan115(ck,LocalOnlyHTTP(3),my_base=mock.base+'/115-user',web_base=mock.base+'/115-web',offline_base=mock.base+'/115-offline')
    app=Application(config,store=store,alist=alist,pan_factory=pan,catalog=catalog)
    app.rss.feeds.http=LocalOnlyHTTP(3);app.updates.http=LocalOnlyHTTP(3)
    if a.artwork_timeout_demo:
        calendar_list=app.release_calendar.list
        def fixture_calendar_list(*args,**kwargs):
            data=calendar_list(*args,**kwargs)
            for event in data.get('events',[]):
                if str(event.get('work_id') or '').startswith('catalog~fixture'):
                    event.update(background='/ui-fixture/hang-backdrop.svg',
                                 backdrop_candidates=['/ui-fixture/hang-backdrop.svg',
                                                      '/ui-fixture/backdrop.svg'])
            return data
        app.release_calendar.list=fixture_calendar_list
    if a.calendar_artwork_demo:
        calendar_list=app.release_calendar.list
        def cached_calendar_list(*args,**kwargs):
            data=calendar_list(*args,**kwargs)
            for event in data.get('events',[]):
                if event.get('work_id')==CACHED_WORK_ID:
                    event.update(background=CACHED_DETAIL_BACKDROP,
                                 backdrop_candidates=[CACHED_DETAIL_BACKDROP])
            return data
        app.release_calendar.list=cached_calendar_list
    if cached_demo:
        from mikan115 import releases,rss_preview_local
        title=cached_title
        release=releases.parse(title)
        release['group_id']='7'
        rows=[{'resource':{'title':title,'infohash':cached_reference,'resourceHash':cached_reference,
                           'mikan_reference':cached_reference,'provider':'mikan','sources':['mikan'],
                           'subgroupId':'7','subgroupName':'公开缓存测试组'},
               'release':release}]
        if not rss_preview_local.save(app.batch.resource_finder,cached_mikan_id,rows):
            raise RuntimeError('failed to seed isolated RSS preview cache')
    if a.test_account:
        from tests.test_metadata_and_loading import TMDBHTTP
        catalog.metadata.http=TMDBHTTP()
        app.auth.create_user('ui_admin','ui-test-password-2026',admin=True,first=True,setup_token=config.setup_token)
        app.workflow.bind(COOKIE)
        catalog.seed=pathlib.Path(temp)/'fixture-catalog.sqlite'
        db=sqlite3.connect(catalog.seed)
        db.execute('CREATE TABLE works(id TEXT PRIMARY KEY,mikan_id,title,year,season,weekday,payload)')
        if a.movie_demo:
            fixture={'id':MOVIE_WORK_ID,'canonical_id':MOVIE_WORK_ID,'mikan_id':MOVIE_MIKAN_ID,
                     'title':'Ave Mujica','title_zh':'Ave Mujica','series_title':'Ave Mujica',
                     'year':2026,'defaultSeason':None,'display_season':None,'air_weekday':4,
                     'format':'MOVIE','media_type':'movie','origin_country':['JP'],'status':'RELEASED',
                     'air_date':'2026-10-01','latest_air_date':'2026-10-01','genres':['音乐','悬疑'],
                     'overview_zh':'使用独立剧场版夹具验证无集号资源的本地入库与原地改名，不读取真实账号或生产配置。',
                     'overviewZh':'使用独立剧场版夹具验证无集号资源的本地入库与原地改名，不读取真实账号或生产配置。',
                     'poster_url':'/ui-fixture/poster.svg','image':'/ui-fixture/poster.svg',
                     'backdrop_url':'/ui-fixture/backdrop.svg',
                     'ratings':{'tmdb':8.6},'provider_ids':{'tmdb':'9914'},
                     'tmdb_id':9914,'tmdb_season':None,
                     'tmdb_mapping':{'status':'linked','type':'movie','id':9914},
                     'episodes':[]}
            seasons=['MOVIE']
        elif cached_demo:
            episode_start=(datetime.date(2026,10,1) if a.calendar_artwork_demo
                           else datetime.date(2026,4,2))
            fixture={'id':CACHED_WORK_ID,'canonical_id':CACHED_WORK_ID,'mikan_id':CACHED_MIKAN_ID,
                     'title':'冰之城墙','title_zh':'冰之城墙','series_title':'冰之城墙',
                     'year':2026,'defaultSeason':1,'display_season':1,'air_weekday':4,
                     'format':'TV','origin_country':['JP'],'status':'RELEASING',
                     'air_date':episode_start.isoformat(),
                     'latest_air_date':(episode_start+datetime.timedelta(days=7*13)).isoformat(),
                     'genres':['校园','恋爱'],
                     'overview_zh':'使用公开作品身份和公开图片候选进行隔离浏览器验收，不读取真实账号、资源或生产配置。',
                     'overviewZh':'使用公开作品身份和公开图片候选进行隔离浏览器验收，不读取真实账号、资源或生产配置。',
                     'poster_url':CACHED_POSTER,'image':CACHED_POSTER,'backdrop_url':CACHED_HOME_BACKDROP,
                     'ratings':{'tmdb':8.2},'provider_ids':{'tmdb':'283428','anilist':'186497'},
                     'tmdb_id':283428,'tmdb_season':1,
                     'tmdb_mapping':{'status':'linked','type':'tv','id':283428,'season':1},
                     'episodes':[{'id':11367454+number-1,'season_number':1,'episode_number':number,
                                  'title':f'第 {number} 集',
                                  'air_date':(episode_start+datetime.timedelta(days=7*(number-1))).isoformat()}
                                 for number in range(1,15)]}
            seasons=['秋']
        else:
            fixture={'id':'catalog~fixture','canonical_id':'catalog~fixture','mikan_id':'236','bangumiId':'236','title':'Ave Mujica','title_zh':'Ave Mujica','series_title':'Ave Mujica','year':2026,'defaultSeason':2,'display_season':2,'air_weekday':4,
                     'format':'TV','origin_country':['JP'],'status':'RELEASING','air_date':'2026-10-01','latest_air_date':'2026-10-01','genres':['悬疑','音乐'],
                     'overview_zh':'一支失去旧身份的乐队重新登台。这里使用完全合成的隔离预览资料，不读取真实账号、资源或生产配置。',
                     'overviewZh':'一支失去旧身份的乐队重新登台。这里使用完全合成的隔离预览资料，不读取真实账号、资源或生产配置。',
                     'poster_url':'https://mikanani.me/images/Bangumi/202610/c2a75f6a.jpg?width=400&format=webp',
                     'image':'https://mikanani.me/images/Bangumi/202610/c2a75f6a.jpg?width=400&format=webp',
                     'backdrop_url':CACHED_HOME_BACKDROP,
                     'ratings':{'tmdb':8.6,'bangumi':7.4,'mal':8.42},'provider_ids':{'mal':'64534','bangumi':'665390'},
                     'rating_details':{'tmdb':{'provider_id':'77','season_number':2,'episode_number':None},
                                       'bangumi':{'provider_id':'665390'}},
                     'tmdb_id':77,'tmdb_season':2,'tmdb_mapping':{'status':'linked','type':'tv','id':77,'season':2},
                     'episodes':[{'id':1,'season_number':2,'episode_number':1,'title':'验收首集','air_date':'2026-10-01','overview':'测试剧集资料。'}]}
            if a.resource_demo:fixture['episodes']=[{'id':number,'season_number':2,'episode_number':number,'title':f'验收第 {number} 集','air_date':'2026-10-01'} for number in range(1,9)]
            seasons=['秋','夏']
        fixture_count=3 if a.interaction_demo and not cached_demo and not a.movie_demo else 1
        for season in seasons:
            for index in range(fixture_count):
                value={**fixture,'id':'catalog~fixture'+season,'canonical_id':'catalog~fixture'+season}
                if cached_demo:
                    value={**fixture}
                elif index:
                    suffix=f'{season}-{index+1}'
                    bangumi_id=str(665390+index)
                    tmdb_id=77+index
                    value.update(id='catalog~fixture-'+suffix,canonical_id='catalog~fixture-'+suffix,
                                 mikan_id=str(236+index),title=f"{fixture['title']} {index+1}",
                                 title_zh=f"{fixture['title_zh']} {index+1}",
                                 series_title=f"{fixture['series_title']} {index+1}",
                                 bangumiId=bangumi_id,
                                 provider_ids={**fixture['provider_ids'],'bangumi':bangumi_id,'tmdb':str(tmdb_id)},
                                 rating_details={**fixture['rating_details'],
                                                 'tmdb':{'provider_id':str(tmdb_id),'season_number':2,'episode_number':None},
                                                 'bangumi':{'provider_id':bangumi_id}},
                                 tmdb_id=tmdb_id,
                                 tmdb_mapping={**fixture['tmdb_mapping'],'id':tmdb_id})
                    if index==1:
                        value.update(ratings={**fixture['ratings'],'anilist':8.1},
                                     provider_ids={**value['provider_ids'],'anilist':'186497'},
                                     rating_details={**value['rating_details'],
                                                     'anilist':{'provider_id':'186497'}},
                                     external_url='https://anilist.co/anime/186497')
                db.execute('INSERT INTO works VALUES(?,?,?,?,?,?,?)',(value['id'],value['mikan_id'],value['title'],2026,season,4,json.dumps(value,ensure_ascii=False)))
        db.commit();db.close()
        if a.cached_resource_demo:
            finder=app.batch.resource_finder
            selection=finder.episode_selection(fixture,1,1)
            scope=['episode-v1',selection.number,selection.season,selection.local_number,list(selection.known_numbers)]
            page=rss_preview_local.visible(finder,CACHED_MIKAN_ID,selection)
            if not page:
                raise RuntimeError('failed to build isolated cached episode preview')
            page.update(episode_scope=scope,preview_complete=True,
                        episode_current_items=page['items'],episode_previous_items=[])
            target=finder.preview_cache.episode_target('mikan',CACHED_MIKAN_ID,CACHED_WORK_ID,scope)
            if not finder.preview_cache.put('mikan',CACHED_MIKAN_ID,page,scope=scope,
                                            generation=target['generation']):
                raise RuntimeError('failed to seed isolated episode preview cache')
            finder.preview_cache.episode_progress(
                target,complete=True,outcome='ready',delay=finder.preview_cache.TTL)
        logo_scope='movie:9914' if a.movie_demo else 'tv:283428' if cached_demo else 'tv:77'
        catalog.seed.with_name('tmdb-logo-scopes.json').write_text(json.dumps({'series':{logo_scope:{'generic':['/ja.png']}}}),encoding='utf-8')
        def finish_tasks():
            published=False
            while not app.stop_event.wait(.5):
                with state.lock:
                    if a.resource_demo and not published and store.one('SELECT count(*) n FROM subscriptions WHERE removed=0')['n']>0:
                        state.rss_items=[
                            {'hash':'1'*40,'title':'[测试字幕组] 动画 S02E05 [简日][1080p]'},
                            {'hash':'2'*40,'title':'[第二字幕组] 动画 S02E06 [简日][1080p]'},
                            {'hash':'3'*40,'title':'[测试字幕组] 动画 S02E07 [简日][720p]'},
                            {'hash':'4'*40,'title':'[测试字幕组] 动画 S02E08 [繁日][1080p]'},
                        ]
                        with store.transaction() as db:
                            db.execute('UPDATE subscriptions SET last_polled=?',(time.time()-61,))
                        published=True
                    if a.following_demo and store.one('SELECT count(*) n FROM subscriptions WHERE removed=0')['n']>0:
                        state.rss_items=[{'hash':'b'*40,'title':'[测试字幕组] 测试动漫 S02E02 [简日][1080p]'}, {'hash':'c'*40,'title':'[第二字幕组] 测试动漫 S02E02 [简中][1080p]'}, {'hash':'d'*40,'title':'[测试字幕组] 测试动漫 S02E02 [繁日][720p]'}]
                    state.complete()
                    # Keep the artificial file identity/episode aligned with the selected
                    # fixture release, including batch selection and RSS resource demos.
                    from mikan115 import releases
                    for task in store.all("SELECT * FROM transfers WHERE state IN ('CLOUD_DOWNLOADING','WAITING_FILES')"):
                        parsed=releases.parse(task['title'])
                        items=state.files.get(task['task_cid'],[])
                        if a.movie_demo and not parsed['episodes']:
                            video=task['title'] if task['title'].lower().endswith('.mp4') else task['title']+'.mp4'
                            stem=video.rsplit('.',1)[0]
                            names=[video,stem+'.chs-jp.ass',stem+'.cht-jp.ass']
                            default_names={'show.S02E02.mp4','episode-01.mp4'}
                            existing=next((item for item in items if item['name'] in default_names),None)
                            if existing is not None:
                                existing['name']=names[0]
                            elif not any(item['name']==names[0] for item in items):
                                items.append({'name':names[0],'size':8238,'is_dir':False,'fid':'103001'})
                            for fid,name in zip(('103002','103003'),names[1:]):
                                if not any(item['name']==name for item in items):
                                    items.append({'name':name,'size':8238,'is_dir':False,'fid':fid})
                        elif a.combined_episode_demo and len(parsed['episodes'])==2:
                            video=task['title'] if task['title'].lower().endswith('.mkv') else task['title']+'.mkv'
                            stem=video.rsplit('.',1)[0]
                            names=[video,stem+'.chs-jp.ass',stem+'.cht-jp.ass']
                            default_names={'show.S02E02.mp4','episode-01.mp4'}
                            existing=next((item for item in items if item['name'] in default_names),None)
                            if existing is not None:
                                existing['name']=names[0]
                            elif not any(item['name']==names[0] for item in items):
                                items.append({'name':names[0],'size':8238,'is_dir':False,'fid':'102001'})
                            for fid,name in zip(('102002','102003'),names[1:]):
                                if not any(item['name']==name for item in items):
                                    items.append({'name':name,'size':8238,'is_dir':False,'fid':fid})
                        elif len(parsed['episodes'])==1:
                            episode=parsed['episodes'][0];season=parsed['season'] if parsed['season'] is not None else 2
                            for item in items:
                                if item['name'] in {'show.S02E02.mp4','episode-01.mp4'}:item['name']=f'fixture.S{season:02d}E{episode:02d}.mp4'
        threading.Thread(target=finish_tasks,daemon=True).start()
    class PreviewHandler(Handler):
        config_failed=False
        def do_GET(self):
            fixture_path=self.path.split('?',1)[0]
            if a.cached_resource_demo and a.rss_state_demo and fixture_path=='/api/resource-search':
                query=urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                work_id=query.get('work_id',[''])[0]
                source=query.get('source',[''])[0]
                episode=query.get('episode',[''])[0]
                season=query.get('season',[''])[0]
                if (work_id==CACHED_WORK_ID and source=='mikan' and season=='1'
                        and episode in {'2','3'}):
                    self.session()
                    base={'items':[],'page':1,'more':False,'source':'mikan','groups':[],
                          'preview_scope':'episode','preview_pending':False,
                          'preview_complete':True,'preview_cached':False}
                    if episode=='2':
                        return self.send_json({**base,'status':{'mikan':'资源暂不可用'},
                                               'preview_outcome':'fetch_failed'})
                    return self.send_json({**base,'status':{},'preview_outcome':'empty'})
            if fixture_path=='/api/preview-diagnostics':
                with state.lock:calls=list(state.calls)
                rss_rows,_=rss_preview_local.load(app.batch.resource_finder,cached_mikan_id) if cached_demo else ([],None)
                rss_calls=sum(1 for method,path,_,_ in calls if path=='/RSS/Bangumi')
                summary=[{'method':method,'path':path,
                          'query':{key:values[0] for key,values in sorted(query.items())
                                   if key in {'bangumiId','subgroupid'}}}
                         for method,path,query,_ in calls]
                return self.send_json({'rss_bangumi_calls':rss_calls,'mock_calls':len(calls),
                                       'local_rss_rows':len(rss_rows),'calls':summary})
            if fixture_path.startswith('/ui-fixture/'):
                slow=fixture_path=='/ui-fixture/slow-backdrop.svg'
                if slow:time.sleep(1.5)
                hang=fixture_path in {'/ui-fixture/hang-backdrop.svg','/ui-fixture/hang-still.svg'}
                if hang:time.sleep(60)
                fallback='/ui-fixture/still.svg' if fixture_path=='/ui-fixture/hang-still.svg' else '/ui-fixture/backdrop.svg'
                raw=FIXTURE_IMAGES.get(fallback if slow or hang else fixture_path)
                if raw is None:
                    self.send_response(404);self.headers_common();self.send_header('Content-Length','0')
                    self.end_headers();return
                self.send_response(200);self.headers_common();self.send_header('Content-Type','image/svg+xml')
                self.send_header('Cache-Control','no-store');self.send_header('Content-Length',str(len(raw)))
                self.end_headers();self.wfile.write(raw);return
            if a.fail_config_once and self.path.split('?',1)[0]=='/api/auth/config' and not type(self).config_failed:
                type(self).config_failed=True
                raw=b'artificial-invalid-json-response'
                self.send_response(503);self.headers_common();self.send_header('Content-Type','text/plain')
                self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
            return super().do_GET()
    server=Server(('127.0.0.1',a.port),app);server.RequestHandlerClass=PreviewHandler;app.start_worker()
    print('ISOLATED_MOCK_PREVIEW_READY',a.port,flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:server.server_close();app.close();mock.close()
