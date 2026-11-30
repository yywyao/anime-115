import * as React from 'react';
import {api,post} from './api.js';
import {ResourceModal} from './resources.jsx';
import {episodeRanges} from './collection-plan.js';
import {Card} from '@/components/ui/card';
import {Button} from '@/components/ui/button';
import {Badge} from '@/components/ui/badge';
import {TextInput} from '@/components/ui/text-input';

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
 return <Card className="space-y-4 p-4">
  <div className="flex flex-wrap items-center justify-between gap-3">
   <div><h2 className="text-lg font-semibold">番剧日历</h2>{data?.timezone&&<p className="text-xs text-[--muted]">{data.timezone}</p>}</div>
   <div className="flex flex-wrap gap-2">
    <Button size="sm" intent="gray-outline" onClick={()=>setEditingZone(!editingZone)}>{editingZone?'取消':'时区'}</Button>
    <Button size="sm" intent="gray-outline" onClick={()=>setOpen(!open)} aria-expanded={open}>{open?'收起':'展开'}</Button>
   </div>
  </div>
  {editingZone&&<form className="flex flex-wrap items-end gap-2" onSubmit={e=>{e.preventDefault();action();}}>
   <TextInput label="时区" value={zone} maxLength="80" placeholder="Asia/Hong_Kong" onChange={e=>setZone(e.target.value)} required className="min-w-56"/>
   <Button type="submit" size="sm" intent="primary" loading={busy==='zone'}>保存</Button>
  </form>}
  {open&&<>
   {error&&<p role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-sm text-red-700 dark:text-red-200">{error}</p>}
   {!error&&!data&&<p role="status" className="text-sm text-[--muted]">加载中…</p>}
   {data&&!data.items.length&&<p className="text-sm text-[--muted]">暂无追新</p>}
   <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
    {days.map((label,day)=>{
     const items=(data?.items||[]).filter(row=>(row.weekday??7)===day);
     return items.length>0&&<section key={day} className="min-w-0 space-y-2"><h3 className="text-sm font-semibold text-[--muted]">{label}</h3><div className="space-y-2">
      {items.map(row=><Card key={row.id} className="space-y-2 border-[--border] bg-[--subtle]/20 p-3">
       <div className="flex flex-wrap items-start justify-between gap-2"><strong className="min-w-0 break-words text-sm">{row.work?.title||'未命名作品'}</strong><Badge size="sm" intent={row.state==='error'?'alert':row.state==='ready'||row.state==='completed'?'success':row.state==='paused'?'gray':'info'}>{statuses[row.state]||row.state||'未知状态'}</Badge></div>
       {row.air_time&&<p className="text-xs text-[--muted]">播出 <time dateTime={row.air_time}>{row.air_time.slice(11,16)}</time></p>}
       {row.latest&&<p className="text-xs text-[--muted]">最新发布 第 {row.latest.episode} 集{row.latest.published_at&&<> · <time dateTime={row.latest.published_at}>{row.latest.published_at.slice(0,16).replace('T',' ')}</time></>}</p>}
       {row.owned!==null&&<p className="text-xs text-[--muted]">{({cloud:'115',vps:'VPS',strm:'STRM'}[row.destination]||row.destination||'存储')} 已入库 {row.owned.length} 集{!row.verified?' · 待核对':''}</p>}
       {!!row.missing?.length&&<p className="text-xs text-orange-500">缺集 {episodeRanges(row.missing)}</p>}
       <div className="flex flex-wrap gap-2">{row.enabled&&<Button size="xs" intent="gray-basic" loading={busy===row.id} onClick={()=>action(row)}>检查更新</Button>}
        {!!row.missing?.length&&row.work?.mikan_id&&<Button size="xs" intent="gray-outline" onClick={()=>setWork({...row.work,destination:row.destination})}>补缺集</Button>}</div>
      </Card>)}
     </div></section>;
    })}
   </div>
   {data?.pages>1&&<div className="flex items-center justify-center gap-3">
    <Button size="sm" intent="gray-outline" disabled={page<=1} onClick={()=>setPage(page-1)}>上一页</Button><span className="text-sm text-[--muted]">{page} / {data.pages}</span>
    <Button size="sm" intent="gray-outline" disabled={page>=data.pages} onClick={()=>setPage(page+1)}>下一页</Button>
   </div>}
  </>}
  {work&&<ResourceModal work={work} initialDestination={work.destination} close={()=>setWork(null)}/>}
 </Card>;
}
