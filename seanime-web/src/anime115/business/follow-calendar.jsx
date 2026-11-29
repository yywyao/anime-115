import * as React from 'react';
import {api,post} from './api.js';
import {ResourceModal} from './resources.jsx';
import {episodeRanges} from './collection-plan.js';

const days=['周日','周一','周二','周三','周四','周五','周六','时间待定'];
const statuses={waiting:'等待资源',transferring:'转存中',organizing:'待整理',downloading:'待下载',
 ready:'已入库',linking:'待生成 STRM',error:'异常',paused:'已暂停',review:'待复核',completed:'已完结',archived:'已归档'};

export function FollowCalendar({defaultOpen=false}){
 const {useState,useEffect}=React;
 const [open,setOpen]=useState(defaultOpen),[page,setPage]=useState(1),[data,setData]=useState(null);
 const [zone,setZone]=useState(''),[editingZone,setEditingZone]=useState(false),[busy,setBusy]=useState('');
 const [error,setError]=useState(''),[work,setWork]=useState(null);
 async function load(signal){
  const result=await api('/subscriptions/calendar?page='+page,{signal});
  if(signal?.aborted)return;
  setData(result);setZone(result.timezone);setError('');
 }
 useEffect(()=>{
  if(!open)return;
  const request=new AbortController();
  load(request.signal).catch(e=>{if(e.name!=='AbortError')setError(e.message);});
  return()=>request.abort();
 },[open,page]);
 async function action(row){
  setBusy(row?.id||'zone');setError('');
  try{
   if(row)await post('/subscriptions/'+row.id+'/check');
   else{await post('/subscriptions/calendar',{timezone:zone.trim()});setEditingZone(false);}
   await load();
  }catch(e){setError(e.message);}
  finally{setBusy('');}
 }
 return <details className="m115-card" open={open} onToggle={e=>setOpen(e.currentTarget.open)}>
  <summary>番剧日历</summary>
  {open&&<>
   <div className="m115-actions"><button className="secondary-button" onClick={()=>setEditingZone(!editingZone)}>时区{data?' · '+data.timezone:''}</button>
    {editingZone&&<form className="m115-actions" onSubmit={e=>{e.preventDefault();action();}}>
     <label>时区<input value={zone} maxLength="80" placeholder="Asia/Hong_Kong" onChange={e=>setZone(e.target.value)} required/></label>
     <button className="secondary-button" disabled={!!busy}>保存</button>
    </form>}
   </div>
   {error&&<p role="alert" className="m115-notice error">{error}</p>}
   {!error&&!data&&<p role="status">加载中…</p>}
   {data&&!data.items.length&&<p className="muted">暂无追新</p>}
   {days.map((label,day)=>{
    const items=(data?.items||[]).filter(row=>(row.weekday??7)===day);
    return items.length>0&&<section key={day}><h3>{label}</h3><ul>
     {items.map(row=><li key={row.id}>
      <strong>{row.work.title}</strong> <span className="m115-pill">{statuses[row.state]}</span>
      {row.air_time&&<p>播出 <time dateTime={row.air_time}>{row.air_time.slice(11,16)}</time></p>}
      {row.latest&&<p>最新发布 第 {row.latest.episode} 集{row.latest.published_at&&<> · <time dateTime={row.latest.published_at}>{row.latest.published_at.slice(0,16).replace('T',' ')}</time></>}</p>}
      {row.owned!==null&&<p>{{cloud:'115',vps:'VPS',strm:'STRM'}[row.destination]} 已入库 {row.owned.length} 集{!row.verified?' · 待核对':''}</p>}
      {!!row.missing?.length&&<p>缺集 {episodeRanges(row.missing)}</p>}
      <div className="m115-actions">{row.enabled&&<button className="secondary-button" disabled={!!busy} onClick={()=>action(row)}>检查更新</button>}
       {!!row.missing?.length&&row.work.mikan_id&&<button className="secondary-button" onClick={()=>setWork({...row.work,destination:row.destination})}>补缺集</button>}</div>
     </li>)}
    </ul></section>;
   })}
   {data?.pages>1&&<div className="m115-actions">
    <button className="secondary-button" disabled={page<=1} onClick={()=>setPage(page-1)}>上一页</button><span>{page} / {data.pages}</span>
    <button className="secondary-button" disabled={page>=data.pages} onClick={()=>setPage(page+1)}>下一页</button>
   </div>}
  </>}
  {work&&<ResourceModal work={work} initialDestination={work.destination} close={()=>setWork(null)}/>}
 </details>;
}
