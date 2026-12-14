import * as React from 'react';
import {Button} from '@/components/ui/button';
import {TextInput} from '@/components/ui/text-input';
import {api,post} from './api.js';
import {Notice} from './ui.jsx';

/** User calendar timezone; the value is persisted with the existing subscription settings. */
export function TimezoneSettings(){
 const {useState,useEffect}=React;
 const [value,setValue]=useState(''),[loaded,setLoaded]=useState(false),[busy,setBusy]=useState(false);
 const [error,setError]=useState(''),[message,setMessage]=useState('');
 useEffect(()=>{
  const request=new AbortController();
  api('/subscriptions/calendar?page=1',{signal:request.signal}).then(result=>{setValue(result.timezone||'UTC+08:00');setLoaded(true);}).catch(e=>{if(e.name!=='AbortError'){setError(e.message);setLoaded(true);}});
  return()=>request.abort();
 },[]);
 async function save(e){
  e.preventDefault();setBusy(true);setError('');setMessage('');
  try{const result=await post('/subscriptions/calendar',{timezone:value.trim()});setValue(result.timezone||value.trim());setMessage('已保存');}
  catch(e){setError(e.message)}finally{setBusy(false)}
 }
 return <section className="m115-card" aria-label="日历时区">
  <h2>日历时区</h2>
  {error&&<Notice error={error}/>}
  {message&&<Notice>{message}</Notice>}
  {loaded&&<form className="m115-form" onSubmit={save}>
   <TextInput label="时区" value={value} maxLength={80} placeholder="Asia/Hong_Kong 或 UTC+08:00" onChange={e=>setValue(e.target.value)} required/>
   <Button type="submit" intent="gray-outline" loading={busy} disabled={!value.trim()}>保存</Button>
  </form>}
  {!loaded&&!error&&<p className="muted" role="status">加载中…</p>}
 </section>;
}
