import * as React from 'react';
import {api,post} from './api.js';

const states={MISSING:'缺失',DRIFT:'变更',DUPLICATE:'重复',UNMATCHED:'待关联'};
const scopes={local:'VPS',cloud:'115',strm:'STRM'};

export function ReconcileSettings(){
 const {useState,useEffect}=React;
 const [plan,setPlan]=useState(null),[query,setQuery]=useState(''),[results,setResults]=useState([]),[work,setWork]=useState(null);
 const [selection,setSelection]=useState(new Set()),[limit,setLimit]=useState(100);
 const [local,setLocal]=useState(''),[cloud,setCloud]=useState('');
 const [busy,setBusy]=useState(''),[error,setError]=useState(''),[message,setMessage]=useState('');
 useEffect(()=>{
  const request=new AbortController();api('/settings/reconcile',{signal:request.signal}).then(data=>setPlan(data.plan))
   .catch(e=>{if(e.name!=='AbortError')setError(e.message);});return()=>request.abort();
 },[]);
 async function act(action,callback){
  setBusy(action);setError('');setMessage('');
  try{await callback();}catch(e){setError(e.message);}finally{setBusy('');}
 }
 function scan(scope){act('scan',async()=>{
   const value=await post('/settings/reconcile/scan',{scope,root_name:local.trim(),cloud_dirs:cloud.trim()?[cloud.trim()]:[]});
   setPlan(value);setSelection(new Set());setLimit(100);
   setMessage(value.summary?.partial||value.summary?.limited?'扫描未完成':value.summary?.cloud_error?'云端扫描失败':'扫描完成');
 });}
 function search(e){e.preventDefault();if(!query.trim())return;
  act('search',async()=>{setWork(null);const data=await api('/search?q='+encodeURIComponent(query.trim()));setResults((data.results||[]).slice(0,12));});
 }
 function confirm(){act('confirm',async()=>{
  const result=await post('/settings/reconcile/plans/'+plan.id+'/confirm',{entry_ids:[...selection],work_id:work.canonical_id||work.id});
  setPlan(previous=>({...previous,items:previous.items.filter(item=>!selection.has(item.entry_id)),counts:{...(previous.counts||previous.summary),UNMATCHED:Math.max(0,(previous.counts||previous.summary).UNMATCHED-result.confirmed)}}));
  setSelection(new Set());setMessage('已关联 '+result.confirmed+' 项');
 });}
 const items=plan?.items||[],counts=plan?.counts||plan?.summary||{};
 const title=item=>item.homeTitle||item.title||item.series_title;
 return <section className="m115-card m115-reconcile">
  <h2>媒体对账</h2>
  <details><summary>扫描目录</summary><div className="m115-form">
   <label>VPS 目录<input value={local} onChange={e=>setLocal(e.target.value)} placeholder="默认目录"/></label>
   <label>115 子目录<input value={cloud} onChange={e=>setCloud(e.target.value)} placeholder="全部"/></label>
  </div></details>
  <div className="m115-actions">{[['local','扫描本机'],['cloud','扫描云端'],['strm','扫描 STRM'],['all','全部扫描']].map(([scope,label])=><button key={scope} className="secondary-button" disabled={!!busy} onClick={()=>scan(scope)}>{label}</button>)}</div>
  {busy==='scan'&&<p role="status">扫描中…</p>}
  {error&&<p className="m115-notice error" role="alert">{error}</p>}{message&&<p className="m115-notice" role="status">{message}</p>}
  {!!items.length&&<>
   <div className="m115-status">{Object.entries(counts).filter(([,count])=>count).map(([key,count])=><span key={key}>{states[key]} {count}</span>)}</div>
   <fieldset className="m115-form"><legend>扫描结果</legend>{items.slice(0,limit).map(item=>{
    const label=`${scopes[item.scope]} · ${item.path||item.name}`;
    return item.state==='UNMATCHED'?<label className="m115-check" key={item.entry_id}><input type="checkbox" checked={selection.has(item.entry_id)} disabled={!!busy} onChange={e=>{
      const checked=e.target.checked;setSelection(previous=>{const next=new Set(previous);if(checked)next.add(item.entry_id);else next.delete(item.entry_id);return next;});
    }}/><span style={{overflowWrap:'anywhere'}}>{label}</span></label>:<div key={item.entry_id} style={{overflowWrap:'anywhere'}}>{states[item.state]} · {label}</div>;
   })}</fieldset>
   {items.length>limit&&<button className="secondary-button" onClick={()=>setLimit(limit+100)}>查看更多</button>}
  </>}
  {plan&&!items.length&&<p className="muted">无待处理文件</p>}
  {selection.size>0&&<>
   <form className="m115-form" onSubmit={search}><label>搜索作品<input value={query} onChange={e=>setQuery(e.target.value)}/></label>
    <button className="secondary-button" disabled={!!busy||!query.trim()}>搜索</button></form>
   <div className="m115-actions">{results.filter(item=>title(item)).map(item=><button className="secondary-button" key={item.canonical_id||item.id} aria-pressed={work===item} onClick={()=>setWork(item)}>{title(item)}{item.year?' · '+item.year:''}</button>)}</div>
   <button className="primary-button" disabled={!!busy||!work||selection.size>500} onClick={confirm}>关联 {selection.size} 项</button>
  </>}
 </section>;
}
