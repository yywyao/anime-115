import * as React from 'react';
import {Button} from '@/components/ui/button';
import {TextInput} from '@/components/ui/text-input';
import {api, post} from './api.js';
import {Notice} from './ui.jsx';

const refreshFields = [
 ['bangumi_season_hours','Bangumi 目录',24,168],
 ['bangumi_ranking_hours','Bangumi 榜单',6,72],
 ['reference_hours','作品及季集映射',24,168],
];

/** TMDB credentials stay on the server; this screen only exposes status and write/clear actions. */
export function MetadataSettings(){
 const {useState,useEffect}=React;
 const [status,setStatus]=useState(null),[credential,setCredential]=useState('');
 const [busy,setBusy]=useState(false),[error,setError]=useState(''),[message,setMessage]=useState('');
 const [daily,setDaily]=useState(null);
 const [refresh,setRefresh]=useState(null),[refreshOpen,setRefreshOpen]=useState(false);
 useEffect(()=>{
  const request=new AbortController();
  api('/settings/metadata',{signal:request.signal}).then(setStatus).catch(e=>{if(e.name!=='AbortError')setError(e.message);});
  return()=>request.abort();
 },[]);
 useEffect(()=>{
  if(!refreshOpen)return;
  const request=new AbortController();
  api('/settings/metadata/refresh/daily',{signal:request.signal}).then(setDaily).catch(e=>{if(e.name!=='AbortError')setError(e.message);});
  api('/settings/metadata/refresh',{signal:request.signal}).then(setRefresh).catch(error=>{if(error.name!=='AbortError')setError(error.message);});
  return ()=>request.abort();
 },[refreshOpen]);
 async function save(e){
  e.preventDefault();setBusy(true);setError('');setMessage('');
  try{
   const value=await post('/settings/metadata',{tmdb_credential:credential.trim()});
   setStatus(value);setCredential('');setMessage('已保存');
  }catch(e){setError(e.message)}finally{setBusy(false)}
 }
 async function clear(){
  if(!window.confirm('清除 TMDB API？'))return;
  setBusy(true);setError('');setMessage('');
  try{setStatus(await post('/settings/metadata',{clear_tmdb:true}));setCredential('');setMessage('已清除');}
  catch(e){setError(e.message)}finally{setBusy(false)}
 }
 async function saveDaily(event){
  event.preventDefault();setBusy(true);setError('');setMessage('');
  try{setDaily(await post('/settings/metadata/refresh/daily',{time:daily.time}));setMessage('更新时间已保存');}
  catch(error){setError(error.message);}finally{setBusy(false);}
 }
 async function saveRefresh(event){
  event.preventDefault();setBusy(true);setError('');setMessage('');
  try{setRefresh(await post('/settings/metadata/refresh',Object.fromEntries(refreshFields.map(([key])=>[key,Number(refresh[key])]))));setMessage('刷新周期已保存');}
  catch(error){setError(error.message);}finally{setBusy(false);}
 }
 return <section className="m115-card" aria-label="TMDB 设置">
  <div className="m115-heading"><h2>TMDB</h2>{status&&<span className={'m115-pill '+(status.tmdb_configured?'ready':'')}>{status.tmdb_configured?'已配置':'未配置'}</span>}</div>
  {status?.updated_at&&<p className="muted">最近更新 {new Date(Number(status.updated_at)*1000).toLocaleString()}</p>}
  {error&&<Notice error={error}/>}
  {message&&<Notice>{message}</Notice>}
  <form className="m115-form" onSubmit={save}>
   <TextInput label="API Key 或访问令牌" type="password" value={credential} onChange={e=>setCredential(e.target.value)} autoComplete="new-password" spellCheck={false} required/>
   <div className="m115-actions"><Button type="submit" loading={busy} disabled={!credential.trim()}>保存并验证</Button>{status?.tmdb_configured&&<Button type="button" intent="gray-outline" disabled={busy} onClick={clear}>清除</Button>}</div>
  </form>
  <details onToggle={event=>setRefreshOpen(event.currentTarget.open)}>
   <summary>后台刷新周期</summary>
   {daily&&<form className="m115-form" onSubmit={saveDaily}>
    <TextInput label="每日补图与放送更新（北京时间）" type="time" required value={daily.time} onChange={event=>setDaily({...daily,time:event.target.value})}/>
    <div className="m115-actions"><Button type="submit" intent="gray-outline" loading={busy}>保存更新时间</Button></div>
   </form>}
   {refresh&&<form className="m115-form" onSubmit={saveRefresh}>
    {refreshFields.map(([key,label,min,max])=><TextInput key={key} label={label+'（小时）'} type="number" min={min} max={max} step="1" required
     value={refresh[key]??''} onChange={event=>setRefresh({...refresh,[key]:event.target.value})}/>)}
    <div className="m115-actions"><Button type="submit" intent="gray-outline" loading={busy}>保存刷新周期</Button></div>
   </form>}
  </details>
 </section>;
}
