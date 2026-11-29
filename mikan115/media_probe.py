"""Optional bounded local FFprobe integration."""
from __future__ import annotations
import json
import os
from pathlib import Path
import subprocess
import time
from .errors import AppError

VIDEO_EXTENSIONS={'.mkv','.mp4','.avi','.mov','.webm','.ts','.m2ts','.flv','.wmv'}
MAX_OUTPUT=1024*1024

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
        tags=raw.get('tags') if isinstance(raw.get('tags'),dict) else {}
        for key in ('width','height','channels','sample_rate','bits_per_raw_sample','pix_fmt'):
            if raw.get(key) not in (None,''): row[key]=raw[key]
        for key in ('language','title'):
            value=raw.get(key) or tags.get(key) or tags.get(key.title())
            if value not in (None,''): row[key]=value
        streams.append(row)
    fmt=payload.get('format') if isinstance(payload.get('format'),dict) else {}
    return {'format':{key:fmt[key] for key in ('format_name','duration','size','bit_rate') if fmt.get(key) not in (None,'')},'streams':streams}

class MediaProbe:
    def __init__(self,store,root,*,executable='ffprobe',timeout=8):
        self.store,self.root=store,Path(root).resolve();self.executable=executable;self.timeout=max(1,min(int(timeout),30))
        with store.transaction() as db: db.execute("CREATE TABLE IF NOT EXISTS media_probe_results (file_id TEXT PRIMARY KEY,library_task_id TEXT NOT NULL,path TEXT NOT NULL,status TEXT NOT NULL,payload TEXT NOT NULL DEFAULT '{}',error TEXT NOT NULL DEFAULT '',updated_at REAL NOT NULL)")
    def probe(self,path):
        target=_safe_path(path,self.root)
        try: result=subprocess.run([self.executable,'-v','error','-print_format','json','-show_format','-show_streams','-protocol_whitelist','file',os.fspath(target)],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,shell=False,timeout=self.timeout,check=False)
        except FileNotFoundError: raise AppError('FFPROBE_UNAVAILABLE','未找到 FFprobe',503) from None
        except subprocess.TimeoutExpired: raise AppError('MEDIA_PROBE_TIMEOUT','媒体检测超时',504) from None
        if len(result.stdout)>MAX_OUTPUT or len(result.stderr)>MAX_OUTPUT: raise AppError('MEDIA_PROBE_OUTPUT_LIMIT','媒体检测结果过大',502)
        if result.returncode!=0: raise AppError('MEDIA_PROBE_FAILED','媒体检测失败',422)
        try: payload=json.loads(result.stdout.decode('utf-8','replace'))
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
            rows.append(row)
            with self.store.transaction() as db: db.execute("INSERT INTO media_probe_results(file_id,library_task_id,path,status,payload,error,updated_at) VALUES(?,?,?,?,?,?,?) ON CONFLICT(file_id) DO UPDATE SET library_task_id=excluded.library_task_id,path=excluded.path,status=excluded.status,payload=excluded.payload,error=excluded.error,updated_at=excluded.updated_at",(item['file_id'],task['id'],item['target_path'],status,json.dumps(payload,ensure_ascii=False,separators=(',',':')),message,time.time()))
        return {'task_id':str(task_id),'items':rows}
    def results(self,task_id):
        rows=self.store.all('SELECT file_id,status,payload,error,updated_at FROM media_probe_results WHERE library_task_id=? ORDER BY file_id',(str(task_id),));result=[]
        for row in rows:
            try: payload=json.loads(row['payload'] or '{}')
            except (TypeError,ValueError): payload={}
            result.append({'file_id':row['file_id'],'status':row['status'],'payload':payload,'error':row['error'],'updated_at':row['updated_at']})
        return {'task_id':str(task_id),'items':result}
