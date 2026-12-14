"""Bounded operational records and explicitly reviewed, credential-free feedback."""
import datetime
import json
import os
import platform
import re
import time
import urllib.parse

from .errors import AppError
from .notifications import KEY as NOTIFICATION_KEY, enqueue

MESSAGES={
 'TASK_EVENT':'任务状态更新','TASK_STATE':'任务状态变化','TASK_ERROR':'任务处理失败',
 'NAMING_READY':'改名计划已生成','NAMING_DONE':'文件改名完成','NAMING_REVIEW':'改名需要核对',
 'NAMING_PUBLIC_METADATA':'使用本地作品资料改名','SONARR_CHECK_UNAVAILABLE':'Sonarr 校对不可用，使用已确认的资源集号',
 'FILES_PUBLISHED':'文件已整理至系列目录','VPS_ROOT_CHANGED':'VPS 根目录已更新',
 'REQUEST_FAILED':'操作失败','WORKER_FAILED':'后台处理失败，将保留任务并重试',
 'FEEDBACK_PREPARED':'反馈报告已生成',
}
COMPONENTS={'transfer','naming','library','storage','rss','update','server','feedback'}
LEVELS={'info','warning','error'}
ENUM_FIELDS={'code','stage','route','source'}
COUNT_FIELDS={'files','skipped','episodes','status'}


def record(store,level,component,event,task_id,details):
    if level not in LEVELS or component not in COMPONENTS or event not in MESSAGES:return
    task_id=task_id if isinstance(task_id,str) and re.fullmatch(r'[a-zA-Z0-9_-]{1,64}',task_id) else ''
    safe={k:v for k,v in details.items() if (k in COUNT_FIELDS and type(v) is int and 0<=v<=999999)
          or (k in {'code','stage'} and isinstance(v,str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,63}',v) and not re.fullmatch(r'[A-F0-9]{32,64}',v))
          or (k=='source' and isinstance(v,str) and v in {'public','tmdb','file','rules'}) or (k=='route' and isinstance(v,str) and v in {'settings','transfer','other'})}
    encoded=json.dumps(safe,sort_keys=True);now=time.time()
    with store.transaction() as db:
        prior=db.execute('SELECT id FROM diagnostic_logs WHERE level=? AND component=? AND event=? AND task_id=? AND details=? AND last_seen>? ORDER BY id DESC LIMIT 1',
                         (level,component,event,task_id,encoded,now-60)).fetchone()
        if prior:db.execute('UPDATE diagnostic_logs SET last_seen=?,occurrences=occurrences+1 WHERE id=?',(now,prior['id']))
        else:db.execute('INSERT INTO diagnostic_logs(created_at,last_seen,level,component,event,task_id,details) VALUES(?,?,?,?,?,?,?)',(now,now,level,component,event,task_id,encoded))
        db.execute('DELETE FROM diagnostic_logs WHERE last_seen<?',(now-14*86400,))
        db.execute('DELETE FROM diagnostic_logs WHERE id NOT IN (SELECT id FROM diagnostic_logs ORDER BY last_seen DESC,id DESC LIMIT 5000)')
        code=safe.get('code')
        notice=(
            'cloud_ready' if event=='TASK_STATE' and safe.get('stage')=='FILES_READY' else
            'cloud_failed' if event=='TASK_STATE' and safe.get('stage') in {'FAILED','AUTH_REQUIRED'} else
            'episodes_missing' if event=='NAMING_REVIEW' and code=='BATCH_EPISODES_MISSING' else
            'naming_failed' if event=='NAMING_REVIEW' else
            'naming_done' if event=='NAMING_DONE' else
            'organize_done' if event=='FILES_PUBLISHED' else None
        )
        if notice:enqueue(store,db,notice,task_id)
        if event=='WORKER_FAILED' and component in {'rss','server','library'} and code!='NOTIFICATION_WORKER_FAILED':
            enqueue(store,db,'automation_failed',task_id or f'{component}:{code}:{int(now)//3600}')


def known_secrets(store,config=None):
    values=[];binding=store.binding(False)
    media=store.all("SELECT config_encrypted FROM media_servers") if store.one("SELECT 1 FROM sqlite_master WHERE type='table' AND name='media_servers'") else []
    for encrypted in [binding['cookie_encrypted'] if binding else '',store.setting('pending_115_cookie'),
                      *[store.setting(k) for k in ('alist_connection','alist_credentials','alist_mount_password',
                                                 'openlist_connection','openlist_credentials','openlist_mount_password',
                                                 'sonarr_credentials','tmdb_credentials','native_alist_password',
                                                 'managed_preview_alist_password',NOTIFICATION_KEY)],
                      *[row['config_encrypted'] for row in media]]:
        if not encrypted:continue
        try:text=store.decrypt(encrypted)
        except AppError:continue
        values.append(text)
        if 'UID=' in text:
            values.extend(part.split('=',1)[1].strip() for part in text.split(';') if '=' in part)
        try:decoded=json.loads(text)
        except ValueError:continue
        if isinstance(decoded,dict):
            for item in [decoded,*[v for v in decoded.values() if isinstance(v,dict)]]:
                values.extend(v for k,v in item.items() if k in {'password','token','api_key','cookie','secret','chat_id','url'} and isinstance(v,str))
    values.append(store.setting('setup_token') or '')
    if config:
        values.extend(str(getattr(config,k,'') or '') for k in ('setup_token','alist_password','alist_token',
                                                               'openlist_password','openlist_token','sonarr_api_key'))
    return sorted({v for v in values if len(v)>=6},key=len,reverse=True)


def redact(text,secrets=()):
    text=str(text)
    for secret in secrets:text=text.replace(secret,'[已隐藏]')
    text=re.sub(r'(?im)\b(?:Cookie|Authorization|115\s*CK|CK)\s*[:=：][^\n]+','[凭据已隐藏]',text)
    text=re.sub(r'(?i)\b(?:UID|CID|SEID|KID|USERSESSIONID|acw_tc|token|api[_ -]?key|password|passwd|secret)\s*[:=：]\s*[^;\s,]+','[凭据已隐藏]',text)
    text=re.sub(r'(?:密码|密钥|口令|令牌)\s*[:=：]\s*[^;\s,]+','[凭据已隐藏]',text)
    text=re.sub(r'(?i)\b(?:https?://|magnet:\?)[^\s<>]+','[链接已隐藏]',text)
    text=re.sub(r'(?i)(?:[A-Z]:[\\/]|/(?:data|home|root|app|mnt|opt|var|Users)/)[^\s<>]+','[路径已隐藏]',text)
    text=re.sub(r'(?i)\b[0-9a-f]{32,128}\b','[密钥或标识已隐藏]',text)
    text=re.sub(r'\b(?:\d{1,3}\.){3}\d{1,3}\b','[地址已隐藏]',text)
    return ''.join(c for c in text if ord(c)>=32 or c in '\n\t')


class Diagnostics:
    def __init__(self,store,config):self.store,self.config=store,config

    def logs(self,level='',limit=50):
        if level not in LEVELS|{''}:raise AppError('INVALID_LOG_FILTER','日志级别无效')
        try:limit=int(limit)
        except (ValueError,TypeError):raise AppError('INVALID_LOG_FILTER','日志数量无效')
        limit=max(1,min(100,limit));where='WHERE level=?' if level else '';args=(level,) if level else ()
        rows=self.store.all('SELECT * FROM diagnostic_logs '+where+' ORDER BY last_seen DESC,id DESC LIMIT ?',(*args,limit))
        for row in rows:
            row['message']=MESSAGES.get(row['event'],'操作记录');row['details']=json.loads(row['details'])
        return {'logs':rows,'retention_days':14}

    def report(self,include_logs=True):
        from .catalog_background import metadata_source_status

        version=os.environ.get('MIKAN_RUNNING_VERSION','bundled')
        if not re.fullmatch(r'[a-f0-9]{40}|bundled',version):version='bundled'
        statuses={row['state']:row['n'] for row in self.store.all('SELECT state,count(*) n FROM transfers GROUP BY state')
                  if row['state'] in {'NEW','SUBMITTING','SUBMIT_UNKNOWN','CLOUD_DOWNLOADING','WAITING_FILES','FILES_READY','AUTH_REQUIRED','FAILED','CANCELED'}}
        refs=self.store.one("SELECT last_success,next_due,failures FROM catalog_sync WHERE key='references'") or {}
        background=bool(getattr(self.config,'catalog_auto_update',False))
        catalog={'state':('disabled' if not background else 'retrying' if refs.get('failures') else
                          'ready' if refs.get('last_success') else 'initializing'),
                 'last_success':refs.get('last_success',0),'next_retry':refs.get('next_due',0) if refs.get('failures') else 0,
                 'sources':metadata_source_status(self.store,self.config)}
        report={'generated_at':datetime.datetime.now(datetime.timezone.utc).isoformat(),'version':version,
                'system':platform.system(),'python':platform.python_version(),
                'configured':{'tmdb':bool(self.store.setting('tmdb_credentials')),'115':bool(self.store.binding(False)),
                              'alist_automatic':bool(getattr(self.config,'alist_managed',False)),
                              'sonarr':bool(getattr(self.config,'sonarr_managed',False) or self.store.setting('sonarr_credentials')),
                              'custom_directory':self.store.setting('cloud_root_name','anime')!='anime'},'transfers':statuses,
                'catalog_mappings':catalog}
        if include_logs:
            report['logs']=[{k:v for k,v in row.items() if k not in {'id','task_id'}} for row in self.logs(limit=30)['logs']]
        return report

    def feedback(self,body):
        if not isinstance(body,dict) or set(body)-{'title','description','include_logs'}:raise AppError('INVALID_FEEDBACK','反馈内容无效')
        title=body.get('title','');description=body.get('description','');include=body.get('include_logs',True)
        if not isinstance(title,str) or not 1<=len(title.strip())<=120 or not isinstance(description,str) or not 1<=len(description.strip())<=4000 or type(include) is not bool:
            raise AppError('INVALID_FEEDBACK','请填写标题和问题描述')
        secrets=known_secrets(self.store,self.config);title=redact(title.strip(),secrets)[:120];description=redact(description.strip(),secrets)
        report=self.report(include);full=description+'\n\n### 诊断信息\n\n```json\n'+json.dumps(report,ensure_ascii=False,indent=2)+'\n```'
        compact={k:v for k,v in report.items() if k!='logs'}
        if include:compact['logs']=[{k:row[k] for k in ('level','component','event','details','occurrences')} for row in report.get('logs',[])[:5]]
        draft=description;shortened=False
        while True:
            issue_body=draft+'\n\n### 诊断信息\n\n```json\n'+json.dumps(compact,ensure_ascii=False)+'\n```'
            if shortened:issue_body+='\n\n完整报告请通过附件补充。'
            url='https://github.com/yywyao/anime-115/issues/new?'+urllib.parse.urlencode({'title':title,'body':issue_body})
            if len(url)<=7500:break
            shortened=True
            if compact.get('logs'):compact['logs'].pop()
            else:draft=draft[:max(1,len(draft)//2)]
        self.store.log('info','feedback','FEEDBACK_PREPARED')
        return {'title':title,'body':full,'issue_url':url,'shortened':shortened,'report':report}
