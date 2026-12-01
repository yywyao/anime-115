"""Credential-free Bangumi synopsis and cover lookup with safe caching."""
import json
import re
import threading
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
        self._index_http = http or HTTP(timeout=20)
        self.ttl = int(ttl)
        self.retry_ttl = int(retry_ttl)
        self._episode_index_lock=threading.Lock()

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
    def facts_key(cls,bangumi_id):
        ident=cls.valid_id(bangumi_id)
        return 'bangumi:subject-facts:v1:'+ident if ident else ''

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

    @staticmethod
    def episode_page_key(bangumi_id, offset, limit):
        ident=PublicOverview.valid_id(bangumi_id)
        return f'bangumi:episodes:{ident}:{int(offset)}:{int(limit)}' if ident else ''

    def cached_episode_page(self, bangumi_id, offset, limit, *, stale=True):
        key=self.episode_page_key(bangumi_id,offset,limit)
        value=self.store.cache_get(key,stale=stale) if key else None
        return value if isinstance(value,dict) and str(value.get('id'))==str(self.valid_id(bangumi_id)) else {}

    def episode_total(self,bangumi_id):
        """Use the explicit regular-episode count from the paginated provider."""
        ident=self.valid_id(bangumi_id)
        if not ident:return None
        total=self.store.cache_get('bangumi:episodes-total:v1:'+ident,stale=True)
        if type(total) is int:return total
        # Older versions stored only the page totals. A value above the
        # legacy index ceiling could only have come from the v0 response.
        row=self.store.one("""SELECT MAX(CAST(json_extract(payload,'$.total') AS INTEGER)) AS n
            FROM catalog_cache WHERE key LIKE ? AND json_extract(payload,'$.total')>1000""",
            ('bangumi:episodes:'+ident+':%',))
        return row['n'] if row else None

    def should_fetch_episode_page(self, ident, offset, limit, *, minimum=0):
        cached=self.cached_episode_page(ident,offset,limit,stale=False)
        if cached and cached.get('source')=='v0':return False
        if cached and cached.get('total',0)>=minimum and cached.get('total')!=1000:return False
        return self.store.cache_get('bangumi:episodes-backoff:'+ident) is None

    @staticmethod
    def episode_rows(rows):
        normalized={}
        for row in rows:
            if not isinstance(row,dict) or row.get('type',0)!=0:continue
            number=row.get('sort')
            if type(number) not in (int,float) or not 1<=number<=9999 or number!=int(number):continue
            duration=row.get('duration')
            if isinstance(duration,str):
                minutes=re.fullmatch(r'(\d{1,3})(?:\s*m|\s*分钟)',duration.strip(),re.I)
                duration=int(minutes[1]) if minutes else None
            normalized.setdefault(int(number),{'id':row.get('id'),'episode_number':int(number),
                'title':row.get('name') or '','title_zh':row.get('name_cn') or '',
                'air_date':row.get('airdate'),'overview':row.get('desc') or '',
                'duration':duration if type(duration) is int and 0<duration<=999 else None})
        return [normalized[number] for number in sorted(normalized)]

    def fetch_episode_index(self,ident):
        """Use Bangumi's subject index as a bounded, shared fallback during v0 outages."""
        key='bangumi:episode-index:v1:'+ident
        with self._episode_index_lock:
            current=self.store.cache_get(key)
            if current is not None:return current
            stale=self.store.cache_get(key,stale=True)
            try:
                value=self._index_http.json('GET','https://api.bgm.tv/subject/'+ident+'/ep',limit=2*1024*1024,
                                     headers={'User-Agent':'Anime115/1.0 (public catalog)'})
                if str(value.get('id'))!=ident or value.get('type')!=2 or not isinstance(value.get('eps'),list):
                    raise ProviderError('BANGUMI_EPISODES_INVALID','Bangumi 剧集资料不一致')
                rows=self.episode_rows(value['eps'][:10_000])
            except ProviderError:
                if stale is not None:return stale
                raise
            self.store.cache_set(key,rows,86400)
            return rows

    def fetch_episode_page(self, bangumi_id, offset=0, limit=24, *, minimum=0):
        """Read one exact Bangumi subject episode page without loading the full series."""
        ident=self.valid_id(bangumi_id)
        if not ident:return {'id':'','episodes':[],'total':0}
        offset=max(0,int(offset));limit=max(1,min(200,int(limit)))
        cached=self.cached_episode_page(ident,offset,limit,stale=False)
        if cached and not self.should_fetch_episode_page(ident,offset,limit,minimum=minimum):return cached
        query=urllib.parse.urlencode({'subject_id':ident,'type':0,'limit':limit,'offset':offset})
        retry_key='bangumi:episodes-backoff:'+ident
        rows=None
        source='v0'
        if self.store.cache_get(retry_key) is None:
            try:
                value=self.http.json('GET',self.endpoint.replace('/subjects/','/episodes')+'?'+query,
                                     headers={'User-Agent':'Anime115/1.0 (public catalog)'})
                if not isinstance(value.get('data'),list):
                    raise ProviderError('BANGUMI_EPISODES_INVALID','Bangumi 剧集资料格式不正确')
                rows=self.episode_rows(value['data'][:limit])
                total=value.get('total')
                if type(total) is int and total>=0:
                    self.store.cache_set('bangumi:episodes-total:v1:'+ident,total,86400)
                else:
                    total=offset+len(rows)
            except ProviderError:self.store.cache_set(retry_key,True,900)
        if rows is None:
            source='legacy-index'
            try:index=self.fetch_episode_index(ident)
            except ProviderError:
                stale=self.cached_episode_page(ident,offset,limit)
                if stale:return stale
                raise
            total=len(index)
            rows=index[offset:offset+limit]
        result={'id':int(ident),'offset':offset,'limit':limit,'source':source,
                'total':total,'episodes':rows}
        self.store.cache_set(self.episode_page_key(ident,offset,limit),result,86400)
        return result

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
        collection=data.get('collection')
        count=collection.get('collect') if isinstance(collection,dict) else None
        if type(count) is int and count>=0:
            self.store.cache_set(self.facts_key(ident),{'collection':{'collect':count}},86400)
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
                         urllib.parse.urlencode({'subject_id':ident,'type':0,'limit':24,'offset':0}))
        return {'id':int(ident),'type':data.get('type'),'eps_count':data.get('eps_count'),
                'relations':relations if relations is not None else previous.get('relations',[]),
                'characters':characters if characters is not None else previous.get('characters',[]),
                'episodes':self.episode_rows(episodes) if episodes is not None else previous.get('episodes',[]),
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
