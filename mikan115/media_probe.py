"""Optional bounded local FFprobe integration."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import time
import shutil
import threading
from .errors import AppError
from . import releases

VIDEO_EXTENSIONS={'.mkv','.mp4','.avi','.mov','.webm','.ts','.m2ts','.flv','.wmv'}
MAX_OUTPUT=1024*1024
FORMAT_WHITELIST='matroska,webm,mov,mp4,mpegts,avi,flv,asf,ogg'

def _run_bounded(args, timeout):
    """Run FFprobe while bounding both pipes and terminating noisy processes."""
    process = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, shell=False)
    buffers = {'stdout': [], 'stderr': []}
    sizes = {'stdout': 0, 'stderr': 0}
    oversized = threading.Event()

    def drain(name):
        pipe = getattr(process, name)
        try:
            while True:
                chunk = pipe.read(65536)
                if not chunk:
                    break
                sizes[name] += len(chunk)
                if sizes[name] <= MAX_OUTPUT:
                    buffers[name].append(chunk[:MAX_OUTPUT - sizes[name] + len(chunk)])
                else:
                    oversized.set()
        finally:
            pipe.close()

    readers = [threading.Thread(target=drain, args=(name,), daemon=True)
               for name in ('stdout', 'stderr')]
    for reader in readers:
        reader.start()
    deadline = time.monotonic() + timeout
    timed_out = False
    while process.poll() is None:
        if oversized.is_set():
            process.kill()
            break
        if time.monotonic() >= deadline:
            timed_out = True
            process.kill()
            break
        time.sleep(0.01)
    returncode = process.wait()
    for reader in readers:
        reader.join(timeout=1)
    if timed_out:
        raise TimeoutError
    if oversized.is_set():
        raise OverflowError
    return returncode, b''.join(buffers['stdout']), b''.join(buffers['stderr'])

def _safe_path(path,root):
    root=Path(root).resolve(); value=Path(path)
    if not value.is_absolute(): value=root/value
    if value.is_symlink(): raise AppError('MEDIA_PROBE_PATH_INVALID','媒体文件不在本地入库目录内',409)
    value=value.resolve()
    if not value.is_relative_to(root) or not value.is_file(): raise AppError('MEDIA_PROBE_PATH_INVALID','媒体文件不在本地入库目录内',409)
    if value.suffix.lower() not in VIDEO_EXTENSIONS: raise AppError('MEDIA_PROBE_TYPE_UNSUPPORTED','不支持检测此文件类型',415)
    return value

def _normalize(payload):
    if not isinstance(payload,dict) or not isinstance(payload.get('streams'),list): raise AppError('MEDIA_PROBE_INVALID','媒体检测结果无效',502)
    streams=[]
    for raw in payload['streams']:
        if not isinstance(raw,dict) or raw.get('codec_type') not in {'video','audio','subtitle'}: continue
        row={'type':str(raw['codec_type']),'codec':str(raw.get('codec_name') or '')}
        for key in ('index','codec_long_name','profile','level'):
            if raw.get(key) not in (None,''): row[key]=raw[key]
        tags=raw.get('tags') if isinstance(raw.get('tags'),dict) else {}
        for key in ('width','height','channels','sample_rate','bits_per_raw_sample','bits_per_coded_sample','pix_fmt'):
            if raw.get(key) not in (None,''): row[key]=raw[key]
        bit_depth=raw.get('bits_per_raw_sample') or raw.get('bits_per_coded_sample')
        if bit_depth not in (None,''):
            row['bit_depth']=bit_depth
        disposition=raw.get('disposition')
        if isinstance(disposition,dict):
            row['disposition']={key:bool(disposition[key]) for key in ('default','forced','hearing_impaired') if key in disposition}
        for key in ('language','title'):
            value=raw.get(key) or tags.get(key) or tags.get(key.title())
            if value not in (None,''): row[key]=value
        streams.append(row)
    fmt=payload.get('format') if isinstance(payload.get('format'),dict) else {}
    return {'format':{key:fmt[key] for key in ('format_name','duration','size','bit_rate') if fmt.get(key) not in (None,'')},'streams':streams}

class MediaProbe:
    def __init__(self,store,root,*,executable='ffprobe',timeout=8):
        self.store,self.root=store,Path(root).resolve();self.executable=executable;self.timeout=max(1,min(int(timeout),30));self._slots=threading.BoundedSemaphore(2)
        with store.transaction() as db: db.execute("CREATE TABLE IF NOT EXISTS media_probe_results (file_id TEXT PRIMARY KEY,library_task_id TEXT NOT NULL,path TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL DEFAULT '{}',error TEXT NOT NULL DEFAULT '',updated_at REAL NOT NULL)")

    def status(self):
        """Return non-sensitive provider availability for the settings UI."""
        configured = bool(str(self.executable or '').strip())
        available = bool(shutil.which(self.executable)) if configured else False
        return {'configured': configured, 'available': available, 'timeout': self.timeout}

    def probe(self,path):
        target=_safe_path(path,self.root)
        if not self._slots.acquire(False):
            raise AppError('MEDIA_PROBE_BUSY','媒体检测正在进行，请稍后重试',429)
        try:
            try:
                args=[self.executable,'-v','error','-probesize','50M','-analyzeduration','10M',
                      '-format_whitelist',FORMAT_WHITELIST,'-print_format','json','-show_format',
                      '-show_streams','-protocol_whitelist','file',os.fspath(target)]
                returncode, stdout, stderr = _run_bounded(args, self.timeout)
            except FileNotFoundError: raise AppError('FFPROBE_UNAVAILABLE','未找到 FFprobe',503) from None
            except TimeoutError: raise AppError('MEDIA_PROBE_TIMEOUT','媒体检测超时',504) from None
            except OverflowError: raise AppError('MEDIA_PROBE_OUTPUT_LIMIT','媒体检测结果过大',502) from None
            except OSError: raise AppError('FFPROBE_UNAVAILABLE','无法启动 FFprobe',503) from None
        finally:
            self._slots.release()
        if returncode!=0: raise AppError('MEDIA_PROBE_FAILED','媒体检测失败',422)
        try: payload=json.loads(stdout.decode('utf-8','replace'))
        except (TypeError,ValueError): raise AppError('MEDIA_PROBE_INVALID','媒体检测结果无效',502) from None
        return _normalize(payload)
    def probe_task(self,task_id,file_ids=None):
        task=self.store.one("SELECT id FROM library_tasks WHERE id=? AND status='COMPLETE'",(str(task_id),))
        if not task: raise AppError('LIBRARY_TASK_NOT_FOUND','入库任务不存在或尚未完成',404)
        wanted=None if file_ids is None else {str(v) for v in file_ids};items=self.store.all('SELECT file_id,target_path,name,status FROM library_items WHERE library_task_id=? ORDER BY id',(str(task_id),))
        selected=[item for item in items if (wanted is None or str(item['file_id']) in wanted) and item['status']=='COMPLETE' and Path(item['name']).suffix.lower() in VIDEO_EXTENSIONS]
        if wanted is not None and wanted-{str(row['file_id']) for row in selected}: raise AppError('MEDIA_PROBE_FILE_INVALID','所选媒体文件不可检测',409)
        if len(selected)>50: raise AppError('MEDIA_PROBE_LIMIT','一次最多检测 50 个文件',400)
        rows=[]
        for item in selected:
            try: payload=self.probe(item['target_path']);status='READY';message='';row={'file_id':item['file_id'],'name':item['name'],'status':status,'payload':payload}
            except AppError as error: payload={};status='FAILED';message=error.message;row={'file_id':item['file_id'],'name':item['name'],'status':status,'error':message}
            except OSError: payload={};status='FAILED';message='媒体检测失败';row={'file_id':item['file_id'],'name':item['name'],'status':status,'error':message}
            rows.append(row)
            with self.store.transaction() as db: db.execute("INSERT INTO media_probe_results(file_id,library_task_id,path,status,payload,error,updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(file_id) DO UPDATE SET library_task_id=excluded.library_task_id,path=excluded.path,status=excluded.status,payload=excluded.payload,error=excluded.error,updated_at=excluded.updated_at",(item['file_id'],task['id'],item['target_path'],status,json.dumps(payload,ensure_ascii=False,separators=(',',':')),message,time.time()))
        return {'task_id':str(task_id),'items':rows}
    def results(self,task_id):
        rows=self.store.all("""SELECT i.file_id,i.name,p.status,p.payload,p.error,p.updated_at
            FROM library_items i LEFT JOIN media_probe_results p
              ON p.library_task_id=i.library_task_id AND p.file_id=i.file_id AND p.path=i.target_path
            WHERE i.library_task_id=? AND i.status='COMPLETE' ORDER BY i.file_id""",(str(task_id),))
        result=[]
        for row in rows:
            name=Path(row['name']).name
            if Path(name).suffix.lower() not in VIDEO_EXTENSIONS:continue
            declared=releases.parse(name)
            try: payload=json.loads(row['payload'] or '{}')
            except (TypeError,ValueError): payload={}
            result.append({'file_id':row['file_id'],'name':name,'status':row['status'] or 'UNKNOWN',
                           'declared':{k:declared[k] for k in ('resolution','version','subtitle_mode','codec')},
                           'payload':payload if row['status']=='READY' else {},
                           'error':row['error'] or '','updated_at':row['updated_at']})
        return {'task_id':str(task_id),'items':result}
