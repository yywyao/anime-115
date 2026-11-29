import * as React from 'react';
import {api,post} from './api.js';
import {Modal} from './ui.jsx';
import {NotificationSettings} from './notification-settings.jsx';
import {NamingSettings} from './naming-settings.jsx';
import {ReconcileSettings} from './reconcile-settings.jsx';
const R=()=>React;
const levels={info:'信息',warning:'警告',error:'错误'};
const components={transfer:'转存',naming:'改名',library:'下载',storage:'目录',rss:'追新',update:'更新',server:'服务',feedback:'反馈'};

function download(value,name,type='application/json'){
 const url=URL.createObjectURL(new Blob([typeof value==='string'?value:JSON.stringify(value,null,2)],{type}));
 const a=document.createElement('a');a.href=url;a.download=name;a.click();setTimeout(()=>URL.revokeObjectURL(url),30000);
}

export function SupportSettings(){
 const {useState,useEffect,useRef}=R(),request=useRef(null),[logs,setLogs]=useState([]),[level,setLevel]=useState(''),[error,setError]=useState(''),[busy,setBusy]=useState(false),[open,setOpen]=useState(false);
 async function refresh(){request.current?.abort();const controller=new AbortController();request.current=controller;setLogs([]);setBusy(true);setError('');try{const data=await api('/settings/logs?level='+level,{signal:controller.signal});if(!controller.signal.aborted)setLogs(data.logs);}catch(e){if(e.name!=='AbortError')setError(e.message);}finally{if(request.current===controller)setBusy(false);}}
 useEffect(()=>{refresh();return()=>request.current?.abort();},[level]);
 async function exportLogs(){setBusy(true);setError('');try{download(await api('/settings/diagnostics'),'anime-115-diagnostics.json');}catch(e){setError(e.message);}finally{setBusy(false);}}
 return <><NotificationSettings/><NamingSettings/><ReconcileSettings/><section className="m115-card m115-support">
  <div className="m115-heading"><h2>日志与反馈</h2><button className="secondary-button" onClick={()=>setOpen(true)}>问题反馈</button></div>
  <div className="m115-support-tools"><label>级别<select aria-label="日志级别" value={level} onChange={e=>setLevel(e.target.value)}><option value="">全部</option>{Object.entries(levels).map(([key,name])=><option key={key} value={key}>{name}</option>)}</select></label><button className="secondary-button" disabled={busy} onClick={refresh}>刷新日志</button><button className="secondary-button" disabled={busy} onClick={exportLogs}>导出日志</button></div>
  {error&&<p className="m115-notice error" role="alert">{error}</p>}
  <div className="m115-log-list" aria-busy={busy}>
   {!logs.length&&<p className="muted">{busy?'加载中…':'暂无日志'}</p>}
   {logs.map(log=><details key={log.id} className={'m115-log '+log.level}><summary><time dateTime={new Date(log.last_seen*1000).toISOString()}>{new Date(log.last_seen*1000).toLocaleString()}</time><span>{levels[log.level]} · {components[log.component]||'服务'}</span><strong>{log.message}</strong>{log.occurrences>1&&<span>×{log.occurrences}</span>}</summary><dl><div><dt>事件</dt><dd>{log.event}</dd></div>{log.task_id&&<div><dt>任务</dt><dd>{log.task_id}</dd></div>}{Object.entries(log.details).map(([key,value])=><div key={key}><dt>{({code:'错误码',stage:'阶段',files:'文件数',skipped:'待核对',status:'状态',source:'来源',route:'操作'})[key]||key}</dt><dd>{String(value)}</dd></div>)}</dl></details>)}
  </div>
  {open&&<Feedback close={()=>setOpen(false)}/>}
 </section></>;
}

function Feedback({close}){
 const {useState}=R(),[title,setTitle]=useState(''),[description,setDescription]=useState(''),[include,setInclude]=useState(true),[draft,setDraft]=useState(null),[error,setError]=useState(''),[busy,setBusy]=useState(false);
 async function prepare(e){e.preventDefault();setBusy(true);setError('');try{setDraft(await post('/settings/feedback',{title,description,include_logs:include}));}catch(e){setError(e.message);}finally{setBusy(false);}}
 return <Modal title="问题反馈" close={close} footer={draft?<><button className="secondary-button" onClick={()=>setDraft(null)}>修改</button><button className="secondary-button" onClick={()=>download(draft.body,'anime-115-feedback.txt','text/plain')}>下载报告</button><a className="primary-button" href={draft.issue_url} target="_blank" rel="noopener noreferrer">前往 GitHub</a></>:<button className="primary-button" form="m115-feedback" disabled={busy}>{busy?'生成中…':'预览反馈'}</button>}>
  {error&&<p role="alert" className="m115-notice error">{error}</p>}
  {draft?<><h3>{draft.title}</h3><pre className="m115-feedback-preview">{draft.body}</pre>{draft.shortened&&<p className="m115-notice">请附上下载的完整报告。</p>}</>:<form id="m115-feedback" className="m115-form" onSubmit={prepare}><label>标题<input value={title} onChange={e=>setTitle(e.target.value)} maxLength="120" required/></label><label>问题描述<textarea value={description} onChange={e=>setDescription(e.target.value)} maxLength="4000" rows="6" required/></label><label className="m115-check"><input type="checkbox" checked={include} onChange={e=>setInclude(e.target.checked)}/>附带脱敏日志</label></form>}
 </Modal>;
}
