"""Credential-free Bangumi synopsis and cover lookup with safe caching."""
import json
import re
import urllib.parse

from .errors import ProviderError
from .http_client import HTTP
from .presentation import chinese


class PublicOverview:
    """Fetch one exact public subject and retain good stale presentation data."""

    endpoint = 'https://api.bgm.tv/v0/subjects/'
    poster_hosts = {'lain.bgm.tv', 'lain.bangumi.tv'}
    poster_path = re.compile(r'^/(?:r/[1-9][0-9]*/)?pic/cover(?:/[A-Za-z0-9_-]+)+\.(?:jpg|jpeg|png|webp)$', re.I)
    image_path = re.compile(r'^/(?:r/[1-9][0-9]*/)?pic/(?:cover|crt)(?:/[A-Za-z0-9_-]+)+\.(?:jpg|jpeg|png|webp)$', re.I)

    def __init__(self, store, http=None, *, ttl=86400, retry_ttl=900):
        self.store = store
        self.http = http or HTTP(timeout=8)
        self.ttl = int(ttl)
        self.retry_ttl = int(retry_ttl)

    @staticmethod
    def valid_id(value):
        text=str(value or '')
        return text if text.isdigit() and int(text)>0 else ''

    @classmethod
    def cache_key(cls, bangumi_id):
        ident=cls.valid_id(bangumi_id)
        return 'bangumi:overview-zh:'+ident if ident else ''

    @classmethod
    def poster_key(cls, bangumi_id):
        ident=cls.valid_id(bangumi_id)
        return 'bangumi:poster:'+ident if ident else ''

    @classmethod
    def detail_key(cls, bangumi_id):
        ident=cls.valid_id(bangumi_id)
        return 'bangumi:detail:v2:'+ident if ident else ''

    @classmethod
    def detail_retry_key(cls, bangumi_id):
        ident=cls.valid_id(bangumi_id)
        return 'bangumi:detail-retry:v2:'+ident if ident else ''

    @classmethod
    def retry_key(cls, bangumi_id):
        ident=cls.valid_id(bangumi_id)
        return 'bangumi:presentation-retry:v2:'+ident if ident else ''

    @classmethod
    def poster_url(cls, value):
        if not isinstance(value,str):return ''
        try:url=urllib.parse.urlsplit(value)
        except ValueError:return ''
        if url.scheme!='https' or url.hostname not in cls.poster_hosts or url.username or url.password or url.query or url.fragment:return ''
        try:
            if url.port is not None:return ''
        except ValueError:return ''
        if not cls.poster_path.fullmatch(url.path):return ''
        if url.path.rsplit('/',1)[-1].rsplit('.',1)[0].lower()=='0':return ''
        return value

    @classmethod
    def image_url(cls, value):
        if not isinstance(value,str):return ''
        try:url=urllib.parse.urlsplit(value)
        except ValueError:return ''
        if url.scheme!='https' or url.hostname not in cls.poster_hosts or url.username or url.password or url.query or url.fragment:return ''
        try:
            if url.port is not None:return ''
        except ValueError:return ''
        return value if cls.image_path.fullmatch(url.path) else ''

    def cached(self, bangumi_id, *, stale=True):
        key=self.cache_key(bangumi_id)
        if not key:return ''
        value=self.store.cache_get(key,stale=stale)
        return value if isinstance(value,str) else ''

    def cached_poster(self, bangumi_id, *, stale=True):
        key=self.poster_key(bangumi_id)
        if not key:return ''
        return self.poster_url(self.store.cache_get(key,stale=stale))

    def cached_posters(self,bangumi_ids):
        keys={self.poster_key(ident):self.valid_id(ident) for ident in bangumi_ids if self.valid_id(ident)}
        result={}
        names=list(keys)
        for offset in range(0,len(names),500):
            batch=names[offset:offset+500]
            rows=self.store.all('SELECT key,payload FROM catalog_cache WHERE key IN ('+
                                ','.join('?' for _ in batch)+')',batch)
            for row in rows:
                url=self.poster_url(json.loads(row['payload']))
                if url:result[keys[row['key']]]=url
        return result

    def cached_detail(self, bangumi_id, *, stale=True):
        key=self.detail_key(bangumi_id)
        if not key:return {}
        value=self.store.cache_get(key,stale=stale)
        return value if isinstance(value,dict) and str(value.get('id'))==str(bangumi_id) else {}

    def should_refresh_detail(self, bangumi_id):
        ident=self.valid_id(bangumi_id)
        if not ident or self.store.cache_get(self.detail_retry_key(ident)) is not None:return False
        cached=self.cached_detail(ident,stale=False)
        return not cached or not cached.get('complete',True)

    def should_refresh(self, bangumi_id, *, need_overview=True, need_poster=False):
        ident=self.valid_id(bangumi_id)
        if not ident or not (need_overview or need_poster):return False
        if self.store.cache_get(self.retry_key(ident)) is not None:return False
        missing_overview=need_overview and not self.cached(ident,stale=False)
        missing_poster=need_poster and not self.cached_poster(ident,stale=False)
        return bool(missing_overview or missing_poster)

    def fetch(self, bangumi_id):
        ident=self.valid_id(bangumi_id)
        if not ident:return {'overview':'','poster_url':''}
        data=self.http.json('GET',self.endpoint+ident,headers={'User-Agent':'Mikan115/1.0 (public catalog)'})
        if str(data.get('id'))!=ident or data.get('type') not in (None,2):
            raise ProviderError('BANGUMI_ID_MISMATCH','Bangumi 作品不一致，请重试')
        images=data.get('images') or {}
        poster=''
        for key in ('large','medium','common','small','grid'):
            poster=self.poster_url(images.get(key))
            if poster:break
        detail={'id':int(ident),'type':data.get('type'),'eps_count':data.get('eps_count'),
                'relations':data.get('relations') or [],'characters':data.get('characters') or [],
                'infobox':data.get('infobox') or [],'complete':not isinstance(data.get('eps_count'),int)}
        return {'overview':chinese(data.get('summary'),overview=True),'poster_url':poster,'detail':detail}

    def fetch_detail(self, bangumi_id):
        """Fetch one exact subject for relations and verified public metadata."""
        ident=self.valid_id(bangumi_id)
        if not ident:return {}
        data=self.http.json('GET',self.endpoint+ident,headers={'User-Agent':'Mikan115/1.0 (public catalog)'})
        if str(data.get('id'))!=ident or data.get('type') not in (None,2):
            raise ProviderError('BANGUMI_ID_MISMATCH','Bangumi 作品不一致，请重试')
        headers={'User-Agent':'Mikan115/1.0 (public catalog)'}
        previous=self.cached_detail(ident)
        complete=True
        def listing(url,*,allow_list=False):
            nonlocal complete
            try:
                value=self.http.json('GET',url,headers=headers,allow_list=allow_list)
            except ProviderError:
                complete=False
                return None
            rows=value if isinstance(value,list) else value.get('data') if isinstance(value,dict) else None
            if isinstance(rows,list):return rows
            complete=False
            return None
        subject_url=self.endpoint+ident
        characters=data.get('characters') or listing(subject_url+'/characters',allow_list=True)
        relations=data.get('relations') or listing(subject_url+'/subjects',allow_list=True)
        episodes=data.get('episodes') or listing(self.endpoint.replace('/subjects/','/episodes')+'?'+
                         urllib.parse.urlencode({'subject_id':ident,'type':0,'limit':200,'offset':0}))
        normalized={}
        for row in episodes or []:
            if not isinstance(row,dict):continue
            number=row.get('sort')
            if type(number) not in (int,float) or not 1<=number<=9999 or number!=int(number):continue
            normalized.setdefault(int(number),{'id':row.get('id'),'episode_number':int(number),
                'title':row.get('name') or '','title_zh':row.get('name_cn') or '',
                'air_date':row.get('airdate'),'overview':row.get('desc') or '',
                'duration':row.get('duration')})
        return {'id':int(ident),'type':data.get('type'),'eps_count':data.get('eps_count'),
                'relations':relations if relations is not None else previous.get('relations',[]),
                'characters':characters if characters is not None else previous.get('characters',[]),
                'episodes':list(normalized.values()) if episodes is not None else previous.get('episodes',[]),
                'infobox':data.get('infobox') or [],'complete':complete}

    def refresh_detail(self, bangumi_id, *, ttl=86400, retry_ttl=900):
        ident=self.valid_id(bangumi_id)
        if not ident:return {}
        old=self.cached_detail(ident,stale=True)
        if not self.should_refresh_detail(ident):return old
        try:result=self.fetch_detail(ident)
        except ProviderError:
            self.store.cache_set(self.detail_retry_key(ident),True,retry_ttl)
            return old
        self.store.cache_set(self.detail_key(ident),result,ttl)
        if not result.get('complete'):self.store.cache_set(self.detail_retry_key(ident),True,retry_ttl)
        return result

    def refresh(self, bangumi_id, *, need_overview=True, need_poster=False):
        """Fetch once unless rate-limited, independently retaining each field."""
        ident=self.valid_id(bangumi_id)
        if not ident:return {'overview':'','poster_url':''} if need_poster else ''
        old_overview=self.cached(ident,stale=True)
        old_poster=self.cached_poster(ident,stale=True)
        if not self.should_refresh(ident,need_overview=need_overview,need_poster=need_poster):
            return {'overview':old_overview,'poster_url':old_poster} if need_poster else old_overview
        try:result=self.fetch(ident)
        except ProviderError:
            self.store.cache_set(self.retry_key(ident),True,self.retry_ttl)
            return {'overview':old_overview,'poster_url':old_poster} if need_poster else old_overview
        if isinstance(result.get('detail'),dict) and not self.cached_detail(ident):
            self.store.cache_set(self.detail_key(ident),result['detail'],self.ttl)
        unavailable=False
        overview=result['overview']
        if overview:self.store.cache_set(self.cache_key(ident),overview,self.ttl)
        elif old_overview:unavailable=True
        else:self.store.cache_set(self.cache_key(ident),'',self.retry_ttl);unavailable=True
        poster=result['poster_url']
        if poster:self.store.cache_set(self.poster_key(ident),poster,self.ttl)
        elif old_poster:unavailable=True
        else:self.store.cache_set(self.poster_key(ident),'',self.retry_ttl);unavailable=True
        if unavailable:self.store.cache_set(self.retry_key(ident),True,self.retry_ttl)
        final_overview=overview or old_overview
        final_poster=poster or old_poster
        return {'overview':final_overview,'poster_url':final_poster} if need_poster else final_overview
