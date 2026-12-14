"""Server-side TMDB configuration and public metadata; credentials never leave the server."""
import json
import re
import time
import urllib.parse

from .errors import AppError,ProviderError
from .http_client import HTTP, retry_after_seconds
from .presentation import chinese, without_first_season

class Metadata:
    RATE_LIMIT_KEY='tmdb:provider-cooldown:v1'

    def __init__(self,store,http=None,base='https://api.themoviedb.org/3'):
        self.store=store;self.http=http or HTTP(timeout=5);self.base=base.rstrip('/')

    def credential(self):
        value=self.store.setting('tmdb_credentials')
        return self.store.decrypt(value) if value else ''

    def status(self):
        return {'tmdb_configured':bool(self.store.setting('tmdb_credentials')),
                'updated_at':self.store.setting('tmdb_credentials_updated_at')}

    def call(self,path,query=None,*,credential=None):
        value=self.credential() if credential is None else credential
        if not value:raise AppError('TMDB_NOT_CONFIGURED','请先填写 TMDB API',409)
        if not path.startswith('/') or '..' in path:raise AppError('INVALID_METADATA_PATH','请求无效')
        blocked=self.store.cache_get(self.RATE_LIMIT_KEY) if credential is None else None
        if isinstance(blocked,(int,float)) and blocked>time.time():
            error=ProviderError('TMDB_RATE_LIMITED','TMDB 请求已延后')
            error.provider_status=429
            error.retry_after=str(int(blocked-time.time())+1)
            raise error
        args=dict(query or {});headers={}
        if re.fullmatch(r'[a-fA-F0-9]{32}',value):args['api_key']=value
        else:headers['Authorization']='Bearer '+value
        url=self.base+path+('?' + urllib.parse.urlencode(args) if args else '')
        try:result=self.http.json('GET',url,headers=headers)
        except AppError as exc:
            error=ProviderError('TMDB_UNAVAILABLE','TMDB 连接失败，请检查 API 后重试')
            error.provider_status=getattr(exc,'provider_status',None)
            error.retry_after=getattr(exc,'retry_after',None)
            if error.provider_status==429 and credential is None:
                delay=retry_after_seconds(error.retry_after)
                self.store.cache_set(self.RATE_LIMIT_KEY,time.time()+delay,delay)
            raise error from None
        if result.get('success') is False:raise ProviderError('TMDB_AUTH_FAILED','TMDB API 无效')
        return result

    def configure(self,value,*,clear=False):
        if clear:
            self.store.set_setting('tmdb_credentials','');self.store.set_setting('tmdb_credentials_updated_at',str(time.time()))
            return self.status()
        if not isinstance(value,str):raise AppError('INVALID_TMDB_CREDENTIAL','TMDB API 格式无效')
        value=value.strip()
        if not value:return self.status()
        if len(value)>4096 or any(ord(x)<33 or ord(x)==127 for x in value):
            raise AppError('INVALID_TMDB_CREDENTIAL','TMDB API 格式无效')
        if not re.fullmatch(r'[a-fA-F0-9]{32}',value) and not re.fullmatch(r'[A-Za-z0-9_\-.]{32,4096}',value):
            raise AppError('INVALID_TMDB_CREDENTIAL','TMDB API 格式无效')
        data=self.call('/authentication',credential=value)
        if data.get('success') is not True:raise ProviderError('TMDB_AUTH_FAILED','TMDB API 无效')
        self.store.set_setting('tmdb_credentials',self.store.encrypt(value))
        self.store.set_setting('tmdb_credentials_updated_at',str(time.time()))
        return self.status()

    @staticmethod
    def image(path,size='w500'):
        return 'https://image.tmdb.org/t/p/'+size+path if isinstance(path,str) and path.startswith('/') else ''

    @staticmethod
    def artwork_url(value,size='original'):
        if not isinstance(value,str):return ''
        url=urllib.parse.urlsplit(value)
        path=url.path
        if url.scheme or url.netloc:
            if url.scheme!='https' or url.netloc!='image.tmdb.org' or url.query or url.fragment:return ''
            match=re.fullmatch(r'/t/p/[^/]+(/[^/]+\.(?:jpg|jpeg|png|webp|svg))',path,re.I)
            path=match[1] if match else ''
        if not re.fullmatch(r'/[A-Za-z0-9_-]+\.(?:jpg|jpeg|png|webp|svg)',path,re.I):return ''
        return Metadata.image(path,size)

    @classmethod
    def select_artwork(cls,data,*,legacy_backdrop=''):
        """Keep text-free landscape backdrops and explicitly Japanese title logos."""
        images=data.get('images') or data
        def language(row):return row.get('iso_639_1',row.get('language'))
        def rank(row):
            def number(key):
                try:return float(row.get(key) or 0)
                except (TypeError,ValueError):return 0
            return (number('width')>=1280,number('vote_average'),number('vote_count'),number('width'))
        backdrops=[]
        for row in sorted((r for r in images.get('backdrops',[]) if isinstance(r,dict)),key=rank,reverse=True):
            try:landscape=float(row.get('width') or 0)>float(row.get('height') or 0)>0 and float(row.get('aspect_ratio') or float(row['width'])/float(row['height']))>=1.4
            except (TypeError,ValueError,KeyError,ZeroDivisionError):landscape=False
            if language(row) not in {None,'','null'} or not landscape:continue
            url=cls.artwork_url(row.get('file_path') or row.get('url'),'w1280')
            if url and url not in backdrops:backdrops.append(url)
        # A pre-existing TMDB backdrop is already a backdrop, never a poster.
        # Do not override an explicit gallery result that has no neutral image.
        if 'backdrops' not in images:
            url=cls.artwork_url(legacy_backdrop,'w1280')
            if url:backdrops.append(url)
        logos=[]
        for row in sorted((r for r in images.get('logos',[]) if isinstance(r,dict)),key=rank,reverse=True):
            if language(row)!='ja':continue
            url=cls.artwork_url(row.get('file_path') or row.get('url'))
            if url and url not in logos:logos.append(url)
        normal=[]
        for row in sorted((r for r in images.get('backdrops',[]) if isinstance(r,dict)),key=rank,reverse=True):
            try:landscape=float(row.get('width') or 0)>float(row.get('height') or 0)>0
            except (TypeError,ValueError):landscape=False
            url=cls.artwork_url(row.get('file_path') or row.get('url'),'w1280') if landscape else ''
            if url and url not in normal:normal.append(url)
        textless_posters=[]
        for row in sorted((r for r in images.get('posters',[]) if isinstance(r,dict)),key=rank,reverse=True):
            try:portrait=float(row.get('height') or 0)>float(row.get('width') or 0)>0
            except (TypeError,ValueError):portrait=False
            if not portrait:continue
            lang=language(row)
            url=cls.artwork_url(row.get('file_path') or row.get('url'),'w500')
            if not url:continue
            if 'iso_639_1' in row and lang is None and url not in textless_posters:textless_posters.append(url)
        return {'backdrops':backdrops[:5],'normal_backdrops':normal[:8],'logos':logos[:5],
                'logo_language':'ja' if logos else None,
                'textless_posters':textless_posters[:6],'ja_posters':[]}

    def artwork(self,media_type,ident):
        kind='movie' if media_type=='movie' else 'tv'
        if not str(ident).isdigit():raise AppError('INVALID_PROVIDER_ID','作品不存在',404)
        images=self.call('/'+kind+'/'+str(ident)+'/images',{'language':'ja','include_image_language':'ja,null'})
        artwork=self.select_artwork(images)
        artwork['excluded_backdrops']=[url for row in images.get('backdrops',[]) if isinstance(row,dict)
                                      and row.get('iso_639_1',row.get('language')) not in (None,'','null')
                                      and (url:=self.artwork_url(row.get('file_path'),'w1280'))]
        return artwork

    @staticmethod
    def chinese_overview(data):
        overview=chinese(data.get('overview'),overview=True)
        if overview:return overview
        translations=(data.get('translations') or {}).get('translations') or []
        for country in ('CN','TW','HK','SG'):
            for row in translations:
                if row.get('iso_639_1')=='zh' and row.get('iso_3166_1')==country:
                    overview=chinese((row.get('data') or {}).get('overview'),overview=True)
                    if overview:return overview
        return ''

    @classmethod
    def neutral_poster(cls,data):
        return next(iter(cls.select_artwork(data)['textless_posters']),'')

    def poster(self,kind,ident,season=None):
        path=f'/{kind}/{ident}'
        if kind=='tv':path+=f'/season/{season}'
        images=self.call(path+'/images',{'include_image_language':'null'})
        if kind=='movie' and str(images.get('id',ident))!=str(ident):return ''
        return self.neutral_poster(images)

    @staticmethod
    def display_title(series_title,season=None,season_title='',episode_title=''):
        series_title=(series_title or '').strip()
        if season==1:series_title=without_first_season(series_title)
        label=(episode_title or season_title or '').strip()
        if not label and season==0:label='特别篇'
        if not label and season not in (None,0,1):label=f'第 {season} 季'
        if season==1 and re.fullmatch(r'(?:第\s*[一1１]\s*[季期]|Season\s*1|1st\s+Season)',label,re.I):label=''
        if not series_title or not label or label in series_title:return series_title or label
        if label.startswith(series_title):return label
        return f'{series_title} · {label}'

    @classmethod
    def episode_display_title(cls,series_title,season,episode,name=None):
        scope='特别篇' if season==0 else '' if season==1 else f'第 {season} 季'
        return cls.display_title(series_title,season,episode_title=name or f'{scope}第 {episode} 集')

    def title(self,media_type,ident,season=None,*,episode=None):
        kind='movie' if media_type=='movie' else 'tv'
        if not str(ident).isdigit():raise AppError('INVALID_PROVIDER_ID','作品不存在',404)
        query={'language':'zh-CN','append_to_response':'credits,translations,recommendations'}
        if kind=='movie':
            query['append_to_response']+=',images'
            query['include_image_language']='null'
        data=self.call('/'+kind+'/'+str(ident),query)
        if str(data.get('id'))!=str(ident):
            raise ProviderError('TMDB_ID_MISMATCH','TMDB 作品不一致，请重试')
        if kind=='movie' and (data.get('images') or {}).get('id') not in (None,data['id']):
            raise ProviderError('TMDB_ID_MISMATCH','TMDB 电影图片不一致')
        result={'tmdb_id':int(ident),'media_type':'movie' if kind=='movie' else 'series',
                'title':data.get('name') or data.get('title') or '',
                'title_original':data.get('original_name') or data.get('original_title') or '',
                'overview':data.get('overview') or '',
                'overview_zh':self.chinese_overview(data),
                'poster_url':self.neutral_poster(data) if kind=='movie' else '',
                'backdrop_url':self.image(data.get('backdrop_path'),'w1280'),
                'year':int((data.get('first_air_date') or data.get('release_date') or '0')[:4] or 0) or None,
                'ratings':{'tmdb':data.get('vote_average')} if data.get('vote_count') and data.get('vote_average') else {},
                'vote_count':data.get('vote_count') or 0,
                'credits':{group:[{'id':p.get('id'),'name':p.get('name') or '',
                    'character':p.get('character') or p.get('job') or '',
                    'profile_url':self.image(p.get('profile_path'),'w185'),
                    'voice_actors':p.get('voice_actors') or []}
                    for p in (data.get('credits') or {}).get(group,[])[:40]] for group in ['cast','crew']},
                'production_companies':[{'id':company.get('id'),'name':company.get('name') or '',
                    'logo_url':self.image(company.get('logo_path'),'w185')}
                    for company in data.get('production_companies') or [] if company.get('name')],
                'relations':data.get('relations') or [],
                'recommendations':(data.get('recommendations') or {}).get('results') or [],
                'genres':[g['name'] for g in data.get('genres',[]) if g.get('name')],
                'seasons':[],'episodes':[],
                'series_status':data.get('status') if kind=='tv' else None,
                'known_seasons':[s['season_number'] for s in data.get('seasons') or [] if type(s.get('season_number')) is int]}
        series_title=result['title'] or result['title_original']
        if season is None or kind=='movie':
            result['tmdbTitle']=series_title
            return result
        selected=int(season)
        parent_overview=result['overview_zh']
        result.update(poster_url='',backdrop_url='',overview='',overview_zh='',year=None,ratings={},vote_count=0)
        known={int(s['season_number']):s for s in data.get('seasons',[]) if s.get('season_number') is not None}
        if selected not in known:
            return result
        path='/tv/'+str(ident)+'/season/'+str(selected)
        if episode is not None:
            details=self.call(path+'/episode/'+str(episode),{'language':'zh-CN','append_to_response':'translations'})
            if details.get('season_number')!=selected or details.get('episode_number')!=episode:
                raise ProviderError('TMDB_ID_MISMATCH','TMDB 集数不一致，请重试')
            result['tmdbTitle']=self.episode_display_title(series_title,selected,episode,details.get('name'))
            result['episodes']=[self.episode_details(details,selected)]
            result['overview']=details.get('overview') or ''
            result['overview_zh']=self.chinese_overview(details)
            result['year']=int((details.get('air_date') or '0')[:4] or 0) or None
            return result
        details=self.call(path,{'language':'zh-CN','append_to_response':'translations,images',
                                'include_image_language':'ja,null'})
        expected_season_id=known[selected].get('id')
        if (details.get('season_number',selected)!=selected
                or (expected_season_id and details.get('id')!=expected_season_id)):
            raise ProviderError('TMDB_ID_MISMATCH','TMDB 季号不一致，请重试')
        images=details.get('images') or {}
        if images.get('id') is not None and images['id']!=details.get('id'):
            raise ProviderError('TMDB_ID_MISMATCH','TMDB 季图片不一致')
        result['seasons']=[{'season_number':selected,'name':details.get('name') or f'第 {selected} 季',
                            'air_date':details.get('air_date'),'episode_count':len(details.get('episodes') or []),
                            'poster_url':self.neutral_poster(images),'provider':'TMDB'}]
        result['defaultSeason']=selected
        result['season_episode_count']=known[selected].get('episode_count')
        result['tmdbTitle']=self.display_title(series_title,selected,details.get('name'))
        result['poster_url']=result['seasons'][0]['poster_url']
        result['season_artwork']=self.select_artwork({'images':images})
        # Missing arrays (including an incomplete append response) prove nothing.
        result['season_artwork']['checked_kinds']=[
            kind for kind in ('poster','backdrop') if isinstance(images.get(kind+'s'),list)
            and all(isinstance(row,dict) and row.get('file_path') and 'iso_639_1' in row
                    for row in images[kind+'s'])]
        result['overview']=details.get('overview') or ''
        result['overview_zh']=self.chinese_overview(details)
        if not result['overview_zh'] and selected==1 and {n for n in known if n>0}=={1}:
            result['overview_zh']=parent_overview
        result['year']=int((details.get('air_date') or '0')[:4] or 0) or None
        result['episodes']=[self.episode_details(e,selected) for e in details.get('episodes',[])
                            if e.get('episode_number') and e.get('season_number',selected)==selected]
        return result

    def episode_details(self,episode,season):
        return {'id':episode.get('id'),'season_number':season,'episode_number':episode.get('episode_number'),
                'title':episode.get('name') or '', 'overview':episode.get('overview') or '',
                'air_date':episode.get('air_date'),'still_url':self.image(episode.get('still_path'),'w780'),
                'runtime':episode.get('runtime'),'overviewZh':self.chinese_overview(episode)}
