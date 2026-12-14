"""Private Windows service launcher. Uses only its own installation directory."""
import argparse, hashlib, json, os, secrets, shutil, socket, subprocess, sys, tempfile, time
import urllib.request, zipfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'.deps')]
from mikan115.store import Store


class WindowsJob:
    """Keep the launcher and every child in one kill-on-close Windows job."""
    _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE=0x00002000
    _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION=9

    def __init__(self):
        if os.name!='nt':raise OSError('Windows job objects are only available on Windows')
        import ctypes
        from ctypes import wintypes
        class IOCounters(ctypes.Structure):
            _fields_=[('ReadOperationCount',ctypes.c_ulonglong),
                      ('WriteOperationCount',ctypes.c_ulonglong),
                      ('OtherOperationCount',ctypes.c_ulonglong),
                      ('ReadTransferCount',ctypes.c_ulonglong),
                      ('WriteTransferCount',ctypes.c_ulonglong),
                      ('OtherTransferCount',ctypes.c_ulonglong)]
        class BasicLimitInformation(ctypes.Structure):
            _fields_=[('PerProcessUserTimeLimit',ctypes.c_longlong),
                      ('PerJobUserTimeLimit',ctypes.c_longlong),
                      ('LimitFlags',wintypes.DWORD),
                      ('MinimumWorkingSetSize',ctypes.c_size_t),
                      ('MaximumWorkingSetSize',ctypes.c_size_t),
                      ('ActiveProcessLimit',wintypes.DWORD),
                      ('Affinity',ctypes.c_size_t),
                      ('PriorityClass',wintypes.DWORD),
                      ('SchedulingClass',wintypes.DWORD)]
        class ExtendedLimitInformation(ctypes.Structure):
            _fields_=[('BasicLimitInformation',BasicLimitInformation),
                      ('IoInfo',IOCounters),
                      ('ProcessMemoryLimit',ctypes.c_size_t),
                      ('JobMemoryLimit',ctypes.c_size_t),
                      ('PeakProcessMemoryUsed',ctypes.c_size_t),
                      ('PeakJobMemoryUsed',ctypes.c_size_t)]
        self._ctypes=ctypes
        self._kernel32=ctypes.WinDLL('kernel32',use_last_error=True)
        self._kernel32.CreateJobObjectW.argtypes=[wintypes.LPVOID,wintypes.LPCWSTR]
        self._kernel32.CreateJobObjectW.restype=wintypes.HANDLE
        self._kernel32.SetInformationJobObject.argtypes=[wintypes.HANDLE,wintypes.INT,
                                                           wintypes.LPVOID,wintypes.DWORD]
        self._kernel32.SetInformationJobObject.restype=wintypes.BOOL
        self._kernel32.AssignProcessToJobObject.argtypes=[wintypes.HANDLE,wintypes.HANDLE]
        self._kernel32.AssignProcessToJobObject.restype=wintypes.BOOL
        self._kernel32.CloseHandle.argtypes=[wintypes.HANDLE]
        self._kernel32.CloseHandle.restype=wintypes.BOOL
        self._handle=self._kernel32.CreateJobObjectW(None,None)
        if not self._handle:raise ctypes.WinError(ctypes.get_last_error())
        information=ExtendedLimitInformation()
        information.BasicLimitInformation.LimitFlags=self._JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not self._kernel32.SetInformationJobObject(
                self._handle,self._JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(information),ctypes.sizeof(information)):
            error=ctypes.WinError(ctypes.get_last_error())
            self.close()
            raise error

    def assign(self,process):
        if not self._handle:raise OSError('Windows job is closed')
        if not self._kernel32.AssignProcessToJobObject(self._handle,int(process._handle)):
            raise self._ctypes.WinError(self._ctypes.get_last_error())

    def close(self):
        handle,self._handle=self._handle,None
        if handle:self._kernel32.CloseHandle(handle)

    def __enter__(self):return self
    def __exit__(self,*_):self.close()


PACKAGES={
 'alist':('AlistGo/alist/releases/download/v3.66.0/alist-windows-amd64.zip','6daf6975932eef646e2d16f47ff2bbf181b0135808773fcaac9b67d297998b36','alist.exe'),
 'openlist':('OpenListTeam/OpenList/releases/download/v4.2.10/openlist-windows-amd64.zip','e5317fb186a541558421ffebd4b0b9579d0292f9e884025f0b85994bbf6c7c81','openlist.exe'),
 'sonarr':('Sonarr/Sonarr/releases/download/v4.0.20.3014/Sonarr.main.4.0.20.3014.win-x64.zip','40ffa15710d791e71ab787e152610602e4e0d9ce4c2316e3b618c3c3d265d2af','Sonarr/Sonarr.Console.exe')}


def configured_storage_backend(store,requested=None):
    """Select the first managed file service without rebinding existing data."""
    current=store.setting('storage_backend')
    if current not in {'alist','openlist'}:current='alist'
    if requested:
        if requested not in {'alist','openlist'}:raise SystemExit('Managed storage must be alist or openlist')
        has_state=store.binding(False) is not None or store.one('SELECT 1 FROM transfers LIMIT 1') is not None
        if has_state and requested!=current:
            raise SystemExit('Existing 115 binding or transfer data prevents changing the managed storage service')
        store.set_setting('storage_backend',requested)
        return requested
    return current


def managed_app_environment(base,home,backend):
    return dict(base,MIKAN_STORAGE_BACKEND=backend,ALIST_MANAGED='1',OPENLIST_MANAGED='1',SONARR_MANAGED='1',
                MIKAN_DATA_DIR=str(home/'app'),MIKAN_HOST='127.0.0.1')


def initialize_managed_service(name,executable,folder,key,base):
    """Create the managed admin account once before starting the service."""
    marker=folder/'.anime115-initialized'
    if marker.is_file():return
    environment=dict(base)
    if name=='openlist':environment['OPENLIST_ADMIN_PASSWORD']=key
    result=subprocess.run([str(executable),'--data',str(folder),'admin','set',key],
                          cwd=folder,env=environment,stdin=subprocess.DEVNULL,
                          stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                          creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode:raise SystemExit(name+' administrator initialization failed')
    marker.touch()


def install(home,name,source):
    url,digest,exe=PACKAGES[name]
    archive=home/(name+'.zip')
    if not archive.exists():
        attempts=1 if source else 3
        part=None
        for attempt in range(attempts):
            try:
                with tempfile.NamedTemporaryFile(dir=home,delete=False) as out:
                    part=Path(out.name)
                    with ((source/(name+'.zip')).open('rb') if source else urllib.request.urlopen('https://github.com/'+url,timeout=90)) as src:
                        shutil.copyfileobj(src,out)
                if hashlib.sha256(part.read_bytes()).hexdigest()==digest:
                    break
            except OSError:
                pass
            if part is not None and part.exists():part.unlink()
            part=None
        else:
            raise SystemExit(name+' package download or checksum validation failed')
        if part is None:raise SystemExit(name+' package download failed')
        part.rename(archive)
    if hashlib.sha256(archive.read_bytes()).hexdigest()!=digest:
        raise SystemExit(name+' cached package checksum mismatch')
    with zipfile.ZipFile(archive) as bundle:
        with tempfile.TemporaryDirectory(dir=home) as tmp:
            bundle.extractall(tmp)
            yield Path(tmp)/exe

def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        return sock.getsockname()[1]

def health(name,url,key,proc):
    client=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for _ in range(45):
        if proc.poll() is not None:raise SystemExit(name+' service exited during startup')
        if name=='sonarr':req=urllib.request.Request(url+'/api/v3/system/status',headers={'X-Api-Key':key})
        elif name=='app':req=urllib.request.Request(url+'/api/health')
        else:req=urllib.request.Request(url+'/api/auth/login',json.dumps({'username':'admin','password':key}).encode(),{'Content-Type':'application/json'})
        try:
            with client.open(req,timeout=3) as response:data=json.load(response)
            if (name=='app' and data.get('ok') and data.get('service')=='mikan115') or (data.get('version') if name=='sonarr' else (data.get('data') or {}).get('token')):
                print(name,'ready',url,flush=True)
                return
            raise SystemExit(name+' authentication failed')
        except (OSError,ValueError):time.sleep(1)
    raise SystemExit(name+' health check timed out')

def main():
    from contextlib import ExitStack,contextmanager
    from mikan115.supervisor import runtime_lock
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home',type=Path,default=Path(os.environ['LOCALAPPDATA'])/'Anime115Managed')
    parser.add_argument('--archives',type=Path)
    parser.add_argument('--storage',choices=('alist','openlist'),help='Initial managed file service for a new installation')
    parser.add_argument('--check',action='store_true')
    args=parser.parse_args()
    home=args.home.resolve()
    if not home.exists():
        home.mkdir(parents=True)
        account=subprocess.check_output(['whoami'],text=True).strip()
        subprocess.run(['icacls',str(home),'/inheritance:r','/grant:r',account+':(OI)(CI)F'],check=True,stdout=subprocess.DEVNULL)
        (home/'.anime115-managed').touch()
    if not (home/'.anime115-managed').is_file():raise SystemExit('Choose a new private installation directory')
    with runtime_lock(home/'launcher.lock'), WindowsJob() as job, ExitStack() as stack:
        store=Store(home/'app')
        backend=configured_storage_backend(store,args.storage)
        services={name:stack.enter_context(contextmanager(install)(home,name,args.archives)) for name in PACKAGES}
        base={k:v for k,v in os.environ.items() if k.upper() in ('SYSTEMROOT','PATH','TEMP','TMP','LOCALAPPDATA','APPDATA','USERPROFILE','PROGRAMDATA','WINDIR','COMSPEC','PYTHONPATH')}
        appenv=managed_app_environment(base,home,backend)
        def launch(cmd,cwd,env):
            proc=subprocess.Popen(cmd,cwd=cwd,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
            try:job.assign(proc)
            except BaseException:
                subprocess.run(['taskkill','/PID',str(proc.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                try:proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill();proc.wait()
                raise
            def stop():
                if proc.poll() is None:
                    subprocess.run(['taskkill','/PID',str(proc.pid),'/T','/F'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                proc.wait(timeout=15)
            stack.callback(stop)
            return proc
        for name,exe in services.items():
            folder=home/name
            folder.mkdir(exist_ok=True)
            label='managed_windows_'+name
            saved=store.setting(label)
            if saved:
                number,key=json.loads(store.decrypt(saved))
                with socket.socket() as check:check.bind(('127.0.0.1',number))
            else:
                number,key=port(),secrets.token_hex(32)
                store.set_setting(label,store.encrypt(json.dumps([number,key])))
            url='http://127.0.0.1:'+str(number)
            appenv[name.upper()+'_URL']=url
            if name=='sonarr':
                appenv['SONARR_API_KEY']=key
                config=folder/'config.xml'
                if not config.exists():
                    config.write_text(f'<Config><BindAddress>127.0.0.1</BindAddress><Port>{number}</Port><EnableSsl>False</EnableSsl><LaunchBrowser>False</LaunchBrowser><AuthenticationMethod>Forms</AuthenticationMethod><AuthenticationRequired>Enabled</AuthenticationRequired><UpdateAutomatically>False</UpdateAutomatically></Config>')
                proc=launch([exe,'-nobrowser','-data='+str(folder)],folder,dict(base,SONARR__AUTH__APIKEY=key))
            else:
                appenv[name.upper()+'_PASSWORD']=key
                config=folder/'config.json'
                if not config.exists():
                    config.write_text(json.dumps({'database':{'type':'sqlite3','db_file':str(folder/'data.db'),'table_prefix':'x_'},
                        'scheme':{'address':'127.0.0.1','http_port':number,'https_port':-1},'log':{'enable':False},
                        'temp_dir':str(folder/'temp'),'ftp':{'enable':False},'sftp':{'enable':False}}))
                initialize_managed_service(name,exe,folder,key,base)
                proc=launch([exe,'server','--data',str(folder)],folder,{**base,name.upper()+'_ADMIN_PASSWORD':key})
            health(name,url,key,proc)
        appenv['MIKAN_PORT']=str(port())
        if args.check:
            if store.one('SELECT 1 FROM transfers LIMIT 1'):raise SystemExit('Use a clean check directory without transfers')
            appenv['MIKAN_CATALOG_AUTO_UPDATE']='0'
        proc=launch([sys.executable,ROOT/'run.py']+(['--serve-child'] if args.check else []),ROOT,appenv)
        health('app','http://127.0.0.1:'+appenv['MIKAN_PORT'],'',proc)
        if not args.check:proc.wait()

if __name__=='__main__':main()
