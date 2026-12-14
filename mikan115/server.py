import contextlib
from collections import OrderedDict
import gzip
import hashlib
import hmac
import http.cookies
import http.server
import json
import mimetypes
import os
from pathlib import Path
import re
import shutil
import secrets
import sqlite3
import threading
import time
import urllib.parse

from . import releases
from .artwork_cache import ArtworkCache
from .auth import Auth,public_user
from .batch import Batch
from .catalog import Catalog
from .config import Config
from .errors import AppError
from .library import Library
from .library_paths import browse_directories, register_root
from .rss import RSS
from .store import Store
from .storage import BACKENDS,create_storage_backend,select_storage_backend,selected_storage_backend
from .workflow import Workflow
from .metadata import Metadata
from .sonarr import Sonarr
from .sonarr_library import ManagedSonarrLibrary
from .organizer import Organizer
from .cloud_layout import CloudLayout
from .inventory import Inventory
from .tracking_catalog import TrackingCatalog
from .updater import Updates,read_json
from .magnet_import import MagnetImport
from .releases import VERSIONS
from .diagnostics import Diagnostics
from .notifications import Notifications
from .follow_calendar import FollowCalendar
from .collections import Collections
from .release_calendar import ReleaseCalendar
from .resource_finder import ResourceFinder
from .bangumi_ranking import BangumiJapaneseRanking
from .episode_alignment import evaluate as evaluate_numbering
from . import naming_templates
from .media import MediaServerManager, NfoWriter, StrmManager, _url as media_url
from .media_probe import MediaProbe
from .strm_library import StrmLibrary
from .reconcile import MediaReconciler


class Application:
    def __init__(self,config,*,store=None,alist=None,pan_factory=None,catalog=None):
        self.config=config;self.store=store or Store(config.data)
        self.auth=Auth(self.store,config)
        self.storage_backend=selected_storage_backend(config,self.store)
        if not self.store.setting('storage_backend'):
            if self.has_storage_state():self.storage_backend='alist'
            select_storage_backend(config,self.store,self.storage_backend)
        self.storage_adapters={}
        self.alist=alist or self.storage_adapter(self.storage_backend)
        self.storage_adapters[self.storage_backend]=self.alist
        self.workflow=Workflow(self.store,config,self.alist,**({'pan_factory':pan_factory} if pan_factory else {}))
        self.catalog=catalog or Catalog(self.store,config)
        self.layout=CloudLayout(self.store,self.workflow,self.catalog);self.workflow.layout=self.layout
        self.metadata=getattr(self.catalog,'metadata',None) or Metadata(self.store)
        self.rss=RSS(self.store,config,self.catalog,self.workflow)
        self.rss.episode_aligner=self.align_episode
        self.sonarr=Sonarr(self.store,config=config);self.organizer=Organizer(self.store,self.workflow,self.catalog,self.sonarr)
        self.library=Library(self.store,self.workflow,catalog=self.catalog)
        self.sonarr_library=ManagedSonarrLibrary(self.store,self.sonarr,self.library,self.catalog)
        self.limits=self.library.limits
        self.media_probe=MediaProbe(self.store,self.library.root)
        self.media=MediaServerManager(self.store,self.library.root)
        self.nfo=NfoWriter(self.library.root)
        self.strm=StrmManager(self.store,self.library.root,endpoint='/api/strm')
        self.library.media=self.media
        self.library.nfo=self.nfo
        self.strm_library=StrmLibrary(self.store,self.workflow,self.library,self.strm,self.media)
        self.inventory=Inventory(self.store,self.catalog,self.workflow,self.library)
        self.reconciler=MediaReconciler(self.store,self.library,self.workflow,self.catalog,self.strm_library)
        self.inventory.reconcile=self.reconciler
        self.inventory.strm=self.strm_library
        self.calendar=FollowCalendar(self.store,self.inventory)
        self.collections=Collections(self.store,self.catalog)
        self.rss.collections=self.collections
        self.release_calendar=ReleaseCalendar(self.store,self.catalog,self.collections)
        self.bangumi_ranking=getattr(self.catalog,'bangumi_ranking',None) or BangumiJapaneseRanking(self.store)
        self.batch=Batch(self.catalog,self.workflow,self.library,self.inventory)
        self.batch.resource_finder=ResourceFinder(self.store,self.catalog,self.batch)
        self.preview_workers=[]
        self.preview_wake=threading.Event()
        self.preview_catalog_changed=threading.Event()
        self.rss.feeds.observe_public_releases=self.batch.resource_finder.observe_public_releases
        if isinstance(self.catalog,Catalog):
            self.catalog.resource_warm_callback=self.preview_catalog_changed.set
        self.rss.inventory=self.inventory
        self.rss.strm=self.strm_library
        self.batch.strm=self.strm_library
        self.workflow.inventory=self.inventory
        self.tracking_catalog=TrackingCatalog(self.catalog,self.metadata)
        self.updates=Updates(self.store,config)
        self.diagnostics=Diagnostics(self.store,config)
        self.notifications=Notifications(self.store)
        self.magnet_import=MagnetImport(self.workflow,self.inventory,self.library,self.catalog)
        self.rss.pending_imports=self.magnet_import.pending
        self.pending_worker=None
        if self.auth.setup_required() and not config.setup_token and not self.store.setting('setup_token'):
            self.store.set_setting('setup_token',secrets.token_urlsafe(32))
        self.stop_event=threading.Event();self.worker=None;self.library_worker=None;self.notification_worker=None;self.media_worker=None;self.reconcile_worker=None;self.sonarr_worker=None

    def has_storage_state(self):
        return self.store.binding(False) is not None or self.store.one('SELECT 1 FROM transfers LIMIT 1') is not None

    def storage_adapter(self,backend):
        if backend not in self.storage_adapters:
            self.storage_adapters[backend]=create_storage_backend(self.config,self.store,backend=backend)
        return self.storage_adapters[backend]

    def storage_backend_status(self):
        with self.workflow.connection_lock:
            return {'backend':self.storage_backend,'can_switch':not self.has_storage_state()}

    def switch_storage_backend(self,body):
        backend=body.get('backend')
        if set(body)!={'backend'} or not isinstance(backend,str) or backend not in BACKENDS:
            raise AppError('INVALID_STORAGE_BACKEND','请选择 AList 或 OpenList')
        with self.workflow.connection_lock:
            if backend!=self.storage_backend:
                if self.has_storage_state():
                    raise AppError('STORAGE_BACKEND_BOUND','已有 115 绑定或任务记录，无法直接切换文件服务',409)
                adapter=self.storage_adapter(backend)
                select_storage_backend(self.config,self.store,backend)
                self.alist=self.workflow.alist=adapter
                self.storage_backend=backend
            return self.storage_backend_status()

    def storage_service_settings(self,backend,body=None):
        if body is None:
            with self.workflow.connection_lock:
                adapter=self.storage_adapter(backend)
                selected=backend==self.storage_backend
            return {**adapter.status(check=selected),'selected':selected}
        with self.workflow.connection_lock:
            adapter=self.storage_adapter(backend)
            selected=backend==self.storage_backend
            if selected:
                result=self.workflow.configure_alist(body)
            elif body.get('check') is True:
                if set(body)!={'check'}:raise AppError('INVALID_STORAGE_SETTINGS','文件服务设置无效')
                result=adapter.status(check=True)
            else:
                result=adapter.configure(body)
            return {**result,'selected':selected}

    def align_episode(self,item,sub,rule):
        if item.get('binding_error') or not item.get('scope_key'):
            return item,''
        work=(sub.get('_work_context') or {}).get('work')
        if work is None and item.get('work_id'):
            try:work=self.catalog.work(item['work_id'])
            except AppError:return item,''
        if not work:return item,''
        alignment=evaluate_numbering(self.store,self.catalog,work,item,rule)
        if not alignment:return item,''
        return {**item,'release':{**item['release'],'alignment':alignment}},alignment.get('reason','')

    def start_public_previews(self):
        # Separate from transfers. A directory refresh only signals the worker.
        if self.preview_workers or not self.config.catalog_auto_update:return
        finder=self.batch.resource_finder
        def run(source):
            next_index=time.monotonic()+1800
            while not self.stop_event.is_set():
                delay=30
                try:
                    if source=='garden' and self.preview_catalog_changed.is_set() and not finder.preview_cache.is_paused():
                        self.preview_catalog_changed.clear()
                        finder.reconcile_public_previews()
                    if (source=='garden' and time.monotonic()>=next_index
                            and not finder.preview_cache.is_paused() and not finder.preview_cache.retry_delay(source)):
                        # Refresh the public feed away from the browse request.
                        next_index=time.monotonic()+1800
                        finder.available_subjects()
                        delay=2.1
                    else:
                        batch=finder.warm_public_previews(source=source,stop_event=self.stop_event)
                        if batch.get('episode_pending'):delay=max(2.1,min(30,finder.preview_cache.retry_delay(source)+.05))
                        elif batch['checked']:delay=max(.15,min(30,finder.preview_cache.retry_delay(source)+.05))
                except Exception:
                    self.store.log('warning','server','WORKER_FAILED',code='RESOURCE_PREVIEW_FAILED',source='public')
                self.preview_wake.wait(delay)
                self.preview_wake.clear()
        for provider in ('garden','mikan'):
            worker=threading.Thread(target=run,args=(provider,),name='public-previews-'+provider,daemon=True)
            self.preview_workers.append(worker)
            worker.start()

    def start_worker(self):
        self.start_public_previews()
        self.updates.start()
        if hasattr(self.catalog,'start_updates'):self.catalog.start_updates(self.release_calendar.refresh_scheduled)
        self.rss.start()
        def run():
            while not self.stop_event.is_set():
                try:self.workflow.tick();self.organizer.tick();self.layout.tick()
                except Exception as error:
                    self.store.log('error','server','WORKER_FAILED',code=getattr(error,'code','UNEXPECTED_ERROR'))
                    # Never print provider exception bodies; they can contain account cookies.
                    print('Worker iteration failed; durable task state retained.',flush=True)
                self.stop_event.wait(max(1,self.config.worker_interval))
        self.worker=threading.Thread(target=run,name='mikan115-worker',daemon=True);self.worker.start()
        def run_library():
            running=[]
            while not self.stop_event.is_set():
                try:
                    running=[worker for worker in running if worker.is_alive()]
                    if self.store.setting('update_maintenance')!='1':
                        self.rss.enqueue_downloads(self.library);self.library.tick(0)
                        for _ in range(self.limits.config()['max_concurrency']-len(running)):
                            if self.stop_event.is_set() or self.store.setting('update_maintenance')=='1':break
                            row=self.library._claim()
                            if not row:break
                            worker=threading.Thread(target=self.library._process,args=(row,),name='mikan115-download',daemon=True)
                            worker.start();running.append(worker)
                except Exception as error:
                    self.store.log('error','library','WORKER_FAILED',code=getattr(error,'code','UNEXPECTED_ERROR'))
                    print('Library worker failed; durable task state retained.',flush=True)
                self.stop_event.wait(max(1,self.config.worker_interval))
            for worker in running:worker.join(timeout=1)
        self.library_worker=threading.Thread(target=run_library,name='mikan115-library',daemon=True);self.library_worker.start()
        def run_media():
            while not self.stop_event.is_set():
                try:
                    if self.store.setting('update_maintenance')!='1':
                        self.strm_library.tick();self.strm_library.postprocess();self.strm_library.check_due();self.library.tick_media();self.media.tick()
                except Exception:
                    self.store.log('warning','library','WORKER_FAILED',code='MEDIA_WORKER_FAILED')
                self.stop_event.wait(5)
        self.media_worker=threading.Thread(target=run_media,name='mikan115-media',daemon=True);self.media_worker.start()
        def run_sonarr():
            while not self.stop_event.wait(5):
                try:
                    self.sonarr_library.tick()
                except Exception:
                    self.store.log('warning','library','WORKER_FAILED',code='SONARR_LIBRARY_WORKER_FAILED')
        self.sonarr_worker=threading.Thread(target=run_sonarr,name='mikan115-sonarr-library',daemon=True);self.sonarr_worker.start()
        def run_reconcile():
            while not self.stop_event.wait(30):
                try:
                    if self.store.setting('update_maintenance')!='1':self.reconciler.tick()
                except Exception:self.store.log('warning','library','WORKER_FAILED',code='RECONCILE_WORKER_FAILED')
        self.reconcile_worker=threading.Thread(target=run_reconcile,name='mikan115-reconcile',daemon=True);self.reconcile_worker.start()
        def run_notifications():
            import time
            next_check=0
            while not self.stop_event.is_set():
                try:
                    self.notifications.tick()
                    if time.monotonic()>=next_check:
                        next_check=time.monotonic()+180
                        self.notifications.check_services(self.alist,self.sonarr)
                except Exception:
                    self.store.log('warning','server','WORKER_FAILED',code='NOTIFICATION_WORKER_FAILED')
                self.stop_event.wait(5)
        self.notification_worker=threading.Thread(target=run_notifications,name='mikan115-notifications',daemon=True)
        self.notification_worker.start()
        def refresh_pending():
            while not self.stop_event.is_set():
                try:self.magnet_import.pending.tick()
                except Exception:self.store.log('error','server','PENDING_LOOKUP_FAILED')
                self.stop_event.wait(30)
        self.pending_worker=threading.Thread(target=refresh_pending,name='mikan115-pending',daemon=True)
        self.pending_worker.start()

    def close(self):
        self.stop_event.set()
        self.preview_wake.set()
        for worker in self.preview_workers:worker.join(timeout=25)
        if self.pending_worker:self.pending_worker.join(timeout=25)
        if self.worker:self.worker.join(timeout=25)
        if self.library_worker:self.library_worker.join(timeout=2)
        if self.notification_worker:self.notification_worker.join(timeout=2)
        if self.media_worker:self.media_worker.join(timeout=2)
        if self.sonarr_worker:self.sonarr_worker.join(timeout=2)
        if self.reconcile_worker:self.reconcile_worker.join(timeout=2)
        self.rss.close()
        self.updates.close()
        self.batch.resource_finder.close()
        if hasattr(self.catalog,'close'):self.catalog.close()


class Server(http.server.ThreadingHTTPServer):
    daemon_threads=True
    def __init__(self,address,app):
        self.app=app;self.ready=True;self.active_posts=0;self.requests=threading.Condition()
        self.assets=OrderedDict();self.asset_bytes=0;self.asset_lock=threading.Lock()
        super().__init__(address,Handler)

    def get_request(self):
        connection,address=super().get_request()
        connection.settimeout(30)
        return connection,address

    def handle_error(self,request,client_address):
        with contextlib.suppress(sqlite3.Error,OSError):
            self.app.store.log('warning','server','REQUEST_FAILED',code='REQUEST_INTERRUPTED')

    def static_asset(self,path,want_gzip):
        def signature(stat):return stat.st_mtime_ns,stat.st_size,stat.st_ino
        current=signature(path.stat())
        with self.asset_lock:
            entry=self.assets.get(path)
            if entry is None or entry[0]!=current:
                with path.open('rb') as file:
                    raw=file.read();current=signature(os.fstat(file.fileno()))
                packed=None
                etag='W/"'+hashlib.sha256(raw).hexdigest()+'"'
            else:_,raw,packed,etag=entry
            if want_gzip and len(raw)>=1024 and packed is None:packed=gzip.compress(raw,compresslevel=5,mtime=0)
            size=len(raw)+len(packed or b'')
            old=self.assets.pop(path,None)
            if old:self.asset_bytes-=len(old[1])+len(old[2] or b'')
            if size<=4*1024*1024:
                self.assets[path]=(current,raw,packed,etag);self.asset_bytes+=size
                while len(self.assets)>64 or self.asset_bytes>12*1024*1024:
                    _,removed=self.assets.popitem(last=False)
                    self.asset_bytes-=len(removed[1])+len(removed[2] or b'')
            return (packed,'gzip',etag) if want_gzip and packed is not None else (raw,None,etag)

    def set_ready(self,ready):
        with self.requests:self.ready=ready

    def start_post(self):
        with self.requests:
            if not self.ready:return False
            self.active_posts+=1
            return True

    def finish_post(self):
        with self.requests:
            self.active_posts-=1;self.requests.notify_all()

    def drain_posts(self):
        with self.requests:self.requests.wait_for(lambda:self.active_posts==0)


class Handler(http.server.BaseHTTPRequestHandler):
    server_version='Anime115/0.1'
    protocol_version='HTTP/1.1'
    def log_message(self,*args):
        pass # No request paths, query strings, account identifiers or bodies in access logs.

    @property
    def app(self):return self.server.app

    def headers_common(self,cache_control='no-store'):
        if self.close_connection:self.send_header('Connection','close')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','same-origin')
        self.send_header('X-Frame-Options','DENY')
        self.send_header('Cache-Control',cache_control)
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; img-src 'self' data: https:; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'")

    def send_json(self,data,status=200,cookie=None):
        if status>=400:
            route='settings' if self.path.startswith('/api/settings/') else 'transfer' if self.path.startswith('/api/transfers') else 'other'
            with contextlib.suppress(sqlite3.Error,OSError):
                self.app.store.log('warning' if status<500 else 'error','server','REQUEST_FAILED',code=data.get('code','REQUEST_ERROR'),status=status,route=route)
        raw=json.dumps(data,ensure_ascii=False,separators=(',',':')).encode()
        raw,encoding=self.encode_body(raw)
        self.send_response(status);self.headers_common();self.send_header('Content-Type','application/json; charset=utf-8')
        self.send_header('Vary','Accept-Encoding')
        if encoding:self.send_header('Content-Encoding',encoding)
        if cookie:self.send_header('Set-Cookie',cookie)
        self.send_header('Content-Length',str(len(raw)));self.end_headers()
        if self.command!='HEAD':self.wfile.write(raw)

    def accepts_gzip(self):
        for item in self.headers.get('Accept-Encoding','').split(','):
            parts=[x.strip() for x in item.split(';')]
            if parts[0].lower()!='gzip':continue
            try:q=next((float(x.split('=',1)[1]) for x in parts[1:] if x.startswith('q=')),1)
            except (ValueError,IndexError):q=0
            return 0<q<=1
        return False

    def encode_body(self,raw):
        if len(raw)>=1024 and self.accepts_gzip():return gzip.compress(raw,compresslevel=5,mtime=0),'gzip'
        return raw,None

    def session_token(self):
        cookie=http.cookies.SimpleCookie()
        try:cookie.load(self.headers.get('Cookie',''))
        except http.cookies.CookieError:return ''
        return cookie['mikan115_session'].value if 'mikan115_session' in cookie else ''

    def session(self,admin=False,csrf=False):
        session=self.app.auth.session(self.session_token())
        if not session:raise AppError('LOGIN_REQUIRED','请先登录本地账号',401)
        if admin and not session['user']['is_admin']:raise AppError('ADMIN_REQUIRED','需要管理员权限',403)
        if csrf and not hmac.compare_digest(self.headers.get('X-CSRF-Token','').encode(),session['csrf'].encode()):raise AppError('CSRF_REQUIRED','页面会话已变化，请刷新后重试',403)
        return session['user']

    def body_length(self):
        if self.headers.get_all('Transfer-Encoding'):
            self.close_connection=True;raise AppError('UNSUPPORTED_BODY','不支持此请求传输方式',400)
        values=self.headers.get_all('Content-Length',[])
        if not values:return 0
        if len(values)!=1 or not re.fullmatch(r'[0-9]{1,10}',values[0]):
            self.close_connection=True;raise AppError('INVALID_BODY','请求内容长度不正确')
        return int(values[0])

    def read_json(self,limit=32768):
        size=self.body_length()
        if size>limit:
            self.close_connection=True;raise AppError('BODY_TOO_LARGE','请求内容过大',413)
        raw=self.rfile.read(size)
        if len(raw)!=size:
            self.close_connection=True;raise AppError('INVALID_BODY','请求内容不完整')
        if self.headers.get_content_type()!='application/json':raise AppError('JSON_REQUIRED','请使用 JSON 请求',415)
        try:data=json.loads(raw)
        except (ValueError,UnicodeError):raise AppError('INVALID_JSON','请求内容格式不正确')
        if not isinstance(data,dict):raise AppError('INVALID_JSON','请求内容须为对象')
        return data

    def ensure_origin(self):
        origin=self.headers.get('Origin')
        if origin:
            p=urllib.parse.urlsplit(origin)
            if p.netloc!=self.headers.get('Host','') or p.scheme not in {'http','https'}:
                raise AppError('ORIGIN_REJECTED','不接受跨站操作',403)

    def route(self):
        p=urllib.parse.urlsplit(self.path);path=urllib.parse.unquote(p.path)
        if path.startswith(('/quest/','/mikan/')):path='/'+path.split('/',2)[2]
        query=urllib.parse.parse_qs(p.query)
        return path,{k:v[0] for k,v in query.items()}

    def cookie(self,token,clear=False):
        secure='; Secure' if self.app.config.secure_cookie else ''
        return f'mikan115_session={token}; Path=/; HttpOnly; SameSite=Lax; Max-Age={0 if clear else self.app.config.session_hours*3600}{secure}'

    def do_HEAD(self):self.do_GET()
    def do_GET(self):
        try:
            if self.body_length():
                self.close_connection=True;raise AppError('UNSUPPORTED_BODY','此操作不接受请求内容',400)
            path,q=self.route()
            if path=='/api/health':return self.send_json({'ok':True,'service':'mikan115','version':os.environ.get('MIKAN_RUNNING_VERSION','bundled'),'boot_id':os.environ.get('MIKAN_BOOT_ID','')})
            if not self.server.ready:raise AppError('UPDATE_IN_PROGRESS','应用启动中，请稍后再试',503)
            if path=='/api/auth/config':return self.send_json({'setup_required':self.app.auth.setup_required(),'registration_enabled':False,'auth_type':'local','cookie_login_for_115_only':True})
            if path=='/api/auth/me':
                s=self.app.auth.session(self.session_token())
                return self.send_json({'authenticated':bool(s),'user':s['user'] if s else None,'csrf_token':s['csrf'] if s else None})
            if path in ('/api/seasons','/api/config'):return self.send_json(self.app.catalog.seasons() if path.endswith('seasons') else {'download_provider':'115','approval_required':False,'local_accounts':True,'cloud_folder_scope':'dedicated'})
            if path in ('/api/mikan/weekdays','/api/season'):
                if path=='/api/season' and q.get('presentation')=='1':
                    return self.send_json(self.app.catalog.browse_season(q.get('year'),q.get('season')))
                return self.send_json(self.app.catalog.schedule(q.get('year'),q.get('season')))
            if path=='/api/homepage':
                data=self.app.catalog.schedule();items=[x for g in data['days'] for x in g['items']]
                return self.send_json({'works':items,'count':len(items),'source':data['source']})
            if path=='/api/search':
                if q.get('ranking')=='bangumi-japanese':return self.send_json(self.search_japanese_ranking(q))
                filters={key:q[key] for key in ('format','year','season','status','genre','tag','min_score','max_score','sort') if key in q}
                limit,offset=q.get('limit','100'),q.get('offset','0')
                if not re.fullmatch(r'[1-9][0-9]{0,2}',limit) or not re.fullmatch(r'[0-9]{1,5}',offset):
                    raise AppError('INVALID_PAGE','搜索页码无效')
                return self.send_json(self.app.catalog.search(q.get('q',''),limit=min(100,int(limit)),offset=int(offset),**filters))
            if path=='/api/discovery/rankings':raise AppError('ROUTE_REMOVED','功能已移除',410)
            if path=='/api/catalog/available':return self.send_json(self.app.batch.resource_finder.available_subjects())
            if path=='/api/catalog/anilist/ranking':
                if not self.app.config.anilist_catalog_enabled:
                    raise AppError('ANILIST_DISABLED','此实例未启用 AniList',503)
                return self.send_json(self.app.catalog.anilist_ranking(q.get('category','now'),q.get('page','1'),q.get('format'),q.get('genre')))
            if path.startswith('/api/bangumi/'):
                ident=path[len('/api/bangumi/'):]
                if q.get('resources')=='1':
                    data=self.app.catalog.resources(ident);return self.send_json({'subgroups':data['groups'],'subgroupsCount':len(data['groups']),'source_required':data['source_required']})
                return self.send_json(self.app.catalog.work(ident))
            if path.startswith('/api/catalog/work/'):
                ident=path[len('/api/catalog/work/'):]
                if ident.endswith('/metadata'):
                    self.session(admin=True)
                    return self.send_json(self.app.catalog.metadata_mapping(ident.removesuffix('/metadata')))
                if ident.endswith('/episodes'):
                    ident=ident[:-len('/episodes')].rstrip('/')
                    return self.send_json(self.app.catalog.work_episodes(ident,page=q.get('page','1'),
                        page_size=q.get('page_size','24'),season=q.get('season')))
                work=self.app.catalog.work(ident,include_episodes=q.get('episodes')!='0')
                return self.send_json({**work,'external_links':self.work_links(work)})
            if path=='/api/artwork/review-candidates':
                self.session(admin=True)
                return self.send_json({'candidates':self.app.catalog.artwork_review_candidates(scope=q.get('scope'),kind=q.get('kind'))})
            if path=='/api/artwork/cache':
                self.session(admin=True)
                return self.send_json({'stats':self.app.catalog.artwork_cache_stats(),'ocr':self.app.catalog.artwork_ocr_capability()})
            if path.startswith('/api/artwork/'):
                cache_key=path.removeprefix('/api/artwork/')
                if ArtworkCache.valid_key(cache_key):return self.send_artwork(cache_key)
            if path=='/api/catalog/cards':return self.send_json(self.app.catalog.browse_cards(q.get('ids','').split(',')))
            if path=='/api/calendar/month':
                session=self.app.auth.session(self.session_token())
                return self.send_json(self.app.release_calendar.list(q.get('month',''),q.get('view','collection' if session else 'all'),session['user'] if session else None))
            if path=='/api/bangumi-account':return self.send_json(self.app.collections.status(self.session()['id']))
            if path=='/api/collections':
                uid=self.session()['id']
                if 'work_id' in q:return self.send_json(self.app.collections.entry(uid,q['work_id']))
                if 'page' in q:return self.send_json(self.app.collections.browse(uid,term=q.get('q',''),
                    state=q.get('state','all'),order=q.get('order','recent'),page=q['page']))
                return self.send_json({'items':self.app.collections.list(uid)})
            if path=='/api/catalog/inventory':
                user=self.session()
                if 'ids' in q:return self.send_json(self.app.inventory.presentations(user,q['ids'].split(',')))
                ident=str(q.get('work_id') or '').strip()
                if not ident:raise AppError('WORK_REQUIRED','缺少作品编号',400)
                return self.send_json(self.app.inventory.presentation(user,ident))
            if path.startswith('/api/catalog/series/'):return self.send_json(self.app.catalog.work('series:'+path.rsplit('/',1)[1]))
            if path=='/api/resources':
                self.session();return self.send_json(self.app.catalog.resources(q.get('work_id',''),q.get('bangumi_id'),q.get('subgroup_id')))
            if path=='/api/resource-previews':
                self.session(admin=True)
                return self.send_json(self.app.batch.resource_finder.preview_cache.status())
            if path=='/api/resource-search':
                self.session()
                return self.send_json(self.app.batch.resource_finder.search(q.get('work_id',''),None,q.get('source','all'),q.get('page','1'),q.get('q',''),
                    group=q.get('group',''),refresh=q.get('refresh')=='1',
                    episode=q.get('episode'),season=q.get('season'),episode_id=q.get('episode_id')))
            if path=='/api/resource-inventory':
                return self.send_json(self.app.batch.resource_inventory(self.session(),q.get('work_id'),
                    episode=q.get('episode'),season=q.get('season'),episode_id=q.get('episode_id')))
            if path=='/api/favorite':
                user=self.session();wid=q.get('canonicalId','');found=self.app.store.one('SELECT 1 AS yes FROM favorites WHERE user_id=? AND work_id=?',(user['id'],wid))
                return self.send_json({'favorite':bool(found),'canonicalId':wid})
            if path=='/api/quota':
                s=self.app.auth.session(self.session_token());return self.send_json({'authenticated':bool(s),'used':0,'remaining':None,'limit':None,'approval_required':False})
            if path=='/api/library' and 'mikan_ids' in q:
                user=self.session()
                ids=q['mikan_ids'].split(',')
                if len(ids)>500:raise AppError('INVALID_LIBRARY_IDS','一次最多查询 500 部作品')
                return self.send_json(self.app.library.summary(user,list(dict.fromkeys(Batch.source_id(i) for i in ids))))
            if path=='/api/library/registered':
                user=self.session(admin=True)
                return self.send_json(self.app.reconciler.confirmed_work_ids(user,q.get('page','1')))
            if path in ('/api/transfers','/api/my-requests','/api/library'):
                user=self.session()
                if path=='/api/transfers' and 'page' in q:
                    return self.send_json(self.app.workflow.page(user,q['page'],ready=q.get('ready')=='1',
                        mine=q.get('scope')=='mine',published=q.get('published')=='1',work_id=q.get('work_id')))
                tasks=self.app.workflow.list(user)
                if path=='/api/library':return self.send_json({'items':tasks,'series':[],'count':len(tasks),'source':'115'})
                return self.send_json({'tasks':tasks,'requests':tasks,'count':len(tasks)})
            m=re.fullmatch(r'/api/transfers/([a-f0-9]{32})',path)
            if m:return self.send_json(self.app.workflow.get(self.session(),m[1]))
            m=re.fullmatch(r'/api/transfers/([a-f0-9]{32})/download/([a-f0-9]{32})',path)
            if m:return self.send_download(self.session(),m[1],m[2])
            m=re.fullmatch(r'/api/tasks/([a-f0-9]{32})/vps-download',path)
            if m:return self.send_json(self.app.library.task(self.session(),m[1]))
            m=re.fullmatch(r'/api/tasks/([a-f0-9]{32})/probe',path)
            if m:
                user=self.session();self.app.library._authorize(user,self.app.library._task_row(m[1]))
                return self.send_json({**self.app.media_probe.results(m[1]),'ffprobe':self.probe_status()})
            if path=='/api/auto-downloader':
                user=self.session()
                return self.send_json(self.app.rss.automation.state(user))
            if path=='/api/subscriptions':return self.send_json({'subscriptions':self.app.rss.list(self.session(),q.get('scope')=='all'),'settings':self.app.rss.settings()})
            if path=='/api/subscriptions/calendar':
                return self.send_json(self.app.calendar.list(self.session(),q.get('page','1'),home=q.get('view')=='home'))
            if path=='/api/subscriptions/aggregate':
                return self.send_json({'feeds':self.app.rss.aggregate_list(self.session())})
            m=re.fullmatch(r'/api/subscriptions/aggregate/([a-f0-9]{32})/candidates',path)
            if m:return self.send_json({'candidates':self.app.rss.aggregate_candidates(self.session(),m[1])})
            if path=='/api/subscriptions/options':
                self.session();return self.send_json(self.app.rss.options(q.get('work_id',''),q.get('bangumi_id')))
            if path=='/api/subscriptions/search':
                self.session();return self.send_json(self.app.tracking_catalog.search(q.get('q',''),q.get('tmdb')=='1'))
            m=re.fullmatch(r'/api/subscriptions/([a-f0-9]{32})/options',path)
            if m:return self.send_json(self.app.rss.configuration_for(self.app.rss.authorize(self.session(),m[1])))
            if path=='/api/subtitle-groups':
                self.session();term=str(q.get('q',''))[:80]
                return self.send_json({'groups':self.app.store.all('SELECT group_id id,name,count(DISTINCT bangumi_id) works FROM work_groups WHERE name LIKE ? GROUP BY group_id,name ORDER BY works DESC,name LIMIT 1000',('%'+term+'%',))})
            m=re.fullmatch(r'/api/subscriptions/([a-f0-9]{32})/history',path)
            if m:return self.send_json(self.app.rss.history(self.session(),m[1]))
            if path=='/api/settings/sonarr':
                self.session(admin=True);return self.send_json(self.app.sonarr.status(check=True))
            if path=='/api/settings/storage-backend':
                self.session(admin=True);return self.send_json(self.app.storage_backend_status())
            if path in ('/api/settings/alist','/api/settings/openlist'):
                self.session(admin=True);return self.send_json(self.app.storage_service_settings(path.rsplit('/',1)[1]))
            if path=='/api/settings/connection':
                self.session(admin=True);return self.send_json(self.app.workflow.connection_status())
            if path=='/api/settings/connection/directories':
                self.session(admin=True);return self.send_json(self.app.workflow.browse_directories(q.get('parent_id','0')))
            if path=='/api/settings/library/directories':
                self.session(admin=True);return self.send_json(browse_directories(self.app.library,q.get('parent_id','')))
            if path=='/api/settings/connection/default-directory':
                self.session(admin=True)
                return self.send_json(self.app.workflow.get_default_directory())
            if path=='/api/settings/library/directory':
                self.session(admin=True)
                return self.send_json({'selected':self.app.library.get_default_root()})
            if path=='/api/settings/metadata':
                self.session(admin=True);return self.send_json(self.app.metadata.status())
            if path=='/api/settings/metadata/refresh':
                self.session(admin=True)
                from .catalog_background import catalog_refresh_intervals
                return self.send_json(catalog_refresh_intervals(self.app.store))
            if path=='/api/settings/metadata/refresh/daily':
                self.session(admin=True)
                from .catalog_background import catalog_daily_schedule
                return self.send_json(catalog_daily_schedule(self.app.store))
            if path=='/api/settings/updates':
                self.session(admin=True);return self.send_json(self.app.updates.status())
            if path=='/api/settings/naming':
                self.session(admin=True)
                raw=self.app.store.setting('naming_template','{}')
                try:config=naming_templates.validate(json.loads(raw))
                except (TypeError,ValueError,AppError):config=naming_templates.validate({})
                return self.send_json({'config':config})
            if path=='/api/settings/logs':
                self.session(admin=True);return self.send_json(self.app.diagnostics.logs(q.get('level',''),q.get('limit','50')))
            if path=='/api/settings/diagnostics':
                self.session(admin=True);return self.send_json(self.app.diagnostics.report())
            if path=='/api/settings/notifications':
                self.session(admin=True);return self.send_json(self.app.notifications.status())
            if path=='/api/settings/notifications/inbox':
                self.session(admin=True);return self.send_json(self.app.notifications.inbox())
            if path=='/api/settings/media':
                self.session(admin=True);return self.send_json({**self.app.media.status(),'nfo_enabled':self.app.store.setting('nfo_enabled','0')=='1',
                    'strm_origin':self.app.store.setting('strm_origin','')})
            if path in ('/api/settings/resource-limits','/api/settings/traffic'):
                self.session(admin=True);return self.send_json({**self.app.limits.status(self.app.library.root),'ffprobe':self.probe_status()})
            if path=='/api/settings/reconcile':
                self.session(admin=True);return self.send_json(self.app.reconciler.latest())
            m=re.fullmatch(r'/api/settings/reconcile/runs/([A-Fa-f0-9]{16,64})',path)
            if m:
                self.session(admin=True);return self.send_json(self.app.reconciler.run(m[1]))
            if path=='/api/strm':
                user=self.session()
                if q.get('availability')=='1':return self.send_json({'enabled':bool(self.app.store.setting('strm_origin'))})
                return self.send_json(self.app.strm_library.status(user,q.get('transfer_id','')))
            m=re.fullmatch(r'/api/settings/media/([^/]+)/libraries',path)
            if m:
                self.session(admin=True);return self.send_json({'libraries':self.app.media.libraries(m[1])})
            m=re.fullmatch(r'/api/strm/([^/]+)',path)
            if m:return self.send_strm(m[1])
            if path=='/api/transfers/pending':
                return self.send_json(self.app.magnet_import.pending.list(self.session()))
            m=re.fullmatch(r'/api/tmdb/title/(tv|movie)/(\d+)',path)
            if m:
                season=q.get('season')
                if season is not None and (m[1]!='tv' or not re.fullmatch(r'[0-9]{1,5}',season)):
                    raise AppError('INVALID_SEASON','季号不正确')
                season=int(season) if season is not None else None
                result=self.app.catalog.tmdb_work(m[1],m[2],season)
                if result:return self.send_json({'result':result,'source':'catalog'})
                if not self.app.metadata.status()['tmdb_configured']:return self.send_json({'result':{},'source':'catalog'})
                return self.send_json({'result':self.app.metadata.title(m[1],m[2],season),'source':'TMDB'})
            if path=='/api/tmdb/search':return self.send_json({'results':[]})
            if path.startswith('/api/tmdb/person/'):
                ident=path.rsplit('/',1)[-1]
                if not ident.isdigit():raise AppError('NOT_FOUND','人物不存在',404)
                result=self.app.catalog.person(ident)
                if self.app.metadata.status()['tmdb_configured']:
                    try:
                        live=self.app.metadata.call('/person/'+ident,{'language':'zh-CN','append_to_response':'combined_credits'})
                        if str(live.get('id'))==ident:result={**live,'profile_url':self.app.metadata.image(live.get('profile_path'),'w185')}
                    except AppError:
                        if not result:raise
                return self.send_json({'result':result})
            if path.startswith('/api/'):
                raise AppError('ROUTE_REMOVED','此旧流程已移除，请使用直接转存任务',410)
            return self.send_static(path)
        except AppError as e:self.send_json({'error':e.message,'message':e.message,'code':e.code},e.status)
        except (BrokenPipeError,ConnectionError):self.close_connection=True
        except Exception:self.send_json({'error':'服务暂时无法处理请求','code':'INTERNAL_ERROR'},500)

    def do_POST(self):
        if not self.server.start_post():
            self.close_connection=True
            return self.send_json({'error':'应用启动中，请稍后再试','code':'UPDATE_IN_PROGRESS'},503)
        try:self.handle_post()
        finally:self.server.finish_post()

    def handle_post(self):
        try:
            # Consume the bounded body before rejecting its origin, so the
            # HTTP connection cannot retain unread JSON as a next request.
            path,q=self.route();data=self.read_json(262144 if path=='/api/transfers/import' else 32768);self.ensure_origin()
            if path=='/api/auth/setup':
                user=self.app.auth.create_user(data.get('username'),data.get('password'),admin=True,first=True,setup_token=data.get('setup_token',''))
                return self.send_json({'success':True,'user':user},201)
            if path=='/api/auth/login':
                token,csrf,user=self.app.auth.login(data.get('username',''),data.get('password',''),self.client_address[0])
                return self.send_json({'success':True,'authenticated':True,'user':user,'csrf_token':csrf},cookie=self.cookie(token))
            if path.startswith('/api/auth/') and path not in ('/api/auth/logout','/api/auth/password/change'):
                raise AppError('ROUTE_REMOVED','请使用本地账号登录',410)
            user=self.session(csrf=True)
            m=re.fullmatch(r'/api/transfers/pending/([a-f0-9]{32})/(candidates|confirm|plan|submit)',path)
            if m:
                return self.send_json(self.app.magnet_import.pending_action(user,m[1],m[2],data),202 if m[2]=='submit' else 200)
            if path=='/api/auto-downloader':
                return self.send_json(self.app.rss.automation.command(user,data))
            m=re.fullmatch(r'/api/catalog/work/([\w:~.-]{1,100})/(metadata|episodes/refresh)',path)
            if m:
                self.session(admin=True)
                if m[2]=='metadata':return self.send_json(self.app.catalog.update_metadata_mapping(m[1],data))
                return self.send_json(self.app.catalog.refresh_work_episode_images(m[1],season=data.get('season')))
            if path=='/api/resource-previews':
                self.session(admin=True)
                if set(data)!={'paused'} or type(data['paused']) is not bool:
                    raise AppError('INVALID_PREVIEW_CONTROL','暂停参数无效')
                cache=self.app.batch.resource_finder.preview_cache
                cache.set_paused(data['paused'])
                self.app.preview_wake.set()
                return self.send_json(cache.status())
            if path=='/api/artwork/cache/budget':
                self.session(admin=True)
                if set(data)!={'kind','mib'} or type(data['mib']) is not int or not 1<=data['mib']<=32768:
                    raise AppError('INVALID_ARTWORK','图片容量参数无效')
                return self.send_json(self.app.catalog.configure_artwork_cache_budget(data['kind'],data['mib']*1048576))
            if path=='/api/artwork/cache/clear':
                self.session(admin=True)
                if set(data)-{'kind'}:raise AppError('INVALID_ARTWORK','图片参数无效')
                return self.send_json(self.app.catalog.clear_artwork_cache(data.get('kind')))
            if path=='/api/artwork/candidates/discover':
                self.session(admin=True)
                if set(data)!={'work_id','kind'} or not isinstance(data['work_id'],str) or not re.fullmatch(r'[\w:~.-]{1,100}',data['work_id']):
                    raise AppError('INVALID_ARTWORK','图片参数无效')
                return self.send_json({'items':self.app.catalog.discover_artwork_candidates(data['work_id'],data['kind'])})
            if path=='/api/artwork/candidates/approve':
                self.session(admin=True)
                if set(data)!={'candidate_id'}:raise AppError('INVALID_ARTWORK','图片候选无效')
                return self.send_json(self.app.catalog.approve_artwork_candidate_id(data['candidate_id']))
            if path=='/api/bangumi-account':
                if set(data)=={'token'}:return self.send_json(self.app.collections.bind(user['id'],data['token']))
                if data=={'unlink':True}:return self.send_json(self.app.collections.unbind(user['id']))
                raise AppError('INVALID_BANGUMI_ACCOUNT','Bangumi 设置无效')
            if path=='/api/collections/pull':
                return self.send_json(self.app.collections.pull(user['id'],data.get('offset',0)))
            if path=='/api/collections':
                ident=data.get('work_id')
                action=data.get('action','save')
                if action=='remove':return self.send_json(self.app.collections.remove(user['id'],ident))
                if action in ('push','use_bangumi'):
                    return self.send_json(self.app.collections.synchronize(user['id'],ident,use_bangumi=action=='use_bangumi'))
                if action=='save':return self.send_json(self.app.collections.save(user['id'],ident,data))
                raise AppError('INVALID_COLLECTION','收藏操作无效')
            if path=='/api/subscriptions/calendar':
                return self.send_json(self.app.calendar.set_timezone(user,data.get('timezone')))
            if path=='/api/auth/logout':
                self.app.auth.logout(self.session_token());return self.send_json({'success':True},cookie=self.cookie('',True))
            if path=='/api/auth/password/change':
                self.app.auth.change_password(user['id'],str(data.get('old_password') or data.get('oldPassword') or ''),str(data.get('new_password') or data.get('newPassword') or ''))
                return self.send_json({'success':True,'reauthenticate':True},cookie=self.cookie('',True))
            if path=='/api/settings/connection':
                self.session(admin=True)
                allowed={'cookie','cookie_source','alist_password','alist_token'}
                if set(data)-allowed:raise AppError('INVALID_CONNECTION_FIELDS','连接设置包含不允许的字段')
                return self.send_json(self.app.workflow.bind(data.get('cookie',''),cookie_source=data.get('cookie_source'),alist_password=data.get('alist_password',''),alist_token=data.get('alist_token','')))
            if path=='/api/settings/connection/verify':
                self.session(admin=True)
                if set(data)-{'cookie','cookie_source'}:raise AppError('INVALID_CONNECTION_FIELDS','CK 设置无效')
                return self.send_json(self.app.workflow.verify_cookie(data.get('cookie',''),cookie_source=data.get('cookie_source','third_party')))
            if path=='/api/settings/connection/directory':
                self.session(admin=True)
                with self.app.workflow.connection_lock:
                    if set(data)=={'name'}:
                        self.app.library.validate_root(data['name'])
                        result=self.app.workflow.configure_directory(data['name'])
                        self.app.library.migrate_root()
                    elif set(data)=={'directory_id'} or (set(data)=={'name','create'} and data['create'] is True):
                        legacy_default=None
                        if not self.app.store.setting('library_selected_root'):
                            self.app.library.migrate_root()
                            legacy_default=self.app.store.setting('library_root_name','anime')
                        result=self.app.workflow.configure_directory(**data)
                        if legacy_default is not None:register_root(self.app.library,legacy_default)
                    else:raise AppError('INVALID_CONNECTION_FIELDS','目录设置无效')
                return self.send_json(result)
            if path=='/api/settings/connection/default-directory':
                self.session(admin=True)
                cid=data.get('directory_id')
                if set(data)!={'directory_id'} or not isinstance(cid,str) or not re.fullmatch(r'[1-9][0-9]{0,19}',cid):
                    raise AppError('INVALID_CONNECTION_FIELDS','请选择 115 目标目录')
                with self.app.workflow.connection_lock:
                    if self.app.store.setting('update_maintenance')=='1':raise AppError('UPDATE_IN_PROGRESS','更新中，请稍后再试',503)
                    if cid==str(self.app.store.binding()['root_cid']):self.app.workflow.scope()
                    else:self.app.layout.approve_directory(cid)
                    return self.send_json(self.app.workflow.set_default_directory(cid))
            if path=='/api/settings/connection/approve-directory':
                self.session(admin=True)
                if set(data)!={'directory_id'}:raise AppError('INVALID_CONNECTION_FIELDS','目录设置无效')
                return self.send_json(self.app.layout.approve_directory(data['directory_id']))
            if path=='/api/settings/library/directory':
                self.session(admin=True)
                if set(data)!={'path','create','default'} or type(data['create']) is not bool or type(data['default']) is not bool:
                    raise AppError('INVALID_CONNECTION_FIELDS','目录设置无效')
                with self.app.workflow.connection_lock:
                    if self.app.store.setting('update_maintenance')=='1':raise AppError('UPDATE_IN_PROGRESS','更新中，请稍后再试',503)
                    return self.send_json(register_root(self.app.library,data['path'],create=data['create'],default=data['default']))
            if path=='/api/settings/feedback':
                self.session(admin=True);return self.send_json(self.app.diagnostics.feedback(data))
            if path=='/api/settings/notifications':
                self.session(admin=True,csrf=True);return self.send_json(self.app.notifications.configure(data))
            if path=='/api/settings/notifications/test':
                self.session(admin=True,csrf=True);return self.send_json(self.app.notifications.test(data.get('channel')))
            if path=='/api/settings/notifications/read':
                self.session(admin=True,csrf=True);return self.send_json(self.app.notifications.mark_read(data.get('id','')))
            if path=='/api/settings/notifications/retry':
                self.session(admin=True,csrf=True);return self.send_json(self.app.notifications.retry(data.get('id'),data.get('channel')))
            if path=='/api/settings/media':
                self.session(admin=True)
                if set(data)=={'nfo_enabled'} and type(data['nfo_enabled']) is bool:
                    self.app.store.set_setting('nfo_enabled','1' if data['nfo_enabled'] else '0')
                    return self.send_json({'nfo_enabled':data['nfo_enabled']})
                if set(data)=={'strm_origin'} and isinstance(data['strm_origin'],str):
                    value=media_url(data['strm_origin']) if data['strm_origin'].strip() else ''
                    if value and urllib.parse.urlsplit(value).path:
                        raise AppError('INVALID_STRM_ORIGIN','请输入不含路径的播放地址')
                    previous=self.app.store.setting('strm_bound_origin','')
                    if value and previous and value!=previous and self.app.store.one("SELECT 1 FROM strm_items WHERE status IN ('ACTIVE','WRITING') LIMIT 1"):
                        raise AppError('STRM_ORIGIN_IN_USE','现有 STRM 正在使用原地址',409)
                    with self.app.workflow.connection_lock,self.app.store.transaction() as db:
                        db.execute("INSERT OR REPLACE INTO settings VALUES('strm_origin',?)",(value,))
                        if value:db.execute("INSERT OR REPLACE INTO settings VALUES('strm_bound_origin',?)",(value,))
                    return self.send_json({'strm_origin':value})
                return self.send_json(self.app.media.configure(data.get('id'),data))
            if path=='/api/settings/resource-limits':
                self.session(admin=True,csrf=True)
                if 'paused' in data:
                    if set(data)!={'paused'} or type(data['paused']) is not bool:
                        raise AppError('INVALID_RESOURCE_LIMITS','限制设置无效',400)
                    return self.send_json(self.app.limits.resume() if not data['paused'] else self.app.limits.pause())
                try:
                    return self.send_json(self.app.limits.configure(data))
                except (TypeError,ValueError):
                    raise AppError('INVALID_RESOURCE_LIMITS','限制设置无效',400) from None
            m=re.fullmatch(r'/api/tasks/([a-f0-9]{32})/probe',path)
            if m:
                user=self.session(csrf=True);row=self.app.library._task_row(m[1]);self.app.library._authorize(user,row)
                if not self.app.limits.config()['ffprobe_enabled']:
                    raise AppError('FFPROBE_DISABLED','请先启用媒体检测',409)
                file_ids=data.get('file_ids')
                if file_ids is not None and (not isinstance(file_ids,list) or len(file_ids)>50):
                    raise AppError('MEDIA_PROBE_FILE_INVALID','所选媒体文件无效',400)
                return self.send_json(self.app.media_probe.probe_task(m[1],file_ids))
            if path=='/api/settings/reconcile/scan':
                self.session(admin=True,csrf=True)
                if set(data)-{'scope','root_name','series_key','cloud_dirs'}:raise AppError('INVALID_SCAN_FIELDS','扫描设置无效')
                return self.send_json(self.app.reconciler.scan(str(data.get('scope') or 'local'),root_name=data.get('root_name',''),series_key=data.get('series_key',''),cloud_dirs=data.get('cloud_dirs') or ()),202)
            m=re.fullmatch(r'/api/settings/reconcile/plans/([A-Fa-f0-9]{16,64})/confirm',path)
            if m:
                self.session(admin=True,csrf=True)
                if set(data)-{'entry_ids','work_id','season'}:raise AppError('INVALID_RECONCILE_FIELDS','确认数据无效')
                return self.send_json(self.app.reconciler.confirm(m[1],data.get('entry_ids',[]),work_id=data.get('work_id',''),season=data.get('season')))
            m=re.fullmatch(r'/api/settings/media/([^/]+)/(check|retry)',path)
            if m:
                self.session(admin=True)
                return self.send_json(self.app.media.check(m[1]) if m[2]=='check' else self.app.media.retry_failed(m[1]))
            m=re.fullmatch(r'/api/settings/media/([^/]+)/refresh',path)
            if m:
                self.session(admin=True);return self.send_json(self.app.media.refresh_selected(m[1]),202)
            if path=='/api/settings/metadata':
                self.session(admin=True)
                if set(data)-{'tmdb_credential','clear_tmdb'}:raise AppError('INVALID_METADATA_FIELDS','设置无效')
                return self.send_json(self.app.metadata.configure(data.get('tmdb_credential',''),clear=data.get('clear_tmdb') is True))
            if path=='/api/settings/metadata/refresh':
                self.session(admin=True)
                from .catalog_background import catalog_refresh_intervals
                return self.send_json(catalog_refresh_intervals(self.app.store,data))
            if path=='/api/settings/metadata/refresh/daily':
                self.session(admin=True)
                from .catalog_background import catalog_daily_schedule
                return self.send_json(catalog_daily_schedule(self.app.store,data))
            if path=='/api/settings/sonarr':
                self.session(admin=True);return self.send_json(self.app.sonarr.configure(data))
            if path=='/api/settings/storage-backend':
                self.session(admin=True);return self.send_json(self.app.switch_storage_backend(data))
            if path in ('/api/settings/alist','/api/settings/openlist'):
                self.session(admin=True);return self.send_json(self.app.storage_service_settings(path.rsplit('/',1)[1],data))
            if path=='/api/settings/following':
                self.session(admin=True);return self.send_json(self.app.rss.configure(data))
            if path=='/api/settings/following/apply':
                self.session(admin=True);return self.send_json(self.app.rss.apply_globals(user,data))
            if path=='/api/settings/updates':
                self.session(admin=True)
                if 'action' in data:
                    if set(data)!={'action'}:raise AppError('INVALID_UPDATE','更新操作无效')
                    return self.send_json(self.app.updates.run(data['action']),202)
                return self.send_json(self.app.updates.configure(data))
            if path=='/api/settings/naming':
                self.session(admin=True)
                config=naming_templates.validate(data)
                naming_templates.preview(config)
                self.app.store.set_setting('naming_template',json.dumps(config,ensure_ascii=False,separators=(',',':')))
                return self.send_json({'config':config})
            if path=='/api/settings/naming/preview':
                self.session(admin=True)
                config=naming_templates.validate(data.get('config') or {})
                return self.send_json(naming_templates.preview(config))
            if path=='/api/library/actions':
                return self.send_json(self.app.batch.action(user,data),202 if 'digest' in data else 200)
            if path=='/api/resource-inventory':
                if 'work_id' not in data or set(data)-{'work_id','episode','season','episode_id'}:
                    raise AppError('INVALID_RELEASES','库存参数无效')
                return self.send_json(self.app.batch.resource_inventory(user,refresh=True,**data))
            if path=='/api/resource-acquisitions':
                return self.send_json(self.app.batch.acquire_resources(user,data),202)
            if path=='/api/transfers/import':
                return self.send_json(self.app.magnet_import.plan(user,data),202 if 'digest' in data else 200)
            if path=='/api/library/downloads':
                ids=data.get('task_ids')
                if set(data)!={'task_ids'} or not isinstance(ids,list) or not 1<=len(ids)<=100 or any(
                        not isinstance(tid,str) or not re.fullmatch('[a-f0-9]{32}',tid) for tid in ids):
                    raise AppError('INVALID_LIBRARY_TASKS','请选择要下载的转存任务')
                tasks=[];failed=[]
                for tid in dict.fromkeys(ids):
                    try:tasks.append(self.app.library.request(user,tid,{}))
                    except AppError as error:failed.append({'transfer_id':tid,'code':error.code,'message':error.message})
                return self.send_json({'tasks':tasks,'failed':failed},202)
            m=re.fullmatch(r'/api/transfers/([a-f0-9]{32})/strm',path)
            if m:
                return self.send_json(self.app.strm_library.create(user,m[1],data),201)
            if path=='/api/strm/queue':
                if set(data)!={'task_ids'}:raise AppError('INVALID_STRM_REQUEST','请选择转存任务')
                return self.send_json(self.app.strm_library.requests(user,data['task_ids']),202)
            m=re.fullmatch(r'/api/strm/([a-f0-9]{32})/(check|repair)',path)
            if m:return self.send_json(self.app.strm_library.inspect(user,m[1],repair=m[2]=='repair'))
            m=re.fullmatch(r'/api/strm/([a-f0-9]{32})/revoke',path)
            if m:
                with self.app.workflow.connection_lock:return self.send_json(self.app.strm.revoke(m[1],user['id']))
            if path=='/api/library/resources':
                if set(data)-{'mikan_id','release_ids','rules'}:raise AppError('INVALID_RELEASES','下载参数无效')
                result=self.app.batch.selected(user,data.get('mikan_id'),data.get('release_ids'),data.get('rules'),destination='vps')
                return self.send_json(result,202)
            m=re.fullmatch(r'/api/tasks/([a-f0-9]{32})/vps-download',path)
            if m:
                if set(data)-{'file_ids'}:raise AppError('INVALID_LIBRARY_FILES','请选择要下载的文件')
                return self.send_json(self.app.library.request(user,m[1],data),202)
            m=re.fullmatch(r'/api/tasks/([a-f0-9]{32})/vps-download/retry',path)
            if m:
                if data:raise AppError('INVALID_LIBRARY_FILES','重试请求无效')
                return self.send_json(self.app.library.retry(user,m[1]),202)
            if path=='/api/transfers':
                if set(data)&{'cid','folder_id','wp_path_id','path','mount_path','task_path','root_cid'}:raise AppError('FOLDER_OVERRIDE_FORBIDDEN','普通转存请求不能指定或改变目标目录',403)
                if 'release_ids' in data:
                    if set(data)-{'mikan_id','release_ids','rules'}:raise AppError('INVALID_RELEASES','批量转存参数无效')
                    return self.send_json(self.app.batch.selected(user,data.get('mikan_id'),data['release_ids'],data.get('rules')),202)
                naming=None
                if data.get('magnet'):
                    from .magnet_import import describe, normalize_magnet
                    ident,magnet=normalize_magnet(data['magnet'])
                    title=data.get('title') or urllib.parse.parse_qs(urllib.parse.urlsplit(magnet).query).get('dn',[''])[0]
                    if not isinstance(title,str) or len(title)>1000:
                        raise AppError('INVALID_MAGNETS','资源标题无效')
                    pending=self.app.magnet_import.pending.save(user,describe(ident,magnet,title),'cloud',
                        '请确认作品及季集',source_reference={'work_id':data.get('work_id')})
                    return self.send_json({'success':True,'approval_required':True,'pending':[pending]},202)
                else:
                    magnet,title,work_id=self.app.catalog.resolve_resource(data)
                    bid=str(data.get('bangumi_id') or (work_id if str(work_id).isdigit() else ''))
                    if bid.isdigit():
                        naming={'work_id':work_id,'bangumi_id':bid,'resource_hash':str(data.get('resource_hash') or '').lower(),
                                'rules':releases.rules({}),'release':releases.parse(title)}
                task=self.app.workflow.create(user,magnet,title,work_id,naming=naming)
                return self.send_json({'success':True,'approval_required':False,'task':task},202)
            m=re.fullmatch(r'/api/transfers/([a-f0-9]{32})/(refresh|retry)',path)
            if m:
                self.app.workflow.authorize(user,m[1])
                if m[2]=='retry':task=self.app.workflow.retry(user,m[1])
                else:self.app.workflow.poll(m[1],True);task=self.app.workflow.get(user,m[1])
                return self.send_json({'task':task})
            if path=='/api/subscriptions':return self.send_json(self.app.rss.create(user,data),201)
            if path=='/api/subscriptions/aggregate':return self.send_json(self.app.rss.aggregate_create(user,data),201)
            m=re.fullmatch(r'/api/subscriptions/aggregate/([a-f0-9]{32})/(preview|confirm)',path)
            if m:
                if m[2]=='preview':return self.send_json(self.app.rss.aggregate_discover(user,m[1]))
                if set(data)-{'item_keys'}:raise AppError('INVALID_FEED','聚合 RSS 确认参数无效')
                return self.send_json(self.app.rss.aggregate_confirm(user,m[1],data.get('item_keys')))
            m=re.fullmatch(r'/api/subscriptions/aggregate/([a-f0-9]{32})(?:/(discover))?',path)
            if m:
                if m[2]:return self.send_json(self.app.rss.aggregate_update(user,m[1],{'discover':True}))
                return self.send_json(self.app.rss.aggregate_update(user,m[1],data))
            if path=='/api/subscriptions/tmdb':return self.send_json(self.app.tracking_catalog.choose(data))
            if path=='/api/subscriptions/options':
                return self.send_json(self.app.rss.configuration(user,data))
            if path=='/api/subscriptions/preview':return self.send_json(self.app.rss.preview(user,data))
            m=re.fullmatch(r'/api/subscriptions/([a-f0-9]{32})/(preview|check)',path)
            if m:
                if m[2]=='preview':return self.send_json(self.app.rss.preview(user,data,m[1]))
                sub=self.app.rss.authorize(user,m[1]);self.app.store.binding();self.app.rss.poll(sub)
                return self.send_json(self.app.rss.history(user,m[1]))
            m=re.fullmatch(r'/api/subscriptions/([a-f0-9]{32})',path)
            if m:return self.send_json(self.app.rss.update(user,m[1],data))
            m=re.fullmatch(r'/api/transfers/([a-f0-9]{32})/rename',path)
            if m:
                if data.get('preview') is True:return self.send_json(self.app.organizer.public(self.app.organizer.preview(user,m[1],data.get('rename_rules'))))
                return self.send_json(self.app.organizer.apply(user,m[1],str(data.get('digest') or ''),data.get('rename_rules')))
            if path=='/api/favorite':
                wid=str(data.get('canonicalId') or '');self.app.catalog.work(wid)
                with self.app.store.transaction() as c:
                    if data.get('favorite'):c.execute('INSERT OR IGNORE INTO favorites VALUES(?,?)',(user['id'],wid))
                    else:c.execute('DELETE FROM favorites WHERE user_id=? AND work_id=?',(user['id'],wid))
                return self.send_json({'favorite':bool(data.get('favorite')),'canonicalId':wid})
            raise AppError('ROUTE_REMOVED','此旧流程已移除，请使用直接转存任务',410)
        except AppError as e:self.send_json({'error':e.message,'message':e.message,'code':e.code},e.status)
        except (BrokenPipeError,ConnectionError):self.close_connection=True
        except Exception:self.send_json({'error':'服务暂时无法处理请求','code':'INTERNAL_ERROR'},500)

    def probe_status(self):
        return {**self.app.media_probe.status(),'enabled':self.app.limits.config()['ffprobe_enabled']}

    def send_strm(self,token):
        if not self.app.store.setting('strm_origin',''):raise AppError('STRM_DISABLED','STRM 已停用',404)
        record=self.app.strm.resolve(token)
        user=self.app.store.one('SELECT id,is_admin FROM users WHERE id=? AND disabled=0',(record['owner_user_id'],))
        if not user:raise AppError('STRM_NOT_FOUND','STRM 文件不可用',404)
        self.send_download(user,record['transfer_id'],record['file_id'],inline=True,expected_size=record['size'])

    def work_links(self,work):
        ids=work.get('provider_ids') or {}
        links={}
        if (work.get('tmdb_mapping') or {}).get('status')!='multiple_works':
            for source,pattern in {'bangumi':'https://bgm.tv/subject/{}','mal':'https://myanimelist.net/anime/{}',
                    'anilist':'https://anilist.co/anime/{}','anidb':'https://anidb.net/anime/{}'}.items():
                ident=str(ids.get(source) or '')
                if re.fullmatch(r'[1-9]\d{0,11}',ident):links[source]=pattern.format(ident)
        scope=self.app.catalog.tmdb_scope(work)
        if scope:
            kind,ident,season,episode=scope
            url=f'https://www.themoviedb.org/{kind}/{ident}'
            if kind=='tv' and season is not None:url+=f'/season/{season}'
            if episode is not None:url+=f'/episode/{episode}'
            links['tmdb']=url
        return links

    def search_japanese_ranking(self,query):
        limit,offset=(query.get(key,default) for key,default in (('limit','25'),('offset','0')))
        if not re.fullmatch(r'[1-9][0-9]{0,2}',limit) or not re.fullmatch(r'[0-9]{1,3}',offset):
            raise AppError('INVALID_PAGE','榜单页码无效')
        ranking=self.app.bangumi_ranking
        catalogue=self.app.catalog
        limit,offset=min(int(limit),ranking.default_limit),int(offset)
        def local_snapshot(refreshing):
            return {'source':'catalog','results':[],'refreshing':refreshing}
        snapshot=ranking.snapshot(background=catalogue.pending_refresh,cold_fallback=local_snapshot)
        if snapshot['source']=='catalog':
            result=catalogue.search('',limit=limit,offset=offset,sort='rating',min_score='0.1')
            return {**result,'mode':'bangumi-japanese','ranking_scope':'local-bangumi-score',
                    'source':'catalog','complete':False,'refreshing':snapshot['refreshing']}
        ids=[row['bangumiId'] for row in snapshot['results']]
        candidates=catalogue.seed_rows("WHERE CAST(json_extract(payload,'$.provider_ids.bangumi') AS TEXT) IN ("
            +','.join('?' for _ in ids)+')',ids,700)
        result=ranking.entries(catalogue.browse_unique(row for row in candidates if catalogue.browse_subject(row)),
            limit=limit,offset=offset,snapshot=snapshot)
        public=[row for row in result['results'] if str(row['id']).startswith('public:bangumi:')]
        if public:
            missing=catalogue.seed_rows('WHERE id IN ('+','.join('?' for _ in public)+')',[r['id'] for r in public],len(public))
            existing={row['id'] for row in missing}
            catalogue.save_works([row for row in public if row['id'] not in existing])
        projected=catalogue.browse_presentations(result['results'])
        result['results']=[{**row,'source_position':source['source_position'],'bangumi_rank':source['bangumi_rank']}
                           for row,source in zip(projected,result['results'])]
        return result

    def send_static(self,path):
        if '..' in path.split('/') or '\\' in path or '\0' in path:raise AppError('NOT_FOUND','页面不存在',404)
        root=self.app.config.root
        is_asset=path.startswith(('/assets/','/static/','/provider-logos/')) or path=='/artwork-placeholder.svg'
        if path.startswith('/assets/'):target=root/'static'/path.lstrip('/')
        elif path.startswith('/static/'):target=root/path.lstrip('/')
        elif path.startswith('/provider-logos/'):target=root/'static'/path.lstrip('/')
        elif path=='/artwork-placeholder.svg':target=root/'static/artwork-placeholder.svg'
        else:target=root/'templates/index.html'
        target=target.resolve()
        allowed_root=(root/'static').resolve() if is_asset else (root/'templates').resolve()
        if not target.is_relative_to(allowed_root) or not target.is_file():raise AppError('NOT_FOUND','资源不存在',404)
        if is_asset and target.suffix.lower() not in {'.js','.css','.html','.svg','.png','.jpg','.jpeg','.webp','.ico','.woff','.woff2','.ttf'}:
            raise AppError('NOT_FOUND','资源不存在',404)
        raw,encoding,etag=self.server.static_asset(target,self.accepts_gzip() and target.suffix.lower() in {'.html','.js','.css','.svg'})
        cache='public, max-age=0, must-revalidate' if is_asset else 'no-store'
        if is_asset and self.headers.get('If-None-Match')==etag:
            self.send_response(304);self.headers_common(cache);self.send_header('ETag',etag);self.send_header('Vary','Accept-Encoding');self.end_headers();return
        self.send_response(200);self.headers_common(cache)
        if is_asset:self.send_header('ETag',etag)
        self.send_header('Vary','Accept-Encoding')
        if encoding:self.send_header('Content-Encoding',encoding)
        mime=mimetypes.guess_type(target.name)[0] or 'application/octet-stream'
        if target.suffix=='.js':mime='text/javascript'
        self.send_header('Content-Type',mime+('; charset=utf-8' if mime.startswith('text/') else ''))
        self.send_header('Content-Length',str(len(raw)));self.end_headers()
        if self.command!='HEAD':self.wfile.write(raw)

    def send_artwork(self,key):
        entry=self.app.catalog.artwork_cache_file(key)
        if not entry:raise AppError('ARTWORK_NOT_FOUND','图片暂不可用',404)
        try:image=entry['path'].open('rb')
        except FileNotFoundError:raise AppError('ARTWORK_NOT_FOUND','图片暂不可用',404) from None
        with image:
            etag='"'+entry['sha256']+'"'
            cache='public, max-age=900, must-revalidate'
            if self.headers.get('If-None-Match')==etag:
                self.send_response(304);self.headers_common(cache);self.send_header('ETag',etag);self.end_headers();return
            self.send_response(200);self.headers_common(cache);self.send_header('ETag',etag)
            self.send_header('Content-Type',entry['mime_type']);self.send_header('Content-Length',str(entry['size']))
            self.end_headers()
            if self.command!='HEAD':shutil.copyfileobj(image,self.wfile,65536)

    def send_download(self,user,tid,fid,inline=False,expected_size=None):
        range_header=self.headers.get('Range')
        requested=re.fullmatch(r'bytes=(\d{0,19})-(\d{0,19})',range_header) if range_header else None
        if range_header and (not requested or not (requested[1] or requested[2])):raise AppError('INVALID_RANGE','仅支持单段字节范围',416)
        # STRM playback has a stable file size recorded when the capability was
        # issued.  Validate the requested interval before contacting Alist so
        # an unsatisfiable range cannot be turned into a misleading 200/206
        # response by an upstream that ignores Range.
        if inline and expected_size is not None:
            try:expected_size=int(expected_size)
            except (TypeError,ValueError):raise AppError('STRM_NOT_FOUND','STRM 文件大小无效',404)
            if expected_size<=0:raise AppError('STRM_NOT_FOUND','STRM 文件大小无效',404)
            if requested:
                first,last=requested[1],requested[2]
                if first:
                    start=int(first);end=int(last) if last else expected_size-1
                    if start>=expected_size or end<start:
                        raise AppError('INVALID_RANGE','请求范围超出文件大小',416)
                    requested_start,requested_end=start,min(end,expected_size-1)
                else:
                    suffix=int(last)
                    if suffix<=0:
                        raise AppError('INVALID_RANGE','请求范围无效',416)
                    requested_start=max(0,expected_size-suffix);requested_end=expected_size-1
            else:requested_start=requested_end=None
        else:requested_start=requested_end=None
        try:f,upstream=self.app.workflow.download(user,tid,fid,range_header)
        except AppError as error:
            if not inline or error.code not in {'UPSTREAM_UNAVAILABLE','UPSTREAM_HTTP_ERROR'}:raise
            f,upstream=self.app.workflow.download(user,tid,fid,range_header)
        completed=False;total=0;meter=None
        try:
            if expected_size is not None and int(f['size'])!=expected_size:
                raise AppError('STRM_NOT_FOUND','STRM 文件已变化',404)
            status=upstream.status
            if status not in (200,206):raise AppError('DOWNLOAD_UPSTREAM_FAILED','Alist 未返回可下载文件',502)
            if inline and requested:
                content_range=re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)',upstream.headers.get('Content-Range',''))
                if status!=206 or not content_range or tuple(map(int,content_range.groups()))!=(requested_start,requested_end,expected_size):
                    raise AppError('STRM_RANGE_UNAVAILABLE','上游未返回所需播放范围',502)
            elif inline and status!=200:
                raise AppError('STRM_RANGE_UNAVAILABLE','上游返回了无效播放范围',502)
            content_type=upstream.headers.get('Content-Type') or 'application/octet-stream'
            if len(content_type)>256 or any(ord(char)<32 for char in content_type):content_type='application/octet-stream'
            length=upstream.headers.get('Content-Length')
            numeric_length=int(length) if length and re.fullmatch(r'\d+',length) else None
            expected_body=(requested_end-requested_start+1) if inline and requested else expected_size if inline else None
            if inline and length and (numeric_length is None or numeric_length!=expected_body):
                raise AppError('STRM_RANGE_UNAVAILABLE','上游返回了无效文件长度',502)
            content_range_value=upstream.headers.get('Content-Range')
            if content_range_value and (len(content_range_value)>128 or any(ord(char)<32 for char in content_range_value)):
                raise AppError('DOWNLOAD_UPSTREAM_FAILED','上游返回了无效文件范围',502)
            if inline and self.command!='HEAD':meter=self.app.limits.meter('strm_proxy')
            self.send_response(status);self.headers_common()
            self.send_header('Content-Type',content_type)
            name=Path(f['name']).name.replace('\\','_').replace('\r','').replace('\n','')
            disposition='inline' if inline else 'attachment'
            self.send_header('Content-Disposition',disposition+"; filename*=UTF-8''"+urllib.parse.quote(name,safe=''))
            if numeric_length is not None:self.send_header('Content-Length',str(numeric_length))
            else:self.send_header('Connection','close');self.close_connection=True
            if content_range_value:self.send_header('Content-Range',content_range_value)
            self.send_header('Accept-Ranges','bytes');self.end_headers()
            if self.command=='HEAD':return
            while chunk:=upstream.read(1024*256):
                self.wfile.write(chunk);total+=len(chunk)
                if meter:meter.add(len(chunk))
            expected_total=expected_body if expected_body is not None else numeric_length
            if expected_total is None and requested and content_range_value:
                ranged=re.fullmatch(r'bytes (\d+)-(\d+)/(?:\d+|\*)',content_range_value)
                if ranged:expected_total=int(ranged[2])-int(ranged[1])+1
            if expected_total is None:
                try:expected_total=int(f.get('size') or 0)
                except (TypeError,ValueError):expected_total=0
            completed=bool(expected_total) and total==expected_total
        except (BrokenPipeError,ConnectionResetError,OSError):self.close_connection=True
        finally:
            if meter:meter.flush()
            upstream.close()
            if self.command!='HEAD' and not inline:
                if completed:
                    with self.app.store.transaction() as c:c.execute('UPDATE transfer_files SET downloads=downloads+1 WHERE id=?',(fid,))
                self.app.store.event(tid,'DOWNLOAD_STREAM_FINISHED' if completed else 'DOWNLOAD_STREAM_INTERRUPTED',f'Alist 下载流已发送 {total} 字节')


def main():
    from .supervisor import runtime_lock
    config=Config.from_env();home=config.data/'updates'
    home.mkdir(parents=True,exist_ok=True,mode=0o700)
    with runtime_lock(home/'worker.lock'):serve(config)


def serve(config):
    app=Application(config)
    if app.auth.setup_required():
        print('Administrator setup required.',flush=True)
    server=Server((config.host,config.port),app)
    if os.environ.get('MIKAN_SUPERVISED')=='1':
        server.set_ready(False)
        def control():
            started=False
            while not app.stop_event.wait(.25):
                state=read_json(app.updates.home/'control.json')
                if state.get('boot_id')!=os.environ.get('MIKAN_BOOT_ID'):continue
                if state.get('stop'):
                    server.set_ready(False);server.shutdown();return
                if state.get('active') and not started:
                    app.start_worker();started=True;server.set_ready(True)
        threading.Thread(target=control,name='update-control',daemon=True).start()
    else:app.start_worker()
    print(f'Anime115 listening on {config.host}:{config.port}',flush=True)
    try:server.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        server.set_ready(False);server.drain_posts();app.close();server.server_close()


if __name__=='__main__':main()
