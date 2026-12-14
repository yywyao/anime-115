"""Sonarr identity checks and managed-library registration API."""
import json,re,threading,urllib.parse
from pathlib import PurePosixPath,PureWindowsPath

from .episode_mapping import verified_date
from .errors import AppError,ProviderError
from .http_client import HTTP


def sonarr_id(value):
    if type(value) is int:
        return value if 0<value<=2147483647 else None
    if isinstance(value,str) and re.fullmatch(r'[1-9][0-9]{0,9}',value):
        return sonarr_id(int(value))
    return None


def sonarr_path(value):
    if not isinstance(value,str) or not value or any(ord(char)<32 for char in value):
        return None
    path=PurePosixPath(value) if value.startswith('/') else PureWindowsPath(value)
    if not path.is_absolute() or not path.name or '..' in path.parts or path.anchor=='//':
        return None
    return path


def tvdb_season_for(work,canonical_season):
    """Return a TVDB season only when its stated canonical scope matches."""
    mapping=work.get('tvdb_mapping')
    if not isinstance(mapping,dict):return None
    canonical_id=sonarr_id(work.get('tmdb_id') or (work.get('provider_ids') or {}).get('tmdb'))
    tvdb_id=sonarr_id((work.get('provider_ids') or {}).get('tvdb'))
    season=mapping.get('season')
    if (canonical_id and tvdb_id and sonarr_id(mapping.get('id'))==tvdb_id
        and sonarr_id(mapping.get('tmdb_id'))==canonical_id and mapping.get('tmdb_season')==canonical_season
        and type(season) is int and season>=0):
        return season
    return None


def match_tvdb_episode(rows,series_id,canonical_season,date,tvdb_season=None):
    """Join an exact series to an independently dated, unambiguous episode."""
    matches=[row for row in rows if isinstance(row,dict) and row.get('seriesId')==series_id
             and verified_date(row.get('airDate'))==date and date
             and sonarr_id(row.get('id')) and sonarr_id(row.get('tvdbId'))
             and type(row.get('seasonNumber')) is int and row['seasonNumber']>=0
             and sonarr_id(row.get('episodeNumber')) and
             (row['seasonNumber']==tvdb_season if tvdb_season is not None
              else (row['seasonNumber']==0)==(canonical_season==0))]
    return matches[0] if len(matches)==1 else None


def unmonitored_series(body):
    seasons=body.get('seasons') if isinstance(body,dict) else None
    return (isinstance(seasons,list) and body.get('monitored') is False and body.get('monitorNewItems')=='none'
            and all(isinstance(season,dict) and season.get('monitored') is False for season in seasons))


def _manual_import(body,series_path):
    if (not isinstance(body,dict) or set(body)!={'name','importMode','files'} or body['name']!='ManualImport'
        or body['importMode']!='copy' or not isinstance(body['files'],list) or not 1<=len(body['files'])<=50
        or (directory:=sonarr_path(series_path)) is None):
        return False
    for file in body['files']:
        if not isinstance(file,dict) or set(file)!={'path','seriesId','episodeIds','quality','languages'}:
            return False
        path=sonarr_path(file['path'])
        if (not path or path==directory or not path.is_relative_to(directory)
            or type(file['seriesId']) is not int or not sonarr_id(file['seriesId'])
            or not isinstance(file['episodeIds'],list) or not 1<=len(file['episodeIds'])<=500
            or any(type(ident) is not int or not sonarr_id(ident) for ident in file['episodeIds'])
            or len(set(file['episodeIds']))!=len(file['episodeIds'])):
            return False
    return len({file['seriesId'] for file in body['files']})==1


class Sonarr:
    def __init__(self,store,http=None,config=None):
        self.store=store;self.http=http or HTTP(timeout=5);self.runtime_config=config
        self.managed_http=http or HTTP(timeout=5,use_environment_proxy=False)
        self.lock=threading.RLock()
    def config(self):
        value=self.store.setting('sonarr_credentials')
        if value:
            return json.loads(self.store.decrypt(value))
        config=self.runtime_config
        if config and config.sonarr_managed and config.sonarr_url and config.sonarr_api_key:
            return {'url':config.sonarr_url,'api_key':config.sonarr_api_key,
                    'api_version':config.sonarr_api_version or 'v3','managed':True}
        return {}
    def status(self,*,check=False):
        config=self.config()
        result={'configured':bool(config),'managed':bool(config.get('managed')),
                'mode':'custom' if self.store.setting('sonarr_credentials') else 'automatic',
                'url':config.get('url',''),'api_version':config.get('api_version','v3')}
        if check:
            if not config:return {**result,'ready':False,'error':'Sonarr 自动配置未就绪','code':'SONARR_NOT_CONFIGURED'}
            try:self.preflight(config)
            except AppError as error:result.update(ready=False,error=error.message,code=error.code)
            else:result.update(ready=True,error=None,code=None)
        return result

    def preflight(self,config=None):
        data=self.call(config or self.config(),'/system/status')
        if not isinstance(data,dict) or data.get('appName')!='Sonarr' or not data.get('version'):
            raise ProviderError('SONARR_INVALID','目标服务不是 Sonarr')
        return data
    def call(self,config,path,query=None):
        client=self.managed_http if config.get('managed') else self.http
        try:return client.json('GET',config['url']+'/api/'+config['api_version']+path+('?' + urllib.parse.urlencode(query) if query else ''),headers={'X-Api-Key':config['api_key']},allow_list=path in {'/series/lookup','/episode'})
        except AppError:raise ProviderError('SONARR_UNAVAILABLE','Sonarr 连接失败，请检查地址和 API Key') from None

    def managed_call(self,method,path,body=None,query=None,*,series_path=None):
        """Keep mutation access inside the owned managed instance."""
        config=self.config()
        if not config.get('managed'):
            raise AppError('SONARR_NOT_MANAGED','自动入库仅适用于受管 Sonarr',409)
        list_paths={'/series','/series/lookup','/qualityprofile','/episodefile','/episode','/command'}
        path_id=re.fullmatch(r'/series/([1-9][0-9]{0,9})',path)
        allowed=(method=='GET' and path in list_paths|{'/config/mediamanagement','/filesystem'}) or (
            method=='GET' and re.fullmatch(r'/command/[1-9]\d*',path)) or (
            method=='POST' and path in {'/series','/command'}) or (
            method=='PUT' and path=='/config/mediamanagement/1' and isinstance(body,dict)
            and body.get('id')==1 and body.get('rescanAfterRefresh')=='never') or (
            method=='PUT' and path_id and unmonitored_series(body) and sonarr_path(body.get('path'))
            and body.get('id')==int(path_id[1]) and sonarr_id(body.get('tvdbId'))
            and sonarr_id(body.get('qualityProfileId')) and query=={'moveFiles':'false'}
            and not body.get('rootFolderPath'))
        if not allowed:raise AppError('SONARR_OPERATION_INVALID','Sonarr 操作无效')
        if path=='/filesystem' and (not query or set(query)!={'path','includeFiles','allowFoldersWithoutTrailingSlashes'}
            or not sonarr_path(query.get('path')) or query['includeFiles'] not in {'true','false'}
            or query['allowFoldersWithoutTrailingSlashes']!='true'):
            raise AppError('SONARR_OPERATION_INVALID','Sonarr 目录查询无效')
        if method=='POST' and path=='/command' and not _manual_import(body,series_path):
            raise AppError('SONARR_OPERATION_INVALID','Sonarr 原地登记任务无效')
        if method=='POST' and path=='/series':
            options=body.get('addOptions',{}) if isinstance(body,dict) else {}
            if (not unmonitored_series(body) or not sonarr_path(body.get('path'))
                or not sonarr_id(body.get('tvdbId')) or not sonarr_id(body.get('qualityProfileId'))
                or body.get('rootFolderPath') or options!={'monitor':'none','searchForMissingEpisodes':False,
                                                         'searchForCutoffUnmetEpisodes':False}):
                raise AppError('SONARR_OPERATION_INVALID','Sonarr 登记必须关闭自动搜索与监控')
        url=config['url']+'/api/'+config['api_version']+path
        if query:url+='?'+urllib.parse.urlencode(query)
        try:
            kwargs={'headers':{'X-Api-Key':config['api_key']},'allow_list':method=='GET' and path in list_paths}
            if body is not None:kwargs['body']=body
            return self.managed_http.json(method,url,**kwargs)
        except AppError as error:
            raise ProviderError('SONARR_UNAVAILABLE','Sonarr 连接失败，请检查地址和 API Key',uncertain=error.uncertain) from None

    def enforce_scan_policy(self):
        settings=self.managed_call('GET','/config/mediamanagement')
        if not isinstance(settings,dict) or settings.get('id')!=1 or settings.get('rescanAfterRefresh') not in {'always','afterManual','never'}:
            raise ProviderError('SONARR_INVALID','无法核验受管 Sonarr 的扫描策略')
        if settings['rescanAfterRefresh']=='never':return
        self.managed_call('PUT','/config/mediamanagement/1',{**settings,'rescanAfterRefresh':'never'})
        verified=self.managed_call('GET','/config/mediamanagement')
        if not isinstance(verified,dict) or verified.get('rescanAfterRefresh')!='never':
            raise ProviderError('SONARR_SCAN_POLICY','无法关闭受管 Sonarr 的计划刷新扫描')
    def configure(self,body):
        with self.lock:return self._configure(body)

    def _configure(self,body):
        if set(body)-{'mode','url','api_key','api_version','clear','check'}:raise AppError('INVALID_SONARR','Sonarr 设置无效')
        if body.get('check') is True:return self.status(check=True)
        if body.get('mode') not in (None,'automatic','custom'):raise AppError('INVALID_SONARR','请选择连接方式')
        if body.get('clear') is True or body.get('mode')=='automatic':
            self.store.set_setting('sonarr_credentials','')
            return self.status(check=True)
        url=str(body.get('url') or '').strip().rstrip('/');version=body.get('api_version','v3')
        try:p=urllib.parse.urlsplit(url);p.port
        except ValueError:raise AppError('INVALID_SONARR','Sonarr 地址无效')
        if p.scheme not in {'http','https'} or not p.hostname or p.username or p.password or p.query or p.fragment or '..' in urllib.parse.unquote(p.path).split('/') or len(url)>2048 or any(ord(c)<33 for c in url) or version not in {'auto','v3','v5'}:raise AppError('INVALID_SONARR','Sonarr 地址或 API 版本无效')
        old=self.config();key=body.get('api_key') or (old.get('api_key') if old.get('url')==url else '')
        if not isinstance(key,str) or not re.fullmatch(r'[A-Za-z0-9_-]{16,256}',key):raise AppError('INVALID_SONARR','请填写 API Key')
        config={'url':url,'api_key':key,'api_version':version}
        if version=='auto':
            for current in ('v3','v5'):
                config['api_version']=current
                try:self.preflight(config)
                except AppError:
                    if current=='v5':raise
                else:break
        else:self.preflight(config)
        self.store.set_setting('sonarr_credentials',self.store.encrypt(json.dumps(config)))
        return {**self.status(),'ready':True,'error':None,'code':None}
    def verify(self,title,work,season,episode):
        config=self.config()
        if not config:return None
        tvdb=sonarr_id((work.get('provider_ids') or {}).get('tvdb'))
        if not tvdb:return None
        matches=self.call(config,'/series/lookup',{'term':f'tvdb:{tvdb}'})
        if isinstance(matches,dict):matches=matches.get('records') or matches.get('results') or []
        if not isinstance(matches,list):matches=[]
        exact=[row for row in matches if isinstance(row,dict) and sonarr_id(row.get('tvdbId'))==tvdb]
        if len(exact)!=1:raise AppError('SONARR_WORK_NOT_FOUND','Sonarr 未找到明确的 TVDB 作品，已保留原名',409)
        parsed=self.call(config,'/parse',{'title':title})
        series=parsed.get('series') or {}
        if series and sonarr_id(series.get('tvdbId'))!=tvdb:
            raise AppError('SONARR_WORK_MISMATCH','Sonarr 作品标识不一致，已保留原名',409)
        series_id=sonarr_id(series.get('id'))
        dates={date for row in work.get('episodes') or [] if isinstance(row,dict)
               and row.get('season_number')==season and row.get('episode_number')==episode
               and (date:=verified_date(row.get('air_date')))}
        if not series_id or len(dates)!=1:
            info=parsed.get('parsedEpisodeInfo') or {}
            observed=info.get('seasonNumber')
            if type(observed) is not int or info.get('episodeNumbers')!=[episode]:return None
            return {'source':'Sonarr','series_id':series_id,'tvdb_id':str(tvdb),'season':observed,'episode':episode,
                    'canonical_season':season,'canonical_episode':episode,'read_only':True,'mapping_verified':False}
        # The parse result contains the supplied filename's numbering. It
        # cannot prove that a TVDB episode uses the same season or number.
        rows=self.call(config,'/episode',{'seriesId':series_id})
        if not isinstance(rows,list):return None
        result=match_tvdb_episode(rows,series_id,season,next(iter(dates)),tvdb_season_for(work,season))
        if result is None:return None
        return {'source':'Sonarr','series_id':series_id,'tvdb_id':str(tvdb),
                'season':result['seasonNumber'],'episode':result['episodeNumber'],
                'canonical_season':season,'canonical_episode':episode,'read_only':True,'mapping_verified':True}
